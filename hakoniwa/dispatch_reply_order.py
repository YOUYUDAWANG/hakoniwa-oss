"""Delivery ordering shared by original-chat callbacks and the phone outbox."""
import re


def _ordinary_report(key, *, include_done=False):
    match = re.fullmatch(r"(single:([1-9][0-9]{0,18}):r[0-9]+:(needs_review|done):report:)[1-9][0-9]*", key or "")
    if not match or int(match[2]) >= 2**63 or (match[3] == "done" and not include_done):
        return None
    return int(match[2]), match[1], key


async def posted_reply_key(conn, tid, mid):
    """Only a single delivered owner callback can establish the identity of this message."""
    return await conn.fetchval(
        """SELECT min(l.delivery_key) FROM her_reach_log l JOIN chat_messages m ON m.id=l.message_id
           WHERE m.id=$1 AND m.thread_id=$2 AND m.role='assistant' AND m.speaker='nijika'
             AND m.status='done' AND l.held='' AND l.tell_class='reply_back'
           HAVING count(*)=1""", mid, tid)


async def owner_stopped_report(conn, thread_id, key):
    """A stop applies only to this owner dispatch and revision, not to the entire conversation."""
    # An inline auto-check can post a done receipt instead of needs_review.
    # Only explicit cancellation spans both keys; supersession still uses needs_review alone.
    identity = _ordinary_report(key, include_done=True)
    return bool(identity and await conn.fetchval(
        """SELECT 1 FROM hand_reports h JOIN butler_items i ON h.item_id=i.id
           JOIN butler_runs r ON r.id=i.run_id AND r.trigger='owner' AND r.origin_thread_id=$4
           WHERE i.id=$1 AND i.atype='dispatch' AND i.exec->>'state'='cancelled'
             AND i.exec->>'verified_by' LIKE 'owner:%' AND $2 || h.id::text=$3
             AND split_part($2, ':', 3)='r' || coalesce(i.exec->>'revise_count','0')
           LIMIT 1""", *identity, thread_id))


async def owner_alert_hold(conn, thread_id, message_id, key) -> str:
    """A live mute affects reminders, not the posted message or the execution record."""
    if await owner_stopped_report(conn, thread_id, key):
        return "owner_stopped_report"
    match = re.fullmatch(r"sched:follow_up:(concern-([1-9][0-9]{0,18})-[0-9]+)", key or "")
    if not match or int(match[2]) >= 2**63:
        return ""
    muted = await conn.fetchval(
        """SELECT count(*)=1 FROM concerns c
           JOIN chat_messages m ON m.id=$2 AND m.thread_id=c.tell_thread
           JOIN her_reach_log l ON l.message_id=m.id AND l.held='' AND l.tell_class='reply_back'
           JOIN butler_runs r ON r.id=m.run_id AND r.trigger='schedule' AND r.job='follow_up'
           JOIN nijika_inbox n ON n.run_id=r.id AND n.sender='schedule' AND n.task_kind='scheduled_job'
           WHERE c.id=$3 AND c.origin='user' AND c.tell_thread=$1 AND c.user_mark='mute' AND c.status='dropped'
             AND n.job='follow_up' AND n.bridge_status='done' AND n.payload #>> '{context,slot}'=$4
             AND n.payload #>> '{context,concern_id}'=c.id::text AND n.payload #>> '{context,tell_thread}'=$1::bigint::text
             AND l.subject_key='concern:'||c.id::text AND l.delivery_key=$5
             AND NOT EXISTS (SELECT 1 FROM her_reach_log h WHERE h.message_id=m.id AND h.held='' AND h.id<>l.id)""",
        thread_id, message_id, int(match[2]), match[1], key)
    return "owner_muted_follow_up" if muted else ""


async def newer_reply_posted(conn, thread_id, key):
    """Only an actual reply on the same dispatch and revision counts; not a silent or failed callback."""
    identity = _ordinary_report(key)
    return bool(identity and await conn.fetchval(
        """SELECT 1 FROM hand_reports prior
           JOIN hand_reports newer ON newer.item_id=prior.item_id AND newer.id>prior.id
           JOIN her_reach_log l ON l.delivery_key=$2 || newer.id::text AND l.delivery_key<>''
                               AND l.held='' AND l.tell_class='reply_back'
           JOIN chat_messages m ON m.id=l.message_id AND m.thread_id=$4
                                AND m.role='assistant' AND m.speaker='nijika' AND m.status='done'
           WHERE prior.item_id=$1 AND $2 || prior.id::text=$3 LIMIT 1""",
        *identity, thread_id))
