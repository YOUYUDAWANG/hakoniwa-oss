"""会话自动标题：LibreChat titleConvo 同款——用日常模型给新对话起短名，不是截断第一句。

时机对齐 LibreChat：
- immediate：新开一段对话时，用用户第一句并行生成（侧栏尽快有可读标题）
- final 兜底：第一轮回复落定后若还没有标题，再用用户句 + 回复再试一次

只写 settings 的 chat_title:{root}；已有手改标题不覆盖。
"""

from __future__ import annotations

import logging
import re
from typing import Any

import asyncpg
import httpx

from .brain.llm import LLM, LLMError, load_config
from .seal import Sealer

log = logging.getLogger("hakoniwa.chat_title")

TITLE_PREFIX = "chat_title:"
TITLE_JOBS = frozenset({"ask", "intake", "mentor"})
MAX_TITLE = 40
SYSTEM = (
    "请为下面这段对话起一个自然简洁的标题（6～14 字，使用对话本身的语言，不带引号和末尾标点）。"
    "只输出标题本身，不要任何额外解释。"
)

_STRIP_WRAP = re.compile(r'^[\s"\'「」『』《》【】\[\]()（）]+|[\s"\'「」『』《》【】\[\]()（）]+$')
_BAD = re.compile(r"(?i)^(title|标题|untitled|无标题|conversation|对话)\s*$")


def sanitize_title(raw: str, *, max_len: int = MAX_TITLE) -> str:
    """把模型输出收成可展示的短标题；不合格返回空串。"""
    text = str(raw or "").replace("\r", "\n").strip()
    if not text:
        return ""
    text = text.split("\n", 1)[0].strip()
    text = re.sub(r"^#+\s*", "", text)
    text = _STRIP_WRAP.sub("", text).strip()
    text = re.sub(r"[.。!！?？;；:：]+$", "", text).strip()
    text = re.sub(r"\s+", " ", text)
    if not text or _BAD.match(text):
        return ""
    if len(text) > max_len:
        text = text[:max_len].rstrip()
    return text


def _convo_blob(user_text: str, assistant_text: str = "") -> str:
    user = str(user_text or "").strip()[:1200]
    asst = str(assistant_text or "").strip()[:800]
    if asst:
        return f"User: {user}\nAI: {asst}"
    return f"User: {user}"


async def existing_title(conn: asyncpg.Connection, sealer: Sealer, root_id: int) -> str:
    raw = await conn.fetchval("SELECT value FROM settings WHERE key=$1", f"{TITLE_PREFIX}{root_id}")
    if not raw:
        return ""
    try:
        return (sealer.open(raw) or "").strip()
    except Exception:  # noqa: BLE001
        return ""


async def save_title(
    conn: asyncpg.Connection,
    sealer: Sealer,
    root_id: int,
    title: str,
    *,
    who: str = "chat-title",
) -> str:
    title = sanitize_title(title)
    if not title:
        return ""
    key = f"{TITLE_PREFIX}{root_id}"
    await conn.execute(
        """INSERT INTO settings(key, value, updated_by) VALUES ($1, $2, $3)
           ON CONFLICT (key) DO UPDATE
           SET value=EXCLUDED.value, updated_by=EXCLUDED.updated_by, updated_at=now()""",
        key,
        sealer.seal(title),
        who,
    )
    return title


async def generate_title(
    *,
    user_text: str,
    assistant_text: str = "",
    cfg: Any,
    transport: httpx.AsyncBaseTransport | None = None,
) -> str:
    """调用日常模型生成标题；网关未就绪或失败返回空串。"""
    if not cfg or not getattr(cfg, "ready", False):
        return ""
    blob = _convo_blob(user_text, assistant_text)
    if not str(user_text or "").strip():
        return ""
    model = cfg.model(deep=True)
    llm = LLM(cfg, transport=transport, timeout=45.0, purpose="chat.title")
    try:
        reply = await llm.chat(
            model,
            SYSTEM,
            [{"role": "user", "content": f"对话内容：\n{blob}"}],
            [],
            max_tokens=2048,
        )
    except LLMError as exc:
        log.info("chat title llm failed: %s", exc)
        return ""
    finally:
        await llm.aclose()
    return sanitize_title(reply.text)


async def generate_and_store(
    pool: asyncpg.Pool,
    sealer: Sealer,
    root_id: int,
    user_text: str,
    *,
    assistant_text: str = "",
    transport: httpx.AsyncBaseTransport | None = None,
    brain: Any | None = None,
    force: bool = False,
) -> str:
    """生成并写入 chat_title:{root}；已有标题且非 force 则跳过。成功时回填 brain.generated_titles。"""
    user_text = str(user_text or "").strip()
    if not user_text or root_id <= 0:
        return ""
    async with pool.acquire() as conn:
        if not force:
            had = await existing_title(conn, sealer, root_id)
            if had:
                if brain is not None:
                    brain.generated_titles[root_id] = had
                return had
        cfg = await load_config(conn, sealer)
    title = await generate_title(
        user_text=user_text,
        assistant_text=assistant_text,
        cfg=cfg,
        transport=transport,
    )
    if not title:
        return ""
    async with pool.acquire() as conn:
        # 写入前再看一眼，避免和用户手改抢
        if not force:
            had = await existing_title(conn, sealer, root_id)
            if had:
                if brain is not None:
                    brain.generated_titles[root_id] = had
                return had
        saved = await save_title(conn, sealer, root_id, title)
    if saved and brain is not None:
        brain.generated_titles[root_id] = saved
    return saved


async def maybe_title_after_root_done(
    pool: asyncpg.Pool,
    sealer: Sealer,
    run_id: int,
    *,
    user_text: str = "",
    assistant_text: str = "",
    transport: httpx.AsyncBaseTransport | None = None,
    brain: Any | None = None,
) -> str:
    """第一轮（thread_id IS NULL）跑完后的标题兜底。"""
    async with pool.acquire() as conn:
        row = await conn.fetchrow(
            "SELECT id, job, trigger, thread_id, input FROM butler_runs WHERE id=$1",
            run_id,
        )
        if row is None or row["thread_id"] is not None:
            return ""
        if row["trigger"] != "owner" or row["job"] not in TITLE_JOBS:
            return ""
        had = await existing_title(conn, sealer, run_id)
        if had:
            if brain is not None:
                brain.generated_titles[run_id] = had
            return had
        said = (user_text or "").strip()
        if not said and row["input"]:
            try:
                said = (sealer.open(row["input"]) or "").strip()
            except Exception:  # noqa: BLE001
                said = ""
    return await generate_and_store(
        pool,
        sealer,
        run_id,
        said,
        assistant_text=assistant_text,
        transport=transport,
        brain=brain,
    )
