"""虹夏对用户的理解（2026-11-10 用户决定，方案 docs/plans/understand-me-20261110.md 阶段 B）。

- 每条理解是一句话，必须带依据：预期过、写过的话。原话最好，转述意思也可以（用户 2026-11-10：「不一定就非要拿我原文的语句，
  把意思抽出来就可以了」）。对得上原话的记成 talk / journal，对不上的记成 gist（转述）。一条依据都没有的写不进来。
  不把推测固化成用户的身份这件事，靠的是「提议要用户确认才算数」，不再靠逐字核对。
- 状态：proposed（她提的，还没确认，不能当事实用）→ confirmed（预期对）/ corrected（预期不对，留着用户的纠正）/
  dropped（预期别记这个）/ retired（过期了）。
- 理解会过期：「现在在意的事」「近况」「没聊完的话头」14 天没被新的话印证就失效；没人确认的提议 30 天后失效。
- 两层（用户 2026-11-10）：这张表是深层理解，只给虹夏看，留在箱庭；share 是「可以给所有 agent 看」的开关，
  人、健康、钱、亲密这几类程序禁止打开。写进年轮是阶段 D 的事，这里只存开关。"""

from __future__ import annotations

import json
import re
from datetime import date, timedelta
from typing import Any
from zoneinfo import ZoneInfo

import asyncpg

from . import daytalk
from .seal import Sealer

# 类别：名字、允不允许用户打开共享（默认都不共享）、多少天没印证就失效（0 = 不失效）
FACETS: dict[str, tuple[str, bool, int]] = {
    "focus": ("现在在意的事", True, 14),
    "drive": ("什么让用户有劲、什么让用户没劲", True, 0),
    "state": ("近况和状态", True, 14),
    "want": ("想要的、冲动", True, 0),
    "puzzle": ("没想清的事、困惑", True, 0),
    "thread": ("上次没聊完的话头", False, 14),
    "people": ("重要的人", False, 0),
    "health": ("身体", False, 0),
    "money": ("钱", False, 0),
    "intimate": ("亲密", False, 0),
}
OPEN = ("proposed", "confirmed")
VERDICTS = ("confirm", "correct", "drop")
DECIDE_VERDICTS = (*VERDICTS, "confirm_share")   # confirm_share 只走本人网页/API 一步确认并共享，不开放给对话工具 enum
MAX_TEXT, MAX_QUOTE, MAX_QUOTES = 300, 600, 6
PER_DAY = 20
PROPOSED_DAYS = 30
JOURNAL_DAYS = 30        # 依据可以来自最近这么多天的日记
BLOCK_LIMIT = 8000       # W3-3：放宽上下文总长上限，不再截断画像与近况
_BLOCK_FACET_PRIORITY = {"want": 0, "focus": 1, "drive": 2}
# 从旧日记里读出来的理解（2026-11-10 用户决定：「我想要他也能从旧日记里面可以理解我」）。
# 旧日记只能支撑不会过期的类别；同一件事要在相隔一个月以上的两篇日记里都说过才算，只出现一次的是那天的心情。依据可以是原话，也可以是那天日记的意思。
HISTORY_FACETS = tuple(f for f, (_, _, days) in FACETS.items() if days == 0)
HISTORY_APART_DAYS = 30
HISTORY_OPEN_MAX = 8     # 还没确认的最多同时挂这么多条，看完一批再读下一批


class PortraitError(ValueError):
    pass


def _norm(s: str) -> str:
    return re.sub(r"\s+", "", s or "")


async def find_quotes(conn: asyncpg.Connection, sealer: Sealer, quotes: list[str], today: date, tz: ZoneInfo) -> tuple[list[dict[str, Any]], list[str]]:
    """每条引文去用户自己的话里找：今天和昨天在对话里说的，最近 30 天的日记。返回（找到的出处，找不到的引文）。"""
    pool: list[tuple[dict[str, Any], str]] = []
    for d in (today, today - timedelta(days=1)):
        for row in await daytalk.lines(conn, sealer, d, tz):
            pool.append(({"kind": "talk", "date": d.isoformat(), "run_id": row["run_id"]}, _norm(row["text"])))
    for r in await conn.fetch("SELECT id, on_date, body FROM journal WHERE on_date >= $1 ORDER BY on_date DESC, id DESC", today - timedelta(days=JOURNAL_DAYS)):
        pool.append(({"kind": "journal", "date": r["on_date"].isoformat(), "journal_id": r["id"]}, _norm(sealer.open(r["body"]))))
    found, bad = [], []
    for q in quotes:
        nq = _norm(q)
        src = next((s for s, text in pool if nq and nq in text), None)
        if src is None:
            bad.append(q)
        else:
            found.append({"quote": q.strip(), **src})
    return found, bad


async def _others_words(conn: asyncpg.Connection, sealer: Sealer, quotes: list[str], today: date, tz: ZoneInfo) -> list[str]:
    """这些话里哪几句其实是别人说的（同学群里同学的话）。转述用户的意思可以收，把别人的话安到用户头上不行。"""
    theirs: list[str] = []
    for d in (today, today - timedelta(days=1)):
        theirs += [_norm(x["text"]) for x in await daytalk.group_chat(conn, sealer, d, tz) if x.get("who") != "用户"]
    return [q for q in quotes if _norm(q) and any(_norm(q) in t for t in theirs)]


# 父行的 correction 是当时的回执，若对应的新说法后来又被否决，不再作为本人说法投影。
# 旧库无可核对子行时沿用历史回执，不按日期、文字猜关联。调用处父行别名为 p。
CURRENT_CORRECTION_SQL = """CASE WHEN p.status='corrected' AND NOT EXISTS (
    SELECT 1 FROM portrait_items child WHERE child.corrects_id=p.id AND child.status<>'confirmed'
) THEN p.correction END AS correction"""


def reading(r: asyncpg.Record, sealer: Sealer, *, max_chars: int | None = None, include_prior: bool = True) -> str:
    words = sealer.open(r["text"])
    if r.get("prior_text"):
        if not include_prior:
            return f"不要沿用旧判断。他纠正时说：「{words}」。"
        context = f"他纠正了旧判断「{sealer.open(r['prior_text'])}」，当时他说：「{words}」。不要沿用旧判断，也不要补猜他现在的想法。"
        # 旧判断不占用本人新原话的预算。若新原话仍放不下，由检索层按原规则整条跳过。
        if max_chars is not None and len(context) > max_chars:
            return f"不要沿用旧判断。他纠正时说：「{words}」。"
        return context
    return words


def _item(r: asyncpg.Record, sealer: Sealer, *, for_editor: bool = False) -> dict[str, Any]:
    # 编辑面只能回填真正要保存的文字；旧判断及解释仅供上下文理解。
    text = sealer.open(r["text"]) if for_editor else reading(r, sealer)
    out: dict[str, Any] = {"id": r["id"], "facet": r["facet"], "facet_label": FACETS[r["facet"]][0], "basis": r["basis"], "text": text,
                           "quotes": json.loads(sealer.open(r["quotes"]) or "[]"), "status": r["status"], "share": r["share"],
                           "can_share": FACETS[r["facet"]][1] and r["facet"] in SHARE_SLOTS, "in_nenrin": r["nenrin_fact"] is not None, "seen_at": r["seen_at"].isoformat(), "created_at": r["created_at"].isoformat()}
    if r["correction"]:
        out["correction"] = sealer.open(r["correction"])
    return out


async def expire(conn: asyncpg.Connection, today: date) -> int:
    """过期的标成 retired：有时效的类别 14 天没印证；没人确认的提议 30 天。"""
    from . import viewer
    if not viewer.writes_allowed():   # 只读旁观打开页面时不顺手改状态（viewer.py）
        return 0
    n = 0
    for facet, (_, _, days) in FACETS.items():
        if days:
            n += len(await conn.fetch("UPDATE portrait_items SET status='retired', updated_at=now() WHERE facet=$1 AND status = ANY($2::text[]) AND seen_at < $3 RETURNING id",
                                      facet, list(OPEN), today - timedelta(days=days)))
    n += len(await conn.fetch(
        "UPDATE portrait_items SET status='retired', updated_at=now() WHERE status='proposed' AND GREATEST(created_on, seen_at) < $1 RETURNING id",
        today - timedelta(days=PROPOSED_DAYS),
    ))
    return n


def _is_expired_row(r: asyncpg.Record, today: date) -> bool:
    """只读判断一条画像理解是否已超期（不写库；落库 retired 收敛在写操作 propose / 巡检 sync_shared）。"""
    status = r["status"]
    seen_at = r["seen_at"]
    if seen_at is None:
        return False
    seen_d = seen_at.date() if hasattr(seen_at, "date") else seen_at
    if status in OPEN:
        days = FACETS.get(r["facet"], ("", False, 0))[2]
        if days and seen_d < today - timedelta(days=days):
            return True
    if status == "proposed":
        created_on = r["created_on"] if "created_on" in r else None
        created_d = created_on.date() if hasattr(created_on, "date") else created_on
        anchor = max(seen_d, created_d) if created_d is not None else seen_d
        if anchor < today - timedelta(days=PROPOSED_DAYS):
            return True
    return False


async def listing(conn: asyncpg.Connection, sealer: Sealer, today: date, statuses: tuple[str, ...] = OPEN,
                  *, for_editor: bool = False) -> list[dict[str, Any]]:
    rows = await conn.fetch("SELECT * FROM portrait_with_source WHERE status = ANY($1::text[]) ORDER BY (status='confirmed') DESC, seen_at DESC, id DESC", list(statuses))
    return [_item(r, sealer, for_editor=for_editor) for r in rows if not _is_expired_row(r, today)]


async def get(conn: asyncpg.Connection, sealer: Sealer, item_id: int) -> dict[str, Any] | None:
    r = await conn.fetchrow("SELECT * FROM portrait_with_source WHERE id=$1", item_id)
    return _item(r, sealer) if r else None


async def propose(conn: asyncpg.Connection, sealer: Sealer, facet: str, text: str, quotes: list[str], today: date, tz: ZoneInfo, run_id: int | None = None) -> dict[str, Any]:
    """她提一条理解。引文必须在用户自己的话里找得到。一天最多 3 条。"""
    if facet not in FACETS:
        raise PortraitError(f"facet 只能是：{'、'.join(FACETS)}")
    text = (text or "").strip()
    if not text or len(text) > MAX_TEXT:
        raise PortraitError(f"text 要有，不超过 {MAX_TEXT} 字：一句话，一条只说一件事")
    quotes = [q.strip() for q in (quotes or []) if isinstance(q, str) and q.strip()]
    if not 1 <= len(quotes) <= MAX_QUOTES or any(len(q) < 4 or len(q) > MAX_QUOTE for q in quotes):
        raise PortraitError(f"quotes 要 1 到 {MAX_QUOTES} 条，每条 4 到 {MAX_QUOTE} 字：预期过的话，原话最好，转述意思也可以")
    found, bad = await find_quotes(conn, sealer, quotes, today, tz)
    if stolen := await _others_words(conn, sealer, bad, today, tz):
        raise PortraitError("这些话在用户自己说过的话里找不到，是别人说的，不能当成用户的：" + "；".join(f"「{q[:40]}」" for q in stolen[:3]))
    found += [{"quote": q, "kind": "gist", "date": today.isoformat()} for q in bad]      # 对不上原话的算转述，照收
    await expire(conn, today)
    same = _norm(text)
    for r in await conn.fetch("SELECT id, text, status FROM portrait_items WHERE facet=$1 AND status IN ('proposed','confirmed','dropped','corrected')", facet):
        if _norm(sealer.open(r["text"])) == same:
            if r["status"] in ("dropped", "corrected"):
                raise PortraitError("预期过这条不对或别记，不要再提")
            raise PortraitError(f"已经有一样的一条了（#{r['id']}），又被印证就用 portrait_seen")
    rid = await conn.fetchval(
        "INSERT INTO portrait_items(facet, text, quotes, status, seen_at, created_on, run_id) VALUES ($1, $2, $3, 'proposed', $4, $4, $5) RETURNING id",
        facet, sealer.seal(text), sealer.seal(json.dumps(found, ensure_ascii=False)), today, run_id)
    return await get(conn, sealer, rid)  # type: ignore[return-value]


async def history_open(conn: asyncpg.Connection) -> int:
    return int(await conn.fetchval("SELECT count(*) FROM portrait_items WHERE basis='history' AND status='proposed'"))


async def propose_from_history(conn: asyncpg.Connection, sealer: Sealer, facet: str, text: str, quotes: list[Any], today: date) -> dict[str, Any]:
    """从旧日记里提一条理解。至少带一条旧日记依据；只是提议，用户确认前不当事实用。"""
    if facet not in HISTORY_FACETS:
        raise PortraitError(f"旧日记只能支撑这些类别：{'、'.join(HISTORY_FACETS)}；「现在在意的事」「近况」要看最近的话")
    text = (text or "").strip()
    if not text or len(text) > MAX_TEXT:
        raise PortraitError(f"text 要有，不超过 {MAX_TEXT} 字")
    pool = [(r["id"], r["on_date"], _norm(sealer.open(r["body"]))) for r in await conn.fetch("SELECT id, on_date, body FROM journal WHERE on_date IS NOT NULL ORDER BY on_date, id")]
    found: list[dict[str, Any]] = []
    for q in (quotes or [])[:MAX_QUOTES]:
        day, words = (str(q.get("date") or "").strip(), str(q.get("text") or q.get("quote") or "").strip()) if isinstance(q, dict) else ("", str(q or "").strip())
        if not 2 <= len(words) <= MAX_QUOTE:
            continue
        nq = _norm(words)
        on = date.fromisoformat(day) if re.fullmatch(r"\d{4}-\d{2}-\d{2}", day) else None
        exact = next(((jid, d) for jid, d, body in pool if nq in body and (on is None or d == on)), None) or next(((jid, d) for jid, d, body in pool if nq in body), None)
        if exact:
            found.append({"quote": words, "kind": "journal", "date": exact[1].isoformat(), "journal_id": exact[0]})
            continue
        that_day = next((jid for jid, d, _ in pool if d == on), None) if on else None
        if that_day is not None and on is not None:
            found.append({"quote": words, "kind": "gist", "date": on.isoformat(), "journal_id": that_day})
    if not found:
        raise PortraitError("至少要带一条可对应到旧日记的依据（写明日期或摘录）")
    same = _norm(text)
    for r in await conn.fetch("SELECT id, text, status FROM portrait_items WHERE facet=$1 AND status IN ('proposed','confirmed','dropped','corrected')", facet):
        if _norm(sealer.open(r["text"])) == same:
            raise PortraitError("预期过这条不对或别记，不要再提" if r["status"] in ("dropped", "corrected") else f"已经有一样的一条了（#{r['id']}）")
    latest_seen = max(date.fromisoformat(f["date"]) for f in found)
    rid = await conn.fetchval(
        "INSERT INTO portrait_items(facet, text, quotes, status, seen_at, created_on, basis) VALUES ($1, $2, $3, 'proposed', $4, $5, 'history') RETURNING id",
        facet, sealer.seal(text), sealer.seal(json.dumps(found, ensure_ascii=False)), latest_seen, today)
    return await get(conn, sealer, rid)  # type: ignore[return-value]


async def seen(conn: asyncpg.Connection, sealer: Sealer, item_id: int, quotes: list[str], today: date, tz: ZoneInfo) -> dict[str, Any]:
    """已有的一条理解今天又被用户的话印证了：更新日期，把新的原话并进依据。"""
    r = await conn.fetchrow("SELECT * FROM portrait_items WHERE id=$1 FOR UPDATE", item_id)
    if r is None or r["status"] not in OPEN:
        raise PortraitError("这条理解不存在，或者已经失效、被纠正了")
    quotes = [q.strip() for q in (quotes or []) if isinstance(q, str) and q.strip()]
    if not quotes:
        raise PortraitError("要带至少一条印证它的话（原话或意思）")
    found, bad = await find_quotes(conn, sealer, quotes, today, tz)
    if stolen := await _others_words(conn, sealer, bad, today, tz):
        raise PortraitError("这些话在用户自己说过的话里找不到，是别人说的，不能当成用户的：" + "；".join(f"「{q[:40]}」" for q in stolen[:3]))
    found += [{"quote": q, "kind": "gist", "date": today.isoformat()} for q in bad]
    old = json.loads(sealer.open(r["quotes"]) or "[]")
    have = {_norm(x.get("quote", "")) for x in old}
    merged = (old + [f for f in found if _norm(f["quote"]) not in have])[-8:]
    await conn.execute("UPDATE portrait_items SET seen_at=$2, quotes=$3, updated_at=now() WHERE id=$1", item_id, today, sealer.seal(json.dumps(merged, ensure_ascii=False)))
    return await get(conn, sealer, item_id)  # type: ignore[return-value]


async def decide(conn: asyncpg.Connection, sealer: Sealer, item_id: int, verdict: str, words: str, today: date, who: str, *, nenrin: Any = None) -> dict[str, Any]:
    """用户对一条理解的回应：对 / 对并记进年轮 / 不对（带用户自己的说法）/ 别记这个。不对时，用户的说法另存成一条已确认的理解。"""
    if verdict not in DECIDE_VERDICTS:
        raise PortraitError(f"verdict 只能是：{'、'.join(DECIDE_VERDICTS)}")
    words = (words or "").strip()
    async with conn.transaction():
        r = await conn.fetchrow("SELECT * FROM portrait_items WHERE id=$1 FOR UPDATE", item_id)
        if r is None:
            raise PortraitError("这条理解不存在")
        if r["status"] not in OPEN:
            raise PortraitError("这条理解已经失效或处理过了")
        out: dict[str, Any] = {}
        if verdict == "confirm":
            await conn.execute("UPDATE portrait_items SET status='confirmed', seen_at=$2, decided_at=now(), decided_by=$3, updated_at=now() WHERE id=$1", item_id, today, who)
        elif verdict == "confirm_share":
            if who == "owner:chat":
                raise PortraitError("共享给其他 agent 要由本人在页面上点选")
            if not FACETS[r["facet"]][1]:
                raise PortraitError(f"「{FACETS[r['facet']][0]}」这一类不能共享给其他 agent")
            if r["facet"] not in SHARE_SLOTS:
                raise PortraitError(f"「{FACETS[r['facet']][0]}」这一类不共享：只共享在意的事、有劲没劲、近况、想要的")
            await conn.execute(
                "UPDATE portrait_items SET status='confirmed', share=true, seen_at=$2, decided_at=now(), decided_by=$3, updated_at=now() WHERE id=$1",
                item_id, today, who,
            )
        elif verdict == "drop":
            await conn.execute("UPDATE portrait_items SET status='dropped', share=false, decided_at=now(), decided_by=$2, updated_at=now() WHERE id=$1", item_id, who)
        else:
            if not words:
                raise PortraitError("说不对的时候要带用户自己的说法")
            await conn.execute("UPDATE portrait_items SET status='corrected', share=false, correction=$2, decided_at=now(), decided_by=$3, updated_at=now() WHERE id=$1",
                               item_id, sealer.seal(words[:600]), who)
            new_id = await conn.fetchval(
                "INSERT INTO portrait_items(facet, text, quotes, status, seen_at, created_on, decided_at, decided_by, corrects_id) VALUES ($1, $2, $3, 'confirmed', $4, $4, now(), 'owner-said', $5) RETURNING id",
                r["facet"], sealer.seal(words[:MAX_QUOTE]), sealer.seal(json.dumps([{"quote": words[:MAX_QUOTE], "kind": "said", "date": today.isoformat()}], ensure_ascii=False)), today, item_id)
            out["replaced_by"] = new_id
    if nenrin is not None:
        out["nenrin"] = await sync_shared(conn, sealer, nenrin, today)
    return {**(await get(conn, sealer, item_id) or {}), **out}


async def set_share(conn: asyncpg.Connection, sealer: Sealer, item_id: int, share: bool) -> dict[str, Any]:
    r = await conn.fetchrow("SELECT facet, status FROM portrait_items WHERE id=$1", item_id)
    if r is None:
        raise PortraitError("这条理解不存在")
    if share and not FACETS[r["facet"]][1]:
        raise PortraitError(f"「{FACETS[r['facet']][0]}」这一类不能共享给其他 agent")
    if share and r["status"] != "confirmed":
        raise PortraitError("先确认这条是对的，才能共享")
    if share and r["facet"] not in SHARE_SLOTS:
        raise PortraitError(f"「{FACETS[r['facet']][0]}」这一类不共享：只共享在意的事、有劲没劲、近况、想要的")
    await conn.execute("UPDATE portrait_items SET share=$2, updated_at=now() WHERE id=$1", item_id, share)
    return await get(conn, sealer, item_id)  # type: ignore[return-value]


# ---------- 可共享的画像进年轮（阶段 D，2026-11-10 需求：「四步都做」）----------
# 确认过且用户打开共享的理解，写进年轮「用户画像与偏好」的身份槽位，所有 agent 开工时看得到。
# 用户关掉共享、纠正、说别记，或条目过期：把年轮那条取代成当天到期的「已收回」。有时效的类别在年轮侧也带到期日，人生停了也会自己失效。
# 年轮连不上或不收：不报错，本地状态不变，下一轮再试。类别按用户 2026-11-10 的决定：在意的事、有劲没劲、近况、想要的；困惑不进。
# 年轮侧的接口（年轮 e2cdb7d）：名叫 hakoniwa 的客户端写这几个槽位、且 source_kind=user_decision 的事实进身份层；正文要逐字包含 subject 和 value；
# 收回 = 取代自己那条、带同一个槽位、until 写昨天（当场过期）。user_decision 不能 retire。
# 只有逐字原话（kind 为 said / talk / journal）才标 user_decision 并带上 source_quote。gist 转述、没有引文、以及程序生成的收回说明，都标 agent_report。
# 收回若撞上当年写成 user_decision 的那条，年轮会拒绝用 agent_report 取代：不改标、不编引文，本地链接留着，等以后有真实原话再收。
SHARE_PROJECT = "用户画像与偏好"
SHARE_SLOTS = {"focus": "user.current_focus", "drive": "user.drive", "state": "user.state", "want": "user.want"}   # 「想要的」：用户 2026-11-10「也分发」（年轮 ref）


def _parse_duplicate_of(err_text: str) -> tuple[int, int] | None:
    """从年轮查重拒绝信息中提取 duplicate_of (id, version)，改走 supersedes 乐观锁取代而非 force。"""
    s = err_text or ""
    if "duplicate_of" not in s:
        return None
    try:
        m_json = re.search(r"\{.*\}", s, re.S)
        if m_json:
            obj = json.loads(m_json.group(0))
            dup = obj.get("duplicate_of")
            if isinstance(dup, dict) and dup.get("id"):
                return int(dup["id"]), int(dup.get("version") or 1)
            if isinstance(dup, int):
                return dup, int(obj.get("duplicate_version") or obj.get("version") or 1)
    except (ValueError, TypeError):
        pass
    m_id = re.search(r"duplicate_of['\"\s:=#]+(\d+)", s)
    if m_id:
        m_ver = re.search(r"version['\"\s:=]+(\d+)", s)
        return int(m_id.group(1)), int(m_ver.group(1)) if m_ver else 1
    return None


_VERBATIM_KINDS = frozenset({"said", "talk", "journal"})


def _verbatim_quote(quotes: Any) -> str | None:
    """对得上用户自己字的最后一条。gist 是转述，空串也不算。"""
    if not isinstance(quotes, list):
        return None
    for q in reversed(quotes):
        if not isinstance(q, dict) or q.get("kind") not in _VERBATIM_KINDS:
            continue
        text = str(q.get("quote") or "").strip()
        if text:
            return text[:300]
    return None


async def sync_shared(conn: asyncpg.Connection, sealer: Sealer, nenrin: Any, today: date) -> dict[str, Any]:
    await expire(conn, today)
    out: dict[str, Any] = {"written": [], "withdrawn": [], "errors": []}
    if nenrin is None:
        return out
    rows = await conn.fetch("""SELECT * FROM portrait_items WHERE nenrin_fact IS NOT NULL OR (status='confirmed' AND share AND facet = ANY($1::text[])) ORDER BY id""", list(SHARE_SLOTS))
    for r in rows:
        live = r["status"] == "confirmed" and r["share"] and r["facet"] in SHARE_SLOTS
        label, days = FACETS[r["facet"]][0], FACETS[r["facet"]][2]
        try:
            if live and (r["nenrin_fact"] is None or r["nenrin_synced_on"] != r["seen_at"]):
                text = sealer.open(r["text"])
                quotes = json.loads(sealer.open(r["quotes"]) or "[]")
                quote = _verbatim_quote(quotes)
                args: dict[str, Any] = {"project": SHARE_PROJECT, "category": "background",
                                        "source_kind": "agent_report",
                                        "text": f"用户确认过的对他的理解（{label}）：{text}"[:900], "evidence_date": r["seen_at"].isoformat(),
                                        "slot": {"slot": SHARE_SLOTS[r["facet"]], "subject": "用户", "value": text},
                                        "until": (r["seen_at"] + timedelta(days=days)).isoformat() if days else None}
                # 这是虹夏整理出的理解；原话是证据，不能把整段推断升级成用户决定。
                # 共享是可撤回的镜像，始终用 agent_report 以便关闭共享或过期时正常收回。
                if quote:
                    args["source_quote"] = quote
                if r["nenrin_fact"] is not None:
                    args |= {"supersedes": r["nenrin_fact"], "expected_version": r["nenrin_version"] or 1}
                try:
                    resp = await nenrin.write_fact(**args)
                except Exception as w_exc:
                    dup = _parse_duplicate_of(str(w_exc))
                    if dup is None:
                        raise
                    resp = await nenrin.write_fact(**(args | {"supersedes": dup[0], "expected_version": dup[1]}))
                fact = resp.get("fact") or {}
                if not fact.get("id"):
                    raise ValueError("年轮没有返回事实编号")
                await conn.execute("UPDATE portrait_items SET nenrin_fact=$2, nenrin_version=$3, nenrin_synced_on=$4 WHERE id=$1", r["id"], int(fact["id"]), int(fact.get("version") or 1), r["seen_at"])
                out["written"].append(r["id"])
            elif not live and r["nenrin_fact"] is not None:
                slot = SHARE_SLOTS.get(r["facet"])
                # 「用户已收回……」是程序写的，自动过期也会走进来。没有当轮原话，记成 agent_report，不传伪引文。
                # 被收回的那条若是 user_decision，年轮会拒绝这次取代；不改标，本地 nenrin_fact 留着。
                await nenrin.write_fact(project=SHARE_PROJECT, category="background", source_kind="agent_report", evidence_date=today.isoformat(),
                                        until=(today - timedelta(days=1)).isoformat(), text=f"用户已收回一条曾共享给所有 agent 的对他的理解（{label}），不再作数。",
                                        slot={"slot": slot, "subject": "用户", "value": "已收回"} if slot else None,
                                        supersedes=r["nenrin_fact"], expected_version=r["nenrin_version"] or 1)
                await conn.execute("UPDATE portrait_items SET nenrin_fact=NULL, nenrin_version=NULL, nenrin_synced_on=NULL WHERE id=$1", r["id"])
                out["withdrawn"].append(r["id"])
        except Exception as exc:  # noqa: BLE001 — 年轮的事不拖累本地
            out["errors"].append({"item": r["id"], "error": str(exc)[:160]})
    return out


async def block(conn: asyncpg.Connection, sealer: Sealer, today: date) -> str:
    """放进系统提示的一段：她对用户的理解、最近几天聊过什么、没聊完的话头。没有就是空串。"""
    rows = await listing(conn, sealer, today)
    confirmed = [x for x in rows if x["status"] == "confirmed" and x["facet"] != "thread"]
    confirmed.sort(key=lambda x: _BLOCK_FACET_PRIORITY.get(x["facet"], 9))
    proposed = [x for x in rows if x["status"] == "proposed" and x["facet"] != "thread" and x["basis"] != "history"]
    from_history = [x for x in rows if x["status"] == "proposed" and x["basis"] == "history"]
    threads = [x for x in rows if x["facet"] == "thread"]
    declined = [sealer.open(r["text"]) for r in await conn.fetch(
        "SELECT text FROM portrait_items WHERE status IN ('dropped','corrected') ORDER BY decided_at DESC LIMIT 6")]
    diaries = await conn.fetch("SELECT on_date, body FROM journal WHERE source=$1 AND on_date >= $2 ORDER BY on_date DESC LIMIT 3", daytalk.SOURCE, today - timedelta(days=3))
    parts: list[str] = []
    if confirmed:
        parts += ["用户确认过的："] + [f"- （{x['facet_label']}）{x['text']}" for x in confirmed]
    if proposed:
        parts += ["你提过、用户还没确认的（只是猜测；仅在反复影响陪伴判断时顺势问，不必逐条求证）："] + [f"- [理解 {x['id']}]（{x['facet_label']}）{x['text']}" for x in proposed]
    if from_history:
        parts += ["你从用户以前的日记里读到、用户还没确认的（那是过去的他，现在可能变了；不要当成今天的请求，也不必逐条求证）："] + [
            f"- [理解 {x['id']}]（{x['facet_label']}，依据是 {min(q['date'] for q in x['quotes'])[:4]} 到 {max(q['date'] for q in x['quotes'])[:4]} 年的日记）{x['text']}" for x in from_history]
    if threads:
        parts += ["上次没聊完的："] + [f"- {x['text']}" for x in threads]
    if declined:
        parts += ["预期过不对或别记的（不要再这么理解）："] + [f"- {t}" for t in declined]
    for r in diaries:
        body = sealer.open(r["body"])
        tidy = body.split("整理：\n", 1)[1] if "整理：\n" in body else body
        parts.append(f"- {r['on_date'].isoformat()} 聊过：{tidy.strip()[:1500]}")
    if not parts:
        return ""
    text = "\n".join(parts)
    return text[:BLOCK_LIMIT] + ("…" if len(text) > BLOCK_LIMIT else "")
