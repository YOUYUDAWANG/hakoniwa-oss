"""自由时间制物 / 手记：把底稿标题与正文整理成可读的人类标题、摘要与正文。"""
from __future__ import annotations

import re
from typing import Any

_META_KV = re.compile(
    r"^(体检时间|整理时间|审计时间|完成时间|对应节点|对应线索|关联节点|数据范围|扫描范围|核对范围|来源)\s*[：:]"
)
_BARE_DATE_TITLE = re.compile(r"^20\d{2}[\s./-]\d{1,2}([\s./-]\d{1,2})?$")
_ASCII_SLUG_TITLE = re.compile(r"^[a-z0-9 _.:/-]+$", re.I)
_NENRIN_REF_TITLE = re.compile(r"^\d{2,5}\s+")
_BUILD_HASH = re.compile(r"[（(][^）)]*\.js[^）)]*[）)]|main-[A-Za-z0-9_-]+\.js", re.I)
_CONCLUSION_PREFIX = re.compile(r"^(先说结论|一句话结论|核心结论)[：:]\s*")
_SECTION_NUM = re.compile(r"^[一二三四五六七八九十]+、.{1,46}$")


def _strip_ugly_summary(text: str) -> str:
    t = _BUILD_HASH.sub("", text)
    t = re.sub(r"\s+", " ", t).strip()
    return t


def _cap_clause(text: str, n: int) -> str:
    t = text.strip()
    if len(t) <= n:
        return t
    cut = t[: n + 1]
    for sep in ("。", "！", "？", ".", "!", "?", "；", ";", "，", ","):
        pos = cut.rfind(sep)
        if pos >= max(12, n // 3):
            return cut[: pos + 1].strip()
    return t[:n].rstrip() + "…"


def _title_broken(title: str) -> bool:
    """W3-7：只有真正空标题或裸日期标题才从正文提取；不再把英文/技术标题或长标题判坏暴力抹改。"""
    t = (title or "").strip()
    if not t:
        return True
    return bool(_BARE_DATE_TITLE.match(t))


def _promote_headline(headline: str) -> str:
    h = headline.strip().lstrip("#").strip()
    h = re.sub(r"\s*底稿\s*$", "", h)
    return _cap_clause(h, 120)


def _human_title_from_body(kind: str, clean_body: str, on_kind: str = "") -> str:
    label = (on_kind or kind or "手记").split("·")[0]
    for line in clean_body.splitlines():
        s = line.strip()
        if not s or s.startswith("#") or _META_KV.match(s):
            continue
        s = _CONCLUSION_PREFIX.sub("", s)
        s = _strip_ugly_summary(s)
        if s:
            return _cap_clause(s, 80)
    return label[:80] or "手记"


def present_making_brief(title: str, body: str, kind: str = "", slug: str = "") -> dict[str, Any]:
    raw_title = (title or "").strip()
    lines = (body or "").replace("\r\n", "\n").split("\n")
    meta_lines: list[str] = []
    body_headline = ""
    i = 0
    while i < len(lines) and not lines[i].strip():
        i += 1
    if i < len(lines):
        first = lines[i].strip()
        if first.startswith("#"):
            body_headline = first.lstrip("#").strip()
            lines[i] = ""
            i += 1
        elif first and not _META_KV.match(first):
            j = i + 1
            while j < len(lines) and not lines[j].strip():
                j += 1
            nxt = lines[j].strip() if j < len(lines) else ""
            if nxt and re.fullmatch(r"[=\-]{3,}", nxt):
                body_headline = first
                lines[i] = ""
                lines[j] = ""
                i = j + 1
            elif nxt and _META_KV.match(nxt) and len(first) <= 84 and not first.endswith(("。", ".", "！", "!", "？")):
                body_headline = first
                lines[i] = ""
                i = j
    scan = 0
    while i < len(lines) and scan < 12:
        s = lines[i].strip()
        scan += 1
        if not s:
            i += 1
            continue
        if _META_KV.match(s):
            if s not in meta_lines:
                meta_lines.append(s)
            lines[i] = ""
            i += 1
            continue
        if re.fullmatch(r"[=\-]{3,}", s):
            lines[i] = ""
            i += 1
            continue
        if body_headline and s == body_headline.strip():
            lines[i] = ""
            i += 1
            continue
        break

    for j in range(min(len(lines), 16)):
        s = lines[j].strip()
        if _META_KV.match(s):
            if s not in meta_lines:
                meta_lines.append(s)
            lines[j] = ""

    out_lines: list[str] = []
    for line in lines:
        s = line.rstrip()
        if not s.strip():
            out_lines.append("")
            continue
        stripped = s.strip()
        if re.fullmatch(r"[=\-]{3,}", stripped):
            continue
        if stripped == "说明：" or stripped == "说明":
            continue
        if stripped.startswith("#"):
            out_lines.append(stripped)
            continue
        if _SECTION_NUM.match(stripped) and len(stripped) < 48 and not stripped.endswith(("。", ".", "！", "!", "？")):
            out_lines.append("## " + stripped)
            continue
        out_lines.append(s)
    clean_body = "\n".join(out_lines).strip()

    if _title_broken(raw_title):
        if body_headline:
            clean_title = _promote_headline(body_headline)
        else:
            m = re.search(r"^#\s*(.+)$", clean_body, re.M)
            if m:
                clean_title = _promote_headline(m.group(1))
            else:
                clean_title = _human_title_from_body(kind, clean_body, kind)
    else:
        clean_title = _cap_clause(raw_title, 120)

    summary = ""
    for para in re.split(r"\n\s*\n", clean_body):
        p = para.strip()
        if not p or p.startswith("#"):
            continue
        if _CONCLUSION_PREFIX.match(p.split("\n", 1)[0]):
            summary = _CONCLUSION_PREFIX.sub("", p.split("\n", 1)[0].strip())
            break
    if not summary:
        for line in clean_body.splitlines():
            s = line.strip()
            if s and not s.startswith("#") and not _META_KV.match(s):
                summary = s
                break
    summary = _cap_clause(_strip_ugly_summary(summary), 110)

    return {
        "title": clean_title,
        "summary": summary,
        "clean_body": clean_body,
        "meta_lines": meta_lines,
    }
