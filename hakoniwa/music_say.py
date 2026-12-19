"""虹夏听歌时开口（2026-11-10，方案「虹夏音乐与选项」第 3 步）。

五种时机：连切三首、这首这周听了很多次、前前后后听了很多次、第一次放某首、用户点了「说说这首」。
程序管的只有「值不值得去问她」和把关；说什么、给什么选项由模型定（年轮 ref：她的判断和话都要出自模型）。
- 值不值得：时机成不成立（choose）、这一类该不该闭嘴（offers.quiet）。不成立就不调模型，所以不是每首歌都花一次调用。
- 把关：话有长度上限；选项只能是这一类允许的、登记过的动作；模型回「不说」就不说。
- 依据：给她的材料是听歌记录、歌的资料、歌词开头，以及这首歌的全貌（music_talk：他以前说过的原话、她以前说过的话、
  music_lore 查证过的背景资料）。带出处的背景资料可以当事实讲并说出处；她自己记得的歌曲背景可以说，但要说明是印象。
- 话的长度：2026-11-11 起从 60 字放宽到 95 字左右（接歌那句话的上限不变，仍在 music_picks）；讲不完点「接着聊」在对话里展开。"""

from __future__ import annotations

import json
import re
from datetime import datetime, timezone
from typing import Any

from . import music_history, music_talk, offers
from .brain.llm import LLM, Config, LLMError
from .config import owner_name
from .music_picks import PickError, actions_text, background, persona

LINE_ASK = 180         # W3-9：放宽听歌伴随说话字数，不再 95 字截断
LINE_MAX = 240
LYRICS_MAX_CHARS = 6000
REPEAT_AT = 3          # 这首歌七天内听完这么多次，算「听了很多次」
MANY_LIBRARY = 8       # 曲库里所有设备合计播放这么多次，算「前前后后听了很多次」
MANY_HAKONIWA = 5      # 或者在箱庭里放过这么多次。两个数都能在 settings 里调：music.many.library / music.many.hakoniwa
MANY_QUIET_DAYS = 30   # 同一首「听了很多次」的话隔这么久才再说
FIRST_LIBRARY_PLAYS = 1   # 曲库的播放次数不超过这个、箱庭里也没放过，算「第一次放」

KINDS: dict[str, dict[str, Any]] = {
    "music.skips": {
        "allowed": ("music.steer",),
        "task": "他刚才连着切掉了三首歌（见「最近放过的」最上面几条）。你觉得他这会儿想听什么？跟他说一句，问问是不是想换个方向，"
                "并给两三个你判断他可能想要的方向当选项（music.steer，每个 arg 写一个具体的方向）。方向要来自你对他和他听歌记录的判断，不要给「随便」「都行」这种。",
    },
    "music.repeat": {
        "allowed": ("music.queue_album", "music.steer", "music.star"),
        "task": "正在放的这首，他这周已经听完好几次了（次数见下）。说一句你具体注意到的东西，不要只是复述次数；有带出处的背景资料、或他以前说过关于这首的原话，可以带上一件（背景要说出处）。可以给选项：把同专辑的排上、按相近方向再来几首，或还没收藏时顺手收藏。",
    },
    "music.many": {
        "allowed": (),          # 她只是说一句，不带按钮（2026-11-12）；想接着聊点「接着聊」
        "task": "正在放的这首，他前前后后已经听了很多次了（次数见下）。挑一件他多半不知道的事讲：优先用「查到的背景资料」里带出处的事，讲的时候说出出处的名字（比如「维基百科上写…」）；"
                "资料里没有就老实说是你的印象，或者讲你注意到的他和这首歌之间的事。「你以前对这首说过的话」里讲过的点不要重复；他以前说过关于这首的原话，相关的话可以逐字呼应。"
                "这句只是说给他听的，不用给选项。",
    },
    "music.first": {
        "allowed": (),
        "task": "正在放的这首，他是第一次听（箱庭里没放过，曲库里也几乎没有播放记录）。用一句话介绍它，让他知道在听的是什么（有带出处的背景资料可以带一件，要说出处）。这句只是说给他听的，不用给选项。",
    },
    "music.about": {
        "allowed": (),
        "task": "他点了「说说这首」，想听你对正在放的这首歌怎么看。说你自己的想法：这首歌本身、它和他最近在听的东西的关系、或者你注意到的他和这首歌之间的事；"
                "也可以讲一件查到的背景（要说出处）或呼应他以前对这首说过的话，已经讲过的点不重复。不用给选项。",
    },
}

FORMAT = """要求：
- 写给他看，像虹夏站在播放器旁边随口搭话那样轻快又有温度（一两句，最多三句，不超过 {line_max} 个字，讲不完的他会点「接着聊」在对话里听你展开）。不要写成算法推歌说明或冷淡乐评，不要客套，不要每次都用同一种开头。
- 涉及他的事只能依据下面的材料，材料里没有的不要说成事实。「查到的背景资料」里带出处的，可以当事实讲，并说出出处的名字；歌曲、歌手的背景如果是你自己记得的，要说明是你的印象（比如「我印象里…」），不要说得像查证过。{options_rule}
- 如果你判断这会儿没有值得说的，把 line 留空，就不会打扰他。

只输出一个 JSON，不要别的文字：
{schema}"""

_OPTIONS_RULE = "\n- 选项是他可以直接点的按钮，只能用下面的可用动作，最多三个，标签你来写（不超过 6 个字）。没有合适的就不给。"
_SCHEMA_WITH_OPTIONS = '{"line": "跟他说的话", "options": [{"label": "按钮上的字", "action": "动作名", "arg": "需要参数的动作才写"}]}'
_SCHEMA_LINE_ONLY = '{"line": "跟他说的话"}'


async def _threshold(conn: Any, key: str, default: int) -> int:
    v = await conn.fetchval("SELECT value FROM settings WHERE key=$1", key)
    return int(v) if str(v or "").isdigit() and int(v) > 0 else default


async def _song_stats(conn: Any, owner: str, song_id: str, library_song: dict[str, Any] | None) -> tuple[int, int]:
    """统一 repeat 与 many 的同曲计数口径：按 song_id 与同名同歌手各版本取最大合计。"""
    counts = await music_history.song_counts(conn, owner, song_id)
    plays, finished_week = int(counts["plays"]), int(counts["finished_week"])
    if library_song is not None and library_song.get("title"):
        st = await music_talk.listen_stats(conn, owner, library_song | {"id": song_id}, timezone.utc)
        plays = max(plays, int(st["plays"]))
        finished_week = max(finished_week, int(st["finished_week"]))
    return plays, finished_week


async def _many(conn: Any, library_song: dict[str, Any] | None, plays: int) -> dict[str, Any]:
    """这首歌是不是「前前后后听了很多次」：曲库合计播放达到 MANY_LIBRARY，或箱庭里放过 MANY_HAKONIWA 次。"""
    lib = int((library_song or {}).get("playCount") or 0)
    if lib >= await _threshold(conn, "music.many.library", MANY_LIBRARY) or plays >= await _threshold(conn, "music.many.hakoniwa", MANY_HAKONIWA):
        return {k: v for k, v in {"曲库里所有设备合计播放": f"{lib} 次" if lib else "", "他在箱庭里放过": f"{plays} 次" if plays else ""}.items() if v}
    return {}


async def _recently_said(conn: Any, owner: str, kind: str, song_id: str, days: int) -> bool:
    return bool(await conn.fetchval(
        """SELECT 1 FROM nijika_offers
           WHERE (owner=$1 OR ($1='owner' AND owner LIKE 'owner:%'))
             AND kind=$2 AND song_id=$3 AND shown_at > now() - $4 * interval '1 day' LIMIT 1""",
        owner, kind, song_id, days,
    ))


async def choose(conn: Any, owner: str, trigger: str, song_id: str, library_song: dict[str, Any] | None, now: datetime) -> tuple[str, str, dict[str, Any]]:
    """这会儿该不该去问她、问哪一类。返回（类别，不说的原因，给她的事实）；类别为空就不调模型。"""
    if trigger == "about":
        return "music.about", "", {}
    if trigger == "skips":
        if not await music_history.skipping(conn, owner):
            return "", "没有连着切三首", {}
        kind, facts = "music.skips", {}
    elif trigger == "song":
        plays, finished_week = await _song_stats(conn, owner, song_id, library_song)
        many = await _many(conn, library_song, plays)
        if finished_week >= REPEAT_AT:
            if not await _recently_said(conn, owner, "music.repeat", song_id, 7):
                kind, facts = "music.repeat", {"这首最近七天听完": f"{finished_week} 次"}
            elif many and not await _recently_said(conn, owner, "music.many", song_id, MANY_QUIET_DAYS):
                # repeat 命中 7 天静默锁时，若同时达到 many 且 30 天内没说过，优雅降级到 many
                kind, facts = "music.many", many
            else:
                return "", "这首歌这一周已经说过了", {}
        elif many:
            if await _recently_said(conn, owner, "music.many", song_id, MANY_QUIET_DAYS):
                return "", f"这首歌 {MANY_QUIET_DAYS} 天内已经说过「听了很多次」了", {}
            kind, facts = "music.many", many
        elif plays == 0 and int((library_song or {}).get("playCount") or 0) <= FIRST_LIBRARY_PLAYS:
            if await _recently_said(conn, owner, "music.first", song_id, 7):
                return "", "这首歌这一周已经说过了", {}
            kind, facts = "music.first", {}
        else:
            return "", "这首没什么特别的", {}
    else:
        raise ValueError("没有这种时机")
    why = await offers.quiet(conn, owner, kind, now)
    return ("", why, {}) if why else (kind, "", facts)


def parse(text: str, kind: str) -> dict[str, Any] | None:
    m = re.search(r"\{.*\}", text or "", re.S)
    if not m:
        raise PickError("模型没按格式回")
    try:
        d = json.loads(m.group(0))
    except ValueError as exc:
        raise PickError("模型没按格式回") from exc
    line = str(d.get("line") or "").strip()
    if not line:
        return None                                   # 她判断这会儿不用说
    if len(line) > LINE_MAX:
        cut = max(line.rfind(c, 0, LINE_MAX) for c in "。！？!?")
        line = line[:cut + 1] if cut >= LINE_MAX // 2 else line[:LINE_MAX].rstrip("，、；：") + "…"
    options = d.get("options") if isinstance(d.get("options"), list) else []
    return offers.offer(kind, line, options, KINDS[kind]["allowed"])


async def say(cfg: Config, kind: str, *, taste: dict[str, Any], library: dict[str, Any] | None, recent: list[dict[str, Any]], song: dict[str, Any] | None,
              lyrics: list[str], facts: dict[str, Any], about_user: str, local_now: datetime, transport: Any = None, song_context: str = "",
              interactive: bool = False) -> dict[str, Any]:
    """让她说一句。返回 {offer, usage}；offer 为 None 表示她觉得不用说。做不成抛 PickError。"""
    if not cfg.ready:
        raise PickError("管家的模型还没开")
    spec = KINDS[kind]
    allowed = tuple(a for a in spec["allowed"] if not (a == "music.star" and song and song.get("starred")))
    parts = background(taste, library, recent, song, about_user, local_now)
    if song:
        if song_context:
            if facts:
                parts.append("这首歌的补充事实：" + json.dumps(facts, ensure_ascii=False))
        else:
            info = {"专辑": song.get("album") or "", "年份": song.get("year") or "", "风格": song.get("genre") or "",
                    "曲库播放次数（所有设备）": int(song.get("playCount") or 0), "收藏了": bool(song.get("starred"))} | facts
            parts.append("这首歌的资料：" + json.dumps({k: v for k, v in info.items() if v not in ("", None)}, ensure_ascii=False))
    if song_context:
        parts.append("这首歌的全貌（程序整理的材料）：\n" + song_context)
    if lyrics and "歌词（曲库缓存" not in (song_context or ""):
        parts.append("完整歌词（曲库里的）：\n" + "\n".join(lyrics)[:LYRICS_MAX_CHARS])
    if allowed:
        parts.append(actions_text(allowed))
    fmt = FORMAT.format(
        line_max=LINE_ASK,
        options_rule=_OPTIONS_RULE if allowed else "",
        schema=_SCHEMA_WITH_OPTIONS if allowed else _SCHEMA_LINE_ONLY,
    )
    user = f"现在的事：{owner_name()} 在箱庭里听歌。" + spec["task"] + "\n\n" + fmt + "\n\n" + "\n\n".join(parts)
    llm = LLM(cfg, transport=transport, timeout=120, purpose="music.say", interactive=interactive)
    try:
        reply = await llm.chat(cfg.model(deep=True), persona(), [{"role": "user", "content": user}], [], max_tokens=4096)
    except LLMError as exc:
        raise PickError(f"模型没接上：{exc}") from exc
    finally:
        await llm.aclose()
    return {"offer": parse(reply.text, kind), "usage": {"model": cfg.model(deep=True), "tokens_in": reply.tokens_in, "tokens_out": reply.tokens_out}}
