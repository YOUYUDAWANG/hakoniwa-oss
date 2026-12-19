"""工坊条的「收起」针对看到的那份交付或那一道题，不针对整条会话。"""

import hashlib
import json
from typing import Any, Mapping

from . import words
from .seal import Sealer, open_if_sealed


def token(cid: str, row: Mapping[str, Any], sealer: Sealer | None) -> str | None:
    """展示与落标使用同一投影；旧记录没有原件编号时不拿标题、时间凑版本。"""
    if cid.startswith("ws:"):
        sha = str(row.get("head_sha") or "").strip()
        if not sha:
            return None
        target = [cid, sha]
    elif cid.startswith("t3:"):
        # 展示已有解开的 pending_request，写入核对读的是加锁后的原始行。
        if "pending_request" in row:
            request = row["pending_request"]
        else:
            try:
                request = json.loads(open_if_sealed(sealer, row["pending_request_sealed"]) or "{}")
            except ValueError:
                return None
        if not isinstance(request, dict) or not request.get("request_id"):
            return None
        target = [cid, row["environment_id"], request["request_id"], request.get("request_version")]
    else:
        return None
    return hashlib.sha256(json.dumps(target).encode()).hexdigest()


async def locked_card(conn, cid: str, sealer: Sealer | None) -> tuple[str, bool, str | None] | None:
    """核对展示对象后，至落标前不让同一交付换版或同一会话换题。"""
    kind, _, key = cid.partition(":")
    if kind == "ws" and key.isdigit():
        row = await conn.fetchrow(
            """SELECT coalesce(nullif(i.title, ''), d.title) AS title, d.head_sha,
                      NOT (d.state = ANY($2::text[])) AS settled
               FROM dev_deliverables d LEFT JOIN butler_items i ON i.id = d.item_id
               WHERE d.id = $1 FOR UPDATE OF d""", int(key), sorted(words.OPEN_STATES),
        )
    elif kind == "t3" and ":" in key:
        env8, tid = key.split(":", 1)
        rows = await conn.fetch(
            """SELECT title_sealed AS title, environment_id, pending_request_sealed,
                      archived OR settled OR is_dispatch OR status <> 'waiting' AS settled
               FROM t3_threads WHERE thread_id = $1 AND left(environment_id, 8) = $2
               ORDER BY environment_id LIMIT 2 FOR UPDATE""", tid, env8,
        )
        if len(rows) > 1:
            raise ValueError("有多个设备的工坊卡无法区分，请回到工坊核对。")
        row = rows[0] if rows else None
    else:
        return None
    return (row["title"], row["settled"], token(cid, row, sealer)) if row else None
