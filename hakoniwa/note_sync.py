"""随身笔记并发写入与年轮条件回执同步（v2.1 Step 1）。

职责：
- 同一事务内行锁（FOR UPDATE）读写 butler_notes，原子递增 revision 并分配不可复用 write_token（UUID）；
- UPSERT 带 `WHERE NOT butler_notes.by_user` 条件，首次写入并发遇到用户本人笔记时拒绝覆盖；
- 年轮回执强制按 (key, revision, write_token) 条件更新，迟到的旧回执（含删除后同名重建）绝不覆盖新正文；
- 年轮返回版本冲突时绝不无条件降级为裸新建重复事实，先核对本地 (revision, write_token) 是否已被新写入取代。
"""

from __future__ import annotations

import re
from typing import Any
from uuid import UUID

from . import chat_bridge_runtime
from .nenrin import NenrinError

SHARE_PROJECT = "用户画像与偏好"
SHARE_PREFIXES = ("pref:", "habit:", "style:")
BLOCKED_NOTE_PREFIXES: tuple[tuple[str, str], ...] = (
    ("nenrin:", "年轮事实不再反向镜像到随身笔记，请直接读写年轮（search_facts / write_fact）"),
    ("mirror:", "mirror: 已退役，请直接读写年轮（search_facts / write_fact）"),
    ("t3:", "远程 T3 配对凭据存放在 settings 表，不可写入随身笔记"),
    ("watch:", "临时盯梢请记进挂念（hakoniwa_nijika_concern），不要写随身笔记"),
    ("ops:", "临时巡检/运维记录请记进挂念或直接写年轮，随身笔记只留长期规则、偏好与经验"),
    ("pm-digest:", "项目进展摘要属于临时快照，请用年轮或挂念跟踪，不要写随身笔记"),
    ("issue:", "故障/健康问题由系统故障表或挂念跟踪，不要写随身笔记"),
)
_USER_OWNED_NOTE_ERR = "这条笔记是用户亲自写或改过的，以用户的为准，不能改也不能删"


def normalize_note_key(raw_key: str) -> str:
    """自动规范化随身笔记 key（小写、空白换 -），不再因大小写或空格直接拒收。"""
    cleaned = re.sub(r"\s+", "-", (raw_key or "").strip().lower())
    cleaned = re.sub(r"[^a-z0-9:._\-\u4e00-\u9fff]+", "-", cleaned).strip("-")
    return cleaned[:80]


def _is_nenrin_not_found(err_msg: str) -> bool:
    low = (err_msg or "").lower()
    return any(tok in low for tok in ("not_found", "not found", "404", "不存在", "找不到"))


def _is_nenrin_version_conflict(err_msg: str) -> bool:
    low = (err_msg or "").lower()
    return any(tok in low for tok in (
        "conflict", "409", "expected_version", "version_mismatch", "version mismatch", "版本冲突", "已被取代", "superseded",
    ))


async def share_note_to_nenrin(
    st: Any,
    key: str,
    text: str,
    prev: Any,
    *,
    expected_revision: int | None = None,
    expected_write_token: str | UUID | None = None,
    is_delete: bool = False,
) -> dict[str, Any]:
    token_str = ""
    if not is_delete:
        token_str = str(expected_write_token).strip() if expected_write_token is not None else ""
        if expected_revision is None or not token_str:
            raise ValueError("share_note_to_nenrin requires expected_revision and expected_write_token")
        token_str = str(UUID(token_str))

    env = st.brain.env()
    args: dict[str, Any] = {
        "project": SHARE_PROJECT,
        "category": "background",
        "text": text[:600],
        "evidence_date": env.today.isoformat(),
        "source_kind": "agent_report",
    }
    has_prev_fact = bool(prev and prev["nenrin_fact"])
    first_args = (args | {"supersedes": prev["nenrin_fact"], "expected_version": prev["nenrin_version"] or 1}) if has_prev_fact else args
    last_err = ""
    res: dict[str, Any] | None = None

    for attempt_idx, a in enumerate((first_args, args) if has_prev_fact else (first_args,)):
        try:
            res = await env.nenrin.write_fact(**a)
            break
        except NenrinError as exc:
            last_err = str(exc)[:200]
            if "duplicate_of" in last_err or "重复" in last_err:
                return {"ok": True, "note": "年轮里已经有同样的了"}
            if not is_delete:
                async with st.pool.acquire() as conn:
                    cur = await conn.fetchrow("SELECT revision, write_token FROM butler_notes WHERE key=$1", key)
                if (
                    cur is None
                    or int(cur["revision"]) != int(expected_revision)
                    or str(cur["write_token"]) != token_str
                ):
                    return {"ok": True, "superseded_locally": True}
            if attempt_idx == 0 and has_prev_fact:
                if _is_nenrin_not_found(last_err):
                    continue
                if _is_nenrin_version_conflict(last_err):
                    return {"ok": False, "conflict": True, "error": f"本地已记，年轮版本冲突未覆盖：{last_err}"}
                break
            break

    if res is None:
        return {"ok": False, "error": f"本地记了，年轮没收：{last_err}"}

    fact = res.get("fact") or {}
    if is_delete:
        return {"ok": True, "fact": fact.get("id")}

    async with st.pool.acquire() as conn:
        status = await conn.execute(
            "UPDATE butler_notes SET nenrin_fact=$2, nenrin_version=$3 WHERE key=$1 AND revision=$4 AND write_token=$5::uuid",
            key, fact.get("id"), fact.get("version"), int(expected_revision), token_str,
        )
        if status != "UPDATE 1":
            return {"ok": True, "fact": fact.get("id"), "stale_receipt_ignored": True}
    return {"ok": True, "fact": fact.get("id")}


async def write_note(st: Any, key: str, body: str, share: bool = False) -> dict[str, Any]:
    key = normalize_note_key(key)
    if not chat_bridge_runtime.NOTE_KEY_RE.match(key or ""):
        return {"ok": False, "error": "key 不能为空，至少 2 个字符，比如 pref:早报长度"}
    if share and not key.startswith(SHARE_PREFIXES):
        return {"ok": False, "error": f"要共享到年轮的笔记 key 得以 {'、'.join(SHARE_PREFIXES)} 开头"}
    body = (body or "").strip()
    new_revision: int | None = None
    new_write_token: str | None = None
    deleted = False
    async with st.pool.acquire() as conn:
        async with conn.transaction():
            prev = await conn.fetchrow(
                "SELECT by_user, nenrin_fact, nenrin_version, revision, write_token FROM butler_notes WHERE key=$1 FOR UPDATE",
                key,
            )
            if prev and prev["by_user"]:
                return {"ok": False, "error": _USER_OWNED_NOTE_ERR}
            if not body:
                n = await conn.execute("DELETE FROM butler_notes WHERE key=$1 AND NOT by_user", key)
                if n != "DELETE 1" and not prev:
                    if await conn.fetchval("SELECT by_user FROM butler_notes WHERE key=$1", key):
                        return {"ok": False, "error": _USER_OWNED_NOTE_ERR}
                deleted = n == "DELETE 1"
            else:
                if len(body) > chat_bridge_runtime.MAX_NOTE:
                    return {"ok": False, "error": f"一条笔记不超过 {chat_bridge_runtime.MAX_NOTE} 字"}
                if not prev:
                    for bad_prefix, hint in BLOCKED_NOTE_PREFIXES:
                        if key.startswith(bad_prefix):
                            return {"ok": False, "error": hint}
                    if await conn.fetchval("SELECT count(*) FROM butler_notes") >= chat_bridge_runtime.MAX_NOTES:
                        return {"ok": False, "error": f"笔记满 {chat_bridge_runtime.MAX_NOTES} 条了，先合并或删掉旧的"}
                row = await conn.fetchrow(
                    """INSERT INTO butler_notes(key, body, revision, write_token)
                       VALUES ($1, $2, 1, gen_random_uuid())
                       ON CONFLICT (key) DO UPDATE
                       SET body=EXCLUDED.body, revision=butler_notes.revision + 1, updated_at=now()
                       WHERE NOT butler_notes.by_user
                       RETURNING revision, write_token""",
                    key, st.sealer.seal(body),
                )
                if row is None:
                    return {"ok": False, "error": _USER_OWNED_NOTE_ERR}
                new_revision = int(row["revision"])
                new_write_token = str(row["write_token"])
    if not body:
        out: dict[str, Any] = {"ok": True, "deleted": deleted}
        if prev and prev["nenrin_fact"]:
            out["nenrin"] = await share_note_to_nenrin(
                st, key, f"管家此前的观察「{key}」已撤回，不再作数。", prev, is_delete=True,
            )
        return out
    out = {"ok": True, "updated" if prev else "created": key, "revision": new_revision}
    if share or (prev and prev["nenrin_fact"]):
        out["nenrin"] = await share_note_to_nenrin(
            st,
            key,
            f"管家观察（{key.split(':', 1)[1] if ':' in key else key}）：{body}",
            prev,
            expected_revision=new_revision,
            expected_write_token=new_write_token,
        )
    return out
