"""UI conversation scopes are history boundaries, not authorization scopes."""
import json


def page_excerpt(line: str, limit: int) -> str:
    """Keep both ends of a page turn within its existing budget; never join them as one quote."""
    if len(line) <= limit:
        return line
    marker = "…【中段省略，仅为首尾节选】…"
    available = limit - len(marker)
    head = available // 2
    return line[:head] + marker + line[-(available - head):]


def page_turn_label(label: str, rows, index: int, later: int) -> str:
    """Restore order lost when page history follows newer chat. Never infer which task resumed."""
    if not later or len(rows) - index - 1 != 2 * later:
        return label
    for i in range(index + 1, len(rows), 2):
        user, reply = rows[i], rows[i + 1]
        if (user.get("role") != "user" or user.get("speaker") != "user" or user.get("status") != "done"
                or reply.get("role") != "assistant" or reply.get("speaker") != "nijika"
                or reply.get("status") != "done" or reply.get("run_job") != "ask"
                or not user.get("id") or not rows[i - 1].get("id")
                or user.get("parent_id") != rows[i - 1]["id"] or reply.get("parent_id") != user["id"]):
            return label
    return f"{label}（此后又聊了{later}轮）"


def scope_key(raw):
    if not isinstance(raw, dict):
        return None
    area = str(raw.get('area') or '').strip()[:40]
    obj = str(raw.get('object') or '').strip()[:160]
    return {'area': area, 'object': obj} if area else None


def require_page_scope(raw):
    if not isinstance(raw, dict):
        raise ValueError("页面隐私范围格式不正确，未发送")
    area, obj = raw.get("area"), raw.get("object")
    if (not isinstance(area, str) or not area.strip() or len(area.strip()) > 40
            or (obj is not None and (not isinstance(obj, str) or len(obj.strip()) > 160))):
        raise ValueError("页面隐私范围格式不正确，未发送")
    return scope_key(raw)


async def scoped_parent(conn, sealer, thread_id, scope):
    if thread_id is None:
        return None
    raw = await conn.fetchval('SELECT request_context FROM butler_runs WHERE id=$1', thread_id)
    try:
        previous = json.loads(sealer.open(raw)) if raw else {}
    except (ValueError, TypeError):
        previous = {}
    return thread_id if scope_key(previous.get('chat_scope')) == scope else None
