"""虹夏全库掌握、口味推荐、日常维护与拍板卡治理（2026-11-27）。

单一真源原则：
- 片库规模、进度、收藏、字幕以 Emby 为真源；箱庭观看时长/完播/超过 14 天没再看的未完播记录以 cinema_watches 为真源；
- 后台待整理孤儿、缺集、刮削残缺与洗版候选以 OCI moviepilot-test 容器内 cinema_curator_ops 为真源；
- 凡涉及洗版替换、清理隔离、开启全自动热榜订阅等不可逆/批量变更，一律创建 butler_items 拍板卡（action.type='cinema_maintain'），
  未经用户拍板绝不执行，且执行落点为本地可恢复隔离区（绝不删 115 网盘原件，支持一键撤销）。
"""

from __future__ import annotations

import asyncio
from collections import Counter
from datetime import date, datetime, timedelta
import hashlib
import re
from typing import Any
import urllib.parse

import asyncpg
import httpx

from . import cinema as _cinema
from . import cinema_extras, cinema_media, clock, domain_registry
from .seal import Sealer


def _safe_capsule_label(title: str) -> str:
    s = re.sub(r"[\r\n]+", " ", str(title or "").strip())
    return s.replace("[", "［").replace("]", "］")[:80] or "影片"


def deep_link_play(item_id: str, title: str) -> str:
    return f"[▶ 直接播放《{_safe_capsule_label(title)}》](hakoniwa://space/cinema?play={urllib.parse.quote(str(item_id), safe='')})"


def deep_link_item(item_id: str, title: str) -> str:
    return f"[🎬 打开《{_safe_capsule_label(title)}》](hakoniwa://space/cinema?item={urllib.parse.quote(str(item_id), safe='')})"


def deep_link_bring(title: str) -> str:
    clean = " ".join(str(title or "").split())
    return f"[⬇ 搜源下载《{_safe_capsule_label(clean)}》](hakoniwa://space/cinema?bring={urllib.parse.quote(clean, safe='')})"


def slim_emby_detail(detail: dict[str, Any]) -> dict[str, Any]:
    """裁剪 Emby 详情里的大图 URL，保留虹夏看库/管库所需的全部结构化字段。"""
    drop = {"poster", "backdrop", "logo", "still"}
    out = {k: v for k, v in detail.items() if k not in drop and v not in (None, "", [])}
    if isinstance(detail.get("next"), dict):
        out["next"] = {k: v for k, v in detail["next"].items() if k not in drop and v not in (None, "")}
    if isinstance(detail.get("episodes"), list):
        eps = []
        for ep in detail["episodes"]:
            prog = ep.get("progress") or {}
            row: dict[str, Any] = {
                "id": ep.get("id"),
                "season": ep.get("season"),
                "episode": ep.get("episode"),
                "name": ep.get("name") or "",
                "played": bool(prog.get("played")),
            }
            if prog.get("percent"):
                row["percent"] = prog["percent"]
            if ep.get("playable") is not None:
                row["playable"] = ep["playable"]
            if ep.get("specs") and ep["specs"].get("badges"):
                row["badges"] = ep["specs"]["badges"]
            row["subs"] = list((ep.get("specs") or {}).get("subs") or [])
            eps.append(row)
        out["episodes"] = eps
    if detail.get("subtitles") is not None:
        out["subtitles"] = detail["subtitles"]
    return out


async def episode_capsule(
    emby: _cinema.Client, *, title: str, item_id: str, season: int, episode: int,
) -> dict[str, Any]:
    """只核对用户指定的一集。只读播放器元数据；不把源地址、令牌或媒体路径带回对话。"""
    if season < 1 or episode < 1 or not (title or item_id):
        return {"ok": False, "error": "请指定剧名或剧集条目、季号和集号"}

    def exact(row: dict[str, Any]) -> bool:
        return any(str(row.get(k) or "").strip().casefold() == title.casefold() for k in ("name", "original"))

    if not item_id:
        catalog = await emby.catalog(q=title, kind="series", size=6)
        hits = [r for r in catalog["items"] if exact(r)]
        if not hits:
            return {"ok": False, "error": "当前片库未核到这部剧的精确匹配"}
        if len(hits) != 1 or catalog["has_more"]:
            return {"ok": False, "error": "无法唯一确定作品，需按年份或剧集条目区分", "candidates": hits}
        item_id = hits[0]["id"]
    detail = await emby.item(item_id)
    if detail.get("id") != item_id or detail.get("type") != "Series" or (title and not exact(detail)):
        return {"ok": False, "error": "片库条目与指定作品不一致"}
    seasons = [s for s in detail.get("seasons") or [] if s.get("index") == season]
    if len(seasons) != 1:
        return {"ok": False, "error": f"片库未能唯一核实第{season}季"}
    sid = seasons[0]["id"]
    episodes = detail["episodes"] if detail.get("season_id") == sid else await emby.episodes(item_id, sid)
    matches = [e for e in episodes if e.get("episode") == episode and e.get("season") == season]
    # 只描述本次可见目录。旧索引、空响应、错季和同号冲突都不能证明缺集。
    if not matches and episodes and all(
        e.get("series_id") == item_id and e.get("season") == season and isinstance(e.get("episode"), int)
        for e in episodes
    ):
        current = await emby.visible_item(await emby.user_id(), sid)
        if str(current.get("SeriesId") or "") != item_id or current.get("IndexNumber", season) != season:
            return {"ok": False, "error": "季度条目已经变化，无法核实这一集"}
        safe_title = cinema_media.scrub_sensitive_text(detail["name"], fallback="剧集", max_len=60)
        return {
            "ok": False, "reason": "episode_not_listed",
            "target": {"series_id": item_id, "season_id": sid, "season": season, "episode": episode},
            "error": f"《{safe_title}》第{season}季的可见目录里没列出第{episode}集。补番入口无法锁定季号，这次没有提交。",
            "hint": "已核实的剧和季只供继续核对，不代表取得授权或已有后台任务。",
        }
    if len(matches) != 1 or matches[0].get("series_id") != item_id:
        return {"ok": False, "error": f"片库未能唯一核实第{season}季第{episode}集"}
    eid = matches[0]["id"]
    info = await emby.play_info(eid)
    if (info.get("type") != "Episode" or info.get("id") != eid or info.get("series_id") != item_id
            or info.get("season_id") != sid or info.get("season") != season or info.get("episode") != episode):
        return {"ok": False, "error": "播放条目与指定季集不一致"}
    if not info.get("source") or info.get("playable") is not True:
        return {"ok": False, "error": "该集已列出，但未核实可直接播放的格式"}
    safe_title = cinema_media.scrub_sensitive_text(detail["name"], fallback="剧集", max_len=60)
    label = f"{safe_title} S{season:02d}E{episode:02d}"
    return {
        "ok": True, "item": {"id": eid, "series_id": item_id, "season": season, "episode": episode},
        "capsule": deep_link_play(eid, label), "hint": "可把入口贴回原对话。仅核实片库和浏览器格式兼容，未实际播放。",
    }


def _parse_score_num(item: dict[str, Any]) -> float:
    if item.get("rating") is not None:
        try:
            return float(item["rating"])
        except (TypeError, ValueError):
            pass
    s = str(item.get("score") or "")
    m = re.search(r"(\d+\.\d+|\d+)", s)
    return float(m.group(1)) if m else 0.0


def _effective_progress(watched_list: list[float], position_list: list[float], dur: float) -> float:
    """按每次观看的最后停止位置反推实看区间，取合并后的最长连续实看段。"""
    dur = float(dur or 0)
    intervals: list[tuple[float, float]] = []
    for watched, position in zip(watched_list, position_list):
        w_val = float(watched or 0)
        p_val = float(position or 0)
        end = min(p_val, dur) if dur > 0 else p_val
        span = min(end, w_val)
        if span > 0:
            intervals.append((end - span, end))
    if not intervals:
        return 0.0
    merged: list[list[float]] = []
    for lo, hi in sorted(intervals):
        if merged and lo <= merged[-1][1]:
            merged[-1][1] = max(merged[-1][1], hi)
        else:
            merged.append([lo, hi])
    return max(hi - lo for lo, hi in merged)


async def load_watch_signals(conn: asyncpg.Connection, now: datetime, *, owner: str = "owner") -> dict[str, Any]:
    """从 cinema_watches 提炼完播作品、曾推进到一定进度后超过 14 天没再看的未完播记录（shelved），以及有片长记录的平均片长。

    shelved 只是客观记录，不代表用户还想不想接着看。片长没记录的，平均片长是 None。"""
    cutoff = now - timedelta(days=14)
    # 一次开片一行，同一集多次观看按影片归并。position 是当次观看「最后停在哪」，不是「到过的最深位置」；
    # 每行用实放秒数与最后停止位置估计观看区间，再取最长连续实看段，不把不相接的会话拼成过线进度。
    rows = await conn.fetch(
        """SELECT item_id, series_id, kind, title, episode_label,
                  sum(watched) AS total_watched, max(duration) AS duration,
                  array_agg(COALESCE(watched, 0) ORDER BY updated_at ASC, id ASC) AS session_watched,
                  array_agg(COALESCE(position, 0) ORDER BY updated_at ASC, id ASC) AS session_positions,
                  bool_or(finished) AS finished, max(updated_at) AS last_at, count(*) AS sessions
           FROM cinema_watches
           WHERE (owner=$1 OR ($1 LIKE 'owner%' AND (owner = 'owner' OR owner LIKE 'owner:%')))
             AND title <> '' AND (finished OR watched >= 30 OR position >= 30)
           GROUP BY item_id, series_id, kind, title, episode_label
           ORDER BY last_at DESC LIMIT 160""",
        owner,
    )
    completed: list[str] = []
    shelved: list[dict[str, Any]] = []
    active_series_recent: set[str] = set()
    durations_min: list[float] = []

    for r in rows:
        if r["last_at"] and r["last_at"] >= cutoff and r["title"]:
            active_series_recent.add(str(r["title"]))
        dur = float(r["duration"] or 0)
        if dur > 60:
            durations_min.append(dur / 60.0)
        if r["finished"] and r["title"] not in completed:
            completed.append(str(r["title"]))

    completed_set = set(completed)
    seen_shelved: set[str] = set()
    for r in rows:
        title = str(r["title"] or "")
        if not title or r["finished"] or title in completed_set or title in active_series_recent or title in seen_shelved:
            continue
        if not r["last_at"] or r["last_at"] >= cutoff:
            continue
        # 跨会话只算连续实看，重播片头、拖动进度条及不相接的观看段都不能凑过门槛。
        dur = float(r["duration"] or 0)
        total_watched = float(r["total_watched"] or 0)
        progress = _effective_progress(r["session_watched"], r["session_positions"], dur)
        # 片长三类各自定门槛，不拿一类去套另一类。片长没记录（0）的不编片长，只按绝对进度算。
        if dur > 0 and dur < 60:
            continue
        if dur >= 600:
            kind, threshold = "standard", max(300.0, dur * 0.25)
        elif dur >= 60:
            kind, threshold = "short", max(45.0, dur * 0.35)
        else:
            kind, threshold = "unknown", 300.0
        if progress < threshold or (dur > 0 and progress >= dur):
            continue
        seen_shelved.add(title)
        iid = str(r["item_id"] or "")
        shelved.append({
            "item_id": iid,
            "series_id": str(r["series_id"] or ""),
            "title": title,
            "episode": str(r["episode_label"] or ""),
            "progress_min": round(progress / 60.0, 1),
            "watched_min": round(total_watched / 60.0, 1),
            "duration_min": round(dur / 60.0, 1) if dur > 0 else None,
            "progress_ratio": round(progress / dur, 3) if dur > 0 else None,
            "duration_kind": kind,
            "last_watched": r["last_at"].date().isoformat(),
            "capsule": deep_link_play(iid, title) if iid else "",
        })
        if len(shelved) >= 10:
            break

    avg_min = round(sum(durations_min) / len(durations_min), 1) if durations_min else None
    return {
        "completed_recent": completed[:15],
        "shelved": shelved,
        "avg_item_minutes": avg_min,
    }


def summarize_taste(catalog_items: list[dict[str, Any]], watch_signals: dict[str, Any]) -> dict[str, Any]:
    """结合 Emby 已看/收藏与箱庭完播记录信号生成紧凑口味画像。"""
    genre_counter: Counter[str] = Counter()
    favorites: list[str] = []
    played_titles: list[str] = []
    completed_set = set(watch_signals.get("completed_recent") or [])

    for it in catalog_items:
        is_fav = bool(it.get("favorite"))
        is_played = bool(it.get("played")) or it.get("name") in completed_set
        if is_fav:
            favorites.append(str(it.get("name") or ""))
            for g in it.get("genres") or []:
                genre_counter[str(g)] += 3
        if is_played:
            played_titles.append(str(it.get("name") or ""))
            for g in it.get("genres") or []:
                genre_counter[str(g)] += 2

    top_genres = [g for g, _ in genre_counter.most_common(6)]
    return {
        "top_genres": top_genres,
        "favorites": favorites[:12],
        "played_sample": played_titles[:15],
        "completed_in_hakoniwa": watch_signals.get("completed_recent") or [],
        "shelved_count": len(watch_signals.get("shelved") or []),
        "avg_item_minutes": watch_signals.get("avg_item_minutes"),
    }


async def panorama(
    conn: asyncpg.Connection,
    emby: _cinema.Client | None,
    media_client: cinema_media.Client,
    *,
    owner: str,
    now: datetime,
) -> dict[str, Any]:
    """秒级全库全景：媒体库规模、继续观看、超过 14 天没再看的未完播记录、口味画像、在追订阅与片库健康度计数。"""
    hidden = await _cinema.load_continue_hidden(conn, owner)
    watches = await _cinema.recent_watches(conn, limit=15)
    watch_sig = await load_watch_signals(conn, now, owner=owner)
    subs = await cinema_media.list_subscriptions(conn, owner, limit=15)
    jobs = await cinema_media.list_jobs(conn, owner, limit=10)

    emby_ov: dict[str, Any] = {"total_items": 0, "views": [], "continue": [], "latest": []}
    cat_items: list[dict[str, Any]] = []
    if emby is not None:
        ov_task = emby.library_overview(hidden_ids=hidden, latest_per_view=6)
        cat_task = emby.catalog(sort="rating", size=250)
        emby_ov, cat_res = await asyncio.gather(ov_task, cat_task)
        cat_items = cat_res.get("items") or []

    for c in emby_ov.get("continue") or []:
        if c.get("id"):
            c["capsule"] = deep_link_play(c["id"], c.get("series") or c.get("name") or "继续观看")

    health_counts: dict[str, Any] | None = None
    try:
        aud = await media_client.library_audit(limit=5)
        if aud.get("ok"):
            health_counts = aud.get("counts")
    except cinema_media.CinemaMediaError:
        health_counts = None

    taste = summarize_taste(cat_items, watch_sig)
    return {
        "ok": True,
        "mode": "panorama",
        "sampled_at": now.isoformat(timespec="seconds"),
        **emby_ov,
        "shelved": watch_sig["shelved"],
        "taste": taste,
        "recent_watches": watches,
        "active_jobs": [j for j in jobs if j.get("status") != "in_library"][:6],
        "subscriptions": subs[:10],
        "health_counts": health_counts,
        "hint": (
            "continue 是继续观看；shelved 是曾看到一定进度、之后超过 14 天没有再看也没看完的记录，"
            "只说明这些天没看，不代表用户还想不想接着看。两者都自带可直接发进对话的播放胶囊链接。"
            "taste.avg_item_minutes 是观看记录里片长的平均值，没有片长记录时为 null。"
            "查具体缺集/孤儿/字幕/洗版明细用 op='audit'；按口味推荐用 op='recommend'。"
        ),
    }


async def audit(
    emby: _cinema.Client | None,
    media_client: cinema_media.Client,
    *,
    limit: int = 20,
) -> dict[str, Any]:
    """深度片库体检：真孤儿待整理、在追剧缺集、刮削残缺、洗版候选、以及 Emby 近期影片字幕缺失核对。"""
    raw = await media_client.library_audit(limit=limit)
    if not raw.get("ok"):
        return {"ok": False, "error": cinema_media.explain_alice_error(raw) or raw.get("error") or "片库体检失败"}

    emby_missing_zh_subs: list[dict[str, Any]] = []
    if emby is not None:
        try:
            recent_cat = await emby.catalog(sort="added", watched="unplayed", kind="movie", size=8)
            iids = [str(cit.get("id") or "") for cit in (recent_cat.get("items") or [])[:8] if cit.get("id")]
            details = await asyncio.gather(*(emby.item(iid) for iid in iids), return_exceptions=True)
            for det in details:
                if not isinstance(det, dict):
                    continue
                specs = det.get("specs") or {}
                subs = specs.get("subs") or []
                has_zh = any("中" in s for s in subs) or any(s.get("zh") for s in (det.get("subtitles") or []))
                if not has_zh and det.get("type") == "Movie":
                    emby_missing_zh_subs.append({
                        "id": str(det.get("id") or ""),
                        "name": det.get("name"),
                        "year": det.get("year"),
                        "subs": subs,
                    })
        except _cinema.CinemaError:
            pass

    out = dict(raw)
    out["emby_recent_missing_zh_subs"] = emby_missing_zh_subs
    out["governance_note"] = (
        "可逆动作（reidentify 纠偏、fill_missing 补缺集、auto_subtitle 补字幕、catchup 追更）可直接调 op='maintain' 执行；"
        "洗版替换（propose_upgrade）与孤儿/重复清理（propose_cleanup）调用 op='maintain' 只会生成箱庭拍板卡，未经用户拍板绝不执行。"
    )
    return out


async def _search_bangumi_discover(
    keyword: str,
    *,
    transport: httpx.AsyncBaseTransport | None = None,
    limit: int = 8,
) -> list[dict[str, Any]]:
    if not keyword.strip():
        return []
    body = {
        "keyword": keyword.strip()[:60],
        "sort": "score",
        "filter": {"type": [2], "rank": [">=1", "<=2500"]},
    }
    try:
        async with httpx.AsyncClient(
            transport=transport,
            timeout=10.0,
            follow_redirects=True,
            headers={"User-Agent": "HakoniwaCinema/2.0 (https://hakoniwa.example.com)"},
        ) as cli:
            r = await cli.post(cinema_extras.BANGUMI_SEARCH_URL, params={"limit": max(4, min(limit * 2, 16))}, json=body)
            if r.status_code >= 400:
                return []
            data = (r.json() or {}).get("data") or []
    except Exception:  # noqa: BLE001
        return []
    out: list[dict[str, Any]] = []
    for d in data:
        title = str(d.get("name_cn") or d.get("name") or "").strip()
        if not title:
            continue
        out.append({
            "title": title,
            "original": str(d.get("name") or ""),
            "year": str(d.get("date") or "")[:4],
            "score": (d.get("rating") or {}).get("score"),
            "tags": [str(t.get("name")) for t in (d.get("tags") or [])[:5] if isinstance(t, dict) and t.get("name")],
            "summary": str(d.get("summary") or "").strip()[:140],
        })
    return out


async def recommend(
    conn: asyncpg.Connection,
    emby: _cinema.Client | None,
    *,
    extras_transport: httpx.AsyncBaseTransport | None = None,
    owner: str = "owner",
    q: str = "",
    mood: str = "",
    max_minutes: int = 0,
    kind: str = "",
    limit: int = 6,
) -> dict[str, Any]:
    """双轨懂味推荐：结合真实观影时长/完播/收藏画像 + 当下状态/时长预算，返回『库内现货』与『库外新发现』及一键胶囊。"""
    cap = max(2, min(int(limit or 6), 12))
    hint_text = f"{q} {mood}".strip()
    want_short = bool(
        (0 < int(max_minutes or 0) <= 38)
        or re.search(r"(下饭|吃饭|午休|20\s*分钟|半小时|短片|轻松一集)", hint_text)
    )
    want_movie = bool(
        kind.lower() in ("movie", "电影")
        or int(max_minutes or 0) >= 85
        or re.search(r"(电影|剧场版|两小时|周末晚)", hint_text)
    )

    now = clock.now()
    hidden = await _cinema.load_continue_hidden(conn, owner)
    watch_sig = await load_watch_signals(conn, now, owner=owner)

    all_items: list[dict[str, Any]] = []
    if emby is not None:
        cat = await emby.catalog(sort="rating", size=500, kind=kind if kind in ("movie", "series") else "")
        all_items = cat.get("items") or []

    taste = summarize_taste(all_items, watch_sig)
    top_genres = set(taste["top_genres"])
    in_lib_norms = {cinema_extras._norm(str(it.get("name") or "")) for it in all_items if it.get("name")}  # noqa: SLF001
    in_lib_norms |= {cinema_extras._norm(str(it.get("original") or "")) for it in all_items if it.get("original")}  # noqa: SLF001

    mood_tokens = [t for t in re.split(r"[\s,，、/·]+", hint_text) if len(t) >= 2 and t not in ("推荐", "想看", "下饭", "吃饭", "电影", "番剧")]

    scored_in_lib: list[tuple[float, dict[str, Any]]] = []
    for it in all_items:
        iid = str(it.get("id") or "")
        if not iid or iid in hidden or it.get("played"):
            continue
        itype = str(it.get("type") or "")
        if want_short and itype == "Movie":
            continue
        if want_movie and not want_short and itype == "Series" and kind.lower() in ("movie", "电影"):
            continue
        sc = _parse_score_num(it)
        genres = set(it.get("genres") or [])
        g_hits = sorted(genres & top_genres)
        pts = sc * 1.2 + len(g_hits) * 1.8 + (2.0 if it.get("favorite") else 0.0)
        if want_short and itype == "Series":
            pts += 2.5
        if want_movie and itype == "Movie":
            pts += 2.5
        hay = f"{it.get('name') or ''} {' '.join(genres)}".lower()
        if mood_tokens and any(tok.lower() in hay for tok in mood_tokens):
            pts += 4.0
        why_bits = []
        if g_hits:
            why_bits.append(f"契合常看的{'/'.join(g_hits[:2])}")
        if sc >= 7.5:
            why_bits.append(f"口碑 {sc:.1f}")
        if it.get("unplayed"):
            why_bits.append(f"库内现货共 {it['unplayed']} 集未看")
        elif itype == "Movie":
            why_bits.append("库内现货点开即播")
        capsule = deep_link_play(iid, it["name"]) if itype == "Movie" else deep_link_item(iid, it["name"])
        scored_in_lib.append((pts, {
            "id": iid,
            "name": it.get("name"),
            "type": itype,
            "year": it.get("year"),
            "genres": list(genres)[:3],
            "score": it.get("score") or (f"{sc:.1f}" if sc else ""),
            "in_library": True,
            "why": " · ".join(why_bits) or "库内待看佳作",
            "capsule": capsule,
        }))

    scored_in_lib.sort(key=lambda x: x[0], reverse=True)
    in_library_picks = [row for _, row in scored_in_lib[:cap]]

    # 库外新发现：本季高分放送表 + 按关键词/口味词搜 Bangumi，严格排除已在库条目
    discover_raw: list[dict[str, Any]] = []
    try:
        cal_days = await cinema_extras.fetch_bangumi_calendar(transport=extras_transport)
        for d in cal_days:
            for item in d.get("items") or []:
                discover_raw.append({
                    "title": item.get("name"),
                    "original": item.get("name_jp"),
                    "year": str(item.get("air_date") or "")[:4],
                    "score": item.get("score"),
                    "tags": [d.get("label") or "当季连载"],
                    "summary": f"{d.get('label') or ''}连载新番",
                })
    except Exception:  # noqa: BLE001
        pass

    search_kw = (mood_tokens[0] if mood_tokens else (taste["top_genres"][0] if taste["top_genres"] else ""))
    if search_kw:
        discover_raw.extend(await _search_bangumi_discover(search_kw, transport=extras_transport, limit=cap))

    discover_picks: list[dict[str, Any]] = []
    seen_disc: set[str] = set()
    discover_raw.sort(key=lambda x: float(x.get("score") or 0.0), reverse=True)
    for d in discover_raw:
        t = str(d.get("title") or "").strip()
        nt = cinema_extras._norm(t)  # noqa: SLF001
        norig = cinema_extras._norm(str(d.get("original") or ""))  # noqa: SLF001
        if not nt or nt in seen_disc or nt in in_lib_norms or (norig and norig in in_lib_norms):
            continue
        seen_disc.add(nt)
        sc_val = d.get("score")
        discover_picks.append({
            "title": t,
            "year": d.get("year") or "",
            "score": sc_val,
            "tags": (d.get("tags") or [])[:4],
            "summary": d.get("summary") or "",
            "in_library": False,
            "capsule": deep_link_bring(t),
        })
        if len(discover_picks) >= cap:
            break

    return {
        "ok": True,
        "taste": taste,
        "budget_context": {"want_short_episode": want_short, "want_movie": want_movie, "max_minutes": max_minutes or None},
        "in_library_picks": in_library_picks,
        "discover_picks": discover_picks,
        "capsule_guide": (
            "向用户推荐时，请直接把每部作品对应的 capsule Markdown 链接贴进回复正文："
            "在库作品用户点一下直接拉起放映厅开播/选集；不在库作品点一下直接在放映厅打开搜源转存，零手输片名。"
        ),
    }


def prepare_maintain_proposal(
    *,
    mode: str,
    title: str,
    why: str,
    batch_id: str,
    items: list[dict[str, Any]] | None = None,
    popular: dict[str, Any] | None = None,
    evidence: list[dict[str, str]] | None = None,
    run_id: int | None = None,
) -> dict[str, Any]:
    """构造纯结构化片库维护提案载荷（零核心拍板卡表依赖，供核心 maintain_card_bridge 落盘）。"""
    raw_action: dict[str, Any] = {"type": "cinema_maintain", "mode": mode, "batch_id": batch_id}
    if mode == "popular_on":
        raw_action["popular"] = popular or {"enabled": "on"}
    else:
        raw_action["items"] = items or []
    choices = [
        {
            "label": "开启全自动热榜订阅" if mode == "popular_on" else ("确认洗版替换" if mode == "upgrade" else "移入可恢复隔离区"),
            "does": "accept",
            "then": "可在已处理记录中随时一键撤销恢复",
        },
        {"label": "先不动", "does": "reject"},
    ]
    return {
        "mode": mode,
        "title": title[:120],
        "why": why[:1000],
        "batch_id": batch_id,
        "raw_action": raw_action,
        "key_raw": f"cinema-maintain:{mode}:{batch_id}",
        "choices": choices,
        "evidence": (evidence or [])[:12],
        "run_id": run_id,
    }


async def propose_maintain_card(
    conn: asyncpg.Connection,
    sealer: Sealer,
    today_d: date,
    *,
    mode: str,
    title: str,
    why: str,
    batch_id: str,
    items: list[dict[str, Any]] | None = None,
    popular: dict[str, Any] | None = None,
    evidence: list[dict[str, str]] | None = None,
    run_id: int | None = None,
    create_card_fn: domain_registry.MaintainCardBridgeFn | None = None,
) -> dict[str, Any]:
    """为不可逆/批量片库维护或开启全自动热榜订阅生成提案并经核心桥接创建拍板卡（未经用户拍板绝不执行）。"""
    proposal = prepare_maintain_proposal(
        mode=mode,
        title=title,
        why=why,
        batch_id=batch_id,
        items=items,
        popular=popular,
        evidence=evidence,
        run_id=run_id,
    )
    creator = create_card_fn or domain_registry.get_maintain_card_bridge()
    if creator is not None:
        return await creator(conn, sealer, today_d, proposal)
    return {
        "ok": True,
        "requires_confirm": True,
        "executed": False,
        "persisted": False,
        "confirm_item_id": None,
        "batch_id": proposal["batch_id"],
        "item_count": len(proposal["raw_action"].get("items") or []),
        "card_proposal": proposal,
    }


async def maintain(
    conn: asyncpg.Connection,
    sealer: Sealer,
    today_d: date,
    *,
    sub_action: str,
    owner: str,
    emby: _cinema.Client | None,
    media_client: cinema_media.Client,
    title: str = "",
    item_id: str = "",
    tmdb_id: int | None = None,
    season: int | None = None,
    staging_root: str = "",
    library_folder: str = "",
    media_type: str = "",
    limit: int = 8,
    run_id: int | None = None,
    create_card_fn: domain_registry.MaintainCardBridgeFn | None = None,
) -> dict[str, Any]:
    """片库日常维护分轨入口：
    - 可逆动作直接闭环：reidentify / auto_subtitle / fill_missing / catchup
    - 不可逆清理/洗版强制走拍板卡：propose_upgrade / propose_cleanup
    """
    act = (sub_action or "").strip().lower()

    if act in ("reidentify", "fix_match", "rescrape"):
        if not tmdb_id:
            return {"ok": False, "error": "reidentify 需要指定正确的 tmdb_id（可先用 search/library 核实）"}
        out = await media_client.reidentify(
            tmdb_id=int(tmdb_id),
            staging_root=staging_root,
            library_folder=library_folder,
            media_type=media_type or "movie",
            season=season,
            title_hint=title,
        )
        if out.get("ok") and emby is not None:
            try:
                await emby.refresh_library()
            except _cinema.CinemaError:
                pass
        old_clean = str(out.get("pending_old_library_cleanup") or "").strip()
        if out.get("ok") and old_clean:
            digest = hashlib.sha1(old_clean.encode("utf-8")).hexdigest()[:10]
            out["cleanup_confirm"] = await propose_maintain_card(
                conn, sealer, today_d,
                mode="cleanup",
                title=f"清理错配旧目录：{old_clean.split('/')[-1][:60]}",
                why=f"已按正确 TMDB #{tmdb_id}《{out.get('title')}》重新识别入库；原错配目录 `{old_clean}` 待你拍板移入可恢复隔离区。",
                batch_id=f"reidclean-{today_d.strftime('%Y%m%d')}-{digest}",
                items=[{"op": "quarantine_remove", "scope": "clean", "path": old_clean, "label": old_clean[:140]}],
                evidence=[{"label": old_clean[:60], "text": f"新条目《{out.get('title')}》已入库；移除旧错配目录至 /media/.quarantine（可一键撤销）"}],
                run_id=run_id,
                create_card_fn=create_card_fn,
            )
        return out

    if act in ("auto_subtitle", "fill_subtitle", "subtitle_fix"):
        if emby is None:
            return {"ok": False, "error": "Emby 未就绪，无法在线补字幕"}
        iid = str(item_id or "").strip()
        if not iid and title:
            cat = await emby.catalog(q=title, size=5)
            hits = cat.get("items") or []
            if not hits:
                cat_ep = await emby.catalog(q=title, kind="episode", size=5)
                hits = cat_ep.get("items") or []
            if not hits:
                return {"ok": False, "error": f"Emby 片库里找不到「{title}」"}
            iid = str(hits[0]["id"])
        if not iid:
            return {"ok": False, "error": "auto_subtitle 需要 item_id 或 title"}
        cands = await emby.search_subtitles(iid, lang="chi")
        if not cands:
            return {"ok": False, "id": iid, "error": "在线字幕源暂未搜到匹配该集的中文字幕（已自动拦截错集/错番字幕）"}
        best = cands[0]
        dl = await emby.download_subtitle(iid, best["id"])
        out_sub: dict[str, Any] = {
            "ok": True,
            "action": "auto_subtitle",
            "id": iid,
            "picked_subtitle": best,
            "subtitles": dl.get("subtitles") or [],
        }
        if best.get("match_note"):
            out_sub["match_note"] = best["match_note"]
        return out_sub

    if act in ("fill_missing", "missing_fill"):
        # 体检只列出部分缺集；未命中不是齐全，提交也不代表入库或可播放。
        out: dict[str, Any] = {
            "ok": False, "action": "fill_missing", "verified": False,
            "submitted": [], "duplicates": [], "failed": [],
        }
        if item_id:
            return {**out, "error": "缺集清单不含 Emby 条目编号，无法核实指定作品，未提交"}
        try:
            aud = await media_client.library_audit(limit=30)
        except cinema_media.CinemaMediaError:
            return {**out, "error": "片库体检暂不可用，未提交"}
        rows = aud.get("missing_episodes")
        if aud.get("ok") is not True or aud.get("error") or not isinstance(rows, list):
            reason = cinema_media.scrub_sensitive_text(aud.get("error"), fallback="体检未返回缺集清单")
            return {**out, "error": reason}
        if any(not isinstance(r, dict) or not isinstance(r.get("title"), str) or not r["title"].strip()
               or not isinstance(r.get("missing_episodes"), list) for r in rows):
            return {**out, "error": "缺集清单不完整，未提交"}
        if not rows:
            return {**out, "ok": True, "note": "本次体检未列出缺集，未提交；不能据此确认指定剧集齐全"}

        # 下游只能按片名和集号提交，不能用子串替代指定作品，也不能丢掉季号。
        titles = Counter(r["title"].strip().casefold() for r in rows)
        selected = [
            r for r in rows
            if (not title or r["title"].strip().casefold() == title.strip().casefold())
            and (not tmdb_id or str(r.get("tmdb_id")) == str(tmdb_id))
            and (not season or str(r.get("season")) == str(season))
        ]
        if not selected:
            return {**out, "error": "本次缺集清单没有与指定条件一致的作品，未提交"}
        if any(titles[r["title"].strip().casefold()] > 1 for r in selected):
            return {**out, "error": "同名作品或多季无法仅凭片名和集号区分，未提交"}
        if season or any(str(r.get("season")) != "1" for r in selected):
            return {**out, "error": "当前提交入口无法锁定季号，未提交"}

        for row in selected:
            episodes = row["missing_episodes"]
            if not episodes or any(not str(ep).isascii() or not str(ep).isdecimal() or int(ep) <= 0 for ep in episodes):
                return {**out, "error": "缺集编号不完整，未提交"}
            if len(set(map(int, episodes))) != len(episodes):
                return {**out, "error": "缺集编号重复，未提交"}
        out["missing_shows"] = selected[:5]
        cap_eps = max(1, min(int(limit or 3), 5))
        plan = []
        for row in selected:
            show = row.get("tmdb_id")
            for ep in row["missing_episodes"][:cap_eps - len(plan)]:
                target = (show, int(ep)) if type(show) is int and 0 < show < 2**31 else None
                plan.append((f"{row['title']} 第{ep}集", target))
            if len(plan) >= cap_eps:
                break
        # save_source strips and clips its entire query, including the episode suffix.
        if any(len(query.strip()) > 100 for query, _ in plan):
            return {**out, "error": "片名加集号超过提交入口的 100 字限制，无法保留完整目标，本次未提交"}
        targets = [target for _, target in plan if target is not None]
        if len(targets) != len(set(targets)):
            return {**out, "error": "本次清单内有重复的作品与集号，未提交"}
        # Count audit entries, not distinct episodes or outstanding work. Never
        # count the preview alone, and never expand the capped plan on a skip.
        matched = sum(len(row["missing_episodes"]) for row in selected)
        outside = matched - len(plan)
        out["batch_scope"] = {"matched_entries": matched, "planned_entries": len(plan), "outside_batch": outside}
        if outside:
            out["note"] = f"本次体检另有 {outside} 条匹配记录未排入本批，不会自动续办。"
        async with cinema_media.claim_fill_targets(conn, owner, targets) as busy:
            if busy:
                out["local_busy"] = [{"title": query} for query, target in plan if target in busy]
            for index, (ep_q, target) in enumerate(plan):
                if target in busy:
                    continue
                try:
                    res = await media_client.save(ep_q, pick=1)
                except cinema_media.CinemaMediaError:
                    res = None
                if not cinema_media.confirmed_save_receipt(res):
                    remaining = [{"title": query} for query, key in plan[index + 1:] if key not in busy]
                    return {**out, "unconfirmed": {"title": ep_q}, "not_attempted": remaining,
                            "error": "未拿到明确的提交回执，先核对状态，勿重复提交"}
                rec = await cinema_media.record_job(
                    conn, owner, today_d, title=ep_q, pick=1, result=res,
                    expected_tmdb_id=target[0] if target else None,
                )
                bucket = {"submitted": "submitted", "duplicate": "duplicates", "failed": "failed"}[rec["status"]]
                out[bucket].append(rec)
        if out.get("local_busy"):
            return {**out, "error": "本地有重叠的提交请求，重叠集数这次没再提交，尚未确认上游是否接手。"
                                    + ("另有剧集提交失败，原因见失败回执。" if out["failed"] else "")}
        if out["failed"]:
            return {**out, "error": "有剧集提交失败，原因见失败回执"}
        return {**out, "ok": True, "note": "这里只是提交回执，尚未核实入库与播放状态。" + out.get("note", "")}

    if act in ("catchup", "catchup_subscriptions"):
        return await media_client.catchup_subscriptions(apply=True)

    if act in ("propose_upgrade", "upgrade"):
        aud = await media_client.library_audit(limit=40)
        ups = aud.get("upgrade_candidates") or []
        if title:
            ql = title.lower()
            ups = [u for u in ups if ql in str(u.get("title") or "").lower() or ql in str(u.get("target") or "").lower()]
        ups = ups[: max(1, min(int(limit or 8), 20))]
        if not ups:
            return {"ok": True, "requires_confirm": False, "note": "没有符合条件的安全洗版候选"}
        items = []
        ev = []
        for u in ups:
            tgt = str(u["target"])
            rel_tgt = tgt.removeprefix("/media/clean-strm/")
            cand = str(u["candidate_source"])
            c_badges = "·".join((u.get("candidate_specs") or {}).get("badges") or []) or "高分源"
            e_badges = "·".join((u.get("existing_specs") or {}).get("badges") or []) or "旧源"
            lbl = str(u.get("title") or rel_tgt)
            items.append({"op": "upgrade_replace", "target": rel_tgt, "candidate_source": cand, "label": lbl[:140]})
            ev.append({
                "label": lbl[:60],
                "text": f"保留新源 [{c_badges}·评分{u.get('candidate_score')}] ← 替换旧链 [{e_badges}·评分{u.get('existing_score')}]（旧 STRM 备份至隔离区）"[:200],
            })
        digest = hashlib.sha1("|".join(i["target"] for i in items).encode("utf-8")).hexdigest()[:10]
        bid = f"up-{today_d.strftime('%Y%m%d')}-{digest}"
        card_title = f"片库洗版替换：{items[0]['label']}" + (f" 等 {len(items)} 项" if len(items) > 1 else "")
        why = (
            f"在待整理区检出 {len(items)} 项更高规格同集片源（已排除 OVA/特典错配）。"
            "确认后仅更新本地 STRM 指向并将旧版本移入 /media/.quarantine 隔离区，绝不删 115 网盘原件，支持一键撤销。"
        )
        return await propose_maintain_card(
            conn, sealer, today_d, mode="upgrade", title=card_title, why=why,
            batch_id=bid, items=items, evidence=ev, run_id=run_id,
            create_card_fn=create_card_fn,
        )

    if act in ("propose_cleanup", "cleanup", "quarantine"):
        aud = await media_client.library_audit(limit=40)
        targets_raw: list[dict[str, Any]] = []
        ev = []
        if staging_root:
            targets_raw.append({"op": "quarantine_remove", "scope": "staging", "path": staging_root, "label": staging_root[:140]})
            ev.append({"label": staging_root[:60], "text": "从待整理区移入 /media/.quarantine 隔离区（不删 115 网盘原件，可一键撤销）"})
        else:
            pool_list = list(aud.get("true_orphans") or []) + list(aud.get("duplicate_staging") or [])
            if title:
                ql = title.lower()
                pool_list = [
                    x for x in pool_list
                    if ql in str(x.get("staging_root") or "").lower() or ql in str(x.get("title") or x.get("guessed_title") or "").lower()
                ]
            for x in pool_list[: max(1, min(int(limit or 8), 20))]:
                sr = str(x.get("staging_root") or "")
                if not sr:
                    continue
                reason = x.get("reason") or f"已入库作品《{x.get('title')}》的冗余暂存目录（{x.get('unimported_files')} 个未用条目）"
                targets_raw.append({"op": "quarantine_remove", "scope": "staging", "path": sr, "label": sr[:140]})
                ev.append({"label": sr[:60], "text": f"{reason} → 移入本地可恢复隔离区（115 原件不动）"[:200]})
        if not targets_raw:
            return {"ok": True, "requires_confirm": False, "note": "没有匹配的待清理孤儿或冗余目录"}
        digest = hashlib.sha1("|".join(i["path"] for i in targets_raw).encode("utf-8")).hexdigest()[:10]
        bid = f"clean-{today_d.strftime('%Y%m%d')}-{digest}"
        card_title = f"隔离待整理积压目录：{targets_raw[0]['label']}" + (f" 等 {len(targets_raw)} 项" if len(targets_raw) > 1 else "")
        why = (
            f"共 {len(targets_raw)} 个未入库孤儿或重复暂存目录。"
            "确认后移入 /media/.quarantine 可恢复隔离区并刷新视图，绝不触碰 115 网盘原件，可随时一键撤销。"
        )
        return await propose_maintain_card(
            conn, sealer, today_d, mode="cleanup", title=card_title, why=why,
            batch_id=bid, items=targets_raw, evidence=ev, run_id=run_id,
            create_card_fn=create_card_fn,
        )

    return {
        "ok": False,
        "error": "maintain 的 action 只能是：reidentify / auto_subtitle / fill_missing / catchup（可逆直接执行），或 propose_upgrade / propose_cleanup（生成拍板卡）",
    }
