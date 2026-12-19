"""Step 6.1 · Core Profile 可编辑摘要视图（真源分层不变 + 乐观锁安全编辑 + 双时态元数据）。

设计铁律（严格遵循 docs/plans/v2-sota-architecture.md Step 6.1）：
1. 零 DB 迁移、绝不造新真源：Core Profile 只是面向主人的可编辑摘要视图：
   - 私人事实/偏好层（private_editable）：唯一真源在 butler_notes，沿用 Wave 2
     revision + write_token + by_user 并发守卫与 note_sync.py 严格隐私共享白名单；
   - 虹夏主观态层（subjective_readonly）：唯一真源在 nijika_inner（当前 active feel/view），
     显式标为只读透明展示，绝不与硬事实混写；
2. 乐观锁安全编辑：所有通过 Core Profile 写入的条目强制 by_user=true，事务内 FOR UPDATE
   校验 expected_revision（版本不匹配抛 ProfileRevisionConflictError / HTTP 409，严禁静默覆盖），
   原子递增 revision 并分配全新 write_token（UUID）；
3. 双时态语义：每条画像项同时透出 effective_at（有效/生效时间）与 observed_at（获知/记录时间），
   以及 revision、by_user、shareable_to_nenrin。
"""

from __future__ import annotations

from datetime import date, datetime, timezone
import json
import re
from typing import Any

import asyncpg
from starlette.requests import Request
from starlette.responses import Response
from starlette.routing import Route

from . import chat_bridge_runtime, note_sync
from .auth import Principal
from .seal import Sealer

SHARE_PROJECT: str = note_sync.SHARE_PROJECT
SHARE_PREFIXES: tuple[str, ...] = note_sync.SHARE_PREFIXES
BLOCKED_NOTE_PREFIXES: tuple[tuple[str, str], ...] = note_sync.BLOCKED_NOTE_PREFIXES
MAX_NOTE: int = chat_bridge_runtime.MAX_NOTE
MAX_NOTES: int = chat_bridge_runtime.MAX_NOTES
MAX_PROJECT_LEN: int = 80

# 与 butler_notes CHECK (key ~ '^[^[:space:]A-Z]{3,61}$') 及 NOTE_KEY_RE 完全对齐
PROFILE_KEY_RE = re.compile(r"^[a-z0-9][a-z0-9:._\-\u4e00-\u9fff]{2,60}$")

CATEGORIES: tuple[str, ...] = ("preferences", "habits", "style", "rules", "other")
CATEGORY_LABELS: dict[str, str] = {
    "preferences": "偏好（pref:）",
    "habits": "习惯（habit:）",
    "style": "风格（style:）",
    "rules": "规则与经验（rule:/lesson:）",
    "other": "其他长期备忘",
}

SOURCE_LAYER_PRIVATE = "private_editable"
SOURCE_LAYER_SUBJECTIVE = "subjective_readonly"

_META_KEY_PREFIX = "core_profile.meta:"


class ProfileValidationError(ValueError):
    """Core Profile 参数校验失败（HTTP 400）。"""


class ProfileRevisionConflictError(RuntimeError):
    """乐观锁版本号冲突（HTTP 409），严禁静默覆盖。"""

    def __init__(self, *, key: str, expected_revision: int, actual_revision: int | None) -> None:
        self.key = key
        self.expected_revision = expected_revision
        self.actual_revision = actual_revision
        if actual_revision is None:
            msg = f"画像条目 {key} 已被删除或尚未创建（期望版本 {expected_revision}，当前不存在）"
        else:
            msg = f"画像条目 {key} 版本冲突（期望版本 {expected_revision}，当前版本 {actual_revision}），请刷新后重试"
        super().__init__(msg)


def _meta_setting_key(key: str) -> str:
    return f"{_META_KEY_PREFIX}{key}"


def classify_profile_key(key: str) -> str:
    """将 butler_notes.key 归入固定五类视图分组。"""
    if key.startswith("pref:"):
        return "preferences"
    if key.startswith("habit:"):
        return "habits"
    if key.startswith("style:"):
        return "style"
    if key.startswith(("rule:", "lesson:")):
        return "rules"
    return "other"


def is_shareable_to_nenrin(key: str) -> bool:
    """严格复用 note_sync.SHARE_PREFIXES 隐私共享白名单，禁止扩大范围。"""
    return any(key.startswith(prefix) for prefix in SHARE_PREFIXES)


def validate_profile_key(raw_key: str, *, allow_blocked: bool = False) -> str:
    """校验 Core Profile 条目 key 合法性，严格满足 butler_notes 表约束与前缀守卫。"""
    if not isinstance(raw_key, str):
        raise ProfileValidationError("key 必须是字符串")
    key = raw_key.strip()
    if not key:
        raise ProfileValidationError("key 不能为空")
    if any(ch.isspace() for ch in key) or any("A" <= ch <= "Z" for ch in key):
        raise ProfileValidationError("key 不能包含空白字符或大写英文字母")
    if not (3 <= len(key) <= 61) or not PROFILE_KEY_RE.fullmatch(key):
        raise ProfileValidationError("key 需为 3~61 个字符，以小写字母或数字开头，如 pref:reply_style")
    if not allow_blocked:
        for bad_prefix, hint in BLOCKED_NOTE_PREFIXES:
            if key.startswith(bad_prefix):
                raise ProfileValidationError(hint)
    return key


def _validate_value(raw_value: Any) -> str:
    if not isinstance(raw_value, str):
        raise ProfileValidationError("value 必须是非空字符串")
    val = raw_value.strip()
    if not val:
        raise ProfileValidationError("value 不能为空；若要删除请调用删除接口")
    if len(val) > MAX_NOTE:
        raise ProfileValidationError(f"value 不能超过 {MAX_NOTE} 字")
    return val


def _validate_project(raw_project: Any) -> str | None:
    if raw_project is None:
        return None
    if not isinstance(raw_project, str):
        raise ProfileValidationError("project 必须是字符串")
    cleaned = raw_project.strip()
    if not cleaned:
        return None
    if len(cleaned) > MAX_PROJECT_LEN:
        raise ProfileValidationError(f"project 不能超过 {MAX_PROJECT_LEN} 字")
    return cleaned


def _validate_expected_revision(raw_rev: Any) -> int | None:
    if raw_rev is None:
        return None
    if isinstance(raw_rev, bool):
        raise ProfileValidationError("expected_revision 必须是整数")
    if isinstance(raw_rev, int):
        rev = raw_rev
    elif isinstance(raw_rev, str) and raw_rev.strip():
        try:
            rev = int(raw_rev.strip())
        except ValueError as exc:
            raise ProfileValidationError("expected_revision 必须是整数") from exc
    else:
        raise ProfileValidationError("expected_revision 必须是整数")
    if rev < 0:
        raise ProfileValidationError("expected_revision 不能为负数")
    return rev


def _normalize_effective_at(raw: Any) -> str | None:
    if raw is None:
        return None
    if isinstance(raw, datetime):
        dt = raw if raw.tzinfo is not None else raw.replace(tzinfo=timezone.utc)
        return dt.isoformat()
    if isinstance(raw, date):
        return raw.isoformat()
    if isinstance(raw, str):
        text = raw.strip()
        if not text:
            return None
        if re.fullmatch(r"\d{4}-\d{2}-\d{2}", text):
            try:
                return date.fromisoformat(text).isoformat()
            except ValueError as exc:
                raise ProfileValidationError(f"effective_at 日期格式非法：{text}") from exc
        try:
            dt = datetime.fromisoformat(text.replace("Z", "+00:00"))
        except ValueError as exc:
            raise ProfileValidationError(f"effective_at 时间格式非法（需为 ISO 8601）：{text}") from exc
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.isoformat()
    raise ProfileValidationError("effective_at 必须是 ISO 8601 字符串、date 或 datetime")


async def _load_all_item_meta(conn: asyncpg.Connection, sealer: Sealer) -> dict[str, dict[str, Any]]:
    """读取附属双时态/项目元数据（加密存放在 settings 表，绝不作为独立真源）。"""
    rows = await conn.fetch(
        "SELECT key, value FROM settings WHERE key LIKE $1",
        f"{_META_KEY_PREFIX}%",
    )
    out: dict[str, dict[str, Any]] = {}
    prefix_len = len(_META_KEY_PREFIX)
    for r in rows:
        item_key = str(r["key"])[prefix_len:]
        try:
            parsed = json.loads(sealer.open(str(r["value"])))
            if isinstance(parsed, dict):
                out[item_key] = parsed
        except Exception:  # noqa: BLE001 — 附属元数据损坏时安全回落为 butler_notes.updated_at
            continue
    return out


async def _load_item_meta(conn: asyncpg.Connection, sealer: Sealer, key: str) -> dict[str, Any]:
    raw = await conn.fetchval("SELECT value FROM settings WHERE key = $1", _meta_setting_key(key))
    if not raw:
        return {}
    try:
        parsed = json.loads(sealer.open(str(raw)))
        return parsed if isinstance(parsed, dict) else {}
    except Exception:  # noqa: BLE001
        return {}


async def _save_item_meta(conn: asyncpg.Connection, sealer: Sealer, key: str, meta: dict[str, Any]) -> None:
    sealed = sealer.seal(json.dumps(meta, ensure_ascii=False))
    await conn.execute(
        """INSERT INTO settings(key, value, updated_at, updated_by)
           VALUES ($1, $2, now(), 'core_profile')
           ON CONFLICT (key) DO UPDATE
           SET value = EXCLUDED.value, updated_at = now(), updated_by = EXCLUDED.updated_by""",
        _meta_setting_key(key),
        sealed,
    )


def _format_private_item(row: asyncpg.Record, sealer: Sealer, meta: dict[str, Any] | None = None) -> dict[str, Any]:
    key = str(row["key"])
    observed_at = row["updated_at"].isoformat()
    meta_dict = meta or {}
    effective_at = str(meta_dict.get("effective_at") or observed_at)
    project = meta_dict.get("project")
    shareable = is_shareable_to_nenrin(key)
    return {
        "key": key,
        "value": sealer.open(row["body"]),
        "category": classify_profile_key(key),
        "source_layer": SOURCE_LAYER_PRIVATE,
        "source_table": "butler_notes",
        "editable": True,
        "project": str(project) if project else None,
        "by_user": bool(row["by_user"]),
        "revision": int(row["revision"]),
        "write_token": str(row["write_token"]),
        "effective_at": effective_at,
        "observed_at": observed_at,
        "shareable_to_nenrin": shareable,
        "share_project": SHARE_PROJECT if shareable else None,
        "synced_to_nenrin": row["nenrin_fact"] is not None,
        "nenrin_fact": int(row["nenrin_fact"]) if row["nenrin_fact"] is not None else None,
        "nenrin_version": int(row["nenrin_version"]) if row["nenrin_version"] is not None else None,
    }


def _format_subjective_item(row: asyncpg.Record, sealer: Sealer) -> dict[str, Any]:
    ts = row["created_at"].isoformat()
    return {
        "id": int(row["id"]),
        "kind": str(row["kind"]),
        "about": str(row["about"] or ""),
        "text": sealer.open(row["body"]),
        "source_layer": SOURCE_LAYER_SUBJECTIVE,
        "source_table": "nijika_inner",
        "editable": False,
        "effective_at": ts,
        "observed_at": ts,
    }


async def build_core_profile(
    conn: asyncpg.Connection,
    sealer: Sealer,
    *,
    include_subjective: bool = True,
) -> dict[str, Any]:
    """构建分层 Core Profile 只读/可编辑摘要视图（零新真源）。"""
    generated_at = datetime.now(timezone.utc).isoformat()
    note_rows = await conn.fetch(
        """SELECT key, body, updated_at, by_user, nenrin_fact, nenrin_version, revision, write_token
           FROM butler_notes
           ORDER BY by_user DESC, updated_at DESC, key ASC"""
    )
    meta_map = await _load_all_item_meta(conn, sealer)

    categories: dict[str, list[dict[str, Any]]] = {cat: [] for cat in CATEGORIES}
    items: list[dict[str, Any]] = []
    for r in note_rows:
        item = _format_private_item(r, sealer, meta_map.get(str(r["key"])))
        categories[item["category"]].append(item)
        items.append(item)

    feel_items: list[dict[str, Any]] = []
    view_items: list[dict[str, Any]] = []
    if include_subjective:
        feel_rows = await conn.fetch(
            """SELECT id, kind, about, body, created_at
               FROM nijika_inner
               WHERE kind = 'feel' AND active
               ORDER BY created_at DESC, id DESC
               LIMIT 5"""
        )
        view_rows = await conn.fetch(
            """SELECT id, kind, about, body, created_at
               FROM nijika_inner
               WHERE kind = 'view' AND active
               ORDER BY created_at DESC, id DESC"""
        )
        feel_items = [_format_subjective_item(r, sealer) for r in feel_rows]
        view_items = [_format_subjective_item(r, sealer) for r in view_rows]

    total_items = len(items)
    user_authored = sum(1 for it in items if it["by_user"])
    shareable_count = sum(1 for it in items if it["shareable_to_nenrin"])
    subjective_total = len(feel_items) + len(view_items)

    return {
        "ok": True,
        "schema_version": 1,
        "source_layers": {
            SOURCE_LAYER_PRIVATE: {
                "source_table": "butler_notes",
                "editable": True,
                "share_project": SHARE_PROJECT,
                "share_prefixes": list(SHARE_PREFIXES),
            },
            SOURCE_LAYER_SUBJECTIVE: {
                "source_table": "nijika_inner",
                "editable": False,
                "included": bool(include_subjective),
            },
        },
        "categories": categories,
        "items": items,
        "subjective_layer": {
            "source_layer": SOURCE_LAYER_SUBJECTIVE,
            "source_table": "nijika_inner",
            "editable": False,
            "included": bool(include_subjective),
            "feel": feel_items,
            "views": view_items,
            "total": subjective_total,
        },
        "stats": {
            "total_items": total_items,
            "user_authored": user_authored,
            "shareable_count": shareable_count,
            "subjective_count": subjective_total,
            "by_category": {cat: len(categories[cat]) for cat in CATEGORIES},
            "generated_at": generated_at,
        },
        "total_items": total_items,
        "user_authored": user_authored,
        "shareable_count": shareable_count,
        "generated_at": generated_at,
    }


async def upsert_core_profile_item(
    conn: asyncpg.Connection,
    sealer: Sealer,
    *,
    key: str,
    value: str,
    project: str | None = None,
    expected_revision: int | None = None,
    effective_at: str | date | datetime | None = None,
) -> dict[str, Any]:
    """安全创建/更新 Core Profile 私人画像项：强制 by_user=true、事务内乐观锁递增 revision 并刷新 write_token。"""
    clean_key = validate_profile_key(key, allow_blocked=False)
    clean_val = _validate_value(value)
    clean_project = _validate_project(project)
    exp_rev = _validate_expected_revision(expected_revision)
    eff_at_iso = _normalize_effective_at(effective_at)
    sealed_body = sealer.seal(clean_val)

    async with conn.transaction():
        prev = await conn.fetchrow(
            """SELECT key, body, updated_at, by_user, nenrin_fact, nenrin_version, revision, write_token
               FROM butler_notes
               WHERE key = $1
               FOR UPDATE""",
            clean_key,
        )
        if prev is not None:
            actual_rev = int(prev["revision"])
            if exp_rev is not None and actual_rev != exp_rev:
                raise ProfileRevisionConflictError(
                    key=clean_key,
                    expected_revision=exp_rev,
                    actual_revision=actual_rev,
                )
            row = await conn.fetchrow(
                """UPDATE butler_notes
                   SET body = $2,
                       by_user = true,
                       revision = revision + 1,
                       write_token = gen_random_uuid(),
                       updated_at = now()
                   WHERE key = $1
                   RETURNING key, body, updated_at, by_user, nenrin_fact, nenrin_version, revision, write_token""",
                clean_key,
                sealed_body,
            )
            created = False
        else:
            if exp_rev is not None and exp_rev > 0:
                raise ProfileRevisionConflictError(
                    key=clean_key,
                    expected_revision=exp_rev,
                    actual_revision=None,
                )
            if int(await conn.fetchval("SELECT count(*) FROM butler_notes")) >= MAX_NOTES:
                raise ProfileValidationError(f"笔记满 {MAX_NOTES} 条了，先合并或删掉旧的")
            row = await conn.fetchrow(
                """INSERT INTO butler_notes(key, body, by_user, revision, write_token)
                   VALUES ($1, $2, true, 1, gen_random_uuid())
                   ON CONFLICT (key) DO NOTHING
                   RETURNING key, body, updated_at, by_user, nenrin_fact, nenrin_version, revision, write_token""",
                clean_key,
                sealed_body,
            )
            if row is None:
                cur = await conn.fetchrow(
                    """SELECT key, body, updated_at, by_user, nenrin_fact, nenrin_version, revision, write_token
                       FROM butler_notes
                       WHERE key = $1
                       FOR UPDATE""",
                    clean_key,
                )
                cur_rev = int(cur["revision"]) if cur is not None else None
                if exp_rev is not None and cur_rev != exp_rev:
                    raise ProfileRevisionConflictError(
                        key=clean_key,
                        expected_revision=exp_rev,
                        actual_revision=cur_rev,
                    )
                row = await conn.fetchrow(
                    """UPDATE butler_notes
                       SET body = $2,
                           by_user = true,
                           revision = revision + 1,
                           write_token = gen_random_uuid(),
                           updated_at = now()
                       WHERE key = $1
                       RETURNING key, body, updated_at, by_user, nenrin_fact, nenrin_version, revision, write_token""",
                    clean_key,
                    sealed_body,
                )
                created = False
            else:
                created = True

        prev_meta = await _load_item_meta(conn, sealer, clean_key)
        next_meta = dict(prev_meta)
        if eff_at_iso is not None:
            next_meta["effective_at"] = eff_at_iso
        if clean_project is not None:
            next_meta["project"] = clean_project
        if next_meta:
            await _save_item_meta(conn, sealer, clean_key, next_meta)

    assert row is not None
    item = _format_private_item(row, sealer, next_meta)
    return {
        "ok": True,
        "created": created,
        "item": item,
    }


async def delete_core_profile_item(
    conn: asyncpg.Connection,
    *,
    key: str,
    expected_revision: int | None = None,
) -> dict[str, Any]:
    """带乐观锁保护原子删除 Core Profile 私人画像项（对齐 butler_notes 硬删除语义）。"""
    clean_key = validate_profile_key(key, allow_blocked=True)
    exp_rev = _validate_expected_revision(expected_revision)

    async with conn.transaction():
        prev = await conn.fetchrow(
            "SELECT key, revision, by_user, write_token, updated_at FROM butler_notes WHERE key = $1 FOR UPDATE",
            clean_key,
        )
        if prev is None:
            if exp_rev is not None:
                raise ProfileRevisionConflictError(
                    key=clean_key,
                    expected_revision=exp_rev,
                    actual_revision=None,
                )
            return {
                "ok": False,
                "deleted": False,
                "key": clean_key,
                "previous_revision": None,
            }
        actual_rev = int(prev["revision"])
        if exp_rev is not None and actual_rev != exp_rev:
            raise ProfileRevisionConflictError(
                key=clean_key,
                expected_revision=exp_rev,
                actual_revision=actual_rev,
            )
        await conn.execute("DELETE FROM butler_notes WHERE key = $1", clean_key)
        await conn.execute("DELETE FROM settings WHERE key = $1", _meta_setting_key(clean_key))

    return {
        "ok": True,
        "deleted": True,
        "key": clean_key,
        "previous_revision": actual_rev,
    }


def format_core_profile_text(profile: dict[str, Any]) -> str:
    """将分层 Core Profile 渲染为简洁可读的 CLI 终端摘要。"""
    stats = profile.get("stats") or {}
    lines = [
        "Core Profile 分层摘要视图（真源分层不变）",
        f"私人事实/偏好层（butler_notes，可编辑）：共 {stats.get('total_items', 0)} 条"
        f" | 本人写入 {stats.get('user_authored', 0)} 条"
        f" | 可共享年轮 {stats.get('shareable_count', 0)} 条"
        f" | 生成于 {stats.get('generated_at', '')}",
    ]
    cats = profile.get("categories") or {}
    for cat in CATEGORIES:
        entries = cats.get(cat) or []
        if not entries:
            continue
        lines.append(f"[{CATEGORY_LABELS.get(cat, cat)}] ({len(entries)})")
        for it in entries:
            owner_tag = "本人" if it.get("by_user") else "管家"
            share_tag = f"可共享->{it['share_project']}" if it.get("shareable_to_nenrin") else "仅本地"
            proj_tag = f" project={it['project']}" if it.get("project") else ""
            lines.append(
                f"  - {it['key']} = {it['value']} "
                f"(rev={it['revision']}, {owner_tag}, {share_tag}{proj_tag}, "
                f"effective={it['effective_at']}, observed={it['observed_at']})"
            )

    subj = profile.get("subjective_layer") or {}
    if subj.get("included", True):
        feel_list = subj.get("feel") or []
        view_list = subj.get("views") or []
        lines.append(
            f"虹夏主观态层（nijika_inner，只读 subjective_readonly）："
            f"心情 {len(feel_list)} 条 | 看法 {len(view_list)} 条"
        )
        for f in feel_list:
            lines.append(f"  - [feel #{f['id']}] {f['text']} (observed={f['observed_at']})")
        for v in view_list:
            about = f"关于「{v['about']}」" if v.get("about") else ""
            lines.append(f"  - [view #{v['id']}] {about}{v['text']} (observed={v['observed_at']})")
    return "\n".join(lines)


def _parse_bool_query(raw: str | None, *, default: bool = True) -> bool:
    if raw is None or not raw.strip():
        return default
    low = raw.strip().lower()
    if low in ("1", "true", "yes", "on"):
        return True
    if low in ("0", "false", "no", "off"):
        return False
    raise ProfileValidationError(f"布尔参数非法：{raw}")


def build_routes(*, api_wrap: Any, state: Any, body_fn: Any, json_fn: Any) -> list[Route]:
    """注册 Core Profile 分层摘要与乐观锁安全编辑 HTTP 路由（全部 owner_only=True）。"""

    @api_wrap("sealed", owner_only=True)
    async def api_core_profile_get(request: Request, who: Principal) -> Response:
        del who
        try:
            include_subjective = _parse_bool_query(request.query_params.get("include_subjective"), default=True)
        except ProfileValidationError as exc:
            return json_fn(400, {"error": "invalid", "detail": str(exc)})
        async with state.pool.acquire() as conn:
            profile = await build_core_profile(conn, state.sealer, include_subjective=include_subjective)
        return json_fn(200, profile)

    @api_wrap("sealed", owner_only=True)
    async def api_core_profile_item_put(request: Request, who: Principal) -> Response:
        del who
        key = str(request.path_params.get("key") or "")
        try:
            body = await body_fn(request)
        except ValueError as exc:
            return json_fn(400, {"error": "invalid", "detail": str(exc)})
        if "value" not in body:
            return json_fn(400, {"error": "invalid", "detail": "请求体必须提供 value 字段"})
        try:
            async with state.pool.acquire() as conn:
                out = await upsert_core_profile_item(
                    conn,
                    state.sealer,
                    key=key,
                    value=body.get("value"),
                    project=body.get("project"),
                    expected_revision=body.get("expected_revision"),
                    effective_at=body.get("effective_at"),
                )
        except ProfileValidationError as exc:
            return json_fn(400, {"error": "invalid", "detail": str(exc)})
        except ProfileRevisionConflictError as exc:
            return json_fn(
                409,
                {
                    "error": "revision_conflict",
                    "key": exc.key,
                    "expected_revision": exc.expected_revision,
                    "actual_revision": exc.actual_revision,
                    "detail": str(exc),
                },
            )
        return json_fn(200, out)

    @api_wrap("sealed", owner_only=True)
    async def api_core_profile_item_delete(request: Request, who: Principal) -> Response:
        del who
        key = str(request.path_params.get("key") or "")
        query_rev = request.query_params.get("expected_revision")
        body_rev: Any = None
        try:
            body = await body_fn(request)
            body_rev = body.get("expected_revision")
        except ValueError as exc:
            return json_fn(400, {"error": "invalid", "detail": str(exc)})
        try:
            q_val = _validate_expected_revision(query_rev) if query_rev is not None and query_rev.strip() != "" else None
            b_val = _validate_expected_revision(body_rev)
            if q_val is not None and b_val is not None and q_val != b_val:
                raise ProfileValidationError("query 与 body 中的 expected_revision 不一致")
            exp_rev = q_val if q_val is not None else b_val
            async with state.pool.acquire() as conn:
                out = await delete_core_profile_item(conn, key=key, expected_revision=exp_rev)
        except ProfileValidationError as exc:
            return json_fn(400, {"error": "invalid", "detail": str(exc)})
        except ProfileRevisionConflictError as exc:
            return json_fn(
                409,
                {
                    "error": "revision_conflict",
                    "key": exc.key,
                    "expected_revision": exc.expected_revision,
                    "actual_revision": exc.actual_revision,
                    "detail": str(exc),
                },
            )
        if not out.get("deleted"):
            return json_fn(
                404,
                {
                    "ok": False,
                    "deleted": False,
                    "error": "not_found",
                    "key": out["key"],
                    "detail": f"未找到画像条目：{out['key']}",
                },
            )
        return json_fn(200, out)

    return [
        Route("/api/profile/core", api_core_profile_get, methods=["GET"]),
        Route("/api/profile/core/items/{key:path}", api_core_profile_item_put, methods=["PUT"]),
        Route("/api/profile/core/items/{key:path}", api_core_profile_item_delete, methods=["DELETE"]),
    ]
