"""Owner-only, same-thread read projection for the Chat collaboration preview."""

from __future__ import annotations

import json
import re

from . import bg_control, bg_recall, blobstore, dispatch_delivery, http_core, persona_cards
from .chat_side_tasks import one_line
from .persona_runtime import PRIMARY_PERSONA_ID
from .seal import SealError

_EXPECTED = {
    "done": {"completed"},
    "cancelled": {"not_started", "partial", "started"},
    "error": {"unknown"},
}
_FILE_REF = re.compile(r"/api/(?:chat/files|nijika/artifacts)/([A-Za-z0-9_-]{1,100})")


def collect_parts(made, parts, at, mid, posted_files):
    """Reuse the original sidebar pass. Keep links scoped to their message, not a shared pool."""
    for p in parts:
        if p.get("type") == "page" and p.get("slug"):
            made.append({"kind": "page", "slug": p["slug"], "at": at})
        elif p.get("type") in ("file", "image") and p.get("file_id"):
            made.append({"kind": p["type"], "file_id": p["file_id"], "name": p.get("name") or "", "at": at})
            if posted_files is not None:
                posted_files.setdefault(mid, set()).add(p["file_id"])
        elif posted_files is not None and p.get("type") == "text" and "/api/" in str(p.get("text")):
            posted_files.setdefault(mid, set()).update(bg_recall._FILE.findall(str(p["text"])))


async def collect(conn, sealer, thread_id: int, made: list[dict], posted_files: dict[int, set[str]], blob_dir) -> list[dict]:
    rows = await conn.fetch(
        """SELECT i.id, i.content, i.bridge_status, i.replied_at, i.payload #> '{control,receipt}' AS receipt,
                  r.request_context, l.message_id
           FROM nijika_inbox i
           JOIN butler_runs r ON r.id=i.origin_run_id AND r.trigger='owner' AND r.persona_id=$1
           LEFT JOIN chat_messages u ON u.id=i.origin_message_id AND u.thread_id=$3 AND u.id=r.origin_message_id
                 AND u.role='user' AND u.author='' AND u.status='done'
           LEFT JOIN her_reach_log l ON l.held='' AND l.delivery_key<>'' AND l.delivery_key=i.delivery_key
                 AND l.delivery_key=i.payload #>> '{context,delivery_key}' AND u.id IS NOT NULL
           WHERE i.sender='subconscious' AND i.job='subconscious' AND i.task_kind='agent_note' AND i.run_id IS NULL
             AND i.persona_id=$1 AND i.payload #>> '{context,tell_thread}'=$2
             AND i.origin_thread_id=$3 AND coalesce(r.origin_thread_id,$3)=$3
             AND (r.origin_message_id IS NULL OR u.id IS NOT NULL)
             AND i.payload #>> '{context,user_origin}'='true'
             AND coalesce(i.payload #>> '{context,no_observe}','false')<>'true'
             AND coalesce(i.payload #>> '{context,wake,no_observe}','false')<>'true'
             AND i.bridge_status IN ('done','cancelled','error')
             AND i.payload #> '{control,receipt}' IS NOT NULL
             AND i.replied_at >= now() - interval '24 hours' AND i.replied_at <= now()
           ORDER BY i.replied_at DESC, i.id DESC LIMIT 8""", PRIMARY_PERSONA_ID, str(thread_id), thread_id
    )
    visible_files = {m["file_id"]: m for m in made if m.get("file_id")}
    result = []
    for row in rows:
        if not dispatch_delivery._observable(sealer, row):
            continue
        receipt = json.loads(row["receipt"]) if isinstance(row["receipt"], str) else row["receipt"]
        if not isinstance(receipt, dict) or receipt.get("bridge_status") != row["bridge_status"]:
            continue
        outcome = receipt.get("state")
        if not isinstance(outcome, str) or outcome not in _EXPECTED[row["bridge_status"]]:
            continue
        outcome = bg_control.interpret_receipt(receipt)["outcome"]
        title = "后台查办"
        try:
            prompt = sealer.open(row["content"]) if row["content"] else ""
            match = re.search(r"查清或办妥：\n(.+?)(?:\n\n|$)", prompt, re.S)
            if match:
                title = one_line(match.group(1))[:52] or title
        except (ValueError, SealError):
            pass
        files = []
        refs = receipt.get("artifact_refs")
        for ref in refs[:10] if isinstance(refs, list) else []:
            match = _FILE_REF.fullmatch(ref) if isinstance(ref, str) else None
            fid = match[1] if match else None
            known = visible_files.get(fid)
            # Stopped partial work can already have a standalone file card.
            published = fid in posted_files.get(row["message_id"], ())
            if (published or (known and outcome == "partial")) and not any(f["file_id"] == fid for f in files):
                files.append({"file_id": fid, "name": str((known or {}).get("name") or "")[:80]})
        card = {"id": f"receipt:{row['id']}", "outcome": outcome, "title": title,
                "updated_at": row["replied_at"].isoformat(timespec="seconds"), "files": files}
        if bg_control.stale_stop_notice(receipt):
            card["stale_stop_requested"] = True
        result.append(card)
    # Only the newly linked IDs need a metadata check. Do not load file contents on a poll.
    ids = {f["file_id"] for r in result for f in r["files"] if f["file_id"] not in visible_files}
    if not ids:
        return result
    available = [r["id"] for r in await blobstore.chat_file_candidates(conn, ids, blob_dir=blob_dir)]
    names = {}
    for record in await conn.fetch("SELECT id,name FROM chat_files WHERE id=ANY($1::text[])", available):
        try:
            names[record["id"]] = sealer.open(record["name"])[:80]
        except (ValueError, SealError):
            continue
    for r in result:
        r["files"] = [{"file_id": f["file_id"], "name": names.get(f["file_id"], f["name"])}
                      for f in r["files"] if f["file_id"] in names or f["file_id"] in visible_files]
    return result


async def _available_made(conn, made: list[dict], blob_dir) -> list[dict]:
    """Only offer existing originals. Polling must not read or decrypt attachment bodies."""
    ids = [m["file_id"] for m in made if m.get("file_id")]
    present = {row["id"] for row in await blobstore.chat_file_candidates(conn, ids, blob_dir=blob_dir)}
    return [m for m in made if not m.get("file_id") or m["file_id"] in present]


async def side_response(request, who, read_side):
    """GET /api/chat/side?thread=<id>&head=<msg_id> → 整页对话右边「她这边」那几样（见 her_side）。不带 thread 是新对话。"""
    st = http_core.state
    raw = request.query_params.get("thread") or ""
    if raw and not raw.isdigit():
        raise ValueError("thread 要是对话编号")
    raw_head = request.query_params.get("head") or ""
    if raw_head and not raw_head.isdigit():
        raise ValueError("head 要是消息编号")
    async with st.pool.acquire() as c:
        if not await persona_cards.can_read_thread(c, who, int(raw) if raw else None): return http_core._json(404, {"detail": "没有这段对话"})
        posted = {} if raw and request.query_params.get("collaboration") == "1" and persona_cards.owner_can_read(who) else None
        out = await read_side(c, st.sealer, int(raw) if raw else None, head_id=int(raw_head) if raw_head else None,
                              posted_files=posted)
        blob_dir = getattr(getattr(st, "settings", None), "blob_dir", None)
        out["made"] = await _available_made(c, out.get("made", []), blob_dir)
        if posted is not None and out.get("tasks_sampled_at"):
            out["collaboration_receipts"] = await collect(c, st.sealer, int(raw), out["made"], posted, blob_dir)
    return http_core._json(200, out)
