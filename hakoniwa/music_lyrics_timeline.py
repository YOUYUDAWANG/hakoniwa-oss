"""歌词时间轴对齐、网易云 YRC/LRC 同源对账与多源逐字/译文无损合并（纯函数模块，无数据库与网络副作用）。"""

from __future__ import annotations

import re
from difflib import SequenceMatcher
from typing import Any

from . import music
from .music_lyrics_match import LOOSE_SAME_LYRICS, norm

PURE_MUSIC_TEXTS = {"纯音乐请欣赏", "純音樂請欣賞", "instrumental", "纯音乐", "純音樂"}
YRC_LINE_RE = re.compile(r"^\[(\d+),(\d+)\](.*)$")
YRC_WORD_RE = re.compile(r"\((\d+),(\d+),\d+\)")
MAX_WORDS_PER_LINE = 240
_CREDIT_LINE = re.compile(
    r"^\s*(作?词|作?曲|编曲|作詞|編曲|唄|歌|演唱|原唱|制作人?|監製|监制|出品|混音|母带|录音|和声|吉他|贝斯|鼓|键盘|弦乐|"
    r"vocals?|lyrics?|music|arrange[a-z]*|produc[a-z]*|mix[a-z]*|master[a-z]*|op|sp)\s*[:：]",
    re.I,
)


def _text_overlap(a: list[dict[str, Any]], b: list[dict[str, Any]]) -> float:
    """两份歌词的文字有多像，不管怎么断行：把每份的字连成一串，看较短那份的三字组有多大比例也在另一份里。
    线上实测（2026-11-13，60 首）：同一份词只是断行不同的在 0.79 以上，不相干的两份在 0.1 以下。"""
    def grams(lines: list[dict[str, Any]]) -> set[str]:
        s = "".join(norm(ln.get("text")) for ln in lines)
        return {s[i:i + 3] for i in range(len(s) - 2)}
    ga, gb = grams(a), grams(b)
    return len(ga & gb) / min(len(ga), len(gb)) if min(len(ga), len(gb)) >= 30 else 0.0


SAME_TEXT = 0.6                # 三字组有这么大比例相同，就算同一份词（不管断行）


def _same_lyrics(a: list[dict[str, Any]], b: list[dict[str, Any]], ratio: float | None = None) -> bool:
    """两份歌词是不是同一首歌的（翻唱和原曲的词基本一样；重名的不同歌不一样）。
    先看一字不差的行占多少；各家断行常常不一样（一边一行、另一边拆成两行），行对不上时再看连成一串的文字像不像。"""
    sa = {norm(ln.get("text")) for ln in a if len(norm(ln.get("text"))) >= 4}
    sb = {norm(ln.get("text")) for ln in b if len(norm(ln.get("text"))) >= 4}
    if sa and sb and len(sa & sb) / min(len(sa), len(sb)) >= (LOOSE_SAME_LYRICS if ratio is None else ratio):
        return True
    return _text_overlap(a, b) >= SAME_TEXT


def _line_deltas(ref_lines: list[dict[str, Any]], other_lines: list[dict[str, Any]]) -> list[int]:
    """两份带时间轴的词里一字不差的行，开始时间各差多少毫秒（ref 减 other），从小到大排好。"""
    by_text: dict[str, list[int]] = {}
    for ln in ref_lines:
        if ln.get("t") is not None and len(norm(ln.get("text"))) >= 2:
            by_text.setdefault(norm(ln.get("text")), []).append(int(ln["t"]))
    deltas: list[int] = []
    for ln in other_lines:
        ts = by_text.get(norm(ln.get("text"))) if ln.get("t") is not None else None
        if ts:
            deltas.append(min((x - int(ln["t"]) for x in ts), key=abs))
    deltas.sort()
    return deltas


def _meaningful_timed_lines(lines: list[dict[str, Any]]) -> list[tuple[int, int, str]]:
    """提取带有效时间戳与正文的歌词行 [(原始索引, t_ms, 归一化文本), ...]，排除空行、署名行与纯音乐占位句。"""
    out: list[tuple[int, int, str]] = []
    for idx, ln in enumerate(lines):
        if not isinstance(ln, dict):
            continue
        t = ln.get("t")
        if t is None or isinstance(t, bool) or not isinstance(t, (int, float)):
            continue
        txt = str(ln.get("text") or "").strip()
        key = norm(txt)
        if len(key) < 2 or _CREDIT_LINE.match(txt) or _is_pure_music_line(txt):
            continue
        out.append((idx, int(t), key))
    return out


def _aligned_line_pairs(ref_lines: list[dict[str, Any]], other_lines: list[dict[str, Any]]) -> list[tuple[int, int, int]]:
    """按歌词行序做序列配对，返回 [(ref_idx, other_idx, ref_t - other_t), ...]，避开副歌重复行错配。"""
    ref_m = _meaningful_timed_lines(ref_lines)
    oth_m = _meaningful_timed_lines(other_lines)
    if not ref_m or not oth_m:
        return []
    r_keys = [item[2] for item in ref_m]
    o_keys = [item[2] for item in oth_m]
    pairs: list[tuple[int, int, int]] = []
    for tag, i1, i2, j1, j2 in SequenceMatcher(None, r_keys, o_keys, autojunk=False).get_opcodes():
        if tag == "equal":
            for k in range(i2 - i1):
                r_idx, r_t, _ = ref_m[i1 + k]
                o_idx, o_t, _ = oth_m[j1 + k]
                pairs.append((r_idx, o_idx, r_t - o_t))
        elif tag == "replace" and (i2 - i1) == (j2 - j1):
            for k in range(i2 - i1):
                r_idx, r_t, r_k = ref_m[i1 + k]
                o_idx, o_t, o_k = oth_m[j1 + k]
                if SequenceMatcher(None, r_k, o_k, autojunk=False).ratio() >= 0.78:
                    pairs.append((r_idx, o_idx, r_t - o_t))
    return pairs


def _aligned_line_deltas(ref_lines: list[dict[str, Any]], other_lines: list[dict[str, Any]]) -> list[int]:
    """优先使用按句序配对的行开始时间差（ref 减 other，升序）；句数不足 4 句时回退按行文本就近配对。"""
    pairs = _aligned_line_pairs(ref_lines, other_lines)
    if len(pairs) >= 4:
        return sorted(d for _, _, d in pairs)
    return _line_deltas(ref_lines, other_lines)


def _time_shift(
    ref_lines: list[dict[str, Any]],
    other_lines: list[dict[str, Any]],
    *,
    tol: int = 300,
    frac: float = 0.8,
    need: int = 6,
    deltas: list[int] | None = None,
) -> int | None:
    """两份带时间轴的词整体差多少毫秒（other 加上它就对上 ref）。拿两边按序配对的行比开始时间：
    至少 need 行、其中 frac 以上的差落在中位数前后 tol 毫秒内才算数；差得乱（不是同一个版本）返回 None。"""
    eff_deltas = _aligned_line_deltas(ref_lines, other_lines) if deltas is None else deltas
    if len(eff_deltas) < need:
        return None
    shift = eff_deltas[len(eff_deltas) // 2]
    close = sum(1 for d in eff_deltas if abs(d - shift) <= tol)
    if abs(shift) > 5000 or close / len(eff_deltas) < frac:
        return None
    return shift


def _time_relation(a_lines: list[dict[str, Any]], b_lines: list[dict[str, Any]]) -> str:
    """两份同样文字的词是不是同一个版本的时间：same（全曲首尾整体对得上）、differ（差得乱、差 >5s，或后半段发生 >3s 结构漂移）、
    unknown（能按序比对的行不到 4 行，没法比）。"""
    deltas = _aligned_line_deltas(a_lines, b_lines)
    if len(deltas) < 4:
        return "unknown"
    shift = _time_shift(a_lines, b_lines, tol=1500, frac=0.6, need=4, deltas=deltas)
    if shift is None:
        return "differ"
    p10 = deltas[len(deltas) // 10]
    p90 = deltas[(len(deltas) * 9) // 10]
    if abs(p10 - shift) > 3000 or abs(p90 - shift) > 3000:
        return "differ"
    return "same"


def _shift_lines(lines: list[dict[str, Any]], shift: int) -> list[dict[str, Any]]:
    """整体平移带时间轴歌词（含背景和声 bg 项），保持行内逐字相对偏移不变。"""
    if not shift:
        return lines
    out: list[dict[str, Any]] = []
    for ln in lines:
        item = dict(ln)
        if item.get("t") is not None:
            item["t"] = max(0, int(item["t"]) + shift)
        if isinstance(item.get("bg"), list):
            item["bg"] = [
                (b | {"t": max(0, int(b["t"]) + shift)}) if isinstance(b, dict) and b.get("t") is not None else b
                for b in item["bg"]
            ]
        out.append(item)
    return out


def _tight_time_agree(a_lines: list[dict[str, Any]], b_lines: list[dict[str, Any]]) -> bool:
    """两份同样文字的词时间轴是否真正贴近（整体差 <= 800ms 且波动 <= 500ms），用于跨源多数印证。"""
    shift = _time_shift(a_lines, b_lines, tol=500, frac=0.7, need=4)
    return shift is not None and abs(shift) <= 800


def _dur_fit(doc: dict[str, Any] | None) -> int:
    """候选时长与当前曲目真实时长的贴合档：<=0.5s 为 2（极可能是同一母带），<=1.5s 为 1，其余或未知为 0。"""
    if not doc:
        return 0
    diff = doc.get("dur_diff")
    if not isinstance(diff, (int, float)) or isinstance(diff, bool) or diff < 0:
        return 0
    if diff <= 0.5:
        return 2
    if diff <= 1.5:
        return 1
    return 0


def _align_to_local(local_lines: list[dict[str, Any]], ext_lines: list[dict[str, Any]], *, tol: int = 300, frac: float = 0.8, need: int = 6) -> list[dict[str, Any]] | None:
    """曲库自带的词有时间轴时，外面那份的时间要和它对得上才用：差得一致就按中位数把外面那份整体挪过去；对不上返回 None。"""
    shift = _time_shift(local_lines, ext_lines, tol=tol, frac=frac, need=need)
    if shift is None:
        return None
    return _shift_lines(ext_lines, shift)


def _borrow_subs(base_lines: list[dict[str, Any]], sub_lines: list[dict[str, Any]]) -> list[dict[str, Any]] | None:
    """把另一份词里的译文贴到这一份（带逐字的）上。两份的断行常常不一样（一边一行，另一边拆成两行），
    所以不要求每行都对上：先按一字不差的行算出两份整体差多少（放宽到 1.5 秒内、六成的行一致），
    再把每句译文贴给同样文字的那一行；没有同样文字的，贴给开始时间最近（1.5 秒内）的那一行。算不出整体差多少就返回 None。"""
    shift = _time_shift(base_lines, sub_lines, tol=1500, frac=0.6, need=4)
    if shift is None:
        return None
    out = [dict(ln) for ln in base_lines]
    timed = [(i, int(ln["t"])) for i, ln in enumerate(out) if ln.get("t") is not None and str(ln.get("text") or "").strip()]
    for s in sub_lines:
        sub = str(s.get("sub") or "").strip()
        if not sub or s.get("t") is None:
            continue
        at = int(s["t"]) + shift
        key = norm(s.get("text"))
        same = [(abs(t0 - at), i) for i, t0 in timed if not out[i].get("sub") and norm(out[i].get("text")) == key and abs(t0 - at) <= 3000]
        near = same or [(abs(t0 - at), i) for i, t0 in timed if not out[i].get("sub") and abs(t0 - at) <= 1500]
        if near:
            i = min(near)[1]
            if norm(sub) != norm(out[i].get("text")):
                out[i]["sub"] = sub
    return out


def _subs_by_text(base_lines: list[dict[str, Any]], sub_lines: list[dict[str, Any]]) -> list[dict[str, Any]] | None:
    """两份词的时间对不上（多半是另一个版本）时，只把译文借过来：文字一字不差的行才贴，时间用 base 自己的。
    贴上的不到三成就算了，返回 None。"""
    by: dict[str, str] = {}
    for s in sub_lines:
        sub, key = str(s.get("sub") or "").strip(), norm(s.get("text"))
        if sub and key and key not in by:
            by[key] = sub
    out: list[dict[str, Any]] = []
    got = 0
    for ln in base_lines:
        sub = by.get(norm(ln.get("text")))
        if sub and not ln.get("sub") and norm(sub) != norm(ln.get("text")):
            out.append(ln | {"sub": sub})
            got += 1
        else:
            out.append(ln)
    texty = sum(1 for ln in base_lines if norm(ln.get("text")))
    return out if texty and got / texty >= 0.3 else None


LOCAL_JUNK_LINES = 6            # 曲库自带的词不到这么多行（像样的行），又远比外面那份短：当成标签里的垃圾，不拿它把关


def _script_mix(lines: list[dict[str, Any]], key: str = "text") -> tuple[float, float]:
    """这份词里假名占多少、汉字占多少（只数字母和文字）。"""
    s = "".join(norm(ln.get(key)) for ln in lines)
    if not s:
        return 0.0, 0.0
    kana = sum(1 for ch in s if "\u3040" <= ch <= "\u30ff")
    han = sum(1 for ch in s if "\u4e00" <= ch <= "\u9fff")
    return kana / len(s), han / len(s)


def _local_is_translation(local_lines: list[dict[str, Any]], ext_lines: list[dict[str, Any]]) -> bool:
    """曲库自带的「歌词」其实是中文译文（线上 150 首里见到 5 首）：自带的几乎全是汉字、一个假名都没有，
    而外面严格核对过的那份原文不是中文（日文有假名，英文几乎没有汉字）。"""
    l_kana, l_han = _script_mix(local_lines)
    _, e_han = _script_mix(ext_lines)
    return l_kana < 0.02 and l_han >= 0.6 and e_han < 0.5 and sum(1 for ln in local_lines if len(norm(ln.get("text"))) >= 2) >= LOCAL_JUNK_LINES


def _pair_translation(local_lines: list[dict[str, Any]], ext_lines: list[dict[str, Any]]) -> list[dict[str, Any]] | None:
    """自带的是带时间轴的译文、外面的是带时间轴的原文：把两份按行配起来，显示成「原文 + 译文」。时间以自带的为准。
    1. 先按时间配：找一个整体时间差，让七成以上的译文行都能在原文里找到开始时间差不到半秒的行（译文的时间轴多半是照着原文打的）。
       配上了就用原文那份（逐字时间也带着）整体挪到自带的时间上，译文用自带的。
    2. 按时间配不上（多半是另一个版本、现场）：看自带的译文和外面那份自己带的译文是不是同一份，一字不差的行就把原文配上去，
       时间仍用自带的，这时不带逐字。配上的不到一半就算了，返回 None。"""
    loc = [(int(ln["t"]), ln) for ln in local_lines if ln.get("t") is not None and norm(ln.get("text"))]
    ext = [(int(ln["t"]), ln) for ln in ext_lines if ln.get("t") is not None]
    if len(loc) < LOCAL_JUNK_LINES or len(ext) < LOCAL_JUNK_LINES:
        return None
    # 所有「原文行 − 译文行」里 5 秒以内的差，按 0.1 秒分桶，最多的那一桶就是整体时间差
    buckets: dict[int, list[int]] = {}
    for lt, _ in loc:
        for et, _ in ext:
            d = et - lt
            if abs(d) <= 5000:
                buckets.setdefault(round(d / 100), []).append(d)
    if buckets:
        top = max(buckets, key=lambda k: sum(len(buckets.get(k + j, [])) for j in (-2, -1, 0, 1, 2)))
        near = sorted(d for j in (-2, -1, 0, 1, 2) for d in buckets.get(top + j, []))
        shift = near[len(near) // 2]                      # 原文比自带的晚这么多毫秒
        used: set[int] = set()
        pairs: dict[int, dict[str, Any]] = {}           # 原文第几行 → 自带的哪一行
        for lt, lln in loc:
            best = min(((abs(et - shift - lt), i) for i, (et, _) in enumerate(ext) if i not in used), default=None)
            if best and best[0] <= 500:
                used.add(best[1])
                pairs[best[1]] = lln
        if len(pairs) / len(loc) >= 0.7:
            out: list[dict[str, Any]] = []
            for i, (et, eln) in enumerate(ext):
                item = eln | {"t": max(0, et - shift)}
                if i in pairs:
                    item["sub"] = str(pairs[i].get("text") or "").strip()
                out.append(item)
            rest = [ln for ln in ext_lines if ln.get("t") is None]
            return out + rest
    by_sub: dict[str, str] = {}
    for _, eln in ext:
        key = norm(eln.get("sub"))
        if key and key not in by_sub and str(eln.get("text") or "").strip():
            by_sub[key] = str(eln["text"]).strip()
    mapped = [({"t": lt, "text": by_sub[norm(lln.get("text"))], "sub": str(lln.get("text") or "").strip()} if norm(lln.get("text")) in by_sub else lln) for lt, lln in loc]
    hit = sum(1 for m in mapped if m.get("sub"))
    return mapped if hit / len(loc) >= 0.5 else None


def upgrade_local_lyrics(local: dict[str, Any], ext: dict[str, Any] | None) -> dict[str, Any] | None:
    """曲库自带了词，外面又聚合出一份：外面那份确实更好、又确实是同一份词时才换，否则返回 None（用自带的）。
    外面那份必须是严格核对过的（没有说明），退一档拿到的不换。分几种情况（阈值按 2026-11-13 线上 60 首实测定）：
    - 自带的只有零星几行（见过只有 1 行的）：当垃圾，用外面的；
    - 不是同一份词：用自带的。例外：自带的其实是中文译文、外面的是原文，就配成「原文 + 译文」（_pair_translation）；
    - 自带的没有时间轴：用外面的；
    - 自带的有时间轴、外面的带逐字或译文：两边同样的行开始时间差得一致，就把外面那份整体挪到自带的时间上用；
      差得乱（多半是另一个版本、另一次录音）：时间还用自带的，只把译文按同样的文字借过来。"""
    if not ext or not ext.get("lines") or not ext.get("synced") or ext.get("note"):
        return None
    l_lines, e_lines = local.get("lines") or [], ext["lines"]
    src = ext.get("source") or "external"
    solid = sum(1 for ln in l_lines if len(norm(ln.get("text"))) >= 4)
    if solid < LOCAL_JUNK_LINES and len(e_lines) >= max(8, 3 * solid):
        return {"synced": True, "lines": e_lines, "source": src}
    if not _same_lyrics(l_lines, e_lines):
        # 文字完全不一样，但自带的其实是中文译文：换成「原文 + 译文」（用户 2026-11-13：「换成原文加译文」）
        if _local_is_translation(l_lines, e_lines):
            if not local.get("synced") or not any(ln.get("t") is not None for ln in l_lines):
                return {"synced": True, "lines": e_lines, "source": src}        # 自带的译文没有时间轴：直接用外面的（它自己带译文就带着）
            paired = _pair_translation(l_lines, e_lines)
            if paired:
                return {"synced": True, "lines": paired, "source": src if any(ln.get("w") for ln in paired) else (local.get("source") or "navidrome")}
        return None
    if not local.get("synced") or not any(ln.get("t") is not None for ln in l_lines):
        return {"synced": True, "lines": e_lines, "source": src}
    if not any(ln.get("w") or ln.get("sub") for ln in e_lines):
        return None
    aligned = _align_to_local(l_lines, e_lines, tol=600, frac=0.7, need=4)      # 行时间是人手打的，本来就有几百毫秒出入
    if aligned:
        return {"synced": True, "lines": aligned, "source": src}
    with_subs = _subs_by_text(l_lines, e_lines)
    return {"synced": True, "lines": with_subs, "source": local.get("source") or "navidrome"} if with_subs else None


def _merge_translations(lines: list[dict[str, Any]], trans_lines: list[dict[str, Any]]) -> list[dict[str, Any]]:
    timed_trans = [x for x in trans_lines if x.get("t") is not None and (x.get("text") or "").strip()]
    if not timed_trans:
        return lines
    out: list[dict[str, Any]] = []
    for ln in lines:
        t = ln.get("t")
        item = {"t": t, "text": ln.get("text") or ""} | {k: ln[k] for k in ("d", "w", "duet", "bg", "sub") if k in ln}
        if t is not None and item["text"].strip() and not item.get("sub"):
            nearest = min(timed_trans, key=lambda x: abs(int(x["t"]) - int(t)))
            if abs(int(nearest["t"]) - int(t)) <= 500:
                sub = str(nearest["text"]).strip()
                if sub and norm(sub) != norm(item["text"]) and sub not in ("//", "/"):
                    item["sub"] = sub
        out.append(item)
    return out


_PURE_MUSIC_LINE = re.compile(r"(?i)纯音乐|純音樂|instrumental")


def _is_pure_music_line(text: str) -> bool:
    """「纯音乐，请欣赏」「此歌曲为没有填词的纯音乐，请您欣赏」这类占位句。"""
    key = norm(text)
    return key in PURE_MUSIC_TEXTS or (bool(_PURE_MUSIC_LINE.search(text)) and len(key) <= 24)


def _is_meaningful_lyrics(lines: list[dict[str, Any]]) -> bool:
    """有真歌词才算：署名行（作曲：xx）和纯音乐占位句不算，纯音乐的词常常就是这两样拼起来的。"""
    texts = [str(ln.get("text") or "").strip() for ln in lines if str(ln.get("text") or "").strip()]
    return any(not _CREDIT_LINE.match(t) and not _is_pure_music_line(t) for t in texts)


def parse_yrc_text(raw: str) -> dict[str, Any] | None:
    """解析网易云 YRC 逐字时间轴（绝对毫秒，兼顾头部 [offset:±ms] 整体偏移）。每行除了开始时间，还留下这一行唱多久（d）和逐字时间
    （w：[[相对这一行开头的毫秒, 这个字唱多久, 字], ...]），界面按真实的逐字时间跟唱。"""
    if not raw or len(raw) > 200_000:
        return None
    lines: list[dict[str, Any]] = []
    offset_ms = 0
    for row in raw.splitlines():
        s = row.strip()
        if not s or s.startswith("{"):
            continue
        off_m = music.LRC_OFFSET_RE.match(s)
        if off_m:
            offset_ms = max(-music.LRC_OFFSET_LIMIT_MS, min(music.LRC_OFFSET_LIMIT_MS, int(off_m.group(1))))
            continue
        m = YRC_LINE_RE.match(s)
        if not m:
            continue
        start = int(m.group(1))
        body = m.group(3)
        markers = list(YRC_WORD_RE.finditer(body))
        words: list[list[Any]] = []
        if markers:
            parts: list[str] = []
            for idx, mk in enumerate(markers):
                end_pos = markers[idx + 1].start() if idx + 1 < len(markers) else len(body)
                piece = body[mk.end() : end_pos]
                parts.append(piece)
                if piece:
                    words.append([max(0, int(mk.group(1)) - start), max(0, int(mk.group(2))), piece])
            text = "".join(parts).strip()
        else:
            text = YRC_WORD_RE.sub("", body).strip()
        if text and not music.LRC_META_RE.match(f"[{text}]"):
            item: dict[str, Any] = {"t": start, "text": text}
            # 逐字时间只在拼回去和整行一字不差时才留（否则界面上字和时间对不上）
            if 1 < len(words) <= MAX_WORDS_PER_LINE and "".join(w[2] for w in words).strip() == text:
                words[0][2] = words[0][2].lstrip()
                words[-1][2] = words[-1][2].rstrip()
                item["d"] = max(0, int(m.group(2)))
                item["w"] = words
            lines.append(item)
    if len(lines) < 2:
        return None
    lines.sort(key=lambda x: int(x["t"]))
    return {"synced": True, "lines": _shift_lines(lines, -offset_ms)}


def _reconcile_netease_yrc_with_lrc(
    yrc_doc: dict[str, Any],
    lrc_doc: dict[str, Any],
) -> tuple[dict[str, Any], bool, int, bool, int]:
    """同一网易云曲目同时存在 YRC 与同步 LRC 时，按全曲序对齐对账，纠正 YRC 错版/异母带整体偏移与单句严重漂移。
    返回 (最终词典, 是否采用 YRC, 已施加平移毫秒, 是否有单句被修正, lrc减yrc中位数)。"""
    y_lines = [dict(ln) for ln in yrc_doc["lines"]]
    l_lines = lrc_doc["lines"]
    pairs = _aligned_line_pairs(l_lines, y_lines)
    if len(pairs) < 4:
        return yrc_doc, True, 0, False, 0

    ds = sorted(d for _, _, d in pairs)
    med = ds[len(ds) // 2]
    mad = sorted(abs(d - med) for d in ds)[len(ds) // 2]
    inlier_frac = sum(1 for d in ds if abs(d - med) <= 900) / len(ds)

    if mad > 550 or inlier_frac < 0.70:
        return lrc_doc, False, 0, False, med

    pending_fixes: dict[int, int] = {}
    if abs(med) >= 1000:
        applied_shift = med
        work_lines = _shift_lines(y_lines, applied_shift)
        for l_idx, y_idx, d in pairs:
            if abs(d - med) > 1200 and l_lines[l_idx].get("t") is not None:
                pending_fixes[y_idx] = max(0, int(l_lines[l_idx]["t"]))
    else:
        applied_shift = 0
        work_lines = y_lines
        for l_idx, y_idx, d in pairs:
            if abs(d - med) > 2500 and l_lines[l_idx].get("t") is not None:
                pending_fixes[y_idx] = max(0, int(l_lines[l_idx]["t"]) - med)

    repaired_any = False
    if pending_fixes:
        ref_times: list[int | None] = [
            pending_fixes[i] if i in pending_fixes else (int(ln["t"]) if ln.get("t") is not None else None)
            for i, ln in enumerate(work_lines)
        ]
        prev_t: int | None = None
        for i, ln in enumerate(work_lines):
            if i in pending_fixes:
                target_t = pending_fixes[i]
                next_t = next((t for t in ref_times[i + 1 :] if t is not None), None)
                if (prev_t is None or prev_t <= target_t) and (next_t is None or target_t <= next_t):
                    work_lines[i] = {"t": target_t, "text": str(ln.get("text") or "")}
                    repaired_any = True
            cur_t = work_lines[i].get("t")
            if cur_t is not None:
                prev_t = int(cur_t)

    return {"synced": True, "lines": work_lines}, True, applied_shift, repaired_any, med


def parse_netease_lyrics(payload: dict[str, Any]) -> dict[str, Any] | None:
    """解析网易云 /api/song/lyric 或同机 /cloud-lyrics 返回的 JSON（支持 YRC、LRC 同源对账纠偏与对照译文）。"""
    if not isinstance(payload, dict) or payload.get("nolyric") or payload.get("pureMusic"):
        return None
    raw_lyric = lambda k: str((payload.get(k) or {}).get("lyric") or "") if isinstance(payload.get(k), dict) else ""
    yrc_doc = parse_yrc_text(raw_lyric("yrc"))
    if yrc_doc is not None and not _is_meaningful_lyrics(yrc_doc["lines"]):
        yrc_doc = None
    lrc_txt = raw_lyric("lrc")
    lrc_doc = music.parse_lrc_text([lrc_txt]) if lrc_txt.strip() else None
    if lrc_doc is not None and not _is_meaningful_lyrics(lrc_doc["lines"]):
        lrc_doc = None

    used_yrc = yrc_doc is not None
    applied_shift = 0
    repaired_any = False
    lrc_med_shift = 0
    if yrc_doc is not None and lrc_doc is not None and lrc_doc.get("synced"):
        parsed, used_yrc, applied_shift, repaired_any, lrc_med_shift = _reconcile_netease_yrc_with_lrc(yrc_doc, lrc_doc)
    else:
        parsed = yrc_doc if yrc_doc is not None else lrc_doc
    if parsed is None or not _is_meaningful_lyrics(parsed["lines"]):
        return None

    if parsed["synced"]:
        if used_yrc and applied_shift:
            tkeys: tuple[str, ...] = ("tlyric", "ytlrc")
        elif used_yrc:
            tkeys = ("ytlrc", "tlyric")
        else:
            tkeys = ("tlyric", "ytlrc")
        for idx, tkey in enumerate(tkeys):
            tr_raw = raw_lyric(tkey)
            if not tr_raw.strip():
                continue
            tr_parsed = music.parse_lrc_text([tr_raw])
            if not (tr_parsed["synced"] and tr_parsed["lines"]):
                continue
            tr_lines = tr_parsed["lines"]
            if used_yrc and tkey == "ytlrc" and applied_shift:
                tr_lines = _shift_lines(tr_lines, applied_shift)
            elif used_yrc and tkey == "tlyric" and not applied_shift and abs(lrc_med_shift) > 400:
                tr_lines = _shift_lines(tr_lines, -lrc_med_shift)
            parsed = {"synced": True, "lines": _merge_translations(parsed["lines"], tr_lines)}
            need_backfill = (applied_shift != 0 or repaired_any) and idx == 0 and any(
                isinstance(ln, dict)
                and ln.get("t") is not None
                and str(ln.get("text") or "").strip()
                and not _CREDIT_LINE.match(str(ln.get("text") or ""))
                and not _is_pure_music_line(str(ln.get("text") or ""))
                and not ln.get("sub")
                for ln in parsed["lines"]
            )
            if not need_backfill:
                break
    return parsed


def _lyric_quality(doc: dict[str, Any] | None, artist_rank: int = 0) -> tuple[int, int, int, int, int]:
    if not doc or not doc.get("lines"):
        return (-1, 0, 0, 0, 0)
    has_sub = 1 if any(ln.get("sub") for ln in doc["lines"]) else 0
    has_words = 1 if any(ln.get("w") for ln in doc["lines"]) else 0
    return (1 if doc.get("synced") else 0, artist_rank, has_sub, has_words, min(len(doc["lines"]), 200))


def _line_words(text: str, start: int, raw_words: Any) -> list[list[Any]] | None:
    """歌词网关给的逐字时间（每个字有绝对的起止毫秒）转成行里的 w：[[相对行首的毫秒, 唱多久, 字], ...]。
    网关的字里常常不带词与词之间的空格（「夕立 あぁ」给的是「夕立」「あぁ」）：按整行的文字把空格补到前一个字后面。
    字和整行对不上（多了、少了、顺序不对）就不要，返回 None。"""
    if not isinstance(raw_words, list) or len(raw_words) > 400:
        return None
    out: list[list[Any]] = []
    pos = 0
    for w in raw_words:
        if not isinstance(w, dict):
            return None
        core = str(w.get("text") or "").strip()
        if not core:
            continue
        i = text.find(core, pos)
        if i < 0 or text[pos:i].strip():
            return None
        if i > pos and out:
            out[-1][2] += text[pos:i]
        try:
            ws, we = int(w["startMilliseconds"]), int(w["endMilliseconds"])
        except (KeyError, TypeError, ValueError):
            return None
        out.append([max(0, ws - start), max(0, we - ws), core])
        pos = i + len(core)
    if text[pos:].strip() or not 1 < len(out) <= MAX_WORDS_PER_LINE:
        return None
    return out


def _nd_line(ln: dict[str, Any], timed: bool) -> dict[str, Any]:
    text = str(ln.get("text") or "").strip()
    if not timed or ln.get("startMilliseconds") is None:
        return {"t": None, "text": text}
    start = int(ln["startMilliseconds"])
    item: dict[str, Any] = {"t": start, "text": text}
    words = _line_words(text, start, ln.get("words")) if ln.get("words") else None
    if words:
        end = ln.get("endMilliseconds")
        item["d"] = max(0, int(end) - start) if end is not None else words[-1][0] + words[-1][1]
        item["w"] = words
    return item


def _has_words(doc: dict[str, Any] | None) -> bool:
    return bool(doc) and any(ln.get("w") for ln in doc.get("lines") or [])


def _handwritten_doc(docs: list[dict[str, Any]]) -> dict[str, Any] | None:
    """候选里的非空手写词（虹夏或用户写入，任意语言均优先保护）。"""
    for doc in docs:
        if not isinstance(doc, dict) or doc.get("source") not in ("nijika", "user"):
            continue
        lines = doc.get("lines") or []
        if any(isinstance(ln, dict) and str(ln.get("text") or "").strip() for ln in lines):
            return doc
    return None


def _coverage(doc: dict[str, Any], key: str) -> float:
    """这份词里多大比例的行带逐字时间（key="w"）或译文（key="sub"）。"""
    lines = [ln for ln in doc.get("lines") or [] if str(ln.get("text") or "").strip()]
    return sum(1 for ln in lines if ln.get(key)) / len(lines) if lines else 0.0


def _doc_anchor(doc: dict[str, Any]) -> tuple[int, int]:
    return (1 if doc.get("same_provider") else 0, _dur_fit(doc))


def _verified_word_shift(best: dict[str, Any], cand: dict[str, Any], solid_best: int) -> tuple[bool, int | None]:
    """当基准词（best）比逐字候选更有音源可信度时，校验候选能否通过全曲一致平移安全对齐回 best。"""
    deltas = _aligned_line_deltas(best["lines"], cand["lines"])
    shift = _time_shift(best["lines"], cand["lines"], tol=750, frac=0.72, need=4, deltas=deltas)
    min_need = max(4, int(solid_best * 0.20))
    if shift is None or len(deltas) < min_need:
        return False, None
    p10 = deltas[len(deltas) // 10]
    p90 = deltas[(len(deltas) * 9) // 10]
    if abs(p10 - shift) > 1200 or abs(p90 - shift) > 1200:
        return False, None
    return True, shift


def combine_words_and_subs(best: dict[str, Any], docs: list[dict[str, Any]]) -> dict[str, Any]:
    """聚合择优。手写词（source in nijika/user 且非空）一律优先保留，不被自动来源盖掉。"""
    chosen = _handwritten_doc([best, *docs])
    if chosen is not None:
        return chosen
    if not best.get("synced") or best.get("basis"):
        return best
    pool = [best] + [d for d in docs if d is not best and d.get("source") != "nijika" and d.get("synced") and not d.get("basis")
                     and _same_lyrics(best["lines"], d["lines"])
                     and _time_relation(best["lines"], d["lines"]) != "differ"]       # 时间和 best 明显对不上的是另一个版本：不拿来做底，也不借它的译文
    best_anchor = _doc_anchor(best)
    solid_best = len(_meaningful_timed_lines(best["lines"]))
    aligned_shifts: dict[int, int | None] = {}
    if _coverage(best, "w") >= 0.7 and not any(_doc_anchor(d) > best_anchor and _coverage(d, "w") >= 0.7 for d in pool):
        base = best
    else:
        word_pool: list[dict[str, Any]] = [best]
        for d in pool:
            if d is best:
                continue
            if best_anchor > _doc_anchor(d):
                ok_shift, shift_val = _verified_word_shift(best, d, solid_best)
                if not ok_shift:
                    continue
                aligned_shifts[id(d)] = shift_val
            word_pool.append(d)
        base = max(word_pool, key=lambda d: (round(_coverage(d, "w"), 2), d is best))
        if _coverage(base, "w") < 0.3:
            base = best                                   # 零星几行有逐字不算数，还是用最靠得住的那份
    lines = base["lines"]
    # 借用另一源的逐字底本时：若 best 本身是同音源直取或时长明显更贴合当前音频，按中位数差值把逐字时间轴对齐回 best，
    # 既保留逐字表现力，又不把同源准确时间轴换成另一母带的微妙偏移。
    if base is not best and id(base) in aligned_shifts:
        shift = aligned_shifts[id(base)]
        if shift is not None and abs(shift) >= 100:
            lines = _shift_lines(lines, shift)
    if _coverage(base, "sub") < 0.3:
        donors = sorted((d for d in pool if d is not base and _coverage(d, "sub") >= 0.3), key=lambda d: _coverage(d, "sub"), reverse=True)
        for donor in donors:
            borrowed = _borrow_subs(lines, donor["lines"])
            if borrowed is not None:
                lines = borrowed
                break
    if base is best and lines is best["lines"]:
        return best
    return {"synced": True, "lines": lines, "source": base.get("source") or "external"}
