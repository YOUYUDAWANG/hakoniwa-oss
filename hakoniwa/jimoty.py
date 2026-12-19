"""ジモティー（Jimoty）邮件与站内信提醒统一去重、直达正文格式化及跨源联动模块。

单一真源职责：
1. 识别ジモティー新着メッセージ通知邮件（严格排除每日新着投稿推送），抽取稳定的帖子/会话键 `jmty:post:<hash>`；
2. 按 `(platform, conversation_key)` 与 `reply_id` 持久化站内信已通知状态，防止同一回复在邮件与站内信两边重复提醒；
3. 读取到真实原话时生成直接带发送者与原话的通知文案，并联动结办同帖未处理 `mail_info` 与重复「打开站内消息」卷宗；
4. 真实读取失败（或正文为空）时绝不冒充已读或结办邮件待办，并按 `error_key` 抑制周期重复弹出相同「请查看」卡。
"""

from __future__ import annotations

import hashlib
import json
import re
import unicodedata
from datetime import datetime, timedelta, timezone
from typing import Any
from zoneinfo import ZoneInfo

import asyncpg

from . import domain_registry
from .seal import Sealer

PLATFORM = "jimoty"
TOKYO = ZoneInfo("Asia/Tokyo")
MAX_NOTIFIED_REPLY_IDS = 50
MAIL_COVER_GRACE_SECONDS = 90
ERROR_SUPPRESS_HOURS = 24
BURST_DEDUPE_MINUTES = 3

_TITLE_LINE_RE = re.compile(r"(?:^|\n)\s*タイトル\s*[:：]\s*([^\r\n]+)")
_POSTER_LINE_RE = re.compile(r"(?:^|\n)\s*投稿者\s*[:：]\s*([^\r\n]+)")
_CONV_URL_RE = re.compile(
    r"https?://(?:www\.)?jmty\.jp/(?:web_mail/(?:inquired_detail|messages|rooms|conversations|threads)/([A-Za-z0-9_-]{3,64})|"
    r"[a-z0-9_-]+/sale-[a-z0-9_-]+/article-([A-Za-z0-9_-]{3,64}))",
    re.I,
)
_MSG_NOTIFY_SUBJECT_RE = re.compile(r"(?:ジモティー|jmty).*(?:新着メッセージ|メッセージが届きました)", re.I)
_MSG_NOTIFY_BODY_RE = re.compile(r"(?:以下の投稿に対して新着メッセージがあります|jmty\.jp/web_mail/)", re.I)
_DIGEST_SUBJECT_RE = re.compile(r"新着投稿が掲載されました", re.I)
_WS_RE = re.compile(r"\s+")
_NORM_STRIP_RE = re.compile(r"""[\s\-_|·・:：,，.。!！?？~～"'`「」『』()（）\[\]【】]+""")
_JMTY_DOSSIER_URL_RE = re.compile(r"jmty\.jp/web_mail/", re.I)
_JMTY_VIEW_CARD_LABEL_RE = re.compile(
    r"(?:打开(?:ジモティー|jimoty)?站内消息|去\s*studio\s*看站内|去网页查看|登录(?:ジモティー|jimoty)查看|查看站内(?:消息|原话)|站内信查看|有新回复)",
    re.I,
)
_JMTY_ACTION_CARD_RE = re.compile(
    r"(?:受け渡し|面交|验车|见面|取车|交车|付现金|持ち物|待ち合わせ|约定|带现金|头盔|取引当日|引き渡し)",
    re.I,
)
_NOTIFY_MAIL_MARKER_RE = re.compile(
    r"(?:ジモティーユーザーサポートです|以下の投稿に対して新着メッセージがあります|新着メッセージが届きました|jmty\.jp/web_mail/)",
    re.I,
)
_TEMPLATE_STRIP_RE = re.compile(
    r"(?:https?://\S+|ジモティーユーザーサポートです|以下の投稿に対して新着メッセージがあります|"
    r"ジモティーサイトでご確認ください|新着メッセージが届きました|新着メッセージがあります|"
    r"登录ジモティー查看并回复该消息|去网页查看|打开(?:ジモティー)?站内消息|[-_=*─━]{3,})",
    re.I,
)


def _utc_now(now: datetime | None = None) -> datetime:
    if now is None:
        return datetime.now(timezone.utc)
    return now if now.tzinfo else now.replace(tzinfo=timezone.utc)


def _clean_line(text: Any, *, max_len: int = 160) -> str:
    s = _WS_RE.sub(" ", unicodedata.normalize("NFKC", str(text or ""))).strip()
    return s[:max_len]


def _norm_key_token(text: Any) -> str:
    s = unicodedata.normalize("NFKC", str(text or "")).strip().lower()
    return _NORM_STRIP_RE.sub("", s)


def is_jimoty_domain(domain: str = "", sender: str = "") -> bool:
    d = (domain or "").strip().lower()
    s = (sender or "").strip().lower()
    return d == "jmty.jp" or d.endswith(".jmty.jp") or "@jmty.jp" in s or ".jmty.jp" in s


def is_jimoty_message_mail(domain: str = "", sender: str = "", subject: str = "", body: str = "") -> bool:
    """严格判定是否为ジモティー站内新消息提醒邮件（排除每日新着投稿推送）。"""
    subj = unicodedata.normalize("NFKC", subject or "")
    if _DIGEST_SUBJECT_RE.search(subj):
        return False
    in_domain = is_jimoty_domain(domain, sender)
    if not in_domain and "ジモティー" not in subj and "jmty.jp/web_mail" not in (body or ""):
        return False
    return bool(_MSG_NOTIFY_SUBJECT_RE.search(subj) or _MSG_NOTIFY_BODY_RE.search(body or ""))


def make_post_ref(*, post_title: str = "", poster: str = "", conversation_id: str = "") -> str:
    """生成稳定且跨邮件/站内信一致的帖子身份键（写入 mail_info.order_ref，长度 <= 80）。"""
    nt = _norm_key_token(post_title)
    np = _norm_key_token(poster)
    cid = re.sub(r"[^A-Za-z0-9_-]+", "", (conversation_id or "").strip().lower())[:48]
    if nt or np:
        digest = hashlib.sha256(f"{np}|{nt}".encode("utf-8")).hexdigest()[:16]
        return f"jmty:post:{digest}"
    if cid:
        return f"jmty:conv:{cid}"
    return ""


def parse_jimoty_mail(
    subject: str,
    body: str,
    *,
    domain: str = "",
    sender: str = "",
) -> dict[str, str] | None:
    """从ジモティー新消息提醒邮件提取帖子标题、投稿者、会话 ID（若有）与稳定 post_ref。"""
    if not is_jimoty_message_mail(domain=domain, sender=sender, subject=subject, body=body):
        return None
    raw_body = (body or "").replace("\r\n", "\n").replace("\r", "\n")
    m_title = _TITLE_LINE_RE.search(raw_body)
    m_poster = _POSTER_LINE_RE.search(raw_body)
    post_title = _clean_line(m_title.group(1), max_len=160) if m_title else ""
    poster = _clean_line(m_poster.group(1), max_len=80) if m_poster else ""
    conv_id = ""
    if m_url := _CONV_URL_RE.search(raw_body):
        conv_id = (m_url.group(1) or m_url.group(2) or "").strip()
    post_ref = make_post_ref(post_title=post_title, poster=poster, conversation_id=conv_id)
    if not post_ref:
        return None
    label = f"{poster}｜{post_title}" if (poster and post_title) else (post_title or poster or conv_id)
    return {
        "post_title": post_title,
        "poster": poster,
        "conversation_id": conv_id,
        "post_ref": post_ref,
        "post_label": label[:160],
    }


def is_jimoty_post_ref(ref: Any) -> bool:
    return str(ref or "").strip().lower().startswith("jmty:")


def normalize_reply_id(
    reply_id: Any,
    *,
    conversation_key: str,
    sender: str,
    body: str,
    sent_at: datetime | None = None,
) -> str:
    """优先保留上游明确回复 ID；无显式 ID 时用规范化内容+发送者+分钟时间戳生成确定性指纹。"""
    raw = str(reply_id or "").strip()
    if raw:
        return raw[:120]
    ts_bucket = _utc_now(sent_at).strftime("%Y%m%d%H%M") if sent_at is not None else ""
    norm_sender = _norm_key_token(sender)
    norm_body = _norm_key_token(body)[:400]
    raw_fp = f"{conversation_key}|{norm_sender}|{ts_bucket}|{norm_body}"
    return "fp:" + hashlib.sha256(raw_fp.encode("utf-8")).hexdigest()[:20]


def has_real_message_body(body: Any) -> bool:
    """区分真实站内信原话与空壳/通知邮件模板占位文案，防止未读到正文却冒充已读。"""
    raw = unicodedata.normalize("NFKC", str(body or "")).replace("\r\n", "\n").replace("\r", "\n")
    text = _WS_RE.sub(" ", raw).strip()
    if not text:
        return False
    # 整封ジモティー系统通知邮件模板（带系统提示语或 タイトル+投稿者 元信息头）绝非站内原话
    if _NOTIFY_MAIL_MARKER_RE.search(raw):
        return False
    if _TITLE_LINE_RE.search(raw) and _POSTER_LINE_RE.search(raw):
        return False
    stripped = _TEMPLATE_STRIP_RE.sub("", text)
    if not _NORM_STRIP_RE.sub("", stripped):
        return False
    return True


def format_direct_notice(
    *,
    post_title: str,
    sender: str,
    body: str,
    sent_at: datetime | None = None,
) -> dict[str, str]:
    """构造直接带发送者和原话的通知文案，明确标示为外部引用，不再让用户跳网页查看。"""
    clean_sender = _clean_line(sender, max_len=60) or "对方"
    clean_title = _clean_line(post_title, max_len=80)
    clean_body = re.sub(r"\r\n?", "\n", str(body or "")).strip()
    clipped_body = clean_body if len(clean_body) <= 1200 else (clean_body[:1199].rstrip() + "…")
    apns_body = _WS_RE.sub(" ", clean_body).strip()
    if len(apns_body) > 150:
        apns_body = apns_body[:149].rstrip() + "…"
    when_s = ""
    if sent_at is not None:
        when_s = _utc_now(sent_at).astimezone(TOKYO).strftime("%m/%d %H:%M")
    title = f"ジモティー · {clean_sender}"
    subtitle = clean_title
    head = f"ジモティー站内来信（外部引用）·「{clean_title}」" if clean_title else "ジモティー站内来信（外部引用）"
    who_line = f"{clean_sender}（{when_s}）说：" if when_s else f"{clean_sender}说："
    chat_text = f"{head}\n{who_line}\n「{clipped_body}」"
    return {
        "title": title,
        "subtitle": subtitle,
        "apns_body": f"{clean_sender}：{apns_body}" if apns_body else "",
        "chat_text": chat_text,
    }


def format_read_error_notice(*, post_title: str, reason: str, poster: str = "") -> dict[str, str]:
    """读取失败时诚实说明阻塞原因，绝不冒充已读，也不产出反复催促点网页的空壳卡。"""
    clean_title = _clean_line(post_title, max_len=80)
    clean_poster = _clean_line(poster, max_len=60)
    clean_reason = _clean_line(reason, max_len=160) or "站内页暂时无法读取"
    target = f"「{clean_title}」" if clean_title else (f"（{clean_poster}）" if clean_poster else "")
    title = "ジモティー站内信暂未读到"
    chat_text = f"ジモティー{target}有新消息提醒，但这次没读到站内原话（{clean_reason}）。没有标成已读，也不会反复弹查看卡；等读取恢复或有新回复再通知你。"
    return {
        "title": title,
        "subtitle": clean_title,
        "apns_body": f"{clean_title or 'ジモティー'}暂未读到原话：{clean_reason}"[:150],
        "chat_text": chat_text,
    }


def _json_dict(val: Any) -> dict[str, Any]:
    if isinstance(val, dict):
        return val
    if isinstance(val, str) and val.strip():
        try:
            parsed = json.loads(val)
            return parsed if isinstance(parsed, dict) else {}
        except ValueError:
            return {}
    return {}


def _json_list(val: Any) -> list[Any]:
    if isinstance(val, list):
        return val
    if isinstance(val, str) and val.strip():
        try:
            parsed = json.loads(val)
            return parsed if isinstance(parsed, list) else []
        except ValueError:
            return []
    return []


def _parse_ts(raw: Any) -> datetime | None:
    """解析时间字段：带偏移按原时区转 UTC；无时区偏移的站内页面本地时间默认按日本时间（Asia/Tokyo）解析。"""
    if isinstance(raw, datetime):
        if raw.tzinfo is None:
            return raw.replace(tzinfo=TOKYO).astimezone(timezone.utc)
        return raw.astimezone(timezone.utc)
    if isinstance(raw, (int, float)):
        return datetime.fromtimestamp(float(raw), tz=timezone.utc)
    if isinstance(raw, str) and raw.strip():
        s = raw.strip().replace("Z", "+00:00").replace("/", "-")
        try:
            dt = datetime.fromisoformat(s)
        except ValueError:
            return None
        if dt.tzinfo is None:
            return dt.replace(tzinfo=TOKYO).astimezone(timezone.utc)
        return dt.astimezone(timezone.utc)
    return None


def _is_jimoty_view_dossier(row: asyncpg.Record) -> tuple[bool, str, set[str], str, bool]:
    """仅识别ジモティー「打开/查看站内消息」类提醒卷宗，绝不误匹配用户自己的面交/交易日程卡。"""
    payload = _json_dict(row["action_payload"])
    refs = _json_list(row["evidence_refs"])
    url = str(payload.get("url") or "").strip()
    title = str(row["title"] or "")
    next_label = str(row["next_label"] or "")
    head_text = f"{title} {next_label}"
    # 凡含面交/交易/约定等行动语义的卡片（即便附带 post_ref 或站内信链接）绝不自动结办
    if _JMTY_ACTION_CARD_RE.search(head_text):
        return False, "", set(), "", False
    d_post_ref = str(payload.get("post_ref") or "").strip()
    ref_ids = {str(r.get("id") or "").strip() for r in refs if isinstance(r, dict) and str(r.get("id") or "").strip()}
    thread_id = str(payload.get("thread_id") or "").strip()

    has_web_mail_url = bool(_JMTY_DOSSIER_URL_RE.search(url))
    has_view_label = bool(_JMTY_VIEW_CARD_LABEL_RE.search(head_text))
    has_jmty_post_ref = is_jimoty_post_ref(d_post_ref)
    is_jmty_ctx = has_web_mail_url or has_jmty_post_ref or "jmty.jp" in url.lower() or "ジモティー" in head_text or "jimoty" in str(row["slug"] or "").lower()
    # 必须明确是「查看站内消息/有新回复」提醒卡，绝不仅凭 post_ref 或链接就盲关行动卡
    if not (is_jmty_ctx and has_view_label):
        return False, "", set(), "", False
    return True, d_post_ref if has_jmty_post_ref else "", ref_ids, thread_id, has_web_mail_url or has_view_label


async def close_linked_dossiers(
    conn: asyncpg.Connection,
    sealer: Sealer | None,
    *,
    post_ref: str = "",
    post_title: str = "",
    poster: str = "",
    mail_ids: list[str] | None = None,
    thread_ids: list[str] | None = None,
) -> list[str]:
    """联动结办与该ジモティー帖子对应的「打开站内消息」活跃卷宗，不误伤其他未读帖子。"""
    rows = await conn.fetch(
        """SELECT id, slug, title, next_label, narrative_sealed, half_step_sealed, action_payload, evidence_refs
           FROM dossiers
           WHERE status IN ('active', 'waiting')
           ORDER BY id DESC LIMIT 40"""
    )
    if not rows:
        return []
    mset = {str(x).strip() for x in (mail_ids or []) if str(x).strip()}
    tset = {str(x).strip() for x in (thread_ids or []) if str(x).strip()}
    norm_title = _norm_key_token(post_title)
    norm_poster = _norm_key_token(poster)
    has_other_open_jmty = bool(await conn.fetchval(
        """SELECT 1 FROM mail_info
           WHERE (lower(sender_domain) = 'jmty.jp' OR lower(sender_domain) LIKE '%.jmty.jp')
             AND needs_action AND done_at IS NULL
             AND ($1 = '' OR order_ref <> $1)
           LIMIT 1""",
        post_ref or "",
    ))
    closed_slugs: list[str] = []
    for r in rows:
        is_jmty, d_pref, ref_ids, d_tid, is_explicit_view = _is_jimoty_view_dossier(r)
        if not is_jmty:
            continue
        if d_pref and post_ref and d_pref != post_ref:
            continue
        matched = False
        if d_pref and post_ref and d_pref == post_ref:
            matched = True
        elif mset and (ref_ids & mset):
            matched = True
        elif not d_pref and is_explicit_view:
            blob = f"{r['title'] or ''} {r['next_label'] or ''}"
            if sealer is not None:
                for col in ("narrative_sealed", "half_step_sealed"):
                    raw_val = r[col]
                    if raw_val:
                        try:
                            blob += " " + sealer.open(raw_val)
                        except Exception:  # noqa: BLE001
                            pass
            norm_blob = _norm_key_token(blob)
            if (norm_title and len(norm_title) >= 4 and norm_title in norm_blob) or (
                norm_poster and len(norm_poster) >= 2 and norm_poster in norm_blob
            ):
                matched = True
            elif d_tid and d_tid in tset and not has_other_open_jmty:
                matched = True
        if matched:
            await conn.execute("UPDATE dossiers SET status = 'resolved', updated_at = now() WHERE id = $1", r["id"])
            closed_slugs.append(str(r["slug"]))
    return closed_slugs


async def close_linked_mail_todos(
    conn: asyncpg.Connection,
    sealer: Sealer | None,
    *,
    post_ref: str = "",
    mail_ids: list[str] | None = None,
    cutoff: datetime | None = None,
) -> tuple[list[str], list[str]]:
    """站内信已读到真实原话时，联动结办同帖未处理的邮件待办（不删 mail_messages 原信，不误伤更晚的新邮件）。"""
    closed_ids: list[str] = []
    thread_ids: list[str] = []
    eff_cutoff = _utc_now(cutoff) + timedelta(seconds=MAIL_COVER_GRACE_SECONDS)
    explicit = [str(x).strip() for x in (mail_ids or []) if str(x).strip()]
    eff_post_ref = post_ref if is_jimoty_post_ref(post_ref) else ""

    mail_writer = domain_registry.get_mail_info_writer()
    if mail_writer is None:
        return closed_ids, thread_ids

    if explicit:
        for mid, tid in await mail_writer.mark_jimoty_done_by_ids_fn(conn, explicit):
            closed_ids.append(mid)
            if tid:
                thread_ids.append(tid)

    if eff_post_ref:
        for mid, tid in await mail_writer.mark_jimoty_done_by_post_ref_fn(conn, eff_post_ref, eff_cutoff):
            if mid not in closed_ids:
                closed_ids.append(mid)
            if tid and tid not in thread_ids:
                thread_ids.append(tid)

        if sealer is not None:
            legacy_rows = await conn.fetch(
                """SELECT mi.message_id, mi.sender_domain, mm.sender, mm.subject, mm.sealed_body, mm.thread_id
                   FROM mail_info mi
                   JOIN mail_messages mm ON mm.id = mi.message_id
                   WHERE (lower(mi.sender_domain) = 'jmty.jp' OR lower(mi.sender_domain) LIKE '%.jmty.jp')
                     AND mi.order_ref = ''
                     AND mi.done_at IS NULL
                     AND mi.received_at <= $1
                   ORDER BY mi.received_at DESC LIMIT 40""",
                eff_cutoff,
            )
            for lr in legacy_rows:
                try:
                    subj = sealer.open(lr["subject"]) if lr["subject"] else ""
                    body = sealer.open(lr["sealed_body"]) if lr["sealed_body"] else ""
                    snd = sealer.open(lr["sender"]) if lr["sender"] else ""
                except Exception:  # noqa: BLE001
                    continue
                parsed = parse_jimoty_mail(subj, body, domain=lr["sender_domain"] or "", sender=snd)
                if parsed and parsed["post_ref"] == eff_post_ref:
                    await mail_writer.mark_jimoty_legacy_done_fn(conn, lr["message_id"], eff_post_ref)
                    mid = str(lr["message_id"])
                    if mid not in closed_ids:
                        closed_ids.append(mid)
                    if lr["thread_id"] and str(lr["thread_id"]) not in thread_ids:
                        thread_ids.append(str(lr["thread_id"]))
    return closed_ids, thread_ids


async def cancel_queued_mail_signals(
    conn: asyncpg.Connection,
    *,
    post_ref: str = "",
    mail_ids: list[str] | None = None,
    cutoff: datetime | None = None,
    now: datetime | None = None,
) -> int:
    """邮件先到进 15 分钟队列、站内后读并直达通知时，撤回同帖/同邮件的 queued 唤醒信号，避免二次打扰。"""
    ts = _utc_now(now)
    eff_cutoff = _utc_now(cutoff) + timedelta(seconds=MAIL_COVER_GRACE_SECONDS)
    mkey = f"mail_matter:jmty.jp:{post_ref.strip().lower()}" if is_jimoty_post_ref(post_ref) else ""
    dkeys = [f"mail:{str(mid).strip()}" for mid in (mail_ids or []) if str(mid).strip()]
    if not mkey and not dkeys:
        return 0
    rows = await conn.fetch(
        """UPDATE shield_events
           SET disposition = 'auto_fixed', flushed_at = $1
           WHERE disposition = 'queued'
             AND source = 'mail'
             AND (
                 ($2 <> '' AND matter_key = $2 AND occurred_at <= $4)
                 OR (cardinality($3::text[]) > 0 AND dedupe_key = ANY($3::text[]))
             )
           RETURNING id""",
        ts,
        mkey,
        dkeys,
        eff_cutoff,
    )
    return len(rows)


async def close_linked_dossiers_for_mail_ids(
    conn: asyncpg.Connection,
    sealer: Sealer | None,
    mail_ids: list[str],
) -> list[str]:
    """邮件待办标为已处理时，若同帖已无未结邮件待办，联动结办对应的「打开ジモティー站内消息」卷宗。"""
    clean_ids = [str(x).strip() for x in (mail_ids or []) if str(x).strip()]
    if not clean_ids:
        return []
    rows = await conn.fetch(
        """SELECT mi.message_id, mi.sender_domain, mi.order_ref, mm.thread_id
           FROM mail_info mi
           LEFT JOIN mail_messages mm ON mm.id = mi.message_id
           WHERE mi.message_id = ANY($1::text[])
             AND (lower(mi.sender_domain) = 'jmty.jp' OR lower(mi.sender_domain) LIKE '%.jmty.jp')""",
        clean_ids,
    )
    if not rows:
        return []
    closed: list[str] = []
    by_pref: dict[str, tuple[list[str], list[str]]] = {}
    for r in rows:
        pref = str(r["order_ref"] or "").strip()
        mids, tids = by_pref.setdefault(pref, ([], []))
        mids.append(str(r["message_id"]))
        if r["thread_id"]:
            tids.append(str(r["thread_id"]))
    for pref, (mids, tids) in by_pref.items():
        if pref:
            still_open = await conn.fetchval(
                "SELECT 1 FROM mail_info WHERE order_ref = $1 AND needs_action AND done_at IS NULL LIMIT 1",
                pref,
            )
            if still_open:
                continue
        closed.extend(await close_linked_dossiers(conn, sealer, post_ref=pref, mail_ids=mids, thread_ids=tids))
    return closed


async def _lock_state_keys(conn: asyncpg.Connection, *keys: str) -> None:
    for key in sorted({k for k in keys if k}):
        await conn.execute("SELECT pg_advisory_xact_lock(hashtext($1))", f"site_msg:{PLATFORM}:{key}")


async def _find_state_row(
    conn: asyncpg.Connection,
    *,
    conversation_key: str,
    post_ref: str = "",
    conversation_id: str = "",
) -> asyncpg.Record | None:
    return await conn.fetchrow(
        """SELECT * FROM site_message_states
           WHERE platform = $1
             AND (
                 conversation_key = $2
                 OR ($3 <> '' AND post_ref = $3)
                 OR ($4 <> '' AND conversation_id = $4)
             )
           ORDER BY (conversation_key = $2) DESC, updated_at DESC
           LIMIT 1 FOR UPDATE""",
        PLATFORM,
        conversation_key,
        post_ref,
        conversation_id,
    )


async def is_mail_covered_by_site_state(
    conn: asyncpg.Connection,
    post_ref: str,
    received_at: datetime | None,
) -> bool:
    """判断一封ジモティー通知邮件是否已被该帖的站内信已读直达通知覆盖（不吞晚到的新回复邮件）。"""
    if not is_jimoty_post_ref(post_ref) or received_at is None:
        return False
    row = await conn.fetchrow(
        """SELECT last_notified_reply_id, last_reply_at, last_notified_at
           FROM site_message_states
           WHERE platform = $1 AND (post_ref = $2 OR conversation_key = $2)
           ORDER BY updated_at DESC LIMIT 1""",
        PLATFORM,
        post_ref,
    )
    if not row or not str(row["last_notified_reply_id"] or "").strip():
        return False
    latest_covered = row["last_reply_at"] or row["last_notified_at"]
    if latest_covered is None:
        return False
    return _utc_now(received_at) <= _utc_now(latest_covered) + timedelta(seconds=MAIL_COVER_GRACE_SECONDS)


async def is_mail_error_suppressed(
    conn: asyncpg.Connection,
    post_ref: str,
    message_id: str,
    *,
    now: datetime | None = None,
) -> bool:
    """同一封邮件触发的读取失败若已告知过，则不再重复唤醒弹「请查看」卡。"""
    if not is_jimoty_post_ref(post_ref):
        return False
    ts = _utc_now(now)
    row = await conn.fetchrow(
        """SELECT last_error_key, last_error_notified_at
           FROM site_message_states
           WHERE platform = $1 AND (post_ref = $2 OR conversation_key = $2)
           ORDER BY updated_at DESC LIMIT 1""",
        PLATFORM,
        post_ref,
    )
    if not row or not row["last_error_notified_at"]:
        return False
    err_key = str(row["last_error_key"] or "").strip()
    if message_id and err_key == f"mail:{message_id}":
        return True
    return False


async def record_read_error(
    conn: asyncpg.Connection,
    sealer: Sealer,
    *,
    conversation_id: str = "",
    post_title: str = "",
    poster: str = "",
    reason: str = "",
    error_key: str = "",
    mail_id: str = "",
    now: datetime | None = None,
    cooldown_hours: int = ERROR_SUPPRESS_HOURS,
) -> dict[str, Any]:
    """记录真实读取失败：绝不冒充已读、绝不结办 mail_info，且对同一阻塞状态抑制周期重复弹卡。"""
    ts = _utc_now(now)
    clean_title = _clean_line(post_title, max_len=160)
    clean_poster = _clean_line(poster, max_len=80)
    clean_conv = re.sub(r"[^A-Za-z0-9_-]+", "", (conversation_id or "").strip().lower())[:64]
    post_ref = make_post_ref(post_title=clean_title, poster=clean_poster, conversation_id=clean_conv)
    conv_key = post_ref or (f"jmty:conv:{clean_conv}" if clean_conv else "jmty:global")
    clean_reason = _clean_line(reason, max_len=240) or "站内页暂时无法读取"
    reason_fp = hashlib.sha256(_norm_key_token(clean_reason).encode("utf-8")).hexdigest()[:12]
    eff_err_key = (
        str(error_key or "").strip()[:120]
        or (f"mail:{mail_id.strip()}" if (mail_id or "").strip() else f"err:{conv_key}:{reason_fp}")
    )

    await _lock_state_keys(conn, conv_key, post_ref, clean_conv)
    existing = await _find_state_row(conn, conversation_key=conv_key, post_ref=post_ref, conversation_id=clean_conv)

    suppressed = False
    if existing is not None:
        prev_key = str(existing["last_error_key"] or "").strip()
        prev_notified = existing["last_error_notified_at"]
        if prev_key == eff_err_key and prev_notified is not None:
            if eff_err_key.startswith("mail:") or (ts - _utc_now(prev_notified)) < timedelta(hours=max(1, int(cooldown_hours))):
                suppressed = True

    row_key = str(existing["conversation_key"]) if existing is not None else conv_key
    new_count = (int(existing["error_count"] or 0) + 1) if (existing is not None and suppressed) else 1
    notified_at = existing["last_error_notified_at"] if (existing is not None and suppressed) else ts
    sealed_title = sealer.seal(clean_title) if clean_title else ""
    sealed_poster = sealer.seal(clean_poster) if clean_poster else ""
    sealed_reason = sealer.seal(clean_reason)

    await conn.execute(
        """INSERT INTO site_message_states (
               platform, conversation_key, post_ref, conversation_id, post_title_sealed, poster_sealed,
               last_error_key, last_error_reason_sealed, last_error_at, last_error_notified_at, error_count, updated_at
           )
           VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $9)
           ON CONFLICT (platform, conversation_key) DO UPDATE SET
               post_ref = CASE WHEN EXCLUDED.post_ref <> '' THEN EXCLUDED.post_ref ELSE site_message_states.post_ref END,
               conversation_id = CASE WHEN EXCLUDED.conversation_id <> '' THEN EXCLUDED.conversation_id ELSE site_message_states.conversation_id END,
               post_title_sealed = CASE WHEN EXCLUDED.post_title_sealed <> '' THEN EXCLUDED.post_title_sealed ELSE site_message_states.post_title_sealed END,
               poster_sealed = CASE WHEN EXCLUDED.poster_sealed <> '' THEN EXCLUDED.poster_sealed ELSE site_message_states.poster_sealed END,
               last_error_key = EXCLUDED.last_error_key,
               last_error_reason_sealed = EXCLUDED.last_error_reason_sealed,
               last_error_at = EXCLUDED.last_error_at,
               last_error_notified_at = EXCLUDED.last_error_notified_at,
               error_count = EXCLUDED.error_count,
               updated_at = EXCLUDED.updated_at""",
        PLATFORM,
        row_key,
        post_ref,
        clean_conv,
        sealed_title,
        sealed_poster,
        eff_err_key,
        sealed_reason,
        ts,
        notified_at,
        new_count,
    )
    notice = format_read_error_notice(post_title=clean_title, reason=clean_reason, poster=clean_poster)
    return {
        "ok": True,
        "suppressed": suppressed,
        "conversation_key": row_key,
        "post_ref": post_ref,
        "error_key": eff_err_key,
        "error_hash": hashlib.sha256(eff_err_key.encode("utf-8")).hexdigest()[:16],
        "error_count": new_count,
        "notified_ts": int(_utc_now(notified_at).timestamp() * 1_000_000),
        "notice": notice,
    }


async def record_message(
    conn: asyncpg.Connection,
    sealer: Sealer,
    *,
    conversation_id: str = "",
    post_title: str = "",
    poster: str = "",
    sender: str = "",
    reply_id: str = "",
    body: str = "",
    sent_at: Any = None,
    mail_ids: list[str] | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    """记录真实读到的ジモティー站内信回复：按帖子/会话与回复 ID 去重，联动结办同帖邮件与查看卷宗。"""
    ts = _utc_now(now)
    clean_title = _clean_line(post_title, max_len=160)
    clean_poster = _clean_line(poster, max_len=80)
    clean_sender = _clean_line(sender or poster, max_len=80)
    clean_conv = re.sub(r"[^A-Za-z0-9_-]+", "", (conversation_id or "").strip().lower())[:64]

    if not has_real_message_body(body):
        first_mid = str((mail_ids or [""])[0] or "").strip()
        err = await record_read_error(
            conn,
            sealer,
            conversation_id=clean_conv,
            post_title=clean_title,
            poster=clean_poster or clean_sender,
            reason="读到的站内信正文为空或仅含占位提示，未核实原话",
            mail_id=first_mid,
            now=ts,
        )
        return {**err, "empty_body": True, "duplicate": False, "closed_mail_ids": [], "closed_dossiers": []}

    post_ref = make_post_ref(post_title=clean_title, poster=clean_poster or clean_sender, conversation_id=clean_conv)
    conv_key = post_ref or (f"jmty:conv:{clean_conv}" if clean_conv else "")
    if not conv_key:
        raise ValueError("缺少帖子标题、投稿者或会话 ID，无法归属ジモティー会话")

    explicit_sent = _parse_ts(sent_at)
    parsed_sent = explicit_sent or ts
    eff_reply_id = normalize_reply_id(
        reply_id,
        conversation_key=conv_key,
        sender=clean_sender,
        body=body,
        sent_at=explicit_sent,
    )

    await _lock_state_keys(conn, conv_key, post_ref, clean_conv)
    existing = await _find_state_row(conn, conversation_key=conv_key, post_ref=post_ref, conversation_id=clean_conv)
    row_key = str(existing["conversation_key"]) if existing is not None else conv_key
    prev_ids = list(existing["notified_reply_ids"] or []) if existing is not None else []
    prev_last = str(existing["last_notified_reply_id"] or "").strip() if existing is not None else ""
    duplicate = bool(eff_reply_id == prev_last or eff_reply_id in prev_ids)

    if not duplicate:
        next_ids = [x for x in prev_ids if x != eff_reply_id]
        next_ids.append(eff_reply_id)
        next_ids = next_ids[-MAX_NOTIFIED_REPLY_IDS:]
        await conn.execute(
            """INSERT INTO site_message_states (
                   platform, conversation_key, post_ref, conversation_id, post_title_sealed, poster_sealed,
                   last_reply_id, last_reply_at, last_notified_reply_id, last_notified_at, notified_reply_ids,
                   last_sender_sealed, last_body_sealed,
                   last_error_key, last_error_reason_sealed, last_error_at, last_error_notified_at, error_count, updated_at
               )
               VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $7, $9, $10, $11, $12, '', '', NULL, NULL, 0, $9)
               ON CONFLICT (platform, conversation_key) DO UPDATE SET
                   post_ref = CASE WHEN EXCLUDED.post_ref <> '' THEN EXCLUDED.post_ref ELSE site_message_states.post_ref END,
                   conversation_id = CASE WHEN EXCLUDED.conversation_id <> '' THEN EXCLUDED.conversation_id ELSE site_message_states.conversation_id END,
                   post_title_sealed = CASE WHEN EXCLUDED.post_title_sealed <> '' THEN EXCLUDED.post_title_sealed ELSE site_message_states.post_title_sealed END,
                   poster_sealed = CASE WHEN EXCLUDED.poster_sealed <> '' THEN EXCLUDED.poster_sealed ELSE site_message_states.poster_sealed END,
                   last_reply_id = EXCLUDED.last_reply_id,
                   last_reply_at = GREATEST(COALESCE(site_message_states.last_reply_at, EXCLUDED.last_reply_at), EXCLUDED.last_reply_at),
                   last_notified_reply_id = EXCLUDED.last_notified_reply_id,
                   last_notified_at = EXCLUDED.last_notified_at,
                   notified_reply_ids = EXCLUDED.notified_reply_ids,
                   last_sender_sealed = EXCLUDED.last_sender_sealed,
                   last_body_sealed = EXCLUDED.last_body_sealed,
                   last_error_key = '',
                   last_error_reason_sealed = '',
                   last_error_at = NULL,
                   last_error_notified_at = NULL,
                   error_count = 0,
                   updated_at = EXCLUDED.updated_at""",
            PLATFORM,
            row_key,
            post_ref,
            clean_conv,
            sealer.seal(clean_title) if clean_title else "",
            sealer.seal(clean_poster) if clean_poster else "",
            eff_reply_id,
            parsed_sent,
            ts,
            next_ids,
            sealer.seal(clean_sender) if clean_sender else "",
            sealer.seal(str(body or "").strip()[:2000]),
        )

    eff_post_ref = post_ref or (str(existing["post_ref"] or "").strip() if existing is not None else "")
    if duplicate:
        cutoff = explicit_sent or (existing["last_reply_at"] if existing is not None else None) or (existing["last_notified_at"] if existing is not None else None) or ts
    else:
        cutoff = explicit_sent or ts
    closed_mails, closed_tids = await close_linked_mail_todos(
        conn,
        sealer,
        post_ref=eff_post_ref,
        mail_ids=mail_ids,
        cutoff=cutoff,
    )
    closed_dossiers = await close_linked_dossiers(
        conn,
        sealer,
        post_ref=eff_post_ref,
        post_title=clean_title,
        poster=clean_poster or clean_sender,
        mail_ids=list(dict.fromkeys([*(mail_ids or []), *closed_mails])),
        thread_ids=closed_tids,
    )
    cancelled_signals = await cancel_queued_mail_signals(
        conn,
        post_ref=eff_post_ref,
        mail_ids=list(dict.fromkeys([*(mail_ids or []), *closed_mails])),
        cutoff=cutoff,
        now=ts,
    )
    notice = format_direct_notice(
        post_title=clean_title,
        sender=clean_sender,
        body=str(body or ""),
        sent_at=explicit_sent,
    )
    return {
        "ok": True,
        "empty_body": False,
        "duplicate": duplicate,
        "conversation_key": row_key,
        "post_ref": eff_post_ref,
        "reply_id": eff_reply_id,
        "closed_mail_ids": closed_mails,
        "closed_dossiers": closed_dossiers,
        "cancelled_shield_events": cancelled_signals,
        "notice": notice,
    }


async def backfill_order_ref_if_jimoty(
    conn: asyncpg.Connection,
    sealer: Sealer,
    row: asyncpg.Record,
    *,
    subject: str,
    sender: str,
) -> bool:
    """为存量缺 order_ref 的ジモティー未结邮件补算并写回稳定帖子键。"""
    if (row["order_ref"] or "").strip() or not is_jimoty_domain(row["sender_domain"] or "", sender):
        return False
    raw_body = sealer.open(row["sealed_body"]) if row["sealed_body"] else ""
    parsed = parse_jimoty_mail(subject, raw_body, domain=row["sender_domain"] or "", sender=sender)
    if not parsed:
        return False
    mail_writer = domain_registry.get_mail_info_writer()
    if mail_writer is None:
        return False
    await mail_writer.update_order_ref_fn(conn, row["message_id"], parsed["post_ref"])
    return True


async def collapse_older_post_todos(
    conn: asyncpg.Connection,
    order_ref: str,
    latest_message_id: str,
    received_at: datetime,
) -> None:
    """同一ジモティー帖子连发多封提醒信时，仅保留最新一封为活跃待办，不删原信。"""
    if is_jimoty_post_ref(order_ref):
        mail_writer = domain_registry.get_mail_info_writer()
        if mail_writer is not None:
            await mail_writer.collapse_older_post_todos_fn(conn, order_ref, latest_message_id, received_at)


async def close_mail_todos_for_resolved_dossier(
    conn: asyncpg.Connection,
    sealer: Sealer,
    slug: str,
    row: asyncpg.Record | None,
) -> list[str]:
    """台面卷宗被用户标为「做完了」时，联动结办该卷宗明确绑定的ジモティー邮件待办（不误关卡片之后的新邮件）。"""
    if row is None:
        return []
    payload = _json_dict(row["action_payload"])
    refs = _json_list(row["evidence_refs"])
    raw_post_ref = str(payload.get("post_ref") or "").strip()
    post_ref = raw_post_ref if is_jimoty_post_ref(raw_post_ref) else ""
    mids = [str(r.get("id") or "").strip() for r in refs if isinstance(r, dict) and r.get("kind") in ("mail", "note") and str(r.get("id") or "").strip()]
    if not post_ref and not (
        ("jmty.jp" in str(payload.get("url") or "").lower() or "jimoty" in slug.lower()) and mids
    ):
        return []
    cutoff = (
        row["prev_updated_at"]
        if "prev_updated_at" in row
        else (row["created_at"] if "created_at" in row else None)
    )
    closed, _ = await close_linked_mail_todos(conn, sealer, post_ref=post_ref, mail_ids=mids, cutoff=cutoff)
    return closed
