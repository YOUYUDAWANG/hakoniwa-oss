"""片库整理拍板卡核心落库桥（箱庭核心层，零 Cinema 域导入，Step 5.2 PR 2）。

负责承接 `cinema_curator` 反转出的结构化整理提案载荷：
- 校验 `card_actions` 动作结构与去重拦截（`confirm_cards`）；
- 创建拍板卡并按需写入 `butler_chat_items`；
- 导入时向 `domain_registry` 注册自身回调，使 `cinema_curator.py` 彻底零 `card_actions`/`confirm_cards` 导入与零 `butler_chat_items` SQL。
"""

from __future__ import annotations

from datetime import date
import re
import secrets
from typing import Any

import asyncpg

from . import card_actions as actions
from . import confirm_cards, domain_registry
from .seal import Sealer


async def create_cinema_maintain_card(
    conn: asyncpg.Connection,
    sealer: Sealer,
    today_d: date,
    proposal: dict[str, Any],
) -> dict[str, Any]:
    """将 Cinema 域生成的结构化整理提案载荷校验、去重并落盘为核心拍板卡。"""
    mode = str(proposal["mode"])
    title = str(proposal["title"])
    why = str(proposal["why"])
    raw_action = dict(proposal["raw_action"])
    key_raw = str(proposal["key_raw"])
    choices = list(proposal.get("choices") or [])
    evidence = list(proposal.get("evidence") or [])
    run_id = proposal.get("run_id")

    parsed = actions.parse(raw_action, fallback_title=title)

    key = confirm_cards.normalize_key(key_raw)
    if reason := await confirm_cards.blocked(conn, key, "suggested", today_d):
        existing_id = None
        m_id = re.search(r"#(\d+)", reason)
        if m_id:
            existing_id = int(m_id.group(1))
        return {
            "ok": True,
            "requires_confirm": True,
            "already_pending": True,
            "confirm_item_id": existing_id,
            "note": reason,
        }

    tlist = actions.targets(parsed, title)
    if hit := await confirm_cards.blocked_targets(conn, tlist, "suggested"):
        if mode in ("upgrade", "cleanup"):
            parsed = actions.without(parsed, set(hit))
            if not actions.has_parts(parsed):
                return {"ok": True, "requires_confirm": True, "already_pending": True, "note": "；".join(sorted(set(hit.values())))}
        else:
            return {"ok": True, "requires_confirm": True, "already_pending": True, "note": "；".join(sorted(set(hit.values())))}

    # 为每张新建拍板卡生成独立物理隔离目录号（单卡重试仍幂等，撤销后再提议不会撞旧批次）
    if mode != "popular_on":
        parsed["batch_id"] = f"{parsed['batch_id'][:50]}-{secrets.token_hex(3)}"

    iid = await confirm_cards.create(
        conn,
        sealer,
        run_id=run_id,
        key=key,
        mode="suggested",
        kind="整理",
        title=title[:120],
        why=why[:1000],
        action=parsed,
        status="open",
        evidence=evidence[:12],
        choices=choices,
        recommend=1,
    )
    if run_id is not None and run_id > 0:
        await conn.execute(
            "INSERT INTO butler_chat_items(run_id, item_id) VALUES ($1, $2) ON CONFLICT DO NOTHING",
            int(run_id), int(iid),
        )
    return {
        "ok": True,
        "requires_confirm": True,
        "executed": False,
        "confirm_item_id": int(iid),
        "batch_id": parsed["batch_id"],
        "item_count": len(parsed.get("items") or []),
        "hint": (
            f"已创建箱庭拍板卡 #{iid}（未经用户确认绝不会改动任何片源或开启自动热榜）。"
            f"若在活跃对话回合，可调用 hakoniwa_chat_interact(op='confirm', item_id={iid}) 将拍板卡直接推入当前对话。"
        ),
    }


def register_maintain_card_bridge() -> None:
    domain_registry.register_maintain_card_bridge(create_cinema_maintain_card)


def unregister_maintain_card_bridge() -> None:
    domain_registry.unregister_maintain_card_bridge()


register_maintain_card_bridge()
