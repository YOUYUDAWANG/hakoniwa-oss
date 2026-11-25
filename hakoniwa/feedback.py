"""「他怎么接的你」：把用户对助手主动做的事的反应整理成一小包，放进她每次拉的上下文（2026-11-13）。

用户 2026-11-13 要她「从记录里面读取经验 获得教训 然后想办法去改进已有的路径」（年轮 ）。
那天给她出了一道复盘题，她翻了几十次工具、去读落盘的原始输出，才拼出「他对我做的事是什么反应」：
材料散在卡片表、提议表、画像表、对话原话里，口径还不一样（系统批量清理掉的卡片看起来和「他没理」一样）。

这里只备料、不下结论（判断归她，年轮 ）：
- 他这两天对她说的原话（对话、回她叩问和带回的话；同学群不算，不是对她说的）；
- 她提的卡片他怎么定的：他亲手定的、没回应自然过期的、系统清理的分开数；最近没被接住的几张带标题和他的回答；
- 音乐等顺手提议的采纳情况；
- 她对他的理解被他纠正或否掉的；
- 她排的歌他听完了多少、哪些很快切掉（第二版，2026-11-13 她复盘时说看不到「是我排的还是他点的、切歌是嫌弃还是听完了」）；
- 台面卡上他点的「做完了 / 收起」，派出去的交付最后上线、丢弃还是失败。
早报有没有被打开目前没有记录，在 how_to_read 里如实说，不让她把「没回应」读成「没看」或「看了不喜欢」。
"""

from __future__ import annotations

import json
from datetime import datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

import asyncpg

from . import daytalk, growth
from .seal import Sealer

WINDOW_DAYS = 14
WORDS_DAYS = 2           # 原话带今天和昨天（按 04:00 换日）
WORDS_MAX = 30           # 最多带这么多句，超了丢最早的
WORD_LEN = 300
NOT_TAKEN_MAX = 8
SYSTEM_DECIDERS = ("p1-cleanup", "m0-cleanup", "auto", "program", "cli")
LAPSE_DECIDERS = ("reach", "follow", "attention-ttl")   # attention-ttl：开着 7 天没人回、到期收起

HOW_TO_READ = (
    "这是他对你主动做的事的反应，是你复盘和攒经验的原料。"
    "卡片里只有 by_him 是他自己的选择；lapsed 是没回应、到期自动收起；by_system 是程序批量清理的，不是他的态度。"
    "his_words 是他这两天对你说的原话，里面的抱怨、纠正、夸奖都是信号。"
    "只把明确回应某条理解的原话当作对那条理解的反馈。采纳或拒绝一个建议只说明那一次怎么选，"
    "不等于证实或否定画像。ignored、lapsed、waiting 都没有他解释原因，不从沉默推断喜恶。"
    "music 里 his_skips_early 是她排的歌被他很快切掉的；desk_marks 是他在台面卡上点的；deliverables 是派出去的活最后的下场。"
    "reading 是近期早报与阅读台制物的网页点开记录（seen_at 有时间表示点开过；旧篇或只在外部推送扫过一眼的没有记录，没点开不等于不喜欢）；"
    "sanctuary 是自留地造物他打开（seen_at）和点心（hearted）的记录。"
    "message_marks 是他亲手在你某句话上点的「懂我 / 没懂 / 别发这种」，是最直接的信号；not_landed 是最近没落到他心里的几句。"
    "看出规律就记成经验（dispatch(op='learn')，按陪伴分寸 lesson:care:*、界面体验 lesson:ux:*、作息经营 lesson:life:*、执行验收 lesson:exec:* 命名，"
    "写清证据、适用条件和反例），下次照着改；只有一次的反应别急着下结论。"
)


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


async def cards(conn: asyncpg.Connection, sealer: Sealer) -> dict[str, Any]:
    rows = await conn.fetch(
        """SELECT id, kind, title, status, decided_by, decided_at, created_at, action, result
           FROM butler_items WHERE mode='suggested' AND created_at > now() - make_interval(days => $1)
           ORDER BY coalesce(decided_at, created_at) DESC""", WINDOW_DAYS)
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
           FROM butler_items WHERE mode='suggested' AND created_at > now() - make_interval(days => $1)
             AND (split_part(coalesce(decided_by,''), ':', 1) IN ('owner','mail'))
           GROUP BY kind ORDER BY count(*) DESC""", WINDOW_DAYS)
    return {"days": WINDOW_DAYS,
            "by_him": {r["kind"]: {"took": r["took"], "passed": r["passed"]} for r in split},
            "lapsed": flat(tally["lapsed"]), "by_system": flat(tally["by_system"]), "waiting": flat(tally["waiting"]),
            "recent_not_taken": not_taken, "recent_choices": choices}


async def offer_stats(conn: asyncpg.Connection) -> list[dict[str, Any]]:
    from .offers import REMARKS
    rows = await conn.fetch(
        """SELECT kind, count(*) AS shown, count(*) FILTER (WHERE outcome='adopted') AS adopted,
                  count(*) FILTER (WHERE outcome='rejected') AS rejected,
                  count(*) FILTER (
                    WHERE outcome='ignored'
                       OR (outcome='shown' AND NOT (kind = ANY($2::text[])) AND shown_at < now() - interval '10 minutes')
                  ) AS ignored
           , count(*) FILTER (WHERE outcome='unknown') AS unknown,
             count(*) FILTER (WHERE action='music.star' AND outcome='adopted') AS starred,
             count(*) FILTER (WHERE outcome='later') AS later, count(*) FILTER (WHERE outcome='muted') AS muted
           FROM nijika_offer_signals WHERE shown_at > now() - make_interval(days => $1) GROUP BY kind ORDER BY count(*) DESC""",
        WINDOW_DAYS, list(REMARKS))
    return [dict(r) for r in rows]


async def portrait_corrections(conn: asyncpg.Connection, sealer: Sealer) -> list[dict[str, Any]]:
    rows = await conn.fetch(
        """SELECT id, facet, text, status, correction, decided_at FROM portrait_items
           WHERE status IN ('corrected','dropped') AND decided_at > now() - interval '30 days'
           ORDER BY decided_at DESC LIMIT 6""")
    out = []
    for r in rows:
        item = {"id": r["id"], "facet": r["facet"], "status": r["status"], "was": _short(sealer.open(r["text"]), 120)}
        if r["correction"]:
            item["his_correction"] = _short(sealer.open(r["correction"]), 160)
        out.append(item)
    return out


EARLY = 0.3   # 听了不到三成就切，算「很快切掉」


async def music(conn: asyncpg.Connection) -> dict[str, Any]:
    rows = await conn.fetch(
        """SELECT queued_by, outcome, count(*) AS n FROM music_plays
           WHERE started_at > now() - interval '7 days' AND queued_by IN ('nijika','user') GROUP BY 1, 2""")
    tally: dict[str, dict[str, int]] = {"her_picks": {}, "his_picks": {}}
    for r in rows:
        tally["her_picks" if r["queued_by"] == "nijika" else "his_picks"][r["outcome"]] = r["n"]
    early = await conn.fetch(
        """SELECT title, artist, started_at FROM music_plays
           WHERE started_at > now() - interval '7 days' AND queued_by = 'nijika' AND outcome IN ('skipped','partial')
             AND duration > 0 AND listened < duration * $1 ORDER BY started_at DESC LIMIT 6""", EARLY)
    return {"days": 7, **tally,
            "his_skips_early": [{"title": _short(r["title"], 60), "artist": _short(r["artist"], 40),
                                 "at": r["started_at"].isoformat(timespec="minutes")} for r in early]}


async def desk_marks(conn: asyncpg.Connection, sealer: Sealer) -> list[dict[str, Any]]:
    rows = await conn.fetch("SELECT title_sealed, verdict, created_at FROM desk_card_marks WHERE created_at > now() - interval '14 days' ORDER BY id DESC LIMIT 8")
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
    for name, fn in (("his_words", lambda: his_words(conn, sealer, now, tz)), ("cards", lambda: cards(conn, sealer)),
                     ("offers", lambda: offer_stats(conn)), ("portrait_corrections", lambda: portrait_corrections(conn, sealer)),
                     ("music", lambda: music(conn)), ("desk_marks", lambda: desk_marks(conn, sealer)),
                     ("deliverables", lambda: deliverables(conn)), ("reading", lambda: reading(conn, sealer)),
                     ("sanctuary", lambda: sanctuary_feedback(conn)), ("message_marks", lambda: message_marks(conn, sealer))):
        try:
            out[name] = await fn()
        except Exception as exc:  # noqa: BLE001 — 单块失败只影响这一块
            out[name] = {"unavailable": f"{type(exc).__name__}：这次没取到"}
    return out


__all__ = ["block", "cards", "deliverables", "desk_marks", "his_words", "music", "offer_stats", "portrait_corrections", "reading", "sanctuary_feedback", "HOW_TO_READ"]
