"""邮件 L1 快模型初筛漏斗、到期时钟巡检与智能发件人门卫分流引擎（M4 + v3）。

层级约束：仅依赖 attention / clock / streams / brain.llm / seal，绝不反向引入 mail / mailbox / mail_threads，零延迟导入。
"""

from __future__ import annotations

import json
import logging
import re
from collections.abc import Awaitable, Callable
from datetime import datetime, timezone
from typing import Any

import anyio
import asyncpg

from . import attention, clock, streams
from .brain.llm import LLM, Config, LLMError
from .seal import Sealer

log = logging.getLogger("hakoniwa.mail_triage")

TRIAGE_PROMPT = """判断下面每封邮件是否需要进一步精抽，输出 JSON 数组（不要其它文字）：
[{{"i": 序号, "escalate": true或false, "kind": "notice|promo|social|other", "summary": "≤20字中文摘要", "important": false}}]

严格规则（宁可升级，绝不漏掉重要信）：
- 凡涉及金额/扣费/账单/订单/物流/订阅续费/截止日/日程/需要回复或操作/安全告警/熟人或人工来信，必须设 "escalate": true。
- 只有纯群发推广、电子报、社交互动通知、完全无需操作且无消费记录的常规系统通知，才可设 "escalate": false 并给简短 summary。

{emails}"""

_L1_SAFE_KINDS = frozenset({"notice", "promo", "social", "other"})

# ---------- 智能门卫与平台聚合分流常量（v3） ----------

ROUTES = ("focus", "bundle", "archive")
MATCH_TYPES = ("sender", "domain", "base_domain")
ROUTE_CATEGORIES = ("auto", "finance", "school", "feed", "archive")

# 常见高频自动化/电商/跳蚤/支付平台域名（未显式设规则时默认进入「自动聚合」，不淹没「值得看」重点收件箱）
AUTOMATED_BASE_DOMAINS: frozenset[str] = frozenset({
    "mercari.jp",
    "mercari-shops.com",
    "mercari.com",
    "paypay.ne.jp",
    "paypay-corp.co.jp",
    "paypay-card.co.jp",
    "paypay-bank.co.jp",
    "snkrdunk.com",
    "weverse.io",
    "ebay.com",
    "ebay.co.jp",
    "ebay.co.uk",
    "ebay.ca",
    "ebay.de",
    "ebay.com.au",
    "fril.jp",
    "amazon.co.jp",
    "amazon.com",
    "rakuten.co.jp",
    "komoju.com",
    "kuronekoyamato.co.jp",
    "pokemoncenter-online.com",
    "suruga-ya.jp",
    "kimisuka.com",
    "offerbox.jp",
    "linkedin.com",
    "youtube.com",
    "moomoo.com",
    "linkora.com",
    "so-net.ne.jp",
    "povo.jp",
    "cmbchina.com",
    "slack.com",
    "cloudflare.com",
    "github.com",
})

AUTOMATED_EXACT_DOMAINS: frozenset[str] = frozenset({
    "email.apple.com",
    "orders.apple.com",
    "accounts.google.com",
    "mail.yahoo.co.jp",
    "emagazine.rakuten.co.jp",
    "email.openai.com",
    "tm.openai.com",
    "notify.cloudflare.com",
    "em1.cloudflare.com",
    "japan.ebay.com",
    "emails.povo.jp",
    "message.cmbchina.com",
    "notification.jp.moomoo.com",
})

# 已知高频平台友好展示名（用于「自动聚合」簇标题）
PLATFORM_LABELS: dict[str, str] = {
    "mercari.jp": "メルカリ · 煤炉",
    "mercari-shops.com": "メルカリ Shops",
    "mercari.com": "Mercari",
    "paypay.ne.jp": "PayPay · 佩佩",
    "paypay-corp.co.jp": "PayPay",
    "paypay-card.co.jp": "PayPay カード",
    "paypay-bank.co.jp": "PayPay 銀行",
    "mail.yahoo.co.jp": "Yahoo! / 佩佩フリマ",
    "email.apple.com": "Apple 收据与订阅",
    "orders.apple.com": "Apple 订单",
    "weverse.io": "Weverse",
    "ebay.com": "eBay",
    "japan.ebay.com": "eBay Japan",
    "ebay.co.jp": "eBay Japan",
    "ebay.co.uk": "eBay UK",
    "ebay.ca": "eBay CA",
    "ebay.de": "eBay DE",
    "ebay.com.au": "eBay AU",
    "fril.jp": "楽天ラクマ",
    "snkrdunk.com": "SNKRDUNK",
    "kuronekoyamato.co.jp": "黑猫宅急便",
    "komoju.com": "KOMOJU 支付",
    "amazon.co.jp": "Amazon.co.jp",
    "amazon.com": "Amazon",
    "pokemoncenter-online.com": "Pokémon Center",
    "rakuten.co.jp": "乐天 Rakuten",
    "emagazine.rakuten.co.jp": "乐天推送",
    "suruga-ya.jp": "骏河屋",
    "accounts.google.com": "Google 账号安全",
    "google.com": "Google 通知",
    "github.com": "GitHub",
    "notify.cloudflare.com": "Cloudflare 通知",
    "em1.cloudflare.com": "Cloudflare",
    "so-net.ne.jp": "So-net 网络",
    "povo.jp": "povo 通讯",
    "emails.povo.jp": "povo 通讯",
    "message.cmbchina.com": "招商银行",
    "kimisuka.com": "キミスカ",
    "offerbox.jp": "OfferBox",
    "youtube.com": "YouTube",
    "linkedin.com": "LinkedIn",
    "slack.com": "Slack",
    "email.openai.com": "OpenAI",
    "tm.openai.com": "OpenAI",
    "x.ai": "xAI",
    "notification.jp.moomoo.com": "moomoo 证券",
}

AUTOMATED_KINDS: frozenset[str] = frozenset({
    "receipt", "order", "shipping", "newsletter", "promo", "social", "notice", "account", "other",
})
FOCUS_KINDS: frozenset[str] = frozenset({
    "personal", "school", "work", "deadline", "appointment", "travel",
})
FINANCE_KINDS: tuple[str, ...] = ("receipt", "order", "shipping", "bill")
SCHOOL_KINDS: tuple[str, ...] = ("school", "deadline", "appointment")

# 电商 / 跳蚤 / 快递 / 支付平台域名：这类域名的发货期限、预计派送日等严禁混入「学校日程」
COMMERCE_SHIPPING_BASE_DOMAINS: frozenset[str] = frozenset({
    "mercari.jp", "mercari-shops.com", "mercari.com",
    "ebay.com", "ebay.co.jp", "ebay.co.uk", "ebay.ca", "ebay.de", "ebay.com.au",
    "yahoo.co.jp", "fril.jp", "snkrdunk.com", "amazon.co.jp", "amazon.com",
    "rakuten.co.jp", "pokemoncenter-online.com", "suruga-ya.jp", "melonbooks.co.jp",
    "kuronekoyamato.co.jp", "sagawa-exp.co.jp", "japanpost.jp", "dhl.com", "fedex.com", "ups.com",
    "paypay.ne.jp", "paypay-corp.co.jp", "paypay-card.co.jp", "paypay-bank.co.jp",
    "weverse.io", "komoju.com", "povo.jp", "so-net.ne.jp",
})

_SHIPPING_TEXT_RE = re.compile(
    r"発送|出荷|配送|配達|お届け|受取|荷物|追跡|宅配|宅急便|ヤマト|佐川|日本郵便|ゆうパック|ネコポス|"
    r"发货|收货|物流|快递|运单|签收|派送|包裹|"
    r"\b(?:ship(?:ping|ped|ment| by)|deliver(?:y|ed)|tracking|dispatch(?:ed)?|order #|buyer paid)\b",
    re.I,
)


def is_commerce_or_shipping_domain(domain: str) -> bool:
    d = (domain or "").strip().lower()
    if not d:
        return False
    return any(d == base or d.endswith("." + base) for base in COMMERCE_SHIPPING_BASE_DOMAINS)


def normalize_extracted_kind(kind: str, sender_domain: str = "", summary: str = "", action: str = "") -> str:
    """防止电商/跳蚤/物流的发货截止或预计派送日被误标为 deadline/appointment 混入「学校日程」。"""
    k = (kind or "").strip().lower()
    if k in ("deadline", "appointment"):
        blob = f"{summary or ''} {action or ''}"
        if is_commerce_or_shipping_domain(sender_domain) or _SHIPPING_TEXT_RE.search(blob):
            return "shipping"
    return k

_NOREPLY_RE = re.compile(
    r"(^|[<@\s.])(no[_-]?reply|donotreply|do[_-]?not[_-]?reply|mailer-daemon|postmaster|bounce|"
    r"notifications?|automated|emagazine|newsletter|noreply-[a-z0-9_-]+)([@>\s.]|$)",
    re.I,
)
_FLEA_PAYPAY_SUBJ_RE = re.compile(r"(?:Yahoo!|PayPay)フリマ|かんたん決済|PayPay", re.I)
_MARKETING_SENDER_RE = re.compile(
    r"(^|[<\s])(promo|promotion|marketing|campaign|deals|sale|newsletter|emagazine|magazine|digest|offers?|shop-news)[a-z0-9._-]*@",
    re.I,
)
_MARKETING_SUBJ_RE = re.compile(
    r"クーポン|セール|キャンペーン|割引|ポイント(?:付与|進呈|失効|アップ|獲得)|期間限定|お得|値下げ|特売|"
    r"メルマガ|ウェビナー|セミナー案内|ニュースレター|促销|大促|优惠券|满减|全场包邮|"
    r"\b(?:promo|promotion|coupon|discount|flash\s+sale|newsletter|weekly\s+deals|special\s+offer|webinar)\b|\d+%\s*off",
    re.I,
)
_CRITICAL_SECURITY_RE = re.compile(
    r"验证码|認証コード|確認コード|ワンタイム|2段階認証|二段階認証|本人確認|身分証|"
    r"アカウント(?:制限|停止|凍結|ロック|復旧|確認)|不審なログイン|新しい(?:端末|デバイス)|"
    r"ログイン通知|セキュリティ|パスワード(?:変更|リセット)|パスキー|身份验证|异常登录|安全(?:警报|提醒|验证)|"
    r"\b(?:verification\s+code|verify\s+your|security\s+alert|suspicious|unauthorized|"
    r"account\s+(?:suspended|restricted|locked)|identity\s+verification|kyc|passkey|two-factor|2fa|sign-in\s+attempt)\b",
    re.I,
)
_CRITICAL_DISPUTE_PAY_RE = re.compile(
    r"退款|返金|纠纷|争议|申诉|投诉|退货|返品|キャンセル(?:申請|依頼|要求)|取引キャンセル|"
    r"事務局(?:からのお願い|からの重要|対応)|扣款失败|支付失败|支払い失敗|決済エラー|決済失敗|"
    r"残高不足|未払い|催促|滞納|チャージバック|"
    r"\b(?:dispute|chargeback|refund|return\s+request|cancel(?:lation)?\s+request|case\s+opened|"
    r"claim|payment\s+failed|billing\s+problem|action\s+required|urgent)\b",
    re.I,
)
_CRITICAL_SHIPPING_ACTION_RE = re.compile(
    r"发货|発送(?:のお願い|期限|してください|手配)|出荷|集荷|配送.*(?:確認|手配|期限)|"
    r"\b(?:ship\s+by|ready\s+to\s+ship|dispatch\s+by|upload\s+tracking)\b",
    re.I,
)
_CRITICAL_ABNORMAL_RE = re.compile(
    r"異常|异常|故障|警告|緊急|紧急|重要なお知らせ|至急|期限切れ|到期|逾期|"
    r"\b(?:overdue|suspended|disabled|warning|critical|violation|policy\s+warning)\b",
    re.I,
)


def base_domain(d: str) -> str:
    """orders.apple.com -> apple.com; mail.example.co.jp -> example.co.jp。"""
    parts = [x for x in (d or "").strip().lower().split(".") if x]
    if len(parts) <= 1:
        return ".".join(parts)
    n = (
        3
        if len(parts) >= 3
        and len(parts[-1]) == 2
        and parts[-2] in ("co", "ne", "or", "ac", "go", "com", "net", "org", "edu", "gov")
        else 2
    )
    return ".".join(parts[-n:])


def platform_display_name(domain: str, fallback: str = "") -> str:
    d = (domain or "").strip().lower()
    if d in PLATFORM_LABELS:
        return PLATFORM_LABELS[d]
    bd = base_domain(d)
    if bd in PLATFORM_LABELS:
        return PLATFORM_LABELS[bd]
    if fallback:
        return fallback.strip()[:32]
    return d or "未知平台"


def is_flea_or_paypay(domain: str, subject: str = "") -> bool:
    d = (domain or "").strip().lower()
    if not d:
        return False
    if "mercari" in d or "paypay" in d:
        return True
    if d.endswith("yahoo.co.jp") and bool(_FLEA_PAYPAY_SUBJ_RE.search(subject or "")):
        return True
    return False


def is_ecommerce_flea_platform(domain: str, subject: str = "") -> bool:
    """煤炉 / PayPay（佩佩）/ Yahoo!フリマ（福利妈）/ eBay / 乐天ラクマ 等高频交易平台（排除买家直邮 members.ebay.*）。"""
    d = (domain or "").strip().lower()
    if not d or d.startswith("members.ebay."):
        return False
    if is_flea_or_paypay(d, subject):
        return True
    if d == "mail.yahoo.co.jp":
        return True
    if d == "ebay.com" or d.endswith(".ebay.com") or d.startswith("ebay.") or ".ebay." in d:
        return True
    if d == "fril.jp" or d.endswith(".fril.jp"):
        return True
    return False


def is_marketing_or_promo(
    sender: str,
    domain: str,
    *,
    subject: str = "",
    primary_kind: str = "",
    list_id: str = "",
    list_unsubscribe: str = "",
) -> bool:
    """判断是否为促销/营销/电子报类来信（仅作常规归类依据，不覆盖安全/退款/硬期限/真实待办）。"""
    if (primary_kind or "").strip().lower() in ("promo", "newsletter"):
        return True
    if _MARKETING_SENDER_RE.search(sender or ""):
        return True
    if _MARKETING_SUBJ_RE.search(subject or "") and is_automated_sender(
        sender, domain, list_id=list_id, list_unsubscribe=list_unsubscribe,
    ):
        return True
    return False


def has_critical_signal(
    *,
    kind: str = "",
    subject: str = "",
    summary: str = "",
    action: str = "",
    has_action: bool = False,
    has_security: bool = False,
    has_due: bool = False,
    is_important: bool = False,
    unread: bool = True,
) -> bool:
    """识别绝不可误藏的关键信号：安全/身份验证、付款失败/退款/纠纷、硬期限、真实发货或需本人处理的待办、少见异常告警。"""
    k = (kind or "").strip().lower()
    blob = " ".join(p.strip() for p in (subject, summary, action) if (p or "").strip())
    is_promo = k in ("promo", "newsletter")
    active_signal = bool(is_important or has_action or unread)
    if has_security or (k == "security" and active_signal):
        if not is_promo or bool(_CRITICAL_SECURITY_RE.search(blob)):
            return True
    if active_signal and blob and _CRITICAL_SECURITY_RE.search(blob):
        return True
    if active_signal and blob and _CRITICAL_DISPUTE_PAY_RE.search(blob):
        return True
    if has_due and not is_promo and (is_important or has_action):
        return True
    if has_action:
        if not is_promo:
            return True
        if blob and _CRITICAL_SHIPPING_ACTION_RE.search(blob):
            return True
    if not is_promo and is_important and blob and _CRITICAL_ABNORMAL_RE.search(blob):
        return True
    return False


def is_automated_domain(domain: str) -> bool:
    d = (domain or "").strip().lower()
    if not d:
        return False
    if d in AUTOMATED_EXACT_DOMAINS or d in AUTOMATED_BASE_DOMAINS:
        return True
    bd = base_domain(d)
    return bd in AUTOMATED_BASE_DOMAINS or "mercari" in d or "paypay" in d


def is_automated_sender(
    sender: str,
    domain: str,
    *,
    list_id: str = "",
    list_unsubscribe: str = "",
) -> bool:
    if (list_id or "").strip() or (list_unsubscribe or "").strip():
        return True
    if is_automated_domain(domain):
        return True
    return bool(_NOREPLY_RE.search(sender or ""))


def _public_sender_route(row: asyncpg.Record | dict[str, Any]) -> dict[str, Any]:
    d = dict(row)
    d["id"] = int(d["id"])
    d["hit_count"] = int(d.get("hit_count") or 0)
    d["allow_urgent"] = bool(d.get("allow_urgent"))
    for k in ("last_hit_at", "created_at", "updated_at"):
        v = d.get(k)
        d[k] = v.isoformat() if hasattr(v, "isoformat") else v
    return d


def match_sender_route(
    routes: list[dict[str, Any]],
    *,
    sender_email: str = "",
    domain: str = "",
) -> dict[str, Any] | None:
    """精确发件人邮箱 > 精确域名 > 主域名 匹配用户设置的分流门卫规则。"""
    email_l = (sender_email or "").strip().lower()
    dom_l = (domain or "").strip().lower()
    if not dom_l and "@" in email_l:
        dom_l = email_l.rsplit("@", 1)[1]
    bd = base_domain(dom_l) if dom_l else ""

    exact_sender: dict[str, Any] | None = None
    exact_dom: dict[str, Any] | None = None
    base_dom_hit: dict[str, Any] | None = None
    for r in routes:
        mt = (r.get("match_type") or "domain").strip().lower()
        mv = (r.get("match_value") or "").strip().lower()
        if not mv:
            continue
        if mt == "sender" and email_l and mv == email_l:
            exact_sender = r
            break
        if mt == "domain" and dom_l and (dom_l == mv or dom_l.endswith("." + mv)):
            if exact_dom is None or len(mv) > len(str(exact_dom.get("match_value") or "")):
                exact_dom = r
        elif mt == "base_domain" and bd and (bd == mv or dom_l == mv or dom_l.endswith("." + mv)):
            if base_dom_hit is None:
                base_dom_hit = r
    return exact_sender or exact_dom or base_dom_hit


def resolve_thread_lane(
    routes: list[dict[str, Any]],
    attn_rules: list[dict[str, Any]],
    *,
    sender: str,
    sender_email: str,
    domain: str,
    subject: str = "",
    summary: str = "",
    action: str = "",
    body: str = "",
    order_ref: str = "",
    known_hifi_orders: set[str] | frozenset[str] | None = None,
    list_id: str = "",
    list_unsubscribe: str = "",
    primary_kind: str = "",
    has_action: bool = False,
    has_security: bool = False,
    has_due: bool = False,
    is_important: bool = False,
    unread: bool = True,
) -> tuple[str, int | None, str]:
    """统一计算一条会话应归属的车道：focus（值得看）/ bundle（自动聚合）/ archive（已分流存档）。"""
    dom_l = (domain or "").strip().lower()
    kind_l = (primary_kind or "").strip().lower()
    plat = is_ecommerce_flea_platform(dom_l, subject)
    mkt = is_marketing_or_promo(
        sender, dom_l, subject=subject, primary_kind=kind_l, list_id=list_id, list_unsubscribe=list_unsubscribe,
    )
    critical = has_critical_signal(
        kind=kind_l, subject=subject, summary=summary, action=action,
        has_action=has_action, has_security=has_security, has_due=has_due, is_important=is_important, unread=unread,
    )
    explicit_allow = attention.explicit_mail_allow_rule(
        attn_rules, sender=sender or sender_email, domain=dom_l, list_id=list_id, subject=subject, summary=summary,
    )
    hifi_suppressed = (
        explicit_allow is None
        and attention.is_mercari_shops_hifi_seller_mail(
            sender=sender or sender_email,
            domain=dom_l,
            subject=subject,
            summary=summary,
            action=action,
            body=body,
            kind=kind_l,
            order_ref=order_ref,
            known_hifi_orders=known_hifi_orders,
        )
    )

    # 1) 用户显式发件人分流规则优先级最高
    hit = match_sender_route(routes, sender_email=sender_email, domain=dom_l)
    if hit is not None:
        rt = str(hit.get("route") or "bundle")
        rid = int(hit["id"])
        if rt == "focus":
            return "focus", rid, "已设为值得看"
        if hit.get("allow_urgent") and critical and not hifi_suppressed:
            return "focus", rid, "关键或需处理事项突破分流"
        if rt == "archive":
            return "archive", rid, "已归入分流存档"
        return "bundle", rid, "已归入平台聚合"

    # 2) 注意力规则（attention_rules）
    effect, matched = attention.evaluate_mail(
        attn_rules,
        sender=sender,
        domain=dom_l,
        list_id=list_id,
        subject=subject,
        summary=summary,
        kind=kind_l or "other",
        due=None,
        known_person=False,
        action=action,
        body=body,
        order_ref=order_ref,
        known_hifi_orders=known_hifi_orders,
    )
    if effect == "allow" and matched is not None and (kind_l not in ("promo", "newsletter") or critical):
        return "focus", None, "已设放行规则"
    if effect == "mute":
        return "archive", None, "已静音归档"
    if effect == "quiet":
        return "bundle", None, "已设为安静聚合"

    # 3) 智能默认门卫（安全/退款纠纷/硬期限/真实待办优先留「值得看」；平台例行通知与营销信归入自动聚合）
    if critical:
        return "focus", None, "关键或需处理事项"
    if plat:
        return "bundle", None, "高频平台自动聚合"
    if mkt:
        return "bundle", None, "促销营销自动聚合"
    auto_src = is_automated_sender(sender, dom_l, list_id=list_id, list_unsubscribe=list_unsubscribe)
    if kind_l in FOCUS_KINDS and not auto_src:
        return "focus", None, "重点信件"
    if kind_l in ("school", "deadline", "appointment") and not auto_src:
        return "focus", None, "学校或日程提醒"
    if auto_src or kind_l in AUTOMATED_KINDS:
        return "bundle", None, "自动通知聚合"
    if is_important:
        return "focus", None, "重要来信"
    return "focus", None, "直接来信"


def recommend_sender_route(
    *,
    domain: str,
    sender: str,
    inbox_count: int,
    has_action_count: int,
    list_id: str = "",
    list_unsubscribe: str = "",
    primary_kind: str = "",
) -> tuple[str, str]:
    """给阅读页「读过即筛」门卫条生成简明建议（archive / bundle / focus + 理由）。"""
    dom_l = (domain or "").strip().lower()
    if is_flea_or_paypay(dom_l, ""):
        return "archive", f"{platform_display_name(dom_l)} 高频平台通知（收件箱 {inbox_count} 封），建议归类存档"
    if is_automated_sender(sender, dom_l, list_id=list_id, list_unsubscribe=list_unsubscribe):
        if inbox_count >= 15 and has_action_count == 0:
            return "archive", f"高频自动消息（共 {inbox_count} 封，无待办），适合直接归类存档"
        if has_action_count > 0:
            return "bundle", f"自动通知夹杂少量待办（共 {inbox_count} 封），建议聚合且重要时放行"
        return "bundle", f"自动系统通知（共 {inbox_count} 封），适合按平台聚合"
    if (primary_kind or "").lower() in ("school", "personal", "work", "deadline"):
        return "focus", "真人或学校/日程来信，建议保留在「值得看」"
    return "focus", "普通发件人，读过一次即可决定去留"


async def list_sender_routes(conn: asyncpg.Connection) -> list[dict[str, Any]]:
    rows = await conn.fetch("SELECT * FROM mail_sender_routes ORDER BY updated_at DESC, id DESC")
    return [_public_sender_route(r) for r in rows]


async def upsert_sender_route(conn: asyncpg.Connection, data: dict[str, Any]) -> dict[str, Any]:
    match_type = str(data.get("match_type") or "domain").strip().lower()
    if match_type not in MATCH_TYPES:
        raise ValueError("match_type 只能是 sender、domain、base_domain")
    match_value = str(data.get("match_value") or "").strip().lower()[:200]
    if not match_value:
        raise ValueError("match_value 不能为空")
    if match_type == "sender" and "@" not in match_value:
        raise ValueError("按发件人匹配时要提供完整邮箱地址")
    if match_type == "base_domain":
        match_value = base_domain(match_value)
    route = str(data.get("route") or "bundle").strip().lower()
    if route not in ROUTES:
        raise ValueError("route 只能是 focus、bundle、archive")
    category = str(data.get("category") or ("archive" if route == "archive" else "auto")).strip().lower()
    if category not in ROUTE_CATEGORIES:
        category = "auto"
    allow_urgent = bool(data.get("allow_urgent", False))
    source = str(data.get("source") or "user").strip().lower()[:24] or "user"
    display_name = str(data.get("display_name") or "").strip()[:80]
    if not display_name:
        dom = match_value.rsplit("@", 1)[1] if "@" in match_value else match_value
        display_name = platform_display_name(dom, match_value)

    async with conn.transaction():
        row = await conn.fetchrow(
            """INSERT INTO mail_sender_routes(
                   match_type, match_value, display_name, route, category, allow_urgent, source, updated_at
               ) VALUES ($1, $2, $3, $4, $5, $6, $7, now())
               ON CONFLICT (match_type, match_value) DO UPDATE SET
                   display_name = CASE WHEN EXCLUDED.display_name <> '' THEN EXCLUDED.display_name ELSE mail_sender_routes.display_name END,
                   route = EXCLUDED.route,
                   category = EXCLUDED.category,
                   allow_urgent = EXCLUDED.allow_urgent,
                   source = EXCLUDED.source,
                   updated_at = now()
               RETURNING *""",
            match_type, match_value, display_name, route, category, allow_urgent, source,
        )
    return _public_sender_route(row)


async def delete_sender_route(conn: asyncpg.Connection, route_id: int) -> dict[str, Any] | None:
    async with conn.transaction():
        row = await conn.fetchrow("DELETE FROM mail_sender_routes WHERE id=$1 RETURNING *", int(route_id))
        if row is None:
            return None
        await conn.execute(
            "UPDATE mail_threads SET lane_locked=false, route_rule_id=NULL, updated_at=now() WHERE route_rule_id=$1",
            int(route_id),
        )
    return _public_sender_route(row)


# ---------- 原有 L1 快模型初筛与延后/等回复到期时钟 ----------

def parse_triage(text: str) -> dict[int, dict[str, Any]]:
    raw = (text or "").strip()
    if not raw:
        return {}
    s, e = raw.find("["), raw.rfind("]")
    if s < 0 or e <= s:
        return {}
    try:
        arr = json.loads(raw[s : e + 1])
    except ValueError:
        return {}
    if not isinstance(arr, list):
        return {}
    return {it["i"]: it for it in arr if isinstance(it, dict) and isinstance(it.get("i"), int)}


async def run_l1_triage(
    pool: asyncpg.Pool,
    sealer: Sealer,
    cfg: Config,
    llm_fast: LLM,
    l1_cands: list[tuple[int, asyncpg.Record, str, str, str]],
) -> tuple[set[int], int, int]:
    """用快模型对无金钱/无熟人/无挂起待办的候选邮件做批量初筛。返回 (已结单的原批次下标集合, done数, skip数)。"""
    if not l1_cands:
        return set(), 0, 0
    triage_parts = [
        f"[{k}] 发件 {s_p or rec['sender_domain']}｜标题 {sub_p}\n{b_p[:1200]}"
        for k, (_, rec, s_p, sub_p, b_p) in enumerate(l1_cands)
    ]
    try:
        tr_reply = await llm_fast.chat(
            cfg.model(deep=False),
            "你是邮件初筛器。只输出 JSON 数组。",
            [{"role": "user", "content": TRIAGE_PROMPT.format(emails="\n\n".join(triage_parts))}],
            [],
            max_tokens=2048,
        )
        tr_map = parse_triage(tr_reply.text)
    except LLMError:
        return set(), 0, 0

    to_settle: list[tuple[int, asyncpg.Record, str, str]] = []
    for k, (orig_i, rec, _, sub_p, _) in enumerate(l1_cands):
        verdict = tr_map.get(k)
        if (
            verdict
            and verdict.get("escalate") is False
            and not verdict.get("important")
            and str(verdict.get("kind") or "other") in _L1_SAFE_KINDS
        ):
            kind_v = str(verdict.get("kind") or "notice")
            summ_v = str(verdict.get("summary") or sub_p or "常规通知").strip()[:120]
            to_settle.append((orig_i, rec, kind_v, summ_v))

    if not to_settle:
        return set(), 0, 0

    settled_idx: set[int] = set()
    done_n = 0
    skip_n = 0
    async with pool.acquire() as conn, conn.transaction():
        still = {
            x["id"]
            for x in await conn.fetch(
                "SELECT id FROM mail_messages WHERE id = ANY($1::text[]) AND status IN ('new', 'failed') FOR UPDATE",
                [rec["id"] for _, rec, _, _ in to_settle],
            )
        }
        for orig_i, rec, kind_v, summ_v in to_settle:
            settled_idx.add(orig_i)
            if rec["id"] not in still:
                skip_n += 1
                continue
            await conn.execute(
                """INSERT INTO mail_info(message_id, account, received_at, sender, sender_domain, kind, summary, action, needs_action, due, important,
                                         action_kind, can_agent_act, order_ref)
                   VALUES ($1, $2, $3, $4, $5, $6, $7, $8, false, NULL, false, 'none', false, '')
                   ON CONFLICT (message_id) DO NOTHING""",
                rec["id"], rec["account"], rec["received_at"], rec["sender"], rec["sender_domain"],
                kind_v, sealer.seal(summ_v), sealer.seal(""),
            )
            extra_t = sealer.blind_tokens(summ_v, max_tokens=64) if sealer.ready else []
            if extra_t:
                await conn.execute(
                    """UPDATE mail_messages
                       SET status='done', body='', extracted_at=now(),
                           search_tokens = (SELECT ARRAY(SELECT DISTINCT x FROM unnest(search_tokens || $2::text[]) AS t(x) LIMIT 256))
                       WHERE id=$1""",
                    rec["id"], extra_t,
                )
            else:
                await conn.execute("UPDATE mail_messages SET status='done', body='', extracted_at=now() WHERE id=$1", rec["id"])
            done_n += 1
    return settled_idx, done_n, skip_n


async def process_mail_timers(pool: asyncpg.Pool, sealer: Sealer, coalescer: Any) -> dict[str, int]:
    """在现有收信循环末尾顺手巡检延后（Snooze）与等回复（Waiting on Reply）到期时钟（不新增定时服务）。"""
    woke_snooze = 0
    woke_waiting = 0
    async with pool.acquire() as conn:
        snoozed_rows = await conn.fetch(
            """UPDATE mail_threads
               SET snoozed_until = NULL,
                   unread_count = GREATEST(unread_count, 1),
                   box = CASE WHEN box = 'archived' THEN 'inbox' ELSE box END,
                   lane = 'focus',
                   updated_at = now()
               WHERE snoozed_until IS NOT NULL AND snoozed_until <= now()
               RETURNING account, thread_key, latest_msg_id"""
        )
        for sr in snoozed_rows:
            woke_snooze += 1
            if sr["latest_msg_id"]:
                await conn.execute(
                    "UPDATE mail_messages SET unread = true, box = CASE WHEN box='archived' THEN 'inbox' ELSE box END WHERE id=$1 AND box <> 'trash'",
                    sr["latest_msg_id"],
                )

        await conn.execute(
            """UPDATE mail_threads t
               SET waiting_reply_since = NULL, waiting_reply_due = NULL, waiting_notified_at = NULL, updated_at = now()
               WHERE t.waiting_reply_since IS NOT NULL
                 AND EXISTS (
                     SELECT 1 FROM mail_messages m
                     WHERE m.account = t.account
                       AND COALESCE(NULLIF(m.thread_id, ''), m.id) = t.thread_key
                       AND m.received_at > t.waiting_reply_since
                 )"""
        )

        overdue = await conn.fetch(
            """SELECT t.account, t.thread_key, t.latest_msg_id, t.waiting_reply_since, t.waiting_reply_due,
                      m.sender, m.sender_domain, m.subject
               FROM mail_threads t
               LEFT JOIN mail_messages m ON m.id = t.latest_msg_id
               WHERE t.waiting_reply_due IS NOT NULL
                 AND t.waiting_reply_due <= now()
                 AND t.waiting_notified_at IS NULL
               ORDER BY t.waiting_reply_due ASC
               LIMIT 20"""
        )
        today_d = clock.today()
        for ov in overdue:
            subj = sealer.open(ov["subject"]) if ov["subject"] else ""
            sender = sealer.open(ov["sender"]) if ov["sender"] else ""
            dom = ov["sender_domain"] or ""
            if not subj:
                ob = await conn.fetchrow(
                    "SELECT subject, to_addrs FROM mail_outbox WHERE account=$1 AND (thread_id=$2 OR ('outbox:' || id::text) = $2) ORDER BY id DESC LIMIT 1",
                    ov["account"], ov["thread_key"],
                )
                if ob:
                    subj = sealer.open(ob["subject"]) if ob["subject"] else ""
                    if ob["to_addrs"] and not sender:
                        sender = str(ob["to_addrs"][0])
            subj = subj or "无主题邮件"
            await coalescer.ingest_mail_signal(
                conn, sealer,
                message_id=f"wait:{ov['thread_key']}",
                sender=sender or ov["account"],
                domain=dom,
                list_id="",
                subject=f"等回复已逾期：{subj}",
                summary=f"这封信发出后已过约定时间，对方仍未回复（会话 {ov['thread_key']}）",
                mail_kind="followup",
                due=today_d,
                known_person=True,
            )
            await conn.execute(
                "UPDATE mail_threads SET waiting_notified_at=now(), updated_at=now() WHERE account=$1 AND thread_key=$2",
                ov["account"], ov["thread_key"],
            )
            woke_waiting += 1
    if woke_snooze or woke_waiting:
        streams.publish_space_event("resource_changed", {"collection": "mail"})
    return {"snooze_woken": woke_snooze, "waiting_woken": woke_waiting}


async def notify_mail_changed(conn: asyncpg.Connection, *, reason: str = "sync") -> None:
    """跨进程通知服务主进程失效会话缓存并通过 SSE 秒级推送至所有在线客户端。"""
    try:
        await conn.execute("SELECT pg_notify('alife_events', $1)", f"mail_changed:{reason}")
    except Exception:  # noqa: BLE001
        pass
    try:
        streams.publish_space_event("resource_changed", {"collection": "mail", "reason": reason})
    except Exception:  # noqa: BLE001
        pass


async def run_parallel_account_sync(
    pool: asyncpg.Pool,
    accounts: list[asyncpg.Record],
    worker: Callable[[asyncpg.Connection, asyncpg.Record], Awaitable[bool]],
    *,
    post_sync_hook: Callable[..., Awaitable[Any]] | None = None,
    sealer: Sealer | None = None,
) -> list[str]:
    """按连接池余量安全并行同步多邮箱，返回有新增或状态变动的账号列表并触发跨进程实时推送。"""
    if not accounts:
        return []
    pool_cap = pool.get_max_size() if hasattr(pool, "get_max_size") else 4
    max_workers = max(1, min(6, pool_cap - 1, len(accounts)))
    sem = anyio.Semaphore(max_workers)
    changed: list[str] = []

    async def _one(acct: asyncpg.Record) -> None:
        async with sem, pool.acquire() as conn:
            if await worker(conn, acct):
                changed.append(acct["email"])

    if max_workers == 1:
        for a in accounts:
            await _one(a)
    else:
        async with anyio.create_task_group() as tg:
            for a in accounts:
                tg.start_soon(_one, a)

    if changed:
        async with pool.acquire() as conn:
            if post_sync_hook is not None:
                for acct_mail in changed:
                    try:
                        await post_sync_hook(conn, account=acct_mail, sealer=sealer)
                    except Exception:  # noqa: BLE001
                        log.debug("post sync hook failed (%s)", acct_mail, exc_info=True)
            await notify_mail_changed(conn, reason="sync")
    return changed
