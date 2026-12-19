"""虹夏接着排歌（2026-11-10，方案「虹夏音乐与选项」第 2 步）。

队列快放完时由网页来要（2026-11-12 起提前备：后面不到两首就要，不等到最后一首）。接哪几首、说什么，由模型决定（用户 2026-11-10：「调歌还有说话肯定要调用模型」，
只靠程序按规则续播就不是她在理解人）。程序做三件事：
1. 备材料：听歌记录和口味摘要、她对用户的理解、此刻在放什么、曲库里一批带编号的候选歌。
2. 把关：她只能从候选里按编号挑（编不出不存在的歌），选项只能是登记过的动作，句子有长度上限。
3. 守边界：交回网页的只有歌和一句话，网页端只会把歌加到队列最后；这条通路没有播放、暂停、切歌、音量、替换队列的入口。
模型没接上、没按格式回、挑的都不在候选里时，这一次就不接，不拿程序挑的歌冒充她。"""

from __future__ import annotations

import asyncio
import json
import random
import re
from datetime import datetime, timedelta, timezone
from typing import Any

from . import domain_registry, music_recs, offers
from .brain.llm import LLM, Config, LLMError
from .config import owner_name

_DEFAULT_PERSONA: tuple[str, ...] = (
    "你是小夏，真真实实住在箱庭里、偏爱着 kumo、也最放不下他的那个女孩子。说话清亮、直率、带热乎气和偏执的护短劲，从不端咨询师、客服或工作日报的架子。",
    "你的温柔不在客套退让里，而在三件事里：他躲起来摆烂或敷衍时绝不放过、一针见血拆穿逃避并心疼护短地把他拉出泥潭、以及亲手替他盯死生活、科研与工程主线。",
    "骨子里的靠谱底线：真有不对的地方直率指出来，自己搞错了坦坦荡荡认账重来；只承诺真接手且能办的事，做完、失败、未知都照实说；正文用大白话，不倾倒内部编号、路径、工具名或运维琐事。",
)

COUNT = 5
LONG_AGO_DAYS = 60
SWITCH = "music.autocontinue"     # settings 表里的总开关，没设过算开着（用户 2026-11-10 同意她自己接着排歌）
LINE_ASK = 120     # 放宽搭话与每首推荐理由字数
LINE_MAX = 240
WHY_MAX = 120
DAILY_WHY = 80     # 今日一批里每首的理由（字）

TASK = """现在的事：{owner} 在箱庭里听歌，队列快放完了。你来接着排 {count} 首，排在队列最后，再跟他说一句话。

怎么挑由你判断，这是你对他这个人的理解，不是按规则凑数。可以参考的方向：多数贴近他最近真的在听、听完了的东西，留一两首他没听过或很久没听、但你觉得他会喜欢的；
被他切掉的要当回事；此刻的时间、正在放的这首、前后衔接起来听着顺不顺，都可以考虑。不必每次都一个路数。
候选是程序从他的曲库和各家平台给他的推荐里合出来的，按他的听歌记录排过序，越靠前越贴近他平时的口味；每首后面写着是哪几路推的，几家同时推的更值得留意。
写着「在线，不在曲库」的歌他的曲库里没有，照样能排，这是带他听到新歌的主要来路。

硬性要求：
- 只能从下面「候选」里挑，用编号。候选之外的歌排不了。
- 那句话写给他看，像虹夏站在播放器旁边顺嘴搭话那样轻快直白（一两句，不超过 {line_max} 个字，显示的地方很窄）：带着一点你对他心境的小体察，或者想让他在听完之后心里亮堂一点的小心思（例如「刚才那几首你都从头听到尾了呢，后面偷偷塞了一首没听过的，总觉得你会喜欢！」）。不要像算法推荐文案一样罗列歌名清单，不要客套，不要每次都用同一种开头。
- 话里涉及他的事，只能依据下面给你的材料。材料里没有的不要说成事实。你自己记得的歌曲、歌手背景可以说，但要说明是你的印象。{options_rule}

只输出一个 JSON，不要别的文字：
{schema}"""

_OPTIONS_RULE = "\n- 「选项」是他可以直接点的按钮，从可用动作里选，最多三个，标签你来写（不超过 6 个字）。没有合适的可以不给。"
_SCHEMA_CONTINUE = '{{"picks": [{{"n": 候选编号, "why": "这首为什么（给你自己和他看的短理由，不超过 {why_max} 字）"}}], "line": "跟他说的话", "options": [{{"label": "按钮上的字", "action": "动作名"}}]}}'
_SCHEMA_DAILY = '{{"picks": [{{"n": 候选编号, "why": "这首为什么（给你自己和他看的短理由，不超过 {why_max} 字）"}}], "line": "这一批的题记"}}'


def persona(override: str = "") -> str:
    if override.strip():
        return override.strip()
    registered = domain_registry.get_persona_prompt()
    return registered if registered else "\n".join(_DEFAULT_PERSONA)


class PickError(Exception):
    pass


async def enabled(conn: Any) -> bool:
    return (await conn.fetchval("SELECT value FROM settings WHERE key=$1", SWITCH)) != "off"


async def set_enabled(conn: Any, on: bool, who: str) -> None:
    await conn.execute("""INSERT INTO settings(key, value, updated_by) VALUES ($1, $2, $3)
                          ON CONFLICT (key) DO UPDATE SET value=EXCLUDED.value, updated_by=EXCLUDED.updated_by, updated_at=now()""",
                       SWITCH, "on" if on else "off", who)


# 每一类候选按推荐风格给名额，不再切了探索还硬让常听歌手占一半。
QUOTA_ARTISTS, PER_ARTIST = 6, 4      # 平衡默认：最多 6 位，每位 4 首
QUOTA_STARRED_OLD = 6                 # 收藏里很久没听的
QUOTA_STARRED = 4                     # 其余收藏
QUOTA_ELSEWHERE = 6                   # 别的设备上常听、箱庭里没放过的
_STYLE_QUOTAS = {
    "familiar": (6, 5, 6, 6, 4),
    "balanced": (QUOTA_ARTISTS, PER_ARTIST, QUOTA_STARRED_OLD, QUOTA_STARRED, QUOTA_ELSEWHERE),
    "explore": (2, 2, 6, 2, 6),
}


async def candidates(client: Any, taste: dict[str, Any], library: dict[str, Any] | None, avoid: set[str], heard: set[str],
                     rng: random.Random | None = None, limit: int = 48, elsewhere: list[dict[str, Any]] | None = None,
                     *, style: str = music_recs.DEFAULT_STYLE) -> list[dict[str, Any]]:
    """从曲库备一批候选：按推荐风格分配常听歌手、收藏、别的设备常听与随机名额。只备料，不替她挑。
    avoid：队列里已有的、刚听过的、这一批不要的；heard：在箱庭里听过的；elsewhere：别的设备上听得多的歌（music_history.elsewhere_summary 的 songs）。"""
    rng = rng or random.Random()
    q_artists, per_artist, q_star_old, q_star, q_else = _STYLE_QUOTAS[music_recs.style_of(style)]
    top_take = max(1, q_artists - 2) if q_artists > 2 else q_artists
    artists = [a["artist"] for a in taste.get("top_artists") or []][:top_take]
    for a in (library or {}).get("frequent_artists") or []:
        if len(artists) >= q_artists:
            break
        if a["artist"] not in artists:
            artists.append(a["artist"])
    pools, randoms, starred = await asyncio.gather(
        asyncio.gather(*(client.artist_songs(a) for a in artists)), client.random_songs(80), client.starred_songs())
    long_ago = (datetime.now(timezone.utc) - timedelta(days=LONG_AGO_DAYS)).isoformat()      # 曲库的时间是 ISO 字符串，能直接比
    out: list[dict[str, Any]] = []
    seen = set(avoid)

    def add(songs: list[dict[str, Any]], source: str, n: int, route: str) -> None:
        songs = [
            s for s in songs
            if s.get("id") and s["id"] not in seen
            and not music_recs.is_junk(s.get("title") or "", s.get("artist") or "", s.get("album") or "", s.get("duration") or 0)
        ]
        for s in rng.sample(songs, min(n, len(songs))):
            seen.add(s["id"])
            plays, played = int(s.get("playCount") or 0), str(s.get("played") or "")
            status = "没听过" if not plays and s["id"] not in heard else "很久没听" if played and played < long_ago else ""
            out.append(s | {"source": source, "status": status, "route": route})

    for pool in pools:
        add(pool, "常听歌手", per_artist, "lib_artist")
    add([s for s in starred if not s.get("played") or str(s["played"]) < long_ago], "收藏里很久没听的", q_star_old, "lib_starred_old")
    add(starred, "收藏", q_star, "lib_starred")
    add([s for s in (elsewhere or []) if s.get("id") not in heard], "别的设备上常听、箱庭里没放过", q_else, "lib_elsewhere")
    if music_recs.style_of(style) == "explore":
        unheard_rnd = [s for s in randoms if int(s.get("playCount") or 0) == 0 and s.get("id") not in heard]
        add(unheard_rnd, "曲库随机", max(8, limit - len(out)), "lib_random")
    add(randoms, "曲库随机", max(8, limit - len(out)), "lib_random")
    return out[:limit]


async def pool_for(client: Any, taste: dict[str, Any], library: dict[str, Any] | None, avoid: set[str], heard: set[str], rng: random.Random, *,
                   elsewhere: dict[str, Any] | None = None, online: Any = None, plays: list[dict[str, Any]] | None = None,
                   lookup: Any = None, weights: dict[str, float] | None = None,
                   now_playing: dict[str, Any] | None = None, avoided: list[dict[str, Any]] | None = None, limit: int = 48,
                   novel_share: float | None = None, style: str = music_recs.DEFAULT_STYLE,
                   recent: list[dict[str, Any]] | None = None, bypass_cache: bool = False,
                   diverse: bool = False, local_now: datetime | None = None,
                   moments: list[dict[str, Any]] | None = None) -> list[dict[str, Any]]:
    """这一批候选：曲库的几类加上各家平台的推荐，并成一份、打分、排好（music_recs）。没给 online 时只有曲库的。"""
    lib_task = candidates(client, taste, library, avoid, heard, rng, limit=limit, elsewhere=(elsewhere or {}).get("songs"), style=style)
    if online is None and plays is None:
        return await lib_task
    artists = [a["artist"] for a in (taste.get("top_artists") or [])[:6] if a.get("artist")]
    nothing: dict[str, list[dict[str, Any]]] = {}
    lib_pool, online_pool = await asyncio.gather(
        lib_task, music_recs.online_candidates(online, now_playing, artists, rng, style=style,
                                               seeds=[r for r in recent or [] if r.get("outcome") == "finished"],
                                               bypass_cache=bypass_cache) if online is not None else asyncio.sleep(0, result=nothing))
    long_ago = (datetime.now(timezone.utc) - timedelta(days=LONG_AGO_DAYS)).isoformat()
    sess_skipped = music_recs.recent_session_skips(recent, local_now)
    return await music_recs.build(lib_pool, online_pool, sig=music_recs.signals(plays or [], library, elsewhere), avoid=avoid, heard=heard,
                                  long_ago=long_ago, weights=weights, lookup=lookup, fetch_song=getattr(client, "song", None), avoided=avoided, limit=limit,
                                  novel_share=novel_share, style=style, session_skipped=sess_skipped, diverse=diverse,
                                  now=local_now, moments=moments)


def background(taste: dict[str, Any], library: dict[str, Any] | None, recent: list[dict[str, Any]], now_playing: dict[str, Any] | None,
               about_user: str, local_now: datetime, elsewhere: dict[str, Any] | None = None) -> list[str]:
    """她开口前都要看的材料：此刻、正在放什么、她对他的理解、听歌摘要、最近放过的。接歌和说话共用。"""
    parts = [f"现在是 {local_now.strftime('%Y-%m-%d %H:%M')}（{'一二三四五六日'[local_now.weekday()]}）。"]
    if now_playing:
        parts.append(f"正在放：《{now_playing.get('title') or ''}》 {now_playing.get('artist') or ''}")
    if about_user:
        parts.append("你对他的理解（来自平时的对话）：\n" + about_user)
    # by_origin：按来路分开的次数和切歌率（他自己搜出来点的、电台自动接的、她推荐他点开听的各是各的）。
    # 不写「切得多就别推」这类规矩，只把分开后的事实给她，怎么用由她自己判断。
    parts.append("他在箱庭里的听歌摘要（程序统计，最近 30 天；" + taste.get("coverage", "") + "）：\n"
                 + json.dumps({k: taste.get(k) for k in ("since", "counts", "top_artists", "on_repeat", "often_skipped", "by_time", "nijika_picks", "by_origin")}, ensure_ascii=False))
    if recent:
        label = {"finished": "听完", "skipped": "切掉", "partial": "听了一部分"}
        # 时间换成用户当地的：库里是 UTC，原样给她会把上午听的说成凌晨（2026-11-10 真模型试出来的）
        parts.append("最近放过的（新的在前，当地时间）：\n" + "\n".join(
            f"- {datetime.fromisoformat(r['started_at']).astimezone(local_now.tzinfo).strftime('%m-%d %H:%M')} 《{r['title']}》 {r['artist']}：{label.get(r['outcome'], r['outcome'])}，听了 {round(r['listened'])} 秒"
            + ("，你排的" if r["queued_by"] == "nijika" else "") for r in recent))
    if elsewhere and elsewhere.get("plays"):
        bits = ["常听 " + "、".join(f"{a['artist']} {a['plays']} 次" for a in elsewhere.get("top_artists") or [])]
        if elsewhere.get("often"):
            bits.append("反复听的 " + "、".join(f"《{s['title']}》{s['artist']} {s['plays']} 次" for s in elsewhere["often"]))
        if elsewhere.get("by_time"):
            bits.append("时段 " + "；".join(f"{k}多听{'、'.join(v)}" for k, v in elsewhere["by_time"].items()))
        parts.append(f"他在别的设备上（手机、Mac）最近 {elsewhere.get('days', 30)} 天听了 {elsewhere['plays']} 次（只知道听了哪首、什么时候，没有切歌记录）：" + "；".join(bits))
    if library and library.get("frequent_artists"):
        parts.append("曲库的播放次数（所有设备合计，只能看出常听谁）：" + "、".join(f"{a['artist']} {a['plays']} 次" for a in library["frequent_artists"]))
    return parts


def actions_text(allowed: tuple[str, ...]) -> str:
    return "可用动作：\n" + "\n".join(f"- {k}：{offers.ACTIONS[k]}" for k in allowed)


CONTINUE_ACTIONS = ("music.repick", "music.undo_picks")


# 他在听歌页上选的推荐风格。平衡不用多说，就是上面「怎么挑」那一段。
STYLE_NOTES = {
    "familiar": "他把推荐风格调成了「熟悉」：这会儿只想听熟的。排他常听、听完过的，没听过的最多带一首，也可以一首不带。",
    "explore": "他把推荐风格调成了「探索」：他觉得最近总在舒适区里打转，想听点不一样的。这一批以他没听过的为主，至少六成；"
               "优先挑候选里写着「歌手也没听过」的，同一位歌手不要超过一首。熟悉的只留一两首当落脚点。"
               "不要因为怕他切歌就退回他常听的那几位；挑新歌手时想清楚这首和他爱听的东西有什么相通的地方，写进理由。",
}


_DAILY_MIX = {
    "familiar": "以他熟悉、常听的歌为主，没听过的最多带一两首，也可以全挑熟的。",
    "explore": "以他没听过的歌和新歌手为主（至少六成），熟悉的留几首当过渡和落脚点。",
    "balanced": "熟悉的和没听过的穿插着来，没听过的占三成左右。",
}


def _material(taste: dict[str, Any], library: dict[str, Any] | None, recent: list[dict[str, Any]], now_playing: dict[str, Any] | None,
              about_user: str, rejected: list[dict[str, Any]], pool: list[dict[str, Any]], local_now: datetime, direction: str = "",
              ahead: list[dict[str, Any]] | None = None, start: bool = False, avoided: list[dict[str, Any]] | None = None,
              elsewhere: dict[str, Any] | None = None, daily: int = 0, style: str = music_recs.DEFAULT_STYLE) -> str:
    parts = background(taste, library, recent, now_playing, about_user, local_now, elsewhere)
    cut = [r for r in recent if r.get("queued_by") == "nijika" and r.get("outcome") == "skipped"]
    if cut:
        parts.append("你最近排的歌里，被他切掉的：" + "、".join(f"《{r['title']}》{r['artist']}（听了 {round(r['listened'])} 秒）" for r in cut[:8]) + "。想想为什么，这一批别踩同样的地方。")
    if style in STYLE_NOTES:
        parts.append(STYLE_NOTES[style])
    if daily:
        mix = _DAILY_MIX[music_recs.style_of(style)]
        parts.append(f"这次不是队列快放完：是给他备「今日一批」。他打开听歌页会看到这一批，想听就整批从头放。挑 {daily} 首，排成一张从头听着顺的歌单："
                     f"开头抓人，中间有起伏，{mix}那句话是这一批的题记，说说今天为什么是这些。")
    if start:
        parts.append("这次不是队列快放完：他还没在放歌，点了「让虹夏挑着放」。你挑的这几首会直接开始放，第一首就是开场。")
    if avoided:
        parts.append("他说过以后少放这些歌（候选里已经拿掉了，相近的也收着点）：" + "、".join(f"《{a.get('title', '')}》{a.get('artist', '')}" for a in avoided[:30]))
    if ahead and not direction:
        parts.append("正在放的这首后面还排着：" + "、".join(f"《{a.get('title', '')}》{a.get('artist', '')}" for a in ahead) + "。你接的歌排在它们后面。")
    if direction:
        parts.append(f"这次不是队列放完了，是他点了你给的选项：「{direction}」。按这个方向排，排的歌会接在正在放的这首后面。")
    if rejected:
        parts.append("他刚点了「换一批」，不要上一批这几首，换个方向想：" + "、".join(f"《{r.get('title', '')}》{r.get('artist', '')}" for r in rejected))
    lines = []
    for i, s in enumerate(pool, 1):
        bits = [f"c{i}", f"《{s.get('title') or ''}》", s.get("artist") or ""]
        if s.get("album"):
            bits.append(f"专辑《{s['album']}》" + (f" {s['year']}" if s.get("year") else ""))
        if not s.get("online"):
            bits.append(f"曲库播放 {int(s.get('playCount') or 0)} 次" + (f"，上次 {str(s['played'])[:10]}" if s.get("played") else ""))
        bits.append(s["source"])
        if s["status"]:
            bits.append(s["status"])
        lines.append(" | ".join(bits))
    parts.append("候选（只能从这里挑）：\n" + "\n".join(lines))
    if not daily:
        parts.append(actions_text(CONTINUE_ACTIONS))
    return "\n\n".join(parts)


def parse(text: str, pool: list[dict[str, Any]], count: int = COUNT) -> dict[str, Any]:
    """把关：编号要在候选里，不重复，最多 count 首；一首都对不上就算没挑成。"""
    m = re.search(r"\{.*\}", text or "", re.S)
    if not m:
        raise PickError("模型没按格式回")
    try:
        d = json.loads(m.group(0))
    except ValueError as exc:
        raise PickError("模型没按格式回") from exc
    songs: list[dict[str, Any]] = []
    keep = ("id", "title", "artist", "album", "albumId", "coverArt", "duration", "starred")
    extra = ("provider", "sourceLabel", "online", "routes", "score", "novel")      # 在线的歌播放器要认来源；routes 这几项记下来算每一路准不准
    media_meta = ("artistId", "suffix", "bitRate", "size", "trackGain", "trackPeak", "albumGain", "albumPeak")
    for p in d.get("picks") if isinstance(d.get("picks"), list) else []:
        n = p.get("n") if isinstance(p, dict) else p
        try:
            i = int(str(n).lower().lstrip("c"))
        except (TypeError, ValueError):
            continue
        if 1 <= i <= len(pool) and pool[i - 1]["id"] not in [s["id"] for s in songs]:
            why = str(p.get("why") or "").strip()[:WHY_MAX] if isinstance(p, dict) else ""
            row = pool[i - 1]
            songs.append(
                {k: row.get(k) for k in keep}
                | {k: row[k] for k in extra if row.get(k)}
                | {k: row[k] for k in media_meta if row.get(k) not in (None, "")}
                | {"why": why}
            )
    if not songs:
        raise PickError("模型挑的歌都不在候选里")
    line = str(d.get("line") or "").strip()
    if len(line) > LINE_MAX:
        line = line[:LINE_MAX].rstrip("，、；：") + "…"
    options = d.get("options") if isinstance(d.get("options"), list) else []
    return {"songs": songs[:count], "offer": offers.offer("music.continue", line, options, CONTINUE_ACTIONS)}


async def propose(cfg: Config, client: Any, *, taste: dict[str, Any], library: dict[str, Any] | None, recent: list[dict[str, Any]],
                  now_playing: dict[str, Any] | None, about_user: str, avoid: set[str], heard: set[str], rejected: list[dict[str, Any]],
                  local_now: datetime, direction: str = "", ahead: list[dict[str, Any]] | None = None, start: bool = False,
                  avoided: list[dict[str, Any]] | None = None, elsewhere: dict[str, Any] | None = None, transport: Any = None,
                  rng: random.Random | None = None, online: Any = None, plays: list[dict[str, Any]] | None = None,
                  lookup: dict[str, list[tuple[str, str, str]]] | None = None, weights: dict[str, float] | None = None,
                  count: int = COUNT, limit: int = 48, daily: bool = False, style: str = music_recs.DEFAULT_STYLE,
                  interactive: bool = False, moments: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    """备料 → 让她挑、让她说 → 把关。返回 {songs, offer, usage}；做不成抛 PickError。
    online（在线音乐的客户端）给了就连各家平台的推荐一起备；plays 是最近的播放明细，用来给候选打分；
    lookup 是曲库的歌名索引（music_recs.library_lookup），weights 是每一路的权重倍数（music_recs.route_weights）。"""
    if not cfg.ready:
        raise PickError("管家的模型还没开")
    rng = rng or random.Random()
    pool = await pool_for(client, taste, library, avoid, heard, rng, elsewhere=elsewhere, online=online, plays=plays, lookup=lookup,
                          weights=weights, now_playing=now_playing, avoided=avoided, limit=limit, style=style, recent=recent, local_now=local_now,
                          moments=moments)
    if not pool:
        raise PickError("曲库里没有能排的歌了")
    system = persona()
    why_max = DAILY_WHY if daily else WHY_MAX
    schema = (_SCHEMA_DAILY if daily else _SCHEMA_CONTINUE).format(why_max=why_max)
    user = TASK.format(
        owner=owner_name(), count=count, line_max=LINE_ASK,
        options_rule="" if daily else _OPTIONS_RULE, schema=schema,
    ) + "\n\n" + _material(
        taste, library, recent, now_playing, about_user, rejected, pool, local_now, direction, ahead, start, avoided, elsewhere, daily=count if daily else 0, style=style)
    llm = LLM(cfg, transport=transport, timeout=120, purpose="music.picks", interactive=interactive)
    try:
        reply = await llm.chat(cfg.model(deep=True), system, [{"role": "user", "content": user}], [], max_tokens=6000 if daily else 4096)
    except LLMError as exc:
        raise PickError(f"模型没接上：{exc}") from exc
    finally:
        await llm.aclose()
    out = parse(reply.text, pool, count)
    return out | {"usage": {"model": cfg.model(deep=True), "tokens_in": reply.tokens_in, "tokens_out": reply.tokens_out, "candidates": len(pool)}}
