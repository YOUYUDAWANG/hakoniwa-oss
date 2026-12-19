"""页面用的数据：从年轮读来的项目、待办、图谱，加上「人生」自己的卡片和盯梢状态，拼成今天、项目、资源三页。
全是确定性计算，不调模型。（2026-11-06 从年轮的 overview.py 搬来，年轮回到只管事实。）"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Iterable
from functools import lru_cache
from datetime import date
from typing import Any
from urllib.parse import urlsplit

import asyncpg

from .config import get_settings

_ACTS = r"(来|本人|亲自)?\s*(确认|决定|拍板|授权|实测|选|注册|登录|审|回答|复核|核对|提供|给出|回复|填)"


@lru_cache(maxsize=4)
def _waiting_re(name: str) -> re.Pattern[str]:
    """「等主人定」的说法。agent 写待办时常直呼主人的称呼（settings.owner_name），这个也算。"""
    who = "用户|店主|你" + (f"|{re.escape(name)}" if name else "")
    # 2026-11-22 收紧：原来「用户决定」「用户确认」不分时态都算，「2026-11-17 用户决定不把签证寄托在…」「按用户确认提交」
    # 这类已经定过的事、和引用界面名字的「等你定」都被数成等他定（当天 30 条里 6 条是这样误数的）。
    # 现在只认明说在等他的：待/等 + 他（不在「」里）；或「需要/要/请/得/须 + 他 + 确认、决定…」。
    return re.compile(rf"(?<!「)[待等]\s*({who})|(需要?|须|请|得|要)\s*({who})\s*{_ACTS}")


def waiting_re() -> re.Pattern[str]:
    return _waiting_re((get_settings().owner_name or "").strip())
STALE_DAYS = 21
SOON_DAYS = 30
GRAPH_TYPES = ["machine", "service", "client", "tool", "account"]
LOCATION_SLOTS = {"service.deployed_at": "services", "client.runs_on": "clients", "task.runs_on": "tasks"}
ALERT_OFF = {"不提醒", "按需", "按需开", "不用提醒", "关闭提醒", "别提醒"}  # 同年轮迁移 017 的 service.alert 词表

DATE_RE = re.compile(r"(\d{4})-(\d{1,2})-(\d{1,2})")
COST_RE = re.compile(
    r"(?P<pre>[$¥￥€£])?\s*(?P<amt>\d+(?:\.\d+)?)\s*(?P<cur>[A-Za-z]{3}|美元|美金|日元|人民币|欧元|英镑|円|元)?\s*(?:/|每|一|per\s*)?\s*(?P<per>月|年|month|mo|year|yr)",
    re.I,
)
CURRENCY = {"$": "USD", "usd": "USD", "美元": "USD", "美金": "USD", "¥": "JPY", "￥": "JPY", "jpy": "JPY", "日元": "JPY", "円": "JPY",
            "cny": "CNY", "rmb": "CNY", "人民币": "CNY", "元": "CNY", "€": "EUR", "eur": "EUR", "欧元": "EUR", "£": "GBP", "gbp": "GBP", "英镑": "GBP"}


def norm(text: str) -> str:
    """和年轮的 entities.norm 一样：NFC、NFKC 折叠、去空白、小写。"""
    return unicodedata.normalize("NFKC", unicodedata.normalize("NFC", text or "").strip()).strip().lower()


def renew_date(value: str | None) -> date | None:
    m = DATE_RE.search(value or "")
    if not m:
        return None
    try:
        return date(int(m[1]), int(m[2]), int(m[3]))
    except ValueError:
        return None


def monthly_cost(value: str | None) -> dict[str, Any] | None:
    m = COST_RE.search(value or "")
    if not m:
        return None
    cur = CURRENCY.get((m["cur"] or m["pre"] or "").lower())
    if cur is None:
        return None
    amount = float(m["amt"])
    if m["per"].lower() in ("年", "year", "yr"):
        amount /= 12
    return {"amount": round(amount, 2), "currency": cur}


def _one(s: dict[str, Any], slot: str) -> dict[str, Any] | None:
    vals = s["cur"].get(slot) or []
    return vals[0] if vals else None


def _names(s: dict[str, Any], slot: str) -> list[str]:
    return [v["entity"] or v["value"] for v in s["cur"].get(slot, [])]


def is_service(s: dict[str, Any]) -> bool:
    """服务看记录不看类型：判定有时把服务记成工具或概念（比如 CPA），有部署位置或对外地址的都按服务算。"""
    return s["type"] == "service" or any(k in s["cur"] for k in ("service.endpoint", "service.deployed_at"))


def alert_wanted(s: dict[str, Any]) -> bool:
    a = _one(s, "service.alert")
    return not (a and norm(a["value"]) in {norm(x) for x in ALERT_OFF})


def resources(graph: list[dict[str, Any]], today_: date, *, include_account_identity: bool = False) -> dict[str, Any]:
    """年轮图谱 → 机器（和上面的服务、任务、客户端）、服务、工具、客户端、账号。"""
    by_id = {e["id"]: e for e in graph}
    locations: dict[str, dict[str, Any]] = {}

    def loc(key: str, name: str, type_: str) -> dict[str, Any]:
        return locations.setdefault(key, {"name": name, "type": type_, "role": None, "services": [], "clients": [], "tasks": []})

    for sid, s in by_id.items():
        if s["type"] == "machine":
            role = _one(s, "machine.role")
            loc(f"e{sid}", s["name"], "machine")["role"] = role["value"] if role else None
    for s in by_id.values():
        for slot, bucket in LOCATION_SLOTS.items():
            for v in s["cur"].get(slot, []):
                key = f"e{v['entity_id']}" if v.get("entity_id") else "v" + norm(v["value"])
                m = loc(key, v.get("entity") or v["value"], v.get("entity_type") or "place")
                if s["name"] not in m[bucket]:
                    m[bucket].append(s["name"])

    services, tools, clients, accounts = [], [], [], []
    for s in sorted(by_id.values(), key=lambda x: norm(x["name"])):
        conflicts = [{"slot": slot, "value": v["value"], "others": v.get("others", [])} for slot, vs in s["cur"].items() for v in vs if v.get("conflict")]
        if is_service(s) and s["type"] not in ("machine", "account"):
            version = _one(s, "service.version")
            services.append({
                "name": s["name"], "deployed_at": _names(s, "service.deployed_at"), "alert": alert_wanted(s),
                "endpoints": [v["value"] for v in s["cur"].get("service.endpoint", [])],
                "version": version["value"] if version else None, "depends_on": _names(s, "service.depends_on"),
                "part_of": _names(s, "service.part_of"), "account": _names(s, "service.account"), "conflicts": conflicts,
            })
        elif s["type"] == "tool":
            sched, model = _one(s, "task.schedule"), _one(s, "task.model")
            tools.append({"name": s["name"], "runs_on": _names(s, "task.runs_on"), "schedule": sched["value"] if sched else None,
                          "model": model["value"] if model else None, "conflicts": conflicts})
        elif s["type"] == "client":
            c, scope = _one(s, "client.connected"), _one(s, "client.scope")
            clients.append({"name": s["name"], "connected": c["value"] if c else None, "runs_on": _names(s, "client.runs_on"),
                            "scope": scope["value"] if scope else None, "conflicts": conflicts})
        elif s["type"] == "account":
            plan, renews, cost = _one(s, "account.plan"), _one(s, "account.renews_on"), _one(s, "account.cost")
            d = renew_date(renews["value"] if renews else None)
            accounts.append({
                **({"entity_id": s["id"]} if include_account_identity else {}),
                "name": s["name"], "plan": plan["value"] if plan else None, "renews_on": renews["value"] if renews else None,
                "days_left": (d - today_).days if d else None, "cost": cost["value"] if cost else None,
                "monthly": monthly_cost(cost["value"] if cost else None), "conflicts": conflicts,
                "evidence_date": max((v["evidence_date"] for vs in s["cur"].values() for v in vs), default=None),
                "services": sorted(o["name"] for o in by_id.values() if s["name"] in _names(o, "service.account")),
                "slot_facts": {
                    k: {"fact_id": v.get("fact_id"), "scope": v.get("scope", "")}
                    for k, v in (("plan", plan), ("renews_on", renews), ("cost", cost))
                    if v and v.get("fact_id")
                },
            })
    services = _merge_same_name(services)
    accounts.sort(key=lambda a: (a["days_left"] is None, a["days_left"] if a["days_left"] is not None else 0, norm(a["name"])))
    machines = sorted(locations.values(), key=lambda m: (m["type"] != "machine", -len(m["services"]) - len(m["tasks"]) - len(m["clients"]), norm(m["name"])))
    return {"machines": machines, "services": services, "tools": tools, "clients": clients, "accounts": accounts}


def _merge_same_name(services: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """同名的服务并成一行：判定有时给同一个服务建两个实体（一个服务、一个工具），地址只记在其中一个上。"""
    out: dict[str, dict[str, Any]] = {}
    for s in services:
        m = out.get(norm(s["name"]))
        if m is None:
            out[norm(s["name"])] = dict(s)
            continue
        for k in ("deployed_at", "endpoints", "depends_on", "part_of", "account", "conflicts"):
            m[k] = m[k] + [x for x in s[k] if x not in m[k]]
        m["version"] = m["version"] or s["version"]
        m["alert"] = m["alert"] and s["alert"]
    return list(out.values())


_EXACT_HOST_RE = re.compile(r"^[a-z0-9](?:[a-z0-9-]*[a-z0-9])?(?:\.[a-z0-9](?:[a-z0-9-]*[a-z0-9])?)+$")
_SCHEME_RE = re.compile(r"^[a-z][a-z0-9+.-]*://")


def endpoint_host(value: str) -> str | None:
    """从登记的对外地址提取精确主机名（小写、去单个 FQDN 尾点），无法解析或纯相对路径返回 None。"""
    raw = norm(value)
    if not raw:
        return None
    token = raw.split()[0]
    if token.startswith("/"):
        return None
    target = token if _SCHEME_RE.match(token) else f"https://{token}"
    try:
        parsed = urlsplit(target)
    except ValueError:
        return None
    host = (parsed.hostname or "").removesuffix(".")
    return host or None


def _normalize_quiet_host(raw: str) -> str | None:
    host = norm(raw)
    if not host or host.startswith("."):
        return None
    host = host.removesuffix(".")
    if not host or not _EXACT_HOST_RE.match(host):
        return None
    return host


def _quiet_hosts(raw: Iterable[str] | str | None = None) -> frozenset[str]:
    if raw is None:
        raw = get_settings().watch_quiet_hosts
    items = re.split(r"[\s,，]+", raw) if isinstance(raw, str) else raw
    hosts: set[str] = set()
    for item in items:
        h = _normalize_quiet_host(str(item))
        if h:
            hosts.add(h)
    return frozenset(hosts)


def quiet_endpoints(graph: list[dict[str, Any]], *, quiet_hosts: Iterable[str] | str | None = None) -> list[str]:
    """标了「不提醒」的服务地址，或精确命中静音主机的地址：连不上也不进「等你处理」，资源页照样显示。"""
    return [t["value"] for t in watch_targets(graph, quiet_hosts=quiet_hosts) if not t["alert"]]


def watch_targets(graph: list[dict[str, Any]], *, quiet_hosts: Iterable[str] | str | None = None) -> list[dict[str, Any]]:
    """要盯的对外地址：哪些服务用它，要不要发离线提醒（用它的服务都标了「不提醒」，或精确命中静音主机，才不发）。"""
    muted = _quiet_hosts(quiet_hosts)
    by_value: dict[str, dict[str, Any]] = {}
    for s in graph:
        if not is_service(s):
            continue
        wants = alert_wanted(s)
        for v in s["cur"].get("service.endpoint", []):
            t = by_value.setdefault(v["value"], {"value": v["value"], "services": [], "alert": False})
            t["services"].append(s["name"])
            t["alert"] = t["alert"] or wants
    if muted:
        for t in by_value.values():
            if t["alert"] and endpoint_host(t["value"]) in muted:
                t["alert"] = False
    return sorted(by_value.values(), key=lambda t: t["value"])


def nexts(facts: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [{"id": f["id"], "version": f["version"], "project": f["project"], "text": f["text"], "evidence_date": f["evidence_date"],
             "created_by": f["created_by"], "expires_at": f["expires_at"], "waiting": bool(waiting_re().search(f["text"]))} for f in facts]


HELD_STATUSES = ("paused", "archived")


def held_projects(raw: list[dict[str, Any]]) -> set[str]:
    """用户暂停或归档了的项目：它们的待办不再进「等你确认」、不拿来催（2026-11-09 vision「尊重暂停决定」）。"""
    return {p["name"] for p in raw if p.get("status") in HELD_STATUSES}


def projects(raw: list[dict[str, Any]], items: list[dict[str, Any]], today_: date) -> tuple[list[dict[str, Any]], int]:
    """年轮的项目列表 + 待办 → 按状态分组用的行。用户画像不算项目，归档项目只计数。"""
    open_by: dict[str, int] = {}
    waiting_by: dict[str, int] = {}
    for n in items:
        open_by[n["project"]] = open_by.get(n["project"], 0) + 1
        if n["waiting"]:
            waiting_by[n["project"]] = waiting_by.get(n["project"], 0) + 1
    out, archived = [], 0
    for p in raw:
        if p["status"] == "archived":
            archived += 1
            continue
        if p.get("kind") == "person":
            continue
        latest = date.fromisoformat(p["latest"]) if p.get("latest") else None
        out.append({"name": p["name"], "status": p["status"], "private": p.get("private", False), "summary": p.get("summary", ""),
                    "facts": p.get("facts", 0), "latest": p.get("latest"), "days_quiet": (today_ - latest).days if latest else None,
                    "nexts": open_by.get(p["name"], 0), "waiting": waiting_by.get(p["name"], 0)})
    return out, archived


async def cards(conn: asyncpg.Connection) -> list[dict[str, Any]]:
    rows = await conn.fetch(
        """(SELECT * FROM loop_cards WHERE state = 'open' ORDER BY id DESC)
           UNION ALL
           (SELECT * FROM loop_cards WHERE state <> 'open' AND updated_at > now() - interval '3 days' ORDER BY updated_at DESC LIMIT 10)"""
    )
    return [{"id": r["id"], "version": r["version"], "kind": r["kind"], "state": r["state"], "title": r["title"], "text": r["body"],
             "options": r["options"], "recommend": r["recommend"], "choice": r["choice"], "answer": r["answer"], "result": r["result"],
             "received_at": r["received_at"].isoformat(), "updated_at": r["updated_at"].isoformat()} for r in rows]


async def uptime(conn: asyncpg.Connection, days: int = 7) -> dict[str, dict[str, Any]]:
    """每个地址最近几天的在线率（只算真探了的）。"""
    rows = await conn.fetch(
        """SELECT url, count(*) FILTER (WHERE state='up') AS up, count(*) FILTER (WHERE state='down') AS down
           FROM probe_history WHERE at > now() - make_interval(days => $1) GROUP BY url""", days)
    return {r["url"]: {"up": r["up"], "down": r["down"], "ratio": round(r["up"] / (r["up"] + r["down"]), 4) if (r["up"] + r["down"]) else None}
            for r in rows}
