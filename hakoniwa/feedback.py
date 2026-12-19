"""「他怎么接的你」：把用户对虹夏主动做的事的反应整理成一小包，放进她每次拉的上下文（2026-11-13）。

用户 2026-11-13 要她「从记录里面读取经验 获得教训 然后想办法去改进已有的路径」（年轮 ref）。
那天给她出了一道复盘题，她翻了几十次工具、去读落盘的原始输出，才拼出「他对我做的事是什么反应」：
材料散在卡片表、提议表、画像表、对话原话里，口径还不一样（系统批量清理掉的卡片看起来和「他没理」一样）。

这里只备料、不下结论（判断归她，年轮 ref）：
- 他这两天对她说的原话（对话、回她叩问和带回的话；同学群不算，不是对她说的）；
- 她提的卡片他怎么定的：他亲手定的、没回应自然过期的、系统清理的分开数；最近没被接住的几张带标题和他的回答；
- 音乐等顺手提议的采纳情况；
- 她对他的理解被他纠正或否掉的；
- 她排的歌他听完了多少、哪些很快切掉（第二版，2026-11-13 她复盘时说看不到「是我排的还是他点的、切歌是嫌弃还是听完了」）；
- 台面卡上他点的「做完了 / 收起」，派出去的交付最后上线、丢弃还是失败。
- 早报和自留地的打开记录，未记录的外部阅读不推断喜恶。
"""

from __future__ import annotations

import json
import re
from contextvars import ContextVar
from datetime import datetime, timedelta, timezone
from typing import Any
from zoneinfo import ZoneInfo

import asyncpg

from . import chat_timing, daytalk, domain_registry, growth, jobs_registry, ops_health, portrait
from .seal import Sealer

WINDOW_DAYS = 14
WORDS_DAYS = 2           # 原话带今天和昨天（按 04:00 换日）
WORDS_MAX = 30           # 最多带这么多句，超了丢最早的
WORD_LEN = 300
NOT_TAKEN_MAX = 8
SYSTEM_DECIDERS = ("p1-cleanup", "m0-cleanup", "auto", "program", "cli")
LAPSE_DECIDERS = ("reach", "follow", "attention-ttl")   # attention-ttl：开着 7 天没人回、到期收起

# 大上下文在 MCP 预览里会缩短字符串并省略末尾字段。先放本人标记与复查方式。
HOW_TO_READ = (
    "lesson_at_claim 只标出当时提供的参考，是否采用要核原话。"
    "看出规律再用 dispatch(op='learn') 记经验。复用时填 title（话题）、summary（办法）、evidence（出处）。"
    "话题用空格分隔，办法单行 180 字内，不含原件。detail 可记反例。按领域用 lesson:工作空间英文名:短键，通用笔记沿用 care、ux、life、exec 分类。"
    "message_marks 是他对某句话的标记，not_landed 是没接好的几句，his_words 是近两天原话。"
    "只有明确回应才算对某条理解的反馈。单次选择不代表长期偏好，不从沉默推断喜恶。"
    "卡片 by_him 是本人选择，lapsed 是到期收起，by_system 是系统清理。"
    "his_skips_early 是他很快切掉的排歌，desk_marks 是台面卡操作，deliverables 是交付结果。"
    "reading 和 sanctuary 里 seen_at 表示点开，hearted 表示点心。旧篇或外部阅读可能没有记录。"
)

_LESSON_PREFIX = "经验假设（不是用户决定）："
LESSON_TOPIC_PREFIX = "适用话题："
_SOURCE_PREFIX = "来源与结果："


def lesson_body(summary: str, evidence: str, detail: str, title: str) -> str:
    """沿用加密笔记。明确给出话题、做法与出处时才允许按话题取回，老笔记仍可主动查询。"""
    lines = []
    if title and summary and evidence and len(title.splitlines()) == len(summary.splitlines()) == 1:
        lines.append(LESSON_TOPIC_PREFIX + title)
    lines.append(_LESSON_PREFIX + (summary or detail or evidence))
    if evidence:
        lines.append(_SOURCE_PREFIX + evidence)
    if detail:
        lines.append("适用条件与下次改法：" + detail)
    return "\n".join(lines)


def lesson_method(body: str) -> tuple[str, str] | None:
    """不截断做法里的限定条件，不带出后面的凭证或复盘。"""
    lines = body.splitlines()
    if (len(lines) < 3 or not lines[0].startswith(LESSON_TOPIC_PREFIX)
            or not lines[1].startswith(_LESSON_PREFIX) or not lines[2].startswith(_SOURCE_PREFIX)):
        return None
    topic = lines[0].removeprefix(LESSON_TOPIC_PREFIX).strip()
    method = lines[1].removeprefix(_LESSON_PREFIX).strip()
    if not topic or not 0 < len(method) <= 180 or not lines[2].removeprefix(_SOURCE_PREFIX).strip():
        return None
    return topic, method


def _decider(decided_by: str | None) -> str:
    d = (decided_by or "").split(":", 1)[0]
    if d in ("owner", "mail"):
        return "by_him"
    if d in LAPSE_DECIDERS:
        return "lapsed"
    if d in SYSTEM_DECIDERS:
        return "by_system"
    return "by_him" if d.startswith("owner") else "other"


def _short(s: Any, n: int) -> str:
    s = str(s or "").strip().replace("\n", " ")
    return s if len(s) <= n else s[: n - 1] + "…"


async def his_words(conn: asyncpg.Connection, sealer: Sealer, now: datetime, tz: ZoneInfo) -> list[dict[str, Any]]:
    today = daytalk.diary_date(now.astimezone(tz))
    out: list[dict[str, Any]] = []
    for back in range(WORDS_DAYS - 1, -1, -1):
        d = today - timedelta(days=back)
        for ln in await daytalk.lines(conn, sealer, d, tz):
            if ln.get("where") == "同学群":
                continue
            row = {"day": d.isoformat(), "at": ln["at"], "text": _short(ln["text"], WORD_LEN)}
            if ln.get("asked"):
                row["answering"] = _short(ln["asked"], 120)
            if ln.get("where"):
                row["where"] = ln["where"]
            out.append(row)
    return out[-WORDS_MAX:]


_REF_NOW: ContextVar[datetime | None] = ContextVar("feedback_ref_now", default=None)


def _eff_now(now: datetime | None = None) -> datetime:
    base = now or _REF_NOW.get()
    return base.astimezone(timezone.utc) if base else datetime.now(timezone.utc)


async def cards(conn: asyncpg.Connection, sealer: Sealer, now: datetime | None = None) -> dict[str, Any]:
    ref = _eff_now(now)
    rows = await conn.fetch(
        """SELECT id, kind, title, status, decided_by, decided_at, created_at, action, result
           FROM butler_items WHERE mode='suggested' AND created_at > $2::timestamptz - make_interval(days => $1)
           ORDER BY coalesce(decided_at, created_at) DESC""", WINDOW_DAYS, ref)
    tally: dict[str, dict[str, int]] = {"by_him": {}, "lapsed": {}, "by_system": {}, "other": {}, "waiting": {}}  # by_him 另按接没接细分，见下
    not_taken: list[dict[str, Any]] = []
    choices: list[dict[str, Any]] = []
    for r in rows:
        if r["status"] == "open" or r["decided_at"] is None:
            tally["waiting"][r["kind"]] = tally["waiting"].get(r["kind"], 0) + 1
            continue
        who = _decider(r["decided_by"])
        tally[who][r["kind"]] = tally[who].get(r["kind"], 0) + 1
        if who == "by_him" and len(choices) < NOT_TAKEN_MAX:
            choices.append({"offer": _short(sealer.open(r["title"]), 80), "outcome": r["status"],
                            "at": r["decided_at"].isoformat(timespec="minutes")})
        if who in ("by_him", "lapsed") and r["status"] not in ("accepted", "done") and len(not_taken) < NOT_TAKEN_MAX:
            try:
                action = json.loads(sealer.open(r["action"]) or "{}")
            except (ValueError, TypeError):
                action = {}
            item = {"id": r["id"], "day": r["created_at"].date().isoformat(), "kind": r["kind"],
                    "title": _short(sealer.open(r["title"]), 80), "status": r["status"], "how": who}
            if action.get("answer"):
                item["his_answer"] = _short(action["answer"], 160)
            if r["result"]:
                item["result"] = _short(r["result"], 120)
            not_taken.append(item)
    def flat(b: dict[str, int]) -> dict[str, int]:
        return dict(sorted(b.items(), key=lambda kv: -kv[1]))
    # by_him 再按「接了 / 没接」分开，方便一眼看出哪类不受欢迎
    split = await conn.fetch(
        """SELECT kind, count(*) FILTER (WHERE status IN ('accepted','done','partial')) AS took,
                  count(*) FILTER (WHERE status IN ('rejected','later','expired','undone')) AS passed
           FROM butler_items WHERE mode='suggested' AND created_at > $2::timestamptz - make_interval(days => $1)
             AND (split_part(coalesce(decided_by,''), ':', 1) IN ('owner','mail'))
           GROUP BY kind ORDER BY count(*) DESC""", WINDOW_DAYS, ref)
    return {"days": WINDOW_DAYS,
            "by_him": {r["kind"]: {"took": r["took"], "passed": r["passed"]} for r in split},
            "lapsed": flat(tally["lapsed"]), "by_system": flat(tally["by_system"]), "waiting": flat(tally["waiting"]),
            "recent_not_taken": not_taken, "recent_choices": choices}


async def offer_stats(conn: asyncpg.Connection, now: datetime | None = None) -> list[dict[str, Any]]:
    from .offers import REMARKS
    ref = _eff_now(now)
    rows = await conn.fetch(
        """SELECT kind, count(*) AS shown, count(*) FILTER (WHERE outcome='adopted') AS adopted,
                  count(*) FILTER (WHERE outcome='rejected') AS rejected,
                  count(*) FILTER (
                    WHERE outcome='ignored'
                       OR (outcome='shown' AND NOT (kind = ANY($2::text[])) AND shown_at < $3::timestamptz - interval '10 minutes')
                  ) AS ignored
           , count(*) FILTER (WHERE outcome='unknown') AS unknown,
             count(*) FILTER (WHERE action='music.star' AND outcome='adopted') AS starred,
             count(*) FILTER (WHERE outcome='later') AS later, count(*) FILTER (WHERE outcome='muted') AS muted
           FROM nijika_offer_signals WHERE shown_at > $3::timestamptz - make_interval(days => $1) GROUP BY kind ORDER BY count(*) DESC""",
        WINDOW_DAYS, list(REMARKS), ref)
    return [dict(r) for r in rows]


async def portrait_corrections(conn: asyncpg.Connection, sealer: Sealer, now: datetime | None = None) -> list[dict[str, Any]]:
    ref = _eff_now(now)
    rows = await conn.fetch(
        f"""SELECT id, facet, text, status, {portrait.CURRENT_CORRECTION_SQL}, decided_at FROM portrait_items p
           WHERE status IN ('corrected','dropped') AND decided_at > $1::timestamptz - interval '30 days'
           ORDER BY decided_at DESC LIMIT 6""", ref)
    out = []
    for r in rows:
        item = {"id": r["id"], "facet": r["facet"], "status": r["status"], "was": _short(sealer.open(r["text"]), 120)}
        if r["correction"]:
            item["his_correction"] = _short(sealer.open(r["correction"]), 160)
        out.append(item)
    return out


EARLY = 0.3   # 听了不到三成就切，算「很快切掉」


async def music(conn: asyncpg.Connection) -> dict[str, Any]:
    m_prov = domain_registry.get_music_analytics_providers()
    if m_prov and m_prov.feedback_summary_fn is not None:
        return await m_prov.feedback_summary_fn(conn, EARLY)
    return {"days": 7, "her_picks": {}, "his_picks": {}, "his_skips_early": []}


async def desk_marks(conn: asyncpg.Connection, sealer: Sealer) -> list[dict[str, Any]]:
    rows = await conn.fetch(
        """SELECT title_sealed, verdict, created_at FROM desk_card_marks
           WHERE created_at > now() - interval '14 days'
             AND card_id NOT IN ('empty', 'calm-desk')
           ORDER BY id DESC LIMIT 8""",
    )
    return [{"title": _short(sealer.open(r["title_sealed"]) if r["title_sealed"] else "", 80), "his_mark": r["verdict"],
             "at": r["created_at"].isoformat(timespec="minutes")} for r in rows]


async def deliverables(conn: asyncpg.Connection) -> dict[str, Any]:
    rows = await conn.fetch(
        "SELECT state, count(*) AS n FROM dev_deliverables WHERE created_at > now() - interval '7 days' GROUP BY 1 ORDER BY 2 DESC")
    bad = await conn.fetch(
        """SELECT id, title, state, updated_at FROM dev_deliverables WHERE created_at > now() - interval '7 days'
           AND state IN ('discarded','failed','rejected') ORDER BY updated_at DESC LIMIT 5""")
    return {"days": 7, "by_state": {r["state"]: r["n"] for r in rows},
            "not_shipped": [{"id": r["id"], "title": _short(r["title"], 80), "state": r["state"]} for r in bad]}


SEED_SANCTUARY_SLUGS = ("movie-scratch", "currency-calc")


async def reading(conn: asyncpg.Connection, sealer: Sealer) -> list[dict[str, Any]]:
    rows = await conn.fetch(
        """SELECT id, kind, slug, on_date, title, seen_at
           FROM briefs
           WHERE on_date >= current_date - 7
           ORDER BY on_date DESC, id DESC LIMIT 12"""
    )
    return [
        {
            "id": r["id"],
            "kind": r["kind"].split("·", 1)[0],
            "on_date": r["on_date"].isoformat(),
            "title": _short(sealer.open(r["title"]), 80),
            "slug": r["slug"] or "",
            "seen_at": r["seen_at"].isoformat(timespec="minutes") if r["seen_at"] else None,
        }
        for r in rows
    ]


async def sanctuary_feedback(conn: asyncpg.Connection) -> list[dict[str, Any]]:
    rows = await conn.fetch(
        """SELECT slug, kind, title, seen_at, user_heart, updated_at
           FROM sanctuary_creations
           WHERE slug <> ALL($1::text[])
           ORDER BY updated_at DESC, id DESC LIMIT 12""",
        list(SEED_SANCTUARY_SLUGS),
    )
    return [
        {
            "slug": r["slug"],
            "kind": r["kind"],
            "title": _short(r["title"], 80),
            "seen_at": r["seen_at"].isoformat(timespec="minutes") if r["seen_at"] else None,
            "hearted": bool((r["user_heart"] or 0) > 0),
        }
        for r in rows
    ]


async def message_marks(conn: asyncpg.Connection, sealer: Sealer) -> dict[str, Any]:
    return await growth.marks_block(conn, sealer)


async def block(conn: asyncpg.Connection, sealer: Sealer, now: datetime, tz: ZoneInfo) -> dict[str, Any]:
    """拼成上下文里的 his_response。某一块读不到就标 unavailable，不拖垮其余部分。"""
    out: dict[str, Any] = {"how_to_read": HOW_TO_READ}
    tok = _REF_NOW.set(now)
    try:
        for name, fn in (("message_marks", lambda: message_marks(conn, sealer)),
                         ("his_words", lambda: his_words(conn, sealer, now, tz)), ("cards", lambda: cards(conn, sealer)),
                         ("offers", lambda: offer_stats(conn)), ("portrait_corrections", lambda: portrait_corrections(conn, sealer)),
                         ("music", lambda: music(conn)), ("desk_marks", lambda: desk_marks(conn, sealer)),
                         ("deliverables", lambda: deliverables(conn)), ("reading", lambda: reading(conn, sealer)),
                         ("sanctuary", lambda: sanctuary_feedback(conn))):
            try:
                out[name] = await fn()
            except Exception as exc:  # noqa: BLE001 — 单块失败只影响这一块
                out[name] = {"unavailable": f"{type(exc).__name__}：这次没取到"}
    finally:
        _REF_NOW.reset(tok)
    return out


_WORD_FRICTION_RE = re.compile(
    r"不好用|太慢|很慢|卡了|卡住|报错|出错|失败|不对|搞错|弄错|漏了|没收到|没显示|看不到|"
    r"遮挡|重叠|挤|溢出|断行|乱码|重复|又发|别发|太烦|顺手|改成|能不能|希望|想要|建议|bug|修一下|自进化",
    re.I,
)
_WORDS_BATCH_TRIGGER = 5
_SLOW_WAIT_S = 15.0
_SLOW_TOTAL_S = 60.0
_SLOW_TOOL_P90_MS = 8000.0


def _parse_utc(raw: Any) -> datetime | None:
    if not raw:
        return None
    if isinstance(raw, datetime):
        return raw.astimezone(timezone.utc) if raw.tzinfo else raw.replace(tzinfo=timezone.utc)
    s = str(raw).strip()
    if s.endswith("Z"):
        s = s[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(s)
    except ValueError:
        return None
    return dt.astimezone(timezone.utc) if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


async def evolve_signals(
    conn: asyncpg.Connection,
    sealer: Sealer,
    now: datetime,
    tz: ZoneInfo,
    *,
    since: datetime | None = None,
    jobs_on: dict[str, bool] | None = None,
) -> dict[str, Any]:
    """自进化增量信号包（只吐 since 之后新冒出来的真实摩擦、用户反馈原话、耗时异常与运行故障）。"""
    now_utc = now.astimezone(timezone.utc) if now.tzinfo else now.replace(tzinfo=timezone.utc)
    since_utc = (
        since.astimezone(timezone.utc) if (since and since.tzinfo)
        else (since.replace(tzinfo=timezone.utc) if since else now_utc - timedelta(hours=24))
    )
    signals: list[dict[str, Any]] = []
    details: dict[str, Any] = {}

    # 0) 空间摩擦雷达与虹夏主动记下的改进点子（space_friction_signals）
    try:
        if not await conn.fetchval("SELECT to_regclass('public.space_friction_signals') IS NOT NULL"):
            details["space_friction"] = {"unavailable": "table_missing"}
        else:
            f_rows = await conn.fetch(
                """SELECT id, kind, module, dedupe_key, summary_sealed, hits, updated_at
                   FROM space_friction_signals
                   WHERE status = 'open' AND updated_at > $1
                   ORDER BY updated_at DESC, id DESC LIMIT 10""",
                since_utc,
            )
            f_items = [
                {
                    "id": int(r["id"]),
                    "kind": r["kind"],
                    "module": r["module"] or "space",
                    "summary": _short(sealer.open(r["summary_sealed"]) if r["summary_sealed"] else "", 260),
                    "hits": int(r["hits"] or 1),
                    "at": r["updated_at"].isoformat(timespec="minutes"),
                }
                for r in f_rows
            ]
            details["space_friction"] = f_items
            for fi in f_items:
                if fi["kind"] in ("nijika_idea", "user_friction", "ui_error") or fi["hits"] >= 2:
                    signals.append({
                        "id": f"friction:{fi['id']}",
                        "kind": fi["kind"],
                        "summary": f"[{fi['module']}] {growth.FRICTION_LABELS.get(fi['kind'], '体验信号')}（x{fi['hits']}）：{_short(fi['summary'], 120)}",
                        "at": fi["at"],
                    })
    except Exception as exc:  # noqa: BLE001
        details["space_friction"] = {"unavailable": f"{type(exc).__name__}"}

    # 1) 外部故障与停摆周期任务（仅 since 之后新打开/新越过停摆阈值的触发增量信号，避免持续外部断连每轮空转；全量现状保留在 details）
    try:
        open_ops = await ops_health.list_open(conn, limit=12)
        details["ops_open"] = open_ops
        for it in open_ops:
            opened_at = _parse_utc(it.get("open_since"))
            if opened_at is not None and opened_at <= since_utc:
                continue
            signals.append({
                "id": f"ops:{it['key']}",
                "kind": "ops_health",
                "summary": f"外部能力故障：{it.get('label') or it['key']}（连败 {it.get('fails', 0)} 次：{_short(it.get('last_error'), 100)}）",
                "at": it.get("open_since") or it.get("last_fail_at") or "",
            })
    except Exception as exc:  # noqa: BLE001
        details["ops_open"] = {"unavailable": f"{type(exc).__name__}"}

    try:
        jh = await jobs_registry.health(conn, dict(jobs_on or {}))
        stale = list(jh.get("stale") or [])
        details["stale_jobs"] = stale
        jobs_by_name = {
            str(j.get("name") or ""): j
            for j in (jh.get("jobs") or [])
            if isinstance(j, dict)
        }
        for name in stale:
            jinfo = jobs_by_name.get(name) or {}
            age_s = jinfo.get("age")
            stale_after_s = jinfo.get("stale_after")
            became_stale_at = None
            if (
                jinfo.get("state") in ("stale", "failed")
                and age_s is not None
                and stale_after_s is not None
                and float(age_s) > float(stale_after_s)
            ):
                became_stale_at = now_utc - timedelta(seconds=float(age_s) - float(stale_after_s))
                if became_stale_at <= since_utc:
                    continue
            signals.append({
                "id": f"job:{name}",
                "kind": "stale_job",
                "summary": f"周期任务停摆：{name}",
                "at": (became_stale_at or now_utc).isoformat(timespec="seconds"),
            })
    except Exception as exc:  # noqa: BLE001
        details["stale_jobs"] = {"unavailable": f"{type(exc).__name__}"}

    # 2) 用户自 since 以来的对话原话（保留原话供自进化理解真实吐槽与使用需求）
    try:
        new_lines = [
            ln for ln in await daytalk.lines(conn, sealer, daytalk.diary_date(now_utc.astimezone(tz)), tz, window_override=(since_utc, now_utc))
            if ln.get("where") != "同学群"
        ]
        words_out = [
            {
                "run_id": ln.get("run_id"),
                "at": ln.get("at", ""),
                "text": _short(ln.get("text"), WORD_LEN),
                **({"answering": _short(ln["asked"], 120)} if ln.get("asked") else {}),
                **({"where": ln["where"]} if ln.get("where") else {}),
            }
            for ln in new_lines[-20:]
        ]
        details["his_words"] = words_out
        hit_words = [w for w in words_out if _WORD_FRICTION_RE.search(w["text"])]
        for w in hit_words[-5:]:
            signals.append({
                "id": f"word:{w.get('run_id') or w['at']}",
                "kind": "user_word",
                "summary": f"设计约定反馈（{w['at']}）：{_short(w['text'], 120)}",
                "at": w["at"],
            })
        if not hit_words and len(words_out) >= _WORDS_BATCH_TRIGGER:
            signals.append({
                "id": f"words_batch:{words_out[-1].get('run_id') or len(words_out)}",
                "kind": "user_activity",
                "summary": f"新增 {len(words_out)} 条本人对话原话，可结合近期使用感受核查顺手度",
                "at": words_out[-1].get("at", ""),
            })
    except Exception as exc:  # noqa: BLE001
        details["his_words"] = {"unavailable": f"{type(exc).__name__}"}

    # 3) since 之后新增的「没懂 / 别发这种」消息标记
    try:
        rows = await conn.fetch(
            """SELECT k.message_id, k.verdict, k.updated_at, k.handled_note, m.parts
               FROM chat_message_marks k JOIN chat_messages m ON m.id = k.message_id
               WHERE k.updated_at > $1 AND k.verdict = ANY($2::text[])
               ORDER BY k.updated_at DESC LIMIT 8""",
            since_utc, list(growth.NEEDS_ANSWER),
        )
        new_marks = []
        for r in rows:
            said = growth._text_of(sealer, r["parts"])
            item = {
                "message_id": int(r["message_id"]),
                "his_mark": growth.VERDICTS.get(r["verdict"], r["verdict"]),
                "i_said": _short(said, 240),
                "at": r["updated_at"].isoformat(timespec="minutes"),
            }
            if r["handled_note"]:
                item["answer"] = _short(sealer.open(r["handled_note"]), 160)
            new_marks.append(item)
            signals.append({
                "id": f"mark:{r['verdict']}:{int(r['message_id'])}",
                "kind": "message_mark",
                "summary": f"用户点「{item['his_mark']}」：{_short(said, 100)}",
                "at": item["at"],
            })
        details["message_marks"] = {"new_not_landed": new_marks, "summary_14d": await growth.marks_block(conn, sealer)}
    except Exception as exc:  # noqa: BLE001
        details["message_marks"] = {"unavailable": f"{type(exc).__name__}"}

    # 4) since 之后新被拒/撤销的建议卡 & 台面收起卡
    try:
        c_rows = await conn.fetch(
            """SELECT id, kind, title, status, decided_by, decided_at, action
               FROM butler_items
               WHERE mode='suggested' AND decided_at > $1 AND status IN ('rejected', 'undone', 'later')
               ORDER BY decided_at DESC LIMIT 8""",
            since_utc,
        )
        new_rejected = []
        for r in c_rows:
            if _decider(r["decided_by"]) != "by_him":
                continue
            try:
                act = json.loads(sealer.open(r["action"]) or "{}")
            except (ValueError, TypeError):
                act = {}
            title = _short(sealer.open(r["title"]), 80)
            entry = {
                "id": int(r["id"]),
                "kind": r["kind"],
                "title": title,
                "status": r["status"],
                "at": r["decided_at"].isoformat(timespec="minutes"),
            }
            if act.get("answer"):
                entry["his_answer"] = _short(act["answer"], 160)
            new_rejected.append(entry)
            signals.append({
                "id": f"card:{r['kind']}:{r['status']}:{int(r['id'])}",
                "kind": "card_rejected",
                "summary": f"建议卡（{r['kind']}）被{r['status']}：{title}",
                "at": entry["at"],
            })
        details["cards"] = {"new_rejected": new_rejected, "summary_14d": await cards(conn, sealer)}
    except Exception as exc:  # noqa: BLE001
        details["cards"] = {"unavailable": f"{type(exc).__name__}"}

    try:
        dm_rows = await conn.fetch(
            """SELECT id, title_sealed, verdict, created_at FROM desk_card_marks
               WHERE created_at > $1 AND card_id NOT IN ('empty', 'calm-desk')
               ORDER BY id DESC LIMIT 8""",
            since_utc,
        )
        new_dm = [
            {
                "id": int(r["id"]),
                "title": _short(sealer.open(r["title_sealed"]) if r["title_sealed"] else "", 80),
                "his_mark": r["verdict"],
                "at": r["created_at"].isoformat(timespec="minutes"),
            }
            for r in dm_rows
        ]
        details["desk_marks"] = new_dm
        for m in new_dm:
            if m["his_mark"] == "hide":
                signals.append({
                    "id": f"desk_hide:{m['id']}",
                    "kind": "desk_mark",
                    "summary": f"台面卡被收起：{m['title']}",
                    "at": m["at"],
                })
    except Exception as exc:  # noqa: BLE001
        details["desk_marks"] = {"unavailable": f"{type(exc).__name__}"}

    # 5) 虹夏排歌秒切（since 之后 >=2 首才构成摩擦信号）
    try:
        m_prov = domain_registry.get_music_analytics_providers()
        sk_rows = (
            await m_prov.feedback_early_skips_fn(conn, since_utc, EARLY, 8)
            if (m_prov and m_prov.feedback_early_skips_fn is not None)
            else []
        )
        new_skips = [
            {"title": _short(r["title"], 60), "artist": _short(r["artist"], 40), "at": r["started_at"].isoformat(timespec="minutes")}
            for r in sk_rows
        ]
        details["music_skips"] = new_skips
        if len(new_skips) >= 2:
            signals.append({
                "id": f"music:early_skips:{len(new_skips)}",
                "kind": "music_skip",
                "summary": f"虹夏排歌新增 {len(new_skips)} 首很快被切掉（如《{new_skips[0]['title']}》）",
                "at": new_skips[0]["at"],
            })
    except Exception as exc:  # noqa: BLE001
        details["music_skips"] = {"unavailable": f"{type(exc).__name__}"}

    # 6) 派活失败 / 废弃 / 驳回交付单（排除自进化自身后台止损/废弃记录，避免自产自销循环触发）
    try:
        d_rows = await conn.fetch(
            """SELECT id, project, title, state, updated_at FROM dev_deliverables
               WHERE updated_at > $1
                 AND state IN ('discarded', 'failed', 'rejected')
                 AND (state = 'rejected' OR (coalesce(origin, '') <> 'self-evolve' AND coalesce(event_id, '') NOT LIKE 'evolve-%'))
               ORDER BY updated_at DESC LIMIT 6""",
            since_utc,
        )
        new_bad = [
            {"id": int(r["id"]), "project": r["project"], "title": _short(r["title"], 80), "state": r["state"],
             "at": r["updated_at"].isoformat(timespec="minutes")}
            for r in d_rows
        ]
        details["bad_deliverables"] = new_bad
        for b in new_bad:
            signals.append({
                "id": f"deliverable:{b['state']}:{b['id']}",
                "kind": "deliverable",
                "summary": f"交付单 #{b['id']}（{b['project']}）状态 {b['state']}：{b['title']}",
                "at": b["at"],
            })
    except Exception as exc:  # noqa: BLE001
        details["bad_deliverables"] = {"unavailable": f"{type(exc).__name__}"}

    # 7) 虹夏新记下的界面/执行经验与规矩（lesson:* / rule:*）
    try:
        l_rows = await conn.fetch(
            """SELECT key, body, updated_at FROM butler_notes
               WHERE (key LIKE 'lesson:%' OR key LIKE 'rule:%') AND updated_at > $1
               ORDER BY updated_at DESC LIMIT 10""",
            since_utc,
        )
        new_lessons = [
            {"key": r["key"], "body": _short(sealer.open(r["body"]), 260), "at": r["updated_at"].isoformat(timespec="minutes")}
            for r in l_rows
        ]
        details["lessons"] = new_lessons
        for ls in new_lessons:
            if ls["key"].startswith(("lesson:ux:", "lesson:exec:", "rule:")):
                signals.append({
                    "id": f"lesson:{ls['key']}",
                    "kind": "lesson",
                    "summary": f"虹夏新经验（{ls['key']}）：{_short(ls['body'], 120)}",
                    "at": ls["at"],
                })
    except Exception as exc:  # noqa: BLE001
        details["lessons"] = {"unavailable": f"{type(exc).__name__}"}

    # 8) 对话排队 / 慢回合 / 慢工具（仅对 since 之后新出现的慢回合触发摩擦）
    try:
        turns = await chat_timing.owner_turns(conn, since_utc, now_utc)
        timing = chat_timing.summarize_rows(turns)
        slow_rows = [r for r in turns if r["wait_s"] >= _SLOW_WAIT_S or r["total_s"] >= _SLOW_TOTAL_S][:5]
        # 只在这批慢轮中找慢工具。先按耗时筛选再截断，不能被高频快工具挤掉。
        tools = chat_timing.summarize_rows(slow_rows, tool_limit=None)["tools"]
        slow_tools = sorted(
            (t for t in tools if (t["p90_ms"] or 0) >= _SLOW_TOOL_P90_MS),
            key=lambda t: t["p90_ms"], reverse=True,
        )
        details["chat_timing"] = {
            "turns": timing["n"],
            "waited_gt_2s": timing["waited_gt_2s"],
            "total_s": {"p50": timing["p50_s"], "p90": timing["p90_s"]},
            "first_visible_ms": {
                "p50": timing["first_visible_p50_ms"],
                "p90": timing["first_visible_p90_ms"],
            },
            "slow_tools": slow_tools[:5],
        }
        details["slow_turns_since"] = [
            {"inbox_id": int(r["id"]), "wait_s": round(float(r["wait_s"] or 0), 1),
             "total_s": round(float(r["total_s"] or 0), 1), "at": r["created_at"].isoformat(timespec="minutes")}
            for r in slow_rows
        ]
        if slow_rows:
            worst = max(details["slow_turns_since"], key=lambda x: x["total_s"])
            signals.append({
                "id": f"timing:slow_turn:{worst['inbox_id']}",
                "kind": "chat_timing",
                "summary": f"新增 {len(slow_rows)} 轮慢对话（最慢排队 {worst['wait_s']}s / 总耗时 {worst['total_s']}s）",
                "at": worst["at"],
            })
            for tl in slow_tools[:3]:
                signals.append({
                    "id": f"timing:slow_tool:{tl['name']}",
                    "kind": "slow_tool",
                    "summary": f"慢工具 {tl['name']}（p90={tl['p90_ms']}ms，调用 {tl.get('count', 0)} 次）",
                    "at": now_utc.isoformat(timespec="seconds"),
                })
    except Exception as exc:  # noqa: BLE001
        details["chat_timing"] = {"unavailable": f"{type(exc).__name__}"}

    return {
        "ok": True,
        "generated_at": now_utc.isoformat(timespec="seconds"),
        "since": since_utc.isoformat(timespec="seconds"),
        "has_new": bool(signals),
        "signal_count": len(signals),
        "signals": signals,
        "details": details,
    }


__all__ = ["block", "cards", "deliverables", "desk_marks", "evolve_signals", "his_words", "music", "offer_stats", "portrait_corrections", "reading", "sanctuary_feedback", "HOW_TO_READ"]
