"""邮件安全 HTML/CSS 白名单净化、本地 6 维反钓鱼验真、保真翻译分段与 RFC5545 日程解析。

层级约束：零第三方依赖、零 DB/HTTP 依赖的纯标准库叶子模块，可被 mail / mailbox / mail_threads 安全复用。
工程不变量来源：docs/oss-absorption/2026-12-05-omnimail-mail-client-invariants.md（OM-1 / OM-2 / OM-4）。
"""

from __future__ import annotations

import html
import re
from datetime import datetime, timezone
from html.parser import HTMLParser
from typing import Any
from urllib.parse import urlparse

from . import ics_recurrence

MAX_SAFE_HTML = 180_000
MAX_STYLE_BYTES = 32_000

_SAFE_TAGS = frozenset(
    "p div span br hr a b strong i em u s strike del ins small big sub sup ul ol li dl dt dd "
    "table thead tbody tfoot tr td th caption colgroup col "
    "h1 h2 h3 h4 h5 h6 blockquote pre code center font section article header footer nav main figure figcaption mark".split()
)
_VOID_TAGS = frozenset({"br", "hr", "img", "col"})
_DROP_TAGS = frozenset(
    "script head title iframe object embed svg form input select textarea button audio video canvas "
    "applet frameset frame link meta base noscript template math".split()
)

_SAFE_GLOBAL_ATTRS = frozenset({"align", "valign", "dir"})
_SAFE_DIM_ATTRS = frozenset({"width", "height", "cellpadding", "cellspacing", "border"})
_SAFE_TABLE_ATTRS = frozenset({"colspan", "rowspan", "scope", "headers"})
_SAFE_COLOR_RE = re.compile(r"^(?:#[0-9a-fA-F]{3,8}|[a-zA-Z]{3,24}|rgba?\([0-9.,%\s]+\)|hsla?\([0-9.,%\s]+\))$")
_SAFE_DIM_RE = re.compile(r"^[0-9]{1,4}(?:\.[0-9]{1,2})?(?:px|%|em|rem)?$", re.I)
_SAFE_IDENT_RE = re.compile(r"^[A-Za-z0-9_\-\s]{1,120}$")
_SAFE_RASTER_DATA_IMG_RE = re.compile(r"^data:image/(png|jpeg|jpg|gif|webp);base64,[A-Za-z0-9+/=\r\n\s]+$", re.I)

_MSO_REVEALED_OPEN_RE = re.compile(r"<!--\[if\s+!mso[^\]]*\]>(?:<!-->)?", re.I)
_MSO_REVEALED_CLOSE_RE = re.compile(r"(?:<!--)?<!\[endif\]-->", re.I)
_MSO_HIDDEN_COMMENT_RE = re.compile(r"<!--\[if\s+(?!\s*!mso\b)[^\]]*\]>[\s\S]*?<!\[endif\]-->", re.I)
_HTML_COMMENT_RE = re.compile(r"<!--[\s\S]*?-->")
_CSS_COMMENT_RE = re.compile(r"/\*[\s\S]*?\*/")
_CSS_HEX_ESC_RE = re.compile(r"\\([0-9a-fA-F]{1,6})[ \t\r\n\f]?")
_CSS_CHAR_ESC_RE = re.compile(r"\\([^\r\n\f0-9a-fA-F])")
_CSS_DANGEROUS_VAL_RE = re.compile(r"(?:expression\s*\(|javascript\s*:|vbscript\s*:|behavior\s*:|-moz-binding|@import)", re.I)
_CSS_REMOTE_FUNC_RE = re.compile(r"(?:url|src|image|image-set)\s*\(", re.I)
_CSS_FIXED_RE = re.compile(r"\bfixed\b", re.I)
_CSS_PREFERS_SCHEME_RE = re.compile(r"^\(\s*prefers-color-scheme\s*:\s*(dark|light)\s*\)$", re.I)


def _unescape_css(raw: str) -> str:
    """剥离 CSS 注释并按 CSS Syntax Level 3 解码转义序列，堵死 \\75 rl() / \\70 refers-color-scheme 绕过。"""
    s = _CSS_COMMENT_RE.sub("", raw or "")
    def _hex_sub(m: re.Match[str]) -> str:
        cp = int(m.group(1), 16)
        if cp == 0 or cp > 0x10FFFF or (0xD800 <= cp <= 0xDFFF):
            return "\ufffd"
        return chr(cp)
    s = _CSS_HEX_ESC_RE.sub(_hex_sub, s)
    s = _CSS_CHAR_ESC_RE.sub(r"\1", s)
    return s

_SAFE_CSS_PROPS = frozenset({
    "color", "background", "background-color", "font", "font-family", "font-size", "font-weight",
    "font-style", "line-height", "letter-spacing", "text-align", "text-decoration", "text-transform",
    "vertical-align", "white-space", "word-break", "word-wrap", "overflow-wrap",
    "margin", "margin-top", "margin-right", "margin-bottom", "margin-left",
    "padding", "padding-top", "padding-right", "padding-bottom", "padding-left",
    "border", "border-top", "border-right", "border-bottom", "border-left",
    "border-color", "border-width", "border-style", "border-radius", "border-collapse", "border-spacing",
    "width", "min-width", "max-width", "height", "min-height", "max-height",
    "display", "visibility", "opacity", "box-sizing", "list-style", "list-style-type",
    "table-layout", "position", "float", "clear", "overflow", "overflow-x", "overflow-y",
    "gap", "row-gap", "column-gap", "align-items", "justify-content", "flex-direction", "flex-wrap", "flex",
    "box-shadow", "text-indent", "aspect-ratio", "object-fit",
})

_DANGEROUS_CSS_SELS = re.compile(r"(?:^|[\s,>+~])(?:html|body|:root)(?=$|[\s,>+~.#:\[])", re.I)


def _split_css_decls(raw: str) -> list[str]:
    out: list[str] = []
    in_quote = ""
    depth = 0
    start = 0
    for i, ch in enumerate(raw):
        if in_quote:
            if ch == in_quote:
                in_quote = ""
            continue
        if ch in ("'", '"'):
            in_quote = ch
        elif ch == "(":
            depth += 1
        elif ch == ")" and depth > 0:
            depth -= 1
        elif ch == ";" and depth == 0:
            out.append(raw[start:i])
            start = i + 1
    out.append(raw[start:])
    return out


def sanitize_inline_style(raw: str) -> tuple[str, bool]:
    """白名单净化内联 style；先解码 CSS 转义再剔除外链 url/src/image/image-set 并回报是否发现远程背景图。"""
    if not raw or not raw.strip():
        return "", False
    cleaned = _unescape_css(raw)
    has_remote = False
    kept: list[str] = []
    for decl in _split_css_decls(cleaned):
        if ":" not in decl:
            continue
        prop, val = decl.split(":", 1)
        prop = _unescape_css(prop).strip().lower()
        val = _unescape_css(val).strip()
        if not prop or not val or prop not in _SAFE_CSS_PROPS:
            continue
        if "<" in val or ">" in val:
            continue
        if _CSS_DANGEROUS_VAL_RE.search(val):
            continue
        if _CSS_REMOTE_FUNC_RE.search(val):
            # 拦截一切外链 CSS 背景图/image-set 防像素追踪（含转义形式）
            if re.search(r"https?://|//|[\"'][^\"']+\.[a-z]{2,}", val, re.I):
                has_remote = True
            # 整条包含 url()/src()/image()/image-set() 的背景声明直接丢弃，防残余语法
            continue
        if prop == "position":
            val = _CSS_FIXED_RE.sub("static", val)
            if val.lower().split()[0] not in ("static", "relative"):
                continue
        kept.append(f"{prop}: {val}")
    return "; ".join(kept), has_remote


def _scope_selectors(sel_text: str, scopes: list[str]) -> str:
    parts = [p.strip() for p in sel_text.split(",") if p.strip()]
    out: list[str] = []
    for p in parts:
        if any(bad in p for bad in ("<", ">", "{", "}", "@", "javascript:", "expression(")):
            continue
        # 把 body / html 映射到宿主容器自身
        if re.fullmatch(r"(?:html|body|:root)", p, re.I):
            out.extend(scopes)
            continue
        norm = _DANGEROUS_CSS_SELS.sub("", p).strip()
        if not norm:
            continue
        for sc in scopes:
            out.append(f"{sc} {norm}")
    return ", ".join(out)


def _rewrite_media_head(head: str) -> tuple[str | None, list[str]]:
    """把 @media (prefers-color-scheme: dark|light) 重写为显式主题容器作用域（OM-1）。"""
    mq = _unescape_css(head)[len("@media"):].strip()
    if any(bad in mq for bad in ("<", ">", "{", "}", ";")) or _CSS_DANGEROUS_VAL_RE.search(mq) or _CSS_REMOTE_FUNC_RE.search(mq):
        return None, []
    low = mq.lower()
    if "prefers-color-scheme" not in low:
        return (f"@media {mq}" if mq else None), [".hk-mail-doc"]
    clauses = [c.strip() for c in re.split(r"\band\b", mq, flags=re.I) if c.strip()]
    scheme = ""
    kept: list[str] = []
    for c in clauses:
        m = _CSS_PREFERS_SCHEME_RE.match(c)
        if m:
            scheme = m.group(1).lower()
        elif c.lower() not in ("screen", "all", "only screen", "only all"):
            kept.append(c)
    if scheme == "dark":
        scopes = ['.hk-mail-doc[data-mail-theme="dark"]']
    elif scheme == "light":
        scopes = ['.hk-mail-doc[data-mail-theme="paper"]']
    else:
        return None, []
    return (f"@media {' and '.join(kept)}" if kept else ""), scopes


def _parse_css_blocks(css: str) -> list[tuple[str, str]]:
    """朴素平衡花括号解析器，安全切分顶层 CSS 规则与 @media 块。"""
    blocks: list[tuple[str, str]] = []
    i, n = 0, len(css)
    while i < n:
        while i < n and css[i] in " \t\r\n;":
            i += 1
        if i >= n:
            break
        start = i
        in_q = ""
        while i < n:
            ch = css[i]
            if in_q:
                if ch == in_q:
                    in_q = ""
            elif ch in ("'", '"'):
                in_q = ch
            elif ch == "{":
                break
            elif ch == ";":
                # 顶层无花括号语句（如 @import / @charset），直接丢弃并继续扫描后续规则
                i += 1
                while i < n and css[i] in " \t\r\n;":
                    i += 1
                start = i
                continue
            i += 1
        if i >= n or css[i] != "{":
            break
        head = css[start:i].strip()
        i += 1
        body_start = i
        depth = 1
        in_q = ""
        while i < n and depth > 0:
            ch = css[i]
            if in_q:
                if ch == in_q:
                    in_q = ""
            elif ch in ("'", '"'):
                in_q = ch
            elif ch == "{":
                depth += 1
            elif ch == "}":
                depth -= 1
                if depth == 0:
                    break
            i += 1
        body = css[body_start:i]
        if i < n and css[i] == "}":
            i += 1
        if head:
            blocks.append((head, body))
    return blocks


def sanitize_mail_css(raw_css: str, *, scopes: list[str] | None = None) -> tuple[str, bool]:
    """规则级净化邮件 <style> 块并做主题作用域重写。"""
    if not raw_css or not raw_css.strip():
        return "", False
    css = _unescape_css(raw_css[:MAX_STYLE_BYTES])
    eff_scopes = scopes or [".hk-mail-doc"]
    out: list[str] = []
    has_remote = False
    for head, body in _parse_css_blocks(css):
        low_head = head.lower()
        if low_head.startswith("@"):
            if low_head.startswith("@media"):
                media_hdr, sub_scopes = _rewrite_media_head(head)
                if not sub_scopes or media_hdr is None:
                    continue
                inner, rem = sanitize_mail_css(body, scopes=sub_scopes)
                has_remote = has_remote or rem
                if inner:
                    out.append(f"{media_hdr} {{\n{inner}\n}}" if media_hdr else inner)
            continue
        scoped = _scope_selectors(head, eff_scopes)
        if not scoped:
            continue
        clean_decls, rem = sanitize_inline_style(body)
        has_remote = has_remote or rem
        if clean_decls:
            out.append(f"{scoped} {{ {clean_decls}; }}")
    joined = "\n".join(out)
    # 最终出口不变量：<style> 内部绝不能出现裸 < 或 >，堵死任何 </style> 闭合逃逸
    if "<" in joined or ">" in joined:
        joined = joined.replace("<", "").replace(">", "")
    return joined, has_remote


def _clean_href(raw: str) -> str:
    s = (raw or "").strip().replace("\r", "").replace("\n", "").replace("\t", "")
    if not s or len(s) > 4000:
        return ""
    low = s.lower()
    if low.startswith(("http://", "https://", "mailto:")):
        return s
    return ""


class _MailSanitizer(HTMLParser):
    """白名单 HTML + CSS 净化器（OM-1）：保留安全排版、过滤脚本/表单/追踪像素。"""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.out: list[str] = []
        self.dropping: list[str] = []
        self.in_style: bool = False
        self.style_buf: list[str] = []
        self.has_remote_images: bool = False

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        t = tag.lower()
        if t == "style":
            # 大多数 HTML 邮件的 <style> 写在 <head> 里；仅当不在其他丢弃标签（如 script/svg/template）内时保留并净化
            if not any(d != "head" for d in self.dropping):
                self.in_style = True
                self.style_buf = []
            return
        if t in _DROP_TAGS:
            if t not in ("link", "meta", "base", "input"):
                self.dropping.append(t)
            return
        if self.dropping or self.in_style:
            return
        ad = {k.lower(): (v if v is not None else "") for k, v in attrs if k}
        if t == "img":
            self._emit_img(ad)
            return
        if t not in _SAFE_TAGS:
            return
        parts: list[str] = []
        if t == "a":
            href = _clean_href(ad.get("href", ""))
            if href:
                parts.append(f'href="{html.escape(href, quote=True)}"')
                parts.append('target="_blank"')
                parts.append('rel="noopener noreferrer nofollow"')
        for k, v in ad.items():
            if k in ("href", "src") or k.startswith("on"):
                continue
            val = v.strip()
            if not val:
                continue
            if k == "style":
                clean_s, rem = sanitize_inline_style(val)
                if rem:
                    self.has_remote_images = True
                if clean_s:
                    parts.append(f'style="{html.escape(clean_s, quote=True)}"')
            elif k in ("class", "id") and _SAFE_IDENT_RE.match(val):
                parts.append(f'{k}="{html.escape(val, quote=True)}"')
            elif k in _SAFE_GLOBAL_ATTRS and val.lower() in ("left", "right", "center", "justify", "top", "middle", "bottom", "ltr", "rtl", "auto"):
                parts.append(f'{k}="{html.escape(val.lower(), quote=True)}"')
            elif k in _SAFE_DIM_ATTRS and _SAFE_DIM_RE.match(val):
                parts.append(f'{k}="{html.escape(val, quote=True)}"')
            elif k == "bgcolor" and _SAFE_COLOR_RE.match(val):
                parts.append(f'bgcolor="{html.escape(val, quote=True)}"')
            elif k == "background":
                if re.search(r"https?://|//", val, re.I):
                    self.has_remote_images = True
            elif k in _SAFE_TABLE_ATTRS and t in ("td", "th"):
                if k in ("colspan", "rowspan") and val.isdigit() and len(val) <= 3:
                    parts.append(f'{k}="{val}"')
                elif k in ("scope", "headers") and _SAFE_IDENT_RE.match(val):
                    parts.append(f'{k}="{html.escape(val, quote=True)}"')
            elif k == "start" and t == "ol" and val.isdigit() and len(val) <= 4:
                parts.append(f'start="{val}"')
            elif k == "color" and t == "font" and _SAFE_COLOR_RE.match(val):
                parts.append(f'color="{html.escape(val, quote=True)}"')
            elif k == "size" and t == "font" and re.fullmatch(r"[+-]?[1-7]", val):
                parts.append(f'size="{val}"')
        attr_str = (" " + " ".join(parts)) if parts else ""
        self.out.append(f"<{t}{attr_str}>")

    def _emit_img(self, ad: dict[str, str]) -> None:
        src = (ad.get("src") or "").strip().strip('"').strip("'")
        alt = (ad.get("alt") or "").strip()[:120]
        extra_parts: list[str] = [f'alt="{html.escape(alt, quote=True)}"']
        for dim in ("width", "height"):
            dv = (ad.get(dim) or "").strip()
            if dv and _SAFE_DIM_RE.match(dv):
                extra_parts.append(f'{dim}="{html.escape(dv, quote=True)}"')
        if ad.get("style"):
            clean_s, rem = sanitize_inline_style(ad["style"])
            if rem:
                self.has_remote_images = True
            if clean_s:
                extra_parts.append(f'style="{html.escape(clean_s, quote=True)}"')
        extra = " " + " ".join(extra_parts)
        low = src.lower()
        if low.startswith("cid:"):
            cid_val = re.sub(r"[^a-zA-Z0-9_.@+-]", "", src[4:].strip("<>"))[:160]
            if cid_val:
                self.out.append(f'<img src="cid:{html.escape(cid_val, quote=True)}"{extra}>')
                return
        elif low.startswith("https://") and len(src) <= 2000:
            self.has_remote_images = True
            self.out.append(f'<img data-remote-src="{html.escape(src, quote=True)}"{extra}>')
            return
        elif low.startswith("data:image/") and len(src) <= 512_000 and _SAFE_RASTER_DATA_IMG_RE.match(src):
            self.out.append(f'<img src="{html.escape(src, quote=True)}"{extra}>')
            return
        if alt:
            self.out.append(html.escape(f"[图：{alt[:80]}]"))

    def handle_endtag(self, tag: str) -> None:
        t = tag.lower()
        if t == "style" and self.in_style:
            self.in_style = False
            clean_css, rem = sanitize_mail_css("".join(self.style_buf))
            if rem:
                self.has_remote_images = True
            if clean_css:
                self.out.append(f"<style>{clean_css}</style>")
            self.style_buf = []
            return
        if t in _DROP_TAGS:
            if t in self.dropping:
                while self.dropping and self.dropping.pop() != t:
                    pass
            return
        if self.dropping or self.in_style or t not in _SAFE_TAGS or t in _VOID_TAGS:
            return
        self.out.append(f"</{t}>")

    def handle_data(self, data: str) -> None:
        if self.in_style:
            self.style_buf.append(data)
        elif not self.dropping:
            self.out.append(html.escape(data))


def sanitize_mail_html_info(src: str) -> tuple[str, bool]:
    """返回 (白名单净化且保留安全排版的 HTML, 是否含待按需加载的远程图)。"""
    raw = src or ""
    # Outlook downlevel-hidden (if mso / if gte mso) 整段删除；downlevel-revealed (if !mso) 只剥注释标记、保留正文
    raw = _MSO_HIDDEN_COMMENT_RE.sub("", raw)
    raw = _MSO_REVEALED_OPEN_RE.sub("", raw)
    raw = _MSO_REVEALED_CLOSE_RE.sub("", raw)
    raw = _HTML_COMMENT_RE.sub("", raw)
    p = _MailSanitizer()
    try:
        p.feed(raw)
        p.close()
    except Exception:
        plain = re.sub(r"<[^>]+>", " ", raw)
        return html.escape(re.sub(r"\s+", " ", plain).strip())[:MAX_SAFE_HTML], False
    out = "".join(p.out)
    if len(out) > MAX_SAFE_HTML:
        out = out[:MAX_SAFE_HTML]
        out = out[:out.rfind(">") + 1] if ">" in out else ""
    return out, p.has_remote_images


def sanitize_mail_html(src: str) -> str:
    return sanitize_mail_html_info(src)[0]


# ---------- OM-2：纯本地 6 维反钓鱼与 DMARC 对齐验真 ----------

_RE_AUTH_MECH = re.compile(r"\b(spf|dkim|dmarc)\s*=\s*(pass|fail|softfail|neutral|none|temperror|permerror)\b", re.I)
_RE_ANGLE_ADDR = re.compile(r"<\s*([^<>@\s]+@[^<>@\s]+)\s*>")
_RE_VALID_DOMAIN = re.compile(r"^[a-z0-9](?:[a-z0-9-]*[a-z0-9])?(?:\.[a-z0-9](?:[a-z0-9-]*[a-z0-9])?)+$")
_RE_EMAIL_IN_TEXT = re.compile(r"[A-Za-z0-9._%+-]+@([A-Za-z0-9.-]+\.[A-Za-z]{2,})")
_RE_ANCHOR_PAIR = re.compile(r'<a\b[^>]*\bhref\s*=\s*["\']([^"\']+)["\'][^>]*>(.*?)</a>', re.I | re.S)
_RE_STRIP_TAG = re.compile(r"<[^>]+>", re.S)
_DANGER_EXTS = frozenset({"exe", "scr", "bat", "cmd", "vbs", "js", "iso", "lnk", "com", "msi", "ps1", "hta"})


_RE_VISIBLE_HOST = re.compile(
    r"^(?:https?://)?([a-z0-9](?:[a-z0-9-]*[a-z0-9])?(?:\.[a-z0-9](?:[a-z0-9-]*[a-z0-9])?)+)(?:[/?#].*)?$",
    re.I,
)
_RE_URL_HOST_SCAN = re.compile(r"https?://([a-z0-9.-]+)", re.I)
_MULTI_PART_TLDS = frozenset({
    "co.jp", "ne.jp", "or.jp", "ac.jp", "go.jp", "gr.jp", "ed.jp", "lg.jp",
    "co.uk", "org.uk", "ac.uk", "gov.uk", "me.uk",
    "com.cn", "net.cn", "org.cn", "gov.cn", "edu.cn",
    "com.au", "net.au", "org.au", "edu.au", "gov.au",
    "com.tw", "org.tw", "edu.tw", "gov.tw", "com.hk", "org.hk",
    "co.kr", "or.kr", "co.nz", "com.sg", "com.br", "co.in",
})


def parse_auth_results(raw_headers: str) -> tuple[str, str, str]:
    """零外网解析邮件认证头中的 SPF / DKIM / DMARC 状态。

    防伪造原则：只采信最上方（收信方最后写入）的认证头；排在后面的 Authentication-Results
    绝不能给上方缺失或失败的机制洗白为 pass。
    """
    unfolded = re.sub(r"\r?\n[ \t]+", " ", raw_headers or "")
    first_ar: tuple[int, str] | None = None
    first_arc: tuple[int, str] | None = None
    first_rspf: tuple[int, str] | None = None

    for idx, line in enumerate(unfolded.splitlines()):
        low = line.strip().lower()
        if low.startswith("authentication-results:") and first_ar is None:
            first_ar = (idx, low)
        elif low.startswith("arc-authentication-results:") and first_arc is None:
            first_arc = (idx, low)
        elif low.startswith("received-spf:") and first_rspf is None:
            rest = low[len("received-spf:"):].strip()
            for st in ("pass", "softfail", "fail", "neutral", "none", "temperror", "permerror"):
                if rest.startswith(st):
                    first_rspf = (idx, st)
                    break

    spf = dkim = dmarc = "unknown"
    # 谁最靠上（最外层收信服务器写入）谁作为主认证头，兼容 Gmail「ARC 在顶 → Received-SPF → AR」头序
    cands = [x for x in (first_ar, first_arc) if x is not None]
    primary = min(cands, key=lambda x: x[0]) if cands else None

    if primary is not None:
        p_spf = p_dkim = p_dmarc = "unknown"
        for mech, status in _RE_AUTH_MECH.findall(primary[1]):
            if mech == "spf" and p_spf == "unknown":
                p_spf = status
            elif mech == "dkim" and p_dkim == "unknown":
                p_dkim = status
            elif mech == "dmarc" and p_dmarc == "unknown":
                p_dmarc = status
        # 若更靠上的 Received-SPF 报 fail/softfail，仅当下方主认证头携带与之完全一致的 spf 结果
        # （同一跳收信方配套头）才采信其 dkim/dmarc；否则视为发件人伪造洗白头，绝不采信
        if first_rspf is not None and first_rspf[0] < primary[0] and first_rspf[1] in ("fail", "softfail"):
            if p_spf != first_rspf[1]:
                return first_rspf[1], "unknown", "unknown"
        spf, dkim, dmarc = p_spf, p_dkim, p_dmarc

    if spf == "unknown" and first_rspf is not None:
        spf = first_rspf[1]
    return spf, dkim, dmarc


def _email_domain(addr: str) -> str:
    s = (addr or "").strip()
    angles = _RE_ANGLE_ADDR.findall(s)
    if angles:
        s = angles[-1]
    s = s.lower().strip("<>\"' \t\r\n.")
    if "@" not in s:
        return ""
    dom = s.rsplit("@", 1)[1].strip("<>\"' \t\r\n.")
    return dom if (dom and len(dom) <= 253 and _RE_VALID_DOMAIN.match(dom)) else ""


def _url_domain(raw: str) -> str:
    try:
        return (urlparse((raw or "").strip()).hostname or "").lower().strip(".")
    except ValueError:
        return ""


def _registrable_domain(host: str) -> str:
    h = (host or "").strip().lower().strip(".")
    if not h or "." not in h:
        return h
    parts = h.split(".")
    if len(parts) >= 3 and ".".join(parts[-2:]) in _MULTI_PART_TLDS:
        return ".".join(parts[-3:])
    return ".".join(parts[-2:])


def _has_punycode_label(host: str) -> bool:
    return any(lbl.startswith("xn--") for lbl in (host or "").lower().strip(".").split("."))


def _same_registrable_domain(a: str, b: str) -> bool:
    if not a or not b:
        return False
    return _registrable_domain(a) == _registrable_domain(b)


def evaluate_phishing(
    *,
    sender_name: str = "",
    sender_email: str = "",
    reply_to_emails: list[str] | None = None,
    raw_headers: str = "",
    body_html: str = "",
    attachment_names: list[str] | None = None,
) -> dict[str, Any] | None:
    """执行纯本地 6 维反钓鱼与 DMARC 对齐验真，无风险返回 None。"""
    spf, dkim, dmarc = parse_auth_results(raw_headers)
    from_dom = _email_domain(sender_email)
    reasons: list[str] = []
    level = ""

    def elevate(nxt: str, reason: str) -> None:
        nonlocal level
        reasons.append(reason)
        if nxt == "danger" or not level:
            level = nxt

    # 1. DMARC 对齐认证判定（dmarc=pass 且 dkim=pass 时不因转发 spf fail 误报）
    if dmarc == "fail" or (spf == "fail" and dkim == "fail"):
        elevate("danger", "发件域身份认证未通过（DMARC/SPF+DKIM 校验失败），极可能为伪造发件人")
    elif dmarc != "pass" and (spf in ("fail", "softfail") or dkim == "fail"):
        elevate("warning", "部分发件服务器签名校验未通过，请谨慎核实对方身份")

    # 2. 显示名邮箱域名仿冒
    if from_dom and sender_name:
        m = _RE_EMAIL_IN_TEXT.search(sender_name)
        if m:
            spoof_dom = m.group(1).lower().strip(". ")
            if _RE_VALID_DOMAIN.match(spoof_dom) and not _same_registrable_domain(spoof_dom, from_dom):
                elevate("danger", f"发件人显示名伪装为其他域名邮箱（{spoof_dom}），与真实发件域不一致")

    # 3. Punycode 国际化同形异义字域名（逐标签检查，覆盖 www.xn--...）
    puny_hit = _has_punycode_label(from_dom)
    if not puny_hit and body_html:
        for host_cand in _RE_URL_HOST_SCAN.findall(body_html):
            if _has_punycode_label(host_cand):
                puny_hit = True
                break
    if puny_hit:
        elevate("danger", "检测到 Punycode (xn--) 同形混淆域名，警惕仿冒知名机构")

    # 4. Reply-To 跨域名劫持（dkim=pass 豁免正规代发）
    for rt in (reply_to_emails or []):
        rt_dom = _email_domain(rt)
        if rt_dom and from_dom and not _same_registrable_domain(rt_dom, from_dom) and dkim != "pass":
            elevate("warning", f"回复地址域名（{rt_dom}）与发件人域名不一致")
            break

    # 5. HTML 锚文本 URL / 主机名与真实跳转域名不一致
    for href, inner in _RE_ANCHOR_PAIR.findall(body_html or "")[:25]:
        vis = _RE_STRIP_TAG.sub("", inner).strip()
        vis_dom = ""
        if vis.lower().startswith(("http://", "https://")):
            vis_dom = _url_domain(vis)
        else:
            mh = _RE_VISIBLE_HOST.match(vis)
            if mh:
                cand = mh.group(1).lower().strip(".")
                tld = cand.rsplit(".", 1)[-1]
                if tld.isalpha() and 2 <= len(tld) <= 12 and _RE_VALID_DOMAIN.match(cand):
                    vis_dom = cand
        if vis_dom:
            href_dom = _url_domain(href)
            if href_dom and not _same_registrable_domain(href_dom, vis_dom):
                elevate("danger", f"正文链接显示为 {vis_dom}，实际指向可疑域名 {href_dom}")
                break

    # 6. 高危可执行或双扩展名伪装附件（先剥离尾部点/空白防 Windows 尾点绕过）
    for fn in (attachment_names or []):
        low = (fn or "").strip().rstrip(". \t").lower()
        if "." not in low:
            continue
        ext = low.rsplit(".", 1)[1]
        if ext in _DANGER_EXTS:
            base = low.rsplit(".", 1)[0]
            if "." in base:
                elevate("danger", f"检测到双扩展名伪装高危附件（{fn}）")
            else:
                elevate("danger", f"包含高危可执行或脚本附件（.{ext}），切勿盲目打开")
            break

    if not level:
        return None
    return {
        "level": level,
        "title": "高危钓鱼或欺诈邮件预警" if level == "danger" else "请注意核实发件人身份与链接安全",
        "detail": "；".join(reasons) + "。",
        "spf": spf,
        "dkim": dkim,
        "dmarc": dmarc,
    }


# ---------- OM-4：保真翻译文本分段器 & RFC5545 .ics 日程邀请解析 ----------

_SKIP_TRANS_TAGS = frozenset({"script", "style", "pre", "code", "textarea", "template", "svg", "math", "title", "noscript"})
_HIDDEN_STYLE_RE = re.compile(
    r"(?:^|;)\s*(?:display\s*:\s*none|visibility\s*:\s*hidden|opacity\s*:\s*0(?:\.0+)?(?:\s*;|\s*$)|font-size\s*:\s*0(?:px|em|rem|pt|%)?(?:\s*;|\s*$))",
    re.I,
)
_ONLY_NUM_SYM_RE = re.compile(r"^[\d\s.,:/+\-()\[\]{}¥$€£%#@!?~*&^=|\\<>\"'`]+$")


def _translatable(text: str) -> bool:
    s = (text or "").strip()
    if len(s) < 2 or _ONLY_NUM_SYM_RE.match(s):
        return False
    if s.lower().startswith(("http://", "https://", "mailto:")):
        return False
    return True


class _SegmentExtractor(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.skip_stack: list[str] = []
        self.segments: list[str] = []
        self.seen: set[str] = set()

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        t = tag.lower()
        ad = {k.lower(): (v or "") for k, v in attrs if k}
        if t in _SKIP_TRANS_TAGS or "hidden" in ad or _HIDDEN_STYLE_RE.search(ad.get("style", "")):
            if t not in _VOID_TAGS:
                self.skip_stack.append(t)

    def handle_endtag(self, tag: str) -> None:
        t = tag.lower()
        if self.skip_stack and t in self.skip_stack:
            while self.skip_stack and self.skip_stack.pop() != t:
                pass

    def handle_data(self, data: str) -> None:
        if self.skip_stack:
            return
        val = re.sub(r"\s+", " ", data).strip()
        if val and val not in self.seen and _translatable(val):
            self.seen.add(val)
            self.segments.append(val)


def extract_translation_segments(html_src: str, plain_text: str = "", *, max_segments: int = 120, max_chars: int = 18_000) -> list[str]:
    """抽取邮件中可翻译的可见文本段（跳过代码/脚本/隐藏节点），保留原排版映射。"""
    if html_src and html_src.strip():
        p = _SegmentExtractor()
        try:
            p.feed(html_src)
            p.close()
            raw_segs = p.segments
        except Exception:
            raw_segs = []
    else:
        seen: set[str] = set()
        raw_segs = []
        for line in (plain_text or "").replace("\r\n", "\n").split("\n"):
            val = line.strip()
            if val and val not in seen and _translatable(val):
                seen.add(val)
                raw_segs.append(val)
    out: list[str] = []
    total = 0
    per_seg_cap = max(200, min(4000, max_chars // 2))
    for seg in raw_segs:
        if len(out) >= max_segments or total >= max_chars:
            break
        rem = max_chars - total
        piece = seg[: min(per_seg_cap, rem)]
        if not piece:
            break
        out.append(piece)
        total += len(piece)
    return out


_WINDOWS_TZ_MAP = ics_recurrence.WINDOWS_TZ_MAP
_MEETING_URL_RE = re.compile(
    r"https?://(?:[\w-]+\.)*(?:zoom\.us|meet\.google\.com|teams\.microsoft\.com|teams\.live\.com|"
    r"webex\.com|feishu\.cn/vc|meeting\.tencent\.com)[^\s<>\"')]*",
    re.I,
)


def parse_ics_invite(
    raw_ics: str,
    *,
    file_name: str = "invite.ics",
    self_email: str = "",
    extra_body: str = "",
    default_tz: str = "Asia/Tokyo",
) -> dict[str, Any] | None:
    """解析邮件里的 RFC 5545 日程邀请：通用字段交给 ics_recurrence，这里只裁剪会议链接、回执和参加者等邮件展示信息。"""
    if not raw_ics or "BEGIN:VEVENT" not in raw_ics.upper():
        return None
    try:
        res = ics_recurrence.parse_ics_resource(raw_ics, tz_name=default_tz, unknown_fallback_utc=True)
    except ValueError:
        return None
    m = res.master
    my_rsvp = ""
    if self_email.strip():
        for att in m.attendees:
            if att["email"].lower() == self_email.strip().lower():
                my_rsvp = att["status"]
                break
    meeting_link = ""
    for src in (m.location, m.description, extra_body):
        hit = _MEETING_URL_RE.search(src or "")
        if hit:
            meeting_link = hit.group(0).rstrip(".,);]")
            break
    has_method = any(ics_recurrence.split_ics_prop(ln)[0] == "METHOD" for ln in res.calendar_props)
    return {
        "uid": m.uid,
        "method": res.method if has_method else "REQUEST",
        "sequence": m.sequence or "0",
        "title": (m.title if m.has_summary else "日程邀请")[:200],
        "start_at": m.start_at.astimezone(timezone.utc).isoformat(),
        "end_at": m.end_at.astimezone(timezone.utc).isoformat(),
        "all_day": m.all_day,
        "tz_unknown": m.tz_unknown,
        "rrule": m.rrule[:300],
        "location": m.location[:300],
        "description": m.description[:1500],
        "meeting_link": meeting_link[:500],
        "organizer_email": m.organizer_email,
        "organizer_name": m.organizer_name,
        "attendees": m.attendees[:30],
        "rsvp": my_rsvp,
        "file_name": file_name or "invite.ics",
    }


def build_ics_reply(invite: dict[str, Any], *, self_email: str, status: str) -> str:
    """生成 RFC5545 标准 METHOD:REPLY 日程回执文本。"""
    partstat = {"accept": "ACCEPTED", "tentative": "TENTATIVE", "decline": "DECLINED"}.get(status.lower(), "ACCEPTED")
    dtstamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    def _fmt(iso: str) -> str:
        dt = datetime.fromisoformat(iso.replace("Z", "+00:00")).astimezone(timezone.utc)
        return dt.strftime("%Y%m%dT%H%M%SZ")
    lines = [
        "BEGIN:VCALENDAR",
        "VERSION:2.0",
        "PRODID:-//Hakoniwa//Mail Calendar//EN",
        "METHOD:REPLY",
        "BEGIN:VEVENT",
        f"UID:{invite.get('uid') or 'hakoniwa-' + dtstamp}",
        f"DTSTAMP:{dtstamp}",
        f"DTSTART:{_fmt(invite['start_at'])}",
        f"DTEND:{_fmt(invite['end_at'])}",
        f"SEQUENCE:{invite.get('sequence') or '0'}",
        f"SUMMARY:{(invite.get('title') or '日程邀请').replace(chr(10), ' ')}",
    ]
    if invite.get("organizer_email"):
        lines.append(f"ORGANIZER:mailto:{invite['organizer_email']}")
    lines.append(f"ATTENDEE;PARTSTAT={partstat}:mailto:{self_email}")
    lines.extend(["END:VEVENT", "END:VCALENDAR", ""])
    return "\r\n".join(lines)


# ---------- IMAP SPECIAL-USE 目录发现（供 mail.py 与 mail_drivers.py 共用） ----------

_IMAP_SPECIAL_FLAGS: dict[str, str] = {
    "\\sent": "sent", "\\trash": "trash", "\\archive": "archive",
    "\\all": "archive", "\\junk": "junk", "\\spam": "junk", "\\drafts": "drafts",
}
_IMAP_FOLDER_FALLBACKS: dict[str, frozenset[str]] = {
    "sent": frozenset({"sent", "sent messages", "sent items", "inbox.sent", "已发送", "送信済み", "[gmail]/sent mail"}),
    "trash": frozenset({
        "trash", "deleted", "deleted items", "deleted messages", "bin", "inbox.trash",
        "已删除", "废纸篓", "垃圾箱", "ゴミ箱", "ごみ箱", "&xfjt0zab-", "[gmail]/trash",
    }),
    "archive": frozenset({"archive", "archives", "all mail", "inbox.archive", "已归档", "归档", "アーカイブ", "[gmail]/all mail"}),
    "junk": frozenset({"junk", "spam", "bulk", "bulk mail", "junk e-mail", "垃圾邮件", "迷惑メール", "[gmail]/spam"}),
    "drafts": frozenset({"drafts", "draft", "草稿箱", "下書き", "[gmail]/drafts"}),
}


def discover_imap_folders(conn_imap: Any) -> dict[str, str]:
    """解析 IMAP LIST：优先 RFC 6154 SPECIAL-USE 标记，其次常见多语种目录名。绝不在远端新建目录。"""
    typ, rows = conn_imap.list()
    if typ != "OK":
        return {}
    by_flag: dict[str, str] = {}
    by_name: dict[str, str] = {}
    for row in rows or []:
        text = row.decode("utf-8", "replace") if isinstance(row, bytes) else str(row or "")
        m = re.match(r'\((?P<flags>[^)]*)\)\s+(?:"[^"]*"|NIL)\s+(?P<name>.+)$', text.strip())
        if not m:
            continue
        flags = {f.lower() for f in m.group("flags").split() if f}
        raw_name = m.group("name").strip()
        clean = raw_name.strip('"').lower()
        for fl, role in _IMAP_SPECIAL_FLAGS.items():
            if fl in flags and role not in by_flag:
                by_flag[role] = raw_name
        for role, names in _IMAP_FOLDER_FALLBACKS.items():
            if role not in by_name and clean in names:
                by_name[role] = raw_name
    return {r: by_flag.get(r) or by_name[r] for r in ("sent", "trash", "archive", "junk", "drafts") if r in by_flag or r in by_name}


def format_attachments_note(attachments: list[dict[str, Any]]) -> str:
    if not attachments:
        return ""
    bits = []
    for a in attachments[:12]:
        nm = str(a.get("name") or "").strip()
        if not nm:
            continue
        sz = int(a.get("size") or 0)
        sz_txt = f" ({max(1, sz // 1024)} KB)" if sz > 0 else ""
        bits.append(f"{nm}{sz_txt}")
    return ("\n[附件：" + "、".join(bits) + "]") if bits else ""


def collect_imap_attachments(msg: Any) -> list[dict[str, Any]]:
    """遍历 MIME 树采集附件元数据（含与 imap_fetch_attachment 一致的 1-based part_id 与 Content-ID）。"""
    out: list[dict[str, Any]] = []

    def walk(part: Any, prefix: str = "") -> None:
        if part.is_multipart():
            for idx, child in enumerate(part.iter_parts(), 1):
                walk(child, f"{prefix}.{idx}" if prefix else str(idx))
            return
        fn = part.get_filename()
        if not fn:
            return
        raw_pl = part.get_payload(decode=True)
        cid = str(part.get("Content-ID") or "").strip().strip("<>")
        mime = str(part.get_content_type() or "application/octet-stream")
        item: dict[str, Any] = {
            "name": str(fn)[:180],
            "type": mime,
            "mime": mime,
            "size": len(raw_pl or b""),
            "part_id": prefix,
        }
        if cid:
            item["cid"] = cid[:160]
        out.append(item)

    try:
        walk(msg)
    except Exception:  # noqa: BLE001
        return []
    return out


def extract_ics_from_email_msg(msg: Any) -> str:
    try:
        for part in msg.walk():
            if part.is_multipart():
                continue
            mt = str(part.get_content_type() or "").lower()
            fn = str(part.get_filename() or "").lower()
            if mt == "text/calendar" or fn.endswith(".ics"):
                raw_b = part.get_payload(decode=True)
                if raw_b:
                    cand = raw_b.decode(part.get_content_charset() or "utf-8", "replace")
                    if "BEGIN:VEVENT" in cand.upper():
                        return cand[:200_000]
    except Exception:  # noqa: BLE001
        return ""
    return ""


def clean_list_id(raw: str) -> str:
    text = (raw or "").strip()
    found = re.search(r"<([^>]+)>", text)
    val = (found.group(1) if found else text).strip().strip("<>")
    return val[:200]


def message_thread_root(msg: Any) -> str:
    """IMAP 线程根：References 的第一封，否则 In-Reply-To，否则这封自己的 Message-ID。"""
    refs = str(msg.get("References") or "").split()
    if refs:
        return refs[0].strip("<>")[:200]
    reply = str(msg.get("In-Reply-To") or "").strip().strip("<>")
    if reply:
        return reply[:200]
    return str(msg.get("Message-ID") or msg.get("Message-Id") or "").strip().strip("<>")[:200]


def parse_list_unsubscribe(raw_unsub: str, raw_post: str = "") -> tuple[str, bool]:
    """提取 List-Unsubscribe 里的首选 HTTPS（或 mailto）退订地址，以及是否声明 RFC 8058 One-Click POST。"""
    urls = [m.group(1).strip() for m in re.finditer(r"<([^>]+)>", raw_unsub or "")]
    if not urls and (raw_unsub or "").strip():
        urls = [p.strip() for p in (raw_unsub or "").split(",") if p.strip()]
    https_u = next((u for u in urls if u.lower().startswith("https://") and len(u) <= 500), "")
    http_u = next((u for u in urls if u.lower().startswith(("http://", "mailto:")) and len(u) <= 500), "")
    chosen = (https_u or http_u)[:500]
    one_click = bool(https_u) and ("list-unsubscribe=one-click" in (raw_post or "").lower())
    return chosen, one_click


def collect_auth_headers_from_pairs(pairs: list[tuple[str, str]]) -> str:
    lines: list[str] = []
    for k, v in pairs:
        low = (k or "").strip().lower()
        if low in ("authentication-results", "arc-authentication-results", "received-spf", "reply-to"):
            lines.append(f"{k}: {v}")
    return "\n".join(lines)[:8000]


def parse_imap_id(msg_id: str) -> tuple[str, str, int] | None:
    """imap:<邮箱>:<uidvalidity>:<uid> → (邮箱, uidvalidity, uid)；仅匹配收件箱，防非 INBOX UID 误打 INBOX。"""
    if not (msg_id or "").startswith("imap:"):
        return None
    try:
        account, uv, uid = msg_id[5:].rsplit(":", 2)
        return account, uv, int(uid)
    except ValueError:
        return None


def parse_imap_id_full(msg_id: str) -> tuple[str, str, int, str] | None:
    """解析收件箱与多文件夹 IMAP ID：imap: 与 imapf:<box>:。"""
    s = msg_id or ""
    if s.startswith("imap:"):
        p = parse_imap_id(s)
        return (p[0], p[1], p[2], "inbox") if p else None
    if s.startswith("imapf:"):
        rest = s[6:]
        box, sep, tail = rest.partition(":")
        if not sep or box not in ("sent", "spam", "trash", "archive", "archived", "junk"):
            return None
        try:
            account, uv, uid = tail.rsplit(":", 2)
            return account, uv, int(uid), box
        except ValueError:
            return None
    return None


def select_imap_folder(
    M: Any,
    folder_role: str,
    uidvalidity: str,
    *,
    readonly: bool = True,
    folder_map: dict[str, str] | None = None,
    error_cls: type[Exception] = RuntimeError,
) -> tuple[dict[str, str], str]:
    """按文件夹角色安全 SELECT 远端目录并强校验 UIDVALIDITY，严禁把 imapf: UID 打到 INBOX。"""
    fmap = dict(folder_map or {})
    role = (folder_role or "inbox").strip().lower()
    if role == "inbox":
        target = "INBOX"
    else:
        map_key = {"spam": "junk", "archived": "archive"}.get(role, role)
        target = fmap.get(map_key) or ""
        if not target:
            fmap.update(discover_imap_folders(M))
            target = fmap.get(map_key) or ""
        if not target:
            raise error_cls(f"远端邮箱未找到对应文件夹（{role}）")
    typ, data = M.select(target, readonly=readonly)
    if typ != "OK":
        raise error_cls(f"打不开邮箱文件夹 {target}：{data}")
    uv = (M.untagged_responses.get("UIDVALIDITY") or [b"0"])[0].decode()
    if uidvalidity and uv != uidvalidity:
        raise error_cls(f"这个邮箱的 {target} 文件夹重建过，旧信 UID 已失效")
    return fmap, target


# ---------- 邮件多字符集健壮解码（兼容 Gmail API UTF-8 转码与日/中文旧编码） ----------

_ISO2022_ESC_RE = re.compile(rb"\x1b(?:\$[B@(]|\([BJIH])")
_CHARSET_ALIASES: dict[str, str] = {
    "utf8": "utf-8",
    "utf-8": "utf-8",
    "utf_8": "utf-8",
    "unicode-1-1-utf-8": "utf-8",
    "shift_jis": "cp932",
    "shift-jis": "cp932",
    "sjis": "cp932",
    "x-sjis": "cp932",
    "ms932": "cp932",
    "windows-31j": "cp932",
    "cswindows31j": "cp932",
    "cp932": "cp932",
    "iso-2022-jp": "iso2022_jp_2",
    "iso2022_jp": "iso2022_jp_2",
    "iso-2022-jp-ms": "iso2022_jp_2",
    "csiso2022jp": "iso2022_jp_2",
    "cp50220": "iso2022_jp_2",
    "cp50221": "iso2022_jp_2",
    "gb2312": "gb18030",
    "gb_2312": "gb18030",
    "gb_2312-80": "gb18030",
    "gbk": "gb18030",
    "x-gbk": "gb18030",
    "cp936": "gb18030",
    "ms936": "gb18030",
    "gb18030": "gb18030",
    "big5": "big5hkscs",
    "big5-hkscs": "big5hkscs",
    "csbig5": "big5hkscs",
    "euc-jp": "euc_jis_2004",
    "eucjp": "euc_jis_2004",
    "x-euc-jp": "euc_jis_2004",
    "cseucpkdfmtjapanese": "euc_jis_2004",
    "euc-kr": "cp949",
    "euckr": "cp949",
    "ks_c_5601-1987": "cp949",
    "ksc5601": "cp949",
    "iso-8859-1": "cp1252",
    "iso8859-1": "cp1252",
    "latin1": "cp1252",
    "latin-1": "cp1252",
    "us-ascii": "ascii",
    "ascii": "ascii",
    "ansi_x3.4-1968": "ascii",
}
_ISO2022_CANDIDATES = ("iso2022_jp_2", "iso2022_jp_ext", "iso2022_jp_2004", "iso2022_jp")
_FALLBACK_CHARSETS = ("utf-8", "cp932", "gb18030", "euc_jis_2004", "big5hkscs", "cp949", "cp1252")


def _normalize_charset(charset: str | None) -> str:
    raw = (charset or "").strip().strip('"').strip("'").lower()
    if not raw or raw in ("unknown-8bit", "x-unknown", "default"):
        return ""
    return _CHARSET_ALIASES.get(raw, raw)


def decode_mail_bytes(raw: bytes, declared_charset: str | None = None, *, prefer_utf8: bool = False) -> str:
    """健壮解码邮件原始字节：兼容 Gmail API 已转码 UTF-8 却保留 ISO-2022-JP/Shift_JIS 声明头的错配，
    以及 IMAP 缺省字符集、CP932/GB18030 超集与未知编码名，避免正文变成满屏 U+FFFD 乱码。"""
    if not raw:
        return ""
    norm = _normalize_charset(declared_charset)
    has_iso_esc = bool(_ISO2022_ESC_RE.search(raw))
    has_high = any(b >= 0x80 for b in raw)

    candidates: list[str] = []
    if has_iso_esc:
        candidates.extend(_ISO2022_CANDIDATES)
    if prefer_utf8:
        candidates.append("utf-8")
        if norm and not (has_high and (norm == "ascii" or norm.startswith("iso2022"))):
            candidates.append(norm)
    else:
        if norm and not (has_high and (norm == "ascii" or (norm.startswith("iso2022") and not has_iso_esc))):
            candidates.append(norm)
            if norm.startswith("iso2022"):
                candidates.extend(_ISO2022_CANDIDATES)
        candidates.append("utf-8")
    candidates.extend(_FALLBACK_CHARSETS)

    seen: set[str] = set()
    ordered: list[str] = []
    for enc in candidates:
        if enc and enc not in seen:
            seen.add(enc)
            ordered.append(enc)

    for enc in ordered:
        try:
            return raw.decode(enc, "strict")
        except (LookupError, UnicodeDecodeError):
            continue

    best_text = ""
    best_bad: int | None = None
    for enc in ordered:
        try:
            text = raw.decode(enc, "replace")
        except LookupError:
            continue
        bad = text.count("\ufffd")
        if best_bad is None or bad < best_bad:
            best_bad = bad
            best_text = text
            if bad == 0:
                break
    return best_text if best_bad is not None else raw.decode("utf-8", "replace")
