"""项目总管（第三版第 2 块，2026-11-11）：每个没归档的项目一份人话状态。

背景：以前「项目」页和「今天」直接把年轮的待办原文（带编号、提交号、路径）交给页面，用户看不懂。现在：
- 后台任务 pm（「项目总管巡检」）对照年轮的待办、近期已验证的事实、线上服务探针和派活结果，
  做完的旧待办直接结案（走现有 close_nexts，可撤销），纯工程的待办转开发，然后把每个项目消化成一份状态写进 project_digests：
  一句话现状、刚推进的 1~3 件事、要用户拿主意的 0~2 件事、折叠起来的底层证据。
- 页面（第 4 块）只读 /api/pm/*，0 毫秒读库；还没消化过的项目给干净兜底，绝不把年轮原始待办放在顶层字段。
- 入库前过 pm_problems：编号、提交号、路径、命令、探针在线率一律不许出现在人话里，要收进 raw_evidence。
"""

from __future__ import annotations

import hashlib
import json
import re
from datetime import date, datetime, timedelta
from typing import Any

import asyncpg
from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from starlette.routing import Route, Router

from . import views
from .brain import plain
from .nenrin import NenrinError

STAGE_MAX = 400                 # 一句话现状（W3-6 放宽，不再 90 字硬拒）
ITEM_MAX = 300                  # 刚推进的事、要用户定的事，每条
PROGRESS_MAX, PENDING_MAX = 5, 4
EVIDENCE_MAX, EVIDENCE_LABEL_MAX, EVIDENCE_TEXT_MAX = 16, 24, 1200
VERIFIED_DAYS = 14              # 看最近几天已验证的事实
FRESH_DAYS = 3                  # 材料没变化时，状态几天内不用重做
HELD = ("paused", "archived")
WORKTREE_MODE = "worktree_dev"  # 第 1 块在能力表里登记的「分支开发」方式；能力表里没有就只记在案
PENDING_COPY = "还没整理出这个项目的进展，虹夏下一次巡检时会补上。"
PRIVATE_COPY = "这是私有项目，要本人登录才能看进展。"
_HAKONIWA_ALIASES = frozenset({"箱庭", "人生", "hakoniwa", "alife", "a life"})


def is_hakoniwa_project(name: Any) -> bool:
    return views.norm(str(name or "")) in _HAKONIWA_ALIASES


def display_project_name(name: str) -> str:
    return "箱庭" if (name or "").strip() in ("人生", "箱庭") else name


def match_project(fact_proj: Any, target: str) -> bool:
    fp = str(fact_proj or "")
    return fp == target or (is_hakoniwa_project(fp) and is_hakoniwa_project(target))


def lookup_digest(old: dict[str, dict[str, Any]], name: str) -> dict[str, Any] | None:
    if name in old:
        return old[name]
    if is_hakoniwa_project(name):
        return old.get("箱庭") or old.get("人生")
    return None


def resolve_known_project(known: dict[str, Any] | set[str], name: str) -> str | None:
    if name in known:
        return name
    if is_hakoniwa_project(name):
        for cand in ("箱庭", "人生"):
            if cand in known:
                return cand
    return None

# W3-6：拆除网址、文件名、下划线标识符、哈希的文字狱硬拦截，保留空列表兼容旧引用
EXTRA_PATTERNS: list[tuple[str, re.Pattern[str]]] = []
PM_PATTERNS: list[tuple[str, re.Pattern[str]]] = []


def _hit(text: str) -> list[str]:
    del text
    return []


def pm_problems(stage_summary: Any, recent_progress: Any, pending_decisions: Any) -> list[str]:
    """W3-6：仅做基础结构校验（现状非空、列表元素为非空字符串），不再因网址/文件名/下划线或 80 字拒收项目进展。"""
    out: list[str] = []
    s = stage_summary.strip() if isinstance(stage_summary, str) else ""
    if not s:
        out.append("现状不能空：用一句话说这个项目现在到哪一步了")
    elif len(s) > STAGE_MAX:
        out.append(f"现状 {len(s)} 字，要在 {STAGE_MAX} 字以内")
    for name, items, cap, label in (("刚推进的事", recent_progress, PROGRESS_MAX, "第 {n} 件进展"), ("要你定的事", pending_decisions, PENDING_MAX, "第 {n} 件待定的事")):
        if not isinstance(items, list) or any(not isinstance(x, str) for x in items):
            out.append(f"{name}要是一串句子（字符串列表），没有就写空列表")
            continue
        if len(items) > cap:
            out.append(f"{name}最多 {cap} 件，现在写了 {len(items)} 件")
        for i, raw in enumerate(items, 1):
            x = raw.strip()
            where = label.format(n=i)
            if not x:
                out.append(f"{where}是空的")
                continue
            if len(x) > ITEM_MAX:
                out.append(f"{where} {len(x)} 字，要在 {ITEM_MAX} 字以内")
    return out


def pm_advice(found: list[str]) -> str:
    return ("项目状态要写成大白话，用户看了不用查任何东西就懂：" + "；".join(found[:6])
            + "。编号、提交号、路径、命令、探针和在线率这些细节一律放进 evidence（label 写来源，text 写内容），"
              "现状、刚推进的事、要你定的事里只说事情本身。")


def clean_lines(items: Any) -> list[str]:
    return [x.strip() for x in items if isinstance(x, str) and x.strip()] if isinstance(items, list) else []


def clean_evidence(evidence: Any) -> list[dict[str, str]] | None:
    """底层证据整理成 [{label, text}]；形状不对返回 None；空着是没有证据。"""
    if evidence is None or evidence == "":
        return []
    if not isinstance(evidence, list):
        return None
    out: list[dict[str, str]] = []
    for e in evidence:
        if not isinstance(e, dict):
            return None
        label, text = str(e.get("label") or "").strip(), str(e.get("text") or "").strip()
        if not label or not text:
            return None
        out.append({"label": label[:EVIDENCE_LABEL_MAX], "text": text[:EVIDENCE_TEXT_MAX]})
    return out[:EVIDENCE_MAX]


def source_hash(
    nexts: list[dict[str, Any]],
    verified: list[dict[str, Any]],
    decisions: list[dict[str, Any]] | None = None,
) -> str:
    """材料的指纹：开着的待办（编号、版本）、近期已验证事实与近期决定（编号）。没变化，状态就不用重做。"""
    body: dict[str, Any] = {
        "n": sorted((int(n["id"]), int(n["version"])) for n in nexts),
        "v": sorted(int(v["id"]) for v in verified),
    }
    if decisions:
        body["d"] = sorted(int(d["id"]) for d in decisions)
    return hashlib.sha1(json.dumps(body).encode()).hexdigest()[:16]


def _recent_cat(facts: list[dict[str, Any]], today: date, category: str) -> list[dict[str, Any]]:
    since = (today - timedelta(days=VERIFIED_DAYS)).isoformat()
    return [f for f in facts if f.get("category") == category and (f.get("evidence_date") or "") >= since]


def _recent(facts: list[dict[str, Any]], today: date) -> list[dict[str, Any]]:
    return _recent_cat(facts, today, "verified")


async def project_material(nenrin: Any, project: str, today: date) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """这个项目开着的待办（views.nexts 的形状）和近期已验证的事实。"""
    nexts = views.nexts([f for f in await nenrin.facts(["next"], project=project) if match_project(f.get("project"), project) and f.get("category", "next") == "next"])
    verified = _recent([f for f in await nenrin.facts(["verified"], project=project) if match_project(f.get("project"), project)], today)
    return nexts, verified


async def project_decisions(nenrin: Any, project: str, today: date) -> list[dict[str, Any]]:
    """这个项目近期（14 天内）记入年轮的决定，供巡检结案已定旧待办、避免重复挂「等你定」。"""
    return _recent_cat([f for f in await nenrin.facts(["decision"], project=project) if match_project(f.get("project"), project)], today, "decision")


def real_projects(raw: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """没归档、也不是用户画像的项目。"""
    return [p for p in raw if p.get("status") != "archived" and p.get("kind") != "person"]


# ---------- 线上服务 ----------

async def service_view(nenrin: Any, conn: asyncpg.Connection, today: date) -> list[dict[str, Any]]:
    """年轮里登记的服务加最近 7 天的在线情况。只给巡检和折叠区用，不进人话字段。"""
    graph = await nenrin.graph(views.GRAPH_TYPES)
    up = await views.uptime(conn, 7)
    out = []
    for s in views.resources(graph, today)["services"]:
        ratios = [up[e]["ratio"] for e in s["endpoints"] if e in up and up[e]["ratio"] is not None]
        out.append({"name": s["name"], "endpoints": s["endpoints"], "version": s["version"], "part_of": s["part_of"], "depends_on": s["depends_on"],
                    "up_ratio": min(ratios) if ratios else None})
    return out


def related_services(services: list[dict[str, Any]], project: str) -> list[dict[str, Any]]:
    p = views.norm(project)
    if len(p) < 2:
        return []
    aliases = _HAKONIWA_ALIASES if p in _HAKONIWA_ALIASES else {p}
    out = []
    for s in services:
        n = views.norm(s["name"])
        parts = {views.norm(x) for x in s.get("part_of") or []}
        if any((len(n) >= 2 and (a in n or n in a)) or a in parts for a in aliases):
            out.append(s)
    return out


# ---------- 能力表里能不能把纯工程待办转开发 ----------

async def dev_dispatch(conn: asyncpg.Connection) -> dict[str, Any] | None:
    """能力表里有没有接好的 worktree_dev 方式。有就返回 {to, mode, level}；没有返回 None（纯工程待办只记在案，不派）。"""
    from . import hands
    for h in await hands.all_hands(conn):
        if not h["enabled"]:
            continue
        for m in h["modes"]:
            if m["mode"] == WORKTREE_MODE:
                return {"to": h["id"], "mode": m["mode"], "level": m["level"], "hand": h["name"]}
    return None


async def recent_dispatches(conn: asyncpg.Connection, sealer: Any, project: str | None = None, days: int = 21, limit: int = 60) -> list[dict[str, Any]]:
    """最近派出去的活和结果。action 是加密存的，所以按项目名在程序里筛。"""
    rows = await conn.fetch(
        "SELECT id, status, result, exec, created_at, action FROM butler_items WHERE atype LIKE 'dispatch%' AND created_at > now() - make_interval(days => $1) ORDER BY id DESC LIMIT $2",
        days, limit)
    out = []
    for r in rows:
        try:
            a = json.loads(sealer.open(r["action"]))
        except Exception:  # noqa: BLE001 — 一条解不开不影响别的
            continue
        if project is not None and not match_project(a.get("project"), project):
            continue
        ex = r["exec"] if isinstance(r["exec"], dict) else json.loads(r["exec"] or "{}")
        out.append({"item": r["id"], "project": a.get("project"), "task": str(a.get("task") or "")[:1000], "next": a.get("next"), "status": r["status"],
                    "state": ex.get("state"), "result": r["result"], "at": r["created_at"].date().isoformat()})
    return out


# ---------- 巡检用的材料包 ----------

def _digest_row(r: asyncpg.Record) -> dict[str, Any]:
    j = lambda v: v if isinstance(v, list) else json.loads(v or "[]")  # noqa: E731
    return {"project": r["project"], "status": r["status"], "private": r["private"], "stage_summary": r["stage_summary"], "recent_progress": j(r["recent_progress"]),
            "pending_decisions": j(r["pending_decisions"]), "raw_evidence": j(r["raw_evidence"]), "source_hash": r["source_hash"],
            "digested_at": r["digested_at"], "updated_at": r["updated_at"]}


async def digests(conn: asyncpg.Connection) -> dict[str, dict[str, Any]]:
    return {r["project"]: _digest_row(r) for r in await conn.fetch("SELECT * FROM project_digests")}


async def pack(conn: asyncpg.Connection, env: Any, now: datetime, project: str | None = None) -> dict[str, Any]:
    """巡检的材料。不带 project：每个没归档项目一行的总览（哪些该重做状态）和服务、能力表；带 project：这个项目的全部材料。"""
    today = env.today
    raw = real_projects(await env.nenrin.projects())
    known = {p["name"]: p for p in raw}
    resolved_proj = resolve_known_project(known, project) if project is not None else None
    if project is not None and resolved_proj is None:
        return {"ok": False, "error": f"年轮里没有这个没归档的项目「{project}」"}
    old = await digests(conn)
    services = await service_view(env.nenrin, conn, today)
    from . import hands
    dev = await dev_dispatch(conn)
    wt_used = await hands.worktree_dev_today(conn) if dev else 0
    if dev:
        if dev["level"] != "auto":
            dev_note = f"能力表里「{dev['hand']}」有 {WORKTREE_MODE}（等级 {dev['level']}）：等级不是 auto，只能 suggest 等用户采纳"
        else:
            dev_note = (f"能力表里「{dev['hand']}」有 {WORKTREE_MODE}（等级 {dev['level']}，今日已派 {wt_used} 件，无每日件数上限）："
                        "等级 auto，可以 record 直接派（type=dispatch，带 to、mode、task、next、done_when）")
    else:
        dev_note = (
            f"能力表里现在没有接好的 {WORKTREE_MODE}：不要派到已退役的 WSL。"
            "开发、巡检和排障用 hakoniwa_nijika_t3（environment=kettu-studio）；纯工程待办只在状态证据里记一笔"
        )
    if resolved_proj is not None:
        nexts, verified = await project_material(env.nenrin, resolved_proj, today)
        decisions = await project_decisions(env.nenrin, resolved_proj, today)
        p = known[resolved_proj]
        d = lookup_digest(old, resolved_proj)
        return {"ok": True, "today": today.isoformat(), "project": resolved_proj, "status": p["status"], "summary_in_nenrin": p.get("summary", ""),
                "nexts": [{k: n[k] for k in ("id", "version", "text", "evidence_date", "waiting")} | {"text": n["text"][:2000]} for n in nexts],
                "verified": [{"id": f["id"], "text": f["text"][:1200], "evidence_date": f["evidence_date"]} for f in verified[:20]],
                "decisions": [{"id": f["id"], "text": f["text"][:1200], "evidence_date": f["evidence_date"]} for f in decisions[:20]],
                "dispatches": await recent_dispatches(conn, env.sealer, resolved_proj),
                "services": related_services(services, resolved_proj), "dev_dispatch": dev_note,
                "digest_now": {k: d[k] for k in ("stage_summary", "recent_progress", "pending_decisions")} if d else None}
    all_nexts = views.nexts([f for f in await env.nenrin.facts(["next"]) if f.get("category", "next") == "next"])
    all_verified = _recent(await env.nenrin.facts(["verified"], limit=500), today)
    all_decisions = _recent_cat(await env.nenrin.facts(["decision"], limit=500), today, "decision")
    rows = []
    for name, p in known.items():
        nx = [n for n in all_nexts if match_project(n["project"], name)]
        vf = [f for f in all_verified if match_project(f.get("project"), name)]
        dc = [f for f in all_decisions if match_project(f.get("project"), name)]
        d = lookup_digest(old, name)
        h = source_hash(nx, vf, dc)
        stale = d is None or d["source_hash"] != h or now - d["digested_at"] > timedelta(days=FRESH_DAYS)
        latest = date.fromisoformat(p["latest"]) if p.get("latest") else None
        rows.append({"name": name, "status": p["status"], "days_quiet": (today - latest).days if latest else None, "nexts": len(nx), "waiting": sum(1 for n in nx if n["waiting"]),
                     "verified_recent": len(vf), "decisions_recent": len(dc), "needs_refresh": stale, "stage_summary_now": d["stage_summary"] if d else None})
    rows.sort(key=lambda r: (not r["needs_refresh"], r["status"] in HELD, r["days_quiet"] if r["days_quiet"] is not None else 10**6))
    return {"ok": True, "today": today.isoformat(), "projects": rows, "services": [{k: s[k] for k in ("name", "version", "up_ratio")} for s in services[:40]],
            "dev_dispatch": dev_note, "note": "needs_refresh 为 true 的才需要重做状态；先对着每个项目的 nexts、verified 和 decisions 把已决定或做完的旧待办结案，再写状态"}


# ---------- 入库 ----------

async def write_digest(conn: asyncpg.Connection, project: str, status: str, stage_summary: str, recent_progress: list[str], pending_decisions: list[str],
                       raw_evidence: list[dict[str, str]], src_hash: str, private: bool = False) -> None:
    async with conn.transaction():
        await conn.execute(
            """INSERT INTO project_digests(project, status, stage_summary, recent_progress, pending_decisions, raw_evidence, source_hash, private, digested_at, updated_at)
               VALUES ($1,$2,$3,$4,$5,$6,$7,$8,now(),now())
               ON CONFLICT(project) DO UPDATE SET status=EXCLUDED.status, private=EXCLUDED.private, stage_summary=EXCLUDED.stage_summary, recent_progress=EXCLUDED.recent_progress,
                 pending_decisions=EXCLUDED.pending_decisions, raw_evidence=EXCLUDED.raw_evidence, source_hash=EXCLUDED.source_hash, digested_at=now(), updated_at=now()""",
            project, status, stage_summary, recent_progress, pending_decisions, raw_evidence, src_hash, private)
        if project == "箱庭":
            await conn.execute("DELETE FROM project_digests WHERE project = '人生'")


# ---------- 读：给页面的固定形状 ----------

def _fallback_summary(summary: str) -> str:
    s = (summary or "").strip()
    return s if s else PENDING_COPY


def view_of(p: dict[str, Any] | None, name: str, d: dict[str, Any] | None, *, sealed_ok: bool = True, status: str | None = None) -> dict[str, Any]:
    """一个项目给页面的人话看板。W3-6：读库渲染不再跑文字狱整卡抹白，只要有已存现状即完整呈现。"""
    private = bool(p.get("private")) if p else bool(d and d.get("private"))   # 年轮不通时靠消化时存下的私有标记
    out: dict[str, Any] = {"name": name, "status": (p or {}).get("status") or (d or {}).get("status") or status or "active", "private": private,
                           "days_quiet": (p or {}).get("days_quiet")}
    ok = d is not None and bool(str(d.get("stage_summary") or "").strip())
    if private and not sealed_ok:
        out |= {"stage_summary": PRIVATE_COPY, "recent_progress": [], "pending_decisions": [], "digested_at": d["digested_at"].isoformat() if d else None, "raw_evidence_count": 0}
    elif ok:
        out |= {"stage_summary": d["stage_summary"], "recent_progress": clean_lines(d["recent_progress"]), "pending_decisions": clean_lines(d["pending_decisions"]),
                "digested_at": d["digested_at"].isoformat(), "raw_evidence_count": len(d["raw_evidence"])}
    else:
        out |= {"stage_summary": _fallback_summary((p or {}).get("summary", "")), "recent_progress": [], "pending_decisions": [], "digested_at": None, "raw_evidence_count": 0}
    return out


def build_list(raw: list[dict[str, Any]], old: dict[str, dict[str, Any]], today: date, *, sealed_ok: bool = True) -> dict[str, Any]:
    """推进中 / 暂缓两组加归档数。年轮不通时 raw 为空，退回只用已消化的几行。"""
    if raw:
        rows, archived = views.projects(raw, [], today)
        ordered = sorted(rows, key=lambda r: 0 if r["name"] == "箱庭" else (1 if r["name"] == "人生" else 2))
        seen: set[str] = set()
        cards = []
        for r in ordered:
            disp = display_project_name(r["name"])
            if disp in seen:
                continue
            seen.add(disp)
            cards.append(view_of(r, disp, lookup_digest(old, r["name"]), sealed_ok=sealed_ok))
    else:
        archived = 0
        seen_off: set[str] = set()
        cards = []
        for name, d in sorted(old.items(), key=lambda kv: 0 if kv[0] == "箱庭" else (1 if kv[0] == "人生" else 2)):
            if d["status"] == "archived":
                continue
            disp = display_project_name(name)
            if disp in seen_off:
                continue
            seen_off.add(disp)
            cards.append(view_of(None, disp, d, sealed_ok=sealed_ok))
    active = [c for c in cards if c["status"] != "paused"]
    paused = [c for c in cards if c["status"] == "paused"]
    key = lambda c: (not c["pending_decisions"], c["days_quiet"] is None, c["days_quiet"] or 0, c["name"])  # noqa: E731
    return {"active": sorted(active, key=key), "paused": sorted(paused, key=key), "archived_count": archived}


async def detail(conn: asyncpg.Connection, nenrin: Any, name: str, today: date, *, sealed_ok: bool = True) -> dict[str, Any] | None:
    try:
        raw = await nenrin.projects()
    except NenrinError:
        raw = []
    old = await digests(conn)
    found = next((p for p in raw if p["name"] == name), None)
    if found is None and is_hakoniwa_project(name):
        found = next((p for p in raw if p["name"] == "箱庭"), None) or next((p for p in raw if is_hakoniwa_project(p["name"])), None)
    d = lookup_digest(old, found["name"] if found else name)
    if found is None and d is None:
        return None
    disp_name = display_project_name(found["name"] if found else name)
    nenrin_target = found["name"] if found else name
    row = None
    if found is not None:
        latest = date.fromisoformat(found["latest"]) if found.get("latest") else None
        row = {"status": found["status"], "private": found.get("private", False), "summary": found.get("summary", ""),
               "days_quiet": (today - latest).days if latest else None}
    out = view_of(row, disp_name, d, sealed_ok=sealed_ok)
    backstage: dict[str, Any] = {"raw_evidence": [], "raw_nexts": [], "services": []}
    if sealed_ok or not out["private"]:
        backstage["raw_evidence"] = d["raw_evidence"] if d else []
        try:
            nexts = views.nexts([f for f in await nenrin.facts(["next"], project=nenrin_target) if match_project(f.get("project"), nenrin_target) and f.get("category", "next") == "next"])
            backstage["raw_nexts"] = [{k: n[k] for k in ("id", "version", "text", "evidence_date", "waiting")} for n in nexts]
            backstage["services"] = related_services(await service_view(nenrin, conn, today), disp_name)
        except NenrinError:
            pass
    return out | {"backstage": backstage}


# ---------- HTTP：Mount("/api/pm", app=pm.router) ----------

def _guard(scope: str, fn: Any, owner_only: bool = False) -> Any:
    async def endpoint(request: Request) -> Response:
        from . import http_core
        return await http_core.api(scope, owner_only=owner_only)(fn)(request)
    return endpoint


async def _projects(request: Request, who: Any) -> Response:
    from . import http_core
    st = http_core.state
    try:
        raw = await st.nenrin.projects()
    except NenrinError:
        raw = []
    async with st.pool.acquire() as conn:
        old = await digests(conn)
    out = build_list(raw, old, http_core.today(), sealed_ok=who.can("sealed"))
    await http_core.audit(who, "pm_projects", {}, {"active": len(out["active"]), "paused": len(out["paused"])})
    return http_core._json(200, out)  # noqa: SLF001


async def _project(request: Request, who: Any) -> Response:
    from . import http_core
    st = http_core.state
    async with st.pool.acquire() as conn:
        out = await detail(conn, st.nenrin, request.path_params["name"], http_core.today(), sealed_ok=who.can("sealed"))
    if out is None:
        return http_core._json(404, {"error": "not_found", "detail": "没有这个项目"})  # noqa: SLF001
    await http_core.audit(who, "pm_project", {"name": out["name"]}, {"digested": out["digested_at"] is not None})
    return http_core._json(200, out)  # noqa: SLF001


async def _advance(request: Request, who: Any) -> Response:
    """让虹夏推进这一个项目：开一轮 pm 巡检，只管它。"""
    from . import http_core
    st = http_core.state
    name = request.path_params["name"]
    try:
        known = {p["name"] for p in real_projects(await st.nenrin.projects())}
    except NenrinError:
        return http_core._json(502, {"error": "nenrin", "detail": "年轮暂时连不上，稍后再让虹夏推进"})  # noqa: SLF001
    canon = resolve_known_project(known, name)
    if canon is None:
        return http_core._json(404, {"error": "not_found", "detail": "没有这个没归档的项目"})  # noqa: SLF001
    run_id = await st.brain.start("pm", "owner", advance_text(canon))
    disp = display_project_name(canon)
    await http_core.audit(who, "pm_advance", {"name": disp}, {"run": run_id})
    return http_core._json(200, {"run": run_id, "project": disp})  # noqa: SLF001


def advance_text(name: str) -> str:
    return (f"这一轮只管一个项目：「{name}」（用户点了「让虹夏推进下一步」）。pm_pack 带 project 查它的全部材料；不管材料有没有变化，"
            "都要把它的状态重新写一遍（write_project_digest），并把能做的做了：做完的旧待办结案、纯工程待办转开发。")


router = Router(routes=[
    Route("/projects", _guard("read", _projects)),
    Route("/projects/{name}", _guard("read", _project)),
    Route("/projects/{name}/advance", _guard("write", _advance, owner_only=True), methods=["POST"]),
])
