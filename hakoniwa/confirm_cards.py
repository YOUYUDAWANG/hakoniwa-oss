"""管家做过的事和提的建议（butler_items）：存、挡重复、用户拍板、撤销、统计。

- 同一件事用同一个 key。用户拒绝过的 key，90 天内程序直接挡掉；还在等你定的，不重复提；撤销过的，不再直接做。
- key 是模型起的，靠不住（换个日期就是新 key），所以再按程序算的「对象」（actions.targets）挡一遍：
  拒绝过的对象 90 天内不再提；批量建议只采纳其中几项时，没勾的那几项算拒绝（declined），以后单独挡掉这几项、不挡别的。
- 采纳后先标 running，再去执行；要调年轮、中台的不包在本地事务里，结果回来再定 accepted / partial / failed，
  免得外面写成了、本地却回滚，重试时做两遍。中途断掉的由跟进循环标成「结果不确定」。
- 「以后再说」7 天后重新出现在待定里。
- 待定的建议最多 15 条，多了先让你清一清再提新的。
- 某一类建议最近 90 天拍板过 5 次以上、采纳不到两成，这一类每轮最多提一条（自动降频）。
"""

from __future__ import annotations

import json
import re
from contextlib import nullcontext
import hashlib
from datetime import date, datetime, timedelta, timezone
from typing import Any

import asyncpg

from . import action_lifecycle, card_actions as actions, domains, goal_sync, hands, release_watch
from .auth import Principal
from .brain import plain
from .brain.llm import LLMError
from .seal import Sealer

_verify_concern_hook: Any = None


def set_verify_concern_hook(fn: Any) -> None:
    global _verify_concern_hook
    _verify_concern_hook = fn

KINDS = ("记录", "待办", "结案", "联系", "目标", "回填", "整理", "提醒", "派活", "叩问", "其他")
REJECT_DAYS, LATER_DAYS, DONE_DAYS, MAX_OPEN = 90, 7, 30, 20
MUTE_REASON = "这类别再问"   # 定事卡上的「这类事别再问我」：这一类（kind）90 天内不再提，沿用拒绝的记法（2026-11-10）
REJECT_REASONS = ("不准确", "不重要", "时机不对", "已做过", "其他", MUTE_REASON)   # 用户拒绝建议时可选的原因，进提示词也进评估
CHOICE_DOES = ("accept", "reject", "later")
# 旧卡片没有写明结果的按钮：按动作类型给一个看得出结果的说法
ACCEPT_LABELS = {"none": "知道了", "dispatch": "交给她去办", "add": "记上这条", "update": "照这样改",
                 "batch_add": "记上这一批", "batch_update": "照这样改这一批", "close_nexts": "结掉勾选的", "write_facts": "写进记忆",
                 "nenrin_fact": "写进记忆", "invite": "生成邀请码", "merge_people": "合并这两个人", "goal_steps_add": "拆成这几步", "mail_done": "标成处理了",
                 "schedule_add": "记上日程", "schedule_update": "照这样改日程", "schedule_delete": "从日程里删掉", "routine_add": "定期做这件事", "login_help": "去她的屏幕登录"}


def atype_of(action: dict[str, Any]) -> str:
    """动作类型:集合，统计采纳率用；模型自选的 kind 太随意。"""
    t = str(action.get("type") or "")
    return f"{t}:{action['collection']}" if action.get("collection") else t
LOW_RATE, LOW_MIN = 0.2, 5


class ButlerOff(Exception):
    """管家没开，或者模型没配好。"""


class ItemError(Exception):
    pass


OPEN_SQL = "(status = 'open' OR (status = 'later' AND snooze_until <= $1::date))"
# 纯告知：自动提醒不占「眼下三件事」名额，排序时也排在要拍板的提案 / 叩问后面。
INFORMATIONAL_SQL = "(kind = '提醒' OR key LIKE 'charge-big:%')"


async def blocked(conn: asyncpg.Connection, key: str, mode: str, today: date, batch: bool = False) -> str | None:
    """真正会造成重复建卡的在途碰撞检查（2026-11-23 解绑：不再因 90 天内拒过/撤过一刀切封杀，改由 history_hints 温和告知）。"""
    if batch:
        return None
    r = await conn.fetchrow("SELECT id, status FROM butler_items WHERE key=$1 AND status IN ('open', 'later') ORDER BY id DESC LIMIT 1", key)
    if r:
        return f"同一件事已经有一条在等用户定（#{r['id']}）"
    if mode == "done":
        r = await conn.fetchrow("SELECT id FROM butler_items WHERE key=$1 AND mode='done' AND status='done' AND created_at > now() - make_interval(days => $2) LIMIT 1", key, DONE_DAYS)
        if r:
            return f"这件事已经做过了（#{r['id']}）"
    return None


async def history_hints(conn: asyncpg.Connection, key: str, targets: list[str], kind: str) -> list[str]:
    """把过去 90 天内用户拒过/撤过/静音过的记录整理成软提示交给模型自行拿捏，不再硬报错封杀。"""
    hints: list[str] = []
    if key:
        r = await conn.fetchrow(
            "SELECT id, decided_at, status FROM butler_items WHERE key=$1 AND status IN ('rejected', 'undone') AND decided_at > now() - make_interval(days => $2) ORDER BY decided_at DESC LIMIT 1",
            key, REJECT_DAYS,
        )
        if r:
            act_w = "拒绝" if r["status"] == "rejected" else "撤销"
            hints.append(f"用户曾在 {r['decided_at'].date().isoformat()} {act_w}过这件事")
    if targets:
        for r in await conn.fetch(
            "SELECT decided_at, declined FROM butler_items WHERE declined && $1::text[] AND decided_at > now() - make_interval(days => $2) ORDER BY decided_at DESC LIMIT 3",
            targets, REJECT_DAYS,
        ):
            hints.append(f"用户曾在 {r['decided_at'].date().isoformat()} 拒绝过相关对象")
    if kind:
        if m := await muted_kind(conn, kind):
            hints.append(m)
    return list(dict.fromkeys(hints))


async def blocked_targets(conn: asyncpg.Connection, targets: list[str], mode: str) -> dict[str, str]:
    """只挡真正并发撞车的对象：已有在等用户定的同对象、或同件派活还在途未核实；历史拒过/撤过改走软提示不硬拦。"""
    if not targets:
        return {}
    out: dict[str, str] = {}
    for r in await conn.fetch("SELECT id, targets FROM butler_items WHERE targets && $1::text[] AND status IN ('open', 'later', 'running') ORDER BY id DESC", targets):
        for x in set(r["targets"]) & set(targets):
            out.setdefault(x, f"已经有一条在等用户定（#{r['id']}）")
    # 同一件活已经派出去、还没核实完，不能换个 key 再派一次（防重复向中台发同一事件）
    if dispatch_targets := [x for x in targets if x.startswith("dispatch:")]:
        for r in await conn.fetch(
                """SELECT id, targets, exec FROM butler_items WHERE targets && $1::text[] AND status='accepted'
                     AND coalesce(exec->>'verified_by', '') = '' ORDER BY id DESC""", dispatch_targets):
            if (r["exec"] or {}).get("state") in ("done", "cancelled", "failed") and not (r["exec"] or {}).get("closed_at"):
                continue
            for x in set(r["targets"]) & set(dispatch_targets):
                out.setdefault(x, f"同一件活已经派出去了（#{r['id']}），还没核实完；等它的结果，别重派")
    return out


async def muted_kind(conn: asyncpg.Connection, kind: str) -> str | None:
    """用户对这一类点过「这类事别再问我」（90 天内）就返回原因，没有返回 None。"""
    r = await conn.fetchrow(
        """SELECT id, decided_at FROM butler_items WHERE kind=$1 AND status='rejected' AND reject_reason=$2
             AND decided_at > now() - make_interval(days => $3) ORDER BY decided_at DESC LIMIT 1""", kind, MUTE_REASON, REJECT_DAYS)
    if r:
        return f"用户 {r['decided_at'].date().isoformat()} 说过「{kind}」这类事别再问他（#{r['id']}），{REJECT_DAYS} 天内不再提；真有要紧的就在回复里说一句"
    return None


def clean_choices(choices: Any) -> list[dict[str, str]]:
    """建议卡的选项整理成 [{label, does, then?, url?}]：does 只认 accept / reject / later，每种最多一个，一共最多三个。不合规的丢掉。
    then 是他选了以后她接着做什么，url 是要他自己去别家网站动手时的直达网址（2026-11-15 加，见 plain.card_soft_problems）。"""
    out: list[dict[str, str]] = []
    for c in choices if isinstance(choices, list) else []:
        if not isinstance(c, dict):
            continue
        label = str(c.get("label") or "").strip()[:40]
        does = str(c.get("does") or "").strip().lower()
        if label and does in CHOICE_DOES and does not in [x["does"] for x in out]:
            d = {"label": label, "does": does}
            if then := str(c.get("then") or "").strip()[:plain.OPTION_THEN_MAX]:
                d["then"] = then
            if url := plain.clean_url(c.get("url")):
                d["url"] = url
            out.append(d)
    return out[:3]


async def open_count(conn: asyncpg.Connection, today: date) -> int:
    return await conn.fetchval(f"SELECT count(*) FROM butler_items WHERE mode='suggested' AND {OPEN_SQL}", today)


async def decision_open_count(conn: asyncpg.Connection, today: date) -> int:
    """ 眼下三件事：只数需要用户拍板的提案和叩问。kind 为提醒，或 charge-big:* 记账通知，不占名额。"""
    return await conn.fetchval(
        f"SELECT count(*) FROM butler_items WHERE mode='suggested' AND {OPEN_SQL} AND NOT {INFORMATIONAL_SQL}", today)


async def stats(conn: asyncpg.Connection, days: int = REJECT_DAYS, by: str = "kind") -> dict[str, dict[str, Any]]:
    """建议的采纳情况。by="kind" 按模型自选的种类（给提示词和设置页看），by="atype" 按动作类型:集合（评估用，2026-11-08 加）。
    撤销过的（undone）不算采纳：用户反悔了。"""
    col = "atype" if by == "atype" else "kind"
    rows = await conn.fetch(
        f"""SELECT {col} AS g, mode, status, count(*) AS n FROM butler_items WHERE created_at > now() - make_interval(days => $1) GROUP BY {col}, mode, status""", days)
    out: dict[str, dict[str, Any]] = {}
    for r in rows:
        s = out.setdefault(r["g"] or "（未知）", {"suggested": 0, "accepted": 0, "rejected": 0, "later": 0, "open": 0, "done": 0, "undone": 0})
        if r["mode"] == "suggested":
            s["suggested"] += r["n"]
            key = {"accepted": "accepted", "done": "accepted", "partial": "accepted", "failed": "accepted", "undone": "undone", "rejected": "rejected", "later": "later", "open": "open"}.get(r["status"])
            if key:
                s[key] += r["n"]
        else:
            s["done"] += r["n"]
            if r["status"] == "undone":
                s["undone"] += r["n"]
    for s in out.values():
        decided = s["accepted"] + s["rejected"]
        s["accept_rate"] = round(s["accepted"] / decided, 2) if decided else None
        s["low"] = decided >= LOW_MIN and (s["accept_rate"] or 0) < LOW_RATE
    return out


_ESCAPED_RUN = re.compile(r"(?:\\u[0-9a-fA-F]{4}){3,}")


def plain_text(s: Any) -> str:
    """她那头偶尔把一段话再 JSON 编码一次传进来（存成 "\"\\u4fe1\\u5df2…\""），页面上就是一串转义码（docs/ux-ledger.md U31）。
    整段是一个 JSON 字符串、或者满是 \\uXXXX 转义的，还原成字；别的原样返回。落库和读出都过一遍，已经存进去的旧行读出来也是字。"""
    if not isinstance(s, str):
        return "" if s is None else str(s)
    t = s.strip()
    if len(t) >= 2 and t[0] == '"' and t[-1] == '"' and "\\" in t:
        try:
            v = json.loads(t)
            if isinstance(v, str):
                return v
        except ValueError:
            pass
    if _ESCAPED_RUN.search(t):
        # 存的时候截过长度（did 只留 200 个字符）的，常截在一串转义中间：去掉开头的引号、结尾不完整的转义，再还原
        body = t[1:] if t.startswith('"') else t
        body = re.sub(r"\\u[0-9a-fA-F]{0,3}$", "", body)
        if body.endswith('"') and not body.endswith('\\"'):
            body = body[:-1]
        body = re.sub(r"\\$", "", body)
        if body.isascii():
            try:
                return body.encode("ascii").decode("unicode_escape").encode("utf-16", "surrogatepass").decode("utf-16")
            except (UnicodeDecodeError, UnicodeEncodeError):
                pass
    return s


async def create(conn: asyncpg.Connection, sealer: Sealer, *, run_id: int | None, key: str, mode: str, kind: str, title: str, why: str,
                 action: dict[str, Any], undo: dict[str, Any] | None = None, status: str, result: str = "", exec_: dict[str, Any] | None = None,
                 detail: str = "", did: str = "", evidence: list[dict[str, str]] | None = None, choices: list[dict[str, str]] | None = None,
                 recommend: int | None = None, due: date | None = None, concern_key: str = "") -> int:
    basis = (
        action.get("supersedes")
        if isinstance(action.get("supersedes"), int)
        else action.get("next")
        if isinstance(action.get("next"), int)
        else action.get("basis")
        if isinstance(action.get("basis"), int)
        else None
    )
    ck = (concern_key or str(action.get("concern_key") or "")).strip()[:120]
    title, why, did, detail = plain_text(title), plain_text(why), plain_text(did), plain_text(detail)
    if evidence:
        evidence = [{**e, "text": plain_text(e.get("text"))} if isinstance(e, dict) else e for e in evidence]
    return await conn.fetchval(
        """INSERT INTO butler_items(run_id, key, mode, kind, title, why, action, undo, status, result, basis, targets, exec, atype, detail,
                                    did, evidence, choices, recommend, due, concern_key)
           VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12, $13, $14, $15, $16, $17, $18, $19, $20, $21) RETURNING id""",
        run_id, key, mode, kind, sealer.seal(title), sealer.seal(why), sealer.seal(json.dumps(action, ensure_ascii=False, default=str)),
        sealer.seal(json.dumps(undo or {}, ensure_ascii=False, default=str)), status, result[:500], basis,
        actions.targets(action, title), exec_ or {}, atype_of(action), sealer.seal(detail[:3000]) if detail else "",
        sealer.seal(did.strip()[:200]) if did and did.strip() else "",
        sealer.seal(json.dumps(evidence, ensure_ascii=False)) if evidence else "",
        sealer.seal(json.dumps(choices, ensure_ascii=False)) if choices else "", recommend, due, ck)


def dispatch_state(action: dict[str, Any], status: str, execution: dict[str, Any]) -> dict[str, Any]:
    """Legacy rows remain unchanged; absence of evidence is a read-time warning."""
    if isinstance(execution, str):
        try:
            execution = json.loads(execution) if execution else {}
        except ValueError:
            execution = {}
    out = dict(execution or {})
    if action.get("type") == "dispatch" and status == "accepted" and not out.get("verified_by"):
        if not out.get("state"):
            out.update(state="unknown", stored_state=None)
        elif out.get("state") == "done" and out.get("closed_at"):
            out.update(state="needs_review", stored_state="done")
    out["verify_phase"] = action_lifecycle.verify_phase(action, status, out)
    return out


def _sealed_json(r: asyncpg.Record, sealer: Sealer, col: str) -> list[Any]:
    raw = r.get(col)
    if not raw:
        return []
    try:
        v = json.loads(sealer.open(raw) or "[]")
    except ValueError:
        return []
    return v if isinstance(v, list) else []


def _quick_answers(title: str) -> list[dict[str, Any]]:
    # 只补单一动作的正反选择；开放式问题、并列方案交给原来的自由回复。
    match = re.fullmatch(
        r"[\w ·、]{0,30}[，,]?\s*(?:要不要|是否)\s*"
        r"((?:改|补|加|换|留|做|启用|关闭|开启|更新|继续|增加|保留)[\w ·-]{0,16})[？?]?", title.strip(),
    )
    if not match or re.search(r"还是|或者|要不要|是否|怎么|什么|哪个|哪些", match[1]):
        return []
    action = match[1].strip()
    return [{"label": label, "does": "answer", "recommended": False}
            for label in (action, f"这次不{action}")]


def card_options(action: dict[str, Any], choices: list[Any], recommend: int | None, *, decision_title: str = "") -> list[dict[str, Any]]:
    """卡片上的选项：按钮上的字、点了算什么（accept / reject / later / answer）、是不是她推荐的。
    提问的选项是回答（action.options）；建议卡用入库时写明结果的那几个；旧卡片没有的，按动作类型给一个看得出结果的说法。"""
    if action.get("type") == "inquire":
        notes = {n["label"]: n for n in plain.option_notes(action.get("option_notes"))}   # 每个回答选了以后她做什么、直达网址
        opts = [{"label": str(o), "does": "answer", **{k: v for k, v in notes.get(str(o), {}).items() if k != "label"}}
                for o in (action.get("options") or [])[:4] if str(o).strip()]
        if not opts and decision_title:
            return _quick_answers(decision_title)
    elif clean := clean_choices(choices):
        opts = [dict(c) for c in clean]
    else:
        opts = [{"label": ACCEPT_LABELS.get(str(action.get("type") or "none"), "照她说的办"), "does": "accept"}]
        if action.get("type") not in (None, "", "none"):
            opts.append({"label": "不用", "does": "reject"})
    for n, o in enumerate(opts, 1):
        o["recommended"] = recommend == n
    return opts


def can_reopen(mode: str, status: str, action: dict[str, Any]) -> bool:
    """定过但没有执行任何动作的，可以原样放回「等你定」：拒绝的、延后的、没看懂收起来的、管家收起过时的、只是点了「知道了」的。"""
    return mode == "suggested" and (status in ("rejected", "later", "unclear", "expired") or (status == "accepted" and action.get("type") in (None, "", "none")))


def _out(r: asyncpg.Record, sealer: Sealer, today: date) -> dict[str, Any]:
    action = json.loads(sealer.open(r["action"]) or "{}")
    undo = json.loads(sealer.open(r["undo"]) or "{}")
    status = r["status"]
    if status == "later" and r["snooze_until"] and r["snooze_until"] <= today:
        status = "open"
    evidence = [{**e, "text": plain_text(e.get("text"))} for e in _sealed_json(r, sealer, "evidence") if isinstance(e, dict) and e.get("label") and e.get("text")]
    title = plain_text(sealer.open(r["title"]))
    decision_title = title if r["kind"] == "叩问" and not r["key"].startswith(("reach:", "brought:")) else ""
    return {"id": r["id"], "run_id": r["run_id"], "key": r["key"], "mode": r["mode"], "kind": r["kind"], "title": title, "basis": r["basis"],
            "why": plain_text(sealer.open(r["why"])), "action": action, "can_undo": bool(undo) and r["status"] in ("done", "accepted"), "status": status,
            "snooze_until": r["snooze_until"].isoformat() if r["snooze_until"] else None, "result": r["result"],
            "created_at": r["created_at"].isoformat(), "decided_at": r["decided_at"].isoformat() if r["decided_at"] else None, "decided_by": r["decided_by"],
            "revision": fingerprint({"id": r["id"], "title": sealer.open(r["title"]), "why": sealer.open(r["why"]), "action": action}),
            "exec": dispatch_state(action, r["status"], r["exec"] or {}), "declined": list(r["declined"] or []),
            "detail": plain_text(sealer.open(r["detail"])) if r.get("detail") else "", "reworded": r.get("reworded") or 0,
            "did": plain_text(sealer.open(r["did"])) if r.get("did") else "", "evidence": evidence,
            "options": card_options(action, _sealed_json(r, sealer, "choices"), r.get("recommend"), decision_title=decision_title) if r["mode"] == "suggested" else [],
            "due": r["due"].isoformat() if r.get("due") else None,
            "concern_key": (r["concern_key"] if "concern_key" in r.keys() else "") or "",
            "can_reopen": can_reopen(r["mode"], status, action) and r["status"] != "open",
            "muted_kind": r["status"] == "rejected" and r.get("reject_reason") == MUTE_REASON}


def fingerprint(item: dict[str, Any]) -> str:
    payload = {k: item.get(k) for k in ("id", "title", "why", "action")}
    return hashlib.sha256(json.dumps(payload, sort_keys=True, ensure_ascii=False, default=str).encode()).hexdigest()


async def get(conn: asyncpg.Connection, sealer: Sealer, item_id: int, today: date) -> dict[str, Any] | None:
    r = await conn.fetchrow("SELECT * FROM butler_items WHERE id=$1", item_id)
    return _out(r, sealer, today) if r else None


async def pending(conn: asyncpg.Connection, sealer: Sealer, today: date, limit: int = 30) -> list[dict[str, Any]]:
    # 要拍板的在前，纯提醒（kind=提醒、charge-big:*）在后；同一档里有期限的越近越前，其余新的在前。
    rows = await conn.fetch(
        f"""SELECT * FROM butler_items WHERE mode='suggested' AND {OPEN_SQL}
            ORDER BY CASE WHEN {INFORMATIONAL_SQL} THEN 1 ELSE 0 END, due NULLS LAST, id DESC LIMIT $2""",
        today, limit)
    return [_out(r, sealer, today) for r in rows]


async def recent(conn: asyncpg.Connection, sealer: Sealer, today: date, days: int = 7, limit: int = 50, run_id: int | None = None) -> list[dict[str, Any]]:
    """最近做过的事和拍过板的建议，新到旧。"""
    if run_id is not None:
        rows = await conn.fetch("SELECT * FROM butler_items WHERE run_id=$1 OR id IN (SELECT item_id FROM butler_chat_items WHERE run_id=$1) ORDER BY id", run_id)
    else:
        rows = await conn.fetch(
            f"""SELECT * FROM butler_items WHERE created_at > now() - make_interval(days => $2) AND NOT (mode='suggested' AND {OPEN_SQL})
                ORDER BY coalesce(decided_at, created_at) DESC LIMIT $3""", today, days, limit)
    return [_out(r, sealer, today) for r in rows]


async def inflight(conn: asyncpg.Connection, sealer: Sealer, today: date, limit: int = 20) -> list[dict[str, Any]]:
    """已经交出去、还没有结果的：正在执行的，派给 agent 还没做完的。首页「管家和 agent 在做」用。"""
    rows = await conn.fetch(
        """SELECT * FROM butler_items WHERE status='running' OR (status='accepted' AND (
             exec->>'state' IN ('queued', 'running', 'sent', 'needs_review') OR exec->>'state' IS NULL
             OR (exec->>'state'='done' AND exec ? 'closed_at' AND NOT (exec ? 'verified_by'))))
           ORDER BY decided_at DESC NULLS LAST""")
    out = [_out(r, sealer, today) for r in rows]
    return [r for r in out if r["status"] == "running" or r["action"].get("type") == "dispatch"][:limit]


async def verify_dispatch(conn: asyncpg.Connection, env: actions.Env, item_id: int, outcome: str, evidence: str, who: Principal) -> dict[str, Any]:
    if who.kind != "owner":
        raise ItemError("派活验收只能由本人确认")
    evidence = evidence.strip()
    if outcome not in ("done", "cancelled", "failed") or not evidence or len(evidence) > 1000:
        raise ItemError("选择完成、取消或失败，并填写核验依据（1–1000 字）")
    async with conn.transaction():
        r = await conn.fetchrow("SELECT * FROM butler_items WHERE id=$1 FOR UPDATE", item_id)
        if r is None:
            raise ItemError("没有这一条")
        action = json.loads(env.sealer.open(r["action"]) or "{}")
        state = dispatch_state(action, r["status"], r["exec"] or {}).get("state")
        by_auto = (r["exec"] or {}).get("verified_by") in ("butler", "program", "devloop")
        if action.get("type") != "dispatch" or r["status"] not in ("accepted", "done") or (
                state not in ("queued", "running", "sent", "needs_review", "unknown") and not by_auto):
            raise ItemError("这一条不是待核验的派活，或已验收")
        # Evidence may contain private details, so keep it in the encrypted action, not exec.
        # 助手或程序核实过的，本人还能改判（2026-11-09：自动核实省心，但用户保留最终说了算）
        action["verification"] = {"outcome": outcome, "evidence": evidence, "by": who.actor}
        next_status = "done" if (r["status"] == "done" and outcome == "done") else "accepted"
        await conn.execute(
            """UPDATE butler_items SET status=$5, action=$2, exec=exec || jsonb_build_object(
                 'state', $3::text, 'verified_by', $4::text, 'verified_at', now()) WHERE id=$1""",
            item_id, env.sealer.seal(json.dumps(action, ensure_ascii=False)), outcome, who.actor, next_status,
        )
        return await get(conn, env.sealer, item_id, env.today)


BUTLER_VERIFY_OUTCOMES = ("done", "failed", "cancelled", "unclear")


async def _dispatch_receipt(conn, action, execution, *, item_id: int | None = None, sealer: Sealer | None = None) -> str | None:
    """尽量顺手附记独立回执（部署 SHA、文件哈希探针、只读报告）；拿不到回执时返回 None，不再卡死非箱庭或自定义核验的结案。"""
    if (action.get("project") == "箱庭" and execution.get("deliverable_state") == "deployed"):
        expected = str(execution.get("deployed_sha") or "")
        try:
            live = (release_watch.APP_DIR / ".deployed-revision").read_text().strip()
        except OSError:
            live = ""
        if re.fullmatch(r"[0-9a-f]{8,40}", live) and re.fullmatch(r"[0-9a-f]{8,40}", expected):
            if expected.startswith(live) or live.startswith(expected):
                return f"目标环境箱庭：版本 {live} 与本单发布版本 {expected} 一致"
            newer = await conn.fetchval(
                """SELECT 1 FROM dev_deliverables
                   WHERE project='箱庭' AND state IN ('deployed','merged') AND deployed_sha <> ''
                     AND deployed_sha <> $1
                     AND (deployed_sha LIKE $2 || '%' OR $2 LIKE deployed_sha || '%')
                   LIMIT 1""",
                expected, live,
            )
            if newer:
                return f"目标环境箱庭已推进至较新版本 {live}（本单发布版本 {expected} 已被后续上线覆盖）"
            return f"目标环境箱庭当前版本 {live}（本单原发布版本 {expected}，期间已有其他提交上线）"
    raw = hands.extract_verify_spec(action, execution)
    if raw:
        try:
            spec = hands.validate_verify_spec(raw)
        except hands.VerifySpecError:
            spec = None
        if spec and all(c["type"] == "file_sha256" and c["exists"] and c["sha256"] for c in spec["checks"]):
            ok, checks = await hands.run_verify_probes(conn, spec)
            if ok:
                return "；".join(c["detail"] for c in checks)
    eff_mode = str(execution.get("mode") or action.get("mode") or "").strip().lower()
    if eff_mode in hands.READONLY_MODES and item_id is not None and sealer is not None:
        rep = await conn.fetchrow(
            "SELECT id, hand, mode, body FROM hand_reports WHERE item_id=$1 ORDER BY id DESC LIMIT 1",
            int(item_id),
        )
        if rep is not None:
            body = (sealer.open(rep["body"]) or "").strip()
            if body and not hands.is_failure_report(body):
                return f"只读报告 #{rep['id']}（{rep['hand'] or 'hand'}/{rep['mode'] or eff_mode}，{len(body)} 字）已落盘核对"
    return None


def verify_text(it: dict[str, Any]) -> str:
    """交给「核实派活」任务的说明：哪一件、已知的执行元数据。"""
    ex = {k: v for k, v in (it.get("exec") or {}).items() if k in ("state", "event", "hand", "via", "sent_at", "closed_at", "next", "stored_state")}
    return f"派活 #{it['id']}「{it['title']}」。已知执行情况：{json.dumps(ex, ensure_ascii=False, default=str)}"


async def butler_verify_dispatch(
    conn: asyncpg.Connection,
    env: actions.Env,
    item_id: int,
    outcome: str,
    summary: str,
    evidence: str,
    *,
    evidence_class: str | None = None,
    refs: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """助手自己核实一件派活并记下结论（本人仍可随时改判）。"""
    summary = (summary or "").strip()[:200]
    evidence = (evidence or "").strip()[:4000]
    if outcome not in BUTLER_VERIFY_OUTCOMES:
        raise ItemError("outcome 只能是 done、failed、cancelled、unclear")
    if not summary:
        raise ItemError("summary 不能为空")
    explicit_class = (evidence_class or "").strip().lower() or None
    eclass = action_lifecycle.infer_evidence_class(evidence, explicit_class)
    clean_refs = [r for r in (refs or []) if isinstance(r, dict) and r.get("kind")][:12]
    if outcome == "done" and any("item_id" in ref and str(ref["item_id"]) != str(item_id) for ref in clean_refs):
        raise ItemError("引用的是另一张派活单的回执")
    async with conn.transaction():
        r = await conn.fetchrow("SELECT * FROM butler_items WHERE id=$1 FOR UPDATE", item_id)
        if r is None:
            raise ItemError("没有这一条")
        action = json.loads(env.sealer.open(r["action"]) or "{}")
        state = dispatch_state(action, r["status"], r["exec"] or {}).get("state")
        execution = r["exec"] or {}
        deployed_result = (r["status"] == "done" and state == "done"
                           and execution.get("verified_by") == "devloop"
                           and execution.get("deliverable_state") in ("deployed", "reverted", "discarded"))
        previous = action.get("verification") or {}
        correcting_self = (execution.get("verified_by") == "butler" and previous.get("by") == "butler"
                           and r["status"] in ("accepted", "done") and outcome != "unclear")
        if correcting_self and outcome == previous.get("outcome") == "done" and previous.get("receipt"):
            cur_receipt = await _dispatch_receipt(conn, action, execution, item_id=item_id, sealer=env.sealer)
            if cur_receipt and previous["receipt"] == cur_receipt:
                return await get(conn, env.sealer, item_id, env.today)
        pending = r["status"] == "accepted" and state in ("queued", "running", "sent", "needs_review", "unknown")
        if r["status"] == "accepted" and state == "ready_for_merge" and outcome in ("unclear", "failed", "cancelled"):
            pending = True
        if execution.get("verify_phase") == "verifying":
            pending = True
        if action.get("type") != "dispatch" or not (pending or deployed_result or correcting_self):
            raise ItemError("这一条不是待核验的派活，或已验收")
        receipt = None
        if outcome == "done":
            if not evidence:
                raise ItemError("请填写实际检查依据")
            receipt = await _dispatch_receipt(conn, action, execution, item_id=item_id, sealer=env.sealer)
            if not explicit_class:
                eclass = "external_state"
        # 改判与原始证据在同一事务留痕，不能把自己的误判覆盖到查不到。
        await conn.execute(
            "INSERT INTO row_history(tbl,row_id,op,actor,before) VALUES ('butler_items',$1,'update','butler:verify',$2)",
            item_id, domains._snapshot(r),
        )
        action["verification"] = {
            "outcome": outcome,
            "summary": summary,
            "evidence": evidence,
            "by": "butler",
            "evidence_class": eclass,
        }
        if clean_refs:
            action["verification"]["refs"] = clean_refs
        if receipt:
            action["verification"]["receipt"] = receipt
        if deployed_result or (correcting_self and execution.get("deliverable_state")):
            action["verification"]["deployed_sha"] = execution.get("deployed_sha")
            action["verification"]["revert_sha"] = execution.get("revert_sha")
            action["verification"]["deliverable_state"] = execution.get("deliverable_state")
        phase = "success" if outcome == "done" else ("fail" if outcome in ("failed", "cancelled") else "pending_verify")
        if outcome == "unclear":
            await conn.execute(
                """UPDATE butler_items SET action=$2, exec=(exec - 'verify_attempt_id' - 'verify_inbox_id')
                   || jsonb_build_object('checked_by', 'butler', 'checked_at', now(),
                      'verify_phase', 'pending_verify', 'verify_started_at', null) WHERE id=$1""",
                item_id, env.sealer.seal(json.dumps(action, ensure_ascii=False)))
        else:
            await conn.execute(
                """UPDATE butler_items SET action=$2, status=$4,
                       exec=(exec - 'verify_attempt_id' - 'verify_inbox_id') || jsonb_build_object(
                     'state', $3::text, 'verified_by', 'butler', 'verified_at', now(),
                     'checked_by', 'butler', 'checked_at', now(),
                     'verify_phase', $5::text, 'verify_started_at', null, 'has_receipt', $6::boolean) WHERE id=$1""",
                item_id, env.sealer.seal(json.dumps(action, ensure_ascii=False)), outcome,
                "accepted" if (deployed_result or correcting_self) and outcome == "failed" else r["status"],
                phase, bool(receipt))
        # 意图写回：核验结果进挂念；学习效果回看进 lesson_outcomes（若有 lesson 键）
        ck = str(r.get("concern_key") or action.get("concern_key") or "").strip()
        if ck and _verify_concern_hook is not None:
            try:
                await _verify_concern_hook(
                    conn, env.sealer, concern_key=ck, outcome=outcome, summary=summary,
                    evidence=evidence, item_id=item_id, now=datetime.now(timezone.utc),
                    evidence_class=eclass,
                )
            except Exception:  # noqa: BLE001 — 写回失败不回滚核验
                pass
        lesson_key = str(action.get("lesson_key") or "").strip()
        if lesson_key.startswith("lesson:") and outcome in ("done", "failed", "cancelled", "unclear"):
            try:
                await conn.execute(
                    """INSERT INTO lesson_outcomes(lesson_key, item_id, project, outcome, note)
                       VALUES ($1, $2, $3, $4, $5)""",
                    lesson_key[:120], item_id, str(action.get("project") or "")[:120], outcome, summary[:400],
                )
            except Exception:  # noqa: BLE001
                pass
        return await get(conn, env.sealer, item_id, env.today)


async def attach_verify_spec(
    conn: asyncpg.Connection,
    item_id: int,
    verify_spec: Any,
    *,
    repo_root: Any = None,
    allowed_roots: Any = None,
    allowed_hosts: Any = None,
) -> dict[str, Any]:
    """为一条派活挂载确定性验收契约 verify_spec（挂载前先跑安全白名单校验）。"""
    try:
        clean_spec = hands.validate_verify_spec(
            verify_spec, repo_root=repo_root, allowed_roots=allowed_roots, allowed_hosts=allowed_hosts
        )
    except hands.VerifySpecError as exc:
        raise ItemError(str(exc)) from exc
    async with conn.transaction():
        r = await conn.fetchrow("SELECT * FROM butler_items WHERE id=$1 FOR UPDATE", item_id)
        if r is None:
            raise ItemError("没有这一条")
        if r["kind"] != "派活" and not str(r["key"] or "").startswith("dispatch"):
            raise ItemError("只有派活能挂载 verify_spec")
        await conn.execute(
            "INSERT INTO row_history(tbl, row_id, op, actor, before) VALUES ('butler_items', $1, 'update', $2, $3)",
            item_id, hands.PROGRAM_ACTOR, domains._snapshot(r),
        )
        await conn.execute(
            "UPDATE butler_items SET exec = exec || jsonb_build_object('verify_spec', $2::jsonb) WHERE id=$1",
            item_id, clean_spec,
        )
    return clean_spec


async def program_verify_dispatch(
    conn: asyncpg.Connection,
    env: actions.Env,
    item_id: int,
    *,
    verify_spec: Any = None,
    repo_root: Any = None,
    allowed_roots: Any = None,
    allowed_hosts: Any = None,
    http_transport: Any = None,
    python_exe: str | None = None,
    _tx_hook: Any = None,
) -> dict[str, Any]:
    """ACT-304：对已收到执行手回报且带 verify_spec 的派活运行确定性程序自动验收。
    全部探针通过时，在单事务内写 row_history、置 status='done'、exec->>'verified_by'='program'；
    任一未过则保持 status='accepted'、置 exec->>'state'='needs_review' 并写明失败断言。"""
    r = await conn.fetchrow("SELECT id, kind, key, status, action, exec FROM butler_items WHERE id=$1", item_id)
    if r is None:
        raise ItemError("没有这一条")
    action = json.loads(env.sealer.open(r["action"]) or "{}") if r["action"] else {}
    ex = r["exec"] or {}
    if not (r["kind"] == "派活" or str(r["key"] or "").startswith("dispatch") or action.get("type") == "dispatch"):
        raise ItemError("这一条不是派活")
    if r["status"] not in ("accepted", "done"):
        raise ItemError("这一条还不是已派发的派活")
    has_report = bool(ex.get("reported_at")) or bool(
        await conn.fetchval("SELECT 1 FROM hand_reports WHERE item_id=$1 LIMIT 1", item_id)
    )
    if not has_report:
        raise ItemError("这件派活还没有收到执行手交回的报告，不能程序验收")
    raw_spec = verify_spec if verify_spec is not None else hands.extract_verify_spec(action, ex)
    if raw_spec is None:
        raise ItemError("这件派活没有声明 verify_spec 验收契约")
    settled = await hands._settle_dispatch_verification(
        conn,
        env.sealer,
        item_id,
        raw_spec,
        nenrin=env.nenrin,
        repo_root=repo_root,
        allowed_roots=allowed_roots,
        allowed_hosts=allowed_hosts,
        http_transport=http_transport,
        python_exe=python_exe,
        _tx_hook=_tx_hook,
    )
    return {**settled, "item": await get(conn, env.sealer, item_id, env.today)}


async def reclaim_stale_verify_leases(conn: asyncpg.Connection, *, older_than_minutes: int | None = None) -> int:
    """超时/断线/重启后：把卡在 verifying 且租约过期的派活收回 pending_verify，并取消其过期核验 inbox。"""
    minutes = int(older_than_minutes or action_lifecycle.VERIFY_LEASE_MINUTES)
    rows = await conn.fetch(
        """SELECT id, exec FROM butler_items
           WHERE status='accepted' AND coalesce(exec->>'verified_by', '') = ''
             AND exec->>'verify_phase' = 'verifying'
             AND (
               exec->>'verify_started_at' IS NULL
               OR (exec->>'verify_started_at')::timestamptz < now() - make_interval(mins => $1)
             )
           ORDER BY id LIMIT 50""",
        minutes,
    )
    n = 0
    for r in rows:
        ex = r["exec"] or {}
        inbox_id = ex.get("verify_inbox_id")
        async with conn.transaction():
            await conn.execute(
                """UPDATE butler_items SET exec = (exec - 'verify_attempt_id' - 'verify_inbox_id')
                   || jsonb_build_object('verify_phase', 'pending_verify', 'verify_started_at', null)
                   WHERE id=$1 AND coalesce(exec->>'verified_by','') = ''""",
                r["id"],
            )
            if inbox_id:
                try:
                    iid = int(inbox_id)
                except (TypeError, ValueError):
                    iid = None
                if iid is not None:
                    await conn.execute(
                        """UPDATE nijika_inbox SET bridge_status='cancelled', updated_at=now()
                           WHERE id=$1 AND bridge_status IN ('pending','claimed')
                             AND task_kind IN ('scheduled_job','verify')""",
                        iid,
                    )
        n += 1
    return n


async def needs_verify(conn: asyncpg.Connection, env: actions.Env, limit: int = 2, recheck_hours: int = 48) -> list[dict[str, Any]]:
    """该让助手自动核实的派活：已采纳、状态还悬着（unknown / needs_review），且 recheck_hours 内没核实过（查不清的隔两天再查，免得天天花额度）。
    若桥接队列里已有同一派活的待认领/执行中回叫或核验单，或刚收到回报已有回叫入队，则不重复抢发定时 verify。
    4A：先收回过期 verifying 租约，再挑 pending_verify。"""
    await reclaim_stale_verify_leases(conn)
    # 「unknown / needs_review」有一部分是读的时候由 dispatch_state 推出来的，库里没有，所以先粗选再用同一个函数判断
    rows = await conn.fetch(
        """SELECT b.id FROM butler_items b
           WHERE b.status='accepted' AND coalesce(b.exec->>'verified_by', '') = ''
             AND coalesce(b.exec->>'verify_phase', '') <> 'verifying'
             AND (b.exec->>'checked_at' IS NULL OR (b.exec->>'checked_at')::timestamptz < now() - make_interval(hours => $1))
             AND NOT EXISTS (
                 SELECT 1 FROM nijika_inbox ni
                 WHERE ni.bridge_status IN ('pending', 'claimed')
                   AND (
                       ni.payload->'context'->>'item_id' = b.id::text
                       OR ni.payload->>'item_id' = b.id::text
                       OR ni.payload->'context'->>'slot' = ('item-' || b.id::text)
                   )
             )
             AND NOT (
                 b.exec->>'reported_at' IS NOT NULL
                 AND (b.exec->>'reported_at')::timestamptz > now() - interval '10 minutes'
                 AND EXISTS (
                     SELECT 1 FROM nijika_inbox ni2
                     WHERE ni2.task_kind = 'hand_callback'
                       AND ni2.payload->'context'->>'item_id' = b.id::text
                       AND ni2.created_at > now() - interval '15 minutes'
                 )
             )
           ORDER BY b.decided_at NULLS LAST, b.id LIMIT 200""", recheck_hours)
    out = []
    for r in rows:
        it = await get(conn, env.sealer, r["id"], env.today)
        phase = (it or {}).get("exec", {}).get("verify_phase")
        if it and it["action"].get("type") == "dispatch" and (
            it["exec"].get("state") in ("unknown", "needs_review") or phase == "pending_verify"
        ):
            out.append(it)
        if len(out) >= limit:
            break
    return out


async def decide(conn: asyncpg.Connection, env: actions.Env, item_id: int, decision: str, who: Principal, only: list[int] | None = None, until: date | None = None,
                 expected_revision: str | None = None, reason: str = "") -> dict[str, Any]:
    """本人对一条建议拍板：accept 执行它，reject 记下（90 天不再提），later 7 天后再问。
    批量结案（close_nexts）可以只采纳其中几条：only 是要的那几条待办编号，没勾的不写。"""
    if decision not in ("accept", "reject", "later"):
        raise ItemError("只能是 accept、reject、later")
    async with conn.transaction():
        r = await conn.fetchrow("SELECT * FROM butler_items WHERE id=$1 FOR UPDATE", item_id)
        if r is None:
            raise ItemError("没有这一条")
        if r["mode"] != "suggested" or not (r["status"] == "open" or (r["status"] == "later")):
            raise ItemError("这一条已经定过了")
        if expected_revision and _out(r, env.sealer, env.today)["revision"] != expected_revision:
            raise ItemError("建议内容已变化，请重新查看后确认")
        if until is not None and until <= env.today:
            raise ItemError("延后日期必须晚于今天")
        if decision == "reject":
            if reason and reason not in REJECT_REASONS:
                raise ItemError(f"拒绝原因只能是：{'、'.join(REJECT_REASONS)}")
            await conn.execute("UPDATE butler_items SET status='rejected', declined=targets, decided_at=now(), decided_by=$2, reject_reason=$3 WHERE id=$1", item_id, who.actor, reason or "")
            return await get(conn, env.sealer, item_id, env.today)  # type: ignore[return-value]
        if decision == "later":
            await conn.execute("UPDATE butler_items SET status='later', snooze_until=$2, decided_at=now(), decided_by=$3 WHERE id=$1",
                               item_id, until or env.today + timedelta(days=LATER_DAYS), who.actor)
            return await get(conn, env.sealer, item_id, env.today)  # type: ignore[return-value]
        action = json.loads(env.sealer.open(r["action"]) or "{}")
        if only is not None and action.get("type") == "close_nexts":
            action["items"] = [it for it in action.get("items", []) if it.get("id") in set(only)]
            if not action["items"]:
                raise ItemError("一条都没勾；都不要就点「不用」")
        if only is not None and action.get("type") == "write_facts":  # 这一种按序号勾
            action["facts"] = [f for f in action.get("facts", []) if f.get("n") in set(only)]
            if not action["facts"]:
                raise ItemError("一条都没勾；都不要就点「不用」")
        a = actions.parse(action)
        if a["type"] == "invite" and (who.kind != "owner" or who.via == "chat"):   # 聊天里替用户采纳不行：码会经过模型
            raise ItemError("邀请码只能你本人在网页的卡片上点采纳才生成")
        dropped = sorted(set(r["targets"]) - set(actions.targets(a)))  # 批量里没勾的那几项：算拒绝
        await conn.execute("UPDATE butler_items SET status='running', declined=$2, decided_at=now(), decided_by=$3 WHERE id=$1",
                           item_id, dropped, who.actor)
    secret: dict[str, Any] = {}

    async def execute_and_receipt():
        try:
            # Savepoint rolls back a rejected local action before writing its failure receipt.
            async with conn.transaction() if a["type"] in actions.LOCAL else nullcontext():
                result, undo, ex = await actions.execute(conn, env, a, who, ref=str(item_id))
            status = "partial" if ex.get("state") == "partial" else "accepted"
        except (actions.ActionError, domains.Invalid) as exc:
            result, undo, ex, status = f"没办成：{exc}", {}, {"state":"failed"}, "failed"
        if actions.SECRET in ex:   # 邀请码这类：只回给这一次的网页请求，不进库
            secret.update(ex.pop(actions.SECRET))
        await conn.execute("UPDATE butler_items SET status=$2, result=$3, undo=$4, exec=$5 WHERE id=$1 AND status='running'",
                           item_id, status, result[:500], env.sealer.seal(json.dumps(undo, ensure_ascii=False, default=str)), ex)
        return ex
    if a["type"] in actions.LOCAL:
        async with conn.transaction():
            await conn.fetchrow("SELECT id FROM butler_items WHERE id=$1 FOR UPDATE", item_id)
            ex = await execute_and_receipt()
    else:
        ex = await execute_and_receipt()
    if ex.get("goal"):  # 目标提交以后再写年轮；没写成的跟进循环会重试，页面上看得到
        await goal_sync.push(conn, env.nenrin, ex["goal"], env.today.isoformat())
    out = await get(conn, env.sealer, item_id, env.today)
    if secret and out is not None:
        out = {**out, actions.SECRET: secret}
    return out  # type: ignore[return-value]


REWORD_MAX = 2   # 「没看懂」最多改写两次；第三次就先收起来（unclear），不算拒绝


def what_text(action: dict[str, Any]) -> str:
    """给改写模型看的「点了采纳会做什么」，只要大意。"""
    t = action.get("type")
    if t == "close_nexts":
        return "；".join(f"{actions.OUTCOMES.get(it.get('outcome'), '')}：{it.get('text', '')[:80]}" for it in action.get("items", [])[:8])
    if t == "write_facts":
        return "；".join(f.get("text", "")[:80] for f in action.get("facts", [])[:8])
    if t == "dispatch":
        return "交给 agent 去做：" + str(action.get("task") or "")[:300]
    if t in ("add", "update"):
        return f"{'加' if t == 'add' else '改'}一条{action.get('collection')}：" + json.dumps(action.get("data") or {}, ensure_ascii=False)[:300]
    if t == "schedule_add":
        when = str(action.get("date") or "")
        if action.get("time"):
            when += " " + str(action["time"])
        return f"写进日程：{when} {action.get('title') or ''}"[:300]
    if t == "schedule_update":
        changes = "，".join(f"{k}={action[k]}" for k in ("title", "date", "time", "end", "location", "note") if k in action)
        return f"改日程里的一件：{changes}"[:300]
    if t == "schedule_delete":
        return "从日程里删掉一件"
    if t == "login_help":
        return f"请他在她的屏幕上登录 {action.get('site') or ''}，登好她接着做：{action.get('resume') or ''}"[:300]
    if t == "routine_add":
        return f"定期做：{'、'.join(action.get('times') or [])} {action.get('title') or ''}"[:300]
    if t == "inquire":
        return "想问你：" + "、".join(action.get("options") or [])
    return ""


async def unclear(conn: asyncpg.Connection, env: actions.Env, item_id: int, who: Principal, cfg: Any, transport=None) -> dict[str, Any]:
    """用户点「没看懂」：不算拒绝。改写成大白话（原来的写法挪进依据）；改写过两次还没看懂，就先收起来（unclear），同样不算拒绝。"""
    r = await conn.fetchrow("SELECT * FROM butler_items WHERE id=$1", item_id)
    if r is None:
        raise ItemError("没有这一条")
    if r["mode"] != "suggested" or r["status"] not in ("open", "later"):
        raise ItemError("这一条已经定过了")
    title, why = env.sealer.open(r["title"]), env.sealer.open(r["why"])
    action = json.loads(env.sealer.open(r["action"]) or "{}")
    old_detail = env.sealer.open(r["detail"]) if r["detail"] else ""
    if r["reworded"] >= REWORD_MAX:
        await conn.execute("UPDATE butler_items SET status='unclear', decided_at=now(), decided_by=$2, result=$3 WHERE id=$1 AND status IN ('open', 'later')",
                           item_id, who.actor, "改写过两次还是没看懂，先收起来了；不算拒绝，以后管家可以换个方式再提")
        return await get(conn, env.sealer, item_id, env.today)  # type: ignore[return-value]
    try:
        new = await plain.reword(cfg, kind=r["kind"], title=title, why=why, what=what_text(action), question=action.get("type") == "inquire", transport=transport)
    except LLMError as exc:
        raise ItemError(f"这会儿没改写成（{str(exc)[:120]}）；可以先点「以后再说」") from exc
    detail = f"原来的写法：{title}\n{why}" + (f"\n\n{old_detail}" if old_detail else "")
    async with conn.transaction():
        n = await conn.execute(
            "UPDATE butler_items SET title=$2, why=$3, detail=$4, reworded=reworded+1, status='open', snooze_until=NULL WHERE id=$1 AND status IN ('open', 'later') AND reworded=$5",
            item_id, env.sealer.seal(new["title"]), env.sealer.seal(new["why"]), env.sealer.seal(detail[:3000]), r["reworded"])
        if n != "UPDATE 1":
            raise ItemError("这一条刚被处理过，刷新看看")
    return await get(conn, env.sealer, item_id, env.today)  # type: ignore[return-value]


async def butler_withdraw_item(conn: asyncpg.Connection, sealer: Sealer, item_id: int, reason: str, today: date) -> dict[str, Any]:
    """助手自行收起过时或误发的待定建议卡（不执行任何动作、不污染用户拒绝率，本人仍可一键放回）。"""
    clean_reason = (reason or "").strip()
    if not clean_reason or len(clean_reason) > 500:
        raise ItemError("收起建议需要填写 1–500 字的原因")
    async with conn.transaction():
        r = await conn.fetchrow("SELECT * FROM butler_items WHERE id=$1 FOR UPDATE", item_id)
        if r is None:
            raise ItemError("没有这一条")
        if r["mode"] != "suggested" or r["status"] not in ("open", "later"):
            raise ItemError("只能收起还在待定或延后的建议卡")
        action = json.loads(sealer.open(r["action"]) or "{}")
        if action.get("type") in ("dev_merge", "dev_revise", "dev_revert", "dev_discard", "invite"):
            raise ItemError("编程交付卡与邀请码必须由本人处理，管家不能自行收起")
        await conn.execute(
            "INSERT INTO row_history(tbl, row_id, op, actor, before) VALUES ('butler_items', $1, 'update', 'butler:withdraw', $2)",
            item_id, domains._snapshot(r),
        )
        await conn.execute(
            "UPDATE butler_items SET status='expired', snooze_until=NULL, decided_at=now(), decided_by='butler', result=$2 WHERE id=$1",
            item_id, f"助手已收起：{clean_reason}"[:500],
        )
        return await get(conn, sealer, item_id, today)  # type: ignore[return-value]


async def reply(conn: asyncpg.Connection, env: actions.Env, item_id: int, answer: str, who: Principal, expected_revision: str | None = None) -> dict[str, Any]:
    """保存回答；不把收到回答等同于业务动作已完成。"""
    ans = (answer or "").strip()
    if not ans or len(ans) > 1000:
        raise ItemError("回答不能为空且不超过 1000 字")
    async with conn.transaction():
        r = await conn.fetchrow("SELECT * FROM butler_items WHERE id=$1 FOR UPDATE", item_id)
        if r is None:
            raise ItemError("没有这一条")
        if r["mode"] != "suggested" or r["status"] not in ("open", "later"):
            raise ItemError("这一条已经回答或定过了")
        if expected_revision and _out(r, env.sealer, env.today)["revision"] != expected_revision:
            raise ItemError("问题内容已变化，请重新查看后回答")
        action = json.loads(env.sealer.open(r["action"]) or "{}")
        if action.get("type") != "inquire":
            raise ItemError("只有提问可以回答")
        action["answer"] = ans
        await conn.execute(
            "UPDATE butler_items SET status='accepted', result=$2, decided_at=now(), decided_by=$3, exec=$4, action=$5 WHERE id=$1",
            item_id, "回答已收到，归档结果见对话", who.actor, {"state": "answered"},
            env.sealer.seal(json.dumps(action, ensure_ascii=False)),
        )
    return await get(conn, env.sealer, item_id, env.today)  # type: ignore[return-value]


async def undo(conn: asyncpg.Connection, env: actions.Env, item_id: int, who: Principal) -> dict[str, Any]:
    async with conn.transaction():
        r = await conn.fetchrow("SELECT * FROM butler_items WHERE id=$1 FOR UPDATE", item_id)
        if r is None:
            raise ItemError("没有这一条")
        action = json.loads(env.sealer.open(r["action"]) or "{}")
        if can_reopen(r["mode"], r["status"], action):
            # 没执行过任何动作的决定（不用、以后再说、知道了）：撤销就是原样放回「等你定」，连同「这类别再问」一起收回
            await conn.execute(
                """UPDATE butler_items SET status='open', snooze_until=NULL, declined='{}', decided_at=NULL, decided_by=NULL, reject_reason='', result=''
                   WHERE id=$1""", item_id)
            return await get(conn, env.sealer, item_id, env.today)  # type: ignore[return-value]
        if r["status"] not in ("done", "accepted"):
            raise ItemError("这一条没有可撤销的")
        try:
            result = await actions.undo(conn, env, json.loads(env.sealer.open(r["undo"]) or "{}"))
        except actions.ActionError as exc:
            raise ItemError(str(exc)) from exc
        await conn.execute("UPDATE butler_items SET status='undone', result=$2, decided_at=now(), decided_by=$3 WHERE id=$1",
                           item_id, f"撤销了：{result}"[:500], who.actor)
    return await get(conn, env.sealer, item_id, env.today)  # type: ignore[return-value]


async def evals(conn: asyncpg.Connection, sealer: Sealer, days: int = 30, limit: int = 500) -> list[dict[str, Any]]:
    """评估集：最近几轮的任务原话、调过哪些工具、提了什么、用户怎么定的（含拒绝原因）、最后回复。脱密后给离线评估用，不含工具返回的原文。"""
    runs = await conn.fetch("""SELECT id, job, trigger, model, status, steps, tokens_in, tokens_out, input, summary, transcript, started_at
                               FROM butler_runs WHERE started_at > now() - make_interval(days => $1) ORDER BY id DESC LIMIT $2""", days, limit)
    out = []
    for r in runs:
        tools_called: list[str] = []
        task = ""
        raw = sealer.open(r["transcript"]) if r["transcript"] else ""
        try:
            msgs = json.loads(raw) if raw and not raw.endswith("…（截断）") else []
        except json.JSONDecodeError:
            msgs = []
        for m in msgs:
            if m.get("role") == "user" and not task:
                task = str(m.get("content") or "")[:2000]
            for tc in m.get("tool_calls") or []:
                fn = tc.get("function") or {}
                if fn.get("name"):
                    tools_called.append(fn["name"])
        its = await conn.fetch("SELECT kind, atype, mode, status, title, reject_reason FROM butler_items WHERE run_id=$1 ORDER BY id", r["id"])
        out.append({"run": r["id"], "job": r["job"], "trigger": r["trigger"], "model": r["model"], "status": r["status"], "steps": r["steps"],
                    "tokens_in": r["tokens_in"], "tokens_out": r["tokens_out"], "started_at": r["started_at"].isoformat(),
                    "input": sealer.open(r["input"]) if r["input"] else "", "task": task, "tools": tools_called,
                    "items": [{"kind": i["kind"], "atype": i["atype"], "mode": i["mode"], "status": i["status"], "title": sealer.open(i["title"]), "reject_reason": i["reject_reason"]} for i in its],
                    "answer": (sealer.open(r["summary"]) if r["summary"] else "")[:3000]})
    return out
