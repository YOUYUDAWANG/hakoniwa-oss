"""邮箱（Gmail）：订阅、账单、扣费从收据邮件里自己冒出来；看信和发信在 mailbox.py。

- 授权：用户在自己的 Google Cloud 建一个 OAuth 客户端（Web 应用），把客户端 ID 和密钥填进「人生」设置；
  点「连接 Gmail」跳到 Google 同意页，只要 gmail.readonly 和 gmail.send（能读、能发，改不了也删不了邮件），多给就不收。
  refresh token 加密存。授权失效（invalid_grant）记 needs_reauth，首页提醒重连。
- 同步：每 6 小时按关键词搜收据类邮件（中日英，排除推广），第一次看 400 天，之后只看新的；正文加密暂存。
- 抽取：日常模型从正文抽出商家、产品、金额、币种、周期、扣费日、下次续费，写进 charges。给模型读的那份把 60 字符以上的长链接换成 [链接]，抽完清掉。
- 原文（2026-11-11 起，053 迁移）：完整正文、去脚本的安全 HTML、完整链接都用 Sealer 加密留在 sealed_body / sealed_html / sealed_links，
  用户点「看原信」才解密给他；模型读到的永远是换掉长链接的那份（长链接常带登录令牌，不发给模型厂商）。
- 订阅表：按商家和产品归并，算出下次续费（邮件写了就用，没写按周期推算）和每月折合，久没扣费的标「可能已取消」。
"""

from __future__ import annotations

import base64
import email as _email
import email.policy  # noqa: F401 — message_from_bytes(policy=...) 要用
import hashlib
import html
import imaplib
import smtplib
import ssl
import time as _time
import json
import logging
import re
import secrets
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
from email.header import decode_header
from email.utils import parseaddr, parsedate_to_datetime
from typing import Any
from urllib.parse import urlencode, urlparse

import anyio
import asyncpg
import httpx

from . import attention, clock, domain_registry, domains, google_oauth, jimoty, mail_billing, mail_safety, mail_text_utils, mail_triage, ops_health, subscriptions as _subscriptions
from .brain.llm import LLM, Config, LLMError, OverBudget
from .config import Settings
from .db import heartbeat
from .seal import Sealer

log = logging.getLogger("hakoniwa.mail")
SCOPE = "https://www.googleapis.com/auth/gmail.readonly"
SEND_SCOPE = "https://www.googleapis.com/auth/gmail.send"
# 归档、删除（进废纸篓）、标成未读要的权限（2026-11-18 起申请）。它不含永久删除；以前连的邮箱没有这一项，要重新连接一次。
MODIFY_SCOPE = "https://www.googleapis.com/auth/gmail.modify"
CAL_READONLY_SCOPE = "https://www.googleapis.com/auth/calendar.readonly"
CAL_SCOPE = "https://www.googleapis.com/auth/calendar.events"   # 2026-11-14：升级为读写日历事件以支持双向同步；老的 calendar.readonly 仍兼容只读拉取
CAL_FULL_SCOPE = "https://www.googleapis.com/auth/calendar"
CAL_SCOPES = (CAL_READONLY_SCOPE, CAL_SCOPE, CAL_FULL_SCOPE)
CAL_WRITE_SCOPES = (CAL_SCOPE, CAL_FULL_SCOPE)
AUTH_URL = google_oauth.AUTH_URL
TOKEN_URL = google_oauth.TOKEN_URL
REVOKE_URL = google_oauth.REVOKE_URL
API = "https://gmail.googleapis.com/gmail/v1/users/me"
CALLBACK = google_oauth.CALLBACK
WORDS = ('receipt OR invoice OR "payment received" OR "payment confirmation" OR "your subscription" OR renewal OR renewed OR billing OR '
         '"order confirmation" OR 領収書 OR 請求 OR ご購入 OR お支払い OR 決済 OR 更新のお知らせ OR 収据 OR 收据 OR 账单 OR 订阅 OR 付款 OR 扣费 OR 续费 OR 发票 OR 支付成功')
FIRST_DAYS, CAP = 400, 600          # 收据：第一次往回看 400 天，一轮最多 600 封
ALL_DAYS, ALL_CAP = 90, 1500        # 全部信：第一次往回看 90 天，一轮最多 1500 封（垃圾、回收站、推广、社交不收）
KINDS = ("subscription", "one_time", "refund", "trial", "renewal_notice")
INFO_KINDS = ("receipt", "order", "shipping", "bill", "appointment", "deadline", "security", "account", "travel", "school", "work",
              "personal", "notice", "newsletter", "other")
PERIODS = ("week", "month", "year", "none")


MailError = google_oauth.GoogleOAuthError
ReauthError = google_oauth.GoogleReauthError
Client = google_oauth.Client
redirect_uri = google_oauth.redirect_uri


def query(after: datetime | None) -> str:
    when = f"after:{int(after.timestamp())}" if after else f"newer_than:{FIRST_DAYS}d"
    return f"{when} -in:spam -in:trash -in:drafts (category:purchases OR subject:({WORDS}))"


def query_all(after: datetime | None) -> str:
    when = f"after:{int(after.timestamp())}" if after else f"newer_than:{ALL_DAYS}d"
    return f"{when} -in:spam -in:trash -in:drafts"


load_client = google_oauth.load_client
save_client = google_oauth.save_client


PROVIDER = "gmail"


async def is_ours(conn: asyncpg.Connection, state: str) -> bool:
    """这个 state 是不是 Gmail 授权发起的（供 google_oauth 公共回调注册表分流）。"""
    if not state:
        return False
    prov = await conn.fetchval("SELECT provider FROM oauth_states WHERE state = $1", state)
    return prov == PROVIDER


async def start(conn: asyncpg.Connection, sealer: Sealer, settings: Settings, who: str) -> str:
    client = await load_client(conn, sealer)
    if client is None:
        raise MailError("先在设置页填 Google OAuth 客户端的 ID 和密钥")
    state = secrets.token_urlsafe(24)
    await conn.execute("DELETE FROM oauth_states WHERE created_at < now() - interval '15 minutes'")
    await conn.execute("INSERT INTO oauth_states(state, provider, created_by) VALUES ($1, 'gmail', $2)", state, who)
    return AUTH_URL + "?" + urlencode({"client_id": client.client_id, "redirect_uri": redirect_uri(settings), "response_type": "code", "scope": f"{SCOPE} {SEND_SCOPE} {MODIFY_SCOPE} {CAL_SCOPE}",
                                       "access_type": "offline", "prompt": "consent select_account", "include_granted_scopes": "false", "state": state})


_post_token = google_oauth.post_token


async def finish(conn: asyncpg.Connection, sealer: Sealer, settings: Settings, http: httpx.AsyncClient, code: str, state: str, who: str) -> str:
    row = await conn.fetchrow("DELETE FROM oauth_states WHERE state=$1 AND provider='gmail' AND created_at > now() - interval '15 minutes' RETURNING created_by", state)
    if row is None:
        raise MailError("授权过期了或不是从「人生」发起的，回设置页再点一次「连接 Gmail」")
    client = await load_client(conn, sealer)
    if client is None:
        raise MailError("客户端设置不见了")
    tok = await _post_token(http, {"code": code, "client_id": client.client_id, "client_secret": client.client_secret,
                                   "redirect_uri": redirect_uri(settings), "grant_type": "authorization_code"})
    granted = tok.get("scope", "")
    if SCOPE not in granted.split():
        raise MailError("Google 没给只读邮件的权限（同意页里那一项要勾上）")
    extra = [s for s in granted.split() if s not in (SCOPE, SEND_SCOPE, MODIFY_SCOPE) and ("mail.google.com" in s or "/auth/gmail." in s)]
    if extra:
        raise MailError("拿到的权限比要的多（只要「查看邮件」「代你发送邮件」「修改邮件」），不收；重新连接时别勾别的")
    if not tok.get("refresh_token"):
        raise MailError("Google 没给长期授权（refresh token）；到 Google 账号的「第三方应用」里移除「人生」后再连一次")
    try:
        r = await http.get(f"{API}/profile", headers={"Authorization": f"Bearer {tok['access_token']}"})
        email = r.json()["emailAddress"]
    except (httpx.HTTPError, KeyError, ValueError) as exc:
        raise MailError("读不到邮箱地址") from exc
    await conn.execute("""INSERT INTO mail_accounts(email, refresh_token, scope, connected_by) VALUES ($1, $2, $3, $4)
                          ON CONFLICT (email) DO UPDATE SET refresh_token=EXCLUDED.refresh_token, scope=EXCLUDED.scope, connected_by=EXCLUDED.connected_by,
                            connected_at=now(), last_error='', needs_reauth=false""", email, sealer.seal(tok["refresh_token"]), granted, who)
    return email


access_token = google_oauth.access_token


# 主邮箱（2026-11-11 用户定）：邮箱页默认看哪个、agent 不指定时搜哪个、新写的信默认从哪个发。
# 以前按「最早连上的 Gmail」算，而重新连接会把连接时间改成当下——当天用户重连两个 Gmail 之后，主邮箱变成了刚连的学校邮箱。
# 现在是一条明确的设置；没设过（或设的那个断开了）才退回「最早连的 Gmail，没有 Gmail 就最早连的别的邮箱」。
PRIMARY_KEY = "mail.primary"
PRIMARY_ORDER = "(email = $1) DESC, (kind = 'gmail') DESC, connected_at, email"
ACCOUNT_COLORS: tuple[str, ...] = ("amber", "sky", "emerald", "violet", "rose", "teal")


def account_badge(acct: Any, *, primary: bool = False) -> tuple[str, str]:
    """返回邮箱的短标签与色标键（amber/sky/emerald/violet/rose/teal），供聚合列表一眼辨认来源。"""
    email_addr = str(acct["email"] if isinstance(acct, dict) or hasattr(acct, "__getitem__") else acct or "").strip()
    kind = str((acct.get("kind") if isinstance(acct, dict) else acct["kind"]) if hasattr(acct, "__getitem__") else "gmail").lower()
    provider = str((acct.get("provider") if isinstance(acct, dict) else acct["provider"]) if hasattr(acct, "__getitem__") else "").lower()
    custom_label = str((acct.get("display_label") if isinstance(acct, dict) else (acct["display_label"] if "display_label" in acct else "")) if hasattr(acct, "__getitem__") else "").strip()
    custom_color = str((acct.get("color_tag") if isinstance(acct, dict) else (acct["color_tag"] if "color_tag" in acct else "")) if hasattr(acct, "__getitem__") else "").strip().lower()

    if custom_label:
        label = custom_label[:16]
    elif primary and kind == "gmail":
        label = "主"
    elif provider in ("qq", "163", "126"):
        label = provider.upper()
    elif provider == "icloud":
        label = "iCloud"
    elif provider == "yahoojp":
        label = "Yahoo"
    elif provider == "aliyun":
        label = "企业"
    else:
        local, _, dom = email_addr.lower().partition("@")
        if dom.endswith((".ac.jp", ".edu", ".edu.cn", "example.com")):
            label = "学校"
        elif dom in ("gmail.com", "googlemail.com"):
            label = (local.split(".")[0] or "Gmail")[:8]
        elif dom:
            label = dom.split(".")[0][:8]
        else:
            label = "邮箱"

    if custom_color in ACCOUNT_COLORS:
        color = custom_color
    elif primary:
        color = "amber"
    else:
        idx = int(hashlib.sha1(email_addr.lower().encode()).hexdigest()[:6], 16) % (len(ACCOUNT_COLORS) - 1) + 1
        color = ACCOUNT_COLORS[idx]
    return label, color


async def update_account_meta(conn: asyncpg.Connection, email: str, *, display_label: str | None = None, color_tag: str | None = None) -> dict[str, str]:
    row = await conn.fetchrow("SELECT email, display_label, color_tag FROM mail_accounts WHERE email=$1 OR email=lower($1) LIMIT 1", (email or "").strip())
    if row is None:
        raise MailError("没连这个邮箱")
    new_label = row["display_label"] if display_label is None else str(display_label).strip()[:16]
    new_color = row["color_tag"] if color_tag is None else str(color_tag).strip().lower()
    if new_color and new_color not in ACCOUNT_COLORS:
        raise MailError(f"色标只能是 {'、'.join(ACCOUNT_COLORS)} 或留空")
    await conn.execute("UPDATE mail_accounts SET display_label=$2, color_tag=$3 WHERE email=$1", row["email"], new_label, new_color)
    return {"email": row["email"], "display_label": new_label, "color_tag": new_color}


async def primary_setting(conn: asyncpg.Connection) -> str:
    return (await conn.fetchval("SELECT value FROM settings WHERE key=$1", PRIMARY_KEY)) or ""


async def set_primary(conn: asyncpg.Connection, email: str, who: str) -> str:
    row = await conn.fetchrow("SELECT email FROM mail_accounts WHERE email=$1 OR email=lower($1) LIMIT 1", (email or "").strip())
    if row is None:
        raise MailError("没连这个邮箱，不能设成主邮箱")
    await conn.execute("""INSERT INTO settings(key, value, updated_by) VALUES ($1, $2, $3)
                          ON CONFLICT (key) DO UPDATE SET value=EXCLUDED.value, updated_by=EXCLUDED.updated_by, updated_at=now()""", PRIMARY_KEY, row["email"], who)
    return row["email"]


async def disconnect(conn: asyncpg.Connection, sealer: Sealer, http: httpx.AsyncClient, email: str) -> bool:
    row = await conn.fetchrow("SELECT refresh_token, kind FROM mail_accounts WHERE email=$1", email)
    if row is None:
        return False
    if row["kind"] == "imap":  # 授权码在邮箱服务商那边作废（「人生」这边删掉）
        await conn.execute("DELETE FROM mail_accounts WHERE email=$1", email)
        return True
    try:
        await http.post(REVOKE_URL, data={"token": sealer.open(row["refresh_token"])})  # Google 那边也收回
    except httpx.HTTPError:
        log.warning("revoke %s failed", email)
    await conn.execute("DELETE FROM mail_accounts WHERE email=$1", email)  # 连带删掉暂存的邮件；抽出来的扣费记录留着
    return True


# ---------- 读邮件 ----------

def _b64(data: str) -> str:
    return base64.urlsafe_b64decode(data + "=" * (-len(data) % 4)).decode("utf-8", "replace")


def html_text(s: str) -> str:
    s = re.sub(r"(?is)<(script|style|head)[^>]*>.*?</\1>", " ", s)
    s = re.sub(r"(?i)<br\s*/?>|</(p|div|tr|li|h\d)>", "\n", s)
    s = re.sub(r"<[^>]+>", " ", s)
    s = html.unescape(s)
    s = re.sub(r"[ \t ​]+", " ", s)
    return re.sub(r"\n\s*\n+", "\n", s).strip()


def _parts(p: dict[str, Any]) -> list[dict[str, Any]]:
    out = [p]
    for c in p.get("parts") or []:
        out += _parts(c)
    return out


LONG_LINK_RE = mail_text_utils.LONG_LINK_RE
MAX_FULL, MAX_HTML, MAX_LINKS = 100_000, 300_000, 200
redact_links = mail_text_utils.redact_links


_URL_RE = re.compile(r"https?://[^\s<>\"'）」』】]+")
_TRAIL = ".,;:!?)]}>\"'，。；：！？、"


def _clean_url(url: str) -> str:
    url = html.unescape(url).strip()
    while url and url[-1] in _TRAIL and not (url[-1] == ")" and url.count("(") >= url.count(")")):
        url = url[:-1]
    return url


def extract_links(rich: str, text: str) -> list[dict[str, str]]:
    """信里完整的原始链接 [{label, url}]：先收 HTML 里 <a href> 的（标签字是链接文字），再收正文里裸写的网址。不截断，只给用户本人看。"""
    out: list[dict[str, str]] = []
    seen: set[str] = set()

    def add(label: str, url: str) -> None:
        url = _clean_url(url)
        if not url.lower().startswith(("http://", "https://")) or len(url) > 4000 or url in seen or len(out) >= MAX_LINKS:
            return
        try:
            host = urlparse(url).netloc
        except ValueError:
            # 畸形链接（如「http://[」开头的）urlparse 会抛错：跳过这一条。2026-11-14 起一封这样的信让每轮收信都崩，
            # 一天多没收进新信（hakoniwa-mail.service 一直 failed）
            return
        seen.add(url)
        label = re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", "", label or ""))).strip()
        out.append({"label": (label or host)[:120], "url": url})

    for m in re.finditer(r"(?is)<a\b[^>]*?href\s*=\s*(?:\"([^\"]*)\"|'([^']*)')[^>]*>(.*?)</a>", rich or ""):
        add(m.group(3), m.group(1) or m.group(2) or "")
    for m in _URL_RE.finditer(text or ""):
        add("", m.group(0))
    return out


def safe_html_info(src: str) -> tuple[str, bool]:
    """返回 (白名单净化且保留安全排版的 HTML, 是否含待按需加载的远程图片)。"""
    return mail_safety.sanitize_mail_html_info(src)


def safe_html(src: str) -> str:
    """去掉脚本等危险内容但保留安全排版的 HTML（只给用户本人在「看原信」里看）。"""
    return mail_safety.sanitize_mail_html(src)


def keep_links(s: str) -> str:
    """HTML 转文字前，把 <a href="…">字</a> 变成「字（链接）」，读信的人还能点。"""
    def sub(m: re.Match[str]) -> str:
        href, text = html.unescape(m.group(1)), re.sub(r"<[^>]+>", "", m.group(2)).strip()
        if not href.startswith(("http://", "https://")) or len(href) > 4000:
            return text
        return f"{text}（{href}）" if text and text != href else href
    return re.sub(r'(?is)<a\b[^>]*?href="([^"]+)"[^>]*>(.*?)</a>', sub, s)


decode_mail_bytes = mail_safety.decode_mail_bytes


def part_text(part: dict[str, Any]) -> str:
    data = (part.get("body") or {}).get("data")
    if not data:
        return ""
    ct = next((hd["value"] for hd in part.get("headers") or [] if hd["name"].lower() == "content-type"), "")
    m = re.search(r'charset="?([\w.-]+)', ct, re.I)
    raw = base64.urlsafe_b64decode(data + "=" * (-len(data) % 4))
    return decode_mail_bytes(raw, m.group(1) if m else "", prefer_utf8=True)


_format_attachments_note = mail_safety.format_attachments_note
_collect_imap_attachments = mail_safety.collect_imap_attachments
clean_list_id = mail_safety.clean_list_id
message_thread_root = mail_safety.message_thread_root
parse_list_unsubscribe = mail_safety.parse_list_unsubscribe
_collect_auth_headers_from_pairs = mail_safety.collect_auth_headers_from_pairs
parse_imap_id = mail_safety.parse_imap_id
parse_imap_id_full = mail_safety.parse_imap_id_full


def gmail_content(msg: dict[str, Any]) -> dict[str, Any]:
    """Gmail API 一封信的可读内容：text 完整正文（含附件清单，链接不动）、html 安全 HTML、links 完整链接、attachments 元数据。"""
    all_parts = _parts(msg.get("payload") or {})
    attachments: list[dict[str, Any]] = []
    for p in all_parts:
        hdrs = {hd["name"].lower(): hd["value"] for hd in p.get("headers") or []}
        cid = hdrs.get("content-id", "").strip().strip("<>")
        fname = str(p.get("filename") or "")[:180]
        if not fname:
            continue
        body_obj = p.get("body") or {}
        part_id = str(body_obj.get("attachmentId") or p.get("partId") or "")
        item: dict[str, Any] = {
            "name": fname,
            "type": str(p.get("mimeType") or "application/octet-stream"),
            "mime": str(p.get("mimeType") or "application/octet-stream"),
            "size": int(body_obj.get("size") or 0),
            "part_id": part_id,
        }
        if cid:
            item["cid"] = cid[:160]
        attachments.append(item)
    parts = [p for p in all_parts if not p.get("filename")]
    plain = [t for t in (part_text(p) for p in parts if p.get("mimeType") == "text/plain") if t.strip()]
    rich = [t for t in (part_text(p) for p in parts if p.get("mimeType") == "text/html") if t.strip()]
    if plain and (len(plain[0].strip()) > 40 or not rich):
        text = plain[0]
    elif rich:
        text = html_text(keep_links(rich[0]))
    else:
        text = html.unescape(msg.get("snippet", ""))
    att_note = _format_attachments_note(attachments)
    if att_note:
        text = (text or "").rstrip() + att_note
    src = rich[0] if rich else ""
    ics_text = ""
    for p in all_parts:
        mt = str(p.get("mimeType") or "").lower()
        fn = str(p.get("filename") or "").lower()
        if mt == "text/calendar" or fn.endswith(".ics"):
            raw_ics = part_text(p)
            if "BEGIN:VEVENT" in raw_ics.upper():
                ics_text = raw_ics[:200_000]
                break
    cleaned_html, has_remote = safe_html_info(src) if src else ("", False)
    return {"text": text, "html": cleaned_html, "has_remote_images": has_remote, "links": extract_links(src, text), "attachments": attachments, "ics": ics_text}


def imap_content(msg: Any) -> dict[str, Any]:
    """IMAP 一封信（email.message.EmailMessage）的可读内容，字段同 gmail_content（保留附件元数据与 part_id）。"""
    def content(part: Any) -> str:
        if part is None:
            return ""
        try:
            raw = part.get_payload(decode=True)
            if isinstance(raw, (bytes, bytearray)):
                return decode_mail_bytes(bytes(raw), part.get_content_charset(), prefer_utf8=False)
            val = part.get_content()
            return val if isinstance(val, str) else ""
        except (LookupError, ValueError, UnicodeError):
            return ""
    attachments = _collect_imap_attachments(msg)
    plain_part, rich_part = msg.get_body(preferencelist=("plain",)), msg.get_body(preferencelist=("html",))
    plain_t, rich_t = content(plain_part), content(rich_part)
    text = plain_t if (plain_part is not None and (len(plain_t.strip()) >= 40 or not rich_t.strip())) else (html_text(keep_links(rich_t)) if rich_t.strip() else plain_t)
    att_note = _format_attachments_note(attachments)
    if att_note:
        text = (text or "").rstrip() + att_note
    ics_text = mail_safety.extract_ics_from_email_msg(msg)
    cleaned_html, has_remote = safe_html_info(rich_t) if rich_t.strip() else ("", False)
    return {"text": text, "html": cleaned_html, "has_remote_images": has_remote, "links": extract_links(rich_t, text), "attachments": attachments, "ics": ics_text}


extract_order_ref = mail_text_utils.extract_order_ref


def parse_message(msg: dict[str, Any]) -> dict[str, Any]:
    payload = msg.get("payload") or {}
    raw_hdr_list = [(h.get("name", ""), h.get("value", "")) for h in (payload.get("headers") or [])]
    headers = {k.lower(): v for k, v in raw_hdr_list}
    c = gmail_content(msg)
    body = redact_links(c["text"])   # 给模型读的那份：长链接常带追踪参数和令牌，不留
    sender_name, sender = parseaddr(headers.get("from", ""))
    raw_labels = msg.get("labelIds")
    labels = set(raw_labels) if isinstance(raw_labels, list) else None
    unread = ("UNREAD" in labels) if labels is not None else None
    if labels is None or "INBOX" in labels:
        box = "inbox"
    elif "SPAM" in labels:
        box = "spam"
    elif "TRASH" in labels:
        box = "trash"
    elif "SENT" in labels:
        box = "sent"
        unread = False
    else:
        box = "archived"
    unsub_url, unsub_post = parse_list_unsubscribe(headers.get("list-unsubscribe", ""), headers.get("list-unsubscribe-post", ""))
    auth_headers = _collect_auth_headers_from_pairs(raw_hdr_list)
    rt_val = headers.get("reply-to", "")
    phish = None if box == "sent" else mail_safety.evaluate_phishing(
        sender_name=sender_name,
        sender_email=sender,
        reply_to_emails=[rt_val] if rt_val else [],
        raw_headers=auth_headers,
        body_html=c["html"],
        attachment_names=[str(a.get("name") or "") for a in (c.get("attachments") or [])],
    )
    return {"id": msg["id"], "received_at": datetime.fromtimestamp(int(msg.get("internalDate", "0")) / 1000, timezone.utc),
            "sender_domain": sender.rsplit("@", 1)[-1].lower() if "@" in sender else "", "subject": headers.get("subject", "")[:300], "body": body[:24000],
            "msgid": msg_hash(headers.get("message-id", "")), "sender": headers.get("from", "")[:300],
            "thread_id": str(msg.get("threadId") or "")[:200], "list_id": clean_list_id(headers.get("list-id", "")),
            "full_body": c["text"][:MAX_FULL], "html": c["html"], "has_remote_images": bool(c.get("has_remote_images")),
            "links": c["links"], "attachments": c["attachments"],
            "unread": unread, "box": box, "list_unsubscribe": unsub_url, "list_unsubscribe_post": unsub_post,
            "auth_headers": auth_headers, "security_level": (phish or {}).get("level", ""),
            "security_summary": (phish or {}).get("detail", "")[:400], "ics": c.get("ics", "")}


def msg_hash(message_id: str) -> str:
    m = (message_id or "").strip().strip("<>").lower()
    return hashlib.sha1(m.encode()).hexdigest() if m else ""


MONEY_RE = re.compile(r"(?:[¥￥$€£]\s?\d|\d[\d,.]*\s?(?:円|元|JPY|USD|CNY|RMB|EUR|HKD|GBP|TWD)\b|\b(?:JPY|USD|CNY|RMB|EUR|HKD|GBP|TWD)\s?\d|"
                      r"(?:合計|合计|总计|金額|金额|支払金額|お支払い金額|Total|Amount|Charged)[^\n]{0,24}\d)", re.I)
SUBJECT_RE = re.compile(r"receipt|invoice|payment|subscription|renew|billing|order|purchase|charged|領収|請求|購入|支払|決済|更新|注文|ご利用|収据|收据|账单|订阅|付款|扣费|续费|发票|支付|交易|充值|会员|订单", re.I)
SENDER_RE = re.compile(r"billing|invoice|receipt|payment|order|noreply@(?:apple|paypal|stripe|google|amazon)", re.I)


def has_money(text: str) -> bool:
    return bool(MONEY_RE.search(text or ""))


PACE = 0.12          # 两次取信之间歇一下：Gmail 每个用户每秒约 250 个额度单位，取一封 5 个，连着猛取会被限流（2026-11-07 第一次同步就撞上了）
MAX_WAIT = 60        # 被限流后最多等这么久再试
_sleep = anyio.sleep


def _rate_limited(r: httpx.Response) -> bool:
    if r.status_code == 429:
        return True
    if r.status_code != 403:
        return False
    try:
        errs = r.json().get("error", {}).get("errors", [])
    except ValueError:
        return False
    return any(e.get("reason") in ("rateLimitExceeded", "userRateLimitExceeded") for e in errs)


async def gmail_get(http: httpx.AsyncClient, url: str, params: dict[str, Any], headers: dict[str, str], tries: int = 5) -> httpx.Response:
    """GET Gmail；被限流就按 Retry-After 或 2、4、8… 秒等一会儿再试，试满 tries 次还不行就把最后那个响应交回去。"""
    r = await http.get(url, params=params, headers=headers)
    for k in range(1, tries):
        if not _rate_limited(r):
            break
        try:
            wait = float(r.headers.get("retry-after") or 0)
        except ValueError:
            wait = 0
        await _sleep(min(MAX_WAIT, wait or 2 ** k))
        r = await http.get(url, params=params, headers=headers)
    return r


SKIP_LABELS = {"TRASH", "DRAFT"}


@dataclass
class GmailDelta:
    added_ids: list[str]
    newest_history_id: str | None
    deleted_ids: set[str]
    box_updates: dict[str, str]
    unread_updates: dict[str, bool]


async def history_delta(http: httpx.AsyncClient, h: dict[str, str], start: str) -> GmailDelta | None:
    """按 historyId 增量同步新信 + 双向状态变化（归档/删除/标已读未读），同样 2 配额单位。
    startHistoryId 太旧 Gmail 回 404，返回 None 让调用方退回按时间搜一遍。"""
    added_ids: list[str] = []
    deleted_ids: set[str] = set()
    box_updates: dict[str, str] = {}
    unread_updates: dict[str, bool] = {}
    newest: str | None = None
    page = None
    while True:
        params: list[tuple[str, Any]] = [
            ("startHistoryId", start),
            ("maxResults", 500),
            ("historyTypes", "messageAdded"),
            ("historyTypes", "messageDeleted"),
            ("historyTypes", "labelAdded"),
            ("historyTypes", "labelRemoved"),
        ]
        if page:
            params.append(("pageToken", page))
        r = await gmail_get(http, f"{API}/history", params, h)  # type: ignore[arg-type]
        if r.status_code == 404:
            return None
        if r.status_code >= 400:
            raise MailError(f"Gmail history 返回 {r.status_code}：{r.text[:200]}")
        j = r.json()
        for rec in j.get("history") or []:
            for m in rec.get("messagesAdded") or []:
                msg = m.get("message") or {}
                mid = msg.get("id")
                lbls = set(msg.get("labelIds") or [])
                if mid and not (lbls & SKIP_LABELS) and mid not in added_ids:
                    added_ids.append(mid)
            for m in rec.get("messagesDeleted") or []:
                msg = m.get("message") or {}
                mid = msg.get("id")
                if mid:
                    deleted_ids.add(mid)
                    box_updates[mid] = "trash"
            for ev in rec.get("labelsAdded") or []:
                msg = ev.get("message") or {}
                mid = msg.get("id")
                if not mid:
                    continue
                added = set(ev.get("labelIds") or [])
                if "UNREAD" in added:
                    unread_updates[mid] = True
                if "TRASH" in added:
                    box_updates[mid] = "trash"
                elif "SPAM" in added:
                    box_updates[mid] = "spam"
                elif "INBOX" in added:
                    box_updates[mid] = "inbox"
                    deleted_ids.discard(mid)
            for ev in rec.get("labelsRemoved") or []:
                msg = ev.get("message") or {}
                mid = msg.get("id")
                if not mid:
                    continue
                removed = set(ev.get("labelIds") or [])
                cur_lbls = set(msg.get("labelIds") or [])
                if "UNREAD" in removed:
                    unread_updates[mid] = False
                if "TRASH" in removed:
                    box_updates[mid] = "inbox" if "INBOX" in cur_lbls else "archived"
                    deleted_ids.discard(mid)
                elif "INBOX" in removed and box_updates.get(mid) != "trash" and not (cur_lbls & {"TRASH", "SPAM"}):
                    box_updates[mid] = "archived"
        newest = str(j.get("historyId") or newest or "") or None
        page = j.get("nextPageToken")
        if not page:
            return GmailDelta(added_ids, newest, deleted_ids, box_updates, unread_updates)


async def history_ids(http: httpx.AsyncClient, h: dict[str, str], start: str) -> tuple[list[str], str | None] | None:
    """兼容旧调用方：只返回 (新信 id, 最新 historyId)。"""
    d = await history_delta(http, h, start)
    return (d.added_ids, d.newest_history_id) if d is not None else None


async def _apply_gmail_delta(conn: asyncpg.Connection, account: str, delta: GmailDelta) -> None:
    """把 Gmail 远端的已读/归档/删除变化写回本地 mail_messages（同时顺手同步未读标志）。"""
    for target_box in ("trash", "spam", "archived", "inbox", "sent"):
        mids = [mid for mid, bx in delta.box_updates.items() if bx == target_box]
        if mids:
            await conn.execute(
                "UPDATE mail_messages SET box=$2 WHERE account=$1 AND id = ANY($3::text[])",
                account, target_box, mids,
            )
    for flag in (True, False):
        mids = [mid for mid, u in delta.unread_updates.items() if u is flag]
        if mids:
            await conn.execute(
                "UPDATE mail_messages SET unread=$2 WHERE account=$1 AND id = ANY($3::text[])",
                account, flag, mids,
            )


async def profile_history_id(http: httpx.AsyncClient, h: dict[str, str]) -> str | None:
    r = await gmail_get(http, f"{API}/profile", {}, h)
    return str(r.json().get("historyId") or "") or None if r.status_code < 400 else None


async def sync_account(conn: asyncpg.Connection, sealer: Sealer, http: httpx.AsyncClient, client: Client, acct: asyncpg.Record) -> int:
    """有 historyId 就按它增量拿新信并双向同步已读/归档/删除；没有（第一次、或太旧过期）就按关键词和时间找一遍，顺便记下当前的 historyId。
    有没取到的（限流、临时出错）就不往前挪同步进度和 historyId，下一轮同样的范围再找一遍，见过的跳过，只补没取到的。"""
    started = datetime.now(timezone.utc)
    token = await access_token(http, client, sealer.open(acct["refresh_token"]))
    h = {"Authorization": f"Bearer {token}"}
    ids: list[str] = []
    new_hid: str | None = None
    delta = await history_delta(http, h, acct["history_id"]) if acct["history_id"] else None
    if delta is not None:
        ids, new_hid = delta.added_ids, delta.newest_history_id or acct["history_id"]
        await _apply_gmail_delta(conn, acct["email"], delta)
    else:
        since = acct["last_sync"] - timedelta(days=2) if acct["last_sync"] else None  # 往回多看两天，不漏
        spam_q = f"after:{int(since.timestamp())} in:spam" if since else f"newer_than:{ALL_DAYS}d in:spam"
        for q, cap, inc_spam in (
            (query(since), CAP, False),
            (query_all(since), ALL_CAP, False),
            (spam_q, 60, True),
        ):   # 收据（往回久一点）+ 全部信 + 垃圾箱回补（防 historyId 过期漏垃圾箱）
            got: list[str] = []
            page = None
            while len(got) < cap:
                params: dict[str, Any] = {"q": q, "maxResults": 100}
                if inc_spam:
                    params["includeSpamTrash"] = "true"
                if page:
                    params["pageToken"] = page
                r = await gmail_get(http, f"{API}/messages", params, h)
                if r.status_code >= 400:
                    raise MailError(f"Gmail 返回 {r.status_code}：{r.text[:200]}")
                j = r.json()
                got += [m["id"] for m in j.get("messages") or []]
                page = j.get("nextPageToken")
                if not page:
                    break
            ids += [i for i in got[:cap] if i not in ids]
        new_hid = await profile_history_id(http, h)
    CAP_TOTAL = CAP + ALL_CAP
    known = {r["id"] for r in await conn.fetch("SELECT id FROM mail_messages WHERE id = ANY($1::text[])", ids)}
    new = 0
    unseen = [mid for mid in dict.fromkeys(ids) if mid not in known]
    missed = 0
    for offset, mid in enumerate(unseen):
        if new + missed >= CAP_TOTAL:
            missed += len(unseen) - offset
            break
        await _sleep(PACE)
        r = await gmail_get(http, f"{API}/messages/{mid}", {"format": "full"}, h)
        if r.status_code == 404:
            # 信在 Gmail 里已经删了（history 里还记着它「到过」）：再取也是 404，不算没取到。
            # 2026-11-16 user.example.com 卡在一封已删的信上 11 个多小时，每轮都「还有 1 封没取到」，进度一直不挪
            continue
        if r.status_code >= 400:
            missed += 1
            if _rate_limited(r):  # 等过几轮还是限流：这一轮先停，剩下的下次再取
                missed += len(unseen) - offset - 1
                break
            continue
        m = parse_message(r.json())
        await _store(conn, sealer, acct["email"], m)
        new += 1
    if missed:
        await conn.execute("UPDATE mail_accounts SET last_error=$2, messages_seen=messages_seen+$3 WHERE email=$1", acct["email"],
                           f"还有 {missed} 封没取到（Gmail 限流或临时出错），下一轮接着取", new)
    else:
        await conn.execute("UPDATE mail_accounts SET last_sync=$2, last_error='', messages_seen=messages_seen+$3, history_id=coalesce($4, history_id) WHERE email=$1",
                           acct["email"], started, new, new_hid)
    return new


def seal_links(sealer: Sealer, links: list[dict[str, str]]) -> list[str]:
    """链接里常带登录令牌：每条 {label, url} 序列化后单独加密，数据库里的 jsonb 数组只有密文。"""
    return [sealer.seal(json.dumps({"label": str(x.get("label") or "")[:120], "url": str(x.get("url") or "")}, ensure_ascii=False))
            for x in (links or [])[:MAX_LINKS] if x.get("url")]


def open_links(sealer: Sealer, stored: Any) -> list[dict[str, str]]:
    out: list[dict[str, str]] = []
    for blob in stored or []:
        try:
            x = json.loads(sealer.open(blob))
        except (ValueError, TypeError):
            continue
        if isinstance(x, dict) and x.get("url"):
            out.append({"label": str(x.get("label") or ""), "url": str(x["url"])})
    return out


def _seal_attachments(sealer: Sealer, items: list[dict[str, Any]]) -> str:
    if not items:
        return ""
    clean = [
        {
            "part_id": str(a.get("part_id") or "")[:120],
            "name": str(a.get("name") or "")[:180],
            "type": str(a.get("type") or a.get("mime") or "application/octet-stream")[:120],
            "size": int(a.get("size") or 0),
            **({"cid": str(a["cid"])[:160]} if a.get("cid") else {}),
        }
        for a in items[:24]
        if a.get("name") or a.get("cid")
    ]
    return sealer.seal(json.dumps(clean, ensure_ascii=False)) if clean else ""


async def _store(conn: asyncpg.Connection, sealer: Sealer, account: str, m: dict[str, Any]) -> None:
    box = m.get("box") if m.get("box") in ("inbox", "archived", "trash", "sent", "spam") else "inbox"
    blob = " ".join(p for p in (m.get("subject") or "", m.get("sender") or "", (m.get("body") or m.get("full_body") or "")[:6000]) if p)
    search_tokens = sealer.blind_tokens(blob, max_tokens=512) if sealer.ready and blob else []
    init_status = "skip" if box in ("spam", "sent", "trash") else "new"
    await conn.execute("""INSERT INTO mail_messages(
                            id, account, received_at, sender_domain, subject, body, msgid, sender,
                            sealed_body, sealed_html, sealed_links, sealed_attachments, has_remote_images,
                            thread_id, list_id, unread, box, list_unsubscribe, list_unsubscribe_post, search_tokens,
                            sealed_auth_headers, security_level, security_summary, sealed_ics, status
                          )
                          VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12, $13, $14, $15, $16, $17, $18, $19, $20, $21, $22, $23, $24, $25)
                          ON CONFLICT (id) DO UPDATE SET
                            unread = COALESCE(EXCLUDED.unread, mail_messages.unread),
                            box = EXCLUDED.box,
                            security_level = CASE WHEN mail_messages.security_level = '' THEN EXCLUDED.security_level ELSE mail_messages.security_level END,
                            security_summary = CASE WHEN mail_messages.security_summary = '' THEN EXCLUDED.security_summary ELSE mail_messages.security_summary END
                          WHERE mail_messages.box IN ('sent', 'spam')""",
                       m["id"], account, m["received_at"], m["sender_domain"], sealer.seal(m["subject"]), sealer.seal(m["body"]),
                       m.get("msgid", ""), sealer.seal(m.get("sender", "")),
                       sealer.seal(m.get("full_body", "")), sealer.seal(m.get("html", "")), seal_links(sealer, m.get("links") or []),
                       _seal_attachments(sealer, m.get("attachments") or []), bool(m.get("has_remote_images")),
                       (m.get("thread_id") or "")[:200], (m.get("list_id") or "")[:200],
                       m.get("unread"), box, str(m.get("list_unsubscribe") or "")[:500], bool(m.get("list_unsubscribe_post")),
                       search_tokens,
                       sealer.seal(m.get("auth_headers", "")) if m.get("auth_headers") else "",
                       str(m.get("security_level") or "")[:20],
                       str(m.get("security_summary") or "")[:400],
                       sealer.seal(m.get("ics", "")) if m.get("ics") else "",
                       init_status)


async def save_original(
    conn: asyncpg.Connection, sealer: Sealer, msg_id: str, text: str, html_safe: str, links: list[dict[str, str]],
    *, attachments: list[dict[str, Any]] | None = None, has_remote_images: bool = False, overwrite: bool = False,
) -> None:
    """历史上清空了原文的信回源补存；overwrite=True 用于修复旧乱码正文。"""
    args = (msg_id, sealer.seal(text[:MAX_FULL]), sealer.seal(html_safe), seal_links(sealer, links),
            _seal_attachments(sealer, attachments or []), bool(has_remote_images))
    if overwrite:
        await conn.execute(
            "UPDATE mail_messages SET body=$7, sealed_body=$2, sealed_html=$3, sealed_links=$4, "
            "sealed_attachments=CASE WHEN sealed_attachments = '' THEN $5 ELSE sealed_attachments END, "
            "has_remote_images=has_remote_images OR $6 WHERE id=$1",
            *args, sealer.seal(redact_links(text)[:24000]),
        )
        return
    await conn.execute(
        "UPDATE mail_messages SET sealed_body=$2, sealed_html=$3, sealed_links=$4, "
        "sealed_attachments=CASE WHEN sealed_attachments = '' THEN $5 ELSE sealed_attachments END, "
        "has_remote_images=has_remote_images OR $6 WHERE id=$1 AND sealed_body = ''",
        *args,
    )


# ---------- Gmail 以外的邮箱（QQ、163、iCloud……）：授权码登录。收信走 IMAP（只读打开收件箱，取信不标已读），发信走同一个授权码的 SMTP ----------

IMAP_PROVIDERS: dict[str, dict[str, Any]] = {
    "qq": {"label": "QQ 邮箱", "host": "imap.qq.com", "how": "QQ 邮箱网页版 → 设置 → 账号与安全 → 安全设置 → 开启「IMAP/SMTP 服务」→ 生成授权码"},
    "163": {"label": "163 邮箱", "host": "imap.163.com", "how": "163 邮箱网页版 → 设置 → POP3/SMTP/IMAP → 开启 IMAP → 新增授权密码"},
    "126": {"label": "126 邮箱", "host": "imap.126.com", "how": "126 邮箱网页版 → 设置 → POP3/SMTP/IMAP → 开启 IMAP → 新增授权密码"},
    "icloud": {"label": "iCloud 邮件", "host": "imap.mail.me.com", "how": "account.apple.com → 登录与安全 → 页面最底下的「App 专用密码」（日文界面叫「アプリ用パスワード」）→ 生成；邮箱填 @icloud.com 的地址"},
    "yahoojp": {"label": "Yahoo! JAPAN メール", "host": "imap.mail.yahoo.co.jp", "how": "Yahoo!メール → 設定 → IMAP/POP/SMTPアクセス → 「Yahoo! JAPAN公式サービス以外からのアクセスも有効にする」"},
    "aliyun": {"label": "阿里云企业邮箱", "host": "imap.qiye.aliyun.com", "how": "企业邮箱网页版 → 设置 → 账户与安全 → 客户端专用密码（没开二次验证的话直接用登录密码）"},
    "custom": {"label": "其他（自己填服务器）", "host": "", "how": "填邮箱服务商给的 IMAP 服务器和端口（一般是 993），密码用授权码或应用专用密码"},
}
# 发信（2026-11-11 用户要求：Gmail 以外的邮箱也要能看、能收、能发）：同一个授权码登录 SMTP。465 端口直接 SSL，其余端口先 STARTTLS。
SMTP_SERVERS: dict[str, tuple[str, int]] = {
    "qq": ("smtp.qq.com", 465), "163": ("smtp.163.com", 465), "126": ("smtp.126.com", 465), "icloud": ("smtp.mail.me.com", 587),
    "yahoojp": ("smtp.mail.yahoo.co.jp", 465), "aliyun": ("smtp.qiye.aliyun.com", 465),
}
APPEND_SENT = frozenset({"icloud", "yahoojp", "aliyun", "custom"})   # 这几家用 SMTP 发的信不会自己进「已发送」，发完存一份进去；QQ、网易自己会存
IMAP_ALL_DAYS, IMAP_BACKFILL_CAP = 30, 300   # 全部信：第一次往回看 30 天；以前只收收据的老账号补收一次，最多 300 封
LIST_WINDOW = 400                             # 服务器不会搜正文时，在最近这么多封的标题和发件人里找
_MONTHS = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")


def _hdr(v: str | None) -> str:
    try:
        return "".join(decode_mail_bytes(c, e, prefer_utf8=False) if isinstance(c, bytes) else str(c) for c, e in decode_header(v or ""))
    except (UnicodeError, LookupError, ValueError):
        return v or ""


def _imap_login(host: str, port: int, user: str, password: str) -> imaplib.IMAP4_SSL:
    M = imaplib.IMAP4_SSL(host, port, timeout=30)
    M.login(user, password)
    try:  # 网易要先报 ID，不然拒绝「不安全登录」
        imaplib.Commands.setdefault("ID", ("NONAUTH", "AUTH", "SELECTED"))
        M._simple_command("ID", '("name" "alife" "version" "1.0" "vendor" "alife")')  # noqa: SLF001
    except imaplib.IMAP4.error:
        pass
    return M


def imap_test(host: str, port: int, user: str, password: str) -> int:
    """登录并只读打开收件箱，返回收件箱里的邮件数。"""
    M = _imap_login(host, port, user, password)
    try:
        typ, data = M.select("INBOX", readonly=True)
        if typ != "OK":
            raise MailError(f"打不开收件箱：{data}")
        return int(data[0] or 0)
    finally:
        try:
            M.logout()
        except Exception:  # noqa: BLE001
            pass


def _imap_date(d: Any) -> str:
    return f"{d.day:02d}-{_MONTHS[d.month - 1]}-{d.year}"


def _imap_rows(rows: Any) -> list[tuple[bytes, bytes]]:
    """FETCH 的回应是 [(前半, 字面量), 后半, …]：UID、FLAGS 有的服务器放在字面量前面，有的放在后面，拼起来再找。"""
    rows, out = list(rows or []), []
    for i, row in enumerate(rows):
        if isinstance(row, tuple):
            tail = rows[i + 1] if i + 1 < len(rows) and isinstance(rows[i + 1], bytes) else b""
            out.append((row[0] + b" " + tail, row[1]))
    return out


def _when(value: str | None) -> datetime:
    try:
        when = parsedate_to_datetime(value) if value else datetime.now(timezone.utc)
        return when if when.tzinfo else when.replace(tzinfo=timezone.utc)
    except (TypeError, ValueError):
        return datetime.now(timezone.utc)


IMAP_RETRY_DELAY = 1.0  # 跨境 IMAP 偶发瞬时超时/断连重试间隔（秒）
_IMAP_TRANSIENT_ERRORS = (TimeoutError, ConnectionResetError, ConnectionAbortedError, BrokenPipeError, EOFError, imaplib.IMAP4.abort)


def _imap_fetch_and_reconcile(
    host: str,
    port: int,
    user: str,
    password: str,
    cursor: str,
    account: str,
    backfill: bool = False,
    reconcile_uids_by_uv: dict[str, list[int]] | None = None,
    extra_cursors: dict[str, str] | None = None,
) -> tuple[list[dict[str, Any]], str, dict[int, bool], set[int], str]:
    """在同一条只读 INBOX 连接上拉取新信并顺手对账已有邮件的 \\Seen 与移出状态（零额外登录握手）。"""
    M = _imap_login(host, port, user, password)
    try:
        typ, data = M.select("INBOX", readonly=True)
        if typ != "OK":
            raise MailError(f"打不开收件箱：{data}")
        uv = (M.untagged_responses.get("UIDVALIDITY") or [b"0"])[0].decode()
        old_uv, _, old_uid = cursor.partition(":")
        incremental = old_uv == uv and old_uid.isdigit()
        recent = datetime.now(timezone.utc) - timedelta(days=IMAP_ALL_DAYS)
        if incremental:
            typ, data = M.uid("search", None, f"UID {int(old_uid) + 1}:*")
            floor = int(old_uid)
        else:
            typ, data = M.uid("search", None, "SINCE", _imap_date(clock.today() - timedelta(days=FIRST_DAYS)))   # 用户时区的今天（规范 4）
            floor = 0
        uids = [int(x) for x in (data[0] or b"").split() if int(x) > floor][-3000:]
        older: set[int] = set()
        if backfill and incremental:
            typ, data = M.uid("search", None, "SINCE", _imap_date(recent.date()))
            older = set(sorted(int(x) for x in (data[0] or b"").split() if int(x) <= floor)[-IMAP_BACKFILL_CAP:])
            uids = sorted(older) + uids
        found: list[dict[str, Any]] = []
        candidates: list[tuple[int, str, str, datetime, str, bool]] = []
        for i in range(0, len(uids), 200):
            chunk = ",".join(str(u) for u in uids[i:i + 200])
            typ, rows = M.uid("fetch", chunk, "(FLAGS BODY.PEEK[HEADER.FIELDS (FROM SUBJECT DATE MESSAGE-ID)])")
            for meta, head in _imap_rows(rows):
                m = re.search(rb"UID (\d+)", meta)
                if not m:
                    continue
                uid = int(m.group(1))
                h = _email.message_from_bytes(head)
                subject, sender = _hdr(h.get("Subject")), parseaddr(_hdr(h.get("From")))[1]
                when = _when(h.get("Date"))
                receipt = bool(SUBJECT_RE.search(subject) or SENDER_RE.search(sender))
                if uid in older:
                    if receipt or when < recent:   # 游标之前像收据的早就收过了；太旧的不补
                        continue
                elif not (incremental or receipt or when >= recent):
                    continue
                candidates.append((uid, subject, sender, when, h.get("Message-ID", ""), b"\\Seen" not in meta))
        candidates.sort(key=lambda x: x[0])
        capped = len(candidates) > CAP
        batch_cands = candidates[:CAP]
        cursor_uid = floor
        hit_failure = False
        for uid, subject, sender, when, message_id, is_unread in batch_cands:
            typ, rows = M.uid("fetch", str(uid), "(BODY.PEEK[])")
            raw = next((r[1] for r in rows or [] if isinstance(r, tuple)), None)
            if raw is None:
                hit_failure = True
                continue
            msg = _email.message_from_bytes(raw, policy=_email.policy.default)
            c = imap_content(msg)
            unsub_url, unsub_post = parse_list_unsubscribe(_hdr(msg.get("List-Unsubscribe")), _hdr(msg.get("List-Unsubscribe-Post")))
            auth_headers = _collect_auth_headers_from_pairs([(k, _hdr(str(v))) for k, v in msg.items()])
            s_name, s_addr = parseaddr(_hdr(msg.get("From")))
            rt_val = _hdr(msg.get("Reply-To"))
            phish = mail_safety.evaluate_phishing(
                sender_name=s_name, sender_email=s_addr or sender,
                reply_to_emails=[rt_val] if rt_val else [], raw_headers=auth_headers,
                body_html=c["html"], attachment_names=[str(a.get("name") or "") for a in (c.get("attachments") or [])],
            )
            found.append({"id": f"imap:{account}:{uv}:{uid}", "received_at": when, "sender_domain": sender.rsplit("@", 1)[-1].lower() if "@" in sender else "",
                          "subject": subject[:300], "body": redact_links(c["text"])[:24000], "msgid": msg_hash(message_id), "sender": _hdr(msg.get("From"))[:300],
                          "thread_id": message_thread_root(msg), "list_id": clean_list_id(_hdr(msg.get("List-Id"))),
                          "full_body": c["text"][:MAX_FULL], "html": c["html"], "has_remote_images": bool(c.get("has_remote_images")),
                          "links": c["links"], "attachments": c["attachments"],
                          "unread": is_unread, "box": "inbox", "list_unsubscribe": unsub_url, "list_unsubscribe_post": unsub_post,
                          "auth_headers": auth_headers, "security_level": (phish or {}).get("level", ""),
                          "security_summary": (phish or {}).get("detail", "")[:400], "ics": c.get("ics", "")})
            if not hit_failure:
                cursor_uid = max(cursor_uid, uid)
        if not capped and not hit_failure:
            cursor_uid = max([*uids, floor])
        unread_map: dict[int, bool] = {}
        vanished: set[int] = set()
        modseq = ""
        inbox_uids = (reconcile_uids_by_uv or {}).get(uv) if uv and uv != "0" else None
        if inbox_uids:
            try:
                unread_map, vanished, modseq = _imap_reconcile_on_conn(M, uv, inbox_uids)
            except (imaplib.IMAP4.error, OSError):
                unread_map, vanished, modseq = {}, set(), ""
        # 同连接增量拉取已发送与垃圾箱（OM-5：按文件夹独立 UID 游标 + 真实 FLAGS + 垃圾箱反钓鱼）
        try:
            fmap = mail_safety.discover_imap_folders(M)
            since_7d = _imap_date(clock.today() - timedelta(days=7))
            ec = extra_cursors if extra_cursors is not None else {}
            for role, box_name, first_lim in (("sent", "sent", 40), ("junk", "spam", 30)):
                fname = fmap.get(role)
                if not fname or M.select(fname, readonly=True)[0] != "OK":
                    continue
                fuv = (M.untagged_responses.get("UIDVALIDITY") or [b"0"])[0].decode()
                prev_cur = str(ec.get(box_name) or "")
                prev_uv, _, prev_uid_s = prev_cur.partition(":")
                prev_uid = int(prev_uid_s) if prev_uv == fuv and prev_uid_s.isdigit() else 0
                if prev_uid > 0:
                    t2, d2 = M.uid("search", None, "UID", f"{prev_uid + 1}:*")
                    cand_uids = [int(x) for x in (d2[0] or b"").split() if x.isdigit() and int(x) > prev_uid] if t2 == "OK" else []
                    cand_uids = sorted(cand_uids)[:60]
                else:
                    t2, d2 = M.uid("search", None, "SINCE", since_7d)
                    cand_uids = sorted([int(x) for x in (d2[0] or b"").split() if x.isdigit()])[-first_lim:] if t2 == "OK" else []
                max_seen_uid = prev_uid
                for auid in cand_uids:
                    _, rf = M.uid("fetch", str(auid), "(FLAGS BODY.PEEK[])")
                    ameta, araw = next(((r[0], r[1]) for r in (rf or []) if isinstance(r, tuple)), (b"", None))
                    if araw is None:
                        continue
                    max_seen_uid = max(max_seen_uid, auid)
                    a_unread = (b"\\Seen" not in ameta) if (isinstance(ameta, bytes) and b"FLAGS" in ameta) else (box_name != "sent")
                    amsg = _email.message_from_bytes(araw, policy=_email.policy.default)
                    ac, afrom = imap_content(amsg), _hdr(amsg.get("From"))
                    as_name, as_addr = parseaddr(afrom)
                    asender = as_addr
                    a_auth = _collect_auth_headers_from_pairs([(k, _hdr(str(v))) for k, v in amsg.items()])
                    a_rt = _hdr(amsg.get("Reply-To"))
                    a_phish = (
                        mail_safety.evaluate_phishing(
                            sender_name=as_name,
                            sender_email=as_addr,
                            reply_to_emails=[a_rt] if a_rt else [],
                            raw_headers=a_auth,
                            body_html=ac["html"],
                            attachment_names=[str(a.get("name") or "") for a in (ac.get("attachments") or [])],
                        )
                        if box_name == "spam"
                        else None
                    )
                    found.append({"id": f"imapf:{box_name}:{account}:{fuv}:{auid}", "received_at": _when(amsg.get("Date")),
                                  "sender_domain": asender.rsplit("@", 1)[-1].lower() if "@" in asender else "",
                                  "subject": _hdr(amsg.get("Subject"))[:300], "body": redact_links(ac["text"])[:24000],
                                  "msgid": msg_hash(amsg.get("Message-ID", "")), "sender": afrom[:300],
                                  "thread_id": message_thread_root(amsg), "list_id": clean_list_id(_hdr(amsg.get("List-Id"))),
                                  "full_body": ac["text"][:MAX_FULL], "html": ac["html"], "has_remote_images": bool(ac.get("has_remote_images")),
                                  "links": ac["links"], "attachments": ac["attachments"], "ics": ac.get("ics", ""),
                                  "auth_headers": a_auth, "security_level": (a_phish or {}).get("level", ""),
                                  "security_summary": (a_phish or {}).get("detail", "")[:400],
                                  "unread": a_unread, "box": box_name, "list_unsubscribe": "", "list_unsubscribe_post": False})
                if max_seen_uid > 0:
                    ec[box_name] = f"{fuv}:{max_seen_uid}"
        except (imaplib.IMAP4.error, OSError):
            pass
        return found, f"{uv}:{cursor_uid}", unread_map, vanished, modseq
    finally:
        try:
            M.logout()
        except Exception:  # noqa: BLE001
            pass


def imap_fetch(host: str, port: int, user: str, password: str, cursor: str, account: str, backfill: bool = False) -> tuple[list[dict[str, Any]], str]:
    """读新邮件：先只取邮件头，再取全文。全程 BODY.PEEK，不改已读状态。返回（邮件，新游标）。
    接着上次的游标收时，新来的信全收（2026-11-11 起，和 Gmail 一样，不再只收收据）。第一次连：像收据的往回看 FIRST_DAYS 天，别的信只看最近 IMAP_ALL_DAYS 天。
    backfill：以前只收收据的老账号，把游标之前最近 IMAP_ALL_DAYS 天里不像收据的信补收一次。"""
    found, next_cursor, _, _, _ = _imap_fetch_and_reconcile(host, port, user, password, cursor, account, backfill=backfill)
    return found, next_cursor


def select_imap_folder(
    M: Any,
    folder_role: str,
    uidvalidity: str,
    *,
    readonly: bool = True,
    folder_map: dict[str, str] | None = None,
) -> tuple[dict[str, str], str]:
    return mail_safety.select_imap_folder(
        M, folder_role, uidvalidity, readonly=readonly, folder_map=folder_map, error_cls=MailError
    )


def imap_fetch_one(
    host: str,
    port: int,
    user: str,
    password: str,
    uidvalidity: str,
    uid: int,
    *,
    folder_role: str = "inbox",
    folder_map: dict[str, str] | None = None,
) -> dict[str, Any]:
    """按 UID 把一封信的原文取回来（只读打开对应目录，BODY.PEEK 不改已读）。UIDVALIDITY 变了说明目录重建过。"""
    M = _imap_login(host, port, user, password)
    try:
        select_imap_folder(M, folder_role, uidvalidity, readonly=True, folder_map=folder_map)
        typ, rows = M.uid("fetch", str(uid), "(BODY.PEEK[])")
        raw = next((r[1] for r in rows or [] if isinstance(r, tuple)), None)
        if raw is None:
            raise MailError("邮箱里没有这封（可能删了）")
        msg = _email.message_from_bytes(raw, policy=_email.policy.default)
        c = imap_content(msg)
        return {"text": c["text"], "html": c["html"], "has_remote_images": bool(c.get("has_remote_images")), "links": c["links"],
                "subject": _hdr(msg.get("Subject")), "from": _hdr(msg.get("From")),
                "to": _hdr(msg.get("To")), "cc": _hdr(msg.get("Cc")), "message_id": msg.get("Message-ID", "") or "",
                "references": " ".join(str(msg.get("References", "") or "").split()), "reply_to": _hdr(msg.get("Reply-To")),
                "date": _when(msg.get("Date")).isoformat() if msg.get("Date") else None, "attachments": c["attachments"]}
    finally:
        try:
            M.logout()
        except Exception:  # noqa: BLE001
            pass


def imap_list(host: str, port: int, user: str, password: str, account: str, q: str = "", limit: int = 25, before: int = 0) -> dict[str, Any]:
    """收件箱里的信，新的在前（只读打开，BODY.PEEK 不改已读）。q 不空就搜：先让服务器搜全文，服务器不会搜（有的不认中文、有的不支持 TEXT）
    就在最近 LIST_WINDOW 封的标题和发件人里找。before 是翻页用的：只要 UID 比它小的。返回 {messages, next_page}，字段和 Gmail 的列表一样。"""
    limit = max(1, min(int(limit or 25), 50))
    if any(ch in (q or "") for ch in ("\r", "\n", "\x00")):
        raise MailError("检索词不合法")
    q = (q or "").strip()[:200]
    M = _imap_login(host, port, user, password)
    try:
        typ, data = M.select("INBOX", readonly=True)
        if typ != "OK":
            raise MailError(f"打不开收件箱：{data}")
        uv = (M.untagged_responses.get("UIDVALIDITY") or [b"0"])[0].decode()
        uids: list[int] | None = None
        if q:
            try:
                if q.isascii():
                    typ, data = M.uid("search", None, "TEXT", '"' + q.replace("\\", "\\\\").replace('"', '\\"') + '"')
                else:
                    M.literal = q.encode("utf-8")
                    typ, data = M.uid("search", "CHARSET", "UTF-8", "TEXT")
                if typ == "OK":
                    uids = [int(x) for x in (data[0] or b"").split()]
            except imaplib.IMAP4.error:
                uids = None
        local = bool(q) and uids is None
        if uids is None:
            typ, data = M.uid("search", None, "ALL")
            uids = [int(x) for x in (data[0] or b"").split()]
        uids = sorted(u for u in uids if not before or u < before)
        window = uids[-LIST_WINDOW:] if local else uids[-limit:]
        found: list[dict[str, Any]] = []
        for i in range(0, len(window), 200):
            typ, rows = M.uid("fetch", ",".join(str(u) for u in window[i:i + 200]), "(FLAGS BODY.PEEK[HEADER.FIELDS (FROM TO SUBJECT DATE MESSAGE-ID REFERENCES IN-REPLY-TO LIST-ID)])")
            for meta, head in _imap_rows(rows):
                m = re.search(rb"UID (\d+)", meta)
                if not m:
                    continue
                h = _email.message_from_bytes(head)
                sender = _hdr(h.get("From"))
                name, addr = parseaddr(sender)
                found.append({"id": f"imap:{account}:{uv}:{int(m.group(1))}", "uid": int(m.group(1)), "thread_id": message_thread_root(h), "from": sender, "from_name": name or addr,
                              "from_addr": addr.lower(), "to": _hdr(h.get("To")), "subject": _hdr(h.get("Subject")) or "（无主题）",
                              "date": _when(h.get("Date")).isoformat() if h.get("Date") else None, "snippet": "",
                              "unread": b"\\Seen" not in meta, "labels": ["收件箱"]})
        found.sort(key=lambda x: -x["uid"])
        if local:
            needle = q.casefold()
            found = [x for x in found if needle in f"{x['subject']} {x['from']}".casefold()]
        page = found[:limit]
        more = len(found) > limit or (not local and len(uids) > len(window)) or (local and len(uids) > len(window) and len(page) == limit)
        next_page = str(page[-1]["uid"]) if page and more else None
        for x in page:
            x.pop("uid", None)
        return {"messages": page, "next_page": next_page, "estimate": None if local else len(uids)}
    finally:
        try:
            M.logout()
        except Exception:  # noqa: BLE001
            pass


class SendUnsure(MailError):
    """发信断在半路：说不准发出去没有。"""


def smtp_server(acct: Any) -> tuple[str, int]:
    """这个邮箱发信用的服务器。认识的服务商查表；自己填服务器的，把 imap. 换成 smtp.、走 465。"""
    if acct["provider"] in SMTP_SERVERS:
        return SMTP_SERVERS[acct["provider"]]
    host = acct["imap_host"] or ""
    return (("smtp." + host[5:]) if host.startswith("imap.") else host), 465


def _smtp_connect(host: str, port: int) -> smtplib.SMTP:
    if port == 465:
        return smtplib.SMTP_SSL(host, port, timeout=30, context=ssl.create_default_context())
    s = smtplib.SMTP(host, port, timeout=30)
    s.ehlo()
    s.starttls(context=ssl.create_default_context())
    s.ehlo()
    return s


def smtp_send(host: str, port: int, user: str, password: str, msg: Any, *, rcpt_addrs: list[str] | None = None) -> dict[str, Any]:
    """发一封。连不上、授权码不对、服务器明确拒收：抛 MailError（一定没发出去）。信已经在往外送的时候断了：抛 SendUnsure。
    rcpt_addrs 指定完整 SMTP 信封收件人（含 BCC），确保密送地址绝不落入可见 MIME 头（OM-3）。"""
    try:
        s = _smtp_connect(host, port)
    except OSError as exc:   # smtplib 的异常也都是 OSError
        raise MailError(f"连不上发信服务器 {host}：{str(exc)[:160]}") from exc
    try:
        try:
            s.login(user, password)
        except OSError as exc:
            raise MailError(f"发信服务器不认这个授权码：{str(exc)[:160]}") from exc
        try:
            if rcpt_addrs:
                return dict(s.send_message(msg, to_addrs=rcpt_addrs) or {})
            return dict(s.send_message(msg) or {})
        except (smtplib.SMTPRecipientsRefused, smtplib.SMTPResponseException, smtplib.SMTPNotSupportedError) as exc:
            raise MailError(f"发信服务器没收下这封信：{str(exc)[:200]}") from exc
        except OSError as exc:
            raise SendUnsure(f"发送时断了（{type(exc).__name__}）") from exc
    finally:
        try:
            s.quit()
        except Exception:  # noqa: BLE001
            pass


def imap_append_sent(host: str, port: int, user: str, password: str, raw: bytes) -> str:
    """把刚发出去的信存一份进「已发送」（复用 mail_safety.discover_imap_folders）。存进了返回文件夹名，没找到返回空串。"""
    M = _imap_login(host, port, user, password)
    try:
        folder = mail_safety.discover_imap_folders(M).get("sent", "")
        if not folder:
            return ""
        typ, _ = M.append(folder, "\\Seen", imaplib.Time2Internaldate(_time.time()), raw)
        return folder.strip('"') if typ == "OK" else ""
    finally:
        try:
            M.logout()
        except Exception:  # noqa: BLE001
            pass


async def fetch_imap_original(sealer: Sealer, acct: asyncpg.Record, msg_id: str) -> dict[str, Any]:
    """历史上清空了的 IMAP 信：按所属邮箱与文件夹角色从服务器取回原文。"""
    parsed = parse_imap_id_full(msg_id)
    if parsed is None:
        raise MailError("邮件编号不对")
    _, uv, uid, folder_role = parsed
    raw_fmap = acct["folder_map"] if "folder_map" in acct and acct["folder_map"] else {}
    fmap = json.loads(raw_fmap) if isinstance(raw_fmap, str) else dict(raw_fmap)
    try:
        return await anyio.to_thread.run_sync(
            lambda: imap_fetch_one(
                acct["imap_host"], acct["imap_port"], acct["email"], sealer.open(acct["refresh_token"]),
                uv, uid, folder_role=folder_role, folder_map=fmap,
            )
        )
    except (imaplib.IMAP4.error, OSError) as exc:
        raise MailError(f"IMAP：{str(exc)[:200]}") from exc


async def add_imap(conn: asyncpg.Connection, sealer: Sealer, provider: str, email: str, password: str, who: str, host: str = "", port: int = 993) -> dict[str, Any]:
    p = IMAP_PROVIDERS.get(provider)
    if p is None:
        raise MailError("不认识的邮箱服务商")
    email, password = email.strip().lower(), password.strip()
    host = (host or p["host"]).strip()
    if not re.match(r"^[^@\s]+@[^@\s]+\.[^@\s]+$", email) or not password or not host:
        raise MailError("邮箱地址、授权码、服务器都要填")
    try:
        n = await anyio.to_thread.run_sync(imap_test, host, port, email, password)
    except (imaplib.IMAP4.error, OSError) as exc:
        raise MailError(f"登录没成功：{str(exc)[:160]}（看看授权码对不对、IMAP 开没开）") from exc
    await conn.execute("""INSERT INTO mail_accounts(email, refresh_token, scope, connected_by, kind, imap_host, imap_port, provider) VALUES ($1, $2, 'imap', $3, 'imap', $4, $5, $6)
                          ON CONFLICT (email) DO UPDATE SET refresh_token=EXCLUDED.refresh_token, kind='imap', imap_host=EXCLUDED.imap_host, imap_port=EXCLUDED.imap_port,
                            provider=EXCLUDED.provider, connected_by=EXCLUDED.connected_by, connected_at=now(), last_error=''""",
                       email, sealer.seal(password), who, host, port, provider)
    return {"email": email, "inbox": n}


def _imap_reconcile_on_conn(M: Any, uv: str, inbox_uids: list[int]) -> tuple[dict[int, bool], set[int], str]:
    """在同一条只读 INBOX 连接上对账已有邮件的 \\Seen 与移出状态（零额外登录握手）。"""
    modseq_raw = (M.untagged_responses.get("HIGHESTMODSEQ") or [b""])[0]
    modseq = modseq_raw.decode("ascii", "ignore").strip() if isinstance(modseq_raw, bytes) else str(modseq_raw or "")
    if not inbox_uids:
        return {}, set(), modseq
    seen_uids: set[int] = set()
    unread_map: dict[int, bool] = {}
    sorted_uids = sorted(set(inbox_uids))
    for i in range(0, len(sorted_uids), 200):
        chunk = ",".join(str(u) for u in sorted_uids[i : i + 200])
        typ, rows = M.uid("fetch", chunk, "(FLAGS)")
        if typ != "OK":
            continue
        for row in rows or []:
            raw_meta = row[0] if isinstance(row, tuple) else row
            if not isinstance(raw_meta, bytes):
                continue
            um = re.search(rb"UID\s+(\d+)", raw_meta)
            if not um:
                continue
            uid = int(um.group(1))
            seen_uids.add(uid)
            if b"FLAGS" in raw_meta:
                unread_map[uid] = b"\\Seen" not in raw_meta
    vanished = (set(sorted_uids) - seen_uids) if seen_uids else set()
    return unread_map, vanished, modseq


async def sync_imap_account(conn: asyncpg.Connection, sealer: Sealer, acct: asyncpg.Record) -> int:
    existing_rows = await conn.fetch(
        """SELECT id FROM mail_messages
           WHERE account=$1 AND box='inbox' AND received_at > now() - interval '30 days'
           ORDER BY received_at DESC LIMIT 400""",
        acct["email"],
    )
    uid_to_id_by_uv: dict[str, dict[int, str]] = {}
    for er in existing_rows:
        parsed = parse_imap_id(er["id"])
        if parsed and parsed[1] and parsed[1] != "0":
            uid_to_id_by_uv.setdefault(parsed[1], {})[parsed[2]] = er["id"]
    reconcile_uids_by_uv = {k: list(v) for k, v in uid_to_id_by_uv.items()}
    backfill = acct["scope"] == "imap-readonly"   # 2026-11-11 以前连的：那时只收收据，补收一次最近的其他信
    password = sealer.open(acct["refresh_token"])
    cur_key = f"mail.imap_extra_cursors:{acct['email']}"
    raw_ec = await conn.fetchval("SELECT value FROM settings WHERE key=$1", cur_key)
    try:
        extra_cursors: dict[str, str] = json.loads(raw_ec) if raw_ec else {}
        if not isinstance(extra_cursors, dict):
            extra_cursors = {}
    except ValueError:
        extra_cursors = {}
    before_ec = dict(extra_cursors)
    for attempt in range(2):
        try:
            msgs, cursor, unread_map, vanished, modseq = await anyio.to_thread.run_sync(
                _imap_fetch_and_reconcile,
                acct["imap_host"],
                acct["imap_port"],
                acct["email"],
                password,
                acct["cursor"],
                acct["email"],
                backfill,
                reconcile_uids_by_uv,
                extra_cursors,
            )
            break
        except _IMAP_TRANSIENT_ERRORS as exc:
            if attempt == 0:
                if IMAP_RETRY_DELAY > 0:
                    await anyio.sleep(IMAP_RETRY_DELAY)
                continue
            raise MailError(f"IMAP：{str(exc)[:200]}") from exc
        except (imaplib.IMAP4.error, OSError) as exc:
            raise MailError(f"IMAP：{str(exc)[:200]}") from exc
    known = {r["id"] for r in await conn.fetch("SELECT id FROM mail_messages WHERE id = ANY($1::text[])", [m["id"] for m in msgs])}
    new = 0
    for m in msgs:
        if m["id"] not in known:
            await _store(conn, sealer, acct["email"], m)
            new += 1
        elif m.get("box") in ("sent", "spam"):
            await _store(conn, sealer, acct["email"], m)
    if extra_cursors != before_ec:
        await conn.execute(
            """INSERT INTO settings(key, value, updated_by) VALUES ($1, $2, 'system:mail')
               ON CONFLICT (key) DO UPDATE SET value=EXCLUDED.value, updated_at=now()""",
            cur_key, json.dumps(extra_cursors, ensure_ascii=False),
        )
    # 双向对账最近 30 天内仍在收件箱的既有 IMAP 邮件（复用同一连接取回的 \\Seen 与移出状态）
    uv, _, _ = cursor.partition(":")
    uid_to_id = uid_to_id_by_uv.get(uv) or {}
    if uid_to_id:
        for flag in (True, False):
            ids_flag = [uid_to_id[u] for u, is_u in unread_map.items() if is_u is flag and u in uid_to_id]
            if ids_flag:
                await conn.execute(
                    "UPDATE mail_messages SET unread=$2 WHERE account=$1 AND id = ANY($3::text[])",
                    acct["email"], flag, ids_flag,
                )
        if vanished:
            v_ids = [uid_to_id[u] for u in vanished if u in uid_to_id]
            if v_ids:
                await conn.execute(
                    "UPDATE mail_messages SET box='archived' WHERE account=$1 AND id = ANY($2::text[]) AND box='inbox'",
                    acct["email"], v_ids,
                )
        if modseq:
            await conn.execute("UPDATE mail_accounts SET modseq=$2 WHERE email=$1", acct["email"], modseq[:80])
    await conn.execute("UPDATE mail_accounts SET last_sync=now(), last_error='', cursor=$2, messages_seen=messages_seen+$3, scope='imap' WHERE email=$1", acct["email"], cursor, new)
    return new


_POST_SYNC_HOOK: Callable[..., Awaitable[Any]] | None = None
def set_post_sync_hook(hook: Callable[..., Awaitable[Any]] | None) -> None:
    global _POST_SYNC_HOOK
    _POST_SYNC_HOOK = hook


async def sync(pool: asyncpg.Pool, sealer: Sealer, http: httpx.AsyncClient, *, account_email: str | None = None) -> dict[str, Any]:
    out: dict[str, Any] = {}
    async with pool.acquire() as conn:
        client = await load_client(conn, sealer)
        accounts = await (conn.fetch("SELECT * FROM mail_accounts WHERE email=$1 OR email=lower($1) ORDER BY email", account_email.strip()) if account_email else conn.fetch("SELECT * FROM mail_accounts ORDER BY email"))

    async def _worker(conn: asyncpg.Connection, a: asyncpg.Record) -> bool:
        try:
            if a["kind"] == "imap":
                b_un = await conn.fetchval("SELECT count(*) FILTER (WHERE box='inbox' AND unread IS TRUE) FROM mail_messages WHERE account=$1", a["email"])
                n = await sync_imap_account(conn, sealer, a)
                a_un = await conn.fetchval("SELECT count(*) FILTER (WHERE box='inbox' AND unread IS TRUE) FROM mail_messages WHERE account=$1", a["email"])
                out[a["email"]] = n
                return bool(n > 0 or b_un != a_un)
            if client is None:
                out[a["email"]] = "失败：Gmail 客户端没配"
                return False
            b_hid = a["history_id"]
            n = await sync_account(conn, sealer, http, client, a)
            a_hid = await conn.fetchval("SELECT history_id FROM mail_accounts WHERE email=$1", a["email"])
            out[a["email"]] = n
            return bool(n > 0 or (b_hid and a_hid and b_hid != a_hid))
        except (MailError, httpx.HTTPError) as exc:
            await conn.execute("UPDATE mail_accounts SET last_error=$2, needs_reauth=needs_reauth OR $3 WHERE email=$1", a["email"], str(exc)[:300], isinstance(exc, ReauthError))
            out[a["email"]] = f"失败：{exc}"
        except Exception as exc:  # noqa: BLE001
            log.warning("mail sync account failed (%s)", a["email"], exc_info=True)
            err_txt = f"{type(exc).__name__}: {str(exc)[:240]}"
            try: await conn.execute("UPDATE mail_accounts SET last_error=$2 WHERE email=$1", a["email"], err_txt[:300])
            except Exception: log.warning("failed updating last_error (%s)", a["email"], exc_info=True)  # noqa: BLE001
            out[a["email"]] = f"失败：{err_txt}"
        return False

    await mail_triage.run_parallel_account_sync(pool, list(accounts), _worker, post_sync_hook=_POST_SYNC_HOOK, sealer=sealer)
    return out


async def refetch(pool: asyncpg.Pool, sealer: Sealer, http: httpx.AsyncClient, ids: list[str]) -> dict[str, int]:
    """给模型读的那份正文已经清掉、但要重抽的 Gmail 信（比如旧版只抽扣费时被跳过的）：从 Gmail 重新取正文，状态改回 new，下一轮抽取重抽。
    已经抽出扣费或信息的不动，免得同一封信记两遍。"""
    out = {"refetched": 0, "kept": 0, "failed": 0}
    async with pool.acquire() as conn:
        client = await load_client(conn, sealer)
        rows = await conn.fetch(
            """SELECT m.id, a.email, a.refresh_token FROM mail_messages m JOIN mail_accounts a ON a.email = m.account
               WHERE m.id = ANY($1::text[]) AND a.kind = 'gmail' AND m.status <> 'new'
                 AND NOT EXISTS (SELECT 1 FROM charges c WHERE c.message_id = m.id) AND NOT EXISTS (SELECT 1 FROM mail_info i WHERE i.message_id = m.id)
               ORDER BY m.received_at""", list(ids))
        out["kept"] = len(set(ids)) - len(rows)
        if client is None or not rows:
            return out
        tokens: dict[str, str] = {}
        for r in rows:
            if r["email"] not in tokens:
                tokens[r["email"]] = await access_token(http, client, sealer.open(r["refresh_token"]))
            await _sleep(PACE)
            resp = await gmail_get(http, f"{API}/messages/{r['id']}", {"format": "full"}, {"Authorization": f"Bearer {tokens[r['email']]}"})
            if resp.status_code >= 400:
                out["failed"] += 1
                continue
            m = parse_message(resp.json())
            await conn.execute("""UPDATE mail_messages SET subject=$2, body=$3, sender=$4, status='new', error='', extracted_at=NULL,
                                  sealed_body=$5, sealed_html=$6, sealed_links=$7 WHERE id=$1""",
                               r["id"], sealer.seal(m["subject"]), sealer.seal(m["body"]), sealer.seal(m.get("sender", "")),
                               sealer.seal(m.get("full_body", "")), sealer.seal(m.get("html", "")), seal_links(sealer, m.get("links") or []))
            out["refetched"] += 1
    return out


# ---------- 抽取 ----------

EXTRACT = mail_billing.EXTRACT


def _clean_item(it: dict[str, Any]) -> dict[str, Any] | None:
    kind = it.get("kind")
    if kind not in KINDS + ("cancel",) or not str(it.get("merchant") or "").strip():
        return None
    if kind == "trial" and re.search(r"free\s*trial|welcome\s*credit|免费|0\s*元", f"{it.get('product') or ''} {it.get('note') or ''}", re.I):
        return None
    def d(v: Any) -> date | None:
        try:
            return date.fromisoformat(str(v)[:10]) if v else None
        except ValueError:
            return None
    try:
        amount = Decimal(str(it["amount"])) if it.get("amount") not in (None, "") else None
        if amount is not None and (not amount.is_finite() or abs(amount) >= Decimal("1e9")):
            amount = None
    except (InvalidOperation, ValueError):
        amount = None
    cur = str(it.get("currency") or "").upper().strip()
    raw_stage = str(it.get("stage") or "final").strip().lower()
    auth_stage = "preauth" if raw_stage == "preauth" else "final"
    raw_cat = str(it.get("category") or "").strip()
    cat = raw_cat if raw_cat in domains.TX_CATEGORIES else ""
    raw_book = str(it.get("book") or "").strip()
    book = raw_book if raw_book in domains.TX_BOOKS else ""
    return {"kind": kind, "auth_stage": auth_stage, "merchant": str(it["merchant"]).strip()[:80],
            "product": str(it.get("product") or "").strip()[:120], "category": cat, "book": book,
            "amount": amount, "currency": cur if re.match(r"^[A-Z]{3}$", cur) else "",
            "period": it.get("period") if it.get("period") in PERIODS else "none",
            "charged_on": d(it.get("charged_on")), "next_renewal": d(it.get("next_renewal")),
            "note": str(it.get("note") or "")[:200],
            "order_ref": re.sub(r"\s+", "", str(it.get("order") or ""))[:60],
            "of": str(it.get("of") or "").strip().upper()[:10],
            "sub": str(it.get("sub") or "").strip().upper()[:10]}


def parse_extract(text: str) -> list[dict[str, Any]]:
    m = re.search(r"\{.*\}", text or "", re.S)
    if not m:
        raise MailError("模型没按格式回")
    try:
        return list(json.loads(m.group(0)).get("items") or [])
    except ValueError as exc:
        raise MailError("模型回的 JSON 坏了") from exc


def _d(v: Any) -> date | None:
    try:
        return date.fromisoformat(str(v)[:10]) if v else None
    except ValueError:
        return None


def _clean_info(it: dict[str, Any]) -> dict[str, Any]:
    kind = it.get("kind")
    if kind == "not_receipt" or kind not in INFO_KINDS:
        kind = "receipt" if kind in KINDS else "other"
    action = str(it.get("action") or "").strip()[:200]
    res = it.get("resolves")
    raw_sn = it.get("sub_notices")
    sub_notices: list[dict[str, Any]] = []
    if isinstance(raw_sn, list):
        for sn in raw_sn[:10]:
            if not isinstance(sn, dict):
                continue
            ref = str(sn.get("sub") or "").strip().upper()[:10]
            if not ref:
                continue
            try:
                amt = Decimal(str(sn["amount"])) if sn.get("amount") not in (None, "") else None
            except (InvalidOperation, ValueError):
                amt = None
            cur = str(sn.get("currency") or "JPY").upper().strip()
            sub_notices.append({
                "sub": ref,
                "scheduled_on": _d(sn.get("scheduled_on")),
                "amount": amt,
                "currency": cur if re.match(r"^[A-Z]{3}$", cur) else "JPY",
            })
    model_ak = str(it.get("action_kind") or "").strip().lower()
    raw_summary_flag = it.get("is_statement_summary")
    is_statement_summary = bool(raw_summary_flag) and str(raw_summary_flag).strip().lower() not in ("false", "0", "no")
    return {"kind": kind, "summary": str(it.get("summary") or "").strip()[:200], "action": action, "due": _d(it.get("due")),
            "model_action_kind": model_ak if model_ak in ACTION_KINDS else None,
            "important": bool(it.get("important")) and it.get("important") not in ("false", "0"),
            "is_statement_summary": is_statement_summary,
            "resolves": [str(x).strip().upper() for x in res if isinstance(x, (str, int))][:10] if isinstance(res, list) else [],
            "sub_notices": sub_notices}


ACTION_KINDS = ("none", "human_only", "draft_reply", "dev_idea", "briefing")
AGENT_KINDS = ("draft_reply", "dev_idea", "briefing")
REPLY_KINDS = ("personal", "work", "school", "appointment")

_CI_MUTE_PHRASES = (
    "run failed:", "workflow run", "all jobs have failed", "some jobs were not successful",
    "ci 失败", "工作流", "workflow",
)
_CI_MUTE_SECURITY = ("dependabot", "security advisory", "secret scanning", "vulnerability")


def is_noreply_sender(sender: str, domain: str = "") -> bool:
    s = (sender or "").lower()
    d = (domain or "").lower()
    if d == "github.com" or "@github.com" in s:
        return True
    patterns = (
        r"(^|[<@\s.])no[_-]?reply([@>\s.]|$)",
        r"(^|[<@\s.])donotreply([@>\s.]|$)",
        r"(^|[<@\s.])do[_-]?not[_-]?reply([@>\s.]|$)",
        r"(^|[<@\s.])mailer-daemon([@>\s.]|$)",
        r"(^|[<@\s.])postmaster([@>\s.]|$)",
        r"(^|[<@\s.])bounce([@>\s.]|$)",
        r"(^|[<@\s.])notifications?([@>\s.]|$)",
        r"(^|[<@\s.])automated([@>\s.]|$)",
        r"(^|[<@\s.])emagazine([@>\s.]|$)",
    )
    if "user@example.com" in s:
        return True
    return any(re.search(p, s) for p in patterns)


def is_muted_ci_notification(sender: str, domain: str, subject: str = "", summary: str = "", action: str = "") -> bool:
    s = (sender or "").lower()
    d = (domain or "").lower()
    if not (d.endswith("github.com") or "@github.com" in s):
        return False
    blob = f"{subject} {summary} {action}".lower()
    if any(k in blob for k in _CI_MUTE_SECURITY):
        if "osv-scanner 工作流" in blob and "run failed" in blob:
            pass
        elif any(k in blob for k in ("dependabot", "security advisory", "secret scanning")):
            return False
    if ("osv-scanner" in blob and "失败" in blob) or ("tests" in blob and ("失败" in blob or "workflow" in blob)):
        return True
    return any(p in blob for p in _CI_MUTE_PHRASES)


# 煤炉（含メルカリShops、メルペイ、メルカード）和 Yahoo!フリマ 发来的信一律不提醒。这些信照收、照记账，只是不算「要你做的事」，也不算要紧。
# 用户 2026-11-15：「煤炉的那些事情别老是推送到箱庭让我来定 像是什么被买了要发货 还有时间太久了没发货 这些都是以前习惯了的东西
# 不需要它再来提醒」；agent 列出还留着提醒的取消申请、交易消息、付不了款、账单、账号安全、事务局警告后，需求：「上面那几类也都不要提醒」。
# 以下是 agent 定的：煤炉按发件域名认；雅虎邮箱只认标题写着 Yahoo!フリマ / PayPayフリマ / かんたん決済 的（雅虎别的信不动）。
_YAHOO_FLEA_SUBJECT = re.compile(r"(?:Yahoo!|PayPay)フリマ|かんたん決済")


def is_flea_platform_mail(domain: str, subject: str = "") -> bool:
    d = (domain or "").lower()
    if attention.is_mercari_shops_domain(d):
        return False   # 2026-12-06 ref：煤炉 Shops 不整域静音，仅 HiFi 卖家侧由 attention 窄规则抑制
    return "mercari" in d or (d.endswith("yahoo.co.jp") and bool(_YAHOO_FLEA_SUBJECT.search(subject or "")))


def auto_mute_key(sender: str, domain: str, subject: str = "", summary: str = "", action: str = "") -> str:
    """不该算「要你做」的系统信：返回收起来的理由（记在护盾计数里），不是就返回空串。"""
    if is_muted_ci_notification(sender, domain, subject, summary, action):
        return "ci-notification"
    if is_flea_platform_mail(domain, subject):
        return "flea-platform"
    return ""


def auto_mute_wins(effect: str, matched: dict | None, muted_key: str) -> bool:
    """自动收起压不压得过注意力规则的判断。CI 信遇到放行（含账单、截止日这条安全底线）就不收；
    煤炉的信预期了账单、截止也不要提醒，只有用户自己写的放行规则压得过它。"""
    if not muted_key or effect == "mute":
        return bool(muted_key)
    if effect != "allow":
        return True
    return muted_key == "flea-platform" and matched is None


def classify_action(kind: str, summary: str, action: str, domain: str, subject: str = "", model_kind: str | None = None, sender: str = "") -> tuple[str, bool]:
    """这件事谁办得了：返回 (action_kind, can_agent_act)。
    W3-2：尊重强模型给出的 action_kind 判断，不再用关键词/域名正则强行覆盖模型分类或禁止拟草稿
    （真实发信/付款/改密红线守在执行出口）；仅在模型未给出判断时按信件类型回退。"""
    if auto_mute_key(sender, domain, subject, summary, action):
        return "none", False
    if not (action or "").strip():
        ak = model_kind if model_kind in ("briefing", "dev_idea") else "none"
        return ak, ak in AGENT_KINDS
    if model_kind in AGENT_KINDS:
        return model_kind, True
    if model_kind == "human_only":
        return "human_only", False
    if model_kind == "none":
        return "none", False
    if kind in REPLY_KINDS:
        if is_noreply_sender(sender, domain):
            return "human_only", False
        return "draft_reply", True
    return "human_only", False


async def backfill_action_kinds(conn: asyncpg.Connection, sealer: Sealer, limit: int = 500) -> int:
    """存量待办按解密后的内容补判（并清理无意义的 GitHub CI 失败提醒），返回改了几条。幂等。"""
    rows = await conn.fetch("""SELECT i.message_id, i.kind, i.summary, i.action, i.sender_domain, i.action_kind,
                                      i.needs_action, i.important, i.order_ref, i.sender AS info_sender, m.sender AS msg_sender, m.subject, m.list_id, m.sealed_body
                               FROM mail_info i
                               LEFT JOIN mail_messages m ON m.account = i.account AND m.id = i.message_id
                               WHERE (i.needs_action OR i.important) AND i.done_at IS NULL
                               ORDER BY i.received_at DESC LIMIT $1""", limit)
    shops_done = await attention.suppress_backfill_mercari_shops_hifi(conn, sealer, rows)
    n = len(shops_done)
    for r in (x for x in rows if x["message_id"] not in shops_done):
        summary, action = sealer.open(r["summary"]), sealer.open(r["action"])
        subject = sealer.open(r["subject"] or "") if r["subject"] else ""
        sender = sealer.open(r["info_sender"] or r["msg_sender"] or "") if (r["info_sender"] or r["msg_sender"]) else ""
        if auto_mute_key(sender, r["sender_domain"], subject, summary, action):
            await conn.execute(
                """UPDATE mail_info SET needs_action=false, important=false, action_kind='none', can_agent_act=false,
                   done_at=COALESCE(done_at, now()) WHERE message_id=$1""",
                r["message_id"],
            )
            n += 1
            continue
        if await jimoty.backfill_order_ref_if_jimoty(conn, sealer, r, subject=subject, sender=sender):
            n += 1
        if r["needs_action"] and r["action_kind"] == "none":
            ak, can = classify_action(r["kind"], summary, action, r["sender_domain"], subject, sender=sender)
            if ak != "none":
                await conn.execute("UPDATE mail_info SET action_kind=$2, can_agent_act=$3 WHERE message_id=$1", r["message_id"], ak, can)
                n += 1
    return n


is_billing_summary_mail = mail_billing.is_billing_summary_mail
filter_extracted_charges = mail_billing.filter_extracted_charges


def _charges_of(it: dict[str, Any]) -> list[dict[str, Any]]:
    raw = it.get("charges")
    if not isinstance(raw, list):
        raw = [it] if it.get("merchant") and it.get("kind") in KINDS else []   # 老格式：一条就是一笔扣费
    return [c for c in (_clean_item(x) for x in raw if isinstance(x, dict)) if c]


def _num(x: Decimal) -> str:
    """145800 → 145800，18.990 → 18.99（只去掉小数点后多余的 0）。"""
    t = format(x, "f")
    return t.rstrip("0").rstrip(".") if "." in t else t


FREE_MAIL = {"gmail.com", "googlemail.com", "outlook.com", "hotmail.com", "live.com", "icloud.com", "me.com", "yahoo.com", "yahoo.co.jp",
             "qq.com", "163.com", "126.com", "foxmail.com", "sina.com", "aliyun.com", "proton.me", "protonmail.com", "docomo.ne.jp", "ezweb.ne.jp",
             "softbank.ne.jp"}


def base_domain(d: str) -> str:
    """orders.apple.com、email.apple.com → apple.com；mail.example.co.jp → example.co.jp。"""
    parts = [x for x in (d or "").lower().split(".") if x]
    n = 3 if len(parts) >= 3 and len(parts[-1]) == 2 and parts[-2] in ("co", "ne", "or", "ac", "go", "com", "net", "org", "edu", "gov") else 2
    return ".".join(parts[-n:])


async def related(conn: asyncpg.Connection, sealer: Sealer, rows: list[asyncpg.Record]) -> tuple[dict[int, str], dict[int, dict[str, tuple[str, Any]]]]:
    """每封信同一发件方（同一个主域名）之前还开着的事（待办 T…、90 天内扣费 C…）以及当前活跃固定消费 S…，附在信后面给模型看，
    让它判断这封信是不是把哪件旧事办完、取消/清算某笔预授权，或对应哪项固定消费（如三井住友预告扣房租与 Paidy）。"""
    texts: dict[int, str] = {}
    labels: dict[int, dict[str, tuple[str, Any]]] = {}
    batch_ids = [r["id"] for r in rows]
    fin_hooks = domain_registry.get_mail_finance_hooks()
    fin_lines_by_idx: dict[int, list[str]] = {}
    fin_labels_by_idx: dict[int, dict[str, tuple[str, Any]]] = {}
    if fin_hooks is not None:
        fin_lines_by_idx, fin_labels_by_idx = await fin_hooks.fetch_related_context_fn(conn, rows)
    for i, r in enumerate(rows):
        dom = base_domain(r["sender_domain"])
        lines: list[str] = []
        lab: dict[str, tuple[str, Any]] = dict(fin_labels_by_idx.get(i, {}))
        if dom and dom not in FREE_MAIL:
            like = "%." + dom
            todos = await conn.fetch(
                """SELECT message_id, received_at, summary, action FROM mail_info
                   WHERE (sender_domain = $1 OR sender_domain LIKE $2) AND needs_action AND done_at IS NULL AND received_at > now() - interval '90 days'
                     AND received_at <= $3 AND message_id <> ALL($4::text[]) ORDER BY received_at DESC LIMIT 15""",
                dom, like, r["received_at"], batch_ids,
            )
            for k, t in enumerate(todos, 1):
                lab[f"T{k}"] = ("todo", t["message_id"])
                lines.append(f"[T{k}] {clock.local_date(t['received_at']).isoformat()} 的信，待办：{sealer.open(t['action'])}（{sealer.open(t['summary'])[:300]}）")
        sub_block = ""
        for fl in fin_lines_by_idx.get(i, []):
            if fl.startswith("__SUB_HEADER__\n"):
                sub_block = fl.removeprefix("__SUB_HEADER__\n")
            else:
                lines.append(fl)
        ctx_blocks: list[str] = []
        if lines:
            ctx_blocks.append("同一发件方之前的事：\n" + "\n".join(lines))
        if sub_block:
            ctx_blocks.append("当前在订的固定消费：\n" + sub_block)
        if ctx_blocks:
            texts[i], labels[i] = "\n".join(ctx_blocks), lab
    return texts, labels


async def save_charge(conn: asyncpg.Connection, r: asyncpg.Record | dict[str, Any], c: dict[str, Any], of: int | None = None, sub_id: int | None = None) -> str:
    """委托核心财务入库钩子落库单笔扣费（保留向后兼容入口；未注册时平滑降级）。"""
    hooks = domain_registry.get_mail_finance_hooks()
    if hooks is None:
        return "unconfigured"
    return await hooks.save_charge_fn(conn, r, c, of, sub_id)


def _l0_muted_skip(
    rules: list[dict[str, Any]],
    known_emails: set[str],
    *,
    sender: str,
    domain: str,
    list_id: str,
    subject: str,
    body: str,
) -> tuple[bool, str, dict[str, Any] | None]:
    """L0 零成本前置拦截：已命中静音规则或 CI 噪音，且不含交易/收据/煤炉记账特征、非熟人来信时，跳过 LLM 直接结单。"""
    addr = parseaddr(sender)[1].lower()
    if addr and addr in known_emails:
        return False, "", None
    if is_flea_platform_mail(domain, subject) or attention.is_mercari_shops_domain(domain, sender):
        return False, "", None  # 煤炉/Shops/雅虎闲置仍要抽账单与订单号入库
    if has_money(f"{subject}\n{body[:4000]}") or SUBJECT_RE.search(subject or "") or SENDER_RE.search(sender or ""):
        return False, "", None
    effect, matched = attention.evaluate_mail(
        rules, sender=sender, domain=domain, list_id=list_id, subject=subject, summary="", kind="other", due=None, known_person=False,
    )
    muted_key = auto_mute_key(sender, domain, subject, "", "")
    if effect == "mute":
        return True, str((matched or {}).get("rule_key") or "mute"), matched
    if auto_mute_wins(effect, matched, muted_key):
        return True, muted_key, matched
    return False, "", None


def _event_coalescer() -> Any:
    from . import event_coalescer
    return event_coalescer


MAX_ATTEMPTS = 3   # 抽取失败最多重试几次

async def extract(pool: asyncpg.Pool, sealer: Sealer, cfg: Config, transport: httpx.AsyncBaseTransport | None = None, batch: int = 3, limit: int = 600) -> dict[str, int]:
    """把没抽过的邮件按 L0(规则静音) -> L1(快模型初筛) -> L2(强模型精抽) 三级漏斗处理。模型没配好就先不抽，邮件留着下次。"""
    counts = {"done": 0, "skip": 0, "failed": 0, "charges": 0, "info": 0, "todo": 0, "voided": 0, "resolved": 0}
    l1_settled = 0
    if not cfg.ready:
        return counts
    coalescer = _event_coalescer()
    llm = LLM(cfg, transport=transport, timeout=180, purpose="mail.extract")
    use_l1 = bool(cfg.model_fast and cfg.model_deep and cfg.model_fast != cfg.model_deep)
    llm_fast = LLM(cfg, transport=transport, timeout=90, purpose="mail.triage") if use_l1 else None
    try:
        while counts["done"] + counts["skip"] + counts["failed"] < limit:
            async with pool.acquire() as conn:
                pool_rows = await conn.fetch("""SELECT id, account, received_at, sender_domain, sender, subject, body, msgid, list_id FROM mail_messages
                                                WHERE box NOT IN ('spam', 'sent', 'trash')
                                                  AND (status='new'
                                                       OR (status='failed' AND attempts < $2 AND (extracted_at IS NULL OR extracted_at < now() - interval '1 hour')))
                                                ORDER BY received_at LIMIT $1""", batch * 4, MAX_ATTEMPTS)
                l0_rules = await attention.list_rules(conn) if pool_rows else []
                l0_known = await known_person_emails(conn, sealer) if pool_rows else set()
                rows = []
                for r in pool_rows:  # 同一封信转发到几个邮箱（Message-ID 相同）只抽一次
                    dup = r["msgid"] and await conn.fetchval("SELECT 1 FROM mail_messages WHERE msgid=$1 AND id<>$2 AND status IN ('done', 'skip')", r["msgid"], r["id"])
                    if dup:
                        await conn.execute("UPDATE mail_messages SET status='skip', body='', extracted_at=now(), error='重复' WHERE id=$1", r["id"])
                        counts["skip"] += 1
                        continue
                    s_plain = sealer.open(r["sender"]) or ""
                    subj_plain = sealer.open(r["subject"]) or ""
                    body_plain = sealer.open(r["body"]) if r["body"] else ""
                    skip_l0, rule_key, matched_rule = _l0_muted_skip(
                        l0_rules, l0_known,
                        sender=s_plain, domain=r["sender_domain"] or "", list_id=r["list_id"] or "",
                        subject=subj_plain, body=body_plain,
                    )
                    if skip_l0:
                        async with conn.transaction():
                            locked = await conn.fetchval(
                                "SELECT id FROM mail_messages WHERE id=$1 AND status IN ('new', 'failed') FOR UPDATE", r["id"],
                            )
                            if not locked:
                                counts["skip"] += 1
                                continue
                            await conn.execute(
                                """INSERT INTO mail_info(message_id, account, received_at, sender, sender_domain, kind, summary, action, needs_action, due, important,
                                                         action_kind, can_agent_act, order_ref)
                                   VALUES ($1, $2, $3, $4, $5, 'notice', $6, $7, false, NULL, false, 'none', false, '')
                                   ON CONFLICT (message_id) DO NOTHING""",
                                r["id"], r["account"], r["received_at"], r["sender"], r["sender_domain"],
                                sealer.seal((subj_plain or "已静音通知")[:120]), sealer.seal(""),
                            )
                            await coalescer.record_quiet(
                                conn, sealer, source="mail", kind="notice", title=subj_plain, tier="mute",
                                rule_key=rule_key, dedupe_key=f"mail:{r['id']}",
                            )
                            if matched_rule and not matched_rule.get("shadow"):
                                notice = await attention.record_first_hit_and_pop_notice(conn, matched_rule.get("id"))
                                if notice:
                                    await attention.stash_first_notice(conn, notice)
                            await conn.execute("UPDATE mail_messages SET status='done', body='', extracted_at=now() WHERE id=$1", r["id"])
                            counts["done"] += 1
                            counts["info"] += 1
                        continue
                    if len(rows) < batch:
                        rows.append(r)
            if not rows:
                if pool_rows:
                    continue
                break
            async with pool.acquire() as conn:
                ctx, labels = await related(conn, sealer, rows)

            # L1 快模型初筛：仅当配了独立 model_fast 时启用；含金钱/订单/熟人/挂起待办的一律直通 L2
            if llm_fast is not None:
                l1_cands: list[tuple[int, asyncpg.Record, str, str, str]] = []
                for idx_r, r in enumerate(rows):
                    s_plain = sealer.open(r["sender"]) or ""
                    subj_plain = sealer.open(r["subject"]) or ""
                    body_plain = sealer.open(r["body"]) if r["body"] else ""
                    addr = parseaddr(s_plain)[1].lower()
                    has_open_rel = any(k.startswith(("T", "C")) for k in labels.get(idx_r, {}))
                    must_l2 = (
                        (addr and addr in l0_known)
                        or is_flea_platform_mail(r["sender_domain"] or "", subj_plain)
                        or attention.is_mercari_shops_domain(r["sender_domain"] or "", s_plain)
                        or has_money(f"{subj_plain}\n{body_plain[:4000]}")
                        or bool(SUBJECT_RE.search(subj_plain))
                        or bool(SENDER_RE.search(s_plain))
                        or has_open_rel
                    )
                    if not must_l2:
                        l1_cands.append((idx_r, r, s_plain, subj_plain, body_plain))
                settled_idx, done_n, skip_n = await mail_triage.run_l1_triage(pool, sealer, cfg, llm_fast, l1_cands)
                if settled_idx:
                    counts["done"] += done_n
                    counts["info"] += done_n
                    counts["skip"] += skip_n
                    l1_settled += done_n
                    kept = [idx_r for idx_r in range(len(rows)) if idx_r not in settled_idx]
                    if not kept:
                        continue
                    rows = [rows[idx_r] for idx_r in kept]
                    ctx = {new_i: ctx[old_i] for new_i, old_i in enumerate(kept) if old_i in ctx}
                    labels = {new_i: labels[old_i] for new_i, old_i in enumerate(kept) if old_i in labels}

            parts = [f"[{i}] 收信日 {clock.local_date(r['received_at']).isoformat()}（东京时间）｜发件 {sealer.open(r['sender']) or r['sender_domain']}｜标题 {sealer.open(r['subject'])}\n"
                     f"{sealer.open(r['body'])[:14000]}" + (f"\n（{ctx[i]}）" if i in ctx else "") for i, r in enumerate(rows)]
            emails = "\n\n".join(parts)
            bad_idx: set[int] = set()
            try:
                reply = await llm.chat(cfg.model(deep=True), "你从邮件里抽信息。只输出 JSON。", [{"role": "user", "content": EXTRACT.format(emails=emails)}], [], max_tokens=16384)
                found = parse_extract(reply.text)
            except MailError as exc:
                if len(rows) == 1:
                    async with pool.acquire() as conn:
                        await conn.execute("UPDATE mail_messages SET status='failed', error=$2, attempts=attempts+1, extracted_at=now() WHERE id = ANY($1::text[])",
                                           [r["id"] for r in rows], str(exc)[:200])
                    counts["failed"] += 1
                    continue
                # 一批多封里模型偶尔把 JSON 写坏，当场拆开逐封重抽，只有单封也坏的才记一次失败
                found = []
                bad_err: dict[int, str] = {}
                for i in range(len(rows)):
                    try:
                        one = await llm.chat(cfg.model(deep=True), "你从邮件里抽信息。只输出 JSON。",
                                             [{"role": "user", "content": EXTRACT.format(emails=parts[i])}], [], max_tokens=16384)
                        found.extend({**it, "i": i} for it in parse_extract(one.text) if isinstance(it, dict))   # 这次只给了一封
                    except (LLMError, MailError) as e1:
                        bad_err[i] = str(e1)[:200]
                if bad_err:
                    bad_idx = set(bad_err)
                    async with pool.acquire() as conn:
                        for i, err in bad_err.items():
                            await conn.execute("UPDATE mail_messages SET status='failed', error=$2, attempts=attempts+1, extracted_at=now() WHERE id = $1",
                                               rows[i]["id"], err)
                    counts["failed"] += len(bad_err)
            except LLMError as exc:
                async with pool.acquire() as conn:
                    # 记一次尝试，一小时后再试，最多 MAX_ATTEMPTS 次（回归：曾标成 failed 就永远不再抽，网关抖一次那批信就漏了）
                    await conn.execute("UPDATE mail_messages SET status='failed', error=$2, attempts=attempts+1, extracted_at=now() WHERE id = ANY($1::text[])",
                                       [r["id"] for r in rows], str(exc)[:200])
                counts["failed"] += len(rows)
                continue
            infos: dict[int, dict[str, Any]] = {}
            charges: dict[int, list[dict[str, Any]]] = {}
            for it in found:
                if isinstance(it, dict) and isinstance(it.get("i"), int) and 0 <= it["i"] < len(rows):
                    infos.setdefault(it["i"], _clean_info(it))
                    charges.setdefault(it["i"], []).extend(_charges_of(it))
            async with pool.acquire() as conn, conn.transaction():
                # 两次抽取同时跑（定时、立即同步、刚连上）会拿到同一批 new 的信：锁住这批行再看一眼，别人已经抽完的就跳过，
                # 不然同一封信的扣费和流水会进两遍（2026-11-07 线上 39 封信重复入账）
                still = {x["id"] for x in await conn.fetch("SELECT id FROM mail_messages WHERE id = ANY($1::text[]) AND status IN ('new', 'failed') FOR UPDATE",
                                                          [r["id"] for r in rows])}   # failed 是在重试的那批，也算还没抽
                rules = await attention.list_rules(conn)
                known_emails = await known_person_emails(conn, sealer)
                hifi_orders = await attention.collect_batch_mercari_shops_hifi_orders(conn, sealer, rows, infos)
                for i, r in enumerate(rows):
                    if i in bad_idx:
                        continue           # 单封重抽也失败的，上面已记失败，等下次再试
                    if r["id"] not in still:
                        counts["skip"] += 1
                        continue
                    lab = labels.get(i, {})
                    info = infos.get(i)
                    valid_charges = filter_extracted_charges(
                        sealer.open(r["subject"]) or "", sealer.open(r["body"]) if r["body"] else "",
                        charges.get(i, []), is_summary_hint=bool((info or {}).get("is_statement_summary")),
                    )
                    for c in valid_charges:
                        hit = lab.get(c.get("of", ""))
                        sub_hit = lab.get(c.get("sub", ""))
                        got = await save_charge(
                            conn, r, c,
                            hit[1] if hit and hit[0] == "charge" else None,
                            sub_hit[1] if sub_hit and sub_hit[0] == "sub" else None,
                        )
                        counts["charges"] += got == "saved"
                        counts["voided"] += got == "voided"
                    fin_hooks = domain_registry.get_mail_finance_hooks()
                    for sn in (info or {}).get("sub_notices", []):
                        sh = lab.get(sn.get("sub", ""))
                        if sh and sh[0] == "sub" and fin_hooks is not None:
                            await fin_hooks.link_subscription_notice_fn(
                                conn,
                                r["id"],
                                sh[1],
                                sn.get("scheduled_on") or (info or {}).get("due"),
                                sn.get("amount"),
                                sn.get("currency") or "JPY",
                            )
                    done_ids = [lab[x][1] for x in (info or {}).get("resolves", []) if x in lab and lab[x][0] == "todo"]
                    if done_ids:   # 模型读出这封信把哪几件旧待办办完了（审核通过、已退款……）
                        counts["resolved"] += await info_done(conn, done_ids)
                    if info:
                        sender_str = sealer.open(r["sender"]) or ""
                        subj_str = sealer.open(r["subject"]) or ""
                        body_plain = sealer.open(r["body"]) if r["body"] else ""
                        order_ref = extract_order_ref(subj_str, info["summary"], body_plain, domain=r["sender_domain"] or "", sender=sender_str)[:80]
                        addr = parseaddr(sender_str)[1].lower()
                        effect, matched = attention.evaluate_mail(
                            rules, sender=sender_str, domain=r["sender_domain"] or "", list_id=r["list_id"] or "",
                            subject=subj_str, summary=info["summary"], kind=info["kind"], due=info["due"],
                            known_person=bool(addr and addr in known_emails), action=info["action"], body=body_plain, order_ref=order_ref, known_hifi_orders=hifi_orders)
                        muted_key = auto_mute_key(sender_str, r["sender_domain"], subj_str, info["summary"], info["action"])
                        needs_act = bool(info["action"])
                        if effect == "mute" or auto_mute_wins(effect, matched, muted_key):
                            needs_act = False
                            info["important"] = False
                            ak_pair = ("none", False)
                            await coalescer.record_quiet(
                                conn, sealer, source="mail", kind=info["kind"] or "", title=subj_str, tier="mute",
                                rule_key=str((matched or {}).get("rule_key") or muted_key),
                                dedupe_key=f"mail:{r['id']}")
                            if effect == "mute" and matched and not matched.get("shadow"):
                                notice = await attention.record_first_hit_and_pop_notice(conn, matched.get("id"))
                                if notice:
                                    await attention.stash_first_notice(conn, notice)
                        else:
                            if effect == "quiet":
                                info["important"] = False
                            ak_pair = classify_action(
                                info["kind"], info["summary"], info["action"], r["sender_domain"], subj_str,
                                info.get("model_action_kind"), sender=sender_str,
                            )
                        existing_done_at = await conn.fetchval(
                            "SELECT done_at FROM mail_info WHERE message_id=$1", r["id"],
                        )
                        already_done = existing_done_at is not None
                        covered_by_site = False
                        if needs_act and not already_done and jimoty.is_jimoty_post_ref(order_ref):
                            covered_by_site = await jimoty.is_mail_covered_by_site_state(conn, order_ref, r["received_at"])
                            if covered_by_site:
                                needs_act = False
                        if already_done:
                            needs_act = False
                        await conn.execute(
                            """INSERT INTO mail_info(message_id, account, received_at, sender, sender_domain, kind, summary, action, needs_action, due, important,
                                                     action_kind, can_agent_act, order_ref, done_at)
                               VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12, $13, $14, CASE WHEN $15::boolean THEN now() ELSE NULL END)
                               ON CONFLICT (message_id) DO UPDATE SET
                                   order_ref = CASE WHEN mail_info.order_ref = '' THEN EXCLUDED.order_ref ELSE mail_info.order_ref END,
                                   done_at = COALESCE(mail_info.done_at, EXCLUDED.done_at),
                                   needs_action = CASE WHEN COALESCE(mail_info.done_at, EXCLUDED.done_at) IS NOT NULL THEN false ELSE mail_info.needs_action END
                               WHERE mail_info.order_ref = '' OR (COALESCE(mail_info.done_at, EXCLUDED.done_at) IS NOT NULL AND (mail_info.done_at IS NULL OR mail_info.needs_action))""",
                            r["id"], r["account"], r["received_at"], r["sender"], r["sender_domain"], mail_triage.normalize_extracted_kind(info["kind"], r["sender_domain"], info["summary"], info["action"]), sealer.seal(info["summary"]),
                            sealer.seal(info["action"]), needs_act, info["due"], info["important"], *ak_pair, order_ref, covered_by_site)
                        if needs_act and not already_done:
                            await jimoty.collapse_older_post_todos(conn, order_ref, r["id"], r["received_at"])
                        counts["info"] += 1
                        counts["todo"] += needs_act
                        # 要回、要办的信交给她看（计划阶段 1.2）：认识的人和有期限的当场交，别的攒 15 分钟一批。
                        # 只交两天内收到的：新连邮箱第一次同步会补收很多旧信，不能一下全塞给她；已标处理的重抽不再重交
                        if needs_act and not already_done and not covered_by_site and effect not in ("mute", "quiet") and r["received_at"] > datetime.now(timezone.utc) - timedelta(days=2):
                            await coalescer.ingest_mail_signal(
                                conn, sealer, message_id=r["id"], sender=sender_str, domain=r["sender_domain"] or "",
                                list_id=r["list_id"] or "", subject=subj_str, summary=info["summary"], mail_kind=info["kind"] or "other",
                                due=info["due"], known_person=bool(addr and addr in known_emails), order_ref=order_ref,
                                received_at=r["received_at"])
                    if info is None and not charges.get(i):
                        # 模型批量返回时漏掉这封信：推进 attempts 与 extracted_at，避免同轮死循环重抽 600 次烧额度
                        counts["failed"] += 1
                        await conn.execute(
                            "UPDATE mail_messages SET status='failed', attempts=attempts+1, extracted_at=now(), error=$2 WHERE id=$1",
                            r["id"], "模型本批未返回该封摘要，待下轮冷却后重试",
                        )
                        continue
                    counts["done"] += 1
                    extra_toks: list[str] = []
                    if info and sealer.ready:
                        extra_blob = " ".join(p for p in (info.get("summary") or "", info.get("action") or "") if p)
                        if extra_blob:
                            extra_toks = sealer.blind_tokens(extra_blob, max_tokens=64)
                    if extra_toks:
                        await conn.execute(
                            """UPDATE mail_messages
                               SET status='done', body='', extracted_at=now(),
                                   search_tokens = (
                                     SELECT ARRAY(
                                       SELECT x FROM (
                                         SELECT DISTINCT ON (x) x, ord
                                         FROM unnest($2::text[] || search_tokens) WITH ORDINALITY AS t(x, ord)
                                         ORDER BY x, ord
                                       ) dedup
                                       ORDER BY ord
                                       LIMIT 512
                                     )
                                   )
                               WHERE id=$1""",
                            r["id"], extra_toks,
                        )
                    else:
                        await conn.execute("UPDATE mail_messages SET status='done', body='', extracted_at=now() WHERE id=$1", r["id"])  # 给模型读的那份用完就清；完整原文在 sealed_body 里留着
        if counts["failed"] > 0:
            await ops_health.note("mail", False, f"邮件抽取有 {counts['failed']} 封失败待重试", pool=pool)
        elif counts["done"] > 0:
            await ops_health.note("mail", True, pool=pool)
        if counts["done"] > 0:
            async with pool.acquire() as conn:
                await backfill_action_kinds(conn, sealer)
        if counts["charges"] > 0 or counts["todo"] > 0:
            async with pool.acquire() as conn:
                await post_extract_events(conn, sealer, clock.today())
    finally:
        await llm.aclose()
        if llm_fast is not None:
            await llm_fast.aclose()
    if l1_settled:
        counts["l1_settled"] = l1_settled
    return counts


async def info(conn: asyncpg.Connection, sealer: Sealer, days: int = 14, kind: str | None = None, important: bool = False, todo: bool = False,
               limit: int = 60, *, include_suppressed: bool = False) -> list[dict[str, Any]]:
    """从信里抽出来的信息，新到旧。todo=True 只要还没处理的「要你做」；important=True 只要要紧的。"""
    q = ["i.received_at > now() - make_interval(days => $1)"]
    args: list[Any] = [max(1, min(int(days or 14), 400))]
    if kind:
        args.append(kind)
        q.append(f"i.kind = ${len(args)}")
    if important:
        q.append("i.important")
    if todo:
        q.append("i.needs_action AND i.done_at IS NULL")
    lim = max(1, min(int(limit or 60), 200))
    args.append(lim if include_suppressed else min(lim + 60, 260))
    rows = await conn.fetch(
        f"""SELECT i.*, m.subject AS msg_subject, m.list_id AS msg_list_id, m.thread_id AS msg_thread_id
            FROM mail_info i
            LEFT JOIN mail_messages m ON m.id = i.message_id
            WHERE {' AND '.join(q)}
            ORDER BY i.received_at DESC LIMIT ${len(args)}""",
        *args,
    )
    out = []
    for r in rows:
        summary, action = sealer.open(r["summary"]), sealer.open(r["action"])
        ak, can = r["action_kind"], r["can_agent_act"]
        sender = sealer.open(r["sender"]) or ""
        subject = sealer.open(r["msg_subject"]) if r["msg_subject"] else ""
        list_id = str(r["msg_list_id"] or "")
        thread_key = str(r["msg_thread_id"] or "").strip() or r["message_id"]
        if ak == "none" and r["needs_action"]:   # 053 之前的存量：按内容现判，不假装她能办
            ak, can = classify_action(r["kind"], summary, action, r["sender_domain"], subject, sender=sender)
            if ak == "none":
                ak = "human_only"
        out.append({"id": r["message_id"], "thread_key": thread_key, "account": r["account"], "received_at": r["received_at"].isoformat(), "from": sender or r["sender_domain"],
                    "domain": r["sender_domain"], "subject": subject, "list_id": list_id, "order_ref": r["order_ref"] or "",
                    "kind": r["kind"], "summary": summary, "action": action, "due": r["due"].isoformat() if r["due"] else None,
                    "important": r["important"], "needs_action": bool(r["needs_action"]), "done": r["done_at"] is not None, "action_kind": ak, "can_agent_act": bool(can) and ak in AGENT_KINDS})
    return out[:lim] if include_suppressed else await attention.filter_mercari_shops_hifi_mail_items(conn, sealer, out, lim)


HOME_DAYS, HOME_AHEAD, HOME_MAX = 7, 30, 12   # 首页：没截止的看最近 7 天的信，有截止的看 3 天前到 30 天后，最多 12 行


def _open_todo(x: dict[str, Any], today: date) -> bool:
    if x["due"]:
        return today - timedelta(days=3) <= date.fromisoformat(x["due"]) <= today + timedelta(days=HOME_AHEAD)
    return clock.local_date(datetime.fromisoformat(x["received_at"])) >= today - timedelta(days=HOME_DAYS)


async def todo_groups(conn: asyncpg.Connection, sealer: Sealer, today: date) -> list[dict[str, Any]]:
    """信里要你做的、还没处理的，同一个发件方的同类信并成一组（比如十几封 Google 安全提醒算一行）。
    每组带最新那封的摘要和要做的事、最早的截止日、组里所有邮件编号（「都处理了」一次标完）。
    要紧的排最前（比如 Gmail 快停、账号被限制），同样要紧的再按截止日、收到时间排。"""
    groups: dict[tuple[str, str, str], dict[str, Any]] = {}
    rules = await attention.list_rules(conn)
    known_emails = await known_person_emails(conn, sealer)
    for x in await info(conn, sealer, days=90, todo=True, limit=200):   # 新到旧，组里第一封就是最新的
        if not _open_todo(x, today):
            continue
        sender = x.get("from") or ""
        subject = x.get("subject") or ""
        list_id = x.get("list_id") or ""
        addr = parseaddr(sender)[1].lower()
        due = date.fromisoformat(x["due"]) if x.get("due") else None
        effect, matched = attention.evaluate_mail(
            rules, sender=sender, domain=x.get("domain") or "", list_id=list_id, subject=subject, summary=x.get("summary") or "",
            kind=x.get("kind") or "", due=due, known_person=bool(addr and addr in known_emails), action=x.get("action") or "", order_ref=x.get("order_ref") or "")
        if effect == "mute" or auto_mute_wins(effect, matched, auto_mute_key(sender, x.get("domain") or "", subject, x.get("summary") or "", x.get("action") or "")):
            continue
        ak, can = x.get("action_kind"), x.get("can_agent_act")
        if ak == "none" and x.get("action"):
            ak, can = classify_action(x["kind"], x["summary"], x["action"], x["domain"], subject, sender=sender)
        x = {**x, "action_kind": ak, "can_agent_act": bool(can) and ak in AGENT_KINDS, "can_draft_reply": ak == "draft_reply" and bool(can) and not is_noreply_sender(sender, x.get("domain") or "")}
        group_ref = x["order_ref"] if jimoty.is_jimoty_post_ref(x.get("order_ref")) else ""
        g = groups.setdefault((x["domain"], x["kind"], group_ref), {**x, "ids": [], "count": 0, "can_draft_reply": x["can_draft_reply"]})
        g["ids"].append(x["id"])
        g["count"] += 1
        if x["due"] and (not g["due"] or x["due"] < g["due"]):
            g["due"] = x["due"]
        g["important"] = g["important"] or x["important"]
        if x["action_kind"] == "human_only":   # 一组里只要有一封是只能本人办的，整组就不挂「替我办」
            g["action_kind"], g["can_agent_act"] = "human_only", False
    for g in groups.values():
        g["in_days"] = (date.fromisoformat(g["due"]) - today).days if g.get("due") else None
    return sorted(groups.values(), key=lambda g: (not g["important"], g["due"] is None, g["due"] or "", -datetime.fromisoformat(g["received_at"]).timestamp()))


async def info_today(conn: asyncpg.Connection, sealer: Sealer, today: date) -> dict[str, Any]:
    """首页用：要你做的（分组，最多 HOME_MAX 行，其余在邮箱页），和最近 3 天要紧但不用做什么的。"""
    groups = await todo_groups(conn, sealer, today)
    notable = [x for x in await info(conn, sealer, days=3, important=True, limit=30) if not x["action"]]
    return {"todo": groups[:HOME_MAX], "todo_more": max(0, len(groups) - HOME_MAX), "todo_total": sum(g["count"] for g in groups), "notable": notable[:15]}


def todo_key(domain: str, kind: str) -> str:
    """管家从一组邮件待办生成的提醒用的 key（同一发件方的同类信一组）。"""
    return "mail-todo:" + re.sub(r"[^a-z0-9_\-]+", "-", f"{domain or 'mail'}-{kind}".lower()).strip("-")[:55]


async def info_done(conn: asyncpg.Connection, ids: str | list[str]) -> int:
    """标成处理了；返回标了几封。这一组信都处理完了，管家从它生成的「重要邮件待办」提醒也跟着关，不再挂在首页。"""
    ids = [ids] if isinstance(ids, str) else [str(i) for i in ids][:500]
    rows = await conn.fetch("UPDATE mail_info SET done_at=now() WHERE message_id = ANY($1::text[]) AND done_at IS NULL RETURNING sender_domain, kind", ids)
    closed_keys: list[str] = []
    for dom, kind in {(r["sender_domain"], r["kind"]) for r in rows}:
        left = await conn.fetchval(   # 组里还挂在首页上的（和 _open_todo 同一个窗口）
            """SELECT 1 FROM mail_info WHERE sender_domain=$1 AND kind=$2 AND needs_action AND done_at IS NULL
                 AND CASE WHEN due IS NOT NULL THEN due BETWEEN current_date - 3 AND current_date + $3::int
                          ELSE received_at >= current_date - $4::int END LIMIT 1""", dom, kind, HOME_AHEAD, HOME_DAYS)
        if not left:
            closed_keys.append(todo_key(dom, kind))
    if closed_keys:
        fin_hooks = domain_registry.get_mail_finance_hooks()
        if fin_hooks is not None:
            await fin_hooks.close_todo_group_cards_fn(conn, closed_keys)
    if rows:
        await jimoty.close_linked_dossiers_for_mail_ids(conn, None, ids)
    return len(rows)


async def reopen_info_done(conn: asyncpg.Connection, ids: str | list[str]) -> int:
    """撤销「标成处理了」：把对应邮件的 done_at 放回 NULL，返回实际重开数（供 card_actions 撤销调用）。"""
    clean_ids = [ids] if isinstance(ids, str) else [str(i) for i in ids][:500]
    if not clean_ids:
        return 0
    return int(
        await conn.fetchval(
            "WITH r AS (UPDATE mail_info SET done_at=NULL WHERE message_id = ANY($1::text[]) AND done_at IS NOT NULL RETURNING 1) SELECT count(*) FROM r",
            clean_ids,
        ) or 0
    )


async def suppress_info_action(conn: asyncpg.Connection, message_id: str) -> None:
    """抑制单封邮件待办/重要标记（供 attention 卖家侧噪音过滤调用，不删原信）。"""
    await conn.execute(
        "UPDATE mail_info SET needs_action=false, important=false, action_kind='none', can_agent_act=false WHERE message_id=$1",
        message_id,
    )


async def mark_jimoty_info_done_by_ids(conn: asyncpg.Connection, ids: list[str]) -> list[tuple[str, str]]:
    """按显式 mail_ids 结办未处理的 jmty.jp 邮件待办，返回 [(message_id, thread_id)]。"""
    if not ids:
        return []
    rows = await conn.fetch(
        """UPDATE mail_info mi
           SET done_at = now()
           FROM mail_messages mm
           WHERE mi.message_id = mm.id
             AND mi.message_id = ANY($1::text[])
             AND mi.done_at IS NULL
             AND (lower(mi.sender_domain) = 'jmty.jp' OR lower(mi.sender_domain) LIKE '%.jmty.jp')
           RETURNING mi.message_id, mm.thread_id""",
        ids,
    )
    return [(str(r["message_id"]), str(r["thread_id"] or "")) for r in rows]


async def mark_jimoty_info_done_by_post_ref(
    conn: asyncpg.Connection,
    post_ref: str,
    cutoff: datetime,
) -> list[tuple[str, str]]:
    """按稳定帖子键结办不晚于 cutoff 的 jmty.jp 邮件待办，返回 [(message_id, thread_id)]。"""
    rows = await conn.fetch(
        """UPDATE mail_info mi
           SET done_at = now()
           FROM mail_messages mm
           WHERE mi.message_id = mm.id
             AND mi.order_ref = $1
             AND mi.done_at IS NULL
             AND mi.received_at <= $2
             AND (lower(mi.sender_domain) = 'jmty.jp' OR lower(mi.sender_domain) LIKE '%.jmty.jp')
           RETURNING mi.message_id, mm.thread_id""",
        post_ref,
        cutoff,
    )
    return [(str(r["message_id"]), str(r["thread_id"] or "")) for r in rows]


async def mark_jimoty_legacy_info_done(conn: asyncpg.Connection, message_id: str, order_ref: str) -> None:
    """为历史缺 order_ref 的 jmty.jp 邮件补写帖子键并结办。"""
    await conn.execute(
        "UPDATE mail_info SET order_ref = $2, done_at = now() WHERE message_id = $1 AND done_at IS NULL",
        message_id,
        order_ref,
    )


async def update_info_order_ref(conn: asyncpg.Connection, message_id: str, order_ref: str) -> None:
    """仅当 order_ref 为空时补写单号/帖子键。"""
    await conn.execute(
        "UPDATE mail_info SET order_ref=$2 WHERE message_id=$1 AND order_ref=''",
        message_id,
        order_ref,
    )


async def collapse_older_info_todos(
    conn: asyncpg.Connection,
    order_ref: str,
    latest_message_id: str,
    received_at: datetime,
) -> None:
    """同一帖子/单号连发多封提醒时，将更早未结的旧待办标成已完成，保留最新一封。"""
    await conn.execute(
        """UPDATE mail_info SET done_at = now()
           WHERE order_ref = $1 AND message_id <> $2 AND done_at IS NULL AND received_at <= $3""",
        order_ref,
        latest_message_id,
        received_at,
    )


def register_mail_info_writer() -> None:
    domain_registry.register_mail_info_writer(
        domain_registry.MailInfoWriter(
            reopen_done_fn=reopen_info_done,
            suppress_action_fn=suppress_info_action,
            mark_jimoty_done_by_ids_fn=mark_jimoty_info_done_by_ids,
            mark_jimoty_done_by_post_ref_fn=mark_jimoty_info_done_by_post_ref,
            mark_jimoty_legacy_done_fn=mark_jimoty_legacy_info_done,
            update_order_ref_fn=update_info_order_ref,
            collapse_older_post_todos_fn=collapse_older_info_todos,
        )
    )


register_mail_info_writer()


_UNMUTEABLE_REMIND_KINDS = frozenset({"bill", "deadline", "school", "renewal", "charge"})


def remind_muted_blocks(kind: str, muted: bool) -> bool:
    """向后兼容转发：账单、截止日、学校、续费、大额扣费绝不被「提醒」静音吞掉。"""
    hooks = domain_registry.get_mail_finance_hooks()
    if hooks is not None:
        return hooks.remind_muted_blocks_fn(kind, muted)
    return False if kind in _UNMUTEABLE_REMIND_KINDS else bool(muted)


async def post_extract_events(conn: asyncpg.Connection, sealer: Sealer, today_: date) -> dict[str, int]:
    """向后兼容转发：委托核心 finance_mail_ingest 钩子同步收支流水并生成财务提醒卡。"""
    hooks = domain_registry.get_mail_finance_hooks()
    if hooks is None:
        return {"tx_synced": 0, "suggestions": 0}
    return await hooks.post_extract_events_fn(conn, sealer, today_)


# ---------- 订阅表与人脉向后兼容薄转发（实体已迁至 subscriptions.py / domains.py） ----------

MONTHLY = _subscriptions.MONTHLY
subscriptions = _subscriptions.subscriptions
save_manual_subscription = _subscriptions.save_manual_subscription
mute_subscription = _subscriptions.mute_subscription
sync_person_contacts = domains.sync_person_contacts


async def known_person_emails(conn: asyncpg.Connection, sealer: Sealer) -> set[str]:
    hooks = domain_registry.get_mail_contacts_hooks()
    if hooks is not None:
        return await hooks.known_person_emails_fn(conn, sealer)
    return await domains.known_person_emails(conn, sealer)


async def status(conn: asyncpg.Connection, sealer: Sealer, settings: Settings) -> dict[str, Any]:
    client = await load_client(conn, sealer)
    main = await conn.fetchval(f"SELECT email FROM mail_accounts ORDER BY {PRIMARY_ORDER} LIMIT 1", await primary_setting(conn))
    accounts = []
    for r in await conn.fetch("SELECT * FROM mail_accounts ORDER BY kind, email"):
        is_primary = r["email"] == main
        badge_label, color_tag = account_badge(r, primary=is_primary)
        accounts.append({
            "email": r["email"], "kind": r["kind"],
            "provider": IMAP_PROVIDERS.get(r["provider"], {}).get("label", "Gmail") if r["kind"] == "imap" else "Gmail",
            "primary": is_primary, "display_label": r["display_label"] or "", "badge_label": badge_label, "color_tag": color_tag,
            "connected_at": r["connected_at"].isoformat(), "last_sync": r["last_sync"].isoformat() if r["last_sync"] else None,
            "last_error": r["last_error"], "messages": r["messages_seen"], "needs_reauth": r["needs_reauth"],
            "can_send": r["kind"] == "imap" or SEND_SCOPE in r["scope"].split(),
            "can_modify": r["kind"] == "imap" or MODIFY_SCOPE in r["scope"].split(),
            "calendar": r["kind"] == "gmail" and bool(set(r["scope"].split()) & set(CAL_SCOPES)),
            "calendar_write": r["kind"] == "gmail" and bool(set(r["scope"].split()) & set(CAL_WRITE_SCOPES)),
        })
    counts = {r["status"]: r["n"] for r in await conn.fetch("SELECT status, count(*) AS n FROM mail_messages GROUP BY status")}
    fin_hooks = domain_registry.get_mail_finance_hooks()
    charges_count = await fin_hooks.count_active_charges_fn(conn) if fin_hooks is not None else 0
    return {"redirect_uri": redirect_uri(settings), "client_id": client.client_id if client else "", "has_secret": bool(client and client.client_secret),
            "imap_providers": [{"id": k, "label": v["label"], "host": v["host"], "how": v["how"]} for k, v in IMAP_PROVIDERS.items()],
            "accounts": accounts, "messages": counts, "charges": charges_count}


async def run_mail(pool: asyncpg.Pool, sealer: Sealer, brain: Any, interval: float = 600) -> None:   # 每 10 分钟增量收一次新信
    await anyio.sleep(15)
    while True:
        try:
            out = await sync_and_extract(pool, sealer, brain)
            if not out.get("busy"):   # 另一轮在跑：这一轮什么都没收，不记成功
                async with pool.acquire() as conn:
                    await heartbeat(conn, "mail")
        except Exception:  # noqa: BLE001 — 邮箱挂了不能拖垮服务
            log.exception("mail sync failed")
        await anyio.sleep(interval)


MAIL_LOCK = 0x616C6D61   # 收信加抽取的全库锁（pg advisory lock），别的进程（手动补收脚本）也认这把


async def sync_and_extract(pool: asyncpg.Pool, sealer: Sealer, brain: Any, http_transport: httpx.AsyncBaseTransport | None = None) -> dict[str, Any]:
    """收信再抽信息。同一时间只跑一轮：已经有一轮在跑（定时、立即同步、刚连上、手动脚本）就直接返回 busy，新信下一轮收。"""
    async with pool.acquire() as lock:
        if not await lock.fetchval("SELECT pg_try_advisory_lock($1)", MAIL_LOCK):
            return {"busy": True}
        try:
            return await _sync_and_extract(pool, sealer, brain, http_transport)
        finally:
            await lock.execute("SELECT pg_advisory_unlock($1)", MAIL_LOCK)


async def sync_now(
    pool: asyncpg.Pool,
    sealer: Sealer,
    http_transport: httpx.AsyncBaseTransport | None = None,
    *,
    account_email: str | None = None,
) -> dict[str, Any]:
    """现在收一次信：只收，不抽信息（邮箱页点「刷新」用；新信的信息由下一轮定时收信或调用方另起的一轮来抽）。
    和定时收信认同一把锁：已经有一轮在跑就返回 {"busy": True}，不排队也不另开一轮。
    收了就返回 {"synced": {邮箱: 新收到几封 | "失败：原因"}}，和 sync() 一样。"""
    async with pool.acquire() as lock:
        if not await lock.fetchval("SELECT pg_try_advisory_lock($1)", MAIL_LOCK):
            return {"busy": True}
        try:
            async with httpx.AsyncClient(timeout=httpx.Timeout(30.0, connect=10.0), transport=http_transport, headers={"User-Agent": "alife-mail"}) as http:
                return {"synced": await sync(pool, sealer, http, account_email=account_email)}
        finally:
            await lock.execute("SELECT pg_advisory_unlock($1)", MAIL_LOCK)


async def process_mail_timers(pool: asyncpg.Pool, sealer: Sealer) -> dict[str, int]:
    """在现有收信循环末尾顺手巡检延后与等回复到期时钟（委托至 mail_triage，不新增定时服务）。"""
    return await mail_triage.process_mail_timers(pool, sealer, _event_coalescer())


async def _sync_and_extract(pool: asyncpg.Pool, sealer: Sealer, brain: Any, http_transport: httpx.AsyncBaseTransport | None) -> dict[str, Any]:
    try:
        async with httpx.AsyncClient(timeout=httpx.Timeout(30.0, connect=10.0), transport=http_transport, headers={"User-Agent": "alife-mail"}) as http:
            synced = await sync(pool, sealer, http)
    except Exception as exc:
        await ops_health.note("mail", False, f"收信出错：{type(exc).__name__}", pool=pool)
        raise
    # 收信通不通记进故障表（ops_health 的「邮件」）：有邮箱没收成算失败，全收成才算成功
    failed = [v.removeprefix("失败：") for v in synced.values() if isinstance(v, str) and v.startswith("失败")]
    if failed:
        await ops_health.note("mail", False, f"{len(failed)} 个邮箱没收成：{failed[0][:200]}", pool=pool)
    elif synced:
        await ops_health.note("mail", True, pool=pool)
    timers = await process_mail_timers(pool, sealer)
    if not synced:
        return {"timers": timers} if (timers["snooze_woken"] or timers["waiting_woken"]) else {}
    got = await extract(pool, sealer, await brain.config(), transport=getattr(brain, "transport", None))
    if any(isinstance(v, int) and v for v in synced.values()) or got["charges"]:
        log.info("mail: synced %s, extracted %s", synced, got)
    return {"synced": synced, "extracted": got, "timers": timers}


domain_registry.register_mail_projection_provider(
    info_fn=info,
    info_today_fn=info_today,
    todo_groups_fn=todo_groups,
)
