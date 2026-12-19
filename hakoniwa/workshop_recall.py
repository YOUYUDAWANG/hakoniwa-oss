"""Read only owner commissions with a native watch, launch receipt or bound callback.
No device access, no lookup by title and no fallback to the last chat message.
"""
from __future__ import annotations

import json
from collections import Counter

from . import blobstore, dispatch_delivery, nijika_bridge, plain_chat, workshop_delivery, workshop_relay, workshop_state
from .seal import SealError

_LIMIT = 1200


def _amend_targets(links):
    if isinstance(links, list):
        for link in links:
            if (isinstance(link, dict) and type(link.get("root")) is int
                    and isinstance(link.get("env"), str) and isinstance(link.get("thread"), str)):
                yield (link["root"], link["env"], link["thread"]), link


async def _linked(conn, sealer, thread_id, current, explicit):
    watches = [w for w in (await workshop_state._load_nijika_watches(conn)).values()
               if w.get("tell_thread")==thread_id and w.get("origin")=="chat" and w.get("commission_message_id")]
    # An intermediate edit identifies its original target, not its own old receipt.
    anchors = set()
    amendments = []
    if explicit:
        edits = await conn.fetch("SELECT r.request_context,o.timing->'t3_amends' AS links " + workshop_state.OWNER_DISPATCH_SQL +
                                 " AND u.id=$2 AND o.timing ? 't3_amends'",thread_id,explicit)
        for edit in edits:
            if not dispatch_delivery._observable(sealer, edit):
                continue
            for key, link in _amend_targets(edit["links"]):
                anchors.add(key)
                amendments.append((key, explicit, None, link))
    roots = {explicit, *(key[0] for key in anchors)}
    # The dedicated callback context carries both anchors. Legacy inbox columns alone
    # may have guessed the last user message during enqueue and must not be trusted.
    rows = await conn.fetch("""
        WITH RECURSIVE path AS (
            SELECT id,parent_id FROM chat_messages WHERE id=$2 AND thread_id=$1
            UNION ALL SELECT m.id,m.parent_id FROM chat_messages m JOIN path p ON m.id=p.parent_id WHERE m.thread_id=$1
        ), callbacks AS (
            SELECT i.id,i.origin_run_id,i.origin_message_id,i.payload->'context' AS ctx,i.delivery_key
            FROM nijika_inbox i WHERE i.origin_thread_id=$1 AND sender='t3_workshop' AND persona_id='nijika'
              AND i.job IN ('t3_watch_update','t3_watch_stall') AND i.bridge_status<>'cancelled'
              AND i.payload #>> '{context,origin_message_id}'=i.origin_message_id::text
              AND i.payload #>> '{context,origin_run_id}'=i.origin_run_id::text
              AND i.payload #>> '{context,tell_thread}'=$1::bigint::text
        ), owners AS (
            SELECT r.request_context,o.id,o.run_id,o.origin_message_id,o.timing->'t3_starts' AS starts,o.timing->'t3_amends' AS links,u.parts,u.created_at
        """ + workshop_state.OWNER_DISPATCH_SQL + """
            AND o.origin_message_id<>$2
            AND ($3::bigint<>0 OR u.id IN (SELECT id FROM path))
            AND (o.timing ? 't3_starts' OR ($3=0 AND o.timing ? 't3_amends') OR o.run_id=ANY($4::bigint[]) OR o.run_id IN (SELECT origin_run_id FROM callbacks))
        )
        SELECT a.*,b.ctx,b.delivery_key FROM owners a LEFT JOIN callbacks b
          ON b.origin_run_id=a.run_id AND b.origin_message_id=a.origin_message_id
        WHERE $3=0 OR a.origin_message_id=ANY($7::bigint[])
            OR b.ctx->>'commission_message_id'=ANY($8::text[]) OR a.run_id=ANY($5::bigint[])
        ORDER BY a.origin_message_id DESC,b.id DESC LIMIT $6
    """,thread_id,current,explicit,[w["origin_run_id"] for w in watches],
        [w["origin_run_id"] for w in watches if w["commission_message_id"] in roots],_LIMIT+1,
        list(roots), [str(root) for root in roots])
    items = {}
    for row in rows[:_LIMIT]:
        # OWNER_DISPATCH_SQL covers the inbox. The saved turn can independently disallow recall.
        if not dispatch_delivery._observable(sealer, row):
            continue
        mid = row["origin_message_id"]
        if not explicit and row["links"]:
            amendments.extend((key, mid, row["parts"], link) for key, link in _amend_targets(row["links"]))
        active = [w for w in watches if w["origin_run_id"]==row["run_id"] and w["origin_message_id"]==mid]
        ctx = nijika_bridge._json_dict(row["ctx"])
        def add(env,tid,title,root,*,watch=None,callback=None):
            key = (root,env,tid)
            if not env or not tid or (explicit and explicit not in (mid,root) and key not in anchors):
                return
            if key not in items:
                items[key] = dict(row=row,root=root,title=title,watch=None,callback=None)
            item = items[key]
            if item["row"]["run_id"]!=row["run_id"]:
                return
            item["watch"] = item["watch"] or watch
            # Retries import new file IDs. Only the attempt actually posted may
            # replace the newest attempt of the *same* delivery and revision.
            previous = item["callback"]
            if callback and (not previous or (
                row["delivery_key"] and row["delivery_key"] == item["key"]
                and callback.get("watch_rev") == previous.get("watch_rev")
                and callback.get("fallback_delivered") is True
            )):
                item["callback"] = callback
                item["key"] = row["delivery_key"]
        for w in active:
            add(w["env_id"],w["thread_id"],w["title"],w["commission_message_id"],watch=w)
        if ctx:
            add(ctx.get("environment_id"),ctx.get("thread_id"),ctx.get("item_title"),ctx.get("commission_message_id") or mid,callback=ctx)
        for request_id, start in nijika_bridge._json_dict(row["starts"]).items():
            if not isinstance(start, dict):
                continue
            try:
                _,title = json.loads(sealer.open(start["description"]))
                if start.get("thread_id"):
                    add(start.get("environment"),start["thread_id"],title,mid)
                    continue
                if explicit and mid != explicit:
                    continue
                target = json.loads(sealer.open(start["watch"]))
            except (KeyError,ValueError,TypeError,SealError):
                continue
            if not isinstance(target, dict) or target.get("origin") != "chat" or target.get("tell_thread") != thread_id:
                continue
            if not request_id or start.get("observed") or start.get("registered") or start.get("outcome") == "cancelled":
                continue
            # A single turn can launch independent projects. Only the same
            # launch echo can supersede this attempt, never title or proximity.
            if any(w.get("dispatch_message_id") == request_id for w in active):
                continue
            # Re-check exact identity at read time without exposing native keys.
            ref = sealer.hmac_hex(f"{row['id']}:{request_id}", context=b"workshop-launch")
            items[mid, start.get("environment") or "", (ref,)] = dict(
                row=row, root=mid, title=title, watch=None, callback=None, launch=start, request_id=request_id)
    watched = {(w["commission_message_id"], w["env_id"], w["thread_id"]) for w in watches}
    relays = {key: ((item["watch"] or {}).get("owner_relay") or (item["callback"] or {}).get("owner_relay"))
              for key, item in items.items()}
    # A newer steer replaces the watch's latest echo, not the intermediate
    # handoff. Verify each such hop against its own turn before folding it.
    sources = await workshop_relay.origins(conn, sealer, thread_id,
        [*relays.values(), *(link for key, _, _, link in amendments if key in items)])
    edits = {}
    for key, mid, parts, link in amendments:
        if key not in items:
            continue
        if "edit_task" in link or "echo" in link:
            task = link.get("edit_task")
            edit = sources.get(task) if type(task) is int else None
            if (not edit or edit["origin_message_id"] != mid or not link.get("echo")
                    or link not in (edit["edits"] or [])):
                continue
            if edit["only_relay"]:
                items[key].setdefault("relay_tasks", set()).add(task)
        edits.setdefault(key, {})[mid] = parts
    for key,item in list(items.items()):
        # If the latest owner turn is no longer visible, an older receipt cannot
        # impersonate that turn just because the root message is still visible.
        if key in watched and not item["watch"]:
            del items[key]
            continue
        root,env,tid = key
        attempt = isinstance(tid, tuple)
        row = item["row"]
        if explicit and explicit not in (root, row["origin_message_id"]) and explicit not in edits.get(key, {}):
            del items[key]
            continue
        relay = relays[key]
        if relay is not None:
            source = workshop_relay.match(sources, relay, env, tid, row["origin_message_id"])
            if not source or source["origin_message_id"] != root:
                del items[key]
                continue
            item.setdefault("relay_tasks", set()).update(i for i in (source["id"], relay.get("edit_task"))
                                                        if i and sources[i]["only_relay"])
        first = None
        if root!=row["origin_message_id"]:
            first = await conn.fetchrow("SELECT u.parts,r.request_context " + workshop_state.OWNER_DISPATCH_SQL +
                                        " AND u.id=$2",thread_id,root)
            if first is None or not dispatch_delivery._observable(sealer, first):
                del items[key]
                continue
        latest = plain_chat._plain(plain_chat._parts(sealer,row["parts"]))
        original = plain_chat._plain(plain_chat._parts(sealer,first["parts"])) if first else latest
        thread = None if attempt else tid
        item["description"] = dict(source="workshop",environment=env,thread_id=thread,workshop_thread_id=thread,
            origin_message_id=root,latest_message_id=row["origin_message_id"],title=str(item["title"] or "工坊")[:100],
            commission=original[:130],latest_goal=latest[:130],when=row["created_at"].isoformat(timespec="minutes"))
        if attempt:
            item["description"]["attempt_ref"] = tid[0]
        previous = " ".join(plain_chat._plain(plain_chat._parts(sealer,parts))
                            for mid,parts in edits.get(key,{}).items() if not explicit and mid != row["origin_message_id"])
        item["search"] = f"{item['title']} {original} {latest} {previous}".casefold()
    return items,len(rows)>_LIMIT


async def find_candidates(conn,sealer,*,thread_id,current_message_id,origin_message_id=0,query="",relayed=None):
    items,partial = await _linked(conn,sealer,thread_id,current_message_id,origin_message_id)
    terms = [] if origin_message_id else (query or "").strip().casefold()[:180].split()
    matches = [v for v in items.values() if all(t in v["search"] for t in terms)]
    if relayed is not None:
        relayed.update(i for v in matches[:4] for i in v.get("relay_tasks", []))
    choices = [v["description"] for v in matches]
    return choices[:4], partial or len(choices) > 4


async def _delivered(conn,sealer,thread_id,key,ctx,blob_dir):
    posted = await conn.fetchrow("""SELECT m.id,m.parts FROM her_reach_log l JOIN chat_messages m ON m.id=l.message_id
        WHERE l.delivery_key=$1 AND l.held='' AND m.thread_id=$2 AND m.role='assistant' AND m.status='done'""",key,thread_id) if key else None
    parts = plain_chat._parts(sealer,posted["parts"]) if posted else []
    posted_ids = {p.get("file_id") for p in parts if p.get("type") in ("image","file")}
    refs = {p["file_id"] for p in ctx.get("extra_parts",[]) if isinstance(p,dict) and p.get("type") in ("image","file") and p.get("file_id")}
    files = []
    for f in await blobstore.chat_file_candidates(conn, refs & posted_ids, blob_dir=blob_dir):
        try:
            name = await blobstore.verified_chat_file_name(conn, f, sealer=sealer, blob_dir=blob_dir)
            if name is not None:
                files.append({"file_id":f["id"],"name":sealer.open(name)[:100],"url":f"/api/chat/files/{f['id']}"})
        except (blobstore.BlobError,SealError,OSError,ValueError):
            continue
    return files,len(refs)-len(files),posted["id"] if posted else None


async def _start_delivery(conn, thread_id, item, condition):
    """Read the exact attempt's committed post or explicit quiet decision, never its reply."""
    owner = item["row"]
    key = nijika_bridge.bridge_lease.start_receipt_key(item["description"]["attempt_ref"], condition)
    # Recheck current owner authority and the launch in the same statement.
    # No matching message is not by itself evidence of a deliberate silence.
    return await conn.fetchrow("""
        SELECT r.request_context, (
            SELECT jsonb_build_object(
                'posted', min(m.id) FILTER (WHERE i.payload->'context' @> '{"fallback_delivered":true}'
                    AND NOT (i.timing @> '{"start_receipt_silent":true}')),
                'silent', bool_and(i.timing @> '{"start_receipt_silent":true}'
                    AND coalesce(i.payload #> '{context,fallback_delivered}', 'false'::jsonb)='false'::jsonb
                    AND NOT EXISTS (SELECT 1 FROM her_reach_log seen WHERE seen.delivery_key=i.delivery_key)))
            FROM nijika_inbox i
            LEFT JOIN her_reach_log l ON l.delivery_key=i.delivery_key AND l.delivery_key<>'' AND l.held=''
            LEFT JOIN chat_messages m ON m.id=l.message_id AND m.thread_id=i.origin_thread_id
              AND m.role='assistant' AND m.speaker='nijika' AND m.status='done'
              AND m.run_id IS NOT DISTINCT FROM i.run_id
            WHERE i.delivery_key=$5 AND i.sender='t3_workshop' AND i.job='start_receipt'
              AND i.persona_id='nijika' AND i.bridge_status='done'
              AND i.origin_thread_id=o.origin_thread_id AND i.origin_run_id=o.run_id
              AND i.origin_message_id=o.origin_message_id AND i.payload->'context' @> $6::jsonb
            HAVING count(*) = 1
        ) AS delivery
    """ + workshop_state.OWNER_DISPATCH_SQL + """
        AND o.id=$2 AND o.timing->'t3_starts'->($3::text)=$4::jsonb
        AND o.run_id=$7 AND o.origin_message_id=$8
    """, thread_id, owner["id"], item["request_id"], item["launch"], key, {
        "origin_task_id": owner["id"], "receipt_key": item["request_id"], "condition": condition,
        "origin_run_id": owner["run_id"], "origin_message_id": owner["origin_message_id"],
        "tell_thread": thread_id, "tell": True, "delivery_key": key,
    }, owner["run_id"], owner["origin_message_id"])

def _observation(item, sealer):
    """Use only the original owner launch. A stopped or amended watch supersedes its archive."""
    desc, row, w = item["description"], item["row"], item["watch"]
    if desc["origin_message_id"] != desc["latest_message_id"]:
        return None
    env = desc["environment"]
    if w:
        d = workshop_delivery.state(w)
        if (not d or w.get("stop_requested") or d.get("task") != row["id"]
                or d.get("initial_request") != w.get("dispatch_message_id")):
            return None
        return workshop_delivery.observation(d, env)
    records = [(req, s.get("observation")) for req, s in nijika_bridge._json_dict(row["starts"]).items()
               if isinstance(s, dict) and s.get("environment") == env
               and s.get("thread_id") == desc["workshop_thread_id"] and s.get("registered") is True
               and s.get("outcome") not in ("failed", "cancelled")]
    if len(records) == 1 and isinstance(records[0][1], str):
        request, sealed = records[0]
        try:
            archived = json.loads(sealer.open(sealed))
            if (isinstance(archived, dict) and archived.get("task") == row["id"]
                    and archived.get("request") == request and archived.get("thread") == desc["workshop_thread_id"]
                    and isinstance(archived.get("result"), dict) and archived["result"].get("environment") == env):
                return archived["result"]
        except (ValueError, SealError):
            return None
    return None


def _comparison(obs, role, work, shadow):
    step = next((s for s in obs["steps"] if s["role"] == role), None)
    pick = shadow.get("suggestions", {}).get(work)
    actual = step and step.get("model")
    # Kettu validates the agent and model, not the upstream subscription identity.
    if shadow.get("environment") != obs["environment"] or obs["engine"] != "kettu":
        match = "different_environment"
    elif not pick:
        match = shadow.get("status") or "missing"
    elif not actual:
        match = "no_receipt"
    elif pick["id"] != "antigravity":
        match = "different_agent"
    elif pick["model"] != actual:
        match = "different_model"
    else:
        match = "same_agent_model"
    return dict(work=work, match=match, suggested=pick, actual_model=actual,
                actual_agent="antigravity" if actual and obs["engine"] == "kettu" else None,
                result=step and step["result"], owner_review=step and step.get("owner_review"),
                sampled_at=shadow.get("sampled_at"), quota_gaps=shadow.get("quota_gaps"))


async def routing_report(conn, sealer, *, limit):
    """Reuse the original commission lookup, including withdrawn launches and retired watches."""
    cap = min(30, max(1, limit))
    direct = await conn.fetchval("""
        SELECT count(DISTINCT result->>'thread_id') FROM audit_log
        WHERE action='nijika_t3_start' AND ok AND params->>'env'='kettu-studio'
          AND at >= now() - interval '30 days' AND result->>'thread_id' <> ''
          AND result->>'shadow' IS NOT NULL
    """)
    rows = await conn.fetch("""
        SELECT id, origin_thread_id, origin_message_id FROM nijika_inbox
        WHERE sender='owner' AND task_kind='user_chat' AND timing ? 't3_starts'
          AND created_at >= now() - interval '30 days'
        ORDER BY id DESC LIMIT $1
    """, cap + 1)
    observations = []
    incomplete = 0
    for row in rows[:cap]:
        chat, mid = row["origin_thread_id"], row["origin_message_id"]
        if not mid or not await workshop_delivery.qualified(conn, row["id"], chat, sealer):
            continue
        linked, partial = await _linked(conn, sealer, chat, 0, mid)
        if partial:
            incomplete += 1
            continue
        for item in linked.values():
            if item["row"]["id"] != row["id"] or item.get("launch"):
                continue
            observed = _observation(item, sealer)
            if observed:
                observations.append(dict(environment_id=observed["environment"], observation=observed))
    await workshop_delivery.attach_reviews(conn, observations, "kettu-studio")
    samples = []
    availability = Counter()
    selected = Counter()
    for item in observations:
        obs = item["observation"]
        comparisons = []
        for role, work, shadow in (("develop", "开发", obs["shadow"]), ("review", "复核", obs.get("review_shadow"))):
            if not shadow:
                continue
            comp = _comparison(obs, role, work, shadow)
            comparisons.append(comp)
            if comp["actual_agent"]:
                for agent, remaining in shadow.get("available", {}).items():
                    if remaining >= 50:
                        availability[work, agent] += 1
                        selected[work, agent] += int(comp["actual_agent"] == agent)
        samples.append(dict(started=obs["started"], phase=obs["phase"], tier=obs.get("tier"),
                            blocked_reason=obs.get("blocked_reason"),
                            fixes=obs["fixes"], elapsed_seconds=obs["elapsed_seconds"],
                            comparisons=comparisons))
    return dict(ok=True, mode="shadow", days=30, more=len(rows) > cap, incomplete=incomplete,
                direct_launches=direct,
                deliveries=len(samples), passed=sum(s["phase"] == "done" for s in samples),
                blocked=sum(s["phase"] == "blocked" for s in samples),
                low_risk_review_claims=sum(bool(o["observation"].get("review_shadow")) for o in observations),
                low_risk_reviews=sum(s["tier"] == "low" and c["work"] == "复核" and bool(c["actual_model"])
                                     for s in samples for c in s["comparisons"]),
                matches=dict(Counter(c["match"] for s in samples for c in s["comparisons"])),
                spare=[dict(work=w, agent=a, available=n, used=selected[w, a])
                       for (w, a), n in availability.items() if selected[w, a] < n],
                samples=samples,
                note="只统计可回查的自动交付；直接启动单列，不算交付。富余指该岗位有回执且候选余量至少一半，不代表能改派。"
                     "复核建议按首次审查前的风险记录；最终风险可升级。验收不等于采纳，未执行建议没有成绩。")


async def read_candidate(conn,sealer,candidate,*,thread_id,blob_dir=None):
    root = candidate["origin_message_id"]
    items,partial = await _linked(conn,sealer,thread_id,0,root)
    ref = (candidate["attempt_ref"],) if candidate.get("attempt_ref") else candidate["workshop_thread_id"]
    item = items.get((root,candidate["environment"],ref))
    if not item or partial:
        return {"ok":False,"match":"incomplete" if partial else "not_found"}
    desc,w,ctx = item["description"],item["watch"] or {},item["callback"] or {}
    if desc["workshop_thread_id"] is None:
        failed = item["launch"].get("outcome") == "failed"
        notice = await _start_delivery(conn, thread_id, item, "failed" if failed else "unknown")
        if not notice or not dispatch_delivery._observable(sealer, notice):
            return {"ok": False, "match": "not_found"}
        delivery = nijika_bridge._json_dict(notice["delivery"])
        posted = delivery.get("posted")
        silent = delivery.get("silent") is True
        detail = ("启动通知已写回原对话，不能确认你已读。" if posted else
                  "这次启动通知选择静默，没有写回原对话。" if silent else
                  "尚不能确认启动通知是否写回原对话。")
        return dict(ok=True, match="unique", source="workshop", thread_id=thread_id, origin=desc,
            status="launch_failed" if failed else "launch_unconfirmed", launch_scope="attempt",
            summary=("这次工坊启动未成功。" if failed else "这次工坊启动尚未得到确认。")
                    + detail
                    + "这只是一次启动尝试，不能据此判断整个委托的结果。",
            notice_delivery="posted" if posted else "silent" if silent else "unconfirmed", stop_requested=False, verification="missing", release_verified=False, artifacts=[],
            unavailable_artifacts=0, delivery_message_id=posted)
    if w and ctx.get("watch_rev") and ctx["watch_rev"] != w.get("rev"):
        ctx = {}
    envelope = ctx.get("envelope") or {}
    stopped = bool(w.get("stop_requested"))
    # Once bound, a stale launch outcome cannot establish execution failure.
    status = "stop_requested" if stopped else ctx.get("watch_status") or "unconfirmed"
    verification,files,missing,posted = "missing",[],0,None
    if status=="completed" and envelope.get("run_id"):
        verification = envelope.get("verify") or "missing"
        files,missing,posted = await _delivered(conn,sealer,thread_id,item["key"],ctx,blob_dir)
    elif status=="completed":
        status = "unconfirmed"
    observed = _observation(item, sealer)
    if observed and not await workshop_delivery.qualified(conn, item["row"]["id"], thread_id, sealer):
        observed = None
    return dict(ok=True,match="unique",source="workshop",thread_id=thread_id,origin=desc,status=status,
        **({"observation": observed} if observed else {}),
        stop_requested=stopped,verification=verification,release_verified=False,artifacts=files,
        unavailable_artifacts=missing,delivery_message_id=posted,
        guidance="仅为工坊回执。跑完不等于交付，命令通过不证明上线；附件仅列原对话已投递且本次可读的文件。停止请求后不要采纳旧结果。")
