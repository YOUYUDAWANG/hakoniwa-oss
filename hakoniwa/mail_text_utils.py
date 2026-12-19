"""邮件相关纯文本叶子工具（Step 5.5 PR 3 抽离，零 DB、零 mail* 导入）。

供 `private_ai`、`attention`、`mail` 等模块安全复用，避免核心层因长链接脱敏或单号提取反向依赖 `mail.py`。
"""

from __future__ import annotations

import re

from . import jimoty

LONG_LINK_RE = re.compile(r"https?://\S{60,}")
_MERCARI_SHOPS_ORDER_RE = re.compile(r"(?<![A-Za-z0-9_])(order_[A-Za-z0-9]{10,40})(?![A-Za-z0-9_])", re.I)
_MERCARI_ID = re.compile(r"(?<![A-Za-z0-9])m\d{10,12}(?!\d)", re.I)
_YAHOO_ID = re.compile(r"(?<![A-Za-z0-9])z\d{8,12}(?!\d)", re.I)
_ORDER_NO = re.compile(
    r"(?:注文番号|オーダー番号|订单(?:号|编号)?|訂單(?:號|編號)?|取引番号|Order\s*(?:Number|No\.?|ID|#)?)"
    r"[:：\s#]*(?=[A-Z0-9-]*\d)([A-Z0-9-]{6,32})",
    re.I,
)


def redact_links(text: str) -> str:
    """给模型读的那份：60 字符以上的长链接换成 [链接]（长链接里常带追踪参数和登录令牌，不能发给模型厂商）。"""
    return LONG_LINK_RE.sub("[链接]", text or "")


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


def extract_order_ref(subject: str, summary: str = "", body: str = "", *, domain: str = "", sender: str = "") -> str:
    """从标题、摘要或正文里抽出煤炉商品号、煤炉 Shops order_ 订单号、雅虎闲置商品号、ジモティー帖子键或写明的订单号。没有就返回空串。"""
    blob = f"{subject or ''}\n{summary or ''}\n{body or ''}"
    found = _MERCARI_ID.search(blob) or _YAHOO_ID.search(blob)
    if found:
        return found.group(0)
    shops_refs = extract_mercari_shops_order_refs(blob)
    if shops_refs:
        return shops_refs[0]
    jmty_parsed = jimoty.parse_jimoty_mail(subject or "", body or "", domain=domain, sender=sender)
    if jmty_parsed:
        return jmty_parsed["post_ref"]
    return (m := _ORDER_NO.search(blob)) and m.group(1) or ""
