"""PDF / CBZ 媒体封面提取、页级文本提取与增强系列归组工具。"""
from __future__ import annotations

from contextlib import closing
import io
import json
from pathlib import Path
import re
from typing import Any
import unicodedata
import zipfile

from PIL import Image, UnidentifiedImageError
import pypdfium2 as pdfium

# 向后兼容 re-export：底层真源位于 hakoniwa.pdf_guard，聊天附件与电子书共用同一把进程锁
from .pdf_guard import pdf_lock

_CBZ_IMAGE_EXTS = (".jpg", ".jpeg", ".png", ".gif", ".webp", ".avif", ".bmp")
_IMPRINT_SUFFIX = re.compile(r"\s*\([^()]{1,36}(?:文庫|文库|ノベルス|コミックス)\)$")
_DECIMAL_VOLUME = re.compile(
    r"^(?P<base>.+?)(?:\s*(?:第\s*|vol(?:ume)?\.?\s*|book\s+|\(\s*)|\s+)"
    r"(?P<major>[0-9]{1,3})\.(?P<minor>[0-9]{1,2})\s*(?:[巻卷冊册部集]|\))?$",
    re.I,
)
_SPECIAL_VOLUME = re.compile(
    r"^(?P<base>.+?)(?:\s+|[-:：]\s*)(?P<tag>SS|EX|SP|番外編?)(?:\s*(?P<num>[0-9]{1,2}))?$",
    re.I,
)
_CJK_TOP_MID_BOT = re.compile(
    r"^(?P<base>.+?)\s*(?:\(\s*(?P<p1>[上中下])[巻卷冊册]?\s*\)|(?P<p2>[上中下])[巻卷冊册]|\s+(?P<p3>[上中下]))$"
)
_VOLUME = re.compile(
    r"(?P<base>.+?)(?:\s*(?:第\s*|vol(?:ume)?\.?\s*|book\s+|\(\s*)|\s+)"
    r"(?P<number>[0-9]{1,3})\s*(?:[巻卷冊册部集]|\))?$",
    re.I,
)
_CJK_VOLUME = re.compile(r"(.+[ぁ-ヿ㐀-鿿])([0-9]{1,3})[巻卷冊册部集]?$")
_PART_POS = {"上": (1, "上册"), "中": (2, "中册"), "下": (3, "下册")}


def _natural_sort_key(name: str) -> list[Any]:
    return [int(p) if p.isdigit() else p.lower() for p in re.split(r"(\d+)", name)]


def first_pdf_page_cover(path: Path) -> tuple[bytes, str] | None:
    """渲染 PDF 首页为 640px 级 JPEG 封面图。"""
    try:
        with pdf_lock, pdfium.PdfDocument(path) as doc:
            if not len(doc):
                return None
            with closing(doc[0]) as page:
                w, h = page.get_size()
                scale = 640 / max(1.0, w, h)
                with closing(page.render(scale=scale)) as bitmap:
                    out = io.BytesIO()
                    bitmap.to_pil().convert("RGB").save(out, "JPEG", quality=85)
                    return out.getvalue(), "image/jpeg"
    except (pdfium.PdfiumError, ValueError, OSError, ZeroDivisionError):
        return None


def first_cbz_cover(path: Path) -> tuple[bytes, str] | None:
    """从 CBZ 漫画包自然序第一张图缩放生成 JPEG 封面图。"""
    try:
        with zipfile.ZipFile(path, "r") as z:
            candidates = [
                n for n in z.namelist()
                if not n.startswith("__MACOSX/")
                and not n.endswith("/")
                and n.lower().endswith(_CBZ_IMAGE_EXTS)
            ]
            if not candidates:
                return None
            first = sorted(candidates, key=_natural_sort_key)[0]
            info = z.getinfo(first)
            if info.file_size <= 0 or info.file_size > 24 * 1024 * 1024:
                return None
            raw = z.read(first)
        with Image.open(io.BytesIO(raw)) as im:
            im.thumbnail((720, 720))
            out = io.BytesIO()
            im.convert("RGB").save(out, "JPEG", quality=85)
            return out.getvalue(), "image/jpeg"
    except (OSError, KeyError, ValueError, zipfile.BadZipFile, UnidentifiedImageError, Image.DecompressionBombError):
        return None


def extract_pdf_single_page_text(path: Path, page_index: int) -> str:
    """仅抽取 PDF 指定页文字（0-based），用于选词查词与单页精解而不扫全书。"""
    idx = max(0, int(page_index or 0))
    try:
        with pdf_lock, pdfium.PdfDocument(path) as doc:
            if idx >= len(doc):
                return ""
            with closing(doc[idx]) as page, closing(page.get_textpage()) as tp:
                text = tp.get_text_range() or ""
        lines = [" ".join(ln.split()).strip() for ln in text.splitlines() if ln.strip()]
        return "\n".join(lines)
    except (pdfium.PdfiumError, ValueError, OSError):
        return ""


def series_sort_key(series: dict[str, Any] | None) -> float:
    """统一系列卷序比较键（与 Web books-view.js 和 iOS sortKey 一致）。"""
    if not isinstance(series, dict):
        return 0.0
    label = str(series.get("label") or "").strip()
    if re.fullmatch(r"\d+(?:\.\d+)?", label):
        return float(label)
    try:
        return float(series.get("volume") or 0)
    except (TypeError, ValueError):
        return 0.0


def extract_pdf_pages(path: Path) -> tuple[list[dict[str, Any]], str]:
    """按页抽取 PDF 文字，返回 (chapters, joined_sample) 供防剧透按页检索与语种识别。"""
    chapters: list[dict[str, Any]] = []
    samples: list[str] = []
    try:
        with pdf_lock, pdfium.PdfDocument(path) as doc:
            total = len(doc)
            for idx in range(total):
                text = ""
                with closing(doc[idx]) as page, closing(page.get_textpage()) as tp:
                    text = tp.get_text_range() or ""
                lines = [" ".join(ln.split()).strip() for ln in text.splitlines() if ln.strip()]
                paras = [{"p_idx": pi, "text": ln, "ruby_surfaces": []} for pi, ln in enumerate(lines)]
                full_text = "\n".join(lines)
                if full_text and len("".join(samples)) < 8000:
                    samples.append(full_text[:2000])
                chapters.append({
                    "chapter_index": idx,
                    "section_href": f"pdf:{idx + 1}",
                    "chapter_title": f"第 {idx + 1} 页",
                    "content_hash": "",
                    "char_count": len(full_text),
                    "is_content": bool(full_text),
                    "paragraphs": paras,
                    "footnotes": [],
                })
    except (pdfium.PdfiumError, ValueError, OSError):
        return [], ""
    return chapters, "\n".join(samples)


def parse_series_hint(title: str, authors: str) -> dict[str, Any] | None:
    """识别系列名与卷号，支持整数卷、小数卷（99.9）、番外（SS/SS2/EX）、上中下册及无作者显式卷号作品。"""
    name = unicodedata.normalize("NFKC", title or "").strip()
    name = _IMPRINT_SUFFIX.sub("", name).strip()
    primary = re.split(r"[、;]", unicodedata.normalize("NFKC", authors or ""), maxsplit=1)[0]
    if re.search(r"[ぁ-ヿ㐀-鿿]", primary.partition(",")[0]):
        primary = primary.partition(",")[0]
    author = "".join(primary.casefold().split())
    if not name:
        return None

    volume = 1
    label = ""
    explicit = False

    if m := _DECIMAL_VOLUME.fullmatch(name):
        name = m["base"].strip()
        major, minor = int(m["major"]), m["minor"]
        volume = 10000 + major * 100 + int(minor.ljust(2, "0")[:2])
        label = f"{major}.{minor}"
        explicit = True
    elif m := _SPECIAL_VOLUME.fullmatch(name):
        name = m["base"].strip()
        tag = m["tag"].upper()
        num = int(m["num"] or 1)
        base_code = 1000 if tag == "SS" else (1100 if tag in ("EX", "SP") else 1200)
        volume = base_code + num
        label = f"{m['tag'].upper()}{m['num'] or ''}" if tag in ("SS", "EX", "SP") else f"{m['tag']}{m['num'] or ''}"
        explicit = True
    elif m := _CJK_TOP_MID_BOT.fullmatch(name):
        pos = m["p1"] or m["p2"] or m["p3"]
        name = m["base"].strip()
        volume, label = _PART_POS[pos]
        explicit = True
    elif m := (_VOLUME.fullmatch(name) or _CJK_VOLUME.fullmatch(name)):
        name = m[1].strip()
        volume = int(m[2])
        explicit = True

    if not name or volume <= 0 or name.isdecimal():
        return None
    if not author and not explicit:
        return None

    out: dict[str, Any] = {
        "key": json.dumps([author, " ".join(name.casefold().split())], ensure_ascii=False),
        "title": name,
        "volume": volume,
    }
    if label:
        out["label"] = label
    return out
