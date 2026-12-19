"""Cinema 域 MCP 编排、拍板卡整理执行与影音例行域侧实现（Step 5.2 PR 3）。

职责：
1. 承接从 `nijika_mcp.py` 抽离的全部 `nijika_cinema_op` 影音库查询/管理/体检/推荐/点播/追番/热榜/运维编排；
2. 承接 `card_actions.py` 的 `cinema_maintain` 拍板执行与撤销实现（`execute_cinema_maintain_local` / `undo_cinema_maintain_local`）；
3. 承接 `media_routines.py` 的 Cinema 侧例行执行实现（`run_cinema_media_routine_local`）；
4. 保持 Cinema 域独立：零导入 `nijika_mcp`、`nijika_bridge`、`routines`、`media_routines`、`card_actions`、`confirm_cards`、`http_core` 或 `music*`。
"""

from __future__ import annotations

from datetime import date, datetime
import re
from typing import Any

import asyncpg

from . import cinema as _cinema
from . import cinema_curator, cinema_extras, cinema_media, cinema_ops, clock, domain_registry
from .auth import NIJIKA_SCOPE_HINT, Principal, can_nijika


def check_nijika_scope(who: Principal) -> None:
    if not can_nijika(who):
        raise PermissionError(f"403 {NIJIKA_SCOPE_HINT}")


def _cinema_client(st: Any, *, status: bool) -> cinema_media.Client:
    client_type = cinema_media.StatusClient if status else cinema_media.Client
    return client_type(st.settings, transport=getattr(st, "cinema_media_transport", None))


def _emby_client(st: Any) -> _cinema.Client:
    return _cinema.Client(_cinema.load(st.settings), transport=getattr(st, "cinema_transport", None))


def _cinema_owner(who: Principal) -> str:
    return who.actor if who.kind == "owner" else "owner:dev"


_slim_emby_detail = cinema_curator.slim_emby_detail


def _resolve_now(st: Any, now_dt: datetime | None) -> datetime:
    if now_dt is not None:
        return now_dt
    brain = getattr(st, "brain", None)
    if brain is not None and hasattr(brain, "now_fn"):
        return brain.now_fn()
    if hasattr(st, "now_fn"):
        return st.now_fn()
    settings = getattr(st, "settings", None)
    tz_name = getattr(settings, "timezone", None) if settings is not None else None
    return clock.now(tz_name)


async def _resolve_emby_item_id(
    emby: _cinema.Client,
    item_id: str,
    name: str,
    *,
    allow_top: bool,
) -> tuple[str | None, list[dict[str, Any]], str | None]:
    raw_id = str(item_id or "").strip()
    if raw_id:
        return _cinema.check_id(raw_id), [], None
    if not name:
        return None, [], "需要 item_id 或片名（title/q）"
    res = await emby.catalog(q=name, size=6)
    items = res.get("items") or []
    if not items:
        res_ep = await emby.catalog(q=name, kind="episode", size=6)
        items = res_ep.get("items") or []
    if not items:
        return None, [], f"Emby 片库里找不到「{name}」"
    low = name.strip().lower()
    exact = [
        x for x in items
        if str(x.get("name") or "").strip().lower() == low
        or str(x.get("original") or "").strip().lower() == low
    ]
    if len(exact) == 1:
        hit = exact[0]
        return hit["id"], [x for x in items if x["id"] != hit["id"]], None
    if len(items) == 1 or allow_top:
        return items[0]["id"], items[1:], None
    return None, items, f"Emby 片库匹配到 {len(items)} 部作品，请传 item_id 指定具体条目"


async def nijika_cinema_op(
    st: Any,
    who: Principal,
    *,
    op: str,
    title: str = "",
    pick: int = 1,
    limit: int = 0,
    q: str = "",
    season: int | None = None,
    tmdb_id: int | None = None,
    enabled: str | bool | None = None,
    movie: str | bool | None = None,
    tv: str | bool | None = None,
    anime: str | bool | None = None,
    times: str = "",
    weekdays: str = "",
    routine_id: int | None = None,
    action_json: str = "",
    view: str = "",
    item_id: str = "",
    action: str = "",
    sort: str = "",
    watched: str = "",
    genre: str = "",
    year: str = "",
    kind: str = "",
    offset: int = 0,
    mood: str = "",
    max_minutes: int = 0,
    staging_root: str = "",
    library_folder: str = "",
    episode: int | None = None,
    run_id: int | None = None,
    now_dt: datetime | None = None,
    create_card_fn: domain_registry.MaintainCardBridgeFn | None = None,
    routine_handler: Any = None,
) -> dict[str, Any]:
    """Emby 影音库直连浏览/管理 + 全库全景/体检/口味推荐 + 多入口接手/快速入库/拍板卡维护 + Bangumi 追番放送表 + 电影点播 + 新番订阅 + 热门定时 + 影音机器只读面 + 影音例行。

    门禁与其它虹夏工具相同（nijika 或 write+sealed）。Emby 直连复用 cinema.Client（同机 API key）；
    转存/订阅写 115 与 MoviePilot 复用 Alice alice_media；不回裸链接、不静默删除盘上片源。
    """
    check_nijika_scope(who)
    raw_act = (op or "").strip().lower()
    act = raw_act
    manage_shortcut = ""
    maintain_shortcut = ""
    if act in ("ingest", "save_source"):
        act = "save"
    if act in ("sync_ingest", "fast_ingest", "organize", "organize_now"):
        act = "sync_ingest"
    if act in ("resolve", "resolve_input", "intake", "link"):
        act = "resolve"
    if act in ("panorama", "full_overview"):
        act = "panorama"
    if act in ("audit", "checkup", "doctor", "inspect"):
        act = "audit"
    if act in ("recommend", "rec", "picks", "discover"):
        act = "recommend"
    if act in ("maintain", "curate", "reidentify", "fill_missing", "auto_subtitle", "catchup", "propose_upgrade", "propose_cleanup"):
        if act != "maintain":
            maintain_shortcut = act
        act = "maintain"
    if act in ("find_sources", "sources"):
        act = "search"
    if act in ("sub", "anime_sub", "subscribe_anime"):
        act = "subscribe"
    if act in ("subs", "list_subs", "subscribe_list", "subscribe_status"):
        act = "subscriptions"
    if act in ("popular_status", "popular_set", "hot", "popularsubscribe"):
        act = "popular"
    if act in ("machines", "machine", "fleet", "media_ops", "ops_status", "health", "media_health"):
        act = "ops"
    if act in ("routines", "media_routine", "teach", "schedule_media"):
        act = "routine"
    if act in ("browse", "list", "emby", "emby_list", "all"):
        act = "catalog"
    if act in ("views", "overview", "continue", "watching"):
        act = "home"
    if act in ("detail", "details", "info", "episodes"):
        act = "item"
    if act in ("calendar", "bangumi", "season", "airing"):
        act = "schedule"
    if act in (
        "mark", "played", "unplayed", "watched", "unwatched",
        "favorite", "unfavorite", "fav", "unfav",
        "hide_continue", "unhide_continue",
        "refresh", "scan", "subtitles", "subtitle", "sub_search", "sub_download",
    ):
        manage_shortcut = act
        act = "manage"
    if episode is not None and act != "item":
        return {"ok": False, "error": "episode 只用于 item 只读查询，不会代为执行其他操作"}
    # 破坏性机器操作：本工具面明确不做（愿景不扩大生产/重启授权）
    if act in ("restart", "reboot", "redeploy", "deploy", "shell", "exec", "kill"):
        return {
            "ok": False,
            "readonly": True,
            "error": "影音 ops 面只读：不重启、不部署、不跑 shell。查状态用 op=ops；改热门用 popular。",
            "authorization": "destructive_machine_ops_not_granted",
            "hint": "要动机器需用户当面授权后再走手派或专用流程，不走本工具。",
        }
    if act in ("delete", "remove", "drop", "purge"):
        return {
            "ok": False,
            "error": "为防误删盘上片源，影音库管理不支持直接删除影片文件；可标记已看/收藏/隐藏继续观看/刷库/补字幕。",
            "authorization": "destructive_media_delete_not_granted",
        }
    raw_input_full = str(title or q or "").strip()[:600]
    name = " ".join(str(title or q or "").split())[:100]
    owner = _cinema_owner(who)
    eff_now = _resolve_now(st, now_dt)
    day = eff_now.date()
    client = _cinema_client(st, status=act == "status")
    emby_ready = _cinema.load(st.settings).ready
    season_n = None
    if season not in (None, "", 0, "0"):
        try:
            season_n = max(1, int(season))
        except (TypeError, ValueError):
            season_n = None
    tmdb_n = None
    if tmdb_id not in (None, "", 0, "0"):
        try:
            tmdb_n = int(tmdb_id)
        except (TypeError, ValueError):
            tmdb_n = None

    try:
        if act == "panorama":
            async with st.pool.acquire() as conn:
                if emby_ready:
                    async with _emby_client(st) as emby:
                        return await cinema_curator.panorama(conn, emby, client, owner=owner, now=eff_now)
                return await cinema_curator.panorama(conn, None, client, owner=owner, now=eff_now)

        if act == "audit":
            if emby_ready:
                async with _emby_client(st) as emby:
                    return await cinema_curator.audit(emby, client, limit=limit or 20)
            return await cinema_curator.audit(None, client, limit=limit or 20)

        if act == "recommend":
            tr = getattr(st, "cinema_extras_transport", None)
            async with st.pool.acquire() as conn:
                if emby_ready:
                    async with _emby_client(st) as emby:
                        return await cinema_curator.recommend(
                            conn, emby, extras_transport=tr, owner=owner,
                            q=name, mood=mood, max_minutes=max_minutes, kind=kind, limit=limit or 6,
                        )
                return await cinema_curator.recommend(
                    conn, None, extras_transport=tr, owner=owner,
                    q=name, mood=mood, max_minutes=max_minutes, kind=kind, limit=limit or 6,
                )

        if act == "resolve":
            if not raw_input_full:
                return {"ok": False, "error": "需要片名、磁力链、115 分享链或 Bangumi/TMDB/豆瓣链接"}
            auto_act = (action or "").strip().lower()
            out_r = await client.resolve_input(
                raw_input_full, auto_action=auto_act, pick=max(1, min(int(pick or 1), 20)), season=season_n,
            )
            if out_r.get("input_kind") == "direct_link" and out_r.get("ok"):
                async with st.pool.acquire() as conn:
                    rec_j = await cinema_media.record_job(
                        conn, owner, day,
                        title=cinema_media.scrub_sensitive_text(out_r.get("title") or out_r.get("link_type") or "直投任务", fallback="直投任务"),
                        pick=1,
                        result={"ok": True, "kind": out_r.get("link_type") or "直投", "path": "/云下载", "message": out_r.get("message") or "已投递", "duplicate": out_r.get("duplicate")},
                    )
                out_r["job"] = rec_j
            elif auto_act == "save" and isinstance(out_r.get("action_result"), dict):
                safe_t = cinema_media.scrub_sensitive_text(out_r.get("title") or out_r.get("query") or name, fallback="点播任务")
                async with st.pool.acquire() as conn:
                    out_r["job"] = await cinema_media.record_job(
                        conn, owner, day, title=safe_t,
                        pick=max(1, int(pick or 1)), result=out_r["action_result"],
                    )
            elif auto_act == "subscribe" and isinstance(out_r.get("action_result"), dict):
                async with st.pool.acquire() as conn:
                    out_r["subscription"] = await cinema_media.record_subscription(conn, owner, day, result=out_r["action_result"])
            return out_r

        if act == "sync_ingest":
            res_ing = await client.sync_ingest(title=name, only_root=staging_root)
            async with st.pool.acquire() as conn:
                ref_j = await cinema_media.refresh_jobs(conn, client, owner, limit=10)
            if emby_ready and (res_ing.get("classify_rc") == 0 or ref_j.get("updated")):
                try:
                    async with _emby_client(st) as emby:
                        await emby.refresh_library()
                except _cinema.CinemaError:
                    pass
            return {"ok": bool(res_ing.get("ok", True)), **res_ing, "jobs_refresh": ref_j}

        if act == "maintain":
            sub_m = (action or maintain_shortcut or "").strip().lower()
            async with st.pool.acquire() as conn:
                if emby_ready:
                    async with _emby_client(st) as emby:
                        return await cinema_curator.maintain(
                            conn, st.sealer, day, sub_action=sub_m, owner=owner, emby=emby, media_client=client,
                            title=name, item_id=item_id, tmdb_id=tmdb_n, season=season_n,
                            staging_root=staging_root, library_folder=library_folder, media_type=kind,
                            limit=limit or 8, run_id=run_id, create_card_fn=create_card_fn,
                        )
                return await cinema_curator.maintain(
                    conn, st.sealer, day, sub_action=sub_m, owner=owner, emby=None, media_client=client,
                    title=name, item_id=item_id, tmdb_id=tmdb_n, season=season_n,
                    staging_root=staging_root, library_folder=library_folder, media_type=kind,
                    limit=limit or 8, run_id=run_id, create_card_fn=create_card_fn,
                )

        if act == "home" or (act in ("catalog", "library") and (action or "").strip().lower() in ("home", "overview")):
            async with st.pool.acquire() as conn:
                hidden = await _cinema.load_continue_hidden(conn, owner)
                watches = await _cinema.recent_watches(conn, limit=15)
            async with _emby_client(st) as emby:
                ov = await emby.library_overview(hidden_ids=hidden, latest_per_view=max(1, min(int(limit or 8), 20)))
            return {
                "ok": True,
                "mode": "overview",
                **ov,
                "recent_watches": watches,
                "hint": "views 是 Emby 全部媒体库与条目/未看统计；continue 是继续观看；查完整片单用 op=catalog（支持 view/watched/genre/year/sort/offset/limit，单页最多 500）。",
            }

        if act == "catalog" or (act == "library" and not name):
            act_low = (action or "").strip().lower()
            fav_flag = act_low in ("favorite", "fav", "收藏")
            async with _emby_client(st) as emby:
                cat = await emby.catalog(
                    view=view,
                    sort=sort or "added",
                    offset=offset,
                    size=limit or 200,
                    watched=watched,
                    genre=genre,
                    year=year,
                    kind=kind,
                    favorite=fav_flag,
                    q=name,
                )
            return {
                "ok": True,
                "mode": "catalog",
                **cat,
                "hint": (
                    f"共 {cat['total']} 部，本页 {cat['returned']} 部（offset={cat['offset']}）。"
                    + ("还有下一页，把 offset 设为 offset+returned 即可拿全库。" if cat["has_more"] else "已到末尾。")
                    + "看单部详情/分集用 op=item；标已看/收藏/刷库/搜字幕用 op=manage。"
                ),
            }

        if act == "item":
            async with _emby_client(st) as emby:
                if episode is not None:
                    if tmdb_n or year or view or len(raw_input_full) > 100 or (title and q and title != q):
                        return {"ok": False, "error": "无法核实这些限定条件，请用剧集条目和季集号查询"}
                    return await cinema_curator.episode_capsule(
                        emby, title=name, item_id=item_id.strip(), season=season or 0, episode=episode,
                    )
                iid, others, err = await _resolve_emby_item_id(emby, item_id, name, allow_top=True)
                if err or not iid:
                    return {"ok": False, "error": err or "找不到该影片"}
                detail = await emby.item(iid)
                if detail.get("type") == "Series" and season_n is not None:
                    seasons = detail.get("seasons") or []
                    picked_s = next((s for s in seasons if s.get("index") == season_n), None)
                    if not picked_s:
                        return {"ok": False, "error": f"当前片库未列出第{season_n}季"}
                    detail["season_id"] = picked_s["id"]
                    detail["episodes"] = await emby.episodes(iid, picked_s["id"])
            out_detail = _slim_emby_detail(detail)
            res: dict[str, Any] = {"ok": True, "item": out_detail}
            if others:
                res["other_matches"] = others[:5]
            res["hint"] = "标已看/未看/收藏/隐藏继续观看/刷库/搜下字幕用 op=manage（传 item_id 与 action）。"
            return res

        if act == "manage":
            sub_act = (action or manage_shortcut or "").strip().lower()
            if not sub_act or sub_act == "mark":
                return {
                    "ok": False,
                    "error": "manage 需要 action：played / unplayed / favorite / unfavorite / hide_continue / unhide_continue / refresh / sub_search / sub_download",
                }
            if sub_act in ("delete", "remove", "drop", "purge"):
                return {
                    "ok": False,
                    "error": "为防误删盘上片源，不支持直接删除影片文件；可标记已看/收藏/隐藏继续观看/刷库/补字幕。",
                    "authorization": "destructive_media_delete_not_granted",
                }
            if sub_act in ("refresh", "scan"):
                raw_iid = str(item_id or "").strip()
                async with _emby_client(st) as emby:
                    iid = ""
                    if raw_iid or name:
                        resolved, cands, err = await _resolve_emby_item_id(emby, raw_iid, name, allow_top=False)
                        if err or not resolved:
                            return {"ok": False, "error": err or "找不到该影片", "candidates": cands}
                        iid = resolved
                    refreshed = await emby.refresh_library(iid)
                return {
                    "ok": True,
                    "action": "refresh",
                    **refreshed,
                    "hint": "已触发 Emby 扫描刷新（后台异步完成）。",
                }
            if sub_act in ("hide_continue", "hide", "unhide_continue", "unhide", "show_continue"):
                hide = sub_act in ("hide_continue", "hide")
                raw_iid = str(item_id or "").strip()
                if not raw_iid:
                    async with _emby_client(st) as emby:
                        resolved, cands, err = await _resolve_emby_item_id(emby, "", name, allow_top=False)
                        if err or not resolved:
                            return {"ok": False, "error": err or "需要 item_id 或片名", "candidates": cands}
                        raw_iid = resolved
                async with st.pool.acquire() as conn:
                    res_h = await _cinema.set_continue_hidden(conn, owner, raw_iid, hide)
                return {"ok": True, "action": "hide_continue" if hide else "unhide_continue", **res_h}
            async with _emby_client(st) as emby:
                lookup_name = "" if (sub_act in ("sub_search", "subtitles", "subtitle", "sub_download") and str(item_id or "").strip()) else name
                iid, cands, err = await _resolve_emby_item_id(emby, item_id, lookup_name, allow_top=False)
                if err or not iid:
                    return {"ok": False, "error": err or "需要 item_id 或片名", "candidates": cands}
                if sub_act in ("played", "watched", "mark_played", "unplayed", "unwatched", "mark_unplayed"):
                    flag = sub_act in ("played", "watched", "mark_played")
                    res_p = await emby.set_played(iid, flag)
                    return {"ok": True, "action": "played" if flag else "unplayed", **res_p}
                if sub_act in ("favorite", "fav", "star", "unfavorite", "unfav", "unstar"):
                    flag = sub_act in ("favorite", "fav", "star")
                    res_f = await emby.set_favorite(iid, flag)
                    return {"ok": True, "action": "favorite" if flag else "unfavorite", **res_f}
                if sub_act in ("sub_search", "subtitles", "subtitle"):
                    lang_raw = (q or "").strip().lower() if str(item_id or "").strip() else "chi"
                    lang = lang_raw if lang_raw in _cinema.SUB_LANGS else "chi"
                    subs = await emby.search_subtitles(iid, lang=lang)
                    return {
                        "ok": True,
                        "action": "sub_search",
                        "id": iid,
                        "lang": lang,
                        "items": subs,
                        "hint": "选好字幕 id 后调用 op=manage, action=sub_download, item_id=..., q=<subtitle_id> 写入 Emby。",
                    }
                if sub_act == "sub_download":
                    sub_id = (q or title or "").strip()
                    if not sub_id:
                        return {"ok": False, "error": "sub_download 需要在 q 中传入字幕 id"}
                    dl = await emby.download_subtitle(iid, sub_id)
                    return {"ok": True, "action": "sub_download", **dl}
            return {
                "ok": False,
                "error": f"不支持的 manage action：{sub_act}（支持 played/unplayed/favorite/unfavorite/hide_continue/unhide_continue/refresh/sub_search/sub_download）",
            }

        if act == "schedule":
            tr = getattr(st, "cinema_extras_transport", None)
            try:
                days = await cinema_extras.fetch_bangumi_calendar(transport=tr)
            except Exception as exc:  # noqa: BLE001
                return {"ok": False, "error": f"Bangumi 放送表拉不到：{type(exc).__name__}"}
            emby_series: list[dict[str, Any]] = []
            emby_ok = False
            if _cinema.load(st.settings).ready:
                try:
                    async with _emby_client(st) as emby:
                        emby_series = await emby.emby_series_index(limit=1200)
                        emby_ok = True
                except _cinema.CinemaError:
                    emby_series = []
            subs: list[dict[str, Any]] = []
            try:
                sres = await client.subscribe_list(limit=40)
                subs = [s for s in (sres.get("subscriptions") or []) if isinstance(s, dict)]
            except cinema_media.CinemaMediaError:
                subs = []
            enriched = cinema_extras.enrich_schedule(days, emby_series=emby_series, subscriptions=subs)
            wd_filter = {w.strip().lower() for w in re.split(r"[,，\s]+", str(weekdays or "").strip()) if w.strip()}
            q_low = name.lower()
            compact_days = []
            for d in enriched.get("days") or []:
                if wd_filter and str(d.get("id")) not in wd_filter and str(d.get("label") or "").lower() not in wd_filter:
                    continue
                row_items = []
                for it in d.get("items") or []:
                    if q_low and q_low not in str(it.get("name") or "").lower() and q_low not in str(it.get("name_jp") or "").lower():
                        continue
                    slim = {k: v for k, v in it.items() if k != "poster" and v not in (None, "", False)}
                    slim["in_library"] = bool(it.get("in_library"))
                    slim["subscribed"] = bool(it.get("subscribed"))
                    row_items.append(slim)
                if row_items or not q_low:
                    compact_days.append({"id": d["id"], "label": d["label"], "items": row_items})
            return {
                "ok": True,
                "emby_checked": emby_ok,
                "emby_series_count": len(emby_series),
                "subscription_count": len(subs),
                "days": compact_days,
                "hint": "已结合 Bangumi 评分、Emby 在库状态(in_library/unplayed)与 MoviePilot 订阅状态(subscribed)交叉比对；想追哪部直接 op=subscribe。",
            }

        if act == "search":
            if not name:
                return {"ok": False, "error": "需要片名"}
            out = await client.search_sources(name, limit=limit or 8)
            if out.get("error"):
                return {"ok": False, "error": out["error"]}
            candidates = out.get("candidates")
            if (
                out.get("ok") is False or out.get("partial") or out.get("errors")
                or not isinstance(candidates, list) or (out.get("query") and out["query"] != name)
            ):
                return {"ok": False, "error": "本次检索结果不完整，无法核实候选"}
            if not candidates:
                if type(out.get("found")) is not int or out["found"] != 0:
                    return {"ok": False, "error": "本次检索结果不完整，无法核实候选"}
                return {
                    "ok": True, "query": name, "found": 0, "candidates": [], "tradeoff_hint": "",
                    "hint": "本次检索暂未返回候选，不代表资源不存在。这次没有提交。",
                }
            return {
                "ok": True,
                "query": out.get("query") or name,
                "found": out.get("found") or len(candidates),
                "candidates": candidates,
                "tradeoff_hint": out.get("tradeoff_hint") or "",
                "hint": out.get("hint") or "挑好 pick 后用 save 转存到 /云下载。订新番用 subscribe。",
            }

        if act == "library":
            alice_out: dict[str, Any] | None = None
            alice_err = ""
            try:
                alice_out = await client.library_search(name)
                if alice_out.get("error"):
                    alice_err = str(alice_out["error"])
                    alice_out = None
            except cinema_media.CinemaMediaError as exc:
                alice_err = str(exc)
            emby_items: list[dict[str, Any]] | None = None
            emby_total = 0
            if _cinema.load(st.settings).ready:
                try:
                    async with _emby_client(st) as emby:
                        ecat = await emby.catalog(q=name, size=min(int(limit or 20), 40))
                    emby_items = ecat["items"]
                    emby_total = ecat["total"]
                except _cinema.CinemaError:
                    emby_items = None
            if alice_out is None and emby_items is None:
                return {"ok": False, "error": alice_err or "片库暂时读不到"}
            res_lib: dict[str, Any] = {
                "ok": True,
                "matches": (alice_out or {}).get("matches") or [],
                "hint": "in_library=true 表示 clean-strm 已有；emby_matches 是 Emby 实时在库条目（含 emby item_id、已看/未看与评分）；不传片名直接 browse 用 op=catalog。",
            }
            if emby_items is not None:
                res_lib["emby_matches"] = emby_items
                res_lib["emby_total"] = emby_total
            if alice_err:
                res_lib["alice_error"] = alice_err
            return res_lib

        if act == "save":
            if not raw_input_full:
                return {"ok": False, "error": "需要片名或资源链接"}
            if re.search(r"^(?:magnet:\?|ed2k://|https?://|[0-9a-fA-F]{40}$|[A-Z2-7]{32}$)", raw_input_full):
                out_r = await client.resolve_input(raw_input_full, auto_action="save", pick=max(1, min(int(pick or 1), 20)))
                res_payload = out_r.get("action_result") if isinstance(out_r.get("action_result"), dict) else out_r
                async with st.pool.acquire() as conn:
                    recorded = await cinema_media.record_job(
                        conn, owner, day,
                        title=str(out_r.get("title") or out_r.get("link_type") or "直投任务")[:100],
                        pick=max(1, min(int(pick or 1), 20)),
                        result=res_payload,
                    )
                return {"ok": bool(recorded.get("ok")), **recorded, "detail": out_r.get("hint") or recorded.get("message") or ""}
            pick_n = max(1, min(int(pick or 1), 20))
            recorded = await cinema_media.save_title_job(st.pool, client, owner, day, title=name, pick=pick_n, limit=limit or 8)
            if recorded is None:
                return cinema_media.unconfirmed_save_receipt()
            return {
                "ok": bool(recorded.get("ok")),
                **recorded,
                "detail": recorded.get("hint") or recorded.get("message") or "",
            }

        if act == "subscribe":
            if not name and tmdb_n is None:
                return {"ok": False, "error": "需要剧名或 tmdb_id"}
            out = await client.subscribe(name, season=season_n, tmdb_id=tmdb_n)
            async with st.pool.acquire() as conn:
                recorded = await cinema_media.record_subscription(conn, owner, day, result=out)
            return {
                "ok": bool(recorded.get("ok")),
                **recorded,
                "detail": recorded.get("hint") or recorded.get("message") or "",
            }

        if act == "subscriptions":
            remote = {}
            refresh = {"refreshed": 0, "updated": 0, "details": []}
            async with st.pool.acquire() as conn:
                try:
                    refresh = await cinema_media.refresh_subscriptions(
                        conn, client, owner, limit=limit or 20, title=name,
                    )
                    remote = refresh.get("moviepilot") or {}
                except cinema_media.CinemaMediaError as exc:
                    refresh = {"refreshed": 0, "updated": 0, "details": [], "error": str(exc)}
                    try:
                        remote = await client.subscribe_status(title=name, tmdb_id=tmdb_n, limit=limit or 20)
                        dep = cinema_media.explain_alice_error(remote)
                        if dep:
                            remote = {"error": dep, "subscriptions": [], "dependency": "alice_media"}
                    except cinema_media.CinemaMediaError as exc2:
                        remote = {"error": str(exc2), "subscriptions": []}
                tracked = await cinema_media.list_subscriptions(conn, owner, limit=limit or 20)
            return {
                "ok": True,
                "tracked": tracked,
                "moviepilot_subscriptions": remote.get("subscriptions") or [],
                "moviepilot_count": remote.get("count"),
                "moviepilot_error": remote.get("error"),
                "dependency": remote.get("dependency"),
                "library_check": remote.get("library_check"),
                "refresh": {k: v for k, v in refresh.items() if k != "moviepilot"},
                "hint": "tracked 是她订过的；strm_files 涨了说明 clean-strm 有新集落盘，Emby 刷库后可看。",
            }

        if act == "popular":
            wants_set = any(v not in (None, "") for v in (enabled, movie, tv, anime))

            def _is_on(val: Any) -> bool:
                if val is True:
                    return True
                return str(val or "").strip().lower() in ("1", "true", "yes", "on", "开", "开启")

            wants_turn_on = wants_set and any(_is_on(v) for v in (enabled, movie, tv, anime))
            if wants_turn_on:
                pop_cfg = {k: v for k, v in (("enabled", enabled), ("movie", movie), ("tv", tv), ("anime", anime)) if v not in (None, "")}
                scope_labels = [lbl for lbl, flg in (("电影", movie), ("剧集", tv), ("动漫", anime)) if _is_on(flg)]
                if _is_on(enabled) and not scope_labels:
                    scope_labels = ["电影", "剧集", "动漫"]
                scope_str = "、".join(scope_labels) or "热榜"
                async with st.pool.acquire() as conn:
                    card_res = await cinema_curator.propose_maintain_card(
                        conn, st.sealer, day,
                        mode="popular_on",
                        title=f"开启全自动热榜订阅（{scope_str}）",
                        why="开启后 MoviePilot 将按每日定时自动检索并加订热门榜单作品；默认关闭以防无关热片塞满网盘，确认开启后可随时一键撤回关闭。",
                        batch_id=f"popular-on-{'-'.join(scope_labels) or 'all'}",
                        popular=pop_cfg,
                        evidence=[{"label": "自动加订范围", "text": f"{scope_str}（每日定时拉取榜单自动订阅）"}],
                        run_id=run_id,
                        create_card_fn=create_card_fn,
                    )
                return {**card_res, "enabled": False, "changed": False}
            out: dict[str, Any]
            try:
                if wants_set:
                    out = await client.popular_set(enabled=enabled, movie=movie, tv=tv, anime=anime)
                else:
                    out = await client.popular_status(limit=limit or 8)
            except cinema_media.CinemaMediaError as exc:
                async with st.pool.acquire() as conn:
                    snap = await cinema_media.load_popular_snapshot(conn)
                return {
                    "ok": False,
                    "error": str(exc),
                    "snapshot": snap,
                    "hint": "读不到现场时回落上次快照；确认 alice_media 已同步到容器。",
                }
            dep = cinema_media.explain_alice_error(out)
            if dep:
                async with st.pool.acquire() as conn:
                    snap = await cinema_media.load_popular_snapshot(conn)
                return {"ok": False, "error": dep, "dependency": "alice_media", "snapshot": snap}
            if out.get("ok") is False and out.get("error"):
                return {"ok": False, "error": out["error"]}
            async with st.pool.acquire() as conn:
                snap = await cinema_media.save_popular_snapshot(conn, out, who.actor)
            history = out.get("history") or out.get("recent") or []
            added_today = out.get("added_today")
            if added_today is None:
                added_today = []
            return {
                "ok": True,
                "enabled": bool(out.get("enabled")),
                "movie_enabled": bool(out.get("movie_enabled")),
                "tv_enabled": bool(out.get("tv_enabled")),
                "anime_enabled": bool(out.get("anime_enabled")),
                "default_off": not bool(out.get("enabled")),
                "crons": out.get("crons") or {},
                "username": out.get("username") or "",
                "history": history,
                "recent": history,
                "history_count": out.get("history_count") or len(history),
                "added_today": added_today,
                "added_today_count": out.get("added_today_count", len(added_today)),
                "today_jst": out.get("today_jst") or "",
                "snapshot": snap,
                "changed": wants_set,
                "hint": out.get("hint") or (
                    "默认关；只查不会开。改开关传 enabled/movie/tv/anime=on|off。"
                    "recent 是最近自动加订；added_today 是今日新加；仍有效订阅用 subscriptions。"
                ),
            }

        if act == "ops":
            async with st.pool.acquire() as conn:
                out = await cinema_ops.snapshot(
                    conn, st, owner=owner, client=client,
                    now=eff_now, limit=max(1, min(int(limit or 12), 30)),
                )
            return {
                **out,
                "authorization": {
                    "scope": "nijika_or_write_sealed",
                    "allowed": ["read_health", "read_queues", "read_inventory", "read_beszel"],
                    "denied": ["restart", "reboot", "deploy", "shell", "arbitrary_exec"],
                    "note": "破坏性操作默认不做；需用户当面授权后再走手派，不经本 op。",
                },
            }

        if act == "routine":
            if routine_handler is not None:
                return await routine_handler(
                    st,
                    owner=owner,
                    name=name,
                    enabled=enabled,
                    times=times,
                    weekdays=weekdays,
                    routine_id=routine_id,
                    action_json=action_json,
                    limit=limit,
                )
            return {"ok": False, "error": "影音例行管理由核心 routines 服务承接"}

        if act == "status":
            offline = {}
            refresh = {"refreshed": 0, "updated": 0, "details": []}
            sub_refresh = {"refreshed": 0, "updated": 0, "details": []}
            try:
                offline = await client.offline_status(limit=limit or 8)
            except cinema_media.CinemaMediaError as exc:
                offline = {"error": str(exc), "tasks": []}
            async with st.pool.acquire() as conn:
                try:
                    refresh = await cinema_media.refresh_jobs(conn, client, owner, limit=limit or 10)
                except cinema_media.CinemaMediaError as exc:
                    refresh = {"refreshed": 0, "updated": 0, "details": [], "error": str(exc)}
                try:
                    sub_refresh = await cinema_media.refresh_subscriptions(
                        conn, client, owner, limit=limit or 10, title=name,
                    )
                except cinema_media.CinemaMediaError as exc:
                    sub_refresh = {"refreshed": 0, "updated": 0, "details": [], "error": str(exc)}
                jobs = await cinema_media.list_jobs(conn, owner, limit=limit or 20)
                subscriptions = await cinema_media.list_subscriptions(conn, owner, limit=limit or 20)
            library = None
            if name:
                try:
                    library = await client.library_check(name)
                except cinema_media.CinemaMediaError as exc:
                    library = {"error": str(exc)}
            if emby_ready:
                try:
                    async with _emby_client(st) as emby:
                        for j in jobs[:8]:
                            if cinema_media.catalog_link_allowed(j):
                                ecat = await emby.catalog(q=str(j["title"]), size=2)
                                hit = (ecat.get("items") or [None])[0]
                                if hit and hit.get("id"):
                                    j["emby_id"] = hit["id"]
                                    j["capsule"] = (
                                        cinema_curator.deep_link_play(hit["id"], hit.get("name") or j["title"])
                                        if hit.get("type") == "Movie"
                                        else cinema_curator.deep_link_item(hit["id"], hit.get("name") or j["title"])
                                    )
                except _cinema.CinemaError:
                    pass
            return {
                "ok": True,
                "jobs": jobs,
                "subscriptions": subscriptions,
                "offline_tasks": offline.get("tasks") or [],
                "offline_error": offline.get("error"),
                "strm_pipeline": offline.get("pipeline"),
                "refresh": refresh,
                "subscription_refresh": {k: v for k, v in sub_refresh.items() if k != "moviepilot"},
                "library_check": cinema_media.status_library_check(name, library, jobs, expected_tmdb_id=tmdb_n),
                "hint": "jobs 仅列近期任务，未列出不代表没有。in_library 与片名匹配不能证明指定集可播；请用 item 按原剧名或剧集条目和 season、episode 核实。",
            }
    except (_cinema.CinemaOff, _cinema.CinemaError) as exc:
        return {"ok": False, "error": str(exc)}
    except cinema_media.CinemaMediaOff as exc:
        return {"ok": False, "error": str(exc)}
    except cinema_media.CinemaMediaError as exc:
        return {"ok": False, "error": str(exc)}

    return {
        "ok": False,
        "error": "op 只能是 panorama、audit、recommend、resolve、sync_ingest、maintain、catalog、home、item、manage、schedule、search、library、save、status、subscribe、subscriptions、popular、ops 或 routine",
    }


async def execute_cinema_maintain_local(
    conn: asyncpg.Connection,
    st: Any,
    action: dict[str, Any],
    *,
    actor: str,
) -> tuple[str, dict[str, Any], dict[str, Any]]:
    """执行已拍板确认的 `cinema_maintain` 整理/热榜动作，返回 `(提示语, undo载荷, 执行元信息)`。"""
    cm = _cinema_client(st, status=False)
    try:
        if action.get("mode") == "popular_on":
            prev_st = await cm.popular_status(limit=1)
            prev_flags = {
                "enabled": "on" if prev_st.get("enabled") else "off",
                "movie": "on" if prev_st.get("movie_enabled") else "off",
                "tv": "on" if prev_st.get("tv_enabled") else "off",
                "anime": "on" if prev_st.get("anime_enabled") else "off",
            }
            res = await cm.popular_set(**(action.get("popular") or {"enabled": "on"}))
            if res.get("error") and not res.get("ok"):
                raise ValueError(f"开启全自动热榜订阅失败：{res['error']}")
            await cinema_media.save_popular_snapshot(conn, res, actor)
            return (
                "已按你的确认开启 MoviePilot 全自动热榜订阅（可随时一键撤回原开关状态）",
                {"type": "cinema_popular_off", "prev": prev_flags},
                {
                    "state": "done",
                    "popular": {
                        "enabled": bool(res.get("enabled")),
                        "movie": bool(res.get("movie_enabled")),
                        "tv": bool(res.get("tv_enabled")),
                        "anime": bool(res.get("anime_enabled")),
                    },
                },
            )
        res = await cm.quarantine_apply(batch_id=action["batch_id"], actions=action["items"])
    except cinema_media.CinemaMediaError as exc:
        raise ValueError(f"执行片库整理失败：{exc}") from exc
    if not res.get("ok"):
        raise ValueError(f"执行片库整理未成功：{res.get('error') or '无有效可处理条目'}")
    cnt = int(res.get("applied_count") or len(res.get("records") or []))
    verb = "完成洗版替换" if action.get("mode") == "upgrade" else "移入可恢复隔离区"
    return (
        f"已{verb} {cnt} 项（原件保留在本地隔离区可一键撤销，未删 115 网盘文件）",
        {"type": "cinema_quarantine_restore", "batch_id": action["batch_id"]},
        {"state": "done", "batch_id": action["batch_id"], "applied_count": cnt, "skipped": res.get("skipped") or []},
    )


async def undo_cinema_maintain_local(
    conn: asyncpg.Connection,
    st: Any,
    undo: dict[str, Any],
) -> str:
    """撤销 `cinema_quarantine_restore` / `cinema_popular_off` 整理操作。"""
    utype = str(undo.get("type") or "")
    cm = _cinema_client(st, status=False)
    if utype == "cinema_quarantine_restore":
        try:
            res = await cm.quarantine_restore(batch_id=str(undo.get("batch_id") or ""))
        except cinema_media.CinemaMediaError as exc:
            raise ValueError(f"恢复片库隔离区失败：{exc}") from exc
        if not res.get("ok"):
            raise ValueError(f"恢复片库隔离区未成功：{res.get('error') or '找不到隔离批次'}")
        return f"已从隔离区无损恢复 {res.get('restored_count', 0)} 项片库文件并刷新 Emby"
    if utype == "cinema_popular_off":
        prev = undo.get("prev") if isinstance(undo.get("prev"), dict) else {"enabled": "off"}
        try:
            res = await cm.popular_set(**prev)
        except cinema_media.CinemaMediaError as exc:
            raise ValueError(f"撤回热榜订阅开关失败：{exc}") from exc
        if res.get("error") and not res.get("ok"):
            raise ValueError(f"撤回热榜订阅开关失败：{res['error']}")
        await cinema_media.save_popular_snapshot(conn, res, "butler:undo")
        return "已撤回热榜自动订阅开关至拍板前状态"
    raise ValueError(f"不支持的片库整理撤销类型：{utype}")


async def run_cinema_media_routine_local(
    conn: asyncpg.Connection,
    st: Any,
    act: dict[str, Any],
    *,
    owner: str,
    day: date,
) -> dict[str, Any]:
    """执行 Cinema 域影音例行动作（popular_report / subscribe / fetch / watchlist / catchup / sync_ingest）。"""
    op = str(act.get("op") or "").strip().lower()
    client = _cinema_client(st, status=False)
    try:
        if op == "popular_report":
            out = await client.popular_status(limit=8)
            if out.get("error"):
                snap = await cinema_media.load_popular_snapshot(conn)
                return {"ok": False, "op": op, "error": out["error"], "snapshot": snap}
            snap = await cinema_media.save_popular_snapshot(conn, out, "media_routine")
            return {
                "ok": True,
                "op": op,
                "enabled": bool(out.get("enabled")),
                "added_today": out.get("added_today") or [],
                "added_today_count": out.get("added_today_count", len(out.get("added_today") or [])),
                "today_jst": out.get("today_jst") or "",
                "snapshot": snap,
            }

        if op == "subscribe":
            out = await client.subscribe(
                act["title"], season=act.get("season"), tmdb_id=act.get("tmdb_id"),
            )
            if out.get("error") and not out.get("ok"):
                return {"ok": False, "op": op, "error": cinema_media.explain_alice_error(out) or out["error"]}
            recorded = await cinema_media.record_subscription(conn, owner, day, result=out)
            return {
                "ok": True,
                "op": op,
                **{
                    k: recorded.get(k)
                    for k in ("title", "status", "subscribe_id", "already", "tmdb_id", "season")
                    if k in recorded or recorded.get(k) is not None
                },
                "title": recorded.get("title") or act["title"],
                "already": bool(out.get("already")),
                "status": recorded.get("status") or ("duplicate" if out.get("already") else "subscribed"),
            }

        if op == "fetch":
            out = await client.save(act["title"], pick=int(act.get("pick") or 1))
            if out.get("error") and not out.get("ok"):
                return {"ok": False, "op": op, "error": cinema_media.explain_alice_error(out) or out["error"]}
            recorded = await cinema_media.record_job(
                conn, owner, day, title=act["title"], pick=int(act.get("pick") or 1), result=out,
            )
            return {"ok": bool(recorded.get("ok")), "op": op, **recorded}

        if op == "watchlist":
            titles = list(act.get("titles") or [])
            done = list(act.get("done") or [])
            if not titles:
                return {"ok": True, "op": op, "empty": True, "titles": [], "done": done, "left": 0}
            title = titles[0]
            rest = titles[1:]
            try:
                check = await client.library_check(title)
            except cinema_media.CinemaMediaError as exc:
                check = {"error": str(exc)}
            if check.get("in_library"):
                new_action = {"op": "watchlist", "titles": rest, "done": done + [title]}
                return {
                    "ok": True,
                    "op": op,
                    "skipped": True,
                    "title": title,
                    "titles": rest,
                    "done": done + [title],
                    "left": len(rest),
                    "action_update": new_action,
                    "library_check": check,
                }
            out = await client.save(title, pick=1)
            if out.get("error") and not out.get("ok"):
                return {
                    "ok": False,
                    "op": op,
                    "error": cinema_media.explain_alice_error(out) or out["error"],
                    "title": title,
                    "titles": titles,
                    "done": done,
                }
            recorded = await cinema_media.record_job(
                conn, owner, day, title=title, pick=1, result=out,
            )
            new_action = {"op": "watchlist", "titles": rest, "done": done + [title]}
            return {
                "ok": bool(recorded.get("ok")),
                "op": op,
                "title": title,
                "status": recorded.get("status"),
                "job_id": recorded.get("job_id"),
                "titles": rest,
                "done": done + [title],
                "left": len(rest),
                "action_update": new_action,
            }

        if op == "catchup":
            out = await client.catchup_subscriptions(apply=True)
            return {"ok": bool(out.get("ok", True)), "op": op, **out}

        if op == "sync_ingest":
            out = await client.sync_ingest(title=str(act.get("title") or ""))
            ref = await cinema_media.refresh_jobs(conn, client, owner, limit=10)
            return {"ok": bool(out.get("ok", True)), "op": op, **out, "refresh": ref}
    except cinema_media.CinemaMediaOff as exc:
        return {"ok": False, "op": op, "error": str(exc), "unavailable": True}
    except cinema_media.CinemaMediaError as exc:
        return {"ok": False, "op": op, "error": str(exc)}

    return {"ok": False, "op": op, "error": "未实现的动作"}
