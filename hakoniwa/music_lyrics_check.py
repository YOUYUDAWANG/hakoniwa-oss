"""歌词核对：让模型判断找到的每一份歌词是不是这首歌的原文（2026-11-16）。

设计约定：「还有歌词现在也经常不对，让ai也介入到检验歌词找歌词环节吧」（年轮 ref）。
判断出自模型（ref：凡是算作在判断的地方都要调模型，程序只备料、校验、守边界）：
- 程序备料：歌名、歌手、专辑、时长，曲库里缓存着的这首歌的资料（music_lore，只读缓存、不联网），
  以及各来源找到的每一份词。文字相同的几份归成一组（同一份词只是来源不同），每组给模型看来源、行数、
  最后一句的时间和开头、中段的几句。
- 模型回：每组是不是这首歌的原文（this_song / other_song / translation / romaji / unsure）、一句理由、
  推荐哪一组；一组都不对时，给最多两组该换什么歌名歌手去搜（比如翻唱的原曲名和原唱、正式的日文歌名）。
- 程序校验格式（组号要存在、推荐的必须是判成 this_song 的那组、搜索词有长度上限），结果按「这几份候选」记进
  music_lyrics_check，候选没变就不再问。
- 边界：用户自己挑的（source=user）和虹夏写的不经这里，模型的判断不推翻用户的选择（ref「我自己挑就行」）。
  模型没开、额度用完、没接上：照原来的规则择优，不挡歌词显示。
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
import unicodedata
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any

log = logging.getLogger(__name__)

PURPOSE_AUTO = "music.lyrics_check"     # 自动择优时核对（后台，算在每日上限里）
PURPOSE_PICK = "music.lyrics_pick"      # 用户打开「换一份歌词」时核对（他在等，算亲自发起）
VERDICTS = ("this_song", "other_song", "translation", "romaji", "unsure")
BAD_VERDICTS = frozenset({"other_song", "translation", "romaji"})
VERDICT_NAMES = {"this_song": "是这首", "other_song": "像是别的歌", "translation": "是译文", "romaji": "是罗马音", "unsure": "拿不准"}
MAX_GROUPS = 12         # 一次最多给模型看几组（优先保留带时间轴与高匹配度候选，不再机械按顺序截 8 组）
LYRICS_MAX_CHARS = 6000 # 每组给出完整歌词（最多 6000 字）
LINE_MAX = 240
WHY_MAX = 200
NOTE_MAX = 200
SEARCH_MAX = 2
FIELD_MAX = 100

SYSTEM = """你在替用户核对听歌页的歌词。用户在听一首歌，程序从几个歌词来源找来了几份词，文字一样的已经归成一组。
你要判断每一组是不是「这首歌的原文歌词」：
- this_song：就是这首歌的词。翻唱、现场、另一个版本用原曲的词也算 this_song（文字对就行，时间轴差几秒用户自己会调）。
  注意：如果当前曲目标明是 Instrumental / カラオケ / Off Vocal / 伴奏，它没有演唱歌词，人声版歌词应判 other_song 且 pick 写 null。
- other_song：是另一首歌的词（同名的别的歌、曲库标签里贴错的词、内容和这首歌对不上）。
- translation：是这首歌的译文（比如日文歌只有中文翻译），不是原文。原文带译文对照的不算，算 this_song。
- romaji：只有罗马音转写，不是原文。
- unsure：你确实判断不了。
依据：歌名、歌手、专辑和资料；每个来源标注的歌名与歌手（「它标的是《…》…」）以及开头「歌名 - 歌手」「作词/作曲」行是极强证据；再结合你对这首歌的了解。
若某组来源明确标着另一首歌名（即使同属同一歌手），应判 other_song，绝不要凭模糊记忆强行把别首歌名认成本曲，也不要推翻多个来源一致标对歌名与歌手的候选。
不认识这首歌时，看歌词内容和歌名、语种是否说得通；看不出来就写 unsure，不要猜成 other_song。
时间：「最后一句」比歌曲时长晚很多，多半是更长的另一个版本；明显短很多可能是 TV size。这只影响选哪组，不改变 this_song 的判断。
然后从判成 this_song 的组里推荐一组给用户（优先：原文完整、跟唱时间和这一版时长对得上、带逐字或译文）；没有就写 null。
当所有组都不是 this_song，或者现有的 this_song 只有 TV size / 残缺 / 无时间轴版本、换个歌名或歌手可能搜到更完整的带时间轴歌词时，
写最多两组值得再去搜的歌名和歌手（例如翻唱的原曲名和原唱、正式的日文歌名、作曲者名义），没有把握就不写。
只回一个 JSON，不要别的字：
{"groups": {"A": {"verdict": "this_song", "why": "一句简明理由（不超过 120 字）"}, ...}, "pick": "A", "search": [{"title": "...", "artist": "..."}], "note": "给用户看的一句话（不超过 120 字）"}"""


class CheckError(Exception):
    """模型没接上、没按格式回：这一次不核对，照原来的规则。"""


@dataclass
class Checker:
    """resolve_lyrics 用的核对器。cfg 是 brain.llm.Config；interactive=True 时按用户亲自发起记账。"""
    cfg: Any
    transport: Any = None
    interactive: bool = False

    @property
    def ready(self) -> bool:
        return bool(getattr(self.cfg, "ready", False))


def _norm(text: Any) -> str:
    s = unicodedata.normalize("NFKC", str(text or "")).casefold()
    return "".join(ch for ch in s if ch.isalnum())


def _clip(text: Any, n: int) -> str:
    s = re.sub(r"\s+", " ", str(text or "")).strip()
    return s if len(s) <= n else s[: n - 1] + "…"


def doc_key(doc: dict[str, Any]) -> str:
    """一份词的指纹（只看文字和时间），和「换一份歌词」里的候选编号同一个算法。"""
    blob = json.dumps(doc.get("lines") or [], ensure_ascii=False, sort_keys=True)
    return hashlib.sha1(blob.encode("utf-8")).hexdigest()[:12]


def group_docs(docs: list[dict[str, Any]], same: Any) -> list[list[dict[str, Any]]]:
    """文字一样的几份归成一组（same(a_lines, b_lines) 判同一份词）。组的顺序按第一次出现的先后。"""
    groups: list[list[dict[str, Any]]] = []
    for d in docs:
        if not d or not d.get("lines"):
            continue
        for g in groups:
            if same(g[0]["lines"], d["lines"]):
                g.append(d)
                break
        else:
            groups.append([d])
    return groups


def candidates_key(groups: list[list[dict[str, Any]]]) -> str:
    """这一批候选的指纹：候选没变（同样几份词）就复用上次的判断。"""
    keys = sorted(doc_key(d) for g in groups for d in g)
    return hashlib.sha1("|".join(keys).encode()).hexdigest()[:16]


def _label(i: int) -> str:
    return chr(ord("A") + i)


def _sung(doc: dict[str, Any]) -> list[dict[str, Any]]:
    return [ln for ln in (doc.get("lines") or []) if isinstance(ln, dict) and str(ln.get("text") or "").strip()]


def _describe_group(label: str, group: list[dict[str, Any]], duration: float, source_names: dict[str, str]) -> str:
    rep = max(group, key=lambda d: len(_sung(d)))
    sung = _sung(rep)
    froms = []
    for d in group:
        src = str(d.get("source") or "")
        bits = [source_names.get(src, src or "其他")]
        if d.get("match_title") or d.get("match_artist"):
            bits.append(f"它标的是《{_clip(d.get('match_title'), 50)}》{_clip(d.get('match_artist'), 50)}")
        if d.get("basis") == "title":
            bits.append("只按歌名找到的")
        elif d.get("basis") == "artist":
            bits.append("同歌手另一个版本")
        froms.append("，".join(bits))
    last = max((int(ln["t"]) for ln in sung if isinstance(ln.get("t"), (int, float))), default=None)
    timing = "不带时间轴"
    if any(d.get("synced") for d in group) and last is not None:
        timing = f"带时间轴，最后一句在 {last / 1000:.0f} 秒" + (f"（歌曲 {duration:.0f} 秒）" if duration > 0 else "")
    has_sub = any(ln.get("sub") for d in group for ln in _sung(d))
    full_lines: list[str] = []
    used = 0
    for ln in sung:
        row = _clip(ln.get("text"), LINE_MAX) + (f"　〔译：{_clip(ln.get('sub'), 80)}〕" if ln.get("sub") else "")
        if used + len(row) + 1 > LYRICS_MAX_CHARS and full_lines:
            full_lines.append("…（后续省略）")
            break
        full_lines.append(row)
        used += len(row) + 1
    parts = [f"【{label}】来源：{'；'.join(froms)}", f"共 {len(sung)} 句，{timing}" + ("，带中文译文" if has_sub else "")]
    parts.append("歌词正文：\n" + "\n".join(full_lines))
    return "\n".join(parts)


def build_prompt(song: dict[str, Any], groups: list[list[dict[str, Any]]], lore: str, source_names: dict[str, str]) -> str:
    info = {"歌名": song.get("title"), "歌手": song.get("artist"), "专辑": song.get("album")}
    if song.get("raw_title") and song.get("raw_title") != song.get("title"):
        info["原标题"] = song.get("raw_title")
    dur = float(song.get("duration") or 0)
    head = "这首歌：" + json.dumps({k: v for k, v in info.items() if v}, ensure_ascii=False) + (f"，时长 {dur:.0f} 秒" if dur > 0 else "")
    parts = [head]
    if lore:
        parts.append("这首歌的资料（程序查到的，带出处）：\n" + lore)
    parts.append(f"找到的词（{len(groups)} 组）：" if groups else
                 "各来源一份词都没找到。groups 写 {}，pick 写 null；这首有词的话，在 search 里写值得再去搜的歌名和歌手；纯音乐就不写，note 里说一句。")
    parts.extend(_describe_group(_label(i), g, dur, source_names) for i, g in enumerate(groups))
    return "\n\n".join(parts)


def _first_json(text: str) -> dict[str, Any] | None:
    """模型回的话里第一个带 groups 的 JSON 对象。前后有别的字、包在 ``` 里、中间理由里有花括号都认得。"""
    body = re.sub(r"```(?:json)?", "", text or "")
    dec = json.JSONDecoder()
    for m in re.finditer(r"\{", body):
        try:
            obj, _end = dec.raw_decode(body, m.start())
        except ValueError:
            continue
        if isinstance(obj, dict) and isinstance(obj.get("groups"), dict):
            return obj
    return None


def _group_is_complete_synced(group: list[dict[str, Any]], duration: float) -> bool:
    """这组候选是不是带时间轴且未明显截断（非 TV Size / 残缺 / 纯文本）。"""
    if not any(d.get("synced") for d in group):
        return False
    rep = max(group, key=lambda d: len(_sung(d)))
    sung = _sung(rep)
    if len(sung) < 8:
        return False
    last = max((int(ln["t"]) for ln in sung if isinstance(ln.get("t"), (int, float))), default=None)
    if last is None:
        return False
    if duration > 120 and last / 1000.0 < duration * 0.55:
        return False
    return True


def _prioritize_groups(groups: list[list[dict[str, Any]]], duration: float) -> list[list[dict[str, Any]]]:
    """候选超过 MAX_GROUPS 时优先保留带时间轴、高匹配度（非 fallback basis）与行数更完整的组。"""
    if len(groups) <= MAX_GROUPS:
        return groups
    indexed = list(enumerate(groups))

    def rank(pair: tuple[int, list[dict[str, Any]]]) -> tuple:
        idx, g = pair
        strict = any(not d.get("basis") for d in g)
        synced = any(d.get("synced") for d in g)
        complete = _group_is_complete_synced(g, duration)
        max_lines = max((len(_sung(d)) for d in g), default=0)
        return (complete, synced, strict, min(max_lines, 60), -idx)

    indexed.sort(key=rank, reverse=True)
    return [g for _, g in indexed[:MAX_GROUPS]]


def parse_reply(text: str, labels: list[str], *, complete_labels: set[str] | None = None) -> dict[str, Any]:
    """校验模型的回答。组号只认给过的；推荐的必须是判成 this_song 的那组；搜索词最多两组、有长度上限。
    若没有完整带时间轴的 this_song（如只有 TV Size / 残缺 / 无时间轴，或模型未选出 pick），保留模型的 search 二次搜索建议。"""
    d = _first_json(text)
    if d is None:
        raise CheckError("模型没按格式回")
    groups: dict[str, dict[str, str]] = {}
    for label in labels:
        g = d["groups"].get(label)
        if not isinstance(g, dict):
            groups[label] = {"verdict": "unsure", "why": ""}
            continue
        verdict = str(g.get("verdict") or "").strip()
        groups[label] = {"verdict": verdict if verdict in VERDICTS else "unsure", "why": _clip(g.get("why"), WHY_MAX)}
    if labels and not any(g["verdict"] != "unsure" or g["why"] for g in groups.values()):
        raise CheckError("模型一组都没判")
    pick = d.get("pick")
    pick = pick if isinstance(pick, str) and pick in groups and groups[pick]["verdict"] == "this_song" else None
    del complete_labels  # 只要模型给出了 search 建议就保留（仍受 SEARCH_MAX 约束），不再用启发式静默丢掉
    search: list[dict[str, str]] = []
    for q in d.get("search") or []:
        if not isinstance(q, dict):
            continue
        title, artist = _clip(q.get("title"), FIELD_MAX), _clip(q.get("artist"), FIELD_MAX)
        if title and (title, artist) not in {(x["title"], x["artist"]) for x in search}:
            search.append({"title": title, "artist": artist})
        if len(search) >= SEARCH_MAX:
            break
    return {"groups": groups, "pick": pick, "search": search, "note": _clip(d.get("note"), NOTE_MAX)}


async def ask_model(checker: Checker, song: dict[str, Any], groups: list[list[dict[str, Any]]], lore: str,
                    source_names: dict[str, str]) -> dict[str, Any]:
    """调一次模型核对这几组。没开、额度用完、没接上、没按格式回都抛 CheckError。"""
    from .brain.llm import LLM, LLMError

    if not checker.ready:
        raise CheckError("文字模型还没开")
    dur = float(song.get("duration") or 0)
    groups = _prioritize_groups(groups, dur)
    labels = [_label(i) for i in range(len(groups))]
    complete_labels = {label for label, g in zip(labels, groups) if _group_is_complete_synced(g, dur)}
    prompt = build_prompt(song, groups, lore, source_names)
    model = checker.cfg.model(deep=True)
    llm = LLM(checker.cfg, transport=checker.transport, timeout=90, purpose=PURPOSE_PICK if checker.interactive else PURPOSE_AUTO,
              interactive=checker.interactive)
    messages: list[dict[str, Any]] = [{"role": "user", "content": prompt}]
    try:
        for attempt in range(2):          # 没按格式回就提醒一次再问（线上试跑 16 首里偶尔有 2 首）
            try:
                reply = await llm.chat(model, SYSTEM, messages, [], max_tokens=4096)
            except LLMError as exc:
                raise CheckError(f"文字模型没接上（{_clip(str(exc), 120)}）") from exc
            try:
                out = parse_reply(reply.text, labels, complete_labels=complete_labels)
                break
            except CheckError:
                if attempt:
                    raise
                messages = messages + [{"role": "assistant", "content": reply.text or "（空）"},
                                       {"role": "user", "content": "只回上面要求的那一个 JSON 对象，不要别的字。"}]
    finally:
        await llm.aclose()
    out["model"] = model
    out["docs"] = {label: [doc_key(d) for d in g] for label, g in zip(labels, groups)}
    return out


def verdict_of(result: dict[str, Any] | None, doc: dict[str, Any]) -> tuple[str, str, str]:
    """一份词在这次判断里是哪一组、判成什么、理由。没判过返回 ("", "", "")。"""
    if not result:
        return "", "", ""
    k = doc_key(doc)
    for label, keys in (result.get("docs") or {}).items():
        if k in keys:
            g = (result.get("groups") or {}).get(label) or {}
            return label, str(g.get("verdict") or ""), str(g.get("why") or "")
    return "", "", ""


def is_bad(result: dict[str, Any] | None, doc: dict[str, Any]) -> bool:
    return verdict_of(result, doc)[1] in BAD_VERDICTS


def is_pick(result: dict[str, Any] | None, doc: dict[str, Any]) -> bool:
    label = verdict_of(result, doc)[0]
    return bool(label) and label == (result or {}).get("pick")


async def load(conn: Any, song_id: str) -> dict[str, Any] | None:
    row = await conn.fetchrow("SELECT cands_key, result FROM music_lyrics_check WHERE song_id=$1", song_id)
    if not row:
        return None
    res = row["result"] if not isinstance(row["result"], str) else json.loads(row["result"])
    return res | {"cands_key": row["cands_key"]} if isinstance(res, dict) else None


async def save(conn: Any, song_id: str, cands_key: str, result: dict[str, Any]) -> None:
    body = {k: v for k, v in result.items() if k != "cands_key"}
    await conn.execute(
        """INSERT INTO music_lyrics_check(song_id, cands_key, result, model, checked_at) VALUES ($1, $2, $3, $4, $5)
           ON CONFLICT (song_id) DO UPDATE SET cands_key=EXCLUDED.cands_key, result=EXCLUDED.result, model=EXCLUDED.model,
                                               checked_at=EXCLUDED.checked_at""",
        song_id, cands_key, body, str(result.get("model") or ""), datetime.now(timezone.utc))
