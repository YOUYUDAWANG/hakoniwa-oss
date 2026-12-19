"""台面与聊天共享到期投影。身份来自原对象，标题只用于显示。"""
from __future__ import annotations

import asyncio
from collections import Counter
from datetime import date, timedelta
from time import monotonic

from . import desk_marks, domains, views

DUE_WITHIN_DAYS = 3
RENEWAL_CACHE_SECONDS = 600.0
RENEWAL_READ_TIMEOUT = 0.25


async def _accounts(nenrin, today: date, cache: dict):
    started = monotonic()
    if cache.get("day") == today and started - cache.get("at", 0.0) < RENEWAL_CACHE_SECONDS:
        return cache["items"], "current"
    if nenrin is not None:
        try:
            graph = await asyncio.wait_for(nenrin.graph(["account"], ["account.renews_on"]), RENEWAL_READ_TIMEOUT)
            rows = views.resources(graph, today, include_account_identity=True)["accounts"]
            items = [{k: a[k] for k in ("name", "entity_id", "days_left", "renews_on")}
                     for a in rows if a.get("days_left") is not None and a.get("entity_id") is not None]
            # 按采样开始时间排序。别端已取回更新的一份时，慢回执不能把当日缓存倒回去。
            if cache.get("at", 0.0) <= started:
                cache.update(day=today, at=started, items=items)
            elif cache.get("day") == today:
                items = cache["items"]
            return items, "current"
        except Exception:  # 年轮断开不影响同一时刻的本地事实
            pass
    # 读源期间另一端可能已恢复，或已跨日；不得沿用 await 前的命中判断。
    if cache.get("day") != today:
        return [], "unknown"
    return cache["items"], "current" if monotonic() - cache["at"] < RENEWAL_CACHE_SECONDS else "stale"


async def project(conn, sealer, today: date, *, nenrin, cache: dict, dismissed=(), marked_occurrences=(), within: int = DUE_WITHIN_DAYS):
    out: list[dict] = []
    seen: set[str] = set()

    def add(kind, label, source, object_id, title, on, days_left, *, legacy_title=None):
        if not title or days_left is None or not 0 <= days_left <= within:
            return
        # 非订阅域旧读口若不提供对象号，不声称跨来源相等。
        identity = str(object_id if object_id is not None else title).strip().lower()
        key = f"due:{source}:{on}:{identity}"
        if key not in seen:
            seen.add(key)
            out.append({"kind": kind, "label": label, "source": source, "key": key, "title": title,
                        "date": str(on or ""), "days_left": int(days_left), "legacy_title": legacy_title or title})

    accounts, status = await _accounts(nenrin, today, cache)
    for a in accounts:
        add("renew", "续费", "nenrin_account", a["entity_id"], a["name"], a["renews_on"], a["days_left"])
    if await conn.fetchval("SELECT to_regclass('public.manual_subscriptions') IS NOT NULL"):
        rows = await conn.fetch(
            """SELECT id, service, plan, next_renewal FROM manual_subscriptions
               WHERE active AND next_renewal BETWEEN $1 AND $2 ORDER BY next_renewal,id""",
            today, today + timedelta(days=within),
        )
        names = Counter(r["service"] for r in rows)
        for r in rows:
            name, plan = r["service"], str(r["plan"] or "").strip()
            # 只有同时存在同名续费才补方案，原来独一无二的提示不改文案。
            title = f"{name} · {plan}" if names[name] > 1 and plan else name
            add("renew", "扣费", "manual_subscription", r["id"], title, r["next_renewal"],
                (r["next_renewal"] - today).days, legacy_title=name)
    try:
        async with conn.transaction():
            for d in (await domains.documents_digest(conn, sealer, today))["due"]:
                add("doc", "到期", "document", d.get("id"), d.get("title") or "", d.get("expires_on") or "", d.get("in_days"))
            for w in (await domains.devices_digest(conn, sealer, today))["warranty_due"]:
                add("warranty", "保修到期", "device", w.get("id"), w.get("name") or "", w.get("warranty_until") or "", w.get("in_days"))
            people = await domains.people_digest(conn, sealer, today)
            for pr in people["promises"]:
                if pr.get("direction") == "我答应的":
                    who = f"（{pr['person']}）" if pr.get("person") else ""
                    add("promise", "答应的事", "promise", pr.get("id"), f"{pr.get('what') or ''}{who}"[:60],
                        pr.get("due") or "", pr.get("in_days"))
            for b in people["birthdays"]:
                add("birthday", "生日", "person", b.get("id"), b.get("name") or "", b.get("birthday") or "", b.get("in_days"))
    except Exception:
        pass

    # 兼容旧收起记录，但一句同名旧标题不能一次压掉两笔未曾明确关联的账单。
    legacy_keys = [f"due:{r['kind']}:{r['date']}:{str(r.pop('legacy_title',r['title'])).strip().lower()}" for r in out]
    counts = Counter(legacy_keys)
    muted = set(dismissed)
    items = [r for r, key in zip(out, legacy_keys) if r["key"] not in muted
             and not (marked_occurrences and desk_marks.due_digest(r["key"]) in marked_occurrences)
             and not (key in muted and counts[key] == 1)]
    items.sort(key=lambda x: (x["days_left"], x["kind"] != "renew"))
    return {"items": items[:5], "renewal_source": status}
