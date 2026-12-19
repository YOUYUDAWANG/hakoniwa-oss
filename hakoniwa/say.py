"""角落的一句话：用户不在虹夏窗口里时，只挂一句「有 N 件事等你定……」，带「看看」「晚点」
（2026-11-10，docs/plans/say-things-20261110.md；2026-11-23 解绑 3 小时硬冷却与 7 天静音封口）。

这一句由已有的待定事项拼出来，不调模型，也不经心跳。
出现、看看、晚点、没人理都记在 nijika_offers（kind = say.pending），和音乐上的主动提议用同一套记法：
- 同一时间只挂一句：她刚说的一句还挂着就不叠加。
- 用户点了「看看」之后，没有新的事就不再说；点了「别再提这个」就不再出现（offers.held）。
待定事项的标题是封存的，所以记进 nijika_offers 的那句话不带标题，标题只在回给本人网页的这一次里。"""

from __future__ import annotations

from datetime import date, datetime
from typing import Any

import asyncpg

from . import offers
from . import confirm_cards as items
from .seal import Sealer

OPTIONS = [{"label": "看看", "action": "say.open"}, {"label": "晚点", "action": "say.later"}]


def waiting(pending: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """「等你定」里摆的那些：提醒（续费、大额扣费）在今天里，邮件待办生成的不单列。和网页 os-apps.js 的 decisionItems 一个口径。"""
    return [i for i in pending if not str(i.get("key") or "").startswith("mail-todo:")
            and not (i.get("kind") == "提醒" and (i.get("action") or {}).get("type") in (None, "", "none"))]


def line(items_: list[dict[str, Any]]) -> str:
    top = items_[0]
    if len(items_) == 1:
        return f"有 1 件事等你定：{top['title']}。"
    return f"有 {len(items_)} 件事等你定。{'最急的' if top.get('due') else '最上面的'}是：{top['title']}。"


async def quiet(conn: asyncpg.Connection, owner: str, now: datetime, newest: datetime | None) -> str:
    """现在该不该闭嘴。返回原因；空串表示可以说。2026-11-23 解除 3 小时硬冷却与已退役 reach:% 死查询。"""
    if reason := await offers.held(conn, owner, offers.SAY, now):
        return reason
    last = await conn.fetchrow("SELECT outcome, shown_at FROM nijika_offers WHERE owner=$1 AND kind=$2 ORDER BY shown_at DESC, id DESC LIMIT 1", owner, offers.SAY)
    if last and last["outcome"] == "adopted" and (newest is None or newest <= last["shown_at"]):
        return "上次说了以后用户去看过，之后没有新的事"
    if await conn.fetchval("SELECT 1 FROM nijika_offers WHERE owner=$1 AND outcome='shown' AND shown_at > $2 LIMIT 1",
                           owner, now - offers.STALE):
        return "她刚说的另一句还挂着，同一时间只挂一句"
    return ""


async def whisper(conn: asyncpg.Connection, sealer: Sealer, owner: str, today: date, now: datetime) -> dict[str, Any]:
    """网页问「现在有没有一句要挂」。有就记一条出现并交回；没有交回 offer=None 和原因（原因只给排查用）。"""
    todo = waiting(await items.pending(conn, sealer, today))
    if not todo:
        return {"offer": None, "quiet": "没有等用户定的事"}
    newest = await conn.fetchval("SELECT max(created_at) FROM butler_items WHERE id = ANY($1::bigint[])", [i["id"] for i in todo])
    if reason := await quiet(conn, owner, now, newest):
        return {"offer": None, "quiet": reason}
    logged = await offers.log(conn, owner, {"kind": offers.SAY, "line": f"有 {len(todo)} 件事等你定", "options": OPTIONS})
    return {"offer": logged | {"line": line(todo), "count": len(todo)}, "quiet": ""}


async def her_line(conn: asyncpg.Connection, sealer: Sealer, owner: str, now: datetime) -> dict[str, Any]:
    """新空间台面左下角那一句（计划阶段 2.3，用户 11-16 选了「A 左下角」，ref）：她先开口、他还没看的那段对话的第一句。
    2026-11-23 拆墙解绑：彻底脱离 offers.held 7 天静音封口与 3 小时广告冷却，有可提示的未读消息即展示；已叫停的旧回执留在原对话，不在台面催。"""
    del now
    from . import plain_chat
    her = await plain_chat.her_unread(conn, sealer)
    if her is None:
        return {"offer": None, "quiet": "此刻没有需要在台面提示的话"}
    logged = await offers.log(conn, owner, {"kind": offers.SAY, "line": "她先开口找你", "options": OPTIONS})
    return {"offer": logged | {"line": her["first"], "thread_id": her["thread_id"]}, "quiet": ""}
