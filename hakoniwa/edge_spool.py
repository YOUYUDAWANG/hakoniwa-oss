"""OCI 极薄边缘离线收件缓冲模块（Step 4C · 1A 切主准备）。

职责与边界：
- 零新 PostgreSQL 表、零上层业务依赖：纯本地加密 SQLite 缓冲（`WAL` 模式 + `BEGIN IMMEDIATE` 原子写入 + `0600` 文件权限）；
- 正文载荷全部经 `hakoniwa.seal.Sealer`（AES-256-GCM）加密落盘，磁盘零明文；
- 严格落实 Step 4 离线产品契约：
  - 白名单 `SPOOLABLE_KINDS`（只增/被动采集/可幂等重放事件）允许入离线缓冲；
  - 黑名单 `NON_SPOOLABLE_KINDS`（对外/不可逆/敏感动作）严禁入缓冲，立即返回确定性阻断错误；
  - 其余未登记类型默认拒绝（fail-closed）；
- 按 `(kind, idempotency_key)` 唯一约束幂等去重：同 key 同内容去重返回 `queued=True, deduped=True`；同 key 异内容（`content_hash` 不同）拒绝覆盖并返回冲突；
- 回放按 `id ASC` 严格顺序送达已恢复在线的主节点：单条成功才标记 `replayed_at`，单条失败递增 `attempts` 并记录 `last_error` 保留重试，不阻塞其余独立条目。
"""

from __future__ import annotations

import hashlib
import inspect
import json
import os
import sqlite3
from collections.abc import Awaitable, Callable
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator

from .seal import SealError, Sealer

SPOOLABLE_KINDS: frozenset[str] = frozenset(
    {
        "quick_note",       # 随口记
        "sensor_event",     # 步数/足迹/屏幕时长等被动采集
        "webhook_github",   # GitHub Webhook（保留原始投递编号与校验状态）
        "webhook_generic",  # 通用 Webhook（保留原始投递编号与校验状态）
        "app_event",        # 消费 App 静默事件
    }
)

NON_SPOOLABLE_KINDS: frozenset[str] = frozenset(
    {
        "mail_send",
        "deploy",
        "permission_change",
        "payment",
        "delete",
    }
)

OFFLINE_ACTION_BLOCKED_DETAIL = "主节点离线，对外/不可逆动作不自动排队，请恢复在线后重新确认"
OFFLINE_ACTION_BLOCKED_RESPONSE: dict[str, Any] = {
    "ok": False,
    "error": "studio_offline_action_blocked",
    "detail": OFFLINE_ACTION_BLOCKED_DETAIL,
}

_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS edge_spool (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    kind TEXT NOT NULL,
    idempotency_key TEXT NOT NULL,
    content_hash TEXT NOT NULL,
    source TEXT NOT NULL DEFAULT '',
    occurred_at TEXT NOT NULL,
    payload_sealed TEXT NOT NULL,
    queued_at TEXT NOT NULL,
    replayed_at TEXT,
    attempts INTEGER NOT NULL DEFAULT 0,
    last_error TEXT NOT NULL DEFAULT '',
    UNIQUE(kind, idempotency_key)
);
CREATE INDEX IF NOT EXISTS idx_edge_spool_pending
    ON edge_spool(id ASC)
    WHERE replayed_at IS NULL;
"""


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _normalize_occurred_at(value: str | datetime | None, fallback: str) -> str:
    if value is None:
        return fallback
    if isinstance(value, datetime):
        dt = value if value.tzinfo is not None else value.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc).isoformat()
    text = str(value).strip()
    return text or fallback


def _canonical_json(payload: Any) -> str:
    return json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _sha256_hex(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _tighten_file_mode(path: Path, mode: int = 0o600) -> None:
    try:
        if path.exists():
            os.chmod(path, mode)
    except OSError:
        pass


def _ensure_private_file(path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    if not path.exists():
        fd = os.open(str(path), os.O_CREAT | os.O_RDWR, 0o600)
        os.close(fd)
    os.chmod(path, 0o600)


class EdgeSpool:
    """OCI 薄边缘本地加密 SQLite 离线收件缓冲。"""

    def __init__(self, spool_db_path: str | Path, sealer: Sealer) -> None:
        if sealer is None or not getattr(sealer, "ready", False):
            raise SealError("EdgeSpool 需要已就绪的 Sealer（严禁明文落盘）")
        self._db_path = Path(spool_db_path)
        self._sealer = sealer
        self._init_db()

    @property
    def db_path(self) -> Path:
        return self._db_path

    def _tighten_sidecars(self) -> None:
        _tighten_file_mode(self._db_path, 0o600)
        _tighten_file_mode(Path(f"{self._db_path}-wal"), 0o600)
        _tighten_file_mode(Path(f"{self._db_path}-shm"), 0o600)

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        _ensure_private_file(self._db_path)
        conn = sqlite3.connect(str(self._db_path), timeout=30.0, isolation_level=None)
        conn.row_factory = sqlite3.Row
        try:
            conn.execute("PRAGMA busy_timeout = 5000")
            conn.execute("PRAGMA foreign_keys = ON")
            conn.execute("PRAGMA synchronous = FULL")
            yield conn
        finally:
            conn.close()
            self._tighten_sidecars()

    def _init_db(self) -> None:
        with self._connect() as conn:
            mode = conn.execute("PRAGMA journal_mode = WAL").fetchone()
            if not mode or str(mode[0]).lower() != "wal":
                raise RuntimeError(f"EdgeSpool 无法启用 SQLite WAL 模式（当前：{mode[0] if mode else 'unknown'}）")
            conn.execute("BEGIN IMMEDIATE")
            try:
                for stmt in _SCHEMA_SQL.strip().split(";"):
                    s = stmt.strip()
                    if s:
                        conn.execute(s)
                conn.execute("COMMIT")
            except Exception:
                conn.execute("ROLLBACK")
                raise

    def enqueue(
        self,
        kind: str,
        idempotency_key: str,
        payload: Any,
        *,
        source: str = "",
        occurred_at: str | datetime | None = None,
    ) -> dict[str, Any]:
        """校验离线白/黑名单并幂等加密入队。"""
        kind_norm = str(kind or "").strip()
        if kind_norm in NON_SPOOLABLE_KINDS:
            return dict(OFFLINE_ACTION_BLOCKED_RESPONSE)
        if kind_norm not in SPOOLABLE_KINDS:
            return {
                "ok": False,
                "error": "unsupported_spool_kind",
                "detail": f"不支持离线缓冲的类型：{kind_norm or '(empty)'}，仅允许白名单只增事件",
            }

        idem_key = str(idempotency_key or "").strip()
        if not idem_key:
            raise ValueError("idempotency_key 不能为空")

        canonical = _canonical_json(payload)
        content_hash = _sha256_hex(canonical)
        payload_sealed = self._sealer.seal(canonical)
        queued_at = _utc_now_iso()
        occ = _normalize_occurred_at(occurred_at, queued_at)
        src = str(source or "").strip()

        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            try:
                existing = conn.execute(
                    "SELECT id, content_hash, queued_at, replayed_at FROM edge_spool WHERE kind = ? AND idempotency_key = ?",
                    (kind_norm, idem_key),
                ).fetchone()
                if existing is not None:
                    conn.execute("COMMIT")
                    if str(existing["content_hash"]) == content_hash:
                        return {
                            "ok": True,
                            "queued": True,
                            "deduped": True,
                            "id": int(existing["id"]),
                            "kind": kind_norm,
                            "idempotency_key": idem_key,
                            "content_hash": content_hash,
                            "replayed": existing["replayed_at"] is not None,
                        }
                    return {
                        "ok": False,
                        "queued": False,
                        "conflict": True,
                        "error": "idempotency_conflict",
                        "detail": "同一 (kind, idempotency_key) 已存在不同内容，拒绝覆盖",
                        "id": int(existing["id"]),
                        "kind": kind_norm,
                        "idempotency_key": idem_key,
                        "existing_content_hash": str(existing["content_hash"]),
                        "incoming_content_hash": content_hash,
                    }

                cur = conn.execute(
                    """INSERT INTO edge_spool
                       (kind, idempotency_key, content_hash, source, occurred_at, payload_sealed, queued_at)
                       VALUES (?, ?, ?, ?, ?, ?, ?)""",
                    (kind_norm, idem_key, content_hash, src, occ, payload_sealed, queued_at),
                )
                row_id = int(cur.lastrowid)
                conn.execute("COMMIT")
            except Exception:
                conn.execute("ROLLBACK")
                raise

        return {
            "ok": True,
            "queued": True,
            "deduped": False,
            "id": row_id,
            "kind": kind_norm,
            "idempotency_key": idem_key,
            "content_hash": content_hash,
        }

    def pending_count(self) -> int:
        with self._connect() as conn:
            row = conn.execute("SELECT COUNT(*) FROM edge_spool WHERE replayed_at IS NULL").fetchone()
            return int(row[0]) if row else 0

    def _decode_row(self, row: sqlite3.Row) -> dict[str, Any]:
        plain = self._sealer.open(str(row["payload_sealed"]))
        payload = json.loads(plain)
        return {
            "id": int(row["id"]),
            "kind": str(row["kind"]),
            "idempotency_key": str(row["idempotency_key"]),
            "content_hash": str(row["content_hash"]),
            "source": str(row["source"]),
            "occurred_at": str(row["occurred_at"]),
            "payload": payload,
            "queued_at": str(row["queued_at"]),
            "attempts": int(row["attempts"]),
            "last_error": str(row["last_error"]),
        }

    def list_pending(self, limit: int = 100) -> list[dict[str, Any]]:
        if limit <= 0:
            return []
        with self._connect() as conn:
            rows = conn.execute(
                """SELECT id, kind, idempotency_key, content_hash, source, occurred_at,
                          payload_sealed, queued_at, attempts, last_error
                   FROM edge_spool
                   WHERE replayed_at IS NULL
                   ORDER BY id ASC
                   LIMIT ?""",
                (int(limit),),
            ).fetchall()
        return [self._decode_row(r) for r in rows]

    def _mark_replayed(self, row_id: int) -> bool:
        now_iso = _utc_now_iso()
        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            try:
                cur = conn.execute(
                    """UPDATE edge_spool
                       SET replayed_at = ?, attempts = attempts + 1, last_error = ''
                       WHERE id = ? AND replayed_at IS NULL""",
                    (now_iso, int(row_id)),
                )
                conn.execute("COMMIT")
                return cur.rowcount > 0
            except Exception:
                conn.execute("ROLLBACK")
                raise

    def _mark_failed(self, row_id: int, error_text: str) -> None:
        err = (error_text or "replay_failed").strip()[:500]
        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            try:
                conn.execute(
                    """UPDATE edge_spool
                       SET attempts = attempts + 1, last_error = ?
                       WHERE id = ? AND replayed_at IS NULL""",
                    (err, int(row_id)),
                )
                conn.execute("COMMIT")
            except Exception:
                conn.execute("ROLLBACK")
                raise

    async def replay(
        self,
        handler_coro: Callable[[dict[str, Any]], Awaitable[Any] | Any],
        *,
        batch_size: int = 50,
    ) -> dict[str, Any]:
        """按 id ASC 顺序将待回放条目送达已恢复在线的主节点。

        单条成功才标记 replayed_at；单条失败递增 attempts 并记录 last_error 保留重试，不阻塞其余条目。
        """
        if batch_size <= 0:
            raise ValueError("batch_size 必须是正整数")

        with self._connect() as conn:
            raw_rows = conn.execute(
                """SELECT id, kind, idempotency_key, content_hash, source, occurred_at,
                          payload_sealed, queued_at, attempts, last_error
                   FROM edge_spool
                   WHERE replayed_at IS NULL
                   ORDER BY id ASC
                   LIMIT ?""",
                (int(batch_size),),
            ).fetchall()

        processed = 0
        replayed = 0
        failed = 0
        errors: list[dict[str, Any]] = []

        for row in raw_rows:
            row_id = int(row["id"])
            kind = str(row["kind"])
            idem_key = str(row["idempotency_key"])
            processed += 1
            try:
                item = self._decode_row(row)
                res = handler_coro(item)
                if inspect.isawaitable(res):
                    res = await res
                if res is False:
                    raise RuntimeError("handler_returned_false")
                if isinstance(res, dict) and res.get("ok") is False:
                    msg = str(res.get("error") or res.get("detail") or "handler_returned_not_ok")
                    raise RuntimeError(msg)
            except Exception as exc:  # noqa: BLE001
                err_msg = f"{type(exc).__name__}: {exc}"
                self._mark_failed(row_id, err_msg)
                failed += 1
                errors.append(
                    {
                        "id": row_id,
                        "kind": kind,
                        "idempotency_key": idem_key,
                        "error": err_msg[:500],
                    }
                )
                continue

            if self._mark_replayed(row_id):
                replayed += 1

        return {
            "ok": failed == 0,
            "processed": processed,
            "replayed": replayed,
            "failed": failed,
            "remaining": self.pending_count(),
            "errors": errors,
        }
