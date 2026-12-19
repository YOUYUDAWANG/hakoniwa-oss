"""心愿与打折雷达（Wish Radar）：公开商品页纯静态现价解析、SSRF 防护、反爬挑战静默跳过与好价命中提醒。

合规与安全红线：
1. 仅允许访问公开的 `http://` / `https://` URL，DNS 解析出的所有 IP 均校验为公网地址，严禁私网、环回、链路本地及云元数据地址（防 SSRF）；
2. 单次请求超时严格限制为 10 秒，重定向最多手动跟随 3 跳且逐跳重验 SSRF；
3. 一旦遇到 401/403/429/5xx 或响应含 CAPTCHA / Cloudflare Turnstile / 人机验证挑战特征，立即静默跳过（记为 `skipped_gated`），严禁任何重试或绕过行为；
4. 仅当有效现价 `price <= target_price` 时，在单个数据库事务内将心愿更新为 `status = 'hit'` 并幂等创建自然中文提醒卡；未跌破心理价时静默不发卡。
"""

from __future__ import annotations

import asyncio
from collections.abc import Mapping
from datetime import date
from decimal import Decimal, InvalidOperation
from html.parser import HTMLParser
import inspect
import ipaddress
import json
import logging
import math
import re
import socket
from typing import Any
from urllib.parse import urljoin, urlsplit

import asyncpg
import httpx

from . import clock, domain_registry
from . import confirm_cards as butler_items
from .brain import plain
from .seal import Sealer

log = logging.getLogger("hakoniwa.wish_radar")

FETCH_TIMEOUT_SECONDS = 10.0
MAX_REDIRECT_HOPS = 3
MAX_HTML_BYTES = 1_500_000

_USER_AGENT = "Mozilla/5.0 (compatible; HakoniwaWishRadar/1.0)"

# 危险内网或本机域名后缀
_BLOCKED_HOSTS = frozenset({
    "localhost",
    "localhost.localdomain",
    "ip6-localhost",
    "ip6-loopback",
    "metadata",
    "metadata.google.internal",
    "instance-data",
})
_BLOCKED_HOST_SUFFIXES = (".localhost", ".local", ".internal", ".home.arpa", ".lan")
_CGNAT_NET = ipaddress.ip_network("100.64.0.0/10")
_TEST_OFFLINE_SUFFIXES = (".example", ".example.com", ".example.org", ".example.net", ".test", ".invalid")

# 反爬与人机挑战页面特征（命中即静默跳过，绝不重试或绕过）
_GATED_STATUS_CODES = frozenset({401, 403, 429})
_GATE_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"cf-turnstile|challenges\.cloudflare\.com/turnstile|_cf_chl_opt|cf-chl-bypass", re.I),
    re.compile(r"Attention Required!\s*\|\s*Cloudflare", re.I),
    re.compile(r"<title>\s*Just a moment\.\.\.\s*</title>", re.I),
    re.compile(r"\bg-recaptcha\b|\bh-captcha\b|hcaptcha\.com/1/api\.js|recaptcha/api\.js", re.I),
    re.compile(r"\baltcha-widget\b|captcha-delivery\.com", re.I),
    re.compile(r"verify\s+you\s+are\s+(?:a\s+)?human|are\s+you\s+a\s+robot|bot\s+verification", re.I),
    re.compile(r"请完成人机验证|安全验证.*滑动|ロボットではありません", re.I),
    re.compile(r"<(?:form|div|iframe)[^>]+id=[\"'][^\"']*captcha[^\"']*[\"']", re.I),
)

_JSON_LD_RE = re.compile(
    r"<script\b[^>]*\btype\s*=\s*[\"']?application/ld\+json[\"']?[^>]*>(.*?)</script>",
    re.I | re.S,
)
_URL_IN_TEXT_RE = re.compile(r"https?://[^\s<>\"'）)】\]]+")

_CURRENCY_SYMBOL_MAP: tuple[tuple[str, str], ...] = (
    ("HK$", "HKD"),
    ("NT$", "TWD"),
    ("CA$", "CAD"),
    ("A$", "AUD"),
    ("US$", "USD"),
    ("CN¥", "CNY"),
    ("JP¥", "JPY"),
    ("$", "USD"),
    ("€", "EUR"),
    ("£", "GBP"),
)
_ISO_CURRENCY_RE = re.compile(r"\b(JPY|CNY|RMB|USD|EUR|GBP|HKD|TWD|CAD|AUD|KRW|SGD|CHF)\b", re.I)
_FULLWIDTH_TRANS = str.maketrans("０１２３４５６７８９，．￥", "0123456789,.¥")
_PRICE_NUMBER_RE = re.compile(r"(?<![A-Za-z0-9])(\d{1,12}(?:,\d{3})*(?:\.\d{1,4})?|\d+(?:\.\d{1,4})?)")


class SSRFBlockedError(ValueError):
    """目标 URL 违反公开外网与防 SSRF 安全边界。"""


class GatedResponseError(RuntimeError):
    """目标站点返回鉴权/限流/5xx 或反爬人机验证挑战，按规静默跳过。"""


def _normalize_currency(raw_currency: str | None, raw_price_text: str = "") -> str | None:
    cur = (raw_currency or "").strip()
    combined = f"{cur} {raw_price_text}".translate(_FULLWIDTH_TRANS)
    if cur:
        up = cur.upper()
        if up == "RMB":
            return "CNY"
        if re.fullmatch(r"[A-Z]{3}", up):
            return up
        if cur in ("円", "日元"):
            return "JPY"
        if cur in ("元", "人民币"):
            return "CNY"
    m_iso = _ISO_CURRENCY_RE.search(combined)
    if m_iso:
        code = m_iso.group(1).upper()
        return "CNY" if code == "RMB" else code
    for sym, code in _CURRENCY_SYMBOL_MAP:
        if sym in combined:
            return code
    if "円" in combined or "税込" in combined or "税抜" in combined:
        return "JPY"
    if "人民币" in combined or ("元" in combined and "日元" not in combined):
        return "CNY"
    if "¥" in combined:
        return "JPY"
    return None


def _parse_price_value(raw: Any) -> float | None:
    if raw is None or isinstance(raw, bool):
        return None
    if isinstance(raw, (int, float)):
        val = float(raw)
        return round(val, 2) if math.isfinite(val) and 0 < val < 1e11 else None
    text = str(raw).translate(_FULLWIDTH_TRANS).strip()
    if not text:
        return None
    # 清理常见货币前缀和税费标注后提取数值
    cleaned = re.sub(r"(?:HK\$|NT\$|CA\$|A\$|US\$|CN¥|JP¥)", " ", text, flags=re.I)
    m = _PRICE_NUMBER_RE.search(cleaned)
    if not m:
        return None
    num_str = m.group(1).replace(",", "")
    try:
        val = float(num_str)
    except ValueError:
        return None
    if not math.isfinite(val) or val <= 0 or val >= 1e11:
        return None
    return round(val, 2)


def _type_matches(node_type: Any, targets: set[str]) -> bool:
    if isinstance(node_type, str):
        base = node_type.rsplit("/", 1)[-1].rsplit(":", 1)[-1].strip()
        return base in targets
    if isinstance(node_type, list):
        return any(_type_matches(x, targets) for x in node_type)
    return False


def _extract_from_offer_obj(offer: Any, fallback_currency: str | None = None) -> list[tuple[float, str | None]]:
    out: list[tuple[float, str | None]] = []
    if isinstance(offer, list):
        for item in offer:
            out.extend(_extract_from_offer_obj(item, fallback_currency))
        return out
    if not isinstance(offer, dict):
        return out
    cur_raw = offer.get("priceCurrency") or fallback_currency
    # 嵌套 offers（例如 AggregateOffer.offers）
    if "offers" in offer:
        out.extend(_extract_from_offer_obj(offer["offers"], str(cur_raw) if cur_raw else None))
    for key in ("lowPrice", "price", "highPrice"):
        if key == "highPrice" and out:
            continue
        raw_val = offer.get(key)
        if raw_val is not None and raw_val != "":
            price = _parse_price_value(raw_val)
            if price is not None:
                cur = _normalize_currency(str(cur_raw) if cur_raw else None, str(raw_val))
                out.append((price, cur))
                break
    spec = offer.get("priceSpecification")
    if spec is not None and not out:
        specs = spec if isinstance(spec, list) else [spec]
        for sp in specs:
            if isinstance(sp, dict):
                sp_cur = sp.get("priceCurrency") or cur_raw
                sp_val = sp.get("price") or sp.get("minPrice")
                price = _parse_price_value(sp_val)
                if price is not None:
                    cur = _normalize_currency(str(sp_cur) if sp_cur else None, str(sp_val))
                    out.append((price, cur))
    return out


def _collect_jsonld_candidates(node: Any, product_hits: list[tuple[float, str | None]], generic_offer_hits: list[tuple[float, str | None]]) -> None:
    if isinstance(node, list):
        for item in node:
            _collect_jsonld_candidates(item, product_hits, generic_offer_hits)
        return
    if not isinstance(node, dict):
        return
    ntype = node.get("@type")
    if _type_matches(ntype, {"Product", "IndividualProduct", "ProductGroup", "ProductModel", "SomeProducts"}):
        if "offers" in node:
            product_hits.extend(_extract_from_offer_obj(node["offers"], node.get("priceCurrency")))
        elif "price" in node or "lowPrice" in node:
            product_hits.extend(_extract_from_offer_obj(node, node.get("priceCurrency")))
    elif _type_matches(ntype, {"Offer", "AggregateOffer"}):
        generic_offer_hits.extend(_extract_from_offer_obj(node, node.get("priceCurrency")))

    for sub_key in ("@graph", "mainEntity", "mainEntityOfPage", "hasVariant", "itemListElement", "item"):
        if sub_key in node:
            _collect_jsonld_candidates(node[sub_key], product_hits, generic_offer_hits)


class _StaticPriceHTMLParser(HTMLParser):
    """纯静态解析 Meta 标签与 Microdata itemprop 价格标记。"""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.meta_prices: list[tuple[int, str]] = []
        self.meta_currencies: list[tuple[int, str]] = []
        self.itemprop_prices: list[str] = []
        self.itemprop_currencies: list[str] = []
        self._capture_stack: list[tuple[str, str, list[str]]] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        t = tag.lower()
        amap = {k.lower(): (v or "") for k, v in attrs if k}
        if t == "meta":
            prop = (amap.get("property") or amap.get("name") or "").strip().lower()
            content = amap.get("content", "").strip()
            if content:
                if prop in ("og:price:amount", "product:price:amount"):
                    prio = 0 if prop == "product:price:amount" else 1
                    self.meta_prices.append((prio, content))
                elif prop in ("og:price:currency", "product:price:currency"):
                    prio = 0 if prop == "product:price:currency" else 1
                    self.meta_currencies.append((prio, content))

        itemprop_raw = amap.get("itemprop", "").strip()
        if itemprop_raw:
            props = {p.strip().lower() for p in itemprop_raw.split() if p.strip()}
            if "price" in props:
                attr_val = amap.get("content", "").strip() or amap.get("value", "").strip()
                if attr_val:
                    self.itemprop_prices.append(attr_val)
                elif t not in ("meta", "link", "input", "br", "hr", "img"):
                    self._capture_stack.append((t, "price", []))
            if "pricecurrency" in props:
                attr_cur = amap.get("content", "").strip() or amap.get("value", "").strip()
                if attr_cur:
                    self.itemprop_currencies.append(attr_cur)
                elif t not in ("meta", "link", "input", "br", "hr", "img"):
                    self._capture_stack.append((t, "currency", []))

    def handle_data(self, data: str) -> None:
        if self._capture_stack:
            for _, _, buf in self._capture_stack:
                buf.append(data)

    def handle_endtag(self, tag: str) -> None:
        if not self._capture_stack:
            return
        t = tag.lower()
        for idx in range(len(self._capture_stack) - 1, -1, -1):
            open_tag, kind, buf = self._capture_stack[idx]
            if open_tag == t:
                self._capture_stack.pop(idx)
                joined = "".join(buf).strip()
                if joined:
                    if kind == "price":
                        self.itemprop_prices.append(joined)
                    else:
                        self.itemprop_currencies.append(joined)
                break


def extract_public_price(html: str) -> tuple[float | None, str | None]:
    """从公开商品页 HTML 纯静态提取 `(现价, 币种)`。

    优先级：
    1. `<script type="application/ld+json">` 中的 `Product` / `@graph` -> `offers` (`lowPrice` / `price`, `priceCurrency`)；
    2. Meta 标签 `og:price:amount` / `product:price:amount`；
    3. Microdata `itemprop="price"` 属性或内部文本。
    """
    if not html or not isinstance(html, str):
        return None, None

    # 1. JSON-LD
    product_hits: list[tuple[float, str | None]] = []
    generic_offer_hits: list[tuple[float, str | None]] = []
    for match in _JSON_LD_RE.finditer(html):
        raw_block = match.group(1).strip()
        if not raw_block:
            continue
        # 去掉偶然包裹的 HTML 注释
        raw_block = re.sub(r"^\s*<!--|-->\s*$", "", raw_block).strip()
        parsed: Any = None
        try:
            parsed = json.loads(raw_block)
        except json.JSONDecodeError:
            try:
                parsed, _ = json.JSONDecoder().raw_decode(raw_block)
            except json.JSONDecodeError:
                continue
        _collect_jsonld_candidates(parsed, product_hits, generic_offer_hits)

    chosen_ld = product_hits or generic_offer_hits
    if chosen_ld:
        chosen_ld.sort(key=lambda pair: pair[0])
        best_price, best_cur = chosen_ld[0]
        if best_cur is None:
            best_cur = next((c for _, c in chosen_ld if c), None)
        return best_price, best_cur

    # 2 & 3. Meta 标签与 itemprop="price"
    parser = _StaticPriceHTMLParser()
    try:
        parser.feed(html)
        parser.close()
    except Exception:  # noqa: BLE001 — 容忍畸形 HTML 标签
        pass

    meta_cur: str | None = None
    if parser.meta_currencies:
        parser.meta_currencies.sort(key=lambda x: x[0])
        meta_cur = parser.meta_currencies[0][1]

    if parser.meta_prices:
        parser.meta_prices.sort(key=lambda x: x[0])
        for _, raw_p in parser.meta_prices:
            price = _parse_price_value(raw_p)
            if price is not None:
                cur = _normalize_currency(meta_cur, raw_p)
                return price, cur

    itemprop_cur = parser.itemprop_currencies[0] if parser.itemprop_currencies else meta_cur
    for raw_p in parser.itemprop_prices:
        price = _parse_price_value(raw_p)
        if price is not None:
            cur = _normalize_currency(itemprop_cur, raw_p)
            return price, cur

    return None, None


def _assert_public_ip(ip_raw: str) -> str:
    """校验单个 IP 必须是公开可路由外网地址，拒绝私网/环回/链路本地/保留/云元数据地址。"""
    cleaned = ip_raw.strip().strip("[]")
    if "%" in cleaned:
        cleaned = cleaned.split("%", 1)[0]
    try:
        ip_obj = ipaddress.ip_address(cleaned)
    except ValueError as exc:
        raise SSRFBlockedError(f"非法 IP 地址：{ip_raw}") from exc

    candidates = [ip_obj]
    if isinstance(ip_obj, ipaddress.IPv6Address) and ip_obj.ipv4_mapped is not None:
        candidates.append(ip_obj.ipv4_mapped)

    for cand in candidates:
        if (
            cand.is_private
            or cand.is_loopback
            or cand.is_link_local
            or cand.is_multicast
            or cand.is_reserved
            or cand.is_unspecified
            or (isinstance(cand, ipaddress.IPv4Address) and cand in _CGNAT_NET)
            or not cand.is_global
        ):
            raise SSRFBlockedError(f"禁止访问非公开网络地址：{cand}")
    return str(ip_obj)


def _try_parse_ip_literal(host: str) -> ipaddress.IPv4Address | ipaddress.IPv6Address | None:
    h = host.strip().strip("[]")
    if not h:
        return None
    if h.isdigit():
        try:
            num = int(h)
            if 0 <= num <= 0xFFFFFFFF:
                return ipaddress.IPv4Address(num)
        except ValueError:
            return None
    try:
        return ipaddress.ip_address(h)
    except ValueError:
        return None


def validate_public_url(url: str, *, allow_offline_test_host: bool = False) -> tuple[str, list[str]]:
    """校验 URL 为公开 `http://` / `https://` 且解析出的所有 IP 均为公网地址。"""
    s = (url or "").strip()
    if not s or len(s) > 2000:
        raise SSRFBlockedError("URL 为空或长度超限")
    parts = urlsplit(s)
    scheme = (parts.scheme or "").lower()
    if scheme not in ("http", "https"):
        raise SSRFBlockedError(f"仅允许 http/https 公开链接，拒绝协议：{scheme or '空'}")
    if parts.username or parts.password:
        raise SSRFBlockedError("禁止带认证凭据的 URL")
    host = (parts.hostname or "").strip().lower().rstrip(".")
    if not host:
        raise SSRFBlockedError("URL 缺少有效主机名")
    if host in _BLOCKED_HOSTS or any(host.endswith(suf) for suf in _BLOCKED_HOST_SUFFIXES):
        raise SSRFBlockedError(f"禁止访问内网或本机主机名：{host}")

    try:
        port = parts.port or (443 if scheme == "https" else 80)
    except ValueError as exc:
        raise SSRFBlockedError("URL 端口不合法") from exc

    literal_ip = _try_parse_ip_literal(host)
    if literal_ip is not None:
        checked = _assert_public_ip(str(literal_ip))
        return s, [checked]

    try:
        infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except socket.gaierror as exc:
        if allow_offline_test_host and any(host.endswith(suf) for suf in _TEST_OFFLINE_SUFFIXES):
            return s, []
        raise SSRFBlockedError(f"无法解析目标域名：{host}") from exc

    resolved_ips: list[str] = []
    for info in infos:
        sockaddr = info[4]
        if not sockaddr:
            continue
        ip_str = str(sockaddr[0])
        checked = _assert_public_ip(ip_str)
        if checked not in resolved_ips:
            resolved_ips.append(checked)

    if not resolved_ips:
        raise SSRFBlockedError(f"域名未解析出有效公网地址：{host}")
    return s, resolved_ips


def is_gated_response(status_code: int, html: str = "", headers: Mapping[str, str] | None = None) -> bool:
    """识别 401/403/429/5xx 或 CAPTCHA / Cloudflare Turnstile 等反爬门禁。"""
    if status_code in _GATED_STATUS_CODES or status_code >= 500:
        return True
    if headers:
        lowered = {str(k).lower(): str(v) for k, v in headers.items()}
        if "challenge" in lowered.get("cf-mitigated", "").lower():
            return True
    body = html or ""
    return any(pat.search(body) for pat in _GATE_PATTERNS)


async def _default_fetch_public_html(url: str) -> tuple[int, str, dict[str, str]]:
    """带 10s 超时与逐跳 SSRF 校验的零重试 HTTP GET 抓取。"""
    current_url = url
    timeout = httpx.Timeout(FETCH_TIMEOUT_SECONDS, connect=5.0)
    async with httpx.AsyncClient(
        timeout=timeout,
        follow_redirects=False,
        trust_env=False,
        headers={
            "User-Agent": _USER_AGENT,
            "Accept": "text/html,application/xhtml+xml;q=0.9,*/*;q=0.8",
            "Accept-Language": "ja,zh-CN;q=0.9,en;q=0.8",
        },
    ) as client:
        for _ in range(MAX_REDIRECT_HOPS + 1):
            await asyncio.to_thread(validate_public_url, current_url, allow_offline_test_host=False)
            resp = await client.get(current_url)
            if resp.status_code in (301, 302, 303, 307, 308):
                loc = resp.headers.get("location", "").strip()
                if not loc:
                    return resp.status_code, "", dict(resp.headers)
                current_url = urljoin(current_url, loc)
                continue
            text = resp.text[:MAX_HTML_BYTES] if resp.text else ""
            return resp.status_code, text, dict(resp.headers)
    return 429, "", {}


async def _invoke_fetcher(url: str, fetcher: Any) -> tuple[int, str, dict[str, str]]:
    if fetcher is None:
        return await _default_fetch_public_html(url)

    # 即便注入了测试 fetcher，也必须先执行公开协议与防 SSRF 校验！
    await asyncio.to_thread(validate_public_url, url, allow_offline_test_host=True)
    res = fetcher(url)
    if inspect.isawaitable(res):
        res = await res
    if isinstance(res, httpx.Response):
        return res.status_code, res.text[:MAX_HTML_BYTES], dict(res.headers)
    if isinstance(res, tuple):
        if len(res) == 2:
            return int(res[0]), str(res[1] or ""), {}
        if len(res) >= 3:
            hdrs = res[2] if isinstance(res[2], Mapping) else {}
            return int(res[0]), str(res[1] or ""), dict(hdrs)
    if isinstance(res, Mapping):
        return (
            int(res.get("status_code", res.get("status", 200))),
            str(res.get("html", res.get("text", res.get("body", ""))) or ""),
            dict(res.get("headers") or {}),
        )
    if isinstance(res, str):
        return 200, res, {}
    raise TypeError(f"不支持的 fetcher 返回类型：{type(res).__name__}")


def _safe_open(sealer: Sealer | None, raw: Any) -> str:
    s = str(raw or "")
    if not s:
        return ""
    if sealer is not None and s.startswith("enc:v1:"):
        return sealer.open(s)
    return s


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


def extract_wish_url(row: Mapping[str, Any], sealer: Sealer | None = None) -> str:
    """从 `wishes` 行中按优先级提取公开商品链接（`url` 列 / `evidence_refs` / `query_hint` / `note_sealed`）。"""
    direct = str(row.get("url") or "").strip()
    if direct.startswith(("http://", "https://")):
        return direct
    for item in _json_list(row.get("evidence_refs")):
        if not isinstance(item, dict):
            continue
        for key in ("url", "href", "id"):
            cand = str(item.get(key) or "").strip()
            if cand.startswith(("http://", "https://")):
                return cand
    hint = str(row.get("query_hint") or "").strip()
    if hint:
        m = _URL_IN_TEXT_RE.search(hint)
        if m:
            return m.group(0)
    note_plain = _safe_open(sealer, row.get("note_sealed") or row.get("note"))
    if note_plain:
        m = _URL_IN_TEXT_RE.search(note_plain)
        if m:
            return m.group(0)
    return ""


def _fmt_num(val: float | Decimal) -> str:
    d = Decimal(str(val)).quantize(Decimal("0.01"))
    if d == d.to_integral_value():
        return str(int(d))
    return f"{d.normalize():f}"


def _clean_plain_title(raw_title: str, max_len: int = 24) -> str:
    s = str(raw_title or "").strip()
    s = re.sub(r"#\s*\d+", "", s)
    s = re.sub(r"\b[A-Za-z][A-Za-z0-9]*_[A-Za-z0-9_]+\b", "", s)
    s = re.sub(r"`+", "", s)
    s = re.sub(r"\s{2,}", " ", s).strip(" ·—-；;，,《》")
    if not s:
        s = "心愿好物"
    return s[:max_len]


def _merge_radar_evidence_refs(
    existing_refs: Any,
    *,
    wish_id: int,
    url: str,
    current_price: float,
    currency: str,
) -> list[dict[str, Any]]:
    kept: list[dict[str, Any]] = []
    for item in _json_list(existing_refs):
        if not isinstance(item, dict):
            continue
        if str(item.get("kind") or "") == "radar":
            continue
        kept.append(dict(item))
    radar_ref = {
        "kind": "radar",
        "id": str(wish_id),
        "label": "好价线索",
        "url": url[:500],
        "current_price": round(float(current_price), 2),
        "currency": currency,
    }
    return [radar_ref, *kept][:8]


# 一次检查的可能结果。失败类的几种也记下尝试时间，这样打不开的链接不会永远占着巡检队头。
CHECK_HIT = "hit"                          # 现价不高于心理价
CHECK_ABOVE_TARGET = "above_target"        # 看到了价格，但高于心理价
CHECK_NO_PRICE = "no_price"                # 页面打开了，但里面找不到价格
CHECK_CURRENCY_MISMATCH = "currency_mismatch"
CHECK_GATED = "gated"                      # 反爬 / 人机验证 / 限流 / 5xx：不重试、不绕过
CHECK_ERROR = "error"                      # 网络错误或其它 HTTP 报错
CHECK_SSRF_BLOCKED = "ssrf_blocked"        # 链接不是公开外网地址，拦下

# 上次是这些结果的归「失败重试」一类；其余（从没查过，或上次正常看到了页面）归「正常公开」一类。
RETRY_STATUSES = frozenset({CHECK_GATED, CHECK_ERROR, CHECK_SSRF_BLOCKED})


def _record_check(
    conn: asyncpg.Connection,
    wish_id: int,
    status: str,
    *,
    price: Decimal | None = None,
    currency: str | None = None,
) -> Any:
    """把这一次真实的检查结果写下来。

    不管结果如何都推进「上次检查时间」。打不开的链接也一样：这样它这一拍查过之后就排到队尾，
    下一拍先轮到排在后面、还没查过的链接，而不是被同一条永远打不开的链接一直挡着。
    观察到的价格只在真的看到时才写，看不到就保留上一次的，这样能看出价格是不是在靠近心理价。
    """
    return conn.execute(
        """UPDATE wishes
           SET last_checked_at = now(),
               last_attempt_at = now(),
               last_check_status = $2,
               last_observed_price = COALESCE($3, last_observed_price),
               last_observed_currency = COALESCE($4, last_observed_currency)
           WHERE id = $1""",
        wish_id, status, price, currency,
    )


def _plan_budget(n_healthy: int, n_retry: int, budget: int) -> tuple[int, int]:
    """这一拍的名额怎么分给两类心愿：返回（正常公开类的名额，失败重试类的名额）。

    每类有一份保底（总预算的一半），某一类的心愿少于保底时，用不掉的名额借给另一类。
    - 已知打不开的 10 条和没查过的 5 条、预算 10：各 5 条，没查过的不会被一直堵在后面；
    - 5 条刚恢复的店铺、预算 5、没有别的可查：5 条全部重查，不浪费在用不上的保底上。
    预算只有一个名额时给正常公开的那一类：名额紧张时先查更有可能看到价格的。

    这里的分类依据是「上一次检查的结果」。一条链接从没查过时算正常公开类——所以打不开的链接
    要等查过一次、被记下来之后才会受限；在那之前系统无从知道它打不开（见 `check_due_wishes`）。
    """
    if budget <= 0:
        return 0, 0
    # 正常公开类拿向上取半，失败重试类拿向下取半：budget=1 或奇数预算时余数优先给更有可能看到价格的公开链接；
    # 一侧用不完的名额再按「优先公开、再补重试」借给另一侧。
    healthy_floor = (budget + 1) // 2
    retry_floor = budget // 2
    healthy_take = min(n_healthy, healthy_floor)
    retry_take = min(n_retry, retry_floor)
    rem = budget - healthy_take - retry_take
    if rem > 0:
        extra_healthy = min(n_healthy - healthy_take, rem)
        healthy_take += extra_healthy
        rem -= extra_healthy
    if rem > 0:
        retry_take += min(n_retry - retry_take, rem)
    return healthy_take, retry_take


def _split_budget(rows: list[asyncpg.Record], sealer: Sealer | None, budget: int) -> list[asyncpg.Record]:
    """挑出这一拍要检查的心愿，两类按「最久没检查的在前」各排各的。

    `rows` 已经按最久没检查排在前面。上次失败或被门禁挡住的归失败重试类，其余归正常公开类；
    没有公开链接可查的心愿不算在内。两类的名额由 `_plan_budget` 分配，一侧用不完的借给另一侧。
    """
    healthy = [r for r in rows if extract_wish_url(r, sealer) and r.get("last_check_status") not in RETRY_STATUSES]
    retry = [r for r in rows if extract_wish_url(r, sealer) and r.get("last_check_status") in RETRY_STATUSES]
    n_healthy, n_retry = _plan_budget(len(healthy), len(retry), budget)
    return [*healthy[:n_healthy], *retry[:n_retry]]


async def check_due_wishes(
    conn: asyncpg.Connection,
    env: Any,
    *,
    limit: int = 10,
    fetcher: Any = None,
) -> dict[str, Any]:
    """巡检 `status = 'watching'` 且有公开 `url` 与 `target_price` 的心愿。

    每一拍的预算分给两类：「上次能打开的链接」和「上次失败 / 被门禁挡住的链接」各有一份最小保底，
    一侧用不完的名额借给另一侧。已知打不开的链接最多占一半名额，后面的好价不会被它一直堵着；
    打不开的店恢复时，它占的是重试那一半名额，不和别人抢，所以恢复的那一拍就有机会被重查。
    从没查过的链接按「上次能打开」对待，所以一条打不开的链接要查过一次、被记下来之后才开始受限。
    每一次尝试都如实写下检查时间和结果（高于心理价、缺价格、门禁、报错、被拦下都算）；
    看到的价格即使高于心理价也留着，供以后看走势。

    当提取到有效 `price <= target_price` 时，在单事务内原子更新心愿为 `status = 'hit'`
    并幂等写入一条自然中文 `butler_items` 提醒卡；其余情况静默，不打扰、不下单、不绕过验证。
    """
    sealer: Sealer = env.sealer if hasattr(env, "sealer") else env
    today_d: date = getattr(env, "today", None) or clock.today()
    max_checks = max(1, min(int(limit or 10), 50))

    rows = await conn.fetch(
        """SELECT * FROM wishes
           WHERE status = 'watching' AND target_price IS NOT NULL
           ORDER BY last_checked_at ASC NULLS FIRST, id ASC"""
    )

    stats: dict[str, Any] = {
        "checked": 0,
        "hit": 0,
        "above_target": 0,
        "skipped_gated": 0,
        "skipped_ssrf": 0,
        "skipped_no_url": 0,
        "skipped_no_price": 0,
        "skipped_currency_mismatch": 0,
        "errors": 0,
        "hits": [],
    }
    stats["skipped_no_url"] = sum(1 for r in rows if not extract_wish_url(r, sealer))

    for row in _split_budget(rows, sealer, max_checks):
        url = extract_wish_url(row, sealer)

        wish_id = int(row["id"])
        target_dec = Decimal(str(row["target_price"]))
        wish_currency = str(row["currency"] or "JPY").strip().upper() or "JPY"

        try:
            status_code, html, headers = await _invoke_fetcher(url, fetcher)
        except SSRFBlockedError as exc:
            log.info("wish radar blocked non-public url for wish %s: %s", wish_id, exc)
            stats["skipped_ssrf"] += 1
            await _record_check(conn, wish_id, CHECK_SSRF_BLOCKED)
            continue
        except GatedResponseError:
            stats["skipped_gated"] += 1
            await _record_check(conn, wish_id, CHECK_GATED)
            continue
        except (httpx.HTTPError, TimeoutError, OSError) as exc:
            log.info("wish radar network error for wish %s: %s", wish_id, type(exc).__name__)
            stats["errors"] += 1
            await _record_check(conn, wish_id, CHECK_ERROR)
            continue

        if is_gated_response(status_code, html, headers):
            stats["skipped_gated"] += 1
            await _record_check(conn, wish_id, CHECK_GATED)
            continue
        if status_code < 200 or status_code >= 400:
            stats["errors"] += 1
            await _record_check(conn, wish_id, CHECK_ERROR)
            continue

        stats["checked"] += 1
        price, detected_currency = extract_public_price(html)
        if price is None:
            stats["skipped_no_price"] += 1
            await _record_check(conn, wish_id, CHECK_NO_PRICE)
            continue

        observed = Decimal(str(price))
        if detected_currency and detected_currency.upper() != wish_currency:
            # 币种对不上就不能拿来比心理价，但看到的价格是真的，照记（连同它自己的币种）
            stats["skipped_currency_mismatch"] += 1
            await _record_check(conn, wish_id, CHECK_CURRENCY_MISMATCH, price=observed, currency=detected_currency.upper())
            continue

        if observed > target_dec:
            # 高于心理价：不提醒。价格留档，以后能看出是不是在靠近
            stats["above_target"] += 1
            await _record_check(conn, wish_id, CHECK_ABOVE_TARGET, price=observed, currency=wish_currency)
            continue

        price_dec = observed

        price_str = _fmt_num(price_dec)
        target_str = _fmt_num(target_dec)
        clean_full_title = _clean_plain_title(row["title"], max_len=28)
        clean_short_title = _clean_plain_title(row["title"], max_len=14)
        card_title = f"心愿好价到了：《{clean_short_title}》"
        card_why = f"心愿好价到了：《{clean_full_title}》现价 {price_str} {wish_currency}，已低于心理价 {target_str} {wish_currency}"
        hit_summary = f"现价 {price_str} {wish_currency}，已低于心理价 {target_str} {wish_currency}"
        card_key = f"wish_radar:hit:{row['slug']}"

        async with conn.transaction():
            locked = await conn.fetchrow("SELECT * FROM wishes WHERE id = $1 FOR UPDATE", wish_id)
            if locked is None or locked["status"] != "watching":
                continue
            merged_refs = _merge_radar_evidence_refs(
                locked["evidence_refs"],
                wish_id=wish_id,
                url=url,
                current_price=float(price_dec),
                currency=wish_currency,
            )
            await conn.execute(
                """UPDATE wishes
                   SET status = 'hit',
                       hit_summary = $2,
                       evidence_refs = $3::jsonb,
                       last_checked_at = now(),
                       last_attempt_at = now(),
                       last_check_status = $4,
                       last_observed_price = $5,
                       last_observed_currency = $6,
                       hit_at = COALESCE(hit_at, now()),
                       updated_at = now()
                   WHERE id = $1""",
                wish_id,
                hit_summary[:200],
                merged_refs,
                CHECK_HIT,
                price_dec,
                wish_currency,
            )
            existing_card_id = await conn.fetchval(
                """SELECT id FROM butler_items
                   WHERE key = $1 AND status IN ('open', 'later')
                   ORDER BY id DESC LIMIT 1""",
                card_key,
            )
            if existing_card_id is None:
                item_id = await butler_items.create(
                    conn,
                    sealer,
                    run_id=None,
                    key=card_key,
                    mode="suggested",
                    kind="提醒",
                    title=card_title,
                    why=card_why,
                    action={"type": "none"},
                    undo={},
                    status="open",
                    did="刚巡检了心愿单公开商品页现价",
                    evidence=[
                        {"label": "比价详情", "text": f"现价 {price_str} {wish_currency}，心理价 {target_str} {wish_currency}"},
                        {"label": "商品链接", "text": url[:380]},
                    ],
                    choices=[
                        {"label": "去看看", "does": "accept"},
                        {"label": "以后再说", "does": "later"},
                    ],
                    recommend=1,
                )
            else:
                item_id = int(existing_card_id)

        stats["hit"] += 1
        stats["hits"].append({
            "wish_id": wish_id,
            "slug": row["slug"],
            "title": row["title"],
            "current_price": float(price_dec),
            "target_price": float(target_dec),
            "currency": wish_currency,
            "url": url,
            "item_id": item_id,
        })

    return stats


domain_registry.register_web_guard(
    validate_public_url_fn=validate_public_url,
    is_gated_response_fn=is_gated_response,
    blocked_error_cls=SSRFBlockedError,
    max_redirect_hops=MAX_REDIRECT_HOPS,
)
