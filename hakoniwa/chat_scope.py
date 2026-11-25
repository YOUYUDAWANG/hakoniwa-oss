"""UI conversation scopes are history boundaries, not authorization scopes."""
import json


def scope_key(raw):
    if not isinstance(raw, dict):
        return None
    area = str(raw.get('area') or '').strip()[:40]
    obj = str(raw.get('object') or '').strip()[:160]
    return {'area': area, 'object': obj} if area else None


async def scoped_parent(conn, sealer, thread_id, scope):
    if thread_id is None or not scope:
        return thread_id
    raw = await conn.fetchval('SELECT request_context FROM butler_runs WHERE id=$1', thread_id)
    try:
        previous = json.loads(sealer.open(raw)) if raw else {}
    except (ValueError, TypeError):
        previous = {}
    return thread_id if scope_key(previous.get('chat_scope')) == scope else None
