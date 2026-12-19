"""只在回给客户端的副本上补地图。保留原文，不向外站查询，不写进历史和模型上下文。"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, field
import logging
import re
from typing import Any
from urllib.parse import parse_qs, urlsplit

from markdown_it import MarkdownIt

from .chat_interact import PLACE_MAP_MAX_PLACES, build_place_map_card

log = logging.getLogger(__name__)
_md = MarkdownIt().enable("table")
_GOOGLE = {"www.google.com", "maps.google.com", "www.google.co.jp", "maps.google.co.jp"}
_POINT = re.compile(r"(-?\d{1,3}(?:\.\d+)?)\s*,\s*(-?\d{1,3}(?:\.\d+)?)", re.ASCII)


def _destination(href: str) -> str:
    """只认目标参数，起点、沿途、搜索中心、重定向和任意外站均不展开。"""
    if len(href) > 2048 or not href.startswith("https://"):
        return ""
    try:
        u = urlsplit(href)
        path = u.path.removesuffix("/")
        if u.netloc in _GOOGLE:
            key = {"/maps/dir": "destination", "/maps/search": "query", "/maps": "q"}.get(path)
        elif u.netloc == "maps.apple.com" and not path:
            key = "daddr"
        else:
            return ""
        if not key:
            return ""
        values = parse_qs(u.query, keep_blank_values=True, max_num_fields=32).get(key, [])
    except ValueError:
        return ""
    return values[0].strip() if len(values) == 1 else ""


@dataclass
class _Targets:
    points: dict[tuple[float, float], str] = field(default_factory=dict)
    names: set[str] = field(default_factory=set)
    headings: set[str] = field(default_factory=set)


def _read(text: str) -> _Targets:
    result = _Targets()
    skip = 0
    for token in _md.parse(text):
        if token.type in ("blockquote_open", "blockquote_close", "table_open", "table_close"):
            skip += token.nesting
        if skip or token.type != "inline":
            continue
        spans = token.children or []
        for i, span in enumerate(spans):
            if span.type != "text" or i == 0 or i + 1 == len(spans):
                continue
            before, after = spans[i - 1], spans[i + 1]
            label = span.content.strip()
            if before.type == "strong_open" and after.type == "strong_close" and 2 <= len(label) <= 80:
                result.headings.add(label)
            if before.type != "link_open" or after.type != "link_close":
                continue
            dest = _destination(str(before.attrGet("href") or ""))
            if not dest:
                continue
            match = _POINT.fullmatch(dest)
            if match is None:
                result.names.add(dest)
                continue
            lat, lon = map(float, match.groups())
            if -85 <= lat <= 85 and -180 <= lon <= 180 and (abs(lat) >= 1e-6 or abs(lon) >= 1e-6):
                result.points.setdefault((lat, lon), label if label and "://" not in label else "导航落点")
    return result


def _attach(msg: dict[str, Any], points: dict[tuple[float, float], str], subtitle: str = "") -> None:
    places = [{"name": label, "lat": lat, "lon": lon} for (lat, lon), label in points.items()]
    card = build_place_map_card(card_id=f"nav-{msg['id']}", places=places, subtitle=subtitle,
                                title=places[0]["name"] if len(places) == 1 else "导航落点")
    msg["parts"] = [*msg["parts"], card]


def decorate(messages: list[dict[str, Any]]) -> None:
    """流式完成、重连和历史同路。正式地图永远优先，同一落点只展示一次。"""
    found: dict[int, _Targets] = {}
    children = Counter(m.get("parent_id") for m in messages)
    for i, msg in enumerate(messages):
        if msg.get("role") != "assistant" or msg.get("status") != "done" or not msg.get("id"):
            continue
        parts = msg.get("parts") or []
        if any(part.get("type") == "place_map" for part in parts):
            continue
        text = "\n".join(str(p.get("text") or "") for p in parts if p.get("type") == "text")
        if "https://" not in text or ("/maps" not in text and "maps.apple.com/" not in text):
            continue
        try:
            targets = _read(text)
        except Exception:
            # Markdown 是不可信输入，解析失败也必须发出原始 done，日志不带原文与位置。
            log.warning("跳过无法解析的导航链接，消息 %s", msg["id"])
            continue
        found[i] = targets
        # 首答只给搜索链接，紧接着的补答才给导航。只引用同一分支、唯一同名标题下的唯一落点。
        prev = found.get(i - 2)
        if (not prev or prev.points or len(prev.names) != 1 or len(targets.points) != 1
                or targets.names or len(targets.headings) != 1):
            continue
        first, question = messages[i - 2:i]
        if (question.get("role") != "user" or question.get("parent_id") != first["id"]
                or msg.get("parent_id") != question.get("id") or first.get("speaker") != msg.get("speaker")
                or children[first["id"]] != 1 or children[question.get("id")] != 1):
            continue
        query = next(iter(prev.names))
        title = next(iter(targets.headings))
        if title in prev.headings and (query == title or query.startswith(title + " ")):
            targets.points = {next(iter(targets.points)): title}
            _attach(first, targets.points, "落点来自下一条回复的导航链接")
    for i, targets in found.items():
        if 0 < len(targets.points) <= PLACE_MAP_MAX_PLACES:
            _attach(messages[i], targets.points)
