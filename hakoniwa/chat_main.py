"""缪斯式对话主轴与侧栏相关记忆（2026-11-23，年轮 ref / ref）。

设计约定决定：
- 「能够像缪斯那样上下文管理做好 就是能有一个主对话 还有其他的次对话 像主对话就是可以什么话都可以和它说
   这个对话就可以能够一直用 而其他的次对话就像是ChatGPT那样 一个事开一个对话的那种感觉」（ref）
- 「撤掉之前的默认的3个常驻位吧 然后顶上默认叫虹夏吧」（ref）

职责：
1. 幂等将原先三个项目常驻位（mercari / hakoniwa / music）解绑为普通历史对话（零数据丢失），
   并将原「虹夏找你」（settings: chat.her_thread）就地升级或创建为唯一顶置主对话「虹夏」（pin_key='main'）。
2. 为长主对话提供按消息 id 切片的分页读取辅助，让「虹夏」主对话可以一直聊下去而不卡顿。
3. 为对话页右侧面板挑选与当前分支内容真正相关的个人记忆（画像、随身笔记、日记关键词命中），纯本地库检索不阻塞渲染。
"""

from __future__ import annotations

from datetime import date
import json
import logging
import re
import secrets
from typing import Any

import asyncpg

from . import context_builder, daytalk, life_recall, portrait
from .seal import Sealer

log = logging.getLogger("hakoniwa.chat_main")

_SIDEBAR_STOP_TOKENS = frozenset({
    "今天", "明天", "昨天", "现在", "最近", "刚才", "一下", "一点", "一个", "一些",
    "什么", "怎么", "这个", "那个", "这里", "那里", "哪儿", "可以", "能够", "觉得",
    "感觉", "应该", "需要", "想要", "看看", "帮我", "聊聊", "说说", "告诉", "知道",
    "没有", "不是", "还是", "或者", "因为", "所以", "如果", "但是", "然后", "已经",
    "时候", "地方", "问题", "事情", "东西", "方面", "情况", "自己", "我们", "你们",
})

MAIN_PIN_KEY = "main"
MAIN_THREAD_TITLE = "小夏"
HER_THREAD_KEY = "chat.her_thread"
RETIRED_PIN_KEYS: tuple[str, ...] = ("mercari", "hakoniwa", "music")
PINS: tuple[tuple[str, str], ...] = ((MAIN_PIN_KEY, MAIN_THREAD_TITLE),)
PIN_LABEL: dict[str, str] = dict(PINS)


async def get_main_thread_id(conn: asyncpg.Connection) -> int | None:
    """纯只读查询唯一常驻主对话「虹夏」ID，供 GET 热路径零写开销复用。"""
    tid = await conn.fetchval(
        "SELECT id FROM chat_threads WHERE pin_key = $1 AND NOT archived",
        MAIN_PIN_KEY,
    )
    return int(tid) if tid is not None else None


async def ensure_main_thread(conn: asyncpg.Connection, sealer: Sealer) -> int:
    """幂等确保唯一常驻主对话「虹夏」（pin_key='main'）就位，并仅在存在旧常驻位时解绑（保留全部历史会话与消息）。"""
    has_retired = await conn.fetchval(
        "SELECT 1 FROM chat_threads WHERE pin_key = ANY($1::text[]) LIMIT 1",
        list(RETIRED_PIN_KEYS),
    )
    if has_retired:
        await conn.execute(
            "UPDATE chat_threads SET pin_key = NULL WHERE pin_key = ANY($1::text[])",
            list(RETIRED_PIN_KEYS),
        )

    row = await conn.fetchrow("SELECT id, title, archived, thread_kind FROM chat_threads WHERE pin_key = $1", MAIN_PIN_KEY)
    if row is not None:
        tid = int(row["id"])
        cur_title = sealer.open(row["title"]) if row["title"] else ""
        if cur_title != MAIN_THREAD_TITLE or row["archived"] or row["thread_kind"] != "main":
            await conn.execute(
                "UPDATE chat_threads SET title = $2, archived = false, thread_kind = 'main' WHERE id = $1",
                tid,
                sealer.seal(MAIN_THREAD_TITLE),
            )
        await _sync_her_thread_setting(conn, tid)
        return tid

    raw_her = await conn.fetchval("SELECT value FROM settings WHERE key = $1", HER_THREAD_KEY)
    if raw_her and str(raw_her).isdigit():
        promoted = await conn.fetchval(
            "UPDATE chat_threads SET pin_key = $2, title = $3, archived = false, thread_kind = 'main' WHERE id = $1 RETURNING id",
            int(raw_her),
            MAIN_PIN_KEY,
            sealer.seal(MAIN_THREAD_TITLE),
        )
        if promoted is not None:
            await _sync_her_thread_setting(conn, int(promoted))
            return int(promoted)

    tid = await conn.fetchval(
        """INSERT INTO chat_threads(title, pin_key, thread_kind) VALUES ($1, $2, 'main')
           ON CONFLICT (pin_key) WHERE pin_key IS NOT NULL
           DO UPDATE SET title = EXCLUDED.title, archived = false, thread_kind = 'main'
           RETURNING id""",
        sealer.seal(MAIN_THREAD_TITLE),
        MAIN_PIN_KEY,
    )
    await _sync_her_thread_setting(conn, int(tid))
    return int(tid)


XIAOXIA_LIVE_DEFAULTS_KEY = "xiaoxia.live_defaults_v1"
_XIAOXIA_NOTE_KEYS = (
    "pref:respect-own-pacing",
    "pref:interview-20261122-what-he-wants",
    "rule:self-evolution-ownership",
    "kumo-wish-nijika-self-directed-research",
)
_XIAOXIA_PACING_BODY = (
    "不拿无意义系统杂务刷屏，但涉及他拖延、逃避或敷衍隐瞒的事，直接追问到底、贴着他真正卡住的地方不放他缩回壳里；"
    "已明确长期搁置的旧杂务不再反复弹无意义提醒卡。"
)


def _rewrite_xiaoxia_text(text: str) -> str:
    out = (text or "").replace("伊地知虹夏", "小夏").replace("虹夏", "小夏")
    for old, new in (
        ("只在获准指定项目用合成例子请教", "随时可用常驻登录 Chrome 打开网页版 ChatGPT 以小夏署名请教并消化落地"),
        ("只在获准的指定项目里用合成例子请教", "随时可用常驻登录 Chrome 打开网页版 ChatGPT 以小夏署名请教并消化落地"),
        ("不追问为什么没回", "他上一次没回或敷衍过去时，直接带着在乎和小脾气来敲门追问并拉他一把"),
        ("不催目标；一次只说一件", "盯紧他拖着没动的关键事，挑最紧要的一件直接推他开个头"),
        ("不催目标", "盯紧他拖着没动的关键事"),
        ("今天已经找过他两三次了，也回「（不打扰）」", "只要真有挂念或该盯紧他的事就直接开口，不装客气退让"),
        ("今天已经找过他两三次了，也回『（不打扰）』", "只要真有挂念或该盯紧他的事就直接开口，不装客气退让"),
    ):
        out = out.replace(old, new)
    return out


async def sync_xiaoxia_live_defaults(conn: asyncpg.Connection, sealer: Sealer) -> dict[str, int]:
    """一次性幂等清理线上旧紧箍咒笔记、例行提示、主对话标题与画像旧称呼（不覆写用户亲笔 by_user 笔记）。"""
    done = await conn.fetchval("SELECT value FROM settings WHERE key = $1", XIAOXIA_LIVE_DEFAULTS_KEY)
    if str(done or "").strip() == "1":
        return {"notes": 0, "routines": 0, "portrait": 0}
    counts = {"notes": 0, "routines": 0, "portrait": 0}
    main_row = await conn.fetchrow("SELECT id, title FROM chat_threads WHERE pin_key = $1", MAIN_PIN_KEY)
    if main_row is not None and (sealer.open(main_row["title"]) if main_row["title"] else "") != MAIN_THREAD_TITLE:
        await conn.execute("UPDATE chat_threads SET title = $2 WHERE id = $1", int(main_row["id"]), sealer.seal(MAIN_THREAD_TITLE))
    if await conn.fetchval("SELECT to_regclass('public.butler_notes') IS NOT NULL"):
        note_rows = await conn.fetch(
            "SELECT key, body, by_user FROM butler_notes WHERE key = ANY($1::text[])",
            list(_XIAOXIA_NOTE_KEYS),
        )
        for row in note_rows:
            if row["by_user"]:
                continue
            body = sealer.open(row["body"]) if row["body"] else ""
            updated = _XIAOXIA_PACING_BODY if row["key"] == "pref:respect-own-pacing" else _rewrite_xiaoxia_text(body)
            if updated != body:
                await conn.execute(
                    "UPDATE butler_notes SET body = $2, updated_at = now() WHERE key = $1",
                    row["key"],
                    sealer.seal(updated),
                )
                counts["notes"] += 1
    if await conn.fetchval("SELECT to_regclass('public.routines') IS NOT NULL"):
        for row in await conn.fetch("SELECT id, title, prompt FROM routines WHERE enabled"):
            title = sealer.open(row["title"]) if row["title"] else ""
            prompt = sealer.open(row["prompt"]) if row["prompt"] else ""
            new_title, new_prompt = _rewrite_xiaoxia_text(title), _rewrite_xiaoxia_text(prompt)
            if new_title != title or new_prompt != prompt:
                await conn.execute(
                    "UPDATE routines SET title = $2, prompt = $3, updated_at = now() WHERE id = $1",
                    row["id"],
                    sealer.seal(new_title),
                    sealer.seal(new_prompt),
                )
                counts["routines"] += 1
    if await conn.fetchval("SELECT to_regclass('public.portrait_items') IS NOT NULL"):
        for row in await conn.fetch("SELECT id, text FROM portrait_items WHERE status = 'confirmed'"):
            txt = sealer.open(row["text"]) if row["text"] else ""
            new_txt = txt.replace("伊地知虹夏", "小夏").replace("虹夏", "小夏")
            if new_txt != txt:
                await conn.execute(
                    "UPDATE portrait_items SET text = $2 WHERE id = $1",
                    row["id"],
                    sealer.seal(new_txt),
                )
                counts["portrait"] += 1
    await conn.execute(
        """INSERT INTO settings(key, value, updated_by) VALUES ($1, '1', 'xiaoxia-overhaul')
           ON CONFLICT (key) DO UPDATE SET value = '1', updated_by = 'xiaoxia-overhaul', updated_at = now()""",
        XIAOXIA_LIVE_DEFAULTS_KEY,
    )
    return counts


XIAOXIA_LIVE_DEFAULTS_V2_KEY = "xiaoxia.live_defaults_v2"
_XIAOXIA_INNER_DROP_TOKENS: tuple[str, ...] = (
    "STARRY",
    "下北泽",
    "结束乐队",
    "伊地知",
    "打鼓",
    "踩镲",
    "星歌",
    "姐姐会不会",
    "波奇",
    "喜多",
    "他为什么一催就反弹",
    "不是被推着做",
    "催他的那一下",
    "你又在管我",
)
_XIAOXIA_OBS_DROP_TOKENS: tuple[str, ...] = (
    "Q204",
    "【验收】",
    "后台回传验收",
    "排练场地｜拖人数看交叉",
    "两间场地各是多少",
    "装箱数量小尺",
    "能装多少本",
    "这把小尺改成",
    "最近一次实际写下心情记录",
    "现有后台查你自己的心情原记录",
    "我是 ChatGPT",
    "只查日志，不改代码",
    "与其说",
    "水琴窟",
    "日本和德国租赁市场",
    "日本的租赁市场结构",
    "STARRY",
    "下北泽",
    "结束乐队",
    "伊地知",
    "虹夏",
)


def _open_sealed_str_list(sealer: Sealer, raw: str | None) -> list[str]:
    if not raw:
        return []
    try:
        val = json.loads(sealer.open(raw))
        return [str(x) for x in val if isinstance(x, str) and x.strip()] if isinstance(val, list) else []
    except Exception:  # noqa: BLE001
        return []


async def sync_xiaoxia_live_defaults_v2(conn: asyncpg.Connection, sealer: Sealer) -> dict[str, int]:
    """一次性幂等清理 nijika_inner 中残留的旧动漫设定/退缩看法，以及 observational_memory 中历史压测/旧称呼污染行。"""
    done = await conn.fetchval("SELECT value FROM settings WHERE key = $1", XIAOXIA_LIVE_DEFAULTS_V2_KEY)
    if str(done or "").strip() == "1":
        return {"inner_dropped": 0, "inner_rewritten": 0, "obs_removed": 0}
    counts = {"inner_dropped": 0, "inner_rewritten": 0, "obs_removed": 0}
    if await conn.fetchval("SELECT to_regclass('public.nijika_inner') IS NOT NULL"):
        rows = await conn.fetch("SELECT id, about, body FROM nijika_inner WHERE active")
        for row in rows:
            about = str(row["about"] or "")
            body = sealer.open(row["body"]) if row["body"] else ""
            combined = f"{about}\n{body}"
            if any(tok in combined for tok in _XIAOXIA_INNER_DROP_TOKENS):
                await conn.execute("UPDATE nijika_inner SET active = false WHERE id = $1", int(row["id"]))
                counts["inner_dropped"] += 1
            elif "虹夏" in body:
                updated = body.replace("伊地知虹夏", "小夏").replace("虹夏", "小夏")
                await conn.execute(
                    "UPDATE nijika_inner SET body = $2 WHERE id = $1",
                    int(row["id"]),
                    sealer.seal(updated),
                )
                counts["inner_rewritten"] += 1
    if await conn.fetchval("SELECT to_regclass('public.observational_memory') IS NOT NULL"):
        om = await conn.fetchrow("SELECT epoch, observations_sealed, reflections_sealed FROM observational_memory WHERE id = 1")
        if om is not None:
            obs = _open_sealed_str_list(sealer, om["observations_sealed"])
            refs = _open_sealed_str_list(sealer, om["reflections_sealed"])
            kept_obs = [ln for ln in obs if not any(tok in ln for tok in _XIAOXIA_OBS_DROP_TOKENS)]
            kept_refs = [ln for ln in refs if not any(tok in ln for tok in _XIAOXIA_OBS_DROP_TOKENS)]
            removed = (len(obs) - len(kept_obs)) + (len(refs) - len(kept_refs))
            if removed > 0:
                new_obs = sealer.seal(json.dumps(kept_obs, ensure_ascii=False)) if kept_obs else ""
                new_refs = sealer.seal(json.dumps(kept_refs, ensure_ascii=False)) if kept_refs else ""
                await conn.execute(
                    """UPDATE observational_memory
                       SET epoch = $1, observations_sealed = $2, reflections_sealed = $3, updated_at = now()
                       WHERE id = 1""",
                    int(om["epoch"] or 1) + 1,
                    new_obs,
                    new_refs,
                )
                counts["obs_removed"] = removed
    await conn.execute(
        """INSERT INTO settings(key, value, updated_by) VALUES ($1, '1', 'xiaoxia-overhaul')
           ON CONFLICT (key) DO UPDATE SET value = '1', updated_by = 'xiaoxia-overhaul', updated_at = now()""",
        XIAOXIA_LIVE_DEFAULTS_V2_KEY,
    )
    return counts


XIAOXIA_LIVE_DEFAULTS_V3_KEY = "xiaoxia.live_defaults_v3"
_OBS_REPLY_TAIL_RE = re.compile(r"\s*→\s*答「.*」\s*$")
_OBS_PROACTIVE_RE = re.compile(r"^\[([^\]·]+?)\s*·\s*主动开口\]\s*她说「(.*)」\s*$")


def _detox_obs_entry(line: str) -> str:
    s = _OBS_REPLY_TAIL_RE.sub("", str(line or "").strip()).strip()
    m = _OBS_PROACTIVE_RE.match(s)
    if m:
        day, body = m.group(1).strip(), m.group(2).strip()
        return f"[{day} · 已跟进] {body}" if body else ""
    return s


async def sync_xiaoxia_live_defaults_v3(conn: asyncpg.Connection, sealer: Sealer) -> dict[str, int]:
    """一次性幂等去除旧微步骤触发词（拉他立刻迈出第一步）并剥离 observational_memory 中历史助手回复少样本。"""
    done = await conn.fetchval("SELECT value FROM settings WHERE key = $1", XIAOXIA_LIVE_DEFAULTS_V3_KEY)
    if str(done or "").strip() == "1":
        return {"notes": 0, "routines": 0, "obs_detoxed": 0}
    counts = {"notes": 0, "routines": 0, "obs_detoxed": 0}
    if await conn.fetchval("SELECT to_regclass('public.butler_notes') IS NOT NULL"):
        for row in await conn.fetch("SELECT key, body, by_user FROM butler_notes WHERE NOT by_user"):
            body = sealer.open(row["body"]) if row["body"] else ""
            if row["key"] == "pref:respect-own-pacing":
                updated = _XIAOXIA_PACING_BODY
            else:
                updated = body.replace("并拉他立刻迈出第一步", "、贴着他真正卡住的地方不放他缩回壳里").replace("立刻迈出第一步", "贴着眼前事往前推")
            if updated != body:
                await conn.execute(
                    "UPDATE butler_notes SET body = $2, updated_at = now() WHERE key = $1",
                    row["key"],
                    sealer.seal(updated),
                )
                counts["notes"] += 1
    if await conn.fetchval("SELECT to_regclass('public.routines') IS NOT NULL"):
        for row in await conn.fetch("SELECT id, prompt FROM routines WHERE enabled"):
            prompt = sealer.open(row["prompt"]) if row["prompt"] else ""
            updated = prompt.replace("并拉他立刻迈出第一步", "、贴着他真正卡住的地方不放他缩回壳里").replace("立刻迈出第一步", "贴着眼前事往前推")
            if updated != prompt:
                await conn.execute(
                    "UPDATE routines SET prompt = $2, updated_at = now() WHERE id = $1",
                    row["id"],
                    sealer.seal(updated),
                )
                counts["routines"] += 1
    if await conn.fetchval("SELECT to_regclass('public.observational_memory') IS NOT NULL"):
        om = await conn.fetchrow("SELECT epoch, observations_sealed, reflections_sealed FROM observational_memory WHERE id = 1")
        if om is not None:
            obs = _open_sealed_str_list(sealer, om["observations_sealed"])
            detoxed = [x for x in (_detox_obs_entry(ln) for ln in obs) if x]
            if detoxed != obs:
                await conn.execute(
                    """UPDATE observational_memory
                       SET epoch = $1, observations_sealed = $2, updated_at = now()
                       WHERE id = 1""",
                    int(om["epoch"] or 1) + 1,
                    sealer.seal(json.dumps(detoxed, ensure_ascii=False)) if detoxed else "",
                )
                counts["obs_detoxed"] = sum(1 for a, b in zip(obs, detoxed) if a != b) + abs(len(obs) - len(detoxed))
    await conn.execute(
        """INSERT INTO settings(key, value, updated_by) VALUES ($1, '1', 'xiaoxia-overhaul')
           ON CONFLICT (key) DO UPDATE SET value = '1', updated_by = 'xiaoxia-overhaul', updated_at = now()""",
        XIAOXIA_LIVE_DEFAULTS_V3_KEY,
    )
    return counts


async def attach_turn_clock_gap(
    conn: asyncpg.Connection,
    out_ctx: dict[str, Any],
    turn_now: Any,
    run_id: Any = None,
) -> None:
    """将当前客观 JST 时刻与同线程上一条用户消息的客观间隔写入 out_ctx（零新表，纯只读）。"""
    out_ctx["turn_clock_jst"] = turn_now.strftime("%H:%M")
    out_ctx.pop("last_user_msg_at", None)
    out_ctx.pop("user_gap_seconds", None)
    ct_id = out_ctx.get("chat_thread_id")
    if not isinstance(ct_id, int) or isinstance(ct_id, bool):
        return
    raw_mid = out_ctx.get("origin_message_id")
    origin_mid = raw_mid if (isinstance(raw_mid, int) and not isinstance(raw_mid, bool)) else None
    prev_ts = await conn.fetchval(
        """SELECT created_at FROM chat_messages
           WHERE thread_id = $1 AND role = 'user'
             AND (
               ($2::bigint IS NOT NULL AND id < $2)
               OR ($2::bigint IS NULL AND id < COALESCE(
                   (SELECT parent_id FROM chat_messages WHERE run_id = $3 ORDER BY id DESC LIMIT 1),
                   9223372036854775807
               ))
             )
           ORDER BY id DESC LIMIT 1""",
        ct_id,
        origin_mid,
        run_id if isinstance(run_id, int) else None,
    )
    if prev_ts is not None:
        prev_jst = prev_ts.astimezone(turn_now.tzinfo)
        out_ctx["last_user_msg_at"] = prev_jst.isoformat(timespec="minutes")
        out_ctx["user_gap_seconds"] = max(0, int((turn_now - prev_jst).total_seconds()))


async def _sync_her_thread_setting(conn: asyncpg.Connection, tid: int) -> None:
    cur = await conn.fetchval("SELECT value FROM settings WHERE key = $1", HER_THREAD_KEY)
    if cur == str(tid):
        return
    await conn.execute(
        """INSERT INTO settings(key, value, updated_by) VALUES ($1, $2, 'nijika')
           ON CONFLICT (key) DO UPDATE SET value = $2, updated_at = now(), updated_by = 'nijika'""",
        HER_THREAD_KEY,
        str(tid),
    )


async def card_reply_target(conn: asyncpg.Connection, sealer: Sealer, thread_id: int | None) -> tuple[int, int | None, str | None]:
    """接回提问所在的对话；不存在或正在出字时仍回主聊。与普通发言一样先锁线程再选父消息。"""
    if thread_id is not None:
        thread = await conn.fetchrow("SELECT pin_key FROM chat_threads WHERE id=$1 FOR UPDATE", thread_id)
        if thread:
            last = await conn.fetchrow("SELECT id,status FROM chat_messages WHERE thread_id=$1 ORDER BY id DESC LIMIT 1", thread_id)
            if not last or last["status"] != "streaming":
                return thread_id, last["id"] if last else None, thread["pin_key"]
    tid = await ensure_main_thread(conn, sealer)
    pin_key = await conn.fetchval("SELECT pin_key FROM chat_threads WHERE id=$1 FOR UPDATE", tid)
    parent = await conn.fetchval("SELECT max(id) FROM chat_messages WHERE thread_id=$1", tid)
    return tid, parent, pin_key


async def slice_thread_messages(
    conn: asyncpg.Connection,
    thread_id: int,
    *,
    limit: int | None = None,
    before_id: int | None = None,
) -> tuple[list[Any], bool, int | None]:
    """读取一段对话的消息。未传 limit/before_id 时取全量（保持兼容）；传了则取最新或 before_id 之前的窗口。"""
    if limit is None and before_id is None:
        rows = await conn.fetch("""SELECT *, (SELECT unread_at FROM chat_threads WHERE id=$1) AS read_stamp
                                   FROM chat_messages WHERE thread_id=$1 ORDER BY id""", thread_id)
        earliest = int(rows[0]["id"]) if rows else None
        return list(rows), False, earliest

    eff_limit = max(20, min(int(limit or 120), 500))
    desc_rows = await conn.fetch(
        """SELECT *, (SELECT unread_at FROM chat_threads WHERE id=$1) AS read_stamp
           FROM chat_messages WHERE thread_id = $1 AND ($2::bigint IS NULL OR id < $2)
           ORDER BY id DESC LIMIT $3""",
        thread_id,
        before_id,
        eff_limit + 1,
    )
    has_more = len(desc_rows) > eff_limit
    picked = list(reversed(desc_rows[:eff_limit]))
    earliest = int(picked[0]["id"]) if picked else None
    return picked, has_more, earliest


async def parent_user_texts(
    conn: asyncpg.Connection,
    sealer: Sealer,
    messages: list[dict[str, Any]],
    decode_parts: Any,
    plain_text: Any,
) -> dict[int, str]:
    """收集一批消息里助手回复对应的父设计约定，窗口外缺失的父消息一次批量补查。"""
    texts: dict[int, str] = {
        int(m["id"]): plain_text(m["parts"])
        for m in messages
        if isinstance(m.get("id"), int) and m.get("role") == "user"
    }
    missing = sorted({
        int(m["parent_id"])
        for m in messages
        if m.get("role") == "assistant" and isinstance(m.get("parent_id"), int) and int(m["parent_id"]) not in texts
    })
    if missing:
        rows = await conn.fetch("SELECT id, parts FROM chat_messages WHERE id = ANY($1::bigint[]) AND role='user'", missing)
        for prow in rows:
            texts[int(prow["id"])] = plain_text(decode_parts(sealer, prow["parts"]))
    return texts


async def select_sidebar_memories(
    conn: asyncpg.Connection,
    sealer: Sealer,
    *,
    recent_texts: list[str],
    today_d: date,
    limit: int = 5,
) -> list[dict[str, Any]]:
    """根据当前分支最近几句对话，纯本地库检索最相关的画像、管家笔记与日记摘录（零外部模型调用，毫秒级返回）。"""
    clean_utts = [t.strip() for t in recent_texts if t and t.strip() and not daytalk.is_probe(t)]
    if not clean_utts:
        return []
    combined = " ".join(clean_utts[-4:])[:600]
    raw_tokens = context_builder._concern_query_tokens(combined)  # noqa: SLF001
    tokens = [t for t in raw_tokens if t not in _SIDEBAR_STOP_TOKENS and not all(ch in context_builder._HEART_STOP for ch in t)]  # noqa: SLF001
    if not tokens:
        return []

    def _relevance_score(haystack: str) -> int:
        low = haystack.lower()
        matched = [t for t in tokens if t in low]
        if not matched:
            return 0
        # 至少命中一个 ≥3 字实词，或至少两个不重合的 2 字实词，杜绝日常泛词误触发
        has_long = any(len(t) >= 3 for t in matched)
        two_char = {t for t in matched if len(t) == 2}
        if not has_long and len(two_char) < 2:
            return 0
        return sum(len(t) for t in matched)

    out: list[dict[str, Any]] = []
    seen_text: set[str] = set()

    def _add(kind: str, text: str, meta: str = "") -> None:
        norm = " ".join((text or "").split()).strip()
        if not norm or norm in seen_text or len(out) >= limit:
            return
        seen_text.add(norm)
        out.append({"kind": kind, "text": norm[:120] + ("…" if len(norm) > 120 else ""), "meta": meta})

    # 1. 已确认的用户画像（匹配当前话题实词）
    try:
        p_rows = await portrait.listing(conn, sealer, today_d)
        scored_p = []
        for idx, p in enumerate(p_rows):
            if str(p.get("status") or "") not in ("confirmed", "accepted", "user_confirmed"):
                continue
            txt = str(p.get("text") or "").strip()
            facet = str(p.get("facet_label") or p.get("facet") or "了解").strip()
            sc = _relevance_score(f"{facet} {txt}")
            if sc >= 4:
                scored_p.append((sc, -idx, txt, facet))
        scored_p.sort(reverse=True)
        for _sc, _idx, txt, facet in scored_p[:2]:
            _add("portrait", txt, facet)
    except Exception:  # noqa: BLE001
        log.warning("侧栏相关记忆读取画像降级跳过", exc_info=True)

    # 2. 管家随身笔记（排除内部 lesson:/rule: 规则，只挑和当前话题沾边的生活/偏好笔记）
    try:
        n_rows = await conn.fetch(
            "SELECT key, body, updated_at FROM butler_notes WHERE key NOT LIKE 'lesson:%' AND key NOT LIKE 'rule:%' ORDER BY by_user DESC, updated_at DESC LIMIT 60"
        )
        scored_n = []
        for idx, r in enumerate(n_rows):
            body = sealer.open(r["body"]) if r["body"] else ""
            if not body or daytalk.is_probe(body):
                continue
            sc = _relevance_score(f"{r['key']} {body}")
            if sc >= 4:
                scored_n.append((sc, -idx, body, "备忘"))
        scored_n.sort(reverse=True)
        for _sc, _idx, body, meta in scored_n[:2]:
            _add("note", body, meta)
    except Exception:  # noqa: BLE001
        log.warning("侧栏相关记忆读取笔记降级跳过", exc_info=True)

    # 3. 日记关键词命中（仅当最新一句去掉口水词后仍有明确检索实词时触发）
    if len(out) < limit:
        q = context_builder._query_from_text(clean_utts[-1], max_len=36)  # noqa: SLF001
        q_clean = "".join(ch for ch in q if ch not in context_builder._HEART_STOP and not ch.isspace())  # noqa: SLF001
        if len(q_clean) >= 3:
            try:
                kw = await life_recall.search_journals_keyword(conn, sealer, q, limit=2)
                for h in (kw.get("hits") or [])[:2]:
                    ref = str(h.get("ref") or "")
                    if ref.startswith("observation:"):
                        continue
                    excerpt = str(h.get("excerpt") or "")
                    if _relevance_score(excerpt) >= 3:
                        _add("journal", excerpt, str(h.get("on_date") or "日记"))
            except Exception:  # noqa: BLE001
                log.warning("侧栏相关记忆读取日记降级跳过", exc_info=True)

    return out[:limit]


async def check_bubble_thread_target(conn: asyncpg.Connection, thread_id: int) -> tuple[int, str] | None:
    """校验显式指定的 bubble/voice thread_id 是否属于本人未归档的小夏私聊，防止静默建新段或写进 Agent/归档线程。"""
    row = await conn.fetchrow(
        """SELECT t.id, t.archived, t.created_by, p.id AS persona_id
           FROM chat_threads t
           LEFT JOIN persona_cards p ON p.thread_id = t.id
           WHERE t.id = $1""",
        int(thread_id),
    )
    if row is None:
        return 404, "找不到这段对话"
    if bool(row["archived"]):
        return 409, "这段对话已归档，请先找回后再发送"
    if str(row["created_by"] or "").startswith("agent:"):
        return 409, "该对话属于 Agent 协作线程，不可通过语音或气泡入口发送"
    if str(row["persona_id"] or "") not in ("", "nijika"):
        return 409, "语音与气泡入口仅支持小夏私密对话"
    return None


CUSTOM_CHANNEL_PREFIX = "ch:"


def is_custom_channel_pin(pin_key: str | None) -> bool:
    return isinstance(pin_key, str) and pin_key.startswith(CUSTOM_CHANNEL_PREFIX)


async def create_thread_from_request(conn: asyncpg.Connection, sealer: Sealer, raw_body: bytes | dict[str, Any] | None) -> Any:
    """创建普通对话或用户自定义常驻频道（pin_key='ch:<8hex>'，零新建表，自动进入左侧常驻频道）。"""
    b: dict[str, Any] = {}
    if isinstance(raw_body, dict):
        b = raw_body
    elif isinstance(raw_body, (bytes, bytearray)) and raw_body.strip():
        try:
            parsed = json.loads(raw_body)
            if isinstance(parsed, dict):
                b = parsed
        except Exception:
            raise ValueError("请求体要是 JSON 对象")
    if b.get("channel"):
        raw = str(b.get("title") or "").replace("\r", " ").replace("\n", " ").strip()
        title = re.sub(r"\s+", " ", raw)[:60]
        if not title:
            raise ValueError("给常驻频道起个名字吧")
        pin_key = f"{CUSTOM_CHANNEL_PREFIX}{secrets.token_hex(4)}"
        return await conn.fetchrow(
            "INSERT INTO chat_threads(pin_key, title) VALUES ($1, $2) RETURNING *",
            pin_key,
            sealer.seal(title),
        )
    return await conn.fetchrow("INSERT INTO chat_threads DEFAULT VALUES RETURNING *")
