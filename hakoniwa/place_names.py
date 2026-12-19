"""到访地点的名字给人看（2026-11-15）。

「日々 Hibi」11-15 之前用手机默认语言反查地址，推上来的是「23-1, Kanda Nishikicho 3-Chōme」「Tokyo Chiyoda Kanda Nishikicho」，
一日复盘的时间线、足迹和录音标题都直接拿来用。Hibi 已改成按日语反查；这里只管显示：
- 门牌号不要（「23-1, 」），「3-Chōme」写成「3丁目」；
- 东京 23 区、11-09 起库里出现过的町名换成日文；没收录的保持原样，不猜；
- 区域去掉「Tokyo / 東京都」，和地名重复的部分不再写一遍。
库里的原文不改。
"""

from __future__ import annotations

import re
import unicodedata

WARDS = {
    "chiyoda": "千代田区", "chuo": "中央区", "minato": "港区", "shinjuku": "新宿区", "bunkyo": "文京区", "taito": "台東区",
    "sumida": "墨田区", "koto": "江東区", "shinagawa": "品川区", "meguro": "目黒区", "ota": "大田区", "setagaya": "世田谷区",
    "shibuya": "渋谷区", "nakano": "中野区", "suginami": "杉並区", "toshima": "豊島区", "kita": "北区", "arakawa": "荒川区",
    "itabashi": "板橋区", "nerima": "練馬区", "adachi": "足立区", "katsushika": "葛飾区", "edogawa": "江戸川区",
}
# 11-09 至 11-15 库里出现过的町名（共 24 条到访）；以后 Hibi 推上来的就是日文了
TOWNS = {
    "kanda nishikicho": "神田錦町", "uchikanda": "内神田", "otemachi": "大手町", "mita": "三田", "minamiazabu": "南麻布",
    "shiba": "芝", "yayoicho": "弥生町", "takadanobaba": "高田馬場", "nishiwaseda": "西早稲田", "nishiikebukuro": "西池袋",
    "nishishinjuku": "西新宿",
}
_DROP = {"tokyo", "東京都", "東京", "japan", "日本"}
_HOUSE_NO_RE = re.compile(r"^\s*\d+(?:-\d+)*\s*,\s*")
_CHOME_RE = re.compile(r"\s*(\d+)-ch[oō]me\b", re.I)
_JA_RE = re.compile(r"[぀-ヿ一-鿿]")


def _fold(s: str) -> str:
    return "".join(c for c in unicodedata.normalize("NFKD", s) if not unicodedata.combining(c)).lower().strip()


def _words(text: str) -> list[str]:
    """把罗马字的一串地名按已知町名（可能两个词）和区名拆开换成日文。"""
    toks = text.split()
    out: list[str] = []
    i = 0
    while i < len(toks):
        two = _fold(" ".join(toks[i:i + 2])) if i + 1 < len(toks) else ""
        one = _fold(toks[i])
        if two and two in TOWNS:
            out.append(TOWNS[two])
            i += 2
            continue
        if one in _DROP:
            i += 1
            continue
        out.append(TOWNS.get(one) or WARDS.get(one) or toks[i])
        i += 1
    return out


_JA_BANCHI_RE = re.compile(r"^(?P<town>\D*?[\u3040-\u30ff\u4e00-\u9fff])(?P<chome>\d+)(?:丁目-?|-)\d+(?:-\d+)?$")


def name(raw: str) -> str:
    """「23-1, Kanda Nishikicho 3-Chōme」→「神田錦町3丁目」；日文的「弥生町2-19-6」「和田1丁目3-14」→「弥生町2丁目」「和田1丁目」（门牌不要）。"""
    s = (raw or "").strip()
    if not s:
        return s
    if _JA_RE.search(s):
        m = _JA_BANCHI_RE.match(s)
        return f"{m.group('town')}{m.group('chome')}丁目" if m else s
    s = _HOUSE_NO_RE.sub("", s)
    s = _CHOME_RE.sub(lambda m: f" {m.group(1)}丁目", s)
    parts = _words(s)
    joined = ""
    for p in parts:   # 日文之间不加空格，罗马字之间留空格
        joined += p if (not joined or _JA_RE.search(p[:1]) or _JA_RE.search(joined[-1:])) else f" {p}"
    return joined.strip()


def area(raw: str, *, label: str = "") -> str:
    """「Tokyo Chiyoda Kanda Nishikicho」→「千代田区」（地名里已有的町名不再重复）。"""
    s = (raw or "").strip()
    if not s:
        return ""
    parts = [p for p in s.split() if p not in _DROP] if _JA_RE.search(s) else _words(s)
    parts = [p for p in parts if not (label and p in label)]
    return " ".join(parts)
