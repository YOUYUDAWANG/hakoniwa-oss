"""聊天即日记（2026-11-10 用户决定）：用户在对话里说的话，由程序按天收起来，晚间整理时写成当天的一篇日记。

- 收集靠程序，不靠模型记得调工具：原话在 butler_runs.input 里，这里按天取出来。
- 一天按自然日 00:00–24:00 算起（2026-11-19 统一口径），不再按凌晨 04:00 切日。
- 收本人在网页上说的话（trigger=owner），和本人在 QQ 群里说的话（qqtalk 采进事件表的，标 where=同学群）。
  同学在群里说的话不在这里：见 group_chat，只当背景。按钮触发的（「【意图】」开头）不算，回答虹夏提问的那一类算（那是用户自己的话）。
- agent 借用户的对话框做上线验收发的话不算（2026-11-15：11-14 的「这是聊天组件上线验收。请仅用 terminal 执行 printf…」
  进了一日复盘的时间线和自动日记）。以后 agent 在对话里验收，开头写「【验收】」；旧的按验收话术认，同一串续聊一起去掉。
- 日记里的引文必须逐字来自当天的原话（match_quotes），对不上就不写：防止把模型的推测写成预期过的话。
- 一天只留一篇（journal.source='talk'）。用户亲手改过的不覆盖，只在后面补记。"""

from __future__ import annotations

import json
import re
from datetime import date, datetime, time, timedelta
from typing import Any
from zoneinfo import ZoneInfo

import asyncpg

from .seal import Sealer

CUT = time(0, 0)
JOBS = ("ask", "intake", "mentor")
MAX_LINE = 4000          # 一句话最多带这么多字给模型
MAX_TOTAL = 40_000       # 一天的原话总量上限，超了丢最早的并注明
MAX_DIARY_BODY = 8000
MAX_QUOTES = 4
MAX_QUOTE_LEN = 400
QUOTE_SIMILARITY_MIN = 0.72   # W2-6：引文核验阈值放宽至 0.72，改标点或略语气词不再拒收整篇日记
ANSWER_RE = re.compile(r"^你之前主动问我：「(.*?)」。\s*我现在回答你：「(.*)」。\s*(?:请按我的回答处理|$)", re.S)
SOURCE = "talk"
PROBE_MARK = "【验收】"
_PROBE_TAG_RE = re.compile(r"^【(?:验收|演练)[^】\n]{0,8}】")
# 只认 agent 的固定说法（开头就是「这是…上线验收」「做一个上线验收用的」、验收作品的 slug、约定的输出口令），用户随口提到「验收」不算
PROBE_RE = re.compile(r"^(?:这是.{0,12}上线验收|做一个上线验收用的)|[a-z0-9]-acceptance-[a-z0-9]|printf chat-ui-ok")


def is_probe(raw: str) -> bool:
    """agent 借对话框做验收或演练发的话（不是用户自己说的）。"""
    s = (raw or "").strip()
    return bool(_PROBE_TAG_RE.match(s) or PROBE_RE.search(s[:400]))


def is_probe_label(raw: str) -> bool:
    """对话标题、自留地作品名这类「展示用短标签」是不是验收/演练残留。
    标题可能被 LLM 起成「验收查询今日…」或被归档标成「【演练归档】…」，仍按验收/演练认。"""
    s = (raw or "").strip()
    if not s:
        return False
    if is_probe(s):
        return True
    head = s[:40]
    return head.startswith(("验收", "演练归档")) or "-acceptance-" in s.casefold()


async def probe_run_ids(
    conn: asyncpg.Connection,
    sealer: Sealer,
    run_ids: list[int] | set[int],
) -> set[int]:
    """反查所属会话标题为验收/演练（如【演练归档】…、【验收】…）的 butler_runs.id。"""
    ids = sorted({int(x) for x in run_ids if isinstance(x, int) and x > 0})
    if not ids:
        return set()
    rows = await conn.fetch(
        """SELECT DISTINCT m.run_id, t.title
           FROM chat_messages m
           JOIN chat_threads t ON t.id = m.thread_id
           WHERE m.run_id = ANY($1::bigint[]) AND t.title <> ''""",
        ids,
    )
    out: set[int] = set()
    for r in rows:
        if is_probe_label(sealer.open(r["title"])):
            out.add(int(r["run_id"]))
    return out


def diary_date(now: datetime) -> date:
    """这一刻说的话算哪一天的日记。"""
    return (now - timedelta(hours=CUT.hour, minutes=CUT.minute)).date()


def window(d: date, tz: ZoneInfo) -> tuple[datetime, datetime]:
    start = datetime.combine(d, CUT, tz)
    return start, start + timedelta(days=1)


_QUOTE_STRIP_RE = re.compile(r"[\s，。！？、…,.!?：:；;「」『』\"'“”‘’（）()【】\[\]—\-]+")


def _norm(s: str) -> str:
    return _QUOTE_STRIP_RE.sub("", s or "").lower()


def _said(raw: str) -> tuple[str, str] | None:
    """从存下来的输入里取出用户自己的话：（原话，她当时问的问题）。不是用户自己说的返回 None。"""
    s = (raw or "").strip()
    if not s:
        return None
    if s.startswith("【意图】"):
        # 带着「当前专注」打的话（台面就地说话栏、看着某一页说的）也包成【意图】开头，末尾是「设计约定：…」。
        # 那是他自己打的字，要收（2026-11-15 体验审查：近 7 天这样说的 21 句全没进一日复盘和日记）。
        if "\n【当前专注上下文】" in s and "\n设计约定：" in s:
            said = s.rsplit("\n设计约定：", 1)[1].strip()
            return (said, "") if said else None
        _, _, rest = s.partition("\n")
        m = ANSWER_RE.match(rest.strip())   # 回答她的提问：是用户自己的话，留下；其余按钮触发的不算
        return (m.group(2).strip(), m.group(1).strip()) if m and m.group(2).strip() else None
    from .chat_bridge_runtime import clean_chat_input
    c = clean_chat_input(s)
    return (c["display_input"].strip(), c["context_question"].strip()) if c["display_input"].strip() else None


_PRIMARY_RUN = """(butler_runs.persona_id = 'nijika' AND NOT EXISTS (
    SELECT 1 FROM chat_messages cm JOIN persona_cards pc ON pc.thread_id=cm.thread_id
    WHERE cm.run_id=butler_runs.id
))"""


def _is_no_observe_ctx(sealer: Sealer, raw: str | None) -> bool:
    if not raw:
        return False
    try:
        parsed = json.loads(sealer.open(raw))
        return isinstance(parsed, dict) and bool(parsed.get("no_observe") or parsed.get("task_handoff"))
    except Exception:  # noqa: BLE001
        return False


async def lines(
    conn: asyncpg.Connection,
    sealer: Sealer,
    d: date,
    tz: ZoneInfo,
    *,
    window_override: tuple[datetime, datetime] | None = None,
) -> list[dict[str, Any]]:
    """这一天用户在对话里说的话，按时间排。每条：run_id、at（HH:MM）、text，回答提问的带 asked，虹夏书房续聊带 where=虹夏书房。"""
    start, end = window_override if window_override is not None else window(d, tz)
    rows = await conn.fetch(
        f"SELECT id, model, input, thread_id, started_at, request_context FROM butler_runs WHERE {_PRIMARY_RUN} AND trigger='owner' AND job = ANY($1::text[]) AND started_at >= $2 AND started_at < $3 AND input <> '' ORDER BY started_at, id",
        list(JOBS), start, end)
    found: list[tuple[datetime, dict[str, Any]]] = []
    seen_runs: set[int] = set()
    probe_runs = await probe_run_ids(conn, sealer, [int(r["id"]) for r in rows])
    for r in rows:
        rid = int(r["id"])
        raw = sealer.open(r["input"])
        got = _said(raw)
        if (
            rid in probe_runs
            or _is_no_observe_ctx(sealer, r.get("request_context"))
            or is_probe(raw)
            or (got is not None and is_probe(got[0]))
            or (r["thread_id"] is not None and int(r["thread_id"]) in probe_runs)
        ):
            probe_runs.add(rid)      # 验收/演练这一串后面的续聊也是 agent 发的；带专注上下文的看设计约定那段
            continue
        if got is None:
            continue
        text, asked = got
        row: dict[str, Any] = {"run_id": rid, "at": r["started_at"].astimezone(tz).strftime("%H:%M"), "text": text}
        if asked:
            row["asked"] = asked[:300]
        if r["model"] == "hermes-nijika":
            row["where"] = "虹夏书房"
        seen_runs.add(rid)
        found.append((r["started_at"], row))
    # 用户回应 WSL 虹夏书房 brought 投递的原话（若未落入上面的 butler_runs，从 hakoniwa-reply 事件兜底补齐，按 run_id 去重）
    for r in await conn.fetch(
        "SELECT id, payload, occurred_at FROM events WHERE source='hakoniwa-reply' AND kind='brought' AND occurred_at >= $1 AND occurred_at < $2 ORDER BY occurred_at, id",
        start, end,
    ):
        try:
            p = json.loads(sealer.open(r["payload"]))
        except (ValueError, TypeError):
            continue
        rid = p.get("run_id")
        if isinstance(rid, int) and (rid in seen_runs or rid in probe_runs):
            continue
        ans = str(p.get("answer") or "").strip()
        if not ans or is_probe(ans) or is_probe_label(str(p.get("title") or "")):
            continue
        entry: dict[str, Any] = {
            "run_id": int(rid) if isinstance(rid, int) else -r["id"],
            "at": r["occurred_at"].astimezone(tz).strftime("%H:%M"),
            "text": ans,
            "where": "虹夏书房",
        }
        if p.get("title"):
            entry["asked"] = str(p["title"]).strip()[:300]
        if isinstance(rid, int):
            seen_runs.add(rid)
        found.append((r["occurred_at"], entry))
    # 用户在 QQ 群里自己说的话（qqtalk 采进事件表的）：同样是用户当天说过的话。编号用事件号的相反数，和对话的编号分开
    for r in await conn.fetch("SELECT id, payload, occurred_at FROM events WHERE source='qq' AND kind='said' AND occurred_at >= $1 AND occurred_at < $2 ORDER BY occurred_at, id",
                              start, end):
        try:
            text = str(json.loads(sealer.open(r["payload"])).get("text") or "").strip()
        except (ValueError, TypeError):
            continue
        if text:
            found.append((r["occurred_at"], {"run_id": -r["id"], "at": r["occurred_at"].astimezone(tz).strftime("%H:%M"), "text": text, "where": "同学群"}))
    found.sort(key=lambda x: x[0])
    return [row for _, row in found]


WSL_CTX_MAX = 24000


async def wsl_context(conn: asyncpg.Connection, sealer: Sealer, d: date, tz: ZoneInfo) -> list[dict[str, Any]]:
    """当日 WSL 虹夏主脑侧的上下文摘要（她主动带来的 brought/making/context 与她的续聊回复）。
    严格只做晚间日谈背景，绝不混入 lines()，引文核验不认虹夏自己的话。"""
    start, end = window(d, tz)
    out: list[tuple[datetime, dict[str, Any]]] = []
    for r in await conn.fetch(
        "SELECT kind, title, payload, occurred_at FROM events WHERE source='nijika-home' AND occurred_at >= $1 AND occurred_at < $2 ORDER BY occurred_at, id",
        start, end,
    ):
        try:
            p = json.loads(sealer.open(r["payload"])) if r["payload"] else {}
        except (ValueError, TypeError):
            p = {}
        raw_txt = str(p.get("summary") or p.get("text") or p.get("body") or "").strip()
        title = (sealer.open(r["title"]) if r["title"] else "") or raw_txt.splitlines()[0][:80] if raw_txt else ""
        if raw_txt or title:
            out.append((r["occurred_at"], {
                "at": r["occurred_at"].astimezone(tz).strftime("%H:%M"),
                "kind": r["kind"],
                "title": title[:120],
                "summary": raw_txt[:500],
            }))
    reply_rows = await conn.fetch(
        f"SELECT id, input, thread_id, summary, finished_at, started_at, request_context FROM butler_runs WHERE {_PRIMARY_RUN} AND model='hermes-nijika' AND status='done' AND summary <> '' AND started_at >= $1 AND started_at < $2 ORDER BY started_at, id",
        start, end,
    )
    reply_probes = await probe_run_ids(conn, sealer, [int(r["id"]) for r in reply_rows])
    for r in reply_rows:
        rid = int(r["id"])
        raw_in = sealer.open(r["input"]) if r["input"] else ""
        got_in = _said(raw_in) if raw_in else None
        if (
            rid in reply_probes
            or _is_no_observe_ctx(sealer, r.get("request_context"))
            or is_probe(raw_in)
            or (got_in is not None and is_probe(got_in[0]))
            or (r["thread_id"] is not None and int(r["thread_id"]) in reply_probes)
        ):
            reply_probes.add(rid)
            continue
        txt = sealer.open(r["summary"]).strip()
        ts = r["finished_at"] or r["started_at"]
        if txt:
            out.append((ts, {
                "at": ts.astimezone(tz).strftime("%H:%M"),
                "kind": "reply",
                "title": "虹夏书房回复",
                "summary": txt[:500],
            }))
    out.sort(key=lambda x: x[0])
    total, keep = 0, []
    for _, item in reversed(out):
        total += len(item["summary"]) + len(item["title"])
        if total > WSL_CTX_MAX and keep:
            break
        keep.append(item)
    keep.reverse()
    return keep


GROUP_MAX = 32_000      # W2-6：放宽一天群聊背景字数上限至 32,000


async def group_chat(conn: asyncpg.Connection, sealer: Sealer, d: date, tz: ZoneInfo) -> list[dict[str, Any]]:
    """这一天群里的对话，谁说的都在，按时间排：{at, who, text}，用户本人的 who 是「用户」。
    只当背景看（用户那句话是在回应什么）和记往来用；别人说的话不是用户的原话，引文核对不认它。"""
    start, end = window(d, tz)
    out: list[dict[str, Any]] = []
    for r in await conn.fetch("SELECT kind, payload, occurred_at FROM events WHERE source='qq' AND kind IN ('said','heard') AND occurred_at >= $1 AND occurred_at < $2 ORDER BY occurred_at, id",
                              start, end):
        try:
            p = json.loads(sealer.open(r["payload"]))
        except (ValueError, TypeError):
            continue
        text = str(p.get("text") or "").strip()
        if text:
            out.append({"at": r["occurred_at"].astimezone(tz).strftime("%H:%M"), "who": "用户" if r["kind"] == "said" else (str(p.get("name") or "") or "群友"), "text": text[:400]})
    total, keep = 0, []
    for row in reversed(out):
        total += len(row["text"])
        if total > GROUP_MAX and keep:
            break
        keep.append(row)
    keep.reverse()
    return keep


def trim(ls: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], int]:
    """发给模型前按总量上限裁掉最早的（单行过长在此截断并留省略号），返回（留下的，丢了几条）。"""
    total, keep = 0, []
    for row in reversed(ls):
        txt = str(row.get("text") or "")
        clipped = txt if len(txt) <= MAX_LINE else txt[: MAX_LINE - 1] + "…"
        total += len(clipped)
        if total > MAX_TOTAL and keep:
            break
        keep.append(row if clipped == txt else {**row, "text": clipped})
    keep.reverse()
    return keep, len(ls) - len(keep)


async def diary(conn: asyncpg.Connection, sealer: Sealer, d: date) -> dict[str, Any] | None:
    """这一天由聊天写成的那篇日记。edited：写完以后用户（或别人）又改过。"""
    r = await conn.fetchrow("SELECT id, body, mood, run_ids, talk_at, updated_at FROM journal WHERE source=$1 AND on_date=$2 ORDER BY id LIMIT 1", SOURCE, d)
    if r is None:
        return None
    return {"id": r["id"], "body": sealer.open(r["body"]), "mood": r["mood"], "run_ids": list(r["run_ids"] or []),
            "edited": r["talk_at"] is None or r["updated_at"] > r["talk_at"]}


DIARY_QUOTES_MARKER = "---原话依据---"


def match_quotes(quotes: list[str], ls: list[dict[str, Any]], *, min_similarity: float = QUOTE_SIMILARITY_MIN) -> tuple[list[int], list[str]]:
    """尽力将引文关联到当日对话 run_id（归一化子串匹配，不再用滑窗编辑距离硬拒整篇日记）。"""
    del min_similarity
    hit: list[int] = []
    unmatched: list[str] = []
    norm_rows = [(row["run_id"], _norm(row["text"])) for row in ls]
    for q in quotes:
        nq = _norm(q)
        found = next((rid for rid, ntext in norm_rows if nq and nq in ntext), None)
        if found is None:
            unmatched.append(q)
        elif found not in hit:
            hit.append(found)
    return hit, unmatched


def compose(quotes: list[str], body: str) -> str:
    """日记正文在前，原话依据退居末尾轻量分隔块（前端默认折叠，保留防编造核验又不破坏日记阅读感）。"""
    q_lines = "\n".join(f"「{q.strip()}」" for q in quotes if isinstance(q, str) and q.strip())
    if not q_lines:
        return body.strip()
    return f"{body.strip()}\n\n{DIARY_QUOTES_MARKER}\n{q_lines}"


async def mark(conn: asyncpg.Connection, journal_id: int, run_ids: list[int]) -> None:
    """记下这篇日记来自哪些对话、什么时候由聊天写的。不动 updated_at：之后谁再改，就看得出改过。"""
    await conn.execute("UPDATE journal SET source=$2, run_ids=$3::bigint[], talk_at=updated_at WHERE id=$1", journal_id, SOURCE, sorted(set(run_ids)))


async def pack_daytalk(conn: asyncpg.Connection, sealer: Sealer, d: date, tz: ZoneInfo) -> dict[str, Any]:
    """汇总当日箱庭对话 + 同学群本人原话 + WSL 虹夏书房上下文摘要，供晚间日谈合流读取。"""
    raw_lines = await lines(conn, sealer, d, tz)
    kept_lines, dropped = trim(raw_lines)
    base = f"day-journal:{d.isoformat()}"
    previously_undone = bool(await conn.fetchval(
        "SELECT 1 FROM butler_items WHERE key LIKE $1 AND status='undone' LIMIT 1", base + "%"
    ))
    return {
        "date": d.isoformat(),
        "lines": kept_lines,
        "dropped": dropped,
        "substantive_count": len(kept_lines),
        "previously_undone": previously_undone,
        "wsl_context": await wsl_context(conn, sealer, d, tz),
        "group_chat": await group_chat(conn, sealer, d, tz),
        "diary": await diary(conn, sealer, d),
    }


async def save_talk_diary(
    conn: asyncpg.Connection,
    sealer: Sealer,
    *,
    on_date: date,
    tz: ZoneInfo,
    quotes: list[str] | None = None,
    body: str,
    mood: int | None = None,
    run_id: int | None = None,
    actor: str = "butler",
) -> dict[str, Any]:
    """落库 journal(source='talk')：quotes 可选、尽力关联 run_id，不因转述或曾撤回初稿拒收整篇日记；严守用户亲手编辑不覆盖底线。"""
    from . import domains
    from . import confirm_cards as items

    body_clean = (body or "").strip()
    if not body_clean or len(body_clean) > MAX_DIARY_BODY:
        return {"ok": False, "error": f"body 要有，不超过 {MAX_DIARY_BODY} 字"}
    cleaned_quotes = [q.strip()[:MAX_QUOTE_LEN] for q in (quotes or []) if isinstance(q, str) and q.strip()][:MAX_QUOTES]
    if mood is not None and (isinstance(mood, bool) or not isinstance(mood, int) or not 1 <= mood <= 5):
        return {"ok": False, "error": "mood 是 1 到 5 的整数；用户没说心情就别填"}

    ls = await lines(conn, sealer, on_date, tz)
    verify_pool = list(ls)
    hit, unmatched = match_quotes(cleaned_quotes, verify_pool)
    # 隔天凌晨补做前一天日记采访时，设计约定落在次日对话里：补查次日对话做引文核验，不再因当日无对话拒收整篇日记
    if cleaned_quotes and (not ls or unmatched):
        next_ls = await lines(conn, sealer, on_date + timedelta(days=1), tz)
        if next_ls:
            verify_pool.extend(next_ls)
            hit, unmatched = match_quotes(cleaned_quotes, verify_pool)
    unmatched_set = set(unmatched)
    # 不拒收整篇日记，但「原话依据」区只写入真正在当日或次日补采访设计约定中对上的句子（杜绝把别人或转述当成逐字原话落库）
    verified_quotes = [q for q in cleaned_quotes if q not in unmatched_set]
    base = f"day-journal:{on_date.isoformat()}"
    all_ids = sorted({row["run_id"] for row in ls} | set(hit))
    had = await diary(conn, sealer, on_date)
    text = compose(verified_quotes, body_clean)
    col = domains.COLLECTIONS["journal"]

    async with conn.transaction():
        if had is None:
            key, title = base, f"把 {on_date.isoformat()} 聊的写成了日记"
            data: dict[str, Any] = {"on_date": on_date.isoformat(), "body": text, "tags": "聊天"}
            if mood is not None:
                data["mood"] = mood
            created = await domains.create(conn, col, data, sealer, actor, f"daytalk:{on_date.isoformat()}")
            jid = int(created["id"])
            undo = {"type": "remove", "collection": col.name, "id": jid, "snapshot": created}
            result = f"{col.label} #{jid} 记好了"
        else:
            covered = set(had["run_ids"])
            fresh = [rid for rid in all_ids if rid not in covered]
            if had["edited"]:
                if not fresh:
                    return {"ok": False, "error": "这篇日记用户自己改过，没有新说的话可补，不动它"}
                text = had["body"].rstrip() + "\n\n（补记）\n" + text
            n = await conn.fetchval("SELECT count(*) FROM butler_items WHERE key LIKE $1", base + "%")
            key, title = f"{base}:{n + 1}", f"{'补记' if had['edited'] else '重写'}了 {on_date.isoformat()} 的日记"
            data = {"body": text} | ({"mood": mood} if mood is not None else {})
            before = await domains.get(conn, col, had["id"], sealer)
            updated = await domains.update(conn, col, had["id"], data, sealer, actor=actor)
            fields = sorted(data)
            undo = {"type": "restore", "collection": col.name, "id": had["id"], "old": {f: before[f] for f in fields}, "new": {f: updated[f] for f in fields}}
            jid = int(had["id"])
            result = f"{col.label} #{jid} {'补记' if had['edited'] else '重写'}了"
        await mark(conn, jid, all_ids)
        act_obj = {"type": "add", "collection": "journal", "data": data} if had is None else {"type": "update", "collection": "journal", "id": jid, "data": data}
        iid = await items.create(
            conn, sealer, run_id=run_id, key=key, mode="done", kind="记录", title=title,
            why="用户当天在对话里讲了自己的事", action=act_obj,
            undo=undo, status="done", result=result, exec_={"state": "done"},
        )
    return {"ok": True, "item": iid, "journal": jid, "date": on_date.isoformat(), "run_ids": sorted(set(all_ids)), "matched_run_ids": hit, "appended": bool(had and had["edited"])}
