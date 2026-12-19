"""Read a commissioned task from its original conversation, independently of the recent panel."""
from __future__ import annotations

import json
import re
from typing import Any

from . import atelier, bg_control, blobstore, dispatch_delivery, persona_runtime, plain_chat, card_followup, workshop_relay
from .seal import SealError

_GOAL = re.compile(r"查清或办妥：\n(.+?)(?:\n\n|$)", re.S)
_FILE = re.compile(r"(?<![\w/.:])(?:/api/chat/files/|/api/nijika/artifacts/)([A-Za-z0-9_-]{1,100})(?![A-Za-z0-9_-])")
_ATELIER = re.compile(r"(?<![\w/.:])/api/atelier/images/([1-9][0-9]{0,17})/image(?:\?thumb=1)?(?![\w/])")
_MAX_CHOICES = 3
_SCAN_BUDGET = 1200  # Only linked commissions; explicit message lookup never scans this window.

# For an older queued task the inbox sometimes guessed the latest user message.
# The issuing run, or its one actual assistant→user edge, is the evidence instead.
_ORIGIN_LINK = """
    FROM nijika_inbox i JOIN butler_runs r ON r.id=i.origin_run_id
    JOIN chat_messages u ON u.id=coalesce(r.origin_message_id, (
        SELECT min(a.parent_id) FROM chat_messages a
        WHERE a.run_id=r.id AND a.role='assistant' AND a.speaker='nijika' AND a.thread_id=$1
        HAVING count(DISTINCT a.parent_id)=1))
        AND u.thread_id=$1 AND u.role='user'
    WHERE i.origin_thread_id=$1 AND coalesce(r.origin_thread_id,$1)=$1
      AND r.trigger='owner' AND r.persona_id='nijika'
      AND i.sender='subconscious' AND i.job='subconscious' AND i.task_kind='agent_note' AND i.run_id IS NULL
      AND i.persona_id='nijika' AND i.payload #>> '{context,user_origin}'='true'
      AND coalesce(i.payload #>> '{context,no_observe}','false')<>'true'
"""


async def owner_origin(conn, run_id: int) -> tuple[int, int] | None:
    row = await conn.fetchrow(
        """SELECT t.id AS thread_id, u.id AS message_id
           FROM butler_runs r
           JOIN chat_messages u ON u.id=r.origin_message_id AND u.role='user'
           JOIN chat_threads t ON t.id=u.thread_id AND t.id=r.origin_thread_id
           WHERE r.id=$1 AND r.status='running' AND r.trigger='owner'
             AND r.persona_id='nijika' AND NOT coalesce(r.cancel_requested,false)
             AND NOT EXISTS (SELECT 1 FROM persona_cards p WHERE p.thread_id=t.id)""", run_id)
    return (row["thread_id"], row["message_id"]) if row else None


async def lock_control_target(conn, sealer, thread_id: int, task_id: int) -> bool:
    """Recheck the exact read link after waiting for the worker, without opening its reply."""
    if not await conn.fetchval(
            """SELECT id FROM nijika_inbox WHERE id=$1 AND origin_thread_id=$2
               AND sender='subconscious' AND task_kind='agent_note' AND run_id IS NULL FOR UPDATE""",
            task_id, thread_id):
        return False
    # A competing withdrawal can already hold the issuing run while waiting for
    # this inbox row. Don't wait in reverse order or use a stale snapshot.
    row = await conn.fetchrow("SELECT r.request_context " + _ORIGIN_LINK +
                              " AND i.id=$2 FOR SHARE OF r,u SKIP LOCKED", thread_id, task_id)
    return bool(row and dispatch_delivery._observable(sealer, row))


def _open(sealer, value: str) -> str:
    try:
        return sealer.open(value) if value else ""
    except (SealError, ValueError):
        return ""


def _line(text: str, limit: int) -> str:
    return " ".join(text.split())[:limit]


def _has_local_bytes(row, storage: str, blob_dir) -> bool:
    try:
        return row["inline"] or bool(row["blob_key"] and blobstore.blob_path(
            row["blob_key"], storage, blob_dir=blob_dir).is_file())
    except (ValueError, OSError, blobstore.BlobError):
        return False


async def _verified_artifacts(conn, sealer, row, receipt: dict, blob_dir) -> tuple[list[dict], int, int, int | None]:
    key = persona_runtime.canonical_callback_key(row["delivery_key"])
    published = await conn.fetchrow(
        """SELECT m.id,m.parts FROM her_reach_log l JOIN chat_messages m ON m.id=l.message_id
           WHERE l.delivery_key=$1 AND l.held='' AND m.thread_id=$2 AND m.role='assistant' AND m.status='done'""",
        key, row["thread_id"]) if key else None
    try:
        parts = plain_chat._normalize_assistant_parts(plain_chat._parts(sealer, published["parts"])) if published else []
    except SealError:
        parts = []
    published_text = plain_chat._plain(parts)
    posted = set(_FILE.findall(published_text))
    image_ids = {int(i) for i in _ATELIER.findall(published_text)}
    posted.update(str(p["file_id"]) for p in parts if p.get("type") == "file" and p.get("file_id"))
    # An explicit follow-up, never a sidebar poll: verify only files posted in
    # this conversation. One file at a time; exceeding the budget isn't loss.
    available = []
    budget = plain_chat.MAX_MEDIA_UPLOAD
    candidates = await blobstore.chat_file_candidates(conn, posted, blob_dir=blob_dir)
    unverified = max(0, len(candidates) - plain_chat.MAX_FILES)
    for f in candidates[:plain_chat.MAX_FILES]:
        if f["size"] > budget:
            unverified += 1
            continue
        budget -= f["size"]
        try:
            name = await blobstore.verified_chat_file_name(conn, f, sealer=sealer, blob_dir=blob_dir)
            if name is not None:
                available.append({"name": _line(_open(sealer, name), 100) or "成果附件",
                                  "url": f"/api/chat/files/{f['id']}"})
        except blobstore.BlobError:
            continue
    # A private executor reference may have been intentionally withheld. It is not a broken delivery.
    unavailable = len(posted) - len(available) - unverified
    if image_ids:
        images = await conn.fetch(
            """SELECT id, blob_key, gallery_media_id, image IS NOT NULL AS inline,
                      coalesce(nullif(nbytes, 0), octet_length(image)) AS size
               FROM atelier_images WHERE id=ANY($1::bigint[]) AND role='result' ORDER BY id""", sorted(image_ids))
        unavailable += len(image_ids) - len(images)
        remaining = plain_chat.MAX_FILES - len(candidates)
        for f in images:
            if _has_local_bytes(f, "atelier_images", blob_dir):
                if remaining <= 0 or not f["size"] or f["size"] > budget:
                    unverified += 1
                    continue
                remaining -= 1
                budget -= f["size"]
                image = await conn.fetchrow(
                    """SELECT blob_key, CASE WHEN octet_length(image)=$3 THEN image END AS image, nbytes FROM atelier_images
                       WHERE id=$1 AND role='result' AND blob_key IS NOT DISTINCT FROM $2
                         AND coalesce(nullif(nbytes, 0), octet_length(image))=$3""",
                    f["id"], f["blob_key"], f["size"])
                try:
                    if image and await atelier.local_original(image, sealer=sealer, blob_dir=blob_dir):
                        available.append({"name": "画桌成图", "url": f"/api/atelier/images/{f['id']}/image"})
                        continue
                except blobstore.BlobError:
                    unavailable += 1
                    continue
            if f["gallery_media_id"]:
                # The ordinary image endpoint may fall back to external photo
                # storage. A progress lookup must neither fetch nor guess it.
                unverified += 1
            else:
                unavailable += 1
    return available, unavailable, unverified, published["id"] if published else None


async def _verified_files(conn, sealer, row, receipt: dict, blob_dir) -> tuple[list[dict], int, int | None]:
    files, missing, unverified, message = await _verified_artifacts(conn, sealer, row, receipt, blob_dir)
    return files, missing + unverified, message


def sanitize_summary(text: str) -> str:
    normalized = plain_chat._normalize_assistant_parts([{"type": "text", "text": text}])[0]["text"]
    return _ATELIER.sub("[成图]", bg_control._ARTIFACT_RE.sub("[附件]", normalized))


def _description(sealer, row) -> tuple[dict[str, Any], str]:
    original = plain_chat._plain(plain_chat._parts(sealer, row["parts"]))
    match = _GOAL.search(_open(sealer, row["content"]))
    title = _line(match[1], 100) if match else "后台查办"
    return {"title": title, "commission": _line(original, 130), "when": row["created_at"].isoformat(timespec="minutes"),
            "origin_message_id": row["origin_message_id"], "task_id": row["id"]}, original


def _recorded_change(sealer, row):
    """One short distinction, not an executor reply or proof of accepting an amendment."""
    if not row["previewable"] or not row["amends"]:
        return None
    if row["request_context"] and json.loads(sealer.open(row["request_context"])).get("sensitive"):
        return None  # The caller already checked _observable, including decryption and scope.
    if any(p.get("type") == "secret_sent" for p in plain_chat._parts(sealer, row["parts"])):
        return None
    amends = json.loads(row["amends"]) if isinstance(row["amends"], str) else row["amends"]
    last = amends[-1] if isinstance(amends, list) and amends else None
    if not isinstance(last, dict) or type(last.get("rev")) is not int or last["rev"] < 2 or str(last["rev"]) != row["goal_rev"]:
        return None
    note = last.get("note")
    return {"rev": last["rev"], "note": note} if _brief_note(note) else None


def _brief_note(note):
    # Do not display a clipped difference, a path, an attachment reference or an access token.
    if not isinstance(note, str) or not re.fullmatch(r"[\w ，。！？、,!.?《》「」“”\-]{1,90}", note):
        return False
    if re.search(r"密码|密钥|验证码|口令|token|password|secret|[a-z0-9_-]{20,}|\d{6,}", note, re.I):
        return False
    return True


def _explain_overlap(choices, by_id, term):
    """Literal hits in visible revisions only. Never rank or read a candidate by recency."""
    locations = []
    for choice in choices:
        latest = choice.get("latest_amend")
        if not latest:
            return
        raw = by_id[choice["task_id"]]["amends"]
        changes = json.loads(raw) if isinstance(raw, str) else raw
        if len(changes) != latest["rev"] - 1:
            return  # The retained tail cannot establish the complete distinction.
        hits = set()
        for rev, change in enumerate(changes, 2):
            if not isinstance(change, dict) or change.get("rev") != rev or not _brief_note(change.get("note")):
                return
            if term in change["note"].casefold():
                hits.add("latest" if rev == latest["rev"] else "earlier")
        if not hits:
            return
        locations.append(sorted(hits))
    if ["earlier"] in locations and any("latest" in hits for hits in locations):
        for choice, hits in zip(choices, locations):
            choice["amend_term_in"] = hits


async def find_candidates(conn, sealer, *, thread_id: int, current_message_id: int,
                          origin_message_id: int = 0, task_id: int = 0, query: str = "",
                          relayed: set[int] | None = None, question_item_id: int = 0) -> tuple[list[dict], bool]:
    terms = [] if origin_message_id or task_id else (query or "").strip().casefold()[:180].split()
    rows = await conn.fetch(
        """WITH RECURSIVE path AS (
                 SELECT id,parent_id FROM chat_messages WHERE id=$2 AND thread_id=$1
                 UNION ALL
                 SELECT m.id,m.parent_id FROM chat_messages m JOIN path p ON m.id=p.parent_id WHERE m.thread_id=$1
               )
           SELECT i.id,u.id AS origin_message_id,i.origin_thread_id AS thread_id,i.content,i.created_at,i.delivery_key,u.parts,r.request_context,
                  CASE WHEN jsonb_typeof(i.payload #> '{control,amends}')='array'
                       THEN i.payload #> '{control,amends}' END AS amends, i.payload #>> '{control,goal_rev}' AS goal_rev,
                  u.status='done' AND u.author='' AND r.origin_message_id=u.id AND r.origin_thread_id=$1
                  AND i.origin_message_id=u.id AND i.payload #>> '{context,wake,trusted_input}'='true'
                  AND i.payload #>> '{context,wake,no_observe}' IS DISTINCT FROM 'true'
                  AND i.payload #>> '{context,sensitive}' IS DISTINCT FROM 'true'
                  AND i.payload #>> '{context,scope}' IS DISTINCT FROM 'work'
                  AND i.payload #>> '{context,agent_chat}' IS DISTINCT FROM 'true'
                  AND i.payload #> '{control,amends}' IS NOT NULL
                  AND EXISTS (SELECT 1 """ + workshop_relay.OWNER_DISPATCH_SQL + """
                      AND o.run_id=i.origin_run_id AND o.origin_message_id=i.origin_message_id
                      AND o.payload #>> '{context,sensitive}' IS DISTINCT FROM 'true'
                      AND o.payload #>> '{context,scope}' IS DISTINCT FROM 'work'
                      AND o.payload #>> '{context,agent_chat}' IS DISTINCT FROM 'true') AS previewable
           """ + _ORIGIN_LINK + """
             AND u.id<>$2
             AND ($3::bigint=0 OR u.id=$3)
             AND ($4::bigint=0 OR i.id=$4)
             AND i.id <> ALL($6::bigint[])
             AND ($3<>0 OR $4<>0 OR u.id IN (SELECT id FROM path))
             AND ($7::bigint=0 OR EXISTS (
                 SELECT 1 FROM butler_chat_items link JOIN chat_messages a ON a.run_id=link.run_id
                 WHERE link.run_id=r.id AND link.item_id=$7 AND a.parent_id=u.id
                   AND a.thread_id=$1 AND a.id IN (SELECT id FROM path)
                   AND a.role='assistant' AND a.speaker='nijika' AND a.status='done'))
           ORDER BY u.id DESC,i.id DESC LIMIT $5""",
        thread_id, current_message_id, origin_message_id, task_id, (_SCAN_BUDGET if terms else _MAX_CHOICES) + 1,
        list(relayed or ()), question_item_id)
    questions = {}
    if (terms or question_item_id) and rows:
        questions = await card_followup._read(
            conn, sealer, [r["id"] for r in rows[:_SCAN_BUDGET]], thread_id, by_task=True)
        if questions is None:
            return [], True
    choices: list[dict] = []
    for row in rows[:_SCAN_BUDGET]:
        if not dispatch_delivery._observable(sealer, row):
            continue
        # Scope is a selector only. Reuse the verified owner answer → job
        # link, never the visible title or the last message in the chat.
        question = questions.get(row["id"])
        if question and question["origin_message_id"] != row["origin_message_id"]:
            question = None
        if question_item_id and (not question or question["item_id"] != question_item_id):
            continue
        desc, original = _description(sealer, row)
        if question_item_id:
            desc["question_item_id"] = question_item_id
        if terms:
            amends = json.loads(row["amends"]) if isinstance(row["amends"], str) else row["amends"]
            revised = "\n".join(str(a.get("note", "")) for a in (amends or []) if isinstance(a, dict))
            text = f"{desc['title']}\n{original}\n{revised}".casefold()
            if not all(t in text for t in terms):
                if not question:
                    continue
                title = _open(sealer, question["question_title"]).casefold()
                if not all(t in text or t in title for t in terms):
                    continue
                desc["question_item_id"] = question["item_id"]
        choices.append({"source": "background", **desc})
        if len(choices) > _MAX_CHOICES:
            break
    if len(choices) > 1:
        # Keep single-task reads on the existing fresh, rechecked status path.
        by_id = {row["id"]: row for row in rows}
        for choice in choices[:_MAX_CHOICES]:
            if change := _recorded_change(sealer, by_id[choice["task_id"]]):
                choice["latest_amend"] = change
        if len(terms) == 1 and len(choices) <= _MAX_CHOICES and len(rows) <= _SCAN_BUDGET:
            _explain_overlap(choices, by_id, terms[0])
    return choices, len(rows) > _SCAN_BUDGET or (not terms and len(rows) > _MAX_CHOICES and len(choices) <= 1)


def disambiguate(choices: list[dict], incomplete: bool) -> dict | None:
    if len(choices) > 1:
        visible = choices[:_MAX_CHOICES]
        guidance = "用不同的原委托、来源或时间问一句，不要自行挑一件，不要让用户找任务号。"
        if not incomplete and len(choices) == len(visible) and all(c.get("amend_term_in") for c in visible):
            guidance = ("同一词出现在不同轮改口中。earlier 是较早记录，latest 是最近记录；仅是字面命中，不代表已采纳。"
                        "若上轮问题和回答已明确区分，用该候选的 task_id 和 origin_message_id 一起复查并核对改口，无需再问。"
                        "否则用最近改口说明差别，只问指此前提过又改了的那件，还是最近提过的那件。不要按新旧猜选、不索要编号、不重派。")
        elif any(c.get("latest_amend") for c in visible):
            guidance = ("用原委托、最近记录的改口、来源或时间中能区分的一点问一句。改口不代表已采纳。"
                        "按预期的区别复查，不自行挑选、不索要编号、不重派。")
        return {"ok": True, "match": "ambiguous", "choices": visible,
                "more": incomplete or len(choices) > _MAX_CHOICES, "guidance": guidance}
    if incomplete:
        return {"ok": True, "match": "incomplete", "guidance": "历史范围尚未核全，不能把一个命中当唯一；请用明确原消息定位。"}
    if not choices:
        return {"ok": True, "match": "not_found", "guidance": "这次查询未核实到关联委托，不代表用户没提过或已放弃。结合原话和可见回复说明已知阻塞，不能据此说已接手或已完成；不要重派。"}
    return None


async def read_candidate(conn, sealer, candidate: dict, *, thread_id: int, blob_dir=None) -> dict[str, Any]:
    async def visible():
        row = await conn.fetchrow(
            """SELECT i.id,i.origin_thread_id AS thread_id,i.origin_run_id,i.delivery_key,r.request_context,
                      i.bridge_status,i.payload #>> '{control,goal_rev}' AS rev,
                      i.payload #>> '{control,cancel_requested}' AS stopped """ + _ORIGIN_LINK +
            " AND i.id=$2 AND u.id=$3", thread_id, candidate["task_id"], candidate["origin_message_id"])
        return row if row and dispatch_delivery._observable(sealer, row) else None

    row = await visible()
    if row is None:
        return {"ok": True, "match": "not_found", "guidance": "原关联已无法核实；不要重派。"}
    # An amendment, stop or final delivery may commit while checking a posted file.
    # Never block the owner on blob I/O. Re-read this one task at most once.
    for _ in range(2):
        out = await bg_control.status(conn, sealer, row["id"])
        if not out["ok"]:
            return out
        receipt = out.get("receipt") or {}
        artifacts, unavailable, unverified, message_id = await _verified_artifacts(conn, sealer, row, receipt, blob_dir)
        latest = await visible()
        if latest is None or latest["origin_run_id"] != row["origin_run_id"] or latest["delivery_key"] != row["delivery_key"]:
            return {"ok": True, "match": "not_found", "guidance": "原关联已无法核实；不要重派。"}
        if latest == row:
            break
        row = latest
    else:
        return {"ok": True, "match": "incomplete", "guidance": "查办状态仍在变化，请稍后核对原委托；不要重派。"}
    if candidate.get("question_item_id"):
        linked = await card_followup._read(conn, sealer, [row["id"]], thread_id, by_task=True)
        question = linked and linked.get(row["id"])
        if not question or (question["item_id"], question["origin_message_id"]) != (
                candidate["question_item_id"], candidate["origin_message_id"]):
            return {"ok": True, "match": "not_found", "guidance": "原卡片关联已无法核实；不要重派。"}
    # Report accessible links only from the original chat's genuine delivery. Do not
    # give the model obsolete links, local paths or unpublished references in a summary.
    safe_summary = sanitize_summary(out.pop("kept_summary", ""))
    receipt.pop("artifact_refs", None)
    out.pop("summary_note", None)
    out.update(match="unique", source="background", thread_id=thread_id, origin=candidate, delivery_message_id=message_id,
               summary=safe_summary, artifacts=artifacts, unavailable_artifacts=unavailable, unverified_artifacts=unverified,
               guidance="只读进展。先说后来有什么变化，再给还能打开的成果和未解决事项。执行结束不等于目标达成；不重派、不修改。")
    return out


async def read(conn, sealer, *, thread_id: int, current_message_id: int, origin_message_id: int = 0,
               task_id: int = 0, query: str = "", blob_dir=None) -> dict[str, Any]:
    choices, incomplete = await find_candidates(
        conn, sealer, thread_id=thread_id, current_message_id=current_message_id,
        origin_message_id=origin_message_id, task_id=task_id, query=query)
    if reply := disambiguate(choices, incomplete):
        return reply
    return await read_candidate(conn, sealer, choices[0], thread_id=thread_id, blob_dir=blob_dir)
