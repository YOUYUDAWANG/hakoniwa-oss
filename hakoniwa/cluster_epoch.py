"""持久化主节点代际号（primary_epoch）防双跑护栏。

用于 1A 切主与回滚期间对旧主进程实施硬隔离（fencing）：
- 数据库单行表 `cluster_epoch (id=1)` 持久化当前权威代际号 `epoch` 与 `owner_node`；
- 切主时通过 `advance_epoch(conn, new_owner_node, expected_epoch=...)` 原子 CAS 递增代际号；
- 主节点进程启动时通过 `claim_startup_epoch(...)` 核验主权（`node_id` 必须匹配 `owner_node`、
  `expected_epoch` 必须匹配当前库 `epoch`），失权时直接抛出 `StaleEpochError` 拒绝启动写服务与恢复任务；
- 非 primary 角色（如 `node_role="standby"`）与 `read_only_mode=True` 统一视为只读禁写态；
- 周期调度（`brain/schedule.py`）、事件路由（`events.py`）、受控 HTTP 写入口（`http_core.api()`）、
  MCP 写工具（`mcp_tools.py`）与 CLI 定时写入口（`cli.py`）均在执行前核验写入主权。

本模块不依赖任何上层业务模块，可由底层与编排层单向安全引入。
"""

from __future__ import annotations

import logging
from typing import Any

import asyncpg

log = logging.getLogger("hakoniwa.cluster_epoch")


class EpochError(RuntimeError):
    """主节点代际号状态异常基类。"""


class EpochConflictError(EpochError):
    """CAS 推进代际号失败：期望代际号与库中当前代际号不一致，防止双主误切。"""

    def __init__(self, *, expected: int, actual: int, owner_node: str) -> None:
        self.expected = expected
        self.actual = actual
        self.owner_node = owner_node
        super().__init__(
            f"cluster_epoch 冲突：期望 epoch={expected}，库中当前为 epoch={actual}（owner={owner_node}）"
        )


class StaleEpochError(EpochError):
    """当前进程持有的代际号或节点主权已落后于库中权威状态，必须立即停止写入、恢复与调度。"""

    def __init__(
        self,
        *,
        pinned_epoch: int,
        current_epoch: int,
        owner_node: str,
        expected_owner: str = "",
    ) -> None:
        self.pinned_epoch = pinned_epoch
        self.current_epoch = current_epoch
        self.owner_node = owner_node
        self.expected_owner = expected_owner
        if expected_owner and expected_owner != owner_node:
            msg = (
                f"当前节点主权已失效（node_id={expected_owner} != owner_node={owner_node}，"
                f"当前库 epoch={current_epoch}），已禁止写入与调度"
            )
        else:
            msg = (
                f"当前节点代际号已过期（pinned_epoch={pinned_epoch}，"
                f"当前库 epoch={current_epoch}，owner={owner_node}），已禁止写入与调度"
            )
        super().__init__(msg)


def is_read_only_config(cfg: Any) -> bool:
    """只读模式或非 primary 角色（如 standby）统一默认拒写。"""
    if cfg is None:
        return False
    if bool(getattr(cfg, "read_only_mode", False)):
        return True
    role = str(getattr(cfg, "node_role", "primary") or "primary").strip().lower()
    return role != "primary"


def resolve_node_id(target: Any, settings: Any = None) -> str:
    cfg = settings if settings is not None else getattr(target, "settings", None)
    return str(getattr(cfg, "node_id", "") or "").strip()


def _format_row(row: Any) -> dict[str, Any]:
    updated = row["updated_at"]
    return {
        "id": int(row["id"]),
        "epoch": int(row["epoch"]),
        "owner_node": str(row["owner_node"]),
        "updated_at": updated.isoformat() if updated is not None else None,
    }


async def current_epoch(conn: asyncpg.Connection) -> dict[str, Any]:
    """读取当前持久化主节点代际号与 owner_node。"""
    row = await conn.fetchrow(
        "SELECT id, epoch, owner_node, updated_at FROM cluster_epoch WHERE id = 1"
    )
    if row is None:
        raise EpochError("cluster_epoch 未初始化（缺少 id=1 唯一行）")
    return _format_row(row)


async def current_epoch_or_none(conn: asyncpg.Connection) -> dict[str, Any] | None:
    """读取当前代际号；表尚未迁移（如旧库只读演练）时返回 None。"""
    try:
        row = await conn.fetchrow(
            "SELECT id, epoch, owner_node, updated_at FROM cluster_epoch WHERE id = 1"
        )
    except asyncpg.UndefinedTableError:
        return None
    return _format_row(row) if row is not None else None


async def advance_epoch(
    conn: asyncpg.Connection,
    new_owner_node: str,
    expected_epoch: int | None = None,
) -> dict[str, Any]:
    """原子递增 epoch 并更新 owner_node。传入 expected_epoch 时执行 CAS 防错切。"""
    owner = (new_owner_node or "").strip()
    if not owner:
        raise ValueError("new_owner_node 不能为空")
    if expected_epoch is not None:
        if isinstance(expected_epoch, bool) or not isinstance(expected_epoch, int) or expected_epoch < 1:
            raise ValueError("expected_epoch 必须是大于等于 1 的整数")
        row = await conn.fetchrow(
            """UPDATE cluster_epoch
               SET epoch = epoch + 1, owner_node = $1, updated_at = now()
               WHERE id = 1 AND epoch = $2
               RETURNING id, epoch, owner_node, updated_at""",
            owner,
            expected_epoch,
        )
        if row is None:
            cur = await conn.fetchrow("SELECT epoch, owner_node FROM cluster_epoch WHERE id = 1")
            if cur is None:
                raise EpochError("cluster_epoch 未初始化（缺少 id=1 唯一行）")
            raise EpochConflictError(
                expected=expected_epoch,
                actual=int(cur["epoch"]),
                owner_node=str(cur["owner_node"]),
            )
    else:
        row = await conn.fetchrow(
            """UPDATE cluster_epoch
               SET epoch = epoch + 1, owner_node = $1, updated_at = now()
               WHERE id = 1
               RETURNING id, epoch, owner_node, updated_at""",
            owner,
        )
        if row is None:
            raise EpochError("cluster_epoch 未初始化（缺少 id=1 唯一行）")
    out = _format_row(row)
    out["previous_epoch"] = out["epoch"] - 1
    return out


async def is_writer_active(
    conn: asyncpg.Connection,
    pinned_epoch: int | None,
    *,
    node_id: str = "",
) -> bool:
    """检查当前进程锁定的代际号及可选 node_id 主权是否仍与库中最新状态一致。"""
    nid = (node_id or "").strip()
    if pinned_epoch is None and not nid:
        return True
    row = await conn.fetchrow("SELECT epoch, owner_node FROM cluster_epoch WHERE id = 1")
    if row is None:
        return False
    if pinned_epoch is not None and int(row["epoch"]) != int(pinned_epoch):
        return False
    if nid and str(row["owner_node"]) != nid:
        return False
    return True


async def assert_writer_epoch(
    conn: asyncpg.Connection,
    pinned_epoch: int | None,
    *,
    node_id: str = "",
) -> dict[str, Any] | None:
    """强校验当前进程代际号与可选 node_id 主权；任一不一致立即抛出 StaleEpochError。"""
    nid = (node_id or "").strip()
    if pinned_epoch is None and not nid:
        return None
    row = await conn.fetchrow(
        "SELECT id, epoch, owner_node, updated_at FROM cluster_epoch WHERE id = 1"
    )
    if row is None:
        raise StaleEpochError(
            pinned_epoch=int(pinned_epoch or 0),
            current_epoch=0,
            owner_node="",
            expected_owner=nid,
        )
    cur_epoch = int(row["epoch"])
    cur_owner = str(row["owner_node"])
    if nid and cur_owner != nid:
        raise StaleEpochError(
            pinned_epoch=int(pinned_epoch) if pinned_epoch is not None else cur_epoch,
            current_epoch=cur_epoch,
            owner_node=cur_owner,
            expected_owner=nid,
        )
    if pinned_epoch is not None and cur_epoch != int(pinned_epoch):
        raise StaleEpochError(
            pinned_epoch=int(pinned_epoch),
            current_epoch=cur_epoch,
            owner_node=cur_owner,
            expected_owner=nid,
        )
    return _format_row(row)


async def claim_startup_epoch(
    conn: asyncpg.Connection,
    *,
    node_role: str = "primary",
    expected_epoch: int | None = None,
    read_only_mode: bool = False,
    node_id: str = "",
) -> int | None:
    """节点启动时核验主权并锁定本进程代际号：
    - read_only_mode=True 或 node_role!='primary' 时返回 None（只读/备库不参与主写）；
    - node_id 非空且与 cluster_epoch.owner_node 不一致时禁止认领，直接抛出 StaleEpochError；
    - expected_epoch 非空且与库中 epoch 不一致时直接抛出 StaleEpochError，拒绝启动写服务与恢复任务；
    - 默认配置（node_role='primary'、node_id=''、expected_epoch=None）自动认领当前库 epoch。
    """
    if read_only_mode or (node_role or "primary").strip().lower() != "primary":
        return None
    cur = await current_epoch(conn)
    nid = (node_id or "").strip()
    if nid and cur["owner_node"] != nid:
        raise StaleEpochError(
            pinned_epoch=int(expected_epoch) if expected_epoch is not None else int(cur["epoch"]),
            current_epoch=int(cur["epoch"]),
            owner_node=cur["owner_node"],
            expected_owner=nid,
        )
    if expected_epoch is not None:
        pinned = int(expected_epoch)
        if int(cur["epoch"]) != pinned:
            raise StaleEpochError(
                pinned_epoch=pinned,
                current_epoch=int(cur["epoch"]),
                owner_node=cur["owner_node"],
                expected_owner=nid,
            )
        return pinned
    return int(cur["epoch"])


def resolve_pinned_epoch(target: Any, settings: Any = None) -> int | None:
    """统一解析对象（State / Brain / events.Env）或配置上绑定的主节点代际号。"""
    pinned = getattr(target, "pinned_epoch", None)
    if pinned is not None:
        return int(pinned)
    cfg = settings if settings is not None else getattr(target, "settings", None)
    exp = getattr(cfg, "expected_epoch", None)
    return int(exp) if exp is not None else None


async def check_mcp_write_allowed(state: Any) -> str | None:
    """MCP 写类工具统一写权限/代际号校验：返回 None 表示放行，否则返回可读拒绝原因。"""
    cfg = getattr(state, "settings", None)
    if is_read_only_config(cfg):
        return "503 read_only_mode: 当前节点处于只读备库/演练模式，禁止写入"
    pinned = resolve_pinned_epoch(state)
    nid = resolve_node_id(state)
    pool = getattr(state, "pool", None)
    if (pinned is not None or nid) and pool is not None:
        try:
            async with pool.acquire() as conn:
                await assert_writer_epoch(conn, pinned, node_id=nid)
        except StaleEpochError as exc:
            return f"503 stale_epoch: {exc}"
    return None
