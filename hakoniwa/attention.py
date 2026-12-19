"""阶段 M1 注意力防火墙：可审计、可撤回的静音 / 放行 / 安静规则，以及今天页的 Top 3。

规则正文不进抽取提示词。账单、截止日、学校且写了日期，或是已经认识的人，任何静音都压不住。
"""

from __future__ import annotations

import hashlib
import json
import re
from datetime import date, datetime, timezone
from typing import Any

import asyncpg

from . import domain_registry, mail_projection
from .mail_text_utils import extract_order_ref
from .seal import Sealer

NOTICE_KEY = "attention.first_muted_notice"
_KINDS = ("mute", "allow", "quiet")
_SCOPES = ("mail", "event", "push", "all")
_ACTIVE_ESCROW = ("awaiting_payment", "awaiting_shipment", "awaiting_settlement")
_DEV_STATES = ("ready", "ready_unreviewed", "conflict_blocked", "failed")


def _iso(value: Any) -> Any:
    return value.isoformat() if hasattr(value, "isoformat") else value


def _public_rule(row: asyncpg.Record | dict[str, Any]) -> dict[str, Any]:
    d = dict(row)
    for key in ("first_hit_at", "expires_at", "created_at", "updated_at"):
        d[key] = _iso(d.get(key))
    if d.get("source_fact_id") is not None:
        d["source_fact_id"] = int(d["source_fact_id"])
    d["id"] = int(d["id"])
    return d


async def list_rules(conn: asyncpg.Connection) -> list[dict[str, Any]]:
    rows = await conn.fetch("SELECT * FROM attention_rules ORDER BY id")
    return [_public_rule(r) for r in rows]


def _clean(value: Any, n: int = 200) -> str:
    return str(value or "").strip()[:n]


async def upsert_rule(conn: asyncpg.Connection, data: dict[str, Any]) -> dict[str, Any]:
    kind = _clean(data.get("kind"), 20)
    if kind not in _KINDS:
        raise ValueError("kind 只能是 mute、allow、quiet")
    scope = _clean(data.get("scope") or "all", 20)
    if scope not in _SCOPES:
        raise ValueError("scope 只能是 mail、event、push、all")
    fields = {
        "sender_domain": _clean(data.get("sender_domain")).lower(),
        "sender_email": _clean(data.get("sender_email")).lower(),
        "list_id": _clean(data.get("list_id")).lower(),
        "source": _clean(data.get("source")).lower(),
        "event_kind": _clean(data.get("event_kind")).lower(),
        "keyword": _clean(data.get("keyword"), 400),
        "note": _clean(data.get("note"), 400),
    }
    if not any(fields[k] for k in ("sender_domain", "sender_email", "list_id", "source", "event_kind", "keyword")):
        raise ValueError("至少写一个匹配条件")
    shadow = bool(data.get("shadow"))
    rule_key = _clean(data.get("rule_key"), 120)
    rule_id = data.get("id")
    async with conn.transaction():
        if rule_id not in (None, "", 0):
            row = await conn.fetchrow(
                """UPDATE attention_rules
                   SET kind=$2, scope=$3, sender_domain=$4, sender_email=$5, list_id=$6, source=$7,
                       event_kind=$8, keyword=$9, shadow=$10, note=$11, active=true, updated_at=now()
                   WHERE id=$1 RETURNING *""",
                int(rule_id), kind, scope, fields["sender_domain"], fields["sender_email"], fields["list_id"],
                fields["source"], fields["event_kind"], fields["keyword"], shadow, fields["note"])
            if row is None:
                raise ValueError("没有这条规则")
        else:
            if not rule_key:
                digest = hashlib.sha1(
                    "|".join([kind, scope, *fields.values()]).encode()
                ).hexdigest()[:12]
                rule_key = f"user:{kind}:{digest}"
            row = await conn.fetchrow(
                """INSERT INTO attention_rules(
                       rule_key, kind, scope, sender_domain, sender_email, list_id, source, event_kind, keyword, shadow, note
                   ) VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11)
                   ON CONFLICT (rule_key) DO UPDATE SET
                       kind=EXCLUDED.kind, scope=EXCLUDED.scope, sender_domain=EXCLUDED.sender_domain,
                       sender_email=EXCLUDED.sender_email, list_id=EXCLUDED.list_id, source=EXCLUDED.source,
                       event_kind=EXCLUDED.event_kind, keyword=EXCLUDED.keyword, shadow=EXCLUDED.shadow,
                       note=EXCLUDED.note, active=true, updated_at=now()
                   RETURNING *""",
                rule_key, kind, scope, fields["sender_domain"], fields["sender_email"], fields["list_id"],
                fields["source"], fields["event_kind"], fields["keyword"], shadow, fields["note"])
    return _public_rule(row)


async def delete_rule(conn: asyncpg.Connection, rule_id: int) -> bool:
    async with conn.transaction():
        row = await conn.fetchrow(
            "UPDATE attention_rules SET active=false, updated_at=now() WHERE id=$1 RETURNING id", int(rule_id))
    return row is not None


def _as_dt(value: Any) -> datetime | None:
    if value in (None, ""):
        return None
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=timezone.utc)
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


def _usable(rule: dict[str, Any], now: datetime) -> bool:
    if not rule.get("active", True):
        return False
    exp = _as_dt(rule.get("expires_at"))
    return exp is None or exp > now


def _kw_match(keyword: str, blob: str) -> bool:
    parts = [p.strip().lower() for p in (keyword or "").split("|") if p.strip()]
    if not parts:
        return True
    hay = (blob or "").lower()
    return any(p in hay for p in parts)


def _domain_ok(rule_domain: str, domain: str, sender: str) -> bool:
    rd = (rule_domain or "").strip().lower()
    if not rd:
        return True
    d = (domain or "").strip().lower()
    s = (sender or "").strip().lower()
    return d == rd or d.endswith("." + rd) or s.endswith("@" + rd) or ("@" + rd) in s


def _eq_ok(rule_value: str, actual: str) -> bool:
    rv = (rule_value or "").strip().lower()
    if not rv:
        return True
    return (actual or "").strip().lower() == rv


def _contains_ok(rule_value: str, actual: str) -> bool:
    rv = (rule_value or "").strip().lower()
    if not rv:
        return True
    return rv in (actual or "").strip().lower()


def _scope_ok(rule: dict[str, Any], scopes: set[str]) -> bool:
    scope = (rule.get("scope") or "all").strip() or "all"
    return scope == "all" or scope in scopes


def _matches(rule: dict[str, Any], *, sender: str, domain: str, list_id: str, source: str, event_kind: str, blob: str) -> bool:
    return (
        _domain_ok(str(rule.get("sender_domain") or ""), domain, sender)
        and _contains_ok(str(rule.get("sender_email") or ""), sender)
        and _contains_ok(str(rule.get("list_id") or ""), list_id)
        and _eq_ok(str(rule.get("source") or ""), source)
        and _eq_ok(str(rule.get("event_kind") or ""), event_kind)
        and _kw_match(str(rule.get("keyword") or ""), blob)
    )


def _collect(rules: list[dict[str, Any]], scopes: set[str], **kwargs: str) -> list[dict[str, Any]]:
    now = datetime.now(timezone.utc)
    return [r for r in rules if _usable(r, now) and _scope_ok(r, scopes) and _matches(r, **kwargs)]


def _pick(matches: list[dict[str, Any]]) -> tuple[str, dict | None]:
    allows = [r for r in matches if r.get("kind") == "allow"]
    if allows:
        return "allow", allows[0]
    mutes = [r for r in matches if r.get("kind") == "mute"]
    real = [r for r in mutes if not r.get("shadow")]
    if real:
        return "mute", real[0]
    if mutes:
        return "normal", mutes[0]
    quiets = [r for r in matches if r.get("kind") == "quiet"]
    if quiets:
        return "quiet", quiets[0]
    return "normal", None


_EVENT_FLOOR_RE = re.compile(r"(?:^|[\s:._-])(bill|charge|deadline|payment|deliverable|butler)(?:$|[\s:._-])", re.I)

MERCARI_SHOPS_HIFI_RULE_KEY = "mercari-shops-hifi"
_MERCARI_SHOPS_HIFI_MATCH: dict[str, Any] = {
    "rule_key": MERCARI_SHOPS_HIFI_RULE_KEY,
    "kind": "mute",
    "shadow": False,
    "note": "煤炉 Shops HiFi 卖家侧来信与同单跟进静音",
}

SELLER_SHIPPING_MUTE_RULE_KEY = "seller-shipping-ebay-offer-mute"
_SELLER_SHIPPING_MUTE_MATCH: dict[str, Any] = {
    "rule_key": SELLER_SHIPPING_MUTE_RULE_KEY,
    "kind": "mute",
    "shadow": False,
    "note": "煤炉/Yahoo!フリマ 卖家常规发货期限与 eBay 成交/发货/买家出价静音",
}

_MERCARI_YAHOO_DISPUTE_RE = re.compile(
    r"未着|届いていない|届いていません|届きません|返品|返金|キャンセル|事務局|トラブル|紛失|調査|補償|クレーム|破損|不良品|"
    r"dispute|refund|cancel|missing|lost|claim|chargeback|退款|纠纷|未收到|查件",
    re.I,
)
_SELLER_SHIPPING_REMIND_RE = re.compile(
    r"の発送をお願いします|商品の発送をお願いします|発送期限が|発送期限まで|商品の発送期限|発送期限を|発送してください|"
    r"発送手続きをお願い|発送をお待ち|出荷期限|出荷をお願いします|発送通知をお願い|"
    r"待发货|催发货|发货期限|发货通知|前发出|要发出",
    re.I,
)
_YAHOO_FLEA_CONTEXT_RE = re.compile(
    r"yahoo!?\s*フリマ|paypay\s*フリマ|ヤフーフリマ|おてがる配送|mail\.yahoo\.co\.jp",
    re.I,
)
_EBAY_DISPUTE_RE = re.compile(
    r"cancel(?:lation|led|ed)?|wants?\s+to\s+cancel|refund|return\s+request|dispute|open(?:ed)?\s+a\s+case|"
    r"claim|chargeback|suspended|restricted|policy\s+violation|account\s+alert|"
    r"取消订单|要求取消|退款|纠纷|退货",
    re.I,
)
_EBAY_SHIP_OR_OFFER_RE = re.compile(
    r"offer\s+pending|new\s+offer|best\s+offer|counter\s*-?\s*offer|make\s+an?\s+offer|"
    r"respond\s+to\s+(?:the\s+)?offer|buyer\s+(?:made|sent)\s+an?\s+offer|offer\s+expires?|"
    r"you\s+sold|item\s+sold|your\s+item\s+sold|sold\s+your\s+item|"
    r"ship\s+by|shipping\s+deadline|time\s+to\s+ship|add\s+tracking|print\s+shipping\s+label|ready\s+to\s+ship|"
    r"出价|议价|还价|待发货|发货期限|寄送提醒|成交通知|带追踪",
    re.I,
)

_MERCARI_SHOPS_ORDER_RE = re.compile(
    r"(?<![A-Za-z0-9_])(order_(?=[A-Za-z0-9_-]*\d)[A-Za-z0-9][A-Za-z0-9_-]{5,39})(?![A-Za-z0-9_-])",
    re.I,
)
_SHOPS_CONTEXT_RE = re.compile(
    r"mercari-shops\.com|メルカリ\s*shops|mercari\s*shops|煤炉\s*shops",
    re.I,
)
_SHOPS_SECURITY_RE = re.compile(
    r"2\s*段階認証|二段階認証|認証コード|確認コード|ワンタイム|メールアドレスの確認|本人確認|身分証|"
    r"不審なログイン|新しい(?:端末|デバイス)|ログイン通知|セキュリティ|パスワード(?:変更|リセット)?|パスキー|"
    r"アカウント(?:制限|停止|凍結|ロック|復旧|確認)|スタッフ登録|"
    r"验证码|身份验证|异常登录|安全(?:警报|提醒|验证)|两步验证|二步验证|"
    r"(?<![A-Za-z0-9_])(?:2fa|two[- ]factor|otp|verification\s+code|verify\s+your|security\s+alert|suspicious|"
    r"unauthorized|account\s+(?:suspended|restricted|locked)|identity\s+verification|kyc|passkey|password|sign-in\s+attempt)(?![A-Za-z0-9_])",
    re.I,
)
_SHOPS_BUYER_SIDE_RE = re.compile(
    r"ご購入ありがとうございます|ご注文ありがとうございます|ご注文を受け付けました|注文が確定しました|"
    r"商品が発送されました|が発送されました|配達が完了しました|お届けが完了しました|受取評価をお願いします|"
    r"出品者から|ショップから(?:の返信|メッセージ|回答)|お支払いのお願い|"
    r"个人购买|你(?:在.{0,24})?(?:购买|购入|买了)|已发货.*受取|收到.*评价卖家",
    re.I,
)
_SHOPS_SELLER_SIDE_RE = re.compile(
    r"の購入者から(?:新規|追加)?の問い合わせ|購入者から.{0,20}問い合わせ|お客さまからの問い合わせ|"
    r"への(?:新規|追加)?の問い合わせ|の発送をお願いします|商品の発送をお願いします|発送期限が|発送期限まで|商品の発送期限|発送してください|"
    r"購入者の配送先情報|ショップ管理画面|店舗管理|さんが購入しました|"
    r"催发货|何时发货|什么时候发货|いつ頃発送|いつ発送|まだ発送|"
    r"买家(?:询问|催|追问|已付款|购入|购买|下单)|店铺(?:管理|询价|询问)|按订单(?:把商品)?发给买家|回复买家",
    re.I,
)
_HIFI_AUDIO_PRODUCT_RE = re.compile(
    r"(?<![A-Za-z0-9_])hi-?fi(?![A-Za-z0-9_])|ハイファイ|发烧音频|音频发烧|"
    r"fosi\s*audio|"
    r"(?<![A-Za-z0-9_])(?:smsl|s\.m\.s\.l|topping|fiio|moondrop|ifi\s*audio|shanling|hiby|aune|xduoo|aiyima|douk\s*audio|"
    r"nobsound|sabaj|loxjie|gustard|singxer|cayin|hidizs|tempotec|tanchjim|truthear|thieaudio|hifiman|"
    r"sennheiser|beyerdynamic|audio-technica|schiit|chord\s*mojo)(?![A-Za-z0-9_])|水月雨|"
    r"(?<![A-Za-z0-9_])(?:dac-?q\d+|mc331|bt20a)(?![A-Za-z0-9_])|"
    r"(?<![A-Za-z0-9_])(?:usb[\s-]*dac|(?:desktop|portable|balanced|hi-?res)\s+dac)(?![A-Za-z0-9_])|"
    r"ポータブル\s*dac|据え置き\s*dac|オーディオ\s*dac|"
    r"ヘッドホンアンプ|ヘッドフォンアンプ|ポータブル(?:ヘッドホン)?アンプ|ポタアン|真空管アンプ|プリメインアンプ|"
    r"パワーアンプ|デジタルアンプ|ステレオアンプ|フォノイコライザー|プリアンプ|イヤホンアンプ|オーディオアンプ|"
    r"(?<![A-Za-z0-9_])(?:(?:headphone|tube|integrated|power|stereo)\s*amp(?:lifier)?|phono\s*preamp|dac\s*/\s*amp|amp\s*/\s*dac)(?![A-Za-z0-9_])|"
    r"耳机放大器|耳放|胆机|真空管功放|桌面功放|数字功放|蓝牙功放|前级放大器|后级功放|合并功放|音频功放|"
    r"解码耳放|音频解码器|便携解码|台式解码|デジタルオーディオプレーヤー|平面駆動|バランス接続|4\.4mm\s*(?:バランス|balanced)",
    re.I | re.S,
)
_DS2_TOKEN_RE = re.compile(r"(?<![A-Za-z0-9_])ds2(?![A-Za-z0-9_])", re.I)
_FOSI_TOKEN_RE = re.compile(r"(?<![A-Za-z0-9_])fosi(?![A-Za-z0-9_])", re.I)
_AUDIO_CONTEXT_RE = re.compile(
    r"(?<![A-Za-z0-9_])(?:fosi|dac|audio|amp|usb|v3|za3|p3|k5|k7|q4|q5|q6|sk01|sk02|zh3|zd3|zp3)(?![A-Za-z0-9_])|"
    r"アンプ|ヘッドホン|ヘッドフォン|イヤホン|オーディオ|ポータブル|耳机|耳放|功放|音频|解码",
    re.I,
)


def extract_mercari_shops_order_refs(*texts: str) -> list[str]:
    """从文本中提取 Mercari Shops 的 order_... 订单编号（保持原大小写、按小写去重）。"""
    seen: set[str] = set()
    out: list[str] = []
    for raw in texts:
        if not raw:
            continue
        for m in _MERCARI_SHOPS_ORDER_RE.finditer(str(raw)):
            tok = m.group(1)
            low = tok.lower()
            if low not in seen:
                seen.add(low)
                out.append(tok)
    return out


def is_mercari_shops_domain(domain: str, sender: str = "") -> bool:
    d = (domain or "").strip().lower()
    s = (sender or "").strip().lower()
    return (
        d == "mercari-shops.com"
        or d.endswith(".mercari-shops.com")
        or "@mercari-shops.com" in s
        or ".mercari-shops.com" in s
    )


def _is_domain_match(domain: str, sender: str, suffixes: tuple[str, ...]) -> bool:
    d = (domain or "").strip().lower()
    s = (sender or "").strip().lower()
    for suf in suffixes:
        if d == suf or d.endswith("." + suf) or ("@" + suf) in s or ("." + suf) in s:
            return True
    return False


def is_seller_shipping_or_ebay_offer_mail(
    *,
    sender: str = "",
    domain: str = "",
    subject: str = "",
    summary: str = "",
    action: str = "",
    body: str = "",
    kind: str = "",
) -> bool:
    """硬静音规则（2026-12-12/17/19 用户拍板）：
    - 煤炉（Mercari / Mercari Shops）与 Yahoo!フリマ 卖家侧常规发货通知与发货期限静音（保留买家侧个人购物、安全验证、未着/退款/取消/纠纷/查件）；
    - eBay 卖家成交、待发货、发货期限、寄送提醒，以及买家出价/议价（Offer）全归合伙人处理静音（保留安全验证、买家取消/退款/退货/纠纷）。"""
    blob = "\n".join(str(t) for t in (subject, summary, action, body) if t)
    if not blob:
        return False
    if is_mercari_shops_security(subject, summary, action, kind=kind):
        return False
    if _is_domain_match(domain, sender, ("ebay.com", "ebay.co.jp", "ebay.jp")):
        if _EBAY_DISPUTE_RE.search(blob):
            return False
        if (kind or "").strip().lower() == "shipping" and not is_mercari_shops_buyer_side(subject, summary, action):
            return True
        return bool(_EBAY_SHIP_OR_OFFER_RE.search(blob))
    is_mercari = _is_domain_match(domain, sender, ("mercari.jp", "mercari-shops.com", "mercari.com"))
    is_yahoo_flea = _is_domain_match(domain, sender, ("yahoo.co.jp",)) and bool(_YAHOO_FLEA_CONTEXT_RE.search(f"{domain}\n{sender}\n{blob}"))
    if is_mercari or is_yahoo_flea:
        if _MERCARI_YAHOO_DISPUTE_RE.search(blob):
            return False
        if is_mercari_shops_buyer_side(subject, summary, action) and not _SELLER_SHIPPING_REMIND_RE.search(blob):
            return False
        return bool(_SELLER_SHIPPING_REMIND_RE.search(blob))
    return False


def is_seller_shipping_or_ebay_offer_event(
    *,
    source: str = "",
    kind: str = "",
    title: str = "",
    summary: str = "",
    payload_text: str = "",
) -> bool:
    """事件流同步静音：拦住直接进事件流的煤炉/Yahoo!フリマ 卖家常规发货期限与 eBay 发货/出价提醒。"""
    blob = "\n".join(str(t) for t in (source, title, summary, payload_text) if t)
    if not blob:
        return False
    if is_mercari_shops_security(title, summary, payload_text, kind=kind):
        return False
    low_blob = blob.lower()
    if "ebay" in low_blob:
        if _EBAY_DISPUTE_RE.search(blob):
            return False
        return bool(_EBAY_SHIP_OR_OFFER_RE.search(blob))
    if any(tok in low_blob for tok in ("mercari", "メルカリ", "煤炉", "yahoo!フリマ", "yahooフリマ", "paypayフリマ")):
        if _MERCARI_YAHOO_DISPUTE_RE.search(blob):
            return False
        if is_mercari_shops_buyer_side(title, summary, payload_text) and not _SELLER_SHIPPING_REMIND_RE.search(blob):
            return False
        return bool(_SELLER_SHIPPING_REMIND_RE.search(blob))
    return False


def is_mercari_shops_security(*texts: str, kind: str = "") -> bool:
    if (kind or "").strip().lower() == "security":
        return True
    blob = "\n".join(str(t) for t in texts if t)
    return bool(blob and _SHOPS_SECURITY_RE.search(blob))


def is_mercari_shops_buyer_side(*texts: str) -> bool:
    blob = "\n".join(str(t) for t in texts if t)
    return bool(blob and _SHOPS_BUYER_SIDE_RE.search(blob))


def is_mercari_shops_seller_side(*texts: str) -> bool:
    blob = "\n".join(str(t) for t in texts if t)
    return bool(blob and _SHOPS_SELLER_SIDE_RE.search(blob))


_SHOPS_BUYER_INQUIRY_RE = re.compile(r"購入者から.{0,20}問い合わせ|への(?:新規|追加)?の問い合わせ", re.I)


def is_mercari_shops_buyer_inquiry(subject: str) -> bool:
    return bool(_SHOPS_BUYER_INQUIRY_RE.search(subject or ""))


def is_hifi_audio_product(*texts: str) -> bool:
    blob = "\n".join(str(t) for t in texts if t)
    if not blob:
        return False
    if _HIFI_AUDIO_PRODUCT_RE.search(blob):
        return True
    if (_DS2_TOKEN_RE.search(blob) or _FOSI_TOKEN_RE.search(blob)) and _AUDIO_CONTEXT_RE.search(blob):
        return True
    return False


def explicit_mail_allow_rule(
    rules: list[dict[str, Any]],
    *,
    sender: str = "",
    domain: str = "",
    list_id: str = "",
    subject: str = "",
    summary: str = "",
) -> dict[str, Any] | None:
    """检查用户显式配置的 attention_rules allow 规则是否命中该邮件（显式放行优先于 HiFi 窄抑制）。"""
    if not rules:
        return None
    matches = _collect(
        rules, {"mail"}, sender=sender, domain=domain, list_id=list_id, source="", event_kind="",
        blob=f"{subject}\n{summary}",
    )
    return next((r for r in matches if r.get("kind") == "allow"), None)


def _norm_order_set(values: set[str] | frozenset[str] | None) -> set[str]:
    if not values:
        return set()
    return {str(v).strip().lower() for v in values if str(v).strip()}


def is_mercari_shops_hifi_seller_mail(
    *,
    sender: str = "",
    domain: str = "",
    subject: str = "",
    summary: str = "",
    action: str = "",
    body: str = "",
    kind: str = "",
    order_ref: str = "",
    known_hifi_orders: set[str] | frozenset[str] | None = None,
) -> bool:
    """窄规则判定：仅抑制煤炉 Shops（mercari-shops.com）卖家侧 HiFi 音频商品及同订单无品名后续跟进。
    绝不整域静音：同域平台安全、个人买入（买家侧）、非 HiFi Shops 商品一律放行。"""
    if not is_mercari_shops_domain(domain, sender):
        return False
    if is_mercari_shops_security(subject, summary, action, kind=kind):
        return False
    seller_side = is_mercari_shops_seller_side(subject, summary, action, body)
    buyer_side = is_mercari_shops_buyer_side(subject, summary, action, body)
    if buyer_side and not seller_side:
        return False
    if seller_side and is_hifi_audio_product(subject, summary, action, body):
        return True
    known = _norm_order_set(known_hifi_orders)
    if known:
        refs = {r.lower() for r in extract_mercari_shops_order_refs(order_ref, subject, summary, action, body)}
        if order_ref and order_ref.strip().lower().startswith("order_"):
            refs.add(order_ref.strip().lower())
        if refs & known:
            return True
    return False


def is_mercari_shops_hifi_seller_event(
    *,
    source: str = "",
    kind: str = "",
    title: str = "",
    summary: str = "",
    payload_text: str = "",
    order_ref: str = "",
    known_hifi_orders: set[str] | frozenset[str] | None = None,
) -> bool:
    """事件路径窄规则判定：覆盖直接入事件流/防抖合并流的煤炉 Shops HiFi 卖家侧催发货与同单号跟进。"""
    if is_mercari_shops_security(title, summary, payload_text, kind=kind):
        return False
    seller_side = is_mercari_shops_seller_side(title, summary, payload_text)
    buyer_side = is_mercari_shops_buyer_side(title, summary, payload_text)
    if buyer_side and not seller_side:
        return False
    known = _norm_order_set(known_hifi_orders)
    if known:
        refs = {r.lower() for r in extract_mercari_shops_order_refs(order_ref, title, summary, payload_text)}
        if order_ref and order_ref.strip().lower().startswith("order_"):
            refs.add(order_ref.strip().lower())
        if refs & known:
            return True
    blob = f"{source}\n{title}\n{summary}\n{payload_text}"
    if not _SHOPS_CONTEXT_RE.search(blob):
        return False
    return seller_side and is_hifi_audio_product(title, summary, payload_text)


def payload_search_text(payload: Any) -> str:
    """把事件 payload 压成扁平短文本，供窄规则提取商品名与 order_ 编号。"""
    if not payload:
        return ""
    if isinstance(payload, str):
        return payload[:8000]
    try:
        return json.dumps(payload, ensure_ascii=False, default=str)[:8000]
    except Exception:  # noqa: BLE001
        return str(payload)[:8000]


def maybe_needs_hifi_order_lookup(*texts: str, domain: str = "", sender: str = "") -> bool:
    """快速前置判断：只有涉及 mercari-shops 或含 order_ 编号时才查库关联，零开销影响无关邮件/事件。"""
    if is_mercari_shops_domain(domain, sender):
        return True
    for raw in texts:
        if raw and (_SHOPS_CONTEXT_RE.search(str(raw)) or _MERCARI_SHOPS_ORDER_RE.search(str(raw))):
            return True
    return False


async def load_mercari_shops_hifi_orders(
    conn: asyncpg.Connection,
    sealer: Sealer,
    *,
    days: int = 180,
) -> set[str]:
    """只读扫描近期 mercari-shops.com 卖家侧 HiFi 订单的 order_... 编号集合（兼容旧行 order_ref 为空，不改原件）。"""
    rows = await mail_projection.fetch_shops_hifi_candidates(conn, days=days)
    orders: set[str] = set()
    for r in rows:
        dom = str(r["info_domain"] or r["msg_domain"] or "")
        sender = _open_text(sealer, r["info_sender"] or r["msg_sender"] or "")
        subj = _open_text(sealer, r["msg_subject"] or "")
        summ = _open_text(sealer, r["summary"] or "")
        act = _open_text(sealer, r["action"] or "")
        kind = str(r["kind"] or "")
        if is_mercari_shops_security(subj, summ, act, kind=kind):
            continue
        # 先用短字段判断，避免无关 Shops 信件解密大正文；若短字段已命中 HiFi 卖家侧再取 order_ref（空则补解正文）
        is_hit = is_mercari_shops_hifi_seller_mail(
            sender=sender, domain=dom, subject=subj, summary=summ, action=act, kind=kind,
        )
        body_txt = ""
        if not is_hit and (r["sealed_body"] or r["body"]):
            body_txt = _open_text(sealer, r["sealed_body"] or r["body"] or "")
            is_hit = is_mercari_shops_hifi_seller_mail(
                sender=sender, domain=dom, subject=subj, summary=summ, action=act, body=body_txt, kind=kind,
            )
        if not is_hit:
            continue
        refs = extract_mercari_shops_order_refs(str(r["order_ref"] or ""), subj, summ, act, body_txt)
        if not refs and not body_txt and (r["sealed_body"] or r["body"]):
            body_txt = _open_text(sealer, r["sealed_body"] or r["body"] or "")
            refs = extract_mercari_shops_order_refs(body_txt)
        for tok in refs:
            orders.add(tok.lower())
    return orders


async def collect_batch_mercari_shops_hifi_orders(
    conn: asyncpg.Connection,
    sealer: Sealer,
    rows: list[Any],
    infos: dict[int, dict[str, Any]],
) -> set[str]:
    """抽取事务内一次性收集历史与本批 mercari-shops.com 卖家侧 HiFi 订单编号集合。"""
    if not any(is_mercari_shops_domain(r["sender_domain"] or "") for r in rows):
        return set()
    orders = await load_mercari_shops_hifi_orders(conn, sealer)
    for bi, br in enumerate(rows):
        b_info = infos.get(bi)
        if not b_info or not is_mercari_shops_domain(br["sender_domain"] or ""):
            continue
        b_sender = _open_text(sealer, br["sender"] or "")
        b_subj = _open_text(sealer, br["subject"] or "")
        b_body = _open_text(sealer, br["body"] or "") if br["body"] else ""
        if is_mercari_shops_hifi_seller_mail(
            sender=b_sender, domain=br["sender_domain"] or "", subject=b_subj,
            summary=b_info["summary"], action=b_info["action"], body=b_body, kind=b_info["kind"],
        ):
            for tok in extract_mercari_shops_order_refs(b_subj, b_info["summary"], b_info["action"], b_body):
                orders.add(tok.lower())
    return orders


async def filter_mercari_shops_hifi_mail_items(
    conn: asyncpg.Connection,
    sealer: Sealer,
    items: list[dict[str, Any]],
    limit: int,
) -> list[dict[str, Any]]:
    """对 mail.info() 候选列表过滤煤炉 Shops HiFi 卖家侧来信与同单无品名跟进（尊重显式 allow 规则，只读不改原件）。"""
    shops_ids = [
        x["id"] for x in items
        if is_mercari_shops_domain(x.get("domain") or "", x.get("from") or "")
    ]
    if not shops_ids:
        return items[:limit]
    rules = await list_rules(conn)
    hifi_orders = await load_mercari_shops_hifi_orders(conn, sealer)
    need_body = [
        x["id"] for x in items
        if is_mercari_shops_domain(x.get("domain") or "", x.get("from") or "")
        and (not x.get("order_ref") or str(x.get("order_ref") or "").strip().lower() not in hifi_orders)
    ]
    bodies: dict[str, str] = {}
    if need_body:
        for br in await mail_projection.fetch_message_bodies_by_ids(conn, need_body):
            raw_b = br["sealed_body"] or br["body"] or ""
            if raw_b:
                bodies[br["id"]] = _open_text(sealer, raw_b)
    for x in items:
        if not is_mercari_shops_domain(x.get("domain") or "", x.get("from") or ""):
            continue
        b_txt = bodies.get(x["id"], "")
        if is_mercari_shops_hifi_seller_mail(
            sender=x.get("from") or "", domain=x.get("domain") or "", subject=x.get("subject") or "",
            summary=x.get("summary") or "", action=x.get("action") or "", body=b_txt, kind=x.get("kind") or "",
        ):
            for tok in extract_mercari_shops_order_refs(
                x.get("order_ref") or "", x.get("subject") or "", x.get("summary") or "", x.get("action") or "", b_txt,
            ):
                hifi_orders.add(tok.lower())
    out: list[dict[str, Any]] = []
    for x in items:
        if is_mercari_shops_domain(x.get("domain") or "", x.get("from") or ""):
            if explicit_mail_allow_rule(
                rules,
                sender=x.get("from") or "",
                domain=x.get("domain") or "",
                list_id=x.get("list_id") or "",
                subject=x.get("subject") or "",
                summary=x.get("summary") or "",
            ) is not None:
                out.append(x)
                if len(out) >= limit:
                    break
                continue
            b_txt = bodies.get(x["id"], "")
            if is_mercari_shops_hifi_seller_mail(
                sender=x.get("from") or "", domain=x.get("domain") or "", subject=x.get("subject") or "",
                summary=x.get("summary") or "", action=x.get("action") or "", body=b_txt, kind=x.get("kind") or "",
                order_ref=x.get("order_ref") or "", known_hifi_orders=hifi_orders,
            ):
                continue
        out.append(x)
        if len(out) >= limit:
            break
    return out


async def suppress_backfill_mercari_shops_hifi(
    conn: asyncpg.Connection,
    sealer: Sealer,
    rows: list[Any],
) -> set[str]:
    """补判存量待办时，对煤炉 Shops HiFi 卖家侧来信仅清用户侧待办标记（尊重显式 allow 规则），绝不写 done_at。返回已处理的 message_id 集合。"""
    if not any(is_mercari_shops_domain(r["sender_domain"] or "") for r in rows):
        return set()
    rules = await list_rules(conn)
    hifi_orders = await load_mercari_shops_hifi_orders(conn, sealer)
    handled: set[str] = set()
    for r in rows:
        sender = _open_text(sealer, r["info_sender"] or r["msg_sender"] or "")
        if not is_mercari_shops_domain(r["sender_domain"] or "", sender):
            continue
        summary = _open_text(sealer, r["summary"] or "")
        action = _open_text(sealer, r["action"] or "")
        subject = _open_text(sealer, r["subject"] or "")
        if explicit_mail_allow_rule(
            rules,
            sender=sender,
            domain=r["sender_domain"] or "",
            list_id=str(r.get("list_id") or "") if hasattr(r, "get") else "",
            subject=subject,
            summary=summary,
        ) is not None:
            continue
        oref = str(r["order_ref"] or "")
        body_txt = _open_text(sealer, r["sealed_body"] or "") if (r["sealed_body"] and (not oref or oref.lower() not in hifi_orders)) else ""
        if is_mercari_shops_hifi_seller_mail(
            sender=sender, domain=r["sender_domain"] or "", subject=subject,
            summary=summary, action=action, body=body_txt, kind=r["kind"] or "",
            order_ref=oref, known_hifi_orders=hifi_orders,
        ):
            mail_writer = domain_registry.get_mail_info_writer()
            if mail_writer is not None:
                await mail_writer.suppress_action_fn(conn, r["message_id"])
                handled.add(r["message_id"])
    return handled


def evaluate_mail(
    rules: list[dict[str, Any]], *, sender: str, domain: str, list_id: str, subject: str, summary: str,
    kind: str, due: date | None, known_person: bool = False,
    action: str = "", body: str = "", order_ref: str = "",
    known_hifi_orders: set[str] | frozenset[str] | None = None,
) -> tuple[str, dict | None]:
    del due
    blob = f"{subject}\n{summary}"
    matches = _collect(rules, {"mail"}, sender=sender, domain=domain, list_id=list_id, source="", event_kind="", blob=blob)
    allow = next((r for r in matches if r.get("kind") == "allow"), None)
    if allow is not None:
        return "allow", allow
    real_mute = next((r for r in matches if r.get("kind") == "mute" and not r.get("shadow")), None)
    if real_mute is not None:
        return "mute", real_mute
    if is_mercari_shops_hifi_seller_mail(
        sender=sender, domain=domain, subject=subject, summary=summary,
        action=action, body=body, kind=kind, order_ref=order_ref,
        known_hifi_orders=known_hifi_orders,
    ):
        return "mute", dict(_MERCARI_SHOPS_HIFI_MATCH)
    if is_seller_shipping_or_ebay_offer_mail(
        sender=sender, domain=domain, subject=subject, summary=summary,
        action=action, body=body, kind=kind,
    ):
        return "mute", dict(_SELLER_SHIPPING_MUTE_MATCH)
    floor = known_person or kind in ("bill", "deadline", "school")
    if floor:
        return "allow", None
    return _pick(matches)


def evaluate_event(
    rules: list[dict[str, Any]], *, source: str, kind: str, title: str, urgency: str,
    summary: str = "", payload_text: str = "", order_ref: str = "",
    known_hifi_orders: set[str] | frozenset[str] | None = None,
) -> tuple[str, dict | None]:
    matches = _collect(
        rules, {"event", "push"}, sender="", domain="", list_id="", source=source, event_kind=kind,
        blob=f"{title}\n{urgency}",
    )
    allow = next((r for r in matches if r.get("kind") == "allow"), None)
    if allow is not None:
        return "allow", allow
    real_mute = next((r for r in matches if r.get("kind") == "mute" and not r.get("shadow")), None)
    if real_mute is not None:
        return "mute", real_mute
    if is_mercari_shops_hifi_seller_event(
        source=source, kind=kind, title=title, summary=summary,
        payload_text=payload_text, order_ref=order_ref,
        known_hifi_orders=known_hifi_orders,
    ):
        return "mute", dict(_MERCARI_SHOPS_HIFI_MATCH)
    if is_seller_shipping_or_ebay_offer_event(
        source=source, kind=kind, title=title, summary=summary,
        payload_text=payload_text,
    ):
        return "mute", dict(_SELLER_SHIPPING_MUTE_MATCH)
    if source == "hakoniwa" or _EVENT_FLOOR_RE.search(f"{source} {kind}"):
        return "allow", None
    return _pick(matches)


async def record_first_hit_and_pop_notice(conn: asyncpg.Connection, rule_id: int | None) -> dict | None:
    if not rule_id:
        return None
    async with conn.transaction():
        row = await conn.fetchrow(
            """UPDATE attention_rules
               SET first_hit_at = coalesce(first_hit_at, now()), first_hit_notified = true, updated_at = now()
               WHERE id=$1 AND active AND NOT shadow AND kind IN ('mute', 'quiet') AND NOT first_hit_notified
               RETURNING id, note, rule_key""",
            int(rule_id))
    if row is None:
        return None
    note = (row["note"] or row["rule_key"] or "").strip()
    return {"rule_id": int(row["id"]), "note": note or row["rule_key"]}


async def stash_first_notice(conn: asyncpg.Connection, notice: dict | None) -> None:
    if not notice:
        return
    async with conn.transaction():
        await conn.execute(
            """INSERT INTO settings(key, value, updated_by) VALUES ($1, $2, 'attention')
               ON CONFLICT (key) DO NOTHING""",
            NOTICE_KEY, json.dumps(notice, ensure_ascii=False))


async def take_first_muted_notice(conn: asyncpg.Connection) -> dict | None:
    from . import viewer
    if not viewer.writes_allowed():   # 这条提示取一次就删，只读旁观不能替本人取走
        return None
    async with conn.transaction():
        raw = await conn.fetchval("SELECT value FROM settings WHERE key=$1 FOR UPDATE", NOTICE_KEY)
        if not raw:
            return None
        await conn.execute("DELETE FROM settings WHERE key=$1", NOTICE_KEY)
    try:
        data = json.loads(raw)
    except ValueError:
        return None
    return data if isinstance(data, dict) else None


def _in_days(value: Any, today: date) -> int | None:
    if value is None or value == "":
        return None
    if isinstance(value, int) and not isinstance(value, bool):
        return value
    if isinstance(value, date) and not isinstance(value, datetime):
        return (value - today).days
    try:
        return (date.fromisoformat(str(value)[:10]) - today).days
    except ValueError:
        return None


def _open_text(sealer: Sealer, raw: str) -> str:
    try:
        return sealer.open(raw) if raw else ""
    except Exception:  # noqa: BLE001 — 坏密文不该让今天页打不开
        return raw or ""


def _parse_dt(value: Any) -> datetime | None:
    return _as_dt(value)


def _agenda_conflict(agenda: list[dict[str, Any]]) -> dict[str, Any] | None:
    spans = []
    for item in agenda or []:
        start, end = _parse_dt(item.get("start_at")), _parse_dt(item.get("end_at"))
        if start and end and end > start:
            spans.append((start, end, item))
    spans.sort(key=lambda x: (x[0], str(x[2].get("id") or "")))
    for i, (s1, e1, a) in enumerate(spans):
        for s2, e2, b in spans[i + 1:]:
            if s2 >= e1:
                break
            if s1 < e2 and s2 < e1:
                left = a.get("summary") or "日程"
                right = b.get("summary") or "另一件"
                return {
                    "kind": "calendar_conflict", "tier": 0, "in_days": 0, "urgent": True, "hot": True,
                    "badge": "冲突", "title": "两件日程撞在一起", "sub": f"{left} · {right}",
                    "id": a.get("id"), "ref": f"agenda:{a.get('id')}:{b.get('id')}",
                    "order_ref": "", "thread_id": "",
                }
    return None


async def build_attention_top3(
    conn: asyncpg.Connection, sealer: Sealer, today_data: dict[str, Any], today: date,
) -> list[dict[str, Any]]:
    """服务器算好的三件最该看的事。开发交付单最多占一格；同一订单号或同一邮件线程只留优先级最高的那条。"""
    cands: list[dict[str, Any]] = []
    conflict = _agenda_conflict(list(today_data.get("agenda") or []))
    if conflict:
        cands.append(conflict)

    for card in today_data.get("cards") or []:
        if (card.get("state") or "open") != "open":
            continue
        kind = "ask" if card.get("kind") in ("ask", "inquire") else "card"
        cands.append({
            "kind": kind, "tier": 2, "in_days": None, "badge": "要回",
            "title": str(card.get("title") or "有一件要你看"), "sub": str(card.get("text") or "")[:80],
            "id": card.get("id"), "ref": f"card:{card.get('id')}", "order_ref": "", "thread_id": "",
        })

    for prom in today_data.get("promises") or []:
        if prom.get("done") or (prom.get("direction") and prom.get("direction") != "我答应的"):
            continue
        left = _in_days(prom.get("in_days") if prom.get("in_days") is not None else prom.get("due"), today)
        tier = 0 if left is not None and left <= 1 else 2
        cands.append({
            "kind": "promise", "tier": tier, "in_days": left, "badge": "截止" if tier == 0 else "要回",
            "title": str(prom.get("what") or "我答应的事"), "sub": str(prom.get("person") or ""),
            "id": prom.get("id"), "ref": f"promise:{prom.get('id')}", "order_ref": "", "thread_id": "",
        })

    for bill in today_data.get("soon") or []:
        left = _in_days(bill.get("days_left"), today)
        if left is None or left > 7:
            continue
        tier = 0 if left <= 1 else 1
        name = str(bill.get("name") or "快续费")
        cands.append({
            "kind": "bill", "tier": tier, "in_days": left, "badge": "截止" if tier == 0 else "账单",
            "title": name, "sub": str(bill.get("plan") or bill.get("renews_on") or ""),
            "id": bill.get("name"), "ref": f"soon:{name}", "order_ref": "", "thread_id": "",
        })

    todos = list((today_data.get("mail") or {}).get("todo") or [])
    ids = [str(t.get("id")) for t in todos if t.get("id")]
    refs = await mail_projection.fetch_todo_thread_refs(conn, ids) if ids else {}
    for todo in todos:
        if (todo.get("action_kind") or "") == "none":
            continue
        extra = refs.get(str(todo.get("id") or ""))
        order_ref = str(todo.get("order_ref") or (extra["order_ref"] if extra else "") or "")
        thread_id = str(todo.get("thread_id") or (extra["thread_id"] if extra else "") or "")
        left = _in_days(todo.get("in_days") if todo.get("in_days") is not None else todo.get("due"), today)
        if left is not None and left <= 1:
            tier, kind, badge = 0, "deadline", "截止"
        else:
            tier, kind, badge = 2, "mail", "要回"
        cands.append({
            "kind": kind, "tier": tier, "in_days": left, "badge": badge,
            "title": str(todo.get("action") or todo.get("summary") or "有封信等你"),
            "sub": str(todo.get("summary") or todo.get("from") or "")[:80],
            "id": todo.get("id"), "ref": order_ref or thread_id or f"mail:{todo.get('id')}",
            "order_ref": order_ref, "thread_id": thread_id,
        })

    for draft in await mail_projection.fetch_pending_outbox_briefs(conn, limit=20):
        cands.append({
            "kind": "draft", "tier": 2, "in_days": None, "badge": "要回",
            "title": _open_text(sealer, draft["subject"]) or "有一封信等你点发送",
            "sub": "还在发件箱里", "id": draft["id"], "ref": f"draft:{draft['id']}",
            "order_ref": "", "thread_id": draft["thread_id"] or "",
        })

    for item in await conn.fetch(
        """SELECT id, key, kind, title, due FROM butler_items
           WHERE status='open' AND mode='suggested' ORDER BY due NULLS LAST, id LIMIT 40"""
    ):
        title = _open_text(sealer, item["title"])
        left = _in_days(item["due"], today)
        key = item["key"] or ""
        blob = f"{key} {title}"
        if key.startswith(("renew:", "charge-big:")):
            tier, kind, badge = (0, "deadline", "截止") if left is not None and left <= 1 else (1, "bill", "账单")
        elif item["kind"] == "决断":
            tier, kind, badge = (0, "decision", "截止") if left is not None and left <= 1 else (2, "decision", "要回")
        elif item["kind"] == "叩问":
            tier, kind, badge = 2, "say", "要回"
        elif left is not None and left <= 1:
            tier, kind, badge = 0, "deadline", "截止"
        else:
            tier, kind, badge = 2, "decision", "要回"
        cands.append({
            "kind": kind, "tier": tier, "in_days": left, "badge": badge, "title": title or "有一件要你定",
            "sub": f"截止 {item['due'].isoformat()}" if item["due"] else "", "id": item["id"], "ref": key or f"item:{item['id']}",
            "order_ref": extract_order_ref(blob), "thread_id": "",
        })

    for dev in await conn.fetch(
        """SELECT id, project, title, state FROM dev_deliverables
           WHERE state = ANY($1::text[]) ORDER BY updated_at DESC, id DESC LIMIT 20""",
        list(_DEV_STATES),
    ):
        cands.append({
            "kind": "dev", "tier": 3, "in_days": None, "badge": "待合并",
            "title": dev["title"] or dev["project"] or "有一份改动等你看",
            "sub": f"{dev['project']} · {dev['state']}", "id": dev["id"], "ref": f"dev:{dev['id']}",
            "order_ref": "", "thread_id": "",
        })

    cands.sort(key=lambda c: (c["tier"], c["in_days"] if isinstance(c.get("in_days"), int) else 99, str(c["kind"]), str(c.get("id"))))
    seen_order: set[str] = set()
    seen_thread: set[str] = set()
    dev_n = 0
    picked: list[dict[str, Any]] = []
    for cand in cands:
        order_ref = (cand.get("order_ref") or "").strip()
        thread_id = (cand.get("thread_id") or "").strip()
        if order_ref and order_ref in seen_order:
            continue
        if thread_id and thread_id in seen_thread:
            continue
        if cand["kind"] == "dev":
            if dev_n >= 1:
                continue
            dev_n += 1
        if order_ref:
            seen_order.add(order_ref)
        if thread_id:
            seen_thread.add(thread_id)
        tier = cand["tier"]
        left = cand.get("in_days")
        picked.append({
            "kind": cand["kind"],
            "rank": len(picked) + 1,
            "urgent": tier <= 1,
            "hot": tier == 0 or (tier == 1 and isinstance(left, int) and left <= 1),
            "badge": cand["badge"],
            "title": str(cand["title"])[:80],
            "sub": str(cand.get("sub") or "")[:80],
            "id": cand.get("id"),
            "ref": cand.get("ref") or "",
        })
        if len(picked) >= 3:
            break
    return picked
