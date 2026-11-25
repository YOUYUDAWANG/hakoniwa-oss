"""缪斯式对话主轴与侧栏相关记忆（2026-11-23，年轮  / ）。

设计说明决定：
- 「能够像缪斯那样上下文管理做好 就是能有一个主对话 还有其他的次对话 像主对话就是可以什么话都可以和它说
   这个对话就可以能够一直用 而其他的次对话就像是ChatGPT那样 一个事开一个对话的那种感觉」（）
- 「撤掉之前的默认的3个常驻位吧 然后顶上默认叫助手吧」（）

职责：
1. 幂等将原先三个项目常驻位（mercari / hakoniwa / music）解绑为普通历史对话（零数据丢失），
   并将原「助手找你」（settings: chat.her_thread）就地升级或创建为唯一顶置主对话「助手」（pin_key='main'）。
2. 为长主对话提供按消息 id 切片的分页读取辅助，让「助手」主对话可以一直聊下去而不卡顿。
3. 为对话页右侧面板挑选与当前分支内容真正相关的个人记忆（画像、随身笔记、日记关键词命中），纯本地库检索不阻塞渲染。
"""

from __future__ import annotations

from datetime import date
import logging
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
MAIN_THREAD_TITLE = "助手"
HER_THREAD_KEY = "chat.her_thread"
RETIRED_PIN_KEYS: tuple[str, ...] = ("mercari", "hakoniwa", "music")
PINS: tuple[tuple[str, str], ...] = ((MAIN_PIN_KEY, MAIN_THREAD_TITLE),)
PIN_LABEL: dict[str, str] = dict(PINS)


async def ensure_main_thread(conn: asyncpg.Connection, sealer: Sealer) -> int:
    """幂等确保唯一常驻主对话「助手」（pin_key='main'）就位，并解绑旧的 3 个常驻位（保留全部历史会话与消息）。"""
    await conn.execute(
        "UPDATE chat_threads SET pin_key = NULL WHERE pin_key = ANY($1::text[])",
        list(RETIRED_PIN_KEYS),
    )

    row = await conn.fetchrow("SELECT id, title, archived FROM chat_threads WHERE pin_key = $1", MAIN_PIN_KEY)
    if row is not None:
        tid = int(row["id"])
        cur_title = sealer.open(row["title"]) if row["title"] else ""
        if cur_title != MAIN_THREAD_TITLE or row["archived"]:
            await conn.execute(
                "UPDATE chat_threads SET title = $2, archived = false WHERE id = $1",
                tid,
                sealer.seal(MAIN_THREAD_TITLE),
            )
        await _sync_her_thread_setting(conn, tid)
        return tid

    raw_her = await conn.fetchval("SELECT value FROM settings WHERE key = $1", HER_THREAD_KEY)
    if raw_her and str(raw_her).isdigit():
        promoted = await conn.fetchval(
            "UPDATE chat_threads SET pin_key = $2, title = $3, archived = false WHERE id = $1 RETURNING id",
            int(raw_her),
            MAIN_PIN_KEY,
            sealer.seal(MAIN_THREAD_TITLE),
        )
        if promoted is not None:
            await _sync_her_thread_setting(conn, int(promoted))
            return int(promoted)

    tid = await conn.fetchval(
        """INSERT INTO chat_threads(title, pin_key) VALUES ($1, $2)
           ON CONFLICT (pin_key) WHERE pin_key IS NOT NULL
           DO UPDATE SET title = EXCLUDED.title, archived = false
           RETURNING id""",
        sealer.seal(MAIN_THREAD_TITLE),
        MAIN_PIN_KEY,
    )
    await _sync_her_thread_setting(conn, int(tid))
    return int(tid)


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


async def slice_thread_messages(
    conn: asyncpg.Connection,
    thread_id: int,
    *,
    limit: int | None = None,
    before_id: int | None = None,
) -> tuple[list[Any], bool, int | None]:
    """读取一段对话的消息。未传 limit/before_id 时取全量（保持兼容）；传了则取最新或 before_id 之前的窗口。"""
    if limit is None and before_id is None:
        rows = await conn.fetch("SELECT * FROM chat_messages WHERE thread_id = $1 ORDER BY id", thread_id)
        earliest = int(rows[0]["id"]) if rows else None
        return list(rows), False, earliest

    eff_limit = max(20, min(int(limit or 120), 500))
    desc_rows = await conn.fetch(
        """SELECT * FROM chat_messages
           WHERE thread_id = $1 AND ($2::bigint IS NULL OR id < $2)
           ORDER BY id DESC LIMIT $3""",
        thread_id,
        before_id,
        eff_limit + 1,
    )
    has_more = len(desc_rows) > eff_limit
    picked = list(reversed(desc_rows[:eff_limit]))
    earliest = int(picked[0]["id"]) if picked else None
    return picked, has_more, earliest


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
