"""微信历史聊天独立封存归档与按需检索（2026-11-20）。

- 仅存白名单会话，正文/显示名/备注/说话人全部走 Sealer 封存；不写 events，不混入 daytalk.lines。
- 按「同会话 + 30 分钟间隔 / 字数上限」切成对话块，由 hakoniwa_nijika_recall(domains=["wechat"]) 按需查原文。
"""

from __future__ import annotations

import hashlib
import json
import re
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import asyncpg

from . import life_recall, search_index
from .seal import Sealer

DEFAULT_GAP_MINUTES = 30
DEFAULT_MAX_CHARS = 6000
WECHAT_SCAN_CAP = 25000
WECHAT_HIT_CAP = 12
EXCERPT_CHARS = 420
FULL_TEXT_CAP = 20_000
SYNC_LAST_KEY = "wechat.sync.last_run"
SEARCH_ENTITY_KIND = "wechat_sessions"
MAX_IMPORT_BYTES = 10 * 1024 * 1024
# 只过滤纯无义表情/拍一拍占位符；保留 [语音通话] / [转账] / [文件] / [图片] / [视频] 等有事实意义的事件记录
_PLACEHOLDER_ONLY_RE = re.compile(r"^(?:\[(?:动画表情|表情|表情包|拍了拍|撤回了一条消息)\]\s*)+$")
_SYSTEM_TYPES = {10000, 10002}
_OVERVIEW_QUERIES = {"*", "列表", "有哪些聊天", "微信列表"}


def _parse_ts(raw: Any, tz: ZoneInfo) -> datetime | None:
    if raw is None or raw == "":
        return None
    if isinstance(raw, (int, float)):
        v = float(raw)
        if v > 1e12:
            v /= 1000.0
        if v <= 0:
            return None
        return datetime.fromtimestamp(v, tz=timezone.utc).astimezone(tz)
    s = str(raw).strip()
    if not s:
        return None
    if s.isdigit():
        return _parse_ts(int(s), tz)
    try:
        dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=tz)
        return dt.astimezone(tz)
    except ValueError:
        pass
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M"):
        try:
            return datetime.strptime(s, fmt).replace(tzinfo=tz)
        except ValueError:
            continue
    return None


def _norm_msg(raw: dict[str, Any], *, default_sender: str, tz: ZoneInfo) -> dict[str, Any] | None:
    msg_type = int(raw.get("msg_type") or raw.get("type") or raw.get("localType") or 1)
    if msg_type in _SYSTEM_TYPES:
        return None
    content = str(raw.get("content") or raw.get("text") or "").strip()
    if not content:
        return None
    dt = _parse_ts(
        raw.get("create_time") or raw.get("timestamp") or raw.get("createTime") or raw.get("time"),
        tz,
    )
    if dt is None:
        return None
    if "is_send" in raw:
        is_send = bool(raw["is_send"])
    elif "isSend" in raw:
        is_send = bool(raw["isSend"])
    else:
        is_send = str(raw.get("sender") or raw.get("sender_name") or "").strip() in ("我", "self", "me")
    sender_name = "我" if is_send else (
        str(raw.get("sender_name") or raw.get("accountName") or raw.get("sender") or default_sender or "对方").strip()
    )
    return {
        "dt": dt,
        "is_send": is_send,
        "sender_name": sender_name[:40] or "对方",
        "msg_type": msg_type,
        "content": content,
        "server_id": str(raw.get("server_id") or raw.get("serverId") or raw.get("id") or ""),
    }


def _parse_single_json(path: Path, data: Any, tz: ZoneInfo) -> dict[str, Any] | None:
    if isinstance(data, list):
        stem = path.parent.name if path.stem == "chat" and path.parent.name else path.stem
        tid = f"raw:{hashlib.sha1(stem.encode('utf-8')).hexdigest()[:12]}"
        return {
            "talker_id": tid,
            "chat_type": "group" if "群" in stem else "dm",
            "display_name": stem,
            "remark": "",
            "messages": data,
        }
    if not isinstance(data, dict):
        return None
    msgs = data.get("messages")
    if not isinstance(msgs, list):
        return None
    meta = data.get("meta") if isinstance(data.get("meta"), dict) else data.get("session")
    meta = meta if isinstance(meta, dict) else {}
    tid = str(data.get("talker_id") or meta.get("talker_id") or meta.get("wxid") or meta.get("id") or "").strip()
    disp = str(data.get("display_name") or meta.get("display_name") or meta.get("name") or meta.get("nickname") or tid or path.stem).strip()
    if not tid:
        tid = f"chat:{hashlib.sha1(disp.encode('utf-8')).hexdigest()[:12]}"
    ctype = str(data.get("chat_type") or meta.get("type") or "").strip().lower()
    if ctype not in ("dm", "group"):
        ctype = "group" if tid.endswith("@chatroom") or ctype in ("chatroom", "群聊") else "dm"
    remark = str(data.get("remark") or meta.get("remark") or "").strip()
    return {"talker_id": tid, "chat_type": ctype, "display_name": disp, "remark": remark, "messages": msgs}


def parse_export_path(path: Path, *, tz_name: str = "Asia/Tokyo") -> list[dict[str, Any]]:
    """读取单个 JSON 文件或目录（支持 export_for_hakoniwa / wechat-export-macos / WeFlow/ChatLab）。"""
    tz = ZoneInfo(tz_name)
    target = Path(path).expanduser()
    files = [target] if target.is_file() else sorted(target.rglob("*.json")) if target.is_dir() else []
    by_talker: dict[str, dict[str, Any]] = {}
    for fp in files:
        if fp.name.startswith((".", "all_keys")):
            continue
        try:
            raw = json.loads(fp.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, json.JSONDecodeError):
            continue
        parsed = _parse_single_json(fp, raw, tz)
        if not parsed:
            continue
        tid = parsed["talker_id"]
        entry = by_talker.setdefault(tid, {
            "talker_id": tid,
            "chat_type": parsed["chat_type"],
            "display_name": parsed["display_name"],
            "remark": parsed["remark"],
            "messages": [],
        })
        if parsed["remark"] and not entry["remark"]:
            entry["remark"] = parsed["remark"]
        entry["messages"].extend(parsed["messages"])
    return list(by_talker.values())


def _is_meaningful_block(lines: list[str]) -> bool:
    for ln in lines:
        _, _, body = ln.partition("：")
        if body and not _PLACEHOLDER_ONLY_RE.match(body.strip()):
            return True
    return False


def chunk_messages(
    talker_id: str,
    messages: list[dict[str, Any]],
    *,
    default_sender: str = "对方",
    tz_name: str = "Asia/Tokyo",
    gap_minutes: int = DEFAULT_GAP_MINUTES,
    max_chars: int = DEFAULT_MAX_CHARS,
) -> list[dict[str, Any]]:
    """把碎消息按会话间隔与字数上限聚合成对话块。"""
    tz = ZoneInfo(tz_name)
    normed = [m for r in messages if isinstance(r, dict) and (m := _norm_msg(r, default_sender=default_sender, tz=tz)) is not None]
    normed.sort(key=lambda m: (m["dt"], m["server_id"]))
    if not normed:
        return []

    gap_sec = max(60, int(gap_minutes) * 60)
    chunks: list[list[dict[str, Any]]] = []
    cur: list[dict[str, Any]] = []
    cur_chars = 0
    for m in normed:
        line_len = len(m["content"]) + len(m["sender_name"]) + 10
        need_split = bool(cur) and (
            (m["dt"] - cur[-1]["dt"]).total_seconds() > gap_sec or (cur_chars + line_len) > max_chars
        )
        if need_split:
            chunks.append(cur)
            cur = []
            cur_chars = 0
        cur.append(m)
        cur_chars += line_len
    if cur:
        chunks.append(cur)

    out: list[dict[str, Any]] = []
    seen_starts: dict[int, int] = {}
    for grp in chunks:
        lines = [f"[{m['dt'].strftime('%H:%M')}] {m['sender_name']}：{m['content']}" for m in grp]
        if not _is_meaningful_block(lines):
            continue
        transcript = "\n".join(lines)
        sha = hashlib.sha256(transcript.encode("utf-8")).hexdigest()
        started_at = grp[0]["dt"]
        ended_at = grp[-1]["dt"]
        ts = int(started_at.timestamp())
        sub = seen_starts.get(ts, 0)
        seen_starts[ts] = sub + 1
        skey = f"{talker_id}:{ts}" if sub == 0 else f"{talker_id}:{ts}:{sub}"
        speakers = list(dict.fromkeys(m["sender_name"] for m in grp))
        out.append({
            "session_key": skey,
            "talker_id": talker_id,
            "on_date": started_at.date(),
            "started_at": started_at,
            "ended_at": ended_at,
            "msg_count": len(grp),
            "my_msg_count": sum(1 for m in grp if m["is_send"]),
            "speakers": speakers,
            "transcript": transcript,
            "content_sha256": sha,
        })
    return out


def _session_index_blob(disp: str, remark: str, speakers_json: str, transcript: str) -> str:
    return f"{disp}\n{remark}\n{speakers_json}\n{transcript}"


async def _index_chat_sessions_for_talker(
    conn: asyncpg.Connection,
    sealer: Sealer,
    talker_id: str,
    disp: str,
    remark: str,
    *,
    skip_ids: set[int] | None = None,
) -> int:
    """当会话名或备注变更时，刷新该 talker_id 下已有对话块的盲索引。"""
    if not sealer.ready:
        return 0
    rows = await conn.fetch(
        "SELECT id, started_at, speakers, transcript FROM wechat_sessions WHERE talker_id=$1",
        talker_id,
    )
    count = 0
    for r in rows:
        sid = int(r["id"])
        if skip_ids and sid in skip_ids:
            continue
        try:
            sp_raw = sealer.open(r["speakers"]) if r["speakers"] else "[]"
            transcript = sealer.open(r["transcript"]) if r["transcript"] else ""
        except Exception:  # noqa: BLE001
            continue
        blob = _session_index_blob(disp, remark, sp_raw, transcript)
        await search_index.upsert_entity(
            conn, sealer, SEARCH_ENTITY_KIND, sid,
            plain_text="", sealed_text=blob, occurred_at=r["started_at"],
        )
        count += 1
    return count


async def import_chats(
    conn: asyncpg.Connection,
    sealer: Sealer,
    chats: list[dict[str, Any]],
    *,
    tz_name: str = "Asia/Tokyo",
    batch: str = "wechat",
    dry_run: bool = False,
) -> dict[str, Any]:
    """幂等导入白名单会话及对话块（仅返回脱敏计数，不打印明文）。"""
    added = updated = skipped = total_msgs = imported_chats = 0
    prepared: list[tuple[dict[str, Any], list[dict[str, Any]]]] = []
    for chat in chats:
        tid = str(chat.get("talker_id") or "").strip()
        if not tid:
            continue
        disp = str(chat.get("display_name") or tid).strip()
        blocks = chunk_messages(
            tid,
            chat.get("messages") or [],
            default_sender=disp,
            tz_name=tz_name,
        )
        if not blocks:
            continue
        imported_chats += 1
        total_msgs += sum(b["msg_count"] for b in blocks)
        prepared.append((chat, blocks))

    if dry_run:
        return {
            "ok": True,
            "dry_run": True,
            "chats": imported_chats,
            "sessions_added": sum(len(b) for _, b in prepared),
            "sessions_updated": 0,
            "sessions_skipped": 0,
            "messages": total_msgs,
        }

    async with conn.transaction():
        await search_index.mark_indexing_tx(conn, SEARCH_ENTITY_KIND)
        try:
            for chat, blocks in prepared:
                tid = str(chat["talker_id"]).strip()
                ctype = str(chat.get("chat_type") or "dm")
                disp = str(chat.get("display_name") or tid).strip()
                remark = str(chat.get("remark") or "").strip()
                prev_chat = await conn.fetchrow(
                    "SELECT display_name, remark FROM wechat_chats WHERE talker_id=$1",
                    tid,
                )
                prev_disp = prev_remark = None
                if prev_chat is not None:
                    try:
                        prev_disp = sealer.open(prev_chat["display_name"]) if prev_chat["display_name"] else tid
                        prev_remark = sealer.open(prev_chat["remark"]) if prev_chat["remark"] else ""
                    except Exception:  # noqa: BLE001
                        prev_disp, prev_remark = None, None
                eff_remark = remark if remark else (prev_remark or "")
                meta_changed = prev_chat is not None and (prev_disp != disp or prev_remark != eff_remark)

                await conn.execute(
                    """INSERT INTO wechat_chats(talker_id, chat_type, display_name, remark, import_batch)
                       VALUES ($1, $2, $3, $4, $5)
                       ON CONFLICT (talker_id) DO UPDATE
                       SET chat_type=EXCLUDED.chat_type,
                           display_name=EXCLUDED.display_name,
                           remark=CASE WHEN $6 <> '' THEN EXCLUDED.remark ELSE wechat_chats.remark END,
                           import_batch=EXCLUDED.import_batch,
                           updated_at=now()""",
                    tid,
                    ctype if ctype in ("dm", "group") else "dm",
                    sealer.seal(disp),
                    sealer.seal(remark) if remark else "",
                    batch,
                    remark,
                )
                keys = [b["session_key"] for b in blocks]
                existing = {
                    r["session_key"]: r["content_sha256"]
                    for r in await conn.fetch(
                        "SELECT session_key, content_sha256 FROM wechat_sessions WHERE session_key = ANY($1::text[])",
                        keys,
                    )
                }
                indexed_ids: set[int] = set()
                for b in blocks:
                    prev_sha = existing.get(b["session_key"])
                    if prev_sha == b["content_sha256"]:
                        skipped += 1
                        continue
                    sp_json = json.dumps(b["speakers"], ensure_ascii=False)
                    sid = await conn.fetchval(
                        """INSERT INTO wechat_sessions(
                               session_key, talker_id, on_date, started_at, ended_at,
                               msg_count, my_msg_count, speakers, transcript, content_sha256, import_batch
                           )
                           VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11)
                           ON CONFLICT (session_key) DO UPDATE
                           SET on_date=EXCLUDED.on_date, started_at=EXCLUDED.started_at, ended_at=EXCLUDED.ended_at,
                               msg_count=EXCLUDED.msg_count, my_msg_count=EXCLUDED.my_msg_count,
                               speakers=EXCLUDED.speakers, transcript=EXCLUDED.transcript,
                               content_sha256=EXCLUDED.content_sha256, import_batch=EXCLUDED.import_batch,
                               updated_at=now()
                           RETURNING id""",
                        b["session_key"], tid, b["on_date"], b["started_at"], b["ended_at"],
                        b["msg_count"], b["my_msg_count"],
                        sealer.seal(sp_json),
                        sealer.seal(b["transcript"]),
                        b["content_sha256"], batch,
                    )
                    if sid is not None and sealer.ready:
                        sid_int = int(sid)
                        indexed_ids.add(sid_int)
                        blob = _session_index_blob(disp, eff_remark, sp_json, b["transcript"])
                        await search_index.upsert_entity(
                            conn, sealer, SEARCH_ENTITY_KIND, sid_int,
                            plain_text="", sealed_text=blob, occurred_at=b["started_at"],
                        )
                    if prev_sha is None:
                        added += 1
                    else:
                        updated += 1
                if meta_changed:
                    await _index_chat_sessions_for_talker(conn, sealer, tid, disp, eff_remark, skip_ids=indexed_ids)
                await conn.execute(
                    """UPDATE wechat_chats c
                       SET message_count = COALESCE(s.mc, 0),
                           session_count = COALESCE(s.sc, 0),
                           first_at = s.fa,
                           last_at = s.la,
                           updated_at = now()
                       FROM (
                           SELECT COALESCE(SUM(msg_count), 0) AS mc, COUNT(*) AS sc,
                                  MIN(started_at) AS fa, MAX(ended_at) AS la
                           FROM wechat_sessions WHERE talker_id = $1
                       ) s
                       WHERE c.talker_id = $1""",
                    tid,
                )
        finally:
            await search_index.clear_indexing_tx(conn)

    return {
        "ok": True,
        "dry_run": False,
        "chats": imported_chats,
        "sessions_added": added,
        "sessions_updated": updated,
        "sessions_skipped": skipped,
        "messages": total_msgs,
    }


async def list_chats(conn: asyncpg.Connection, sealer: Sealer, *, limit: int = 100) -> list[dict[str, Any]]:
    """列出已归档微信会话元信息（不含聊天正文）。"""
    if not await conn.fetchval("SELECT to_regclass('public.wechat_chats') IS NOT NULL"):
        return []
    rows = await conn.fetch(
        """SELECT talker_id, chat_type, display_name, remark, message_count, session_count,
                  first_at, last_at, import_batch
           FROM wechat_chats
           ORDER BY last_at DESC NULLS LAST, updated_at DESC
           LIMIT $1""",
        max(1, min(int(limit), 500)),
    )
    out: list[dict[str, Any]] = []
    for r in rows:
        try:
            disp = sealer.open(r["display_name"]) if r["display_name"] else r["talker_id"]
            rem = sealer.open(r["remark"]) if r["remark"] else ""
        except Exception:  # noqa: BLE001
            disp, rem = r["talker_id"], ""
        out.append({
            "talker_id": r["talker_id"],
            "chat_type": r["chat_type"],
            "display_name": disp,
            "remark": rem,
            "message_count": int(r["message_count"] or 0),
            "session_count": int(r["session_count"] or 0),
            "first_at": r["first_at"].isoformat() if r["first_at"] else None,
            "last_at": r["last_at"].isoformat() if r["last_at"] else None,
            "import_batch": r["import_batch"],
        })
    return out


async def undo(conn: asyncpg.Connection, *, batch: str | None = None, talker_id: str | None = None) -> dict[str, Any]:
    """按 talker_id 或 import_batch 撤销归档，并清理无会话残留的 chat 与盲索引行。"""
    tid = (talker_id or "").strip()
    b = (batch or "").strip()
    if not tid and not b:
        raise ValueError("请指定 --talker 或 --batch")
    async with conn.transaction():
        await search_index.mark_indexing_tx(conn, SEARCH_ENTITY_KIND)
        try:
            if tid:
                del_rows = await conn.fetch(
                    "DELETE FROM wechat_sessions WHERE talker_id=$1 RETURNING id",
                    tid,
                )
                deleted_chats = await conn.fetchval(
                    "WITH d AS (DELETE FROM wechat_chats WHERE talker_id=$1 RETURNING 1) SELECT count(*) FROM d",
                    tid,
                )
            else:
                del_rows = await conn.fetch(
                    "DELETE FROM wechat_sessions WHERE import_batch=$1 RETURNING id",
                    b,
                )
                deleted_chats = await conn.fetchval(
                    """WITH d AS (
                           DELETE FROM wechat_chats c
                           WHERE (c.import_batch=$1 OR NOT EXISTS (SELECT 1 FROM wechat_sessions s WHERE s.talker_id=c.talker_id))
                           AND NOT EXISTS (SELECT 1 FROM wechat_sessions s WHERE s.talker_id=c.talker_id)
                           RETURNING 1
                       ) SELECT count(*) FROM d""",
                    b,
                )
            del_ids = [int(r["id"]) for r in del_rows]
            if del_ids:
                await conn.execute(
                    "DELETE FROM search_tokens_index WHERE entity_kind=$1 AND entity_id = ANY($2::bigint[])",
                    SEARCH_ENTITY_KIND, del_ids,
                )
        finally:
            await search_index.clear_indexing_tx(conn)
    return {"ok": True, "deleted_sessions": len(del_ids), "deleted_chats": int(deleted_chats or 0)}


async def rebuild_search_index(conn: asyncpg.Connection, sealer: Sealer, *, batch: int = 500) -> dict[str, Any]:
    """在单事务内原子重建全部 wechat_sessions 的零明文 GIN 盲索引（纯封存行，不落任何明文）。"""
    if not sealer.ready:
        return {"ok": False, "error": "sealer_not_ready", "indexed": 0}
    if not await conn.fetchval("SELECT to_regclass('public.wechat_sessions') IS NOT NULL"):
        return {"ok": True, "indexed": 0, "truncated": 0}

    total = truncated_cnt = 0
    last_id = 0
    batch_sz = max(50, min(int(batch or 500), 2000))
    async with conn.transaction():
        await conn.execute("LOCK TABLE wechat_sessions IN SHARE MODE")
        await conn.execute("DELETE FROM search_tokens_index WHERE entity_kind=$1", SEARCH_ENTITY_KIND)
        chat_meta: dict[str, tuple[str, str]] = {}
        for cr in await conn.fetch("SELECT talker_id, display_name, remark FROM wechat_chats"):
            try:
                disp = sealer.open(cr["display_name"]) if cr["display_name"] else cr["talker_id"]
                rem = sealer.open(cr["remark"]) if cr["remark"] else ""
            except Exception:  # noqa: BLE001
                disp, rem = cr["talker_id"], ""
            chat_meta[cr["talker_id"]] = (disp, rem)

        while True:
            rows = await conn.fetch(
                """SELECT id, talker_id, started_at, speakers, transcript
                   FROM wechat_sessions
                   WHERE id > $1
                   ORDER BY id ASC
                   LIMIT $2""",
                last_id, batch_sz,
            )
            if not rows:
                break
            recs: list[tuple[str, int, bool, datetime, list[str], bool]] = []
            for r in rows:
                sid = int(r["id"])
                last_id = sid
                disp, rem = chat_meta.get(r["talker_id"], (r["talker_id"], ""))
                try:
                    sp_raw = sealer.open(r["speakers"]) if r["speakers"] else "[]"
                    transcript = sealer.open(r["transcript"]) if r["transcript"] else ""
                except Exception:  # noqa: BLE001
                    continue
                blob = _session_index_blob(disp, rem, sp_raw, transcript)
                toks, is_trunc = search_index.build_tokens(sealer, SEARCH_ENTITY_KIND, blob)
                if is_trunc:
                    truncated_cnt += 1
                if toks or is_trunc:
                    recs.append((SEARCH_ENTITY_KIND, sid, True, r["started_at"], toks, is_trunc))
                total += 1
            if recs:
                await conn.executemany(
                    """INSERT INTO search_tokens_index(entity_kind, entity_id, is_sealed, occurred_at, tokens, truncated)
                       VALUES ($1, $2, $3, $4, $5::text[], $6)
                       ON CONFLICT (entity_kind, entity_id, is_sealed) DO UPDATE
                       SET occurred_at = EXCLUDED.occurred_at,
                           tokens = EXCLUDED.tokens,
                           truncated = EXCLUDED.truncated""",
                    recs,
                )
        await conn.execute(
            """INSERT INTO search_index_watermark(entity_kind, max_entity_id, row_count, rebuilt_at)
               VALUES ($1, $2, $3, now())
               ON CONFLICT (entity_kind) DO UPDATE
               SET max_entity_id = GREATEST(search_index_watermark.max_entity_id, EXCLUDED.max_entity_id),
                   row_count = EXCLUDED.row_count,
                   rebuilt_at = now()""",
            SEARCH_ENTITY_KIND, last_id, total,
        )
    return {"ok": True, "indexed": total, "truncated": truncated_cnt, "max_entity_id": last_id}


def _parse_day_arg(val: date | str | None) -> date | None:
    if val is None or val == "":
        return None
    if isinstance(val, date):
        return val
    return date.fromisoformat(str(val).strip()[:10])


def _query_parts(query: str) -> tuple[list[str], bool]:
    q = " ".join((query or "").split())
    require_all = "|" not in q
    raw_parts = [p.strip() for p in re.split(r"[\s,，、|+]+", q.lower()) if p.strip()]
    tokens = [p for p in raw_parts if len(p) >= 2] or raw_parts
    return tokens, require_all


def _match_blob(blob: str, q_lower: str, tokens: list[str], require_all: bool) -> bool:
    low = blob.lower()
    if q_lower and q_lower in low:
        return True
    if not tokens:
        return False
    return all(t in low for t in tokens) if require_all else any(t in low for t in tokens)


def _locate_window(transcript: str, q_lower: str, tokens: list[str]) -> tuple[int, int]:
    tlow = transcript.lower()
    pos = tlow.find(q_lower) if q_lower else -1
    if pos < 0:
        hits = [tlow.find(t) for t in tokens if t in tlow]
        pos = min(hits) if hits else -1
    if pos < 0:
        return 0, min(len(transcript), EXCERPT_CHARS)
    start = max(0, pos - 100)
    end = min(len(transcript), start + EXCERPT_CHARS)
    if end - start < EXCERPT_CHARS and start > 0:
        start = max(0, end - EXCERPT_CHARS)
    return start, end


async def _prefilter_talkers(
    conn: asyncpg.Connection,
    sealer: Sealer,
    q_lower: str,
    tokens: list[str],
    require_all: bool,
) -> list[str]:
    """先扫全量会话元信息（通常仅几百行），找出名字或备注命中查询词的 talker_id（AND 与 OR 查询均生效）。"""
    del require_all
    if not tokens and not q_lower:
        return []
    chat_rows = await conn.fetch("SELECT talker_id, display_name, remark FROM wechat_chats")
    matched: list[str] = []
    for cr in chat_rows:
        try:
            disp = sealer.open(cr["display_name"]) if cr["display_name"] else cr["talker_id"]
            rem = sealer.open(cr["remark"]) if cr["remark"] else ""
        except Exception:  # noqa: BLE001
            continue
        meta = f"{disp} {rem}".lower()
        if (q_lower and q_lower in meta) or any(t in meta for t in tokens):
            matched.append(cr["talker_id"])
    return matched


def _scan_rows_to_hits(
    rows: list[asyncpg.Record],
    sealer: Sealer,
    q_lower: str,
    tokens: list[str],
    require_all: bool,
    lim: int,
    seen_ids: set[int],
) -> list[dict[str, Any]]:
    hits: list[dict[str, Any]] = []
    for r in rows:
        sid = int(r["id"])
        if sid in seen_ids:
            continue
        try:
            disp = sealer.open(r["display_name"]) if r["display_name"] else r["talker_id"]
            remark = sealer.open(r["remark"]) if r["remark"] else ""
            sp_raw = sealer.open(r["speakers"]) if r["speakers"] else "[]"
            transcript = sealer.open(r["transcript"]) if r["transcript"] else ""
        except Exception:  # noqa: BLE001
            continue
        blob = f"{disp}\n{remark}\n{sp_raw}\n{transcript}"
        if not _match_blob(blob, q_lower, tokens, require_all):
            continue
        start, end = _locate_window(transcript, q_lower, tokens)
        snippet = transcript[start:end].strip()
        if start > 0:
            snippet = "…" + snippet
        if end < len(transcript):
            snippet = snippet + "…"
        truncated = start > 0 or end < len(transcript)
        seen_ids.add(sid)
        hits.append(life_recall.hit(
            domain="wechat",
            ref=f"wechat_session:{sid}#seg=0",
            on_date=r["on_date"].isoformat() if r["on_date"] else None,
            excerpt=f"[微信·{disp}] {snippet}",
            trust="source_extracted",
            match="exact" if q_lower in transcript.lower() else "keyword",
            completeness="truncated" if truncated else "full",
            verify={
                "ok": True,
                "via": "wechat_sessions",
                "session_id": sid,
                "talker_id": r["talker_id"],
                "chat_name": disp,
                "chat_type": r["chat_type"],
                "start": start,
                "end": end,
                "transcript_chars": len(transcript),
            },
            extra={
                "kind": "wechat_session",
                "chat_name": disp,
                "chat_type": r["chat_type"],
                "msg_count": int(r["msg_count"] or 0),
                "started_at": r["started_at"].isoformat() if r["started_at"] else None,
                "ended_at": r["ended_at"].isoformat() if r["ended_at"] else None,
            },
        ))
        if len(hits) >= lim:
            break
    return hits


async def search_sessions(
    conn: asyncpg.Connection,
    sealer: Sealer,
    query: str,
    *,
    on: date | str | None = None,
    from_day: date | str | None = None,
    to_day: date | str | None = None,
    limit: int = 8,
    overview_allowed: bool = False,
) -> dict[str, Any]:
    """两段式检索微信封存对话块：先预筛联系人名/备注下的全历史，未凑满再扫全表。"""
    q = " ".join((query or "").split())
    if not q:
        return {"ok": False, "error": "query 为空", "hits": []}
    if not await conn.fetchval("SELECT to_regclass('public.wechat_sessions') IS NOT NULL"):
        return {"ok": True, "hits": [], "scanned": 0, "scan_truncated": False, "empty_corpus": True}

    lim = max(1, min(int(limit or 8), WECHAT_HIT_CAP))
    on_d = _parse_day_arg(on)
    from_d = _parse_day_arg(from_day)
    to_d = _parse_day_arg(to_day)

    if overview_allowed and q in _OVERVIEW_QUERIES:
        chats = await list_chats(conn, sealer, limit=lim)
        hits = [
            life_recall.hit(
                domain="wechat",
                ref=f"wechat_chat:{c['talker_id']}",
                on_date=c["last_at"][:10] if c.get("last_at") else None,
                excerpt=(
                    f"[微信·{c['display_name']}]（{c['chat_type']}，"
                    f"{c['session_count']}段/{c['message_count']}条，"
                    f"{(c.get('first_at') or '')[:10]}~{(c.get('last_at') or '')[:10]}）"
                ),
                trust="source_extracted",
                match="recent",
                completeness="full",
                verify={"ok": True, "via": "wechat_chats", "talker_id": c["talker_id"]},
                extra={"kind": "chat_overview", "chat_name": c["display_name"], "chat_type": c["chat_type"]},
            )
            for c in chats
        ]
        return {"ok": True, "hits": hits, "scanned": len(chats), "scan_truncated": False, "empty_corpus": not chats}

    tokens, require_all = _query_parts(q)
    q_lower = q.lower()
    seen_ids: set[int] = set()
    hits: list[dict[str, Any]] = []
    scanned = 0
    scan_truncated = False

    matched_tids = await _prefilter_talkers(conn, sealer, q_lower, tokens, require_all)
    if matched_tids:
        pre_rows = await conn.fetch(
            """SELECT s.id, s.talker_id, s.on_date, s.started_at, s.ended_at,
                      s.msg_count, s.speakers, s.transcript,
                      c.chat_type, c.display_name, c.remark
               FROM wechat_sessions s
               JOIN wechat_chats c ON c.talker_id = s.talker_id
               WHERE s.talker_id = ANY($1::text[])
                 AND ($2::date IS NULL OR s.on_date = $2)
                 AND ($3::date IS NULL OR s.on_date >= $3)
                 AND ($4::date IS NULL OR s.on_date <= $4)
               ORDER BY s.on_date DESC, s.started_at DESC, s.id DESC""",
            matched_tids, on_d, from_d, to_d,
        )
        scanned += len(pre_rows)
        hits.extend(_scan_rows_to_hits(pre_rows, sealer, q_lower, tokens, require_all, lim, seen_ids))

    used_blind_idx = False
    if len(hits) < lim:
        rows = None
        if sealer.ready and await search_index.is_kind_ready(conn, SEARCH_ENTITY_KIND, "wechat_sessions"):
            if require_all:
                idx_query = " ".join(tokens) if tokens else q
                q_toks = search_index.query_tokens(sealer, SEARCH_ENTITY_KIND, idx_query)
                if q_toks:
                    used_blind_idx = True
                    rows = await conn.fetch(
                        """SELECT s.id, s.talker_id, s.on_date, s.started_at, s.ended_at,
                                  s.msg_count, s.speakers, s.transcript,
                                  c.chat_type, c.display_name, c.remark
                           FROM search_tokens_index idx
                           JOIN wechat_sessions s ON s.id = idx.entity_id
                           JOIN wechat_chats c ON c.talker_id = s.talker_id
                           WHERE idx.entity_kind = $5
                             AND idx.is_sealed = TRUE
                             AND (idx.tokens @> $6::text[] OR idx.truncated = TRUE)
                             AND ($1::date IS NULL OR s.on_date = $1)
                             AND ($2::date IS NULL OR s.on_date >= $2)
                             AND ($3::date IS NULL OR s.on_date <= $3)
                           ORDER BY s.on_date DESC, s.started_at DESC, s.id DESC
                           LIMIT $4""",
                        on_d, from_d, to_d, WECHAT_SCAN_CAP, SEARCH_ENTITY_KIND, q_toks,
                    )
            elif tokens:
                branch_toks = [search_index.query_tokens(sealer, SEARCH_ENTITY_KIND, t) for t in tokens]
                if all(bt for bt in branch_toks):
                    or_heads = list(dict.fromkeys(bt[0] for bt in branch_toks))
                    used_blind_idx = True
                    rows = await conn.fetch(
                        """SELECT s.id, s.talker_id, s.on_date, s.started_at, s.ended_at,
                                  s.msg_count, s.speakers, s.transcript,
                                  c.chat_type, c.display_name, c.remark
                           FROM search_tokens_index idx
                           JOIN wechat_sessions s ON s.id = idx.entity_id
                           JOIN wechat_chats c ON c.talker_id = s.talker_id
                           WHERE idx.entity_kind = $5
                             AND idx.is_sealed = TRUE
                             AND (idx.tokens && $6::text[] OR idx.truncated = TRUE)
                             AND ($1::date IS NULL OR s.on_date = $1)
                             AND ($2::date IS NULL OR s.on_date >= $2)
                             AND ($3::date IS NULL OR s.on_date <= $3)
                           ORDER BY s.on_date DESC, s.started_at DESC, s.id DESC
                           LIMIT $4""",
                        on_d, from_d, to_d, WECHAT_SCAN_CAP, SEARCH_ENTITY_KIND, or_heads,
                    )
        if rows is None:
            rows = await conn.fetch(
                """SELECT s.id, s.talker_id, s.on_date, s.started_at, s.ended_at,
                          s.msg_count, s.speakers, s.transcript,
                          c.chat_type, c.display_name, c.remark
                   FROM wechat_sessions s
                   JOIN wechat_chats c ON c.talker_id = s.talker_id
                   WHERE ($1::date IS NULL OR s.on_date = $1)
                     AND ($2::date IS NULL OR s.on_date >= $2)
                     AND ($3::date IS NULL OR s.on_date <= $3)
                   ORDER BY s.on_date DESC, s.started_at DESC, s.id DESC
                   LIMIT $4""",
                on_d, from_d, to_d, WECHAT_SCAN_CAP,
            )
        scanned += len(rows)
        scan_truncated = len(rows) >= WECHAT_SCAN_CAP
        hits.extend(_scan_rows_to_hits(rows, sealer, q_lower, tokens, require_all, lim - len(hits), seen_ids))

    empty_corpus = (scanned == 0)
    if empty_corpus and used_blind_idx:
        empty_corpus = not bool(await conn.fetchval("SELECT 1 FROM wechat_sessions LIMIT 1"))

    return {
        "ok": True,
        "hits": hits[:lim],
        "scanned": scanned,
        "scan_truncated": scan_truncated,
        "search_indexed": used_blind_idx,
        "empty_corpus": empty_corpus,
    }


async def get_session_segment(
    conn: asyncpg.Connection,
    sealer: Sealer,
    *,
    session_id: int,
    start: int = 0,
    end: int | None = None,
    max_chars: int = FULL_TEXT_CAP,
) -> dict[str, Any]:
    """按偏移读取单段封存微信对话原文（供虹夏核验/分析）。"""
    if not await conn.fetchval("SELECT to_regclass('public.wechat_sessions') IS NOT NULL"):
        return {"ok": False, "error": "missing_source", "completeness": "missing_source"}
    r = await conn.fetchrow(
        """SELECT s.id, s.talker_id, s.on_date, s.started_at, s.ended_at, s.transcript,
                  c.chat_type, c.display_name
           FROM wechat_sessions s
           JOIN wechat_chats c ON c.talker_id = s.talker_id
           WHERE s.id = $1""",
        int(session_id),
    )
    if r is None:
        return {"ok": False, "error": "missing_source", "completeness": "missing_source"}
    transcript = sealer.open(r["transcript"]) if r["transcript"] else ""
    disp = sealer.open(r["display_name"]) if r["display_name"] else r["talker_id"]
    cap = max(1, min(int(max_chars or FULL_TEXT_CAP), FULL_TEXT_CAP))
    s = max(0, int(start or 0))
    e = int(end) if end is not None else min(len(transcript), s + cap)
    e = max(s, min(len(transcript), e, s + cap))
    sid = int(r["id"])
    return {
        "ok": True,
        "ref": f"wechat_session:{sid}",
        "session_id": sid,
        "talker_id": r["talker_id"],
        "chat_name": disp,
        "chat_type": r["chat_type"],
        "on_date": r["on_date"].isoformat() if r["on_date"] else None,
        "started_at": r["started_at"].isoformat() if r["started_at"] else None,
        "ended_at": r["ended_at"].isoformat() if r["ended_at"] else None,
        "start": s,
        "end": e,
        "total_chars": len(transcript),
        "truncated": s > 0 or e < len(transcript),
        "text": transcript[s:e],
        "trust": "source_extracted",
    }


async def cli_import(conn: asyncpg.Connection, sealer: Sealer, path: str, *, batch: str = "wechat", dry_run: bool = False, tz: str = "Asia/Tokyo") -> dict[str, Any]:
    chats = parse_export_path(Path(path), tz_name=tz)
    return await import_chats(conn, sealer, chats, tz_name=tz, batch=batch, dry_run=dry_run)


async def cli_list(conn: asyncpg.Connection, sealer: Sealer, *, limit: int = 100) -> dict[str, Any]:
    rows = await list_chats(conn, sealer, limit=limit)
    return {"ok": True, "count": len(rows), "chats": rows}


async def cli_undo(conn: asyncpg.Connection, *, batch: str | None = None, talker_id: str | None = None) -> dict[str, Any]:
    return await undo(conn, batch=batch, talker_id=talker_id)


async def cli_reindex(conn: asyncpg.Connection, sealer: Sealer, *, batch: int = 500) -> dict[str, Any]:
    return await rebuild_search_index(conn, sealer, batch=batch)


async def get_status(conn: asyncpg.Connection) -> dict[str, Any]:
    """返回脱敏的微信归档总览与最近同步状态（不含任何正文或联系人名）。"""
    if not await conn.fetchval("SELECT to_regclass('public.wechat_chats') IS NOT NULL"):
        return {"ok": True, "chats": 0, "sessions": 0, "messages": 0, "first_at": None, "last_at": None, "last_sync": None, "search_indexed": False}
    row = await conn.fetchrow(
        """SELECT count(*) AS chats, COALESCE(sum(session_count), 0) AS sessions,
                  COALESCE(sum(message_count), 0) AS messages,
                  min(first_at) AS first_at, max(last_at) AS last_at
           FROM wechat_chats"""
    )
    raw_sync = await conn.fetchval("SELECT value FROM settings WHERE key=$1", SYNC_LAST_KEY)
    last_sync = None
    if raw_sync:
        try:
            last_sync = json.loads(raw_sync)
        except json.JSONDecodeError:
            last_sync = {"parse_error": True}
    search_indexed = await search_index.is_kind_ready(conn, SEARCH_ENTITY_KIND, "wechat_sessions")
    return {
        "ok": True,
        "chats": int(row["chats"] or 0) if row else 0,
        "sessions": int(row["sessions"] or 0) if row else 0,
        "messages": int(row["messages"] or 0) if row else 0,
        "first_at": row["first_at"].isoformat() if row and row["first_at"] else None,
        "last_at": row["last_at"].isoformat() if row and row["last_at"] else None,
        "last_sync": last_sync,
        "search_indexed": search_indexed,
    }


# 和某个人「有来有往」的那天：私聊里同一天双方都说过话（群里有人说话不等于和这个人联系过）。
# 按天算、不按对话块算：他早上说一句、对方过两小时才回，会被切成两块，但那天是有来有往的。
# 人物汇总的「最近联系」和人物档案都从这里取，不另写一套。
TWO_WAY_BY_PERSON_SQL = """SELECT person_id, max(on_date) AS last FROM (
        SELECT c.person_id, s.on_date
        FROM wechat_chats c JOIN wechat_sessions s ON s.talker_id = c.talker_id
        WHERE c.person_id IS NOT NULL AND c.chat_type = 'dm'
        GROUP BY c.person_id, s.on_date
        HAVING sum(s.my_msg_count) > 0 AND sum(s.msg_count - s.my_msg_count) > 0
    ) two_way_days GROUP BY person_id"""


async def link_people(conn: asyncpg.Connection, links: dict[str, Any]) -> dict[str, Any]:
    """把微信会话挂到人物上（talker_id → 人物编号，None 是解除）。会话或人物不存在的那几条不动，列在 missing 里。"""
    linked = unlinked = 0
    missing: list[str] = []
    async with conn.transaction():
        for talker_id, person_id in links.items():
            tid = str(talker_id or "").strip()
            pid = int(person_id) if person_id is not None else None
            if pid is not None and not await conn.fetchval("SELECT 1 FROM people WHERE id=$1", pid):
                missing.append(tid)
                continue
            done = await conn.fetchval(
                "UPDATE wechat_chats SET person_id=$2, updated_at=now() WHERE talker_id=$1 RETURNING talker_id", tid, pid)
            if not done:
                missing.append(tid)
            elif pid is None:
                unlinked += 1
            else:
                linked += 1
    return {"ok": True, "linked": linked, "unlinked": unlinked, "missing": missing}


async def person_wechat(conn: asyncpg.Connection, person_id: int) -> dict[str, Any] | None:
    """一个人名下微信会话的统计和最近几段对话的编号（不含正文；要读原文用回忆检索传 wechat_session_id）。"""
    if not await conn.fetchval("SELECT to_regclass('public.wechat_chats') IS NOT NULL"):
        return None
    chats = await conn.fetch(
        "SELECT talker_id, chat_type, message_count, session_count, first_at, last_at FROM wechat_chats WHERE person_id=$1", person_id)
    if not chats:
        return None
    tids = [c["talker_id"] for c in chats]
    last_two_way = await conn.fetchval(f"SELECT last FROM ({TWO_WAY_BY_PERSON_SQL}) t WHERE person_id=$1", person_id)
    recent = await conn.fetch(
        """SELECT id, on_date, msg_count, my_msg_count FROM wechat_sessions
           WHERE talker_id = ANY($1::text[]) ORDER BY started_at DESC LIMIT 8""", tids)
    firsts = [c["first_at"] for c in chats if c["first_at"]]
    lasts = [c["last_at"] for c in chats if c["last_at"]]
    return {
        "chats": len(chats),
        "messages": sum(int(c["message_count"] or 0) for c in chats),
        "sessions": sum(int(c["session_count"] or 0) for c in chats),
        "first_at": min(firsts).isoformat() if firsts else None,
        "last_at": max(lasts).isoformat() if lasts else None,
        "last_two_way": last_two_way.isoformat() if last_two_way else None,
        "recent_sessions": [
            {"wechat_session_id": r["id"], "on_date": r["on_date"].isoformat(), "msg_count": r["msg_count"], "my_msg_count": r["my_msg_count"]}
            for r in recent
        ],
    }


def _safe_sync_record(out: dict[str, Any], sync_meta: Any, tz_name: str) -> dict[str, Any]:
    from . import clock
    meta = sync_meta if isinstance(sync_meta, dict) else {}
    missing = [str(x)[:80] for x in (meta.get("missing_key_dbs") or [])[:20]]
    return {
        "at": clock.now(tz_name).isoformat(timespec="seconds"),
        "mode": str(meta.get("mode") or "import")[:24],
        "chats": int(out.get("chats") or 0),
        "sessions_added": int(out.get("sessions_added") or 0),
        "sessions_updated": int(out.get("sessions_updated") or 0),
        "sessions_skipped": int(out.get("sessions_skipped") or 0),
        "messages": int(out.get("messages") or 0),
        "missing_key_dbs": missing,
        "error": str(meta.get("error") or "")[:120],
    }


def routes() -> list[Any]:
    """微信归档导入与状态路由（规范 7：只用 http_core.api，不写第二套鉴权）。"""
    from starlette.requests import Request
    from starlette.routing import Route
    from . import http_core

    async def api_wechat_import(request: Request, who: Any) -> Any:
        cl = request.headers.get("content-length")
        if cl and cl.isdigit() and int(cl) > MAX_IMPORT_BYTES:
            return http_core._json(413, {"error": "payload_too_large", "detail": "单批体积超过 10MB 上限"})
        raw = await request.body()
        if len(raw) > MAX_IMPORT_BYTES:
            return http_core._json(413, {"error": "payload_too_large", "detail": "单批体积超过 10MB 上限"})
        body = await http_core._body(request)
        chats = body.get("chats")
        if not isinstance(chats, list):
            raise ValueError("chats 必须是数组")
        batch = str(body.get("batch") or "wechat").strip()[:64] or "wechat"
        tz_name = str(body.get("tz") or http_core.state.settings.timezone).strip() or "Asia/Tokyo"
        ZoneInfo(tz_name)
        dry_run = bool(body.get("dry_run", False))
        async with http_core.state.pool.acquire() as conn:
            out = await import_chats(conn, http_core.state.sealer, chats, tz_name=tz_name, batch=batch, dry_run=dry_run)
            if not dry_run:
                rec = _safe_sync_record(out, body.get("sync_meta"), tz_name)
                await conn.execute(
                    """INSERT INTO settings(key, value, updated_by) VALUES ($1, $2, $3)
                       ON CONFLICT (key) DO UPDATE SET value=EXCLUDED.value, updated_by=EXCLUDED.updated_by, updated_at=now()""",
                    SYNC_LAST_KEY, json.dumps(rec, ensure_ascii=False, separators=(",", ":")), who.actor,
                )
        await http_core.audit(
            who, "wechat_import",
            {"batch": batch, "dry_run": dry_run, "input_chats": len(chats)},
            {"chats": out["chats"], "added": out["sessions_added"], "updated": out["sessions_updated"], "skipped": out["sessions_skipped"]},
        )
        return http_core._json(200, out)

    async def api_wechat_status(request: Request, who: Any) -> Any:
        async with http_core.state.pool.acquire() as conn:
            return http_core._json(200, await get_status(conn))

    async def api_wechat_link(request: Request, who: Any) -> Any:
        body = await http_core._body(request)
        links = body.get("links")
        if not isinstance(links, dict) or not links:
            raise ValueError("links 必须是 {talker_id: 人物编号} 的对象")
        async with http_core.state.pool.acquire() as conn:
            out = await link_people(conn, links)
        await http_core.audit(who, "wechat_link", {"input": len(links)}, {k: out[k] if k != "missing" else len(out[k]) for k in ("linked", "unlinked", "missing")})
        return http_core._json(200, out)

    async def api_wechat_reindex(request: Request, who: Any) -> Any:
        body = await http_core._body(request)
        batch_sz = int(body.get("batch") or 500)
        async with http_core.state.pool.acquire() as conn:
            out = await rebuild_search_index(conn, http_core.state.sealer, batch=batch_sz)
        await http_core.audit(
            who, "wechat_reindex",
            {"batch": batch_sz},
            {"ok": out.get("ok"), "indexed": out.get("indexed"), "truncated": out.get("truncated")},
        )
        return http_core._json(200, out)

    return [
        Route("/api/wechat/link", http_core.api("write", allow=lambda w: w.can("sealed"), allow_hint="需要 write 和 sealed 作用域")(api_wechat_link), methods=["POST"]),
        Route("/api/wechat/import", http_core.api("write", allow=lambda w: w.can("sealed"), allow_hint="需要 write 和 sealed 作用域")(api_wechat_import), methods=["POST"]),
        Route("/api/wechat/reindex", http_core.api("write", allow=lambda w: w.can("sealed"), allow_hint="需要 write 和 sealed 作用域")(api_wechat_reindex), methods=["POST"]),
        Route("/api/wechat/status", http_core.api("read", allow=lambda w: w.can("sealed"), allow_hint="需要 read 和 sealed 作用域")(api_wechat_status), methods=["GET"]),
    ]
