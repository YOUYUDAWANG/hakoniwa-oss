"""将画像的确认或纠正引文绑定到本人当前回合；设置页不经过这里。"""

import re

import asyncpg

from . import daytalk, plain_chat, portrait
from .seal import Sealer


def _portrait_reply(source: str, quote: str) -> str:
    """只校验引文出处，不用词表猜是否赞同。不能从「不对」里摘一个「对」。"""
    def norm(text: str) -> str:
        return re.sub(r'[\s，,。！？!?、；;：“”「」"]+', "", text).rstrip(".")

    target = norm(quote)
    if target:
        for sentence in (source, *re.split(r"(?<=[。！？!?；;\n])", source)):
            words = sentence.strip()
            if len(words) <= portrait.MAX_QUOTE and norm(words) == target:
                return words  # 用本人原文，不存模型改写的标点或删节。
    return ""


async def bound_reply(conn: asyncpg.Connection, sealer: Sealer, run_id: int, task_id: int, quote: str) -> str | None:
    """在写入事务里锁住本轮。None 表示回合无效，空串表示不能核实引文。"""
    turn = await conn.fetchrow(
        f"""SELECT r.input, r.pending_steer FROM butler_runs r JOIN nijika_inbox i ON i.run_id=r.id
           WHERE {daytalk._PRIMARY_RUN.replace("butler_runs.", "r.")} AND r.id=$1 AND i.id=$2 AND r.status='running' AND r.trigger='owner'
           AND NOT coalesce(r.cancel_requested, false)
           AND i.task_kind='user_chat' AND i.sender='owner' AND i.bridge_status='claimed'
           FOR SHARE OF r,i""",
        run_id, task_id,
    )
    if not turn:
        return None
    # 有插话以后不再用先前那句确认。旧桥领取即清 pending，聊天页仍保存本轮 steer。
    pending = (turn["pending_steer"] or "").strip()
    parts = await conn.fetchval(
        """SELECT parts FROM chat_messages WHERE run_id=$1 AND role='assistant'
           AND speaker='nijika' AND status='streaming' ORDER BY id DESC LIMIT 1""", run_id,
    )
    latest = next((p.get("text") for p in reversed(plain_chat._parts(sealer, parts))
                   if p.get("type") == "steer" and not p.get("missed")), None)
    if pending and not (latest and (pending == latest or pending.endswith("\n" + latest))):
        latest = pending.rsplit("\n", 1)[-1]
    source = latest or (sealer.open(turn["input"]) if turn["input"] else "")
    return _portrait_reply(source, quote)
