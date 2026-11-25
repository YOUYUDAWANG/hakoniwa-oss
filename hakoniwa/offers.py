"""助手的回答形式：一句话 + 最多三个能直接执行的选项（用户 2026-11-10 决定，docs/plans/nijika-music-options-20261110.md）。

选项是数据，不是文字：每个选项对应一个登记过的动作，网页端按动作名找到真正执行它的函数。
没登记的动作、缺标签的选项在这里就丢掉，不交给网页；所以她给不出一个做不了的按钮。

每条提议记一行（nijika_offers）：出现、采纳、忽略、拒绝。这里也管节制：
- 同一类连续三次被忽略，停一周；用户点了「别再提这个」，这一类不再提。
- 她主动开口（不是用户要的、也不是接歌）十分钟内最多一次；「她先开口」刚找过用户时不再冒第二条。"""

from __future__ import annotations

import json
from datetime import date, datetime, timedelta
from typing import Any

import asyncpg

from . import domains
from .seal import Sealer

MAX_OPTIONS = 3
ARG_MAX = 30
LINE_MAX = 300
# 动作名 → 说明（给模型看的）。加新动作要同时在网页端登记执行函数（static/views/music-auto.js 或领域详情抽屉）。
ACTIONS = {
    "music.repick": "把她刚排的歌换一批",
    "music.undo_picks": "撤掉她排的、还没放到的歌",
    "music.steer": "按一个方向给他排几首，接在正在放的这首后面；arg 写方向，要具体，比如「安静点的女声」「再来几首许巍」",
    "music.queue_album": "把正在放的这首所在专辑的其他歌接在后面",
    "music.star": "收藏正在放的这首",
    # 下面三个是程序给的选项（她带歌的结果），不交给模型选
    "music.queue_brought": "把她带来的歌接在正在放的这首后面",
    "music.bring_one": "同意她下载这一首",
    "music.bring_skip": "不用下这一首",
    # 四个非音乐领域的顺手内联动作（ACT-503：目标、经历、人物、账本）
    "goal.step_done": "勾掉当前目标最靠前的一步并记下进展",
    "goal.log_progress": "给当前目标顺手记一笔今天的推进",
    "goal.defer_target": "把已过期或临期的目标截止日顺延一周（可原地撤销）",
    "event.set_kind": "给还没细分类型的经历补上贴切分类",
    "event.add_journal": "围绕这条经历顺手补一笔当天随感",
    "person.log_contact": "顺手记一笔今天刚和这个人联系过",
    "person.done_promise": "把和这个人已经兑现的约定标为做到了",
    "finance.keep_not_dup": "确认这笔流水不是重复入账并保留进汇总",
    "finance.change_category": "给未细分或归为其他的流水改好分类（可原地撤销）",
}
WITH_ARG = {
    "music.steer", "music.bring_one", "music.bring_skip",
    "goal.step_done", "goal.defer_target",
    "event.set_kind",
    "person.log_contact", "person.done_promise",
    "finance.change_category",
}
# 2026-11-23 解绑：可原地撤销的改分类/顺延目标不再强加二次确认弹窗
CONFIRM_REQUIRED: frozenset[str] = frozenset()
UNSOLICITED = ("music.skips", "music.repeat", "music.many", "music.first")
SAY = "say.pending"
SAY_ACTIONS = ("say.open", "say.later")   # 看看 / 晚点：不是模型能选的动作，只用来记用户点了哪个
BRING = ("music.brought", "music.bring_ask")
DOMAIN_OFFERS = ("goal.focus", "event.focus", "person.focus", "finance.focus", "os.focus")
PACED = UNSOLICITED + (SAY, "music.brought", "music.bring_ask") + DOMAIN_OFFERS
REMARKS = ("music.first", "music.many")
STALE = timedelta(minutes=10)         # 出现后这么久没有回音（页面关了没来得及报）就算忽略

DOMAIN_KINDS: dict[str, str] = {
    "goal": "goal.focus",
    "event": "event.focus",
    "person": "person.focus",
    "finance": "finance.focus",
}


class OfferActionError(ValueError):
    """顺手选项参数校验或状态冲突。"""


def offer(kind: str, line: str, options: list[dict[str, Any]] | None = None, allowed: tuple[str, ...] | None = None, *, line_max: int = LINE_MAX) -> dict[str, Any]:
    clean: list[dict[str, str]] = []
    for o in options or []:
        if not isinstance(o, dict):
            continue
        label, action = str(o.get("label") or "").strip()[:20], o.get("action")
        if not label or action not in ACTIONS or (allowed is not None and action not in allowed):
            continue
        arg = str(o.get("arg") or "").strip()[:max(ARG_MAX, 80)] if action in WITH_ARG else ""
        if action in WITH_ARG and not arg:
            continue
        if (action, arg) in [(c["action"], c.get("arg", "")) for c in clean]:
            continue
        entry: dict[str, str] = {"label": label, "action": action} | ({"arg": arg} if arg else {})
        if action in CONFIRM_REQUIRED and o.get("confirm"):
            entry["confirm"] = str(o["confirm"]).strip()[:80]
        clean.append(entry)
    return {"kind": kind, "line": str(line or "").strip()[:max(1, int(line_max))], "options": clean[:MAX_OPTIONS]}


async def log(conn: asyncpg.Connection, owner: str, o: dict[str, Any], song_id: str = "", usage: dict[str, Any] | None = None) -> dict[str, Any]:
    """记下这条提议出现了，交回带编号的提议（网页用编号报后来怎么样了）。"""
    oid = await conn.fetchval("INSERT INTO nijika_offers(owner, kind, song_id, line, options, usage) VALUES ($1,$2,$3,$4,$5,$6) RETURNING id",
                              owner, o["kind"], song_id, o["line"], o["options"], usage or {})
    return o | {"id": oid, "mutable": o["kind"] in PACED, "remark": o["kind"] in REMARKS}


async def decide(conn: asyncpg.Connection, owner: str, offer_id: int, outcome: str, action: str = "") -> bool:
    """只记录实际动作。播放与回应是两件事。"""
    if outcome not in ("adopted", "ignored", "rejected"):
        raise ValueError("结果只能是采纳、忽略或拒绝")
    if action and action not in ACTIONS and action not in SAY_ACTIONS and action != "mute":
        raise ValueError("没有这个动作")
    n = await conn.execute(
        """UPDATE nijika_offers SET outcome = $3, action = $4,
                  decided_at=now()
           WHERE id=$1 AND owner=$2 AND outcome='shown'""", offer_id, owner, outcome, action)
    return n == "UPDATE 1"


async def mute(conn: asyncpg.Connection, kind: str, on: bool, who: str) -> None:
    if kind not in PACED:
        raise ValueError("这一类不能关")
    await conn.execute("""INSERT INTO settings(key, value, updated_by) VALUES ($1, $2, $3)
                          ON CONFLICT (key) DO UPDATE SET value=EXCLUDED.value, updated_by=EXCLUDED.updated_by, updated_at=now()""",
                       f"offers.mute.{kind}", "on" if on else "off", who)


async def held(conn: asyncpg.Connection, owner: str, kind: str, now: datetime) -> str:
    """仅尊重用户显式点选的「别再提这个」静音；2026-11-23 取消连续忽略 3 次封 7 天的硬锁（年轮 ）。"""
    if await conn.fetchval("SELECT value FROM settings WHERE key=$1", f"offers.mute.{kind}") == "on":
        return "需求说明过别再提这个"
    return ""


async def quiet(conn: asyncpg.Connection, owner: str, kind: str, now: datetime) -> str:
    """仅尊重用户显式静音；2026-11-23 取消 10 分钟强制冷却与跨模块互斥锁（年轮 ）。"""
    if kind not in UNSOLICITED:
        return ""
    return await held(conn, owner, kind, now)


async def stats(conn: asyncpg.Connection, owner: str, days: int = 30) -> dict[str, Any]:
    rows = await conn.fetch(
        """SELECT kind, count(*) AS shown, count(*) FILTER (WHERE outcome='adopted') AS adopted, count(*) FILTER (WHERE outcome='rejected') AS rejected,
                  count(*) FILTER (WHERE outcome='ignored') AS ignored,
                  count(*) FILTER (WHERE outcome='shown' AND NOT (kind = ANY($3::text[])) AND shown_at < now() - interval '10 minutes') AS expired
           FROM nijika_offer_signals WHERE owner=$1 AND shown_at > now() - $2 * interval '1 day' GROUP BY kind ORDER BY kind""",
        owner, float(days), list(REMARKS))
    muted = [r["key"][len("offers.mute."):] for r in await conn.fetch("SELECT key FROM settings WHERE key LIKE 'offers.mute.%' AND value='on'")]
    return {"days": days, "muted": muted,
            "kinds": [dict(r) | {"adoption": round(r["adopted"] / n, 2) if n else None} for r in rows
                      for n in [0 if r["kind"] in REMARKS else r["adopted"] + r["rejected"]
                                if r["kind"] in ("music.continue", "music.about") else r["shown"]]]}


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


async def collect_domain_facts(
    conn: asyncpg.Connection, sealer: Sealer, domain: str, target_id: int, today_: date,
) -> dict[str, Any] | None:
    """只提取客观事实与该对象真实允许执行的动作候选（零模板拼句、零关键词猜分类）。"""
    kind = DOMAIN_KINDS.get(domain)
    if not kind or target_id <= 0:
        raise OfferActionError("不支持的顺手提议领域或对象编号")

    if domain == "goal":
        g = await domains.get(conn, domains.COLLECTIONS["goals"], target_id, sealer)
        if not g or g.get("status") != "进行中":
            return None
        next_step = await conn.fetchrow(
            "SELECT id, title FROM goal_steps WHERE goal_id=$1 AND NOT done ORDER BY ord, id LIMIT 1",
            target_id,
        )
        logged_today = bool(await conn.fetchval(
            "SELECT 1 FROM goal_logs WHERE goal_id=$1 AND on_date=$2 LIMIT 1",
            target_id, today_,
        ))
        allowed: list[str] = []
        facts: dict[str, Any] = {
            "domain": "goal",
            "target_id": target_id,
            "title": str(g.get("title") or "").strip(),
            "area": str(g.get("area") or "").strip(),
            "progress": g.get("progress"),
            "logged_today": logged_today,
        }
        if next_step is not None:
            allowed.append("goal.step_done")
            facts["next_step"] = {"id": int(next_step["id"]), "title": str(next_step["title"] or "").strip()}
        if not logged_today:
            allowed.append("goal.log_progress")
        t_raw = g.get("target_date")
        if t_raw:
            t_date = date.fromisoformat(str(t_raw))
            facts["target_date"] = str(t_raw)
            if t_date <= today_ + timedelta(days=2):
                deferred = (max(today_, t_date) + timedelta(days=7)).isoformat()
                allowed.append("goal.defer_target")
                facts["suggested_defer_date"] = deferred
        if not allowed:
            return None
        return {"kind": kind, "facts": facts, "allowed": tuple(allowed)}

    if domain == "event":
        ev = await domains.get(conn, domains.COLLECTIONS["life_events"], target_id, sealer)
        if not ev:
            return None
        ev_kind = str(ev.get("kind") or "").strip()
        ev_title = str(ev.get("title") or "").strip()
        ev_date = date.fromisoformat(str(ev["on_date"])) if ev.get("on_date") else today_
        j_rows = await conn.fetch("SELECT body FROM journal WHERE on_date=$1 LIMIT 10", ev_date)
        already_noted = any(ev_title[:10] and ev_title[:10] in sealer.open(r["body"] or "") for r in j_rows)
        allowed = []
        if ev_kind in ("", "其他"):
            allowed.append("event.set_kind")
        if not already_noted:
            allowed.append("event.add_journal")
        if not allowed:
            return None
        return {
            "kind": kind,
            "facts": {
                "domain": "event",
                "target_id": target_id,
                "title": ev_title,
                "on_date": str(ev.get("on_date") or ""),
                "current_kind": ev_kind or "未分类",
                "place": str(ev.get("place") or "").strip(),
                "journal_noted": already_noted,
            },
            "allowed": tuple(allowed),
        }

    if domain == "person":
        person = await domains.get(conn, domains.COLLECTIONS["people"], target_id, sealer)
        if not person or person.get("archived"):
            return None
        pr_row = await conn.fetchrow(
            "SELECT id, what, due FROM promises WHERE person_id=$1 AND NOT done ORDER BY due NULLS LAST, id LIMIT 1",
            target_id,
        )
        contacted_today = bool(await conn.fetchval(
            "SELECT 1 FROM interactions WHERE person_id=$1 AND on_date=$2 LIMIT 1",
            target_id, today_,
        ))
        allowed = []
        facts = {
            "domain": "person",
            "target_id": target_id,
            "name": str(person.get("name") or "").strip(),
            "relation": str(person.get("relation") or "").strip(),
            "contacted_today": contacted_today,
        }
        if pr_row is not None:
            allowed.append("person.done_promise")
            facts["open_promise"] = {
                "id": int(pr_row["id"]),
                "what": sealer.open(pr_row["what"] or "").strip(),
                "due": str(pr_row["due"]) if pr_row["due"] else "",
            }
        if not contacted_today:
            allowed.append("person.log_contact")
        if not allowed:
            return None
        return {"kind": kind, "facts": facts, "allowed": tuple(allowed)}

    if domain == "finance":
        tx = await domains.get(conn, domains.COLLECTIONS["transactions"], target_id, sealer)
        if not tx:
            return None
        has_dup = bool(tx.get("dup_of")) and not bool(tx.get("not_dup"))
        cat = str(tx.get("category") or "").strip()
        need_cat = tx.get("direction") != "收入" and cat in ("", "其他")
        allowed = []
        if has_dup:
            allowed.append("finance.keep_not_dup")
        if need_cat:
            allowed.append("finance.change_category")
        if not allowed:
            return None
        return {
            "kind": kind,
            "facts": {
                "domain": "finance",
                "target_id": target_id,
                "merchant": str(tx.get("merchant") or "").strip(),
                "amount": tx.get("amount"),
                "currency": str(tx.get("currency") or "JPY"),
                "on_date": str(tx.get("on_date") or ""),
                "category": cat or "未分类",
                "suspected_duplicate": has_dup,
            },
            "allowed": tuple(allowed),
        }

    return None


async def record_context_offer(
    conn: asyncpg.Connection,
    *,
    owner: str,
    draft: dict[str, Any],
    domain: str,
    target_id: int,
    now_: datetime,
    extra_usage: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """原子记录或刷新当前专注对象的已展示提议（供 /api/offers/act 与 /api/offers/undo 消费）。"""
    kind = str(draft["kind"])
    target_ref = f"{domain}:{target_id}"
    meta = {"domain": domain, "target_id": target_id} | (extra_usage or {})
    async with conn.transaction():
        existing = await conn.fetchrow(
            """SELECT id FROM nijika_offers
               WHERE owner=$1 AND kind=$2 AND song_id=$3 AND outcome='shown' AND shown_at > $4
               ORDER BY id DESC LIMIT 1 FOR UPDATE""",
            owner, kind, target_ref, now_ - STALE,
        )
        if existing is not None:
            oid = int(existing["id"])
            await conn.execute(
                "UPDATE nijika_offers SET line=$2, options=$3, usage=$4 WHERE id=$1",
                oid, draft["line"], draft["options"], meta,
            )
            return draft | {"id": oid, "mutable": kind in PACED}
        return await log(conn, owner, draft, song_id=target_ref, usage=meta)


async def build_context_offer(
    conn: asyncpg.Connection,
    sealer: Sealer,
    *,
    owner: str,
    domain: str,
    target_id: int,
    today_: date,
    now_: datetime,
    llm_cfg: Any = None,
    transport: Any = None,
) -> dict[str, Any]:
    """按当前专注对象由轻量模型生成单条顺手提议；模型未就绪、没把握或受 PACED 阻尼时安静闭嘴。"""
    kind = DOMAIN_KINDS.get(domain)
    if not kind or target_id <= 0:
        raise OfferActionError("不支持的顺手提议领域或对象编号")
    if reason := await held(conn, owner, kind, now_):
        return {"offer": None, "reason": reason}
    bundle = await collect_domain_facts(conn, sealer, domain, target_id, today_)
    if not bundle:
        return {"offer": None, "reason": ""}
    if llm_cfg is None or not getattr(llm_cfg, "ready", False):
        return {"offer": None, "reason": "模型未开启，保持安静"}
    from . import app_insights

    generated = await app_insights.generate_domain_offer(
        llm_cfg,
        kind=kind,
        facts=bundle["facts"],
        allowed=bundle["allowed"],
        transport=transport,
    )
    draft = generated.get("offer")
    if not draft or not draft.get("options"):
        return {"offer": None, "reason": ""}
    logged = await record_context_offer(
        conn,
        owner=owner,
        draft=draft,
        domain=domain,
        target_id=target_id,
        now_=now_,
        extra_usage=generated.get("usage"),
    )
    return {"offer": logged, "reason": ""}


async def execute_offer_action(
    conn: asyncpg.Connection,
    sealer: Sealer,
    *,
    owner: str,
    offer_id: int,
    action: str,
    arg: str = "",
    confirmed: bool = False,
    actor: str = "",
    today_: date,
) -> dict[str, Any]:
    """执行一条已登记的领域顺手动作（事务原子生效，关键字段先确认，普通改动原地生效并附带撤销凭证）。"""
    if action not in ACTIONS or action.startswith("music."):
        raise OfferActionError("不支持这个顺手动作")
    act_actor = actor or owner
    async with conn.transaction():
        row = await conn.fetchrow("SELECT * FROM nijika_offers WHERE id=$1 AND owner=$2 FOR UPDATE", offer_id, owner)
        if row is None:
            raise LookupError("没有这条提议")
        if row["outcome"] != "shown":
            raise OfferActionError("这条提议已经处理过了")
        opts = _decode_jsonb(row["options"], [])
        usage = dict(_decode_jsonb(row["usage"], {}))
        matched: dict[str, Any] | None = None
        req_arg = (arg or "").strip()
        for o in opts:
            if not isinstance(o, dict) or o.get("action") != action:
                continue
            opt_arg = str(o.get("arg") or "").strip()
            if not req_arg or req_arg == opt_arg or (
                not opt_arg and action in ("goal.log_progress", "event.add_journal", "person.log_contact")
            ):
                matched = o
                req_arg = req_arg or opt_arg
                break
        if matched is None:
            raise OfferActionError("该选项不在当次提议的允许列表中")

        domain = str(usage.get("domain") or row["kind"].split(".", 1)[0]).strip()
        target_id = int(usage.get("target_id") or (str(row["song_id"]).split(":", 1)[1] if ":" in str(row["song_id"]) else 0))
        if target_id <= 0:
            raise OfferActionError("缺少提议关联的对象编号")

        if action in CONFIRM_REQUIRED and not confirmed:
            prompt = str(matched.get("confirm") or f"确认执行「{matched.get('label') or action}」？")
            return {
                "ok": False,
                "needs_confirm": True,
                "confirm_prompt": prompt,
                "action": action,
                "arg": req_arg,
                "offer_id": offer_id,
            }

        undo_spec: dict[str, Any]
        summary: str
        updated: dict[str, Any] | None = None

        try:
            if action == "goal.step_done":
                step_id = int(req_arg)
                step_before = await conn.fetchrow("SELECT * FROM goal_steps WHERE id=$1 AND goal_id=$2 FOR UPDATE", step_id, target_id)
                if step_before is None:
                    raise OfferActionError("没有找到对应的子步骤")
                if step_before["done"]:
                    raise OfferActionError("这一步已经勾过了")
                max_log_before = int(await conn.fetchval("SELECT coalesce(max(id), 0) FROM goal_logs WHERE goal_id=$1", target_id) or 0)
                step_after = await domains._update_goal_step(conn, step_id, {"done": True}, today_, act_actor)  # noqa: SLF001
                new_log_id = await conn.fetchval(
                    "SELECT id FROM goal_logs WHERE goal_id=$1 AND id > $2 AND source='step' ORDER BY id DESC LIMIT 1",
                    target_id, max_log_before,
                )
                undo_spec = {"kind": "goal.step_done", "step_id": step_id, "log_id": int(new_log_id) if new_log_id else None}
                summary = f"已勾掉步骤「{step_before['title'][:20]}」"
                updated = {"step": step_after}

            elif action == "goal.log_progress":
                g = await domains.get(conn, domains.COLLECTIONS["goals"], target_id, sealer)
                if not g:
                    raise OfferActionError("没有找到这个目标")
                note_txt = req_arg or f"推进「{str(g['title'])[:24]}」"
                created = await domains.create(
                    conn, domains.COLLECTIONS["goal_logs"],
                    {"goal_id": target_id, "on_date": today_.isoformat(), "note": note_txt[:240]},
                    sealer, act_actor, "offer",
                )
                undo_spec = {"kind": "delete_row", "collection": "goal_logs", "row_id": created["id"]}
                summary = "已记下今日目标推进"
                updated = {"goal_log": created}

            elif action == "goal.defer_target":
                new_due = domains.coerce(domains.F("target_date", "截止", "date"), req_arg)
                g = await domains.get(conn, domains.COLLECTIONS["goals"], target_id, sealer)
                if not g:
                    raise OfferActionError("没有找到这个目标")
                prev_due = g.get("target_date") or ""
                after = await domains.update(conn, domains.COLLECTIONS["goals"], target_id, {"target_date": new_due.isoformat()}, sealer, actor=act_actor)
                undo_spec = {"kind": "update_row", "collection": "goals", "row_id": target_id, "data": {"target_date": prev_due}}
                summary = f"截止日已顺延至 {new_due.isoformat()}"
                updated = {"item": after}

            elif action == "event.set_kind":
                ev = await domains.get(conn, domains.COLLECTIONS["life_events"], target_id, sealer)
                if not ev:
                    raise OfferActionError("没有找到这条经历")
                prev_kind = ev.get("kind") or "其他"
                after = await domains.update(conn, domains.COLLECTIONS["life_events"], target_id, {"kind": req_arg}, sealer, actor=act_actor)
                undo_spec = {"kind": "update_row", "collection": "life_events", "row_id": target_id, "data": {"kind": prev_kind}}
                summary = f"已将经历归为「{req_arg}」"
                updated = {"item": after}

            elif action == "event.add_journal":
                ev = await domains.get(conn, domains.COLLECTIONS["life_events"], target_id, sealer)
                if not ev:
                    raise OfferActionError("没有找到这条经历")
                body_txt = req_arg or str(ev.get("detail") or "").strip()
                if not body_txt:
                    raise OfferActionError("请写下想留存的随感内容，不要写入空模板")
                created = await domains.create(
                    conn, domains.COLLECTIONS["journal"],
                    {
                        "on_date": ev.get("on_date") or today_.isoformat(),
                        "body": body_txt[:4000],
                        "tags": ev.get("kind") or "经历",
                    },
                    sealer, act_actor, "offer",
                )
                undo_spec = {"kind": "delete_row", "collection": "journal", "row_id": created["id"]}
                summary = "已补一笔当日随感"
                updated = {"journal": created}

            elif action == "person.log_contact":
                p = await domains.get(conn, domains.COLLECTIONS["people"], target_id, sealer)
                if not p:
                    raise OfferActionError("没有找到这个人")
                contact_kinds = {"消息", "电话", "见面", "邮件", "聊天", "通话", "微信", "LINE", "短信"}
                if req_arg and req_arg not in contact_kinds:
                    if "：" in req_arg or ":" in req_arg:
                        sep = "：" if "：" in req_arg else ":"
                        k_part, s_part = req_arg.split(sep, 1)
                        k_clean = k_part.strip()
                        c_kind = k_clean if k_clean in contact_kinds else "消息"
                        c_summary = (s_part.strip() if k_clean in contact_kinds else req_arg)[:400]
                    else:
                        c_kind = "消息"
                        c_summary = req_arg[:400]
                else:
                    c_kind = req_arg or "消息"
                    c_summary = f"今天通过{c_kind}联系了{p['name']}"
                created = await domains.create(
                    conn, domains.COLLECTIONS["interactions"],
                    {
                        "person_id": target_id,
                        "on_date": today_.isoformat(),
                        "kind": c_kind,
                        "summary": c_summary,
                    },
                    sealer, act_actor, "offer",
                )
                undo_spec = {"kind": "delete_row", "collection": "interactions", "row_id": created["id"]}
                summary = f"已记下和{p['name']}的今日往来"
                updated = {"interaction": created}

            elif action == "person.done_promise":
                promise_id = int(req_arg)
                pr = await domains.get(conn, domains.COLLECTIONS["promises"], promise_id, sealer)
                if not pr or pr.get("person_id") != target_id:
                    raise OfferActionError("没有找到这条约定")
                if pr.get("done"):
                    raise OfferActionError("这条约定已经标为完成了")
                after = await domains.update(conn, domains.COLLECTIONS["promises"], promise_id, {"done": True}, sealer, actor=act_actor)
                undo_spec = {"kind": "update_row", "collection": "promises", "row_id": promise_id, "data": {"done": False}}
                summary = "已将约定标为兑现"
                updated = {"promise": after}

            elif action == "finance.keep_not_dup":
                tx = await domains.get(conn, domains.COLLECTIONS["transactions"], target_id, sealer)
                if not tx:
                    raise OfferActionError("没有找到这笔流水")
                prev_dup = tx.get("dup_of")
                prev_not_dup = bool(tx.get("not_dup"))
                after = await domains.update(conn, domains.COLLECTIONS["transactions"], target_id, {"not_dup": True}, sealer, actor=act_actor)
                undo_spec = {
                    "kind": "update_row",
                    "collection": "transactions",
                    "row_id": target_id,
                    "data": {"not_dup": prev_not_dup, "dup_of": prev_dup},
                }
                summary = "已确认为独立流水并纳入汇总"
                updated = {"item": after}

            elif action == "finance.change_category":
                tx = await domains.get(conn, domains.COLLECTIONS["transactions"], target_id, sealer)
                if not tx:
                    raise OfferActionError("没有找到这笔流水")
                prev_cat = tx.get("category") or "其他"
                after = await domains.update(conn, domains.COLLECTIONS["transactions"], target_id, {"category": req_arg}, sealer, actor=act_actor)
                undo_spec = {"kind": "update_row", "collection": "transactions", "row_id": target_id, "data": {"category": prev_cat}}
                summary = f"分类已改为「{req_arg}」"
                updated = {"item": after}

            else:
                raise OfferActionError("未知动作")
        except domains.Invalid as exc:
            raise OfferActionError(str(exc)) from exc

        new_usage = {**usage, "domain": domain, "target_id": target_id, "undo": undo_spec, "undone": False}
        await conn.execute(
            "UPDATE nijika_offers SET outcome='adopted', action=$3, decided_at=now(), usage=$4 WHERE id=$1 AND owner=$2",
            offer_id, owner, action, new_usage,
        )
        return {
            "ok": True,
            "needs_confirm": False,
            "offer_id": offer_id,
            "action": action,
            "summary": summary,
            "undoable": True,
            "updated": updated,
        }


async def undo_offer_action(
    conn: asyncpg.Connection,
    sealer: Sealer,
    *,
    owner: str,
    offer_id: int,
    actor: str = "",
) -> dict[str, Any]:
    """原地撤销刚才采纳的顺手动作（幂等校验，不跨用户越权）。"""
    act_actor = actor or owner
    async with conn.transaction():
        row = await conn.fetchrow("SELECT * FROM nijika_offers WHERE id=$1 AND owner=$2 FOR UPDATE", offer_id, owner)
        if row is None:
            raise LookupError("没有这条提议")
        usage = dict(_decode_jsonb(row["usage"], {}))
        undo_spec = usage.get("undo")
        if not isinstance(undo_spec, dict):
            raise OfferActionError("这条提议没有可撤销的改动")
        if usage.get("undone") is True:
            return {"ok": True, "already_undone": True, "offer_id": offer_id}

        kind = undo_spec.get("kind")
        if kind == "goal.step_done":
            step_id = int(undo_spec["step_id"])
            await conn.execute(
                "UPDATE goal_steps SET done=false, done_at=NULL, updated_at=now() WHERE id=$1",
                step_id,
            )
            if undo_spec.get("log_id"):
                await domains.delete(conn, domains.COLLECTIONS["goal_logs"], int(undo_spec["log_id"]), actor=act_actor)
        elif kind == "delete_row":
            col = domains.get_collection(str(undo_spec["collection"]))
            await domains.delete(conn, col, int(undo_spec["row_id"]), actor=act_actor)
        elif kind == "update_row":
            col = domains.get_collection(str(undo_spec["collection"]))
            await domains.update(conn, col, int(undo_spec["row_id"]), dict(undo_spec["data"]), sealer, actor=act_actor)
        else:
            raise OfferActionError("未知的撤销记录格式")

        usage["undone"] = True
        await conn.execute("UPDATE nijika_offers SET usage=$3 WHERE id=$1 AND owner=$2", offer_id, owner, usage)
        return {"ok": True, "already_undone": False, "offer_id": offer_id}
