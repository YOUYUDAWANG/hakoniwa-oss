"""按歌曲分镜给出的合格备选挑整组。一个位置只下单一次，角色、画材、画法归原订单。"""

from __future__ import annotations

import itertools
import json
import re
from collections import defaultdict
from dataclasses import dataclass, field

from . import music_cast_catalog as catalog
from .seal import open_if_sealed

CENTERS = ("神情", "关系", "动势", "空间", "物件", "图形", "意象")
SCALES = ("特写", "近景", "中景", "远景", "平面")
FIELDS = ("center", "scale", "motif", "event", "choice")
# 日文曲目偶尔会连标签也写成「空間」「遠景」。只统一枚举，保留原名和画面原文。
_TAG_CHARS = str.maketrans("関關係動勢間圖図遠寫", "关关系动势间图图远写")
# 先写画面，末尾才为历史检索做标记。summary 兼作 motif，不再要求把瞬间改写多遍。
TAGS = {
    "event": "场面短名，同一件事的不同视角共用",
    "center": "选一项 " + "/".join(CENTERS),
    "scale": "选一项 " + "/".join(SCALES),
}
STORY = "有指定角色时，喜欢她们生活在这个世界里的感觉，像电影里偶然截下的一帧。"


def instruction(*, full: bool, story: bool = False) -> str:
    fields = "scene、subject、camera" if full else "scene"
    return ((STORY if story else "")
            + "最想画的放在主案。若有同样动人的另一幕，用截然不同的取景和节奏写进 alternate。画法不变，"
            + f"沿用相同角色原名，只填 {fields}、summary、basis、event、center、scale。没有就省略。")


def _tag(value) -> str:
    return value.strip().translate(_TAG_CHARS) if isinstance(value, str) else ""


def _grams(text: str, size: int = 2) -> frozenset[str]:
    text = re.sub(r"\W+", "", text.casefold())
    return frozenset(text[i:i + size] for i in range(len(text) - size + 1))


@dataclass(frozen=True)
class Shot:
    center: str
    scale: str
    motif: frozenset[str]
    event: frozenset[str] = frozenset()
    # 同一个提案换种措辞仍是一案。主体与位置只用于辨认同时在画的相似画面。
    lead: frozenset[str] = field(default_factory=frozenset, compare=False)
    layout: frozenset[str] = field(default_factory=frozenset, compare=False)

    @classmethod
    def from_text(cls, text: str) -> Shot:
        """旧图没有分类。比对题材和短标题时可以查原文，不能把原文当作创作输入。"""
        grams = _grams(text)
        return cls("", "", grams, grams)

    @classmethod
    def from_doc(cls, doc: dict) -> Shot:
        # 整批直出把原画面装进 board，四张以上先保留 scene，排队后只存加密摘要。
        board = doc.get("board")
        scene = doc.get("scene") or (board.get("scene") if isinstance(board, dict) else "")
        center, scale = _tag(doc.get("center")), _tag(doc.get("scale"))
        return cls(
            center if center in CENTERS else "",
            scale if scale in SCALES else "",
            _grams(str(doc.get("motif") or doc.get("focus") or doc.get("summary") or "")[:90]),
            _grams(str(doc.get("event") or "")[:20]),
            _grams(str(doc.get("lead") or doc.get("motif") or doc.get("summary") or "")[:120]),
            _grams(str(doc.get("layout") or scene or "")[:120], 3),
        )


def overlap(a: Shot, b: Shot) -> float:
    """题材撞车比仅仅用了相同景别更重要。旧图只有瞬间描述时仍能比对。"""
    share = len(a.motif & b.motif) / max(1, min(len(a.motif), len(b.motif)))
    event = len(a.event & b.event) / max(1, min(len(a.event), len(b.event)))
    return (max(2 * share, 1.5 * event)
            + .45 * bool(a.center and a.center == b.center)
            + .25 * bool(a.scale and a.scale == b.scale))


@dataclass
class History:
    layouts: str
    recent: list[Shot]
    affinity: dict[str, float]
    same_song: list[Shot] = field(default_factory=list)
    personalize: bool = False
    pending: list[Shot] = field(default_factory=list)


def _notes(sealer, raw) -> dict:
    try:
        doc = json.loads(open_if_sealed(sealer, raw) or "{}")
    except (TypeError, ValueError):
        return {}
    return doc if isinstance(doc, dict) else {}


def _pending_overlap(a: Shot, b: Shot) -> float:
    # 并发的不同歌不该因为都在描写神情、都用中景就互相挤掉。
    # 同题材，或重心、景别、主体和布局都相似时才复用原有避重分。
    frame = (a.center and a.center == b.center and a.scale and a.scale == b.scale
             and a.lead & b.lead and a.layout & b.layout)
    return overlap(a, b) if frame or a.event & b.event or a.motif & b.motif else 0.0


async def parse_pending(st, material, tickets, parse, raw):
    """分镜回来后再看队列。通过完整校验再在现有分镜票上占位，取消或入队沿用票的生命周期。"""
    slots = (material or {}).get("draft_slots")
    if not slots or material.get("art_form", "classic") == "classic":
        return parse(raw)
    memory = material["selection"]
    rows = await st.pool.fetch("""
        SELECT v.params->'composition'->>'notes' AS notes
          FROM atelier_jobs j JOIN atelier_versions v ON v.id=j.version_id
          JOIN atelier_works w ON w.id=v.work_id
         WHERE j.state IN ('queued','running') AND w.author='song_art'
           AND v.params->'composition'->>'notes' IS NOT NULL
         ORDER BY j.id DESC LIMIT 12""")
    # 读取同进程的其他分镜、选稿、登记三步之间不让出事件循环。
    memory.pending = [Shot.from_doc(d) for r in rows if (d := _notes(st.sealer, r["notes"]))]
    memory.pending.extend(shot for tid, t in tickets.items() if tid not in slots for shot in t.get("shots", ()))
    plan = parse(raw)
    docs = plan.get("ideas", [plan])
    pos = 0
    for tid, count in slots.items():
        if tid in tickets:
            tickets[tid]["shots"] = [Shot.from_doc(d) for d in docs[pos:pos + count] if d.get("center")]
        pos += count
    return plan


async def history(conn, sealer, *, personalize: bool, song_id: str = "") -> History:
    """只读已完成版本。未打分也参与避重。构图取向不从角色、归档和技术瑕疵猜测。"""
    rows = await conn.fetch("""
        SELECT v.params->'composition'->>'notes' AS notes, v.params->'composition'->>'song' AS song,
               i.rating, i.starred_at IS NOT NULL AS liked,
               i.archived_at IS NOT NULL AS hidden, cardinality(i.defect_tags) > 0 AS flawed
          FROM atelier_images i JOIN atelier_versions v ON v.id=i.version_id
          JOIN atelier_works w ON w.id=v.work_id
         WHERE w.author='song_art' AND i.role='result' AND v.params->'composition'->>'notes' IS NOT NULL
         ORDER BY i.id DESC LIMIT 160""")
    layouts, recent, same_song = [], [], []
    votes: dict[str, list[int]] = defaultdict(list)
    for row in rows:
        doc = _notes(sealer, row["notes"])
        if not doc:
            continue
        shot = Shot.from_doc(doc)
        if song_id and row["song"] == song_id and len(same_song) < 6:
            same_song.append(shot)
        if len(recent) < 12:
            recent.append(shot)
            if len(recent) <= 6 and (doc.get("layout") or doc.get("motif")):
                keys = ("center", "scale", "event", "motif") if doc.get("motif") else ("language", "lead", "layout")
                layouts.append(" / ".join(str(doc[k])[:48] for k in keys if doc.get(k)))
        if not personalize or not shot.center or row["hidden"] or row["flawed"]:
            continue
        rating = row["rating"] or 0
        if rating or row["liked"]:
            votes[shot.center].append(1 if rating >= 4 or (not rating and row["liked"]) else -1)
    # 只有反复明确打分的方向才微调，同一构图连续出现仍优先换一换。
    affinity = {k: max(-.4, min(.4, sum(v) / (len(v) + 4))) for k, v in votes.items() if len(v) >= 2}
    return History("；".join(layouts), recent, affinity, same_song, personalize)


def cast_names(subject, members, cast, mix) -> list[str]:
    """备选须沿用原出场人选，包含目录选角、跨作品组合和歌曲自带的角色。"""
    if subject == "mix":
        return [r.ja for key, names in (mix or {}).items() if key in catalog.CAST_CATALOG
                for r in catalog.candidate_pool(catalog.CAST_CATALOG[key], names)]
    if subject in catalog.CAST_CATALOG:
        return [r.ja for r in catalog.candidate_pool(catalog.CAST_CATALOG[subject], members)]
    if cast and subject in ("song", "character"):
        return list(cast.roles_ja)
    if subject in ("nijika", "nijika_cast"):
        return [catalog.NIJIKA.ja, *(cast.roles_ja if subject == "nijika_cast" and cast else ())]
    return []


def only_names(scene: str, names) -> bool:
    """只给了演员名就没有可以沿用的色稿。"""
    return set(re.findall(r"\w+", scene)) <= set(names)


def _choices(doc: dict, *, full: bool, names: list[str] | None) -> list[dict]:
    first = {k: v for k, v in doc.items() if k not in ("alternate", "choice", "scene_pick")}
    alt = doc.get("alternate")
    if names is None or doc.get("form") == "classic":
        return [first]
    alt = dict(alt) if isinstance(alt, dict) else {}
    for item in (first, alt):
        for key in ("center", "scale"):
            if key in item:
                item[key] = _tag(item[key])
    if not alt:
        return [first]
    # 新协议只选择画面本身。兼容旧的四段分镜与只有一句 idea 的待办。
    direction = ("language", "lead", "layout", "focus")
    legacy = any(first.get(k) for k in direction) if full else not first.get("scene")
    fields = ("summary", "subject", "scene", "camera") if full else (("idea",) if legacy else ("summary", "scene"))
    fields += ("basis", "center", "scale")
    if legacy:
        fields += (*direction, "motif") if full else ("motif",)
    else:
        fields += ("event",)
    for item in (first, alt):
        if not all(isinstance(item.get(k), str) and item[k].strip() for k in fields):
            return [first]
        if item["center"] not in CENTERS or item["scale"] not in SCALES:
            return [first]
    # 两案必须同一阵容。备选不得改写画法、风格、资料、引用和领图位置。
    if any(alt.get(k, first.get(k)) != first.get(k) for k in ("form", "style_key", "characters", "refs")):
        return [first]
    key = "subject" if full else ("idea" if legacy else "scene")
    actors = [*first["characters"], *names] if isinstance(first.get("characters"), list) else names
    actors = {n for n in actors if isinstance(n, str) and n}
    if any((n in first[key]) != (n in alt[key]) for n in actors):
        return [first]
    if full and not legacy and any(n in alt["scene"] and n not in first[key] for n in actors):
        return [first]
    if (not full or not legacy) and only_names(alt["idea" if legacy else "scene"], actors):
        return [first]
    if Shot.from_doc(first) == Shot.from_doc(alt):
        return [first]
    if legacy:
        fields += tuple(k for k in (*direction, "event") if k not in fields and isinstance(alt.get(k), str))
    shared = {k: v for k, v in first.items() if k in ("form", "skip", "style", "style_key", "characters", "refs")}
    return [first, {**shared, **{k: alt[k] for k in fields}}]


def choose(docs: list[dict], memory: History | None, *, full: bool, casts: list[list[str] | None]) -> list[dict]:
    """每槽至多两案、全批至多九槽。一次比较整批，避免先到先占用最好的构思。"""
    if not docs or len(docs) > 9 or not all(isinstance(d, dict) for d in docs) or len(docs) != len(casts):
        return docs
    memory = memory or History("", [], {})
    choices = [_choices(doc, full=full, names=names) for doc, names in zip(docs, casts, strict=True)]
    if all(len(c) == 1 for c in choices):
        return [dict(c[0], choice="1/1") if c[0].get("center") in CENTERS and names is not None else c[0]
                for c, names in zip(choices, casts, strict=True)]
    shots = [[Shot.from_doc(d) for d in row] for row in choices]

    def value(shot: Shot) -> float:
        repeats = max((overlap(shot, prev) * (1 - i / 15) for i, prev in enumerate(memory.recent)), default=0)
        same = max((overlap(shot, prev) for prev in memory.same_song), default=0)
        live = max((_pending_overlap(shot, prev) for prev in memory.pending), default=0)
        return memory.affinity.get(shot.center, 0) - max(repeats, same, live)

    # 首选优势只算一次。仅旧协议曾在两案完成后另传一次排序。
    scores = [[value(s) for s in group] for group in shots]
    for doc, names, row, points in zip(docs, casts, choices, scores, strict=True):
        if len(row) == 2:
            prefer_alt = (memory.personalize and names and doc.get("scene_pick") == "alternate"
                          and all(isinstance(d.get("focus"), str) and d["focus"].strip() for d in row))
            points[0 if prefer_alt else 1] -= .25

    conflicts = {
        (i, j): [[overlap(a, b) for b in shots[j]] for a in shots[i]]
        for i, j in itertools.combinations(range(len(shots)), 2)
    }

    def total(order):
        return sum(scores[i][j] for i, j in enumerate(order)) - sum(
            matrix[order[i]][order[j]] for (i, j), matrix in conflicts.items()
        )

    best = max(itertools.product(*(range(len(row)) for row in choices)), key=total)
    return [dict(row[j], choice=f"{j + 1}/{len(row)}") for row, j in zip(choices, best, strict=True)]
