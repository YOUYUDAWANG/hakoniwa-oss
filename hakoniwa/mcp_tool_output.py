"""MCP 大工具输出治理与暗号加密外置（洁净室吸收 deepagents + opencode 不变量，零常驻服务、零新表）。

核心不变量：
1. 双阈值 + 单行紧凑 JSON 预览：`MAX_INLINE_CHARS = 12_000`，`PREVIEW_LINE_CHAR_LIMIT = 1_000`，
   同时精确报告 `total_chars` 与 `total_utf8_bytes`，显式区分 `lines_omitted` 与 `lines_clipped`；
2. 字素安全边界裁剪（`grapheme_safe_clip` / `grapheme_safe_slice`）：绝不在 Unicode 组合附加符号或 ZWJ 连字中途劈裂；
3. 主体 + 策略双隔离认证加密信封（v2）：使用宿主 `Sealer.seal()`（AES-256-GCM）和 `Sealer.hmac_hex()`
   按 `policy_id`（`read` / `sealed_data` / `mail` / `nijika` / `nijika_t3` / `nijika_t3_patrol`）与 `owner_actor` 分桶；
   内容哈希与 ref 永不作为授权依据，未配置密钥时敏感负载严格 fail-closed 不泄露预览正文；
4. 三级生命周期保留（绝无无限保留敏感数据）：
   - `ephemeral`：临时工具输出默认 7 天（`RETENTION_SECONDS`）；
   - `active_task`：关联活跃任务（`inbox:*` / `run:*`）的结果在任务结束前免于 7 天清扫，但受 30 天硬隐私上限
     （`MAX_RETENTION_SECONDS`）约束；
   - 长期认知证据不属于磁盘临时归档，应写入年轮（nenrin）或箱庭领域表/笔记；
5. 防自驱逐白名单：`TOOLS_EXCLUDED_FROM_EVICTION` 显式豁免 `hakoniwa_tool_artifact`；
6. 批量回读：`read_tool_artifacts_batch` 对每条直接调用 `read_tool_artifact`，最多 8 条、合计 24000 字，
   单条失败不中断其余条，也不借用前一条的鉴权结果。
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import secrets
import time
import unicodedata
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from cryptography.exceptions import InvalidTag

from .seal import SealError

log = logging.getLogger("hakoniwa.mcp_tool_output")

MAX_INLINE_CHARS = 12_000
PREVIEW_LINE_CHAR_LIMIT = 1_000
MAX_READ_LIMIT = 20_000
DEFAULT_READ_LIMIT = 8_000
MIN_READ_LIMIT = 200
MAX_BATCH_REFS = 8
MAX_BATCH_TOTAL_CHARS = 24_000
RETENTION_SECONDS = 7 * 86_400
MAX_RETENTION_SECONDS = 30 * 86_400
_CLEANUP_INTERVAL_SEC = 3_600.0
TOOLS_EXCLUDED_FROM_EVICTION: frozenset[str] = frozenset({"hakoniwa_tool_artifact"})
VALID_POLICIES: frozenset[str] = frozenset({
    "read", "sealed_data", "mail", "nijika", "nijika_t3", "nijika_t3_patrol",
})
V2_REF_RE = re.compile(r"^v2:(read|sealed_data|mail|nijika|nijika_t3|nijika_t3_patrol):([0-9a-f]{24})$")
V1_REF_RE = re.compile(r"^(read|sealed|mail):([0-9a-f]{24})$")
_OWNER_HASH_CONTEXT = b"hakoniwa-mcp-artifact-owner-v2"
_REF_HASH_CONTEXT = b"hakoniwa-mcp-artifact-ref-v2"
_SCALAR_META_KEYS = frozenset({
    "ok", "error", "detail", "status", "count", "total", "has_more", "next_page",
    "account", "accounts", "collection", "since", "until", "today", "as_of",
    "thread_id", "environment_id", "busy_run_id", "op", "note", "hit_count",
    "needs_reauth_accounts", "reauth_url", "settings_url",
})
_last_cleanup_by_root: dict[str, float] = {}


class ArtifactExpiredError(FileNotFoundError):
    """历史归档已过保留期、超隐私上限或已被撤回清理。"""


class ArtifactCryptoError(RuntimeError):
    """加密密钥未就绪、密钥已轮换或归档密文损坏。"""


def _iso_utc(ts: float) -> str:
    return datetime.fromtimestamp(float(ts), tz=timezone.utc).isoformat()


def _sealer_ready(sealer: Any) -> bool:
    return sealer is not None and bool(getattr(sealer, "ready", False))


def grapheme_safe_slice(text: str, start: int = 0, limit: int | None = None) -> tuple[str, int]:
    """按完整字符簇边界切片（不拆散基础字符与其后跟随的 Unicode 组合音标/变体选择符/ZWJ 连字序列）。"""
    s = str(text or "")
    n = len(s)
    if n == 0:
        return "", 0
    pos = max(0, min(start, n))
    while 0 < pos < n and (
        unicodedata.combining(s[pos])
        or s[pos] in ("\u200d", "\ufe0f", "\ufe0e")
        or (pos > 0 and s[pos - 1] == "\u200d")
    ):
        pos += 1
    if limit is None:
        return s[pos:], n
    end = min(n, pos + max(1, int(limit)))
    if end < n:
        back = end
        while back > pos and (
            unicodedata.combining(s[back])
            or s[back] in ("\u200d", "\ufe0f", "\ufe0e")
            or s[back - 1] == "\u200d"
        ):
            back -= 1
        if back > pos:
            end = back
        else:
            while end < n and (
                unicodedata.combining(s[end])
                or s[end] in ("\u200d", "\ufe0f", "\ufe0e")
                or (end > 0 and s[end - 1] == "\u200d")
            ):
                end += 1
    return s[pos:end], end


def grapheme_safe_clip(text: str, max_chars: int) -> str:
    if len(text) <= max_chars:
        return text
    if max_chars <= 3:
        return grapheme_safe_slice(text, 0, max_chars)[0]
    head, _ = grapheme_safe_slice(text, 0, max_chars - 1)
    return f"{head}…"


def _root_dir(blob_dir: Any) -> Path | None:
    if not blob_dir:
        return None
    return Path(os.path.expanduser(str(blob_dir))) / "mcp_tool_outputs"


def _open_envelope(fp: Path, sealer: Any) -> dict[str, Any]:
    raw = sealer.open(fp.read_text(encoding="utf-8"))
    env = json.loads(raw)
    if not isinstance(env, dict) or env.get("v") != 2:
        raise ValueError("invalid v2 artifact envelope")
    return env


def _should_keep_v2_file(
    fp: Path, *, now: float, sealer: Any, active_task_refs: set[str] | frozenset[str] | None,
) -> bool:
    """判定已超默认 7 天 mtime 的 v2 归档是否因活跃任务依赖仍应保留（严格受 30 天硬上限约束）。"""
    if not _sealer_ready(sealer):
        return False
    try:
        env = _open_envelope(fp, sealer)
    except (SealError, InvalidTag, ValueError, OSError, json.JSONDecodeError):
        return False
    max_exp = float(env.get("max_expires_at") or 0.0)
    exp = float(env.get("expires_at") or 0.0)
    if now > max_exp:
        return False
    task_ref = str(env.get("task_ref") or "").strip()
    if task_ref and active_task_refs and task_ref in active_task_refs:
        return True
    return now <= exp


def cleanup_expired_artifacts(
    blob_dir: Any,
    *,
    now_ts: float | None = None,
    now: float | None = None,
    force: bool = False,
    sealer: Any = None,
    active_task_refs: set[str] | frozenset[str] | None = None,
    protect_paths: set[Path] | frozenset[Path] | None = None,
) -> int:
    """清理过期归档：v1 固定 7 天过期；v2 在 7~30 天内保护仍活跃的任务依赖证据，超 30 天硬上限强制销毁。"""
    root = _root_dir(blob_dir)
    if root is None or not root.is_dir():
        return 0
    eff_now = float(now if now is not None else (now_ts if now_ts is not None else time.time()))
    root_key = str(root.resolve())
    last_at = _last_cleanup_by_root.get(root_key)
    if not force and last_at is not None and 0.0 <= (eff_now - last_at) < _CLEANUP_INTERVAL_SEC:
        return 0
    _last_cleanup_by_root[root_key] = eff_now

    protected = {p.resolve() for p in (protect_paths or ())}
    cutoff = eff_now - RETENTION_SECONDS
    removed = 0

    # 1. 遗留 v1 分桶文件（固定 7 天清理，不延期）
    for bucket in ("read", "sealed", "mail"):
        bdir = root / bucket
        if bdir.is_dir():
            for fp in _iter_seal_files(bdir):
                if _unlink_if_expired_v1(fp, cutoff=cutoff, protected=protected):
                    removed += 1

    # 2. v2 主体+策略双隔离归档
    v2_root = root / "v2"
    if v2_root.is_dir():
        for fp in _iter_v2_seal_files(v2_root):
            try:
                if fp.resolve() in protected:
                    continue
                if fp.stat().st_mtime >= cutoff:
                    continue
            except OSError:
                continue
            if _should_keep_v2_file(fp, now=eff_now, sealer=sealer, active_task_refs=active_task_refs):
                continue
            try:
                fp.unlink(missing_ok=True)
                removed += 1
            except OSError:
                continue
    return removed


def _iter_seal_files(folder: Path) -> list[Path]:
    try:
        return [p for p in folder.iterdir() if p.is_file() and p.suffix == ".seal"]
    except OSError:
        return []


def _iter_v2_seal_files(v2_root: Path) -> list[Path]:
    out: list[Path] = []
    try:
        for pdir in v2_root.iterdir():
            if not pdir.is_dir():
                continue
            for odir in pdir.iterdir():
                if odir.is_dir():
                    out.extend(_iter_seal_files(odir))
    except OSError:
        return out
    return out


def _unlink_if_expired_v1(fp: Path, *, cutoff: float, protected: set[Path]) -> bool:
    try:
        if fp.resolve() in protected:
            return False
        if fp.stat().st_mtime < cutoff:
            fp.unlink(missing_ok=True)
            return True
    except OSError:
        return False
    return False


def purge_artifacts(
    blob_dir: Any,
    *,
    sealer: Any = None,
    owner_actor: str | None = None,
    policy_id: str | None = None,
    tool_name: str | None = None,
    collection: str | None = None,
    all_artifacts: bool = False,
) -> int:
    """数据撤回与密钥吊销后的主动清理接口（不删除任何与当前过滤条件无关的数据）。"""
    root = _root_dir(blob_dir)
    if root is None or not root.is_dir():
        return 0
    if not all_artifacts and not any((owner_actor, policy_id, tool_name, collection)):
        return 0
    removed = 0

    if all_artifacts:
        for bucket in ("read", "sealed", "mail"):
            bdir = root / bucket
            if bdir.is_dir():
                for fp in _iter_seal_files(bdir):
                    try:
                        fp.unlink(missing_ok=True)
                        removed += 1
                    except OSError:
                        pass
        v2_root = root / "v2"
        if v2_root.is_dir():
            for fp in _iter_v2_seal_files(v2_root):
                try:
                    fp.unlink(missing_ok=True)
                    removed += 1
                except OSError:
                    pass
        return removed

    v2_root = root / "v2"
    if not v2_root.is_dir():
        return 0
    if owner_actor:
        owner_hash = _owner_bucket(owner_actor)
    else:
        owner_hash = None
    for fp in _iter_v2_seal_files(v2_root):
        if policy_id and fp.parent.parent.name != policy_id:
            continue
        if owner_hash and fp.parent.name != owner_hash:
            continue
        if owner_actor and not owner_hash and not _sealer_ready(sealer):
            continue
        if tool_name or collection or (owner_actor and not owner_hash):
            if not _sealer_ready(sealer):
                continue
            try:
                env = _open_envelope(fp, sealer)
            except (SealError, InvalidTag, ValueError, OSError, json.JSONDecodeError):
                continue
            if owner_actor and env.get("owner_actor") != owner_actor:
                continue
            if tool_name and env.get("tool") != tool_name:
                continue
            if collection and env.get("collection") != collection:
                continue
        try:
            fp.unlink(missing_ok=True)
            removed += 1
        except OSError:
            continue
    return removed


def _atomic_write_seal(target: Path, sealed_text: str, *, now: float) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    os.chmod(target.parent, 0o700)
    tmp = target.parent / f".tmp_{os.getpid()}_{secrets.token_hex(4)}.seal"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(sealed_text)
            fh.flush()
            os.fsync(fh.fileno())
        os.chmod(tmp, 0o600)
        os.replace(tmp, target)
        os.chmod(target, 0o600)
        os.utime(target, (now, now))
    except Exception:
        try:
            tmp.unlink(missing_ok=True)
        except OSError:
            pass
        raise


def _owner_bucket(actor: str) -> str:
    """稳定单向目录桶标识（不泄露明文主体名，且在密钥轮换后仍可准确区分密钥变更 vs 跨主体越权）。"""
    return hashlib.sha256(f"hakoniwa-owner-v2:{actor}".encode("utf-8")).hexdigest()[:16]


def _persist_artifact(
    *,
    blob_dir: Any,
    sealer: Any,
    owner_actor: str,
    owner_kind: str,
    policy_id: str,
    tool_name: str,
    collection: str,
    task_ref: str,
    patrol_target: tuple[str, str] | None,
    active_task_refs: set[str] | frozenset[str] | None,
    raw_json: str,
    now: float,
) -> tuple[str | None, bool, dict[str, Any]]:
    root = _root_dir(blob_dir)
    if root is None or not _sealer_ready(sealer) or not owner_actor:
        return None, False, {}
    try:
        owner_hash = _owner_bucket(owner_actor)
        ref_hex = sealer.hmac_hex(
            f"{owner_actor}\0{policy_id}\0{raw_json}", context=_REF_HASH_CONTEXT, nbytes=12,
        )
        ref = f"v2:{policy_id}:{ref_hex}"
        target = root / "v2" / policy_id / owner_hash / f"{ref_hex}.seal"
        # 先清理旧过期文件并保护本次写入目标，杜绝复写旧内容时反被后续清理删掉
        cleanup_expired_artifacts(
            blob_dir,
            now=now,
            sealer=sealer,
            active_task_refs=active_task_refs,
            protect_paths={target},
        )
        created_at = now
        max_expires_at = now + MAX_RETENTION_SECONDS
        expires_at = min(now + RETENTION_SECONDS, max_expires_at)
        disk_mtime = now
        eff_task_ref = str(task_ref or "").strip()
        if target.is_file():
            try:
                old_env = _open_envelope(target, sealer)
                old_max = float(old_env.get("max_expires_at") or 0.0)
                old_created = float(old_env.get("created_at") or 0.0)
                old_exp = float(old_env.get("expires_at") or 0.0)
                old_task = str(old_env.get("task_ref") or "").strip()
                if old_created > 0.0 and now <= old_max:
                    created_at = old_created
                    max_expires_at = old_max
                    if eff_task_ref:
                        if old_exp > 0.0 and eff_task_ref == old_task:
                            expires_at = old_exp
                            if expires_at < now:
                                disk_mtime = old_created
                    elif old_task and active_task_refs and old_task in active_task_refs:
                        eff_task_ref = old_task
                        if old_exp > 0.0:
                            expires_at = old_exp
                            if expires_at < now:
                                disk_mtime = old_created
            except (SealError, InvalidTag, ValueError, OSError, json.JSONDecodeError):
                pass
        retention_class = "active_task" if eff_task_ref else "ephemeral"
        envelope = {
            "v": 2,
            "owner_actor": owner_actor,
            "owner_kind": owner_kind,
            "policy_id": policy_id,
            "tool": tool_name,
            "collection": collection,
            "task_ref": eff_task_ref,
            "patrol_target": [str(patrol_target[0]), str(patrol_target[1])] if patrol_target and all(patrol_target) else None,
            "retention_class": retention_class,
            "created_at": created_at,
            "expires_at": expires_at,
            "max_expires_at": max_expires_at,
            "payload": raw_json,
        }
        sealed_text = sealer.seal(json.dumps(envelope, ensure_ascii=False))
        _atomic_write_seal(target, sealed_text, now=disk_mtime)
        return ref, True, {
            "retention_class": retention_class,
            "expires_at": _iso_utc(expires_at),
            "max_expires_at": _iso_utc(max_expires_at),
            "snapshot_semantics": "historical_snapshot",
        }
    except Exception:  # noqa: BLE001
        log.warning("persist mcp tool artifact failed (policy=%s)", policy_id, exc_info=True)
        return None, False, {}


def _line_stats(raw_json: str) -> tuple[int, int]:
    lines = raw_json.splitlines()
    clipped = sum(1 for ln in lines if len(ln) > PREVIEW_LINE_CHAR_LIMIT)
    omitted = max(0, len(lines) - 10)
    return omitted, clipped


def _shrink_value(val: Any, *, head_n: int, tail_n: int, str_cap: int) -> Any:
    if val is None or isinstance(val, (bool, int, float)):
        return val
    if isinstance(val, str):
        return grapheme_safe_clip(val, min(str_cap, PREVIEW_LINE_CHAR_LIMIT))
    if isinstance(val, list):
        n = len(val)
        if n <= head_n + tail_n:
            return [_shrink_value(x, head_n=max(2, head_n // 2), tail_n=1, str_cap=str_cap) for x in val]
        picks = [*val[:head_n], *(val[-tail_n:] if tail_n > 0 else [])]
        return [_shrink_value(x, head_n=max(2, head_n // 2), tail_n=1, str_cap=str_cap) for x in picks]
    if isinstance(val, dict):
        items = list(val.items())
        out: dict[str, Any] = {}
        for k, v in items[: max(8, head_n + tail_n + 4)]:
            out[str(k)] = _shrink_value(v, head_n=max(2, head_n // 2), tail_n=1, str_cap=str_cap)
        return out
    return grapheme_safe_clip(str(val), str_cap)


def _resolve_write_policy(policy_id: str, scope_bucket: str, allow_sealed: bool) -> str:
    if policy_id in VALID_POLICIES:
        return policy_id
    if scope_bucket == "mail":
        return "mail"
    if scope_bucket == "read" and not allow_sealed:
        return "read"
    return "sealed_data"


def bound_mcp_tool_output(
    payload: dict[str, Any],
    *,
    tool_name: str,
    owner_actor: str = "",
    owner_kind: str = "key",
    policy_id: str = "",
    collection: str = "",
    task_ref: str = "",
    patrol_target: tuple[str, str] | None = None,
    active_task_refs: set[str] | frozenset[str] | None = None,
    allow_sealed: bool = False,
    scope_bucket: str = "",
    blob_dir: Any = None,
    sealer: Any = None,
    max_inline_chars: int = MAX_INLINE_CHARS,
    max_chars: int | None = None,
    now: float | None = None,
) -> dict[str, Any]:
    """超限 MCP 返回安全外置加密原文并返回严格有界、精确区分字符/UTF-8字节与历史快照语义的摘要。"""
    if not isinstance(payload, dict) or tool_name in TOOLS_EXCLUDED_FROM_EVICTION:
        return payload
    budget_chars = int(max_chars if max_chars is not None else max_inline_chars)
    raw_json = json.dumps(payload, ensure_ascii=False)
    total_chars = len(raw_json)
    if total_chars <= budget_chars:
        return payload
    total_utf8_bytes = len(raw_json.encode("utf-8"))
    eff_now = float(now if now is not None else time.time())
    eff_policy = _resolve_write_policy(policy_id, scope_bucket, allow_sealed)
    eff_actor = str(owner_actor or "").strip()
    eff_kind = str(owner_kind or "key").strip() or "key"

    ref, persisted, lifecycle_meta = _persist_artifact(
        blob_dir=blob_dir,
        sealer=sealer,
        owner_actor=eff_actor,
        owner_kind=eff_kind,
        policy_id=eff_policy,
        tool_name=tool_name,
        collection=str(collection or "").strip(),
        task_ref=str(task_ref or "").strip(),
        patrol_target=patrol_target,
        active_task_refs=active_task_refs,
        raw_json=raw_json,
        now=eff_now,
    )
    lines_omitted, lines_clipped = _line_stats(raw_json)
    sensitive = eff_policy != "read"
    overflow_meta: dict[str, Any] = {
        "truncated": True,
        "persisted": persisted,
        "tool": tool_name,
        "policy_id": eff_policy,
        "scope_bucket": eff_policy,
        "total_chars": total_chars,
        "total_utf8_bytes": total_utf8_bytes,
        "max_inline_chars": budget_chars,
        "lines_omitted": lines_omitted,
        "lines_clipped": lines_clipped,
        "line_char_limit": PREVIEW_LINE_CHAR_LIMIT,
        "omitted_counts": {k: len(v) for k, v in payload.items() if isinstance(v, (list, dict, str)) and len(json.dumps(v, ensure_ascii=False)) > 600},
        **lifecycle_meta,
        **(
            {
                "artifact_ref": ref,
                "read_tool": "hakoniwa_tool_artifact",
                "snapshot_note": "该句柄读取的是本次调用时的加密历史快照；重新调用原工具返回当前最新实时状态。",
            }
            if ref
            else {
                "note": (
                    "加密归档未就绪，已屏蔽封存正文预览（未写明文）"
                    if sensitive
                    else "加密归档未就绪，已返回有界预览（未写明文）"
                )
            }
        ),
    }

    if persisted or not sensitive:
        for head_n, tail_n, str_cap in ((5, 2, 480), (3, 1, 240), (2, 0, 120), (1, 0, 60)):
            cand: dict[str, Any] = {}
            for k, v in payload.items():
                if k in _SCALAR_META_KEYS:
                    cand[k] = grapheme_safe_clip(v, 500) if isinstance(v, str) else v
                else:
                    cand[k] = _shrink_value(v, head_n=head_n, tail_n=tail_n, str_cap=str_cap)
            cand["_artifact_overflow"] = overflow_meta
            if len(json.dumps(cand, ensure_ascii=False)) <= budget_chars:
                return cand

    safe_scalar_keys = (
        {"ok", "error", "status", "count", "total", "has_more", "collection", "op", "hit_count"}
        if (not persisted and sensitive)
        else _SCALAR_META_KEYS
    )
    minimal: dict[str, Any] = {}
    for k in payload:
        if k in safe_scalar_keys and not isinstance(payload[k], (list, dict)):
            val = payload[k]
            minimal[k] = grapheme_safe_clip(val, 200) if isinstance(val, str) else val
    minimal["_artifact_overflow"] = dict(overflow_meta)
    if len(json.dumps(minimal, ensure_ascii=False)) <= budget_chars:
        return minimal

    minimal["_artifact_overflow"].pop("omitted_counts", None)
    for k in list(minimal.keys()):
        if k != "_artifact_overflow" and len(json.dumps(minimal, ensure_ascii=False)) > budget_chars:
            minimal.pop(k, None)
    if len(json.dumps(minimal, ensure_ascii=False)) > budget_chars:
        core_overflow: dict[str, Any] = {
            "truncated": True,
            "persisted": persisted,
            "total_chars": total_chars,
            "total_utf8_bytes": total_utf8_bytes,
            **({"artifact_ref": ref, "read_tool": "hakoniwa_tool_artifact"} if ref else {"note": "输出超限且已裁减"}),
        }
        minimal = {"_artifact_overflow": core_overflow}
    return minimal


def _resolve_read_policies(allowed_policies: set[str] | frozenset[str] | None, *, allow_sealed: bool, allow_mail: bool) -> frozenset[str]:
    if allowed_policies is not None:
        return frozenset(allowed_policies)
    pols = {"read"}
    if allow_sealed:
        pols.add("sealed_data")
    if allow_mail:
        pols.add("mail")
    return frozenset(pols)


def _locate_v2_file(root: Path, policy_id: str, ref_hex: str, *, caller_actor: str) -> Path:
    pdir = (root / "v2" / policy_id).resolve()
    if not pdir.is_dir():
        raise FileNotFoundError("该历史工具归档不存在或已超保留期被清理（注意：重新调用原工具获取的是当前实时状态，并非历史快照证据）")
    owner_hash = _owner_bucket(caller_actor)
    own_target = (pdir / owner_hash / f"{ref_hex}.seal").resolve()
    if own_target.is_relative_to(pdir) and own_target.is_file():
        return own_target
    if any(p.is_file() for p in pdir.glob(f"*/{ref_hex}.seal")):
        raise PermissionError("403 无权跨主体读取其他调用方的历史工具归档")
    raise FileNotFoundError("该历史工具归档不存在或已超保留期被清理（注意：重新调用原工具获取的是当前实时状态，并非历史快照证据）")


def _load_v2_payload(
    *,
    root: Path,
    ref: str,
    policy_id: str,
    ref_hex: str,
    eff_policies: frozenset[str],
    caller_actor: str,
    patrol_target: tuple[str, str] | None,
    active_task_refs: set[str] | frozenset[str] | None,
    sealer: Any,
    now: float,
    required_task_ref: str = "",
) -> tuple[str, dict[str, Any]]:
    if policy_id not in eff_policies:
        raise PermissionError(f"403 需要 {policy_id} 实时授权才可读取该历史工具归档")
    eff_actor = str(caller_actor or "").strip()
    if not eff_actor:
        raise PermissionError("403 未识别调用主体，禁止读取工具归档")
    target = _locate_v2_file(root, policy_id, ref_hex, caller_actor=eff_actor)
    try:
        env = _open_envelope(target, sealer)
    except (SealError, InvalidTag, ValueError, json.JSONDecodeError) as exc:
        raise ArtifactCryptoError(
            "历史工具归档无法解密（可能因密钥轮换或文件损坏）。注意：重新调用原工具仅返回当前最新实时状态，无法恢复历史快照。"
        ) from exc

    if env.get("policy_id") != policy_id:
        raise PermissionError("403 归档策略标识不匹配")
    if env.get("owner_actor") != eff_actor:
        raise PermissionError("403 无权跨主体读取其他调用方的历史工具归档")
    if policy_id == "nijika_t3_patrol" and "nijika_t3" not in eff_policies:
        saved_pt = tuple(env.get("patrol_target") or ())
        if not patrol_target or saved_pt != tuple(patrol_target):
            raise PermissionError("403 当前巡检回合无权读取其他工坊会话的历史归档")

    bound_task = str(required_task_ref or "").strip()
    saved_task = str(env.get("task_ref") or "").strip()
    if bound_task and saved_task != bound_task:
        raise PermissionError("403 角色回合只能回读本回合授权范围内的工具归档")
    max_exp = float(env.get("max_expires_at") or 0.0)
    exp = float(env.get("expires_at") or 0.0)
    task_ref = saved_task
    task_active = bool(task_ref and active_task_refs and task_ref in active_task_refs)
    if now > max_exp or (now > exp and not task_active):
        try:
            target.unlink(missing_ok=True)
        except OSError:
            pass
        raise ArtifactExpiredError(
            "该历史工具归档已过保留期（注意：重新调用原工具返回的是当前最新实时状态，并非当时的历史快照证据）"
        )
    meta = {
        "retention_class": env.get("retention_class") or "ephemeral",
        "expires_at": _iso_utc(exp),
        "snapshot_semantics": "historical_snapshot",
    }
    return str(env.get("payload") or ""), meta


def _load_v1_legacy_payload(
    *,
    root: Path,
    bucket: str,
    digest: str,
    eff_policies: frozenset[str],
    caller_is_owner: bool,
    sealer: Any,
    now: float,
    required_task_ref: str = "",
) -> tuple[str, dict[str, Any]]:
    if str(required_task_ref or "").strip():
        raise PermissionError("403 角色回合只能回读本回合授权范围内的工具归档")
    # 收紧遗留无主 v1 归档：仅允许主人或具备 nijika 且持对应作用域的常驻主体过渡读取
    req = {"read": "read", "sealed": "sealed_data", "mail": "mail"}[bucket]
    if not (caller_is_owner or ("nijika" in eff_policies and req in eff_policies)):
        raise PermissionError("403 遗留历史归档已收紧权限，禁止跨主体或低权限密钥读取")
    target = (root / bucket / f"{digest}.seal").resolve()
    if not target.is_relative_to(root.resolve()) or not target.is_file():
        raise FileNotFoundError("该历史工具归档不存在或已过保留期被清理（注意：重新调用原工具返回的是当前实时状态）")
    try:
        if target.stat().st_mtime < (now - RETENTION_SECONDS):
            target.unlink(missing_ok=True)
            raise ArtifactExpiredError("该遗留历史归档已超 7 天保留期（重新调用原工具获取的是当前实时状态）")
        raw_json = sealer.open(target.read_text(encoding="utf-8"))
    except ArtifactExpiredError:
        raise
    except (SealError, InvalidTag, ValueError) as exc:
        raise ArtifactCryptoError("遗留历史归档无法解密（密钥轮换或文件损坏）") from exc
    return raw_json, {"retention_class": "legacy_v1_ephemeral", "snapshot_semantics": "historical_snapshot"}


def effective_read_limit(limit: Any) -> int:
    """与单条回读同一条上限：空值回落到默认 8000，再夹在 200 与 20000 之间。"""
    return max(MIN_READ_LIMIT, min(int(limit or DEFAULT_READ_LIMIT), MAX_READ_LIMIT))


def _slice_or_search_payload(raw_json: str, *, ref: str, meta: dict[str, Any], offset: int, limit: int, query: str) -> dict[str, Any]:
    total_chars = len(raw_json)
    total_utf8_bytes = len(raw_json.encode("utf-8"))
    eff_limit = effective_read_limit(limit)
    q_clean = str(query or "").strip()
    if q_clean:
        matches: list[dict[str, Any]] = []
        pattern = re.compile(re.escape(q_clean), re.IGNORECASE)
        last_pos = -1
        budget = eff_limit
        for m_hit in pattern.finditer(raw_json):
            if len(matches) >= 12 or budget <= 120:
                break
            idx = m_hit.start()
            if idx < last_pos:
                continue
            win_start = max(0, idx - 180)
            while win_start > 0 and (
                unicodedata.combining(raw_json[win_start])
                or raw_json[win_start] in ("\u200d", "\ufe0f", "\ufe0e")
                or raw_json[win_start - 1] == "\u200d"
            ):
                win_start -= 1
            snippet, next_cur = grapheme_safe_slice(raw_json, win_start, min(budget, 420))
            matches.append({"offset": win_start, "snippet": snippet})
            budget -= len(snippet) + 32
            last_pos = max(m_hit.end(), next_cur)
        return {
            "artifact_ref": ref,
            "query": q_clean,
            "total_chars": total_chars,
            "total_utf8_bytes": total_utf8_bytes,
            "match_count": len(matches),
            "matches": matches,
            **meta,
        }

    eff_offset = max(0, int(offset or 0))
    chunk, next_off = grapheme_safe_slice(raw_json, eff_offset, eff_limit)
    return {
        "artifact_ref": ref,
        "offset": eff_offset,
        "next_offset": next_off,
        "has_more": next_off < total_chars,
        "total_chars": total_chars,
        "total_utf8_bytes": total_utf8_bytes,
        "chunk": chunk,
        **meta,
    }


def read_tool_artifact(
    ref: str,
    *,
    caller_actor: str = "",
    caller_is_owner: bool = False,
    allowed_policies: set[str] | frozenset[str] | None = None,
    patrol_target: tuple[str, str] | None = None,
    active_task_refs: set[str] | frozenset[str] | None = None,
    allow_sealed: bool = False,
    allow_mail: bool = False,
    blob_dir: Any = None,
    sealer: Any = None,
    offset: int = 0,
    limit: int = DEFAULT_READ_LIMIT,
    query: str = "",
    now: float | None = None,
    required_task_ref: str = "",
) -> dict[str, Any]:
    """按调用主体 + 策略双校验、AES-256-GCM 解密并字素安全分段复读历史 MCP 大输出。

    `required_task_ref` 非空时（角色回合），归档上的 task_ref 必须与本回合一致。
    """
    ref_str = str(ref or "").strip()
    m_v2 = V2_REF_RE.match(ref_str)
    m_v1 = V1_REF_RE.match(ref_str) if m_v2 is None else None
    if m_v2 is None and m_v1 is None:
        raise ValueError("ref 格式非法，须为 `v2:<policy>:<24位hex>`")
    root = _root_dir(blob_dir)
    if root is None:
        raise FileNotFoundError("归档存储目录未配置")
    if not _sealer_ready(sealer):
        raise ArtifactCryptoError("加密密钥未就绪，无法解密历史工具归档（重新调用原工具仅返回当前实时状态）")
    eff_policies = _resolve_read_policies(allowed_policies, allow_sealed=allow_sealed, allow_mail=allow_mail)
    eff_now = float(now if now is not None else time.time())
    if m_v2 is not None:
        raw_json, meta = _load_v2_payload(
            root=root,
            ref=ref_str,
            policy_id=m_v2.group(1),
            ref_hex=m_v2.group(2),
            eff_policies=eff_policies,
            caller_actor=caller_actor,
            patrol_target=patrol_target,
            active_task_refs=active_task_refs,
            sealer=sealer,
            now=eff_now,
            required_task_ref=required_task_ref,
        )
    else:
        assert m_v1 is not None
        raw_json, meta = _load_v1_legacy_payload(
            root=root,
            bucket=m_v1.group(1),
            digest=m_v1.group(2),
            eff_policies=eff_policies,
            caller_is_owner=caller_is_owner,
            sealer=sealer,
            now=eff_now,
            required_task_ref=required_task_ref,
        )
    return _slice_or_search_payload(raw_json, ref=ref_str, meta=meta, offset=offset, limit=limit, query=query)


def _ref_key(raw: Any) -> str:
    if isinstance(raw, str):
        return raw.strip()
    if isinstance(raw, dict):
        ref = raw.get("ref")
        return ref.strip() if isinstance(ref, str) else ""
    return ""


def merge_artifact_refs(
    ref: str = "",
    refs: list[Any] | None = None,
    *,
    offset: int = 0,
    limit: int = DEFAULT_READ_LIMIT,
    query: str = "",
) -> list[Any] | None:
    """未传 `refs` 或 `refs` 为空时返回 None，调用方走单句柄旧路径。

    `ref` 与 `refs` 同时非空时，把 `ref` 按本次 offset/limit/query 放在首位，并去掉后面相同句柄。
    `refs` 内部的重复句柄不合并，以便对同一条归档分窗口回读。
    """
    if refs is None or refs == [] or refs == ():
        return None
    if not isinstance(refs, (list, tuple)):
        raise ValueError("refs 必须是列表，每项为句柄字符串或 {ref, offset?, limit?, query?}")
    items: list[Any] = list(refs)
    ref_clean = str(ref or "").strip()
    if not ref_clean:
        return items
    items.insert(0, {"ref": ref_clean, "offset": offset, "limit": limit, "query": query})
    seen_head = False
    deduped: list[Any] = []
    for raw in items:
        if _ref_key(raw) == ref_clean:
            if seen_head:
                continue
            seen_head = True
        deduped.append(raw)
    return deduped


def _batch_failure(ref: str, exc: BaseException) -> dict[str, Any]:
    """把单条失败收成固定错误码。只保留既有对外说明，密文、超长句柄和内部原文一律换成短句。"""
    if isinstance(exc, ArtifactExpiredError):
        code = "expired"
    elif isinstance(exc, PermissionError):
        code = "forbidden"
    elif isinstance(exc, FileNotFoundError):
        code = "not_found"
    elif isinstance(exc, ArtifactCryptoError):
        code = "crypto_error"
    else:
        code = "invalid_ref"
    clean_ref = str(ref or "").replace("\r", " ").replace("\n", " ").strip()
    safe_ref = clean_ref if len(clean_ref) <= 64 else "<ref_too_long>"
    message = str(exc).replace("\n", " ").strip()
    if not message or "enc:" in message or len(message) > 400:
        message = "该条历史归档无法读取"
    return {"ok": False, "artifact_ref": safe_ref, "error_code": code, "error": message}


def _parse_batch_item(raw: Any) -> tuple[str, int, Any, str]:
    if isinstance(raw, str):
        return raw.strip(), 0, DEFAULT_READ_LIMIT, ""
    if not isinstance(raw, dict):
        raise ValueError("条目须为句柄字符串或 {ref, offset?, limit?, query?}")
    ref_raw = raw.get("ref", "")
    if not isinstance(ref_raw, str):
        raise ValueError("ref 须为字符串")
    try:
        offset = max(0, int(raw.get("offset") or 0))
    except (TypeError, ValueError, OverflowError):
        raise ValueError("offset 须为整数") from None
    query = raw.get("query") or ""
    if not isinstance(query, str):
        raise ValueError("query 须为字符串")
    return ref_raw.strip(), offset, raw.get("limit", DEFAULT_READ_LIMIT), query


def _content_chars(body: dict[str, Any]) -> int:
    if "chunk" in body:
        return len(str(body.get("chunk") or ""))
    return sum(len(str(m.get("snippet") or "")) for m in body.get("matches") or [])


def _trim_to_budget(body: dict[str, Any], budget: int) -> dict[str, Any]:
    if "chunk" in body:
        chunk = str(body.get("chunk") or "")
        if len(chunk) <= budget:
            return body
        clipped, _ = grapheme_safe_slice(chunk, 0, max(budget, 1))
        return {**body, "chunk": clipped, "has_more": True}
    matches = list(body.get("matches") or [])
    kept: list[dict[str, Any]] = []
    used = 0
    for match in matches:
        snippet = str(match.get("snippet") or "")
        room = budget - used
        if room <= 0:
            break
        if len(snippet) > room:
            snippet, _ = grapheme_safe_slice(snippet, 0, room)
            kept.append({**match, "snippet": snippet})
            used += len(snippet)
            break
        kept.append(match)
        used += len(snippet)
    return {**body, "matches": kept, "match_count": len(kept)}


def _budget_exhausted(ref: str) -> dict[str, Any]:
    return {
        "ok": False,
        "artifact_ref": ref,
        "error_code": "budget_exhausted",
        "budget_exhausted": True,
        "error": f"本批字符预算已用尽（上限 {MAX_BATCH_TOTAL_CHARS}），本条未返回正文",
    }


def read_tool_artifacts_batch(
    items: list[Any],
    *,
    caller_actor: str = "",
    caller_is_owner: bool = False,
    allowed_policies: set[str] | frozenset[str] | None = None,
    patrol_target: tuple[str, str] | None = None,
    active_task_refs: set[str] | frozenset[str] | None = None,
    allow_sealed: bool = False,
    allow_mail: bool = False,
    blob_dir: Any = None,
    sealer: Any = None,
    now: float | None = None,
    required_task_ref: str = "",
) -> dict[str, Any]:
    """按顺序逐条调用 `read_tool_artifact`。鉴权、解密、巡检、过期与撤回都走原函数，不缓存上一条的结果。

    超过 `MAX_BATCH_REFS` 直接拒绝。成功条目按剩余字符预算收紧 `limit`；剩余不足 200 字时先鉴权，
    通过则标明 `budget_exhausted` 且不返回正文。单条失败只占一项，不中断整批。
    """
    if not isinstance(items, (list, tuple)):
        raise ValueError("refs 必须是列表，每项为句柄字符串或 {ref, offset?, limit?, query?}")
    queued = list(items)
    if not queued:
        raise ValueError("须提供 ref 或 refs")
    if len(queued) > MAX_BATCH_REFS:
        raise ValueError(f"一次最多回读 {MAX_BATCH_REFS} 条历史归档（收到 {len(queued)} 条），请拆开再读")

    remaining = MAX_BATCH_TOTAL_CHARS
    used = 0
    results: list[dict[str, Any]] = []
    read_kwargs = dict(
        caller_actor=caller_actor,
        caller_is_owner=caller_is_owner,
        allowed_policies=allowed_policies,
        patrol_target=patrol_target,
        active_task_refs=active_task_refs,
        allow_sealed=allow_sealed,
        allow_mail=allow_mail,
        blob_dir=blob_dir,
        sealer=sealer,
        now=now,
        required_task_ref=required_task_ref,
    )
    for raw in queued:
        try:
            ref, offset, raw_limit, query = _parse_batch_item(raw)
        except (TypeError, ValueError) as exc:
            results.append(_batch_failure(_ref_key(raw), exc))
            continue
        try:
            requested = effective_read_limit(raw_limit)
        except (TypeError, ValueError, OverflowError):
            results.append(_batch_failure(ref, ValueError("limit 须为整数")))
            continue
        try:
            if remaining < MIN_READ_LIMIT:
                # 仍要单独鉴权，但正文不进入返回。
                read_tool_artifact(ref, offset=offset, limit=MIN_READ_LIMIT, query=query, **read_kwargs)
                results.append(_budget_exhausted(ref))
                continue
            per_item_limit = min(requested, remaining)
            body = read_tool_artifact(ref, offset=offset, limit=per_item_limit, query=query, **read_kwargs)
        except (PermissionError, ValueError, FileNotFoundError, ArtifactCryptoError) as exc:
            results.append(_batch_failure(ref, exc))
            continue
        if _content_chars(body) > remaining:
            body = _trim_to_budget(body, remaining)
        got = _content_chars(body)
        if got > remaining:
            results.append(_budget_exhausted(ref))
            continue
        remaining -= got
        used += got
        results.append({"ok": True, **body})
    return {
        "batch": True,
        "count": len(results),
        "ok_count": sum(1 for item in results if item.get("ok")),
        "budget_chars": MAX_BATCH_TOTAL_CHARS,
        "budget_used": used,
        "items": results,
    }
