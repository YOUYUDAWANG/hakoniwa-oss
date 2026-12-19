"""看图 / 放映厅的会话指令（对齐 music_control：心跳取令、回执才算做完）。

surface: gallery | cinema。浏览器在对应姿态上报 snapshot；虹夏经 MCP / 对话工具下指令。
发送 ≠ 执行成功；页面没开、关了「让虹夏操纵」、或用户已改状态，指令作废。
"""
from __future__ import annotations

import re
from typing import Any

from . import domain_registry, growth, http_core

SURFACES = ("gallery", "cinema")
GALLERY_ACTIONS = {"open", "next", "previous", "fav", "related", "columns", "source", "close"}
CINEMA_ACTIONS = {"open", "play", "pause", "resume", "toggle", "seek", "next", "close", "cycle_sub", "cycle_audio"}
ACTIONS = GALLERY_ACTIONS | CINEMA_ACTIONS
_SID = re.compile(r"[a-f0-9-]{36}")
_PENDING_RUN = """(run_id IS NULL OR EXISTS(SELECT 1 FROM butler_runs r WHERE r.id=run_id
    AND r.status NOT IN ('cancelled','failed') AND NOT r.cancel_requested))"""


def session_id(value: Any) -> str:
    if not isinstance(value, str) or not _SID.fullmatch(value):
        raise ValueError("空间会话无效")
    return value


def check_surface(value: Any) -> str:
    s = str(value or "").strip().lower()
    if s not in SURFACES:
        raise ValueError("surface 只能是 gallery 或 cinema")
    return s


def _clean_snapshot(surface: str, snapshot: dict[str, Any]) -> dict[str, Any]:
    """只收有界字段，不进图 URL / 密钥。"""
    revision = snapshot.get("revision")
    if type(revision) is not int or revision < 0:
        raise ValueError("空间状态版本无效")
    out: dict[str, Any] = {"revision": revision, "surface": surface}
    if surface == "gallery":
        for k in ("viewing", "index", "columns"):
            if k in snapshot:
                out[k] = snapshot[k]
        for k in ("item_id", "source", "name"):
            v = snapshot.get(k)
            if isinstance(v, str) and v.strip():
                out[k] = v.strip()[:200]
        if "faved" in snapshot:
            out["faved"] = bool(snapshot["faved"])
    else:
        for k in ("playing", "paused", "position", "duration"):
            if k in snapshot:
                out[k] = snapshot[k]
        for k in ("item_id", "title"):
            v = snapshot.get(k)
            if isinstance(v, str) and v.strip():
                out[k] = v.strip()[:200]
    return out


async def heartbeat(conn: Any, sid: str, owner: str, surface: str, snapshot: dict[str, Any], enabled: bool) -> list[dict[str, Any]]:
    session_id(sid)
    surface = check_surface(surface)
    if not isinstance(snapshot, dict):
        raise ValueError("空间状态无效")
    clean = _clean_snapshot(surface, snapshot)
    revision = clean["revision"]
    async with conn.transaction():
        await conn.execute("SELECT pg_advisory_xact_lock(hashtext($1))", sid)
        r = await conn.fetchrow("SELECT owner, surface FROM space_sessions WHERE id=$1 FOR UPDATE", sid)
        if r and (r["owner"] != owner or r["surface"] != surface):
            raise ValueError("空间会话不属于当前用户或姿态不对")
        if r:
            previous = await conn.fetchval("SELECT revision FROM space_sessions WHERE id=$1", sid)
            if revision < previous:
                return []
        await conn.execute(
            """INSERT INTO space_sessions(id, owner, surface, revision, enabled, snapshot)
               VALUES ($1,$2,$3,$4,$5,$6)
               ON CONFLICT (id) DO UPDATE SET revision=EXCLUDED.revision, enabled=EXCLUDED.enabled,
                 snapshot=EXCLUDED.snapshot, updated_at=now()""",
            sid, owner, surface, revision, bool(enabled), clean,
        )
        # 页面刚因 miss 打开：把短时寄存的操纵落成待执行指令（ref）
        if enabled:
            from . import control_park
            intent = control_park.claim(owner=owner, surface=surface)
            if intent and intent["action"] in (
                GALLERY_ACTIONS if surface == "gallery" else CINEMA_ACTIONS
            ):
                await conn.execute(
                    """UPDATE space_commands SET status='superseded', finished_at=now()
                       WHERE session_id=$1 AND status='pending' AND run_id IS NULL""",
                    sid,
                )
                await conn.execute(
                    """INSERT INTO space_commands(session_id, run_id, action, args, expected_revision)
                       VALUES ($1, NULL, $2, $3, $4)""",
                    sid, intent["action"], intent.get("args") or {}, revision,
                )
        await conn.execute(
            f"""UPDATE space_commands SET status='superseded', finished_at=now()
                WHERE session_id=$1 AND status='pending' AND (
                    (run_id IS NOT NULL AND expected_revision<>$2) OR NOT $3 OR created_at<now()-interval '60 seconds'
                    OR EXISTS(SELECT 1 FROM butler_runs r WHERE r.id=run_id
                              AND (r.cancel_requested OR r.status IN ('cancelled','failed'))))""",
            sid, revision, bool(enabled),
        )
        rows = await conn.fetch(
            f"""SELECT id, action, args, expected_revision FROM space_commands
                WHERE session_id=$1 AND status='pending' AND {_PENDING_RUN}
                ORDER BY id LIMIT 1""",
            sid,
        )
    return [dict(r) for r in rows]


async def enqueue(conn: Any, sid: str, run_id: int | None, action: str, args: dict[str, Any], expected_revision: int) -> int:
    if action not in ACTIONS:
        raise ValueError("不支持的空间操作")
    async with conn.transaction():
        r = await conn.fetchrow(
            """SELECT *, updated_at>now()-interval '15 seconds' AS fresh
               FROM space_sessions WHERE id=$1 FOR UPDATE""",
            sid,
        )
        if not r or not r["fresh"] or not r["enabled"]:
            raise ValueError("当前看图/放映厅页面未连接或已停止虹夏操纵")
        allowed = GALLERY_ACTIONS if r["surface"] == "gallery" else CINEMA_ACTIONS
        if action not in allowed:
            raise ValueError(f"{r['surface']} 不支持动作 {action}")
        if r["revision"] != expected_revision:
            raise ValueError("用户已改变页面状态，本轮旧指令已失效")
        cid = await conn.fetchval(
            """INSERT INTO space_commands(session_id, run_id, action, args, expected_revision)
               VALUES ($1,$2,$3,$4,$5)
               ON CONFLICT (session_id, run_id, expected_revision) DO NOTHING RETURNING id""",
            sid, run_id, action, args or {}, expected_revision,
        )
        if cid is None:
            raise ValueError("本轮已提交过操作，请先查询执行结果")
    return int(cid)


def _publish_control_miss(*, surface: str, action: str, reason: str) -> None:
    """页面没开 / 关了动手：让开着的 #/space 立刻看见，并在没开时先切过去（ref）。"""
    from .streams import publish_space_event

    label = "看图" if surface == "gallery" else "放映厅"
    if reason == "no_session":
        # reason=control_miss：客户端只切页、不另弹「她带你来了」（miss 自己会粘住）（ref）
        publish_space_event(
            "space_action",
            {"op": "navigate", "posture": surface, "reason": "control_miss"},
        )
    publish_space_event(
        "space_control_miss",
        {"surface": surface, "action": action, "reason": reason, "label": label},
    )


async def push(conn: Any, surface: str, action: str, args: dict[str, Any] | None = None, *, owner: str | None = None) -> dict[str, Any]:
    """MCP / 挑歌式：找 15 秒内还活着、开着操纵的会话，塞一条指令（run_id 空）。"""
    surface = check_surface(surface)
    if action not in (GALLERY_ACTIONS if surface == "gallery" else CINEMA_ACTIONS):
        raise ValueError(f"{surface} 不支持动作 {action}")
    base = {"queued": False, "session": None, "command": None, "surface": surface}
    label = "看图" if surface == "gallery" else "放映厅"
    async with conn.transaction():
        # 先找活着的会话（含关了动手的），好区分「没开页」和「关了动手」
        if owner:
            row = await conn.fetchrow(
                """SELECT id, revision, enabled FROM space_sessions
                   WHERE owner=$1 AND surface=$2 AND updated_at > now() - interval '15 seconds'
                   ORDER BY updated_at DESC LIMIT 1 FOR UPDATE""",
                owner, surface,
            )
        else:
            row = await conn.fetchrow(
                """SELECT id, revision, enabled FROM space_sessions
                   WHERE surface=$1 AND updated_at > now() - interval '15 seconds'
                   ORDER BY updated_at DESC LIMIT 1 FOR UPDATE""",
                surface,
            )
        if not row:
            _publish_control_miss(surface=surface, action=action, reason="no_session")
            if sealer := getattr(http_core.state, "sealer", None):
                try:
                    async with conn.transaction():
                        await growth.record_friction_signal(
                            conn,
                            sealer,
                            kind="control_miss",
                            module=surface,
                            dedupe_key=f"control_miss:{surface}:{action}",
                            summary=f"{label}操纵未命中（{action}）：页面当时未建立心跳会话，已自动尝试打开寄存",
                        )
                except Exception:  # noqa: BLE001
                    pass
            if owner:
                from . import control_park
                control_park.park(owner=owner, surface=surface, action=action, args=args)
            return base | {
                "note": f"{label}页面没开着：已请页面打开，连上后会自动送出这条操纵",
                "opened": True,
                "parked": bool(owner),
            }
        if not row["enabled"]:
            _publish_control_miss(surface=surface, action=action, reason="disabled")
            return base | {
                "session": row["id"],
                "note": f"他关了「让她动手」，这条没发出去（{label}）",
            }
        cid = await conn.fetchval(
            """INSERT INTO space_commands(session_id, run_id, action, args, expected_revision)
               VALUES ($1, NULL, $2, $3, $4) RETURNING id""",
            row["id"], action, args or {}, row["revision"],
        )
    return {
        "queued": True, "session": row["id"], "command": int(cid), "surface": surface,
        "note": "已发给页面，下一次心跳就会执行；还没收到回执，不能说已经做完",
    }


async def acknowledge(conn: Any, sid: str, owner: str, cid: int, result: dict[str, Any]) -> bool:
    if result.get("status") not in ("applied", "failed", "superseded"):
        raise ValueError("执行回执无效")
    clean = {k: result.get(k) for k in ("status", "revision", "reason")}
    n = await conn.execute(
        """UPDATE space_commands SET status=$4, result=$5, finished_at=now()
           WHERE id=$3 AND session_id=$1 AND status='pending'
           AND EXISTS(SELECT 1 FROM space_sessions WHERE id=$1 AND owner=$2)""",
        sid, owner, cid, clean["status"], clean,
    )
    return n == "UPDATE 1"


async def live_state(conn: Any, surface: str, *, owner: str | None = None) -> dict[str, Any] | None:
    surface = check_surface(surface)
    if owner:
        row = await conn.fetchrow(
            """SELECT id, revision, enabled, snapshot, updated_at,
                      updated_at > now() - interval '15 seconds' AS fresh
               FROM space_sessions WHERE owner=$1 AND surface=$2
               ORDER BY updated_at DESC LIMIT 1""",
            owner, surface,
        )
    else:
        row = await conn.fetchrow(
            """SELECT id, revision, enabled, snapshot, updated_at,
                      updated_at > now() - interval '15 seconds' AS fresh
               FROM space_sessions WHERE surface=$1
               ORDER BY updated_at DESC LIMIT 1""",
            surface,
        )
    return dict(row) if row else None


async def active_cinema_item_ids(conn: Any, owner: str) -> set[str]:
    """查询某用户在放映厅近 15 秒内处于活跃播放态（playing=true, paused=false）的 item_id 集合。"""
    rows = await conn.fetch(
        """SELECT snapshot->>'item_id' AS item_id
           FROM space_sessions
           WHERE owner = $1 AND surface = 'cinema' AND enabled
             AND updated_at > now() - interval '15 seconds'
             AND snapshot @> '{"playing":true,"paused":false}'::jsonb""",
        owner,
    )
    return {str(r["item_id"]) for r in rows if r["item_id"]}


async def active_cinema_live_map(conn: Any) -> dict[str, set[str]]:
    """查询全部用户在放映厅近 15 秒内处于活跃播放态的 {owner: {item_id, ...}} 映射。"""
    rows = await conn.fetch(
        """SELECT owner, snapshot->>'item_id' AS item_id
           FROM space_sessions
           WHERE surface = 'cinema' AND enabled
             AND updated_at > now() - interval '15 seconds'
             AND snapshot @> '{"playing":true,"paused":false}'::jsonb"""
    )
    out: dict[str, set[str]] = {}
    for r in rows:
        iid = str(r["item_id"] or "")
        if iid:
            out.setdefault(str(r["owner"]), set()).add(iid)
    return out


def register_live_session_probes() -> None:
    domain_registry.register_live_session_probe("cinema", active_cinema_item_ids)


def unregister_live_session_probes() -> None:
    domain_registry.unregister_live_session_probe("cinema")


register_live_session_probes()
