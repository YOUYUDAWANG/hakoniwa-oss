"""全链路回归测试：全库全景、体检、多入口与快速入库、双轨胶囊推荐、以及拍板卡可逆隔离治理。"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest
from starlette.requests import Request

from hakoniwa import card_actions, confirm_cards, mcp_tools
from hakoniwa.auth import Principal
from hakoniwa.seal import Sealer


def _ctx(who: Principal):
    scope = {
        "type": "http", "http_version": "1.1", "method": "POST", "scheme": "http", "path": "/mcp",
        "raw_path": b"/mcp", "query_string": b"", "headers": [], "client": ("127.0.0.1", 5000),
        "server": ("test", 80), "state": {"principal": who},
    }
    return SimpleNamespace(request_context=SimpleNamespace(request=Request(scope)))


def _make_emby_transport():
    def handler(req: httpx.Request) -> httpx.Response:
        p = req.url.path
        q = dict(req.url.params)
        if p == "/emby/Users":
            return httpx.Response(200, json=[{"Id": "u1", "Name": "say", "LastActivityDate": "2026-11-27T00:00:00Z"}])
        if p == "/emby/path/to/user/Views":
            return httpx.Response(200, json={"Items": [
                {"Id": "v1", "Name": "动漫番剧", "CollectionType": "tvshows"},
                {"Id": "v2", "Name": "电影", "CollectionType": "movies"},
            ]})
        if p.startswith("/emby/Items/") and p.endswith("/Ancestors"):
            assert q["UserId"] == "u1"
            view = {"ep101": "v1", "s100": "v1", "m200": "v2", "s102": "v1"}.get(p.split("/")[3])
            return httpx.Response(200, json=[{"Id": view}] if view else [])
        if p == "/emby/path/to/user/Items/Resume":
            return httpx.Response(200, json={"Items": [{
                "Id": "ep101", "Type": "Episode", "Name": "第一话", "SeriesName": "末日后酒店", "SeriesId": "s100",
                "ParentIndexNumber": 1, "IndexNumber": 1, "RunTimeTicks": 1440 * 10_000_000,
                "UserData": {"PlaybackPositionTicks": 600 * 10_000_000, "Played": False},
            }]})
        if p == "/emby/Shows/NextUp":
            return httpx.Response(200, json={"Items": []})
        if p == "/emby/path/to/user/Items/Latest":
            return httpx.Response(200, json=[{
                "Id": "m200", "Type": "Movie", "Name": "蓦然回首", "ProductionYear": 2024,
                "Genres": ["动画", "剧情"], "CommunityRating": 8.6, "UserData": {"Played": False},
            }])
        if p == "/emby/path/to/user/Items":
            if q.get("Limit") == "0":
                return httpx.Response(200, json={"TotalRecordCount": 12, "Items": []})
            items = [
                {
                    "Id": "s100", "Type": "Series", "Name": "末日后酒店", "OriginalTitle": "アポカリプスホテル",
                    "ProductionYear": 2025, "Genres": ["动画", "科幻", "日常"], "CommunityRating": 8.2,
                    "Overview": "【作品评分】Bangumi 8.1\n人类离开后的银座旅馆。",
                    "UserData": {"Played": False, "IsFavorite": True, "UnplayedItemCount": 8},
                },
                {
                    "Id": "m200", "Type": "Movie", "Name": "蓦然回首", "ProductionYear": 2024,
                    "Genres": ["动画", "剧情"], "CommunityRating": 8.6,
                    "UserData": {"Played": False, "IsFavorite": False},
                },
                {
                    "Id": "s102", "Type": "Series", "Name": "孤独摇滚！", "ProductionYear": 2022,
                    "Genres": ["动画", "音乐", "日常"], "CommunityRating": 9.0,
                    "UserData": {"Played": True, "IsFavorite": True, "UnplayedItemCount": 0},
                },
            ]
            if iid := q.get("Ids"):
                items = [x for x in items if x["Id"] == iid]
            term = q.get("SearchTerm", "")
            if term:
                items = [x for x in items if term in x["Name"]]
            return httpx.Response(200, json={"TotalRecordCount": len(items), "Items": items})
        if p == "/emby/path/to/user/Items/m200":
            return httpx.Response(200, json={
                "Id": "m200", "Type": "Movie", "Name": "蓦然回首", "ProductionYear": 2024,
                "MediaSources": [{"Id": "ms200", "Container": "mkv", "MediaStreams": [
                    {"Type": "Video", "Codec": "hevc", "Height": 1080, "Width": 1920},
                    {"Type": "Audio", "Codec": "flac", "Channels": 2, "IsDefault": True},
                ]}],
            })
        if p.startswith("/emby/Items/m200/RemoteSearch/Subtitles/"):
            return httpx.Response(200, json=[
                {"Id": "sub_low", "Name": "Look Back Eng", "Format": "srt", "CommunityRating": 5.0, "IsHashMatch": False},
                {"Id": "sub_best_zh", "Name": "蓦然回首 简日双语.ass", "Format": "ass", "CommunityRating": 9.5, "IsHashMatch": True},
            ])
        if p.startswith("/emby/Items/m200/RemoteSearch/Subtitles") and req.method == "POST":
            return httpx.Response(200, json={})
        if p.endswith("/Refresh") and req.method == "POST":
            return httpx.Response(204)
        return httpx.Response(200, json={})

    return httpx.MockTransport(handler)


def _make_extras_transport():
    def handler(req: httpx.Request) -> httpx.Response:
        if "calendar" in str(req.url):
            return httpx.Response(200, json=[{
                "weekday": {"id": 6, "cn": "星期六"},
                "items": [
                    {"id": 1, "name_cn": "末日后酒店", "name": "アポカリプスホテル", "air_date": "2025-04-08", "rating": {"score": 8.1}},
                    {"id": 2, "name_cn": "金牌得主", "name": "メダリスト", "air_date": "2025-01-05", "rating": {"score": 8.5}},
                ],
            }])
        return httpx.Response(200, json={"data": []})

    return httpx.MockTransport(handler)


class FakeCuratorMedia:
    def __init__(self):
        self.calls: list[tuple[str, dict]] = []
        self.quarantined: list[str] = []
        self.restored: list[str] = []

    async def __call__(self, op: str, payload: dict) -> dict:
        self.calls.append((op, dict(payload)))
        if op == "library_audit":
            return {
                "ok": True,
                "sampled_at": "2026-11-27T00:00:00Z",
                "counts": {"clean_movies": 265, "clean_series": 194, "true_orphans": 1, "missing_episode_shows": 1, "metadata_gaps": 0, "upgrade_recommended": 1, "subtitle_missing_total": 3},
                "true_orphans": [{"staging_root": "Mystery_Orphan_2024", "strm_count": 2, "sample_file": "01.strm", "reason": "TMDB未搜到对应条目"}],
                "missing_episodes": [{"title": "异世界归来的舅舅", "tmdb_id": 127714, "season": 1, "have_episodes": [1], "missing_episodes": [2], "missing_count": 1}],
                "metadata_gaps": [],
                "upgrade_candidates": [{
                    "target": "/media/clean-strm/Movies/蓦然回首 (2024) [tmdbid=123]/蓦然回首 (2024).strm",
                    "title": "蓦然回首 (2024)",
                    "candidate_source": "Look_Back_BD/Look.Back.1080p.BDRip.CHS.strm",
                    "existing_source": "Look_Back_WEB/Look.Back.1080p.WEBDL.strm",
                    "candidate_score": 360,
                    "existing_score": 140,
                    "candidate_specs": {"badges": ["1080p", "BDrip", "简中"]},
                    "existing_specs": {"badges": ["1080p", "WEB-DL"]},
                }],
                "duplicate_staging": [],
                "subtitles": {"missing_total": 3, "sample": []},
            }
        if op == "resolve_input":
            assert "magnet:" not in str(payload.get("echo_leak", ""))
            return {
                "ok": True, "input_kind": "direct_link", "link_type": "115分享",
                "status": "submitted", "message": "已自动附带提取码转存",
                "hint": "已投递到 115 /云下载 并触发后台快速整理。",
            }
        if op == "sync_ingest":
            return {"ok": True, "duration_s": 1.2, "classify_rc": 0, "checked_roots": [{"root": "Look_Back", "rc": 0, "copied": True}]}
        if op == "library_check":
            return {"recognized": True, "title": "蓦然回首", "tmdb_id": 123, "in_library": True, "strm_files": 1}
        if op == "save_source":
            return {"ok": True, "pick": 1, "title": payload.get("title"), "kind": "115分享", "path": "/云下载", "message": "转存成功"}
        if op == "reidentify":
            return {"ok": True, "mode": "reidentify_and_organize", "tmdb_id": payload["tmdb_id"], "title": "重庆森林"}
        if op == "quarantine_apply":
            self.quarantined.append(payload["batch_id"])
            return {"ok": True, "batch_id": payload["batch_id"], "applied_count": len(payload["actions"]), "records": payload["actions"]}
        if op == "quarantine_restore":
            self.restored.append(payload["batch_id"])
            return {"ok": True, "batch_id": payload["batch_id"], "restored_count": 1}
        if op == "catchup_subscriptions":
            return {"ok": True, "rc": 0, "added": 1, "log_tail": ["done"]}
        return {"ok": True}


@pytest.mark.asyncio(loop_scope="session")
async def test_cinema_full_curator_and_confirm_governance(pool, clean, settings, tmp_path):
    key_file = tmp_path / "emby.key"
    key_file.write_text("test-emby-secret", encoding="utf-8")
    cfg = settings.model_copy(update={"emby_url": "http://emby.local", "emby_key_file": str(key_file), "emby_user": "say"})
    fake_media = FakeCuratorMedia()
    now = datetime(2026, 11, 27, 12, 0, tzinfo=timezone.utc)
    st = SimpleNamespace(
        pool=pool,
        sealer=Sealer(cfg.seal_key.get_secret_value()),
        settings=cfg,
        brain=SimpleNamespace(now_fn=lambda: now, today_fn=lambda: now.date()),
        cinema_transport=_make_emby_transport(),
        cinema_media_transport=fake_media,
        cinema_extras_transport=_make_extras_transport(),
    )
    # 写入一条 20 天前看到一半、之后没再看的观看记录 + 一条近期完播记录
    async with pool.acquire() as conn:
        await conn.execute(
            """INSERT INTO cinema_watches(owner, watch_id, item_id, series_id, kind, title, episode_label, duration, watched, position, finished, player, started_at, updated_at)
               VALUES ('owner:dev', 'watch_shelved_01', 'ep99', 's99', 'Episode', '少女终末旅行', 'S01E03', 1440, 720, 720, false, 'browser', $1, $1),
                      ('owner:dev', 'watch_done_01', 'ep88', 's102', 'Episode', '孤独摇滚！', 'S01E12', 1440, 1400, 0, true, 'browser', $2, $2)""",
            now - timedelta(days=20), now - timedelta(days=2),
        )

    who = Principal(kind="key", name="nijika", scopes=frozenset({"nijika"}))
    prev = mcp_tools._state
    mcp_tools.bind(st)
    try:
        # 1. 全库全景、口味画像、以及给虹夏看的说明
        pano = await mcp_tools.hakoniwa_nijika_cinema("panorama", _ctx(who))
        assert pano["ok"] is True and pano["mode"] == "panorama"
        shelved = next(s for s in pano["shelved"] if s["title"] == "少女终末旅行")
        assert "hakoniwa://space/cinema?play=ep99" in shelved["capsule"]
        # 24 分钟的一集看了 12 分钟：过 6 分钟的门槛，各字段如实反映
        assert (shelved["progress_min"], shelved["watched_min"], shelved["duration_min"], shelved["duration_kind"]) == (12.0, 12.0, 24.0, "standard")
        assert pano["taste"]["avg_item_minutes"] == 24.0 and pano["taste"]["shelved_count"] == 1
        assert "动画" in pano["taste"]["top_genres"]
        assert pano["health_counts"]["true_orphans"] == 1
        # 给虹夏的说明要把 shelved 讲成中性记录，不要读成「用户还想接着看」
        assert "不代表用户还想" in pano["hint"] and "半途搁置" not in pano["hint"]

        # 2. 深度体检（含 Emby 缺中文字幕检出）
        aud = await mcp_tools.hakoniwa_nijika_cinema("audit", _ctx(who))
        assert aud["ok"] is True
        assert aud["true_orphans"][0]["staging_root"] == "Mystery_Orphan_2024"
        assert any(x["id"] == "m200" for x in aud["emby_recent_missing_zh_subs"])

        # 3. 懂味推荐（20 分钟下饭番：自动筛剧集 + 库外去重 + 胶囊链接）
        rec = await mcp_tools.hakoniwa_nijika_cinema("recommend", _ctx(who), mood="吃饭20分钟下饭番", max_minutes=25)
        assert rec["ok"] is True and rec["budget_context"]["want_short_episode"] is True
        assert any(p["name"] == "末日后酒店" and "hakoniwa://space/cinema?item=s100" in p["capsule"] for p in rec["in_library_picks"])
        # 已在库的《末日后酒店》不会重复出现在库外新发现里，库外的《金牌得主》带 % 编码下载胶囊
        disc_titles = [d["title"] for d in rec["discover_picks"]]
        assert "金牌得主" in disc_titles and "末日后酒店" not in disc_titles
        medal = next(d for d in rec["discover_picks"] if d["title"] == "金牌得主")
        assert "hakoniwa://space/cinema?bring=%E9%87%91%E7%89%8C%E5%BE%97%E4%B8%BB" in medal["capsule"]

        # 4. 多入口接手（分享链脱敏不外泄，且 audit_log 不存原链或提取码）+ 快速整理入库 + 自动择优补中文字幕
        resolved = await mcp_tools.hakoniwa_nijika_cinema("resolve", _ctx(who), title="https://115.com/s/sw3abc123 提取码: k9p2")
        assert resolved["ok"] is True and resolved["job"]["status"] == "submitted"
        assert "sw3abc123" not in json.dumps(resolved, ensure_ascii=False)
        async with pool.acquire() as conn:
            last_audit = await conn.fetchval("SELECT params::text FROM audit_log ORDER BY id DESC LIMIT 1")
            assert "sw3abc123" not in (last_audit or "") and "k9p2" not in (last_audit or "")

        ing = await mcp_tools.hakoniwa_nijika_cinema("sync_ingest", _ctx(who), title="蓦然回首")
        assert ing["ok"] is True and ing["jobs_refresh"]["refreshed"] >= 1

        sub_fix = await mcp_tools.hakoniwa_nijika_cinema("maintain", _ctx(who), action="auto_subtitle", item_id="m200")
        assert sub_fix["ok"] is True and sub_fix["picked_subtitle"]["id"] == "sub_best_zh"

        reid = await mcp_tools.hakoniwa_nijika_cinema("maintain", _ctx(who), action="reidentify", staging_root="Chungking.2007", tmdb_id=111)
        assert reid["ok"] is True and reid["title"] == "重庆森林"

        # 5. 不可逆洗版/清理：严禁直接执行，必须生成拍板卡 → 本人确认后移入隔离区 → 支持一键撤销恢复
        assert card_actions.direct_allowed({"type": "cinema_maintain", "mode": "cleanup", "batch_id": "b1", "items": []}, True) is not None
        prop = await mcp_tools.hakoniwa_nijika_cinema("maintain", _ctx(who), action="propose_upgrade")
        assert prop["ok"] is True and prop["requires_confirm"] is True and prop["executed"] is False
        assert fake_media.quarantined == []

        env = card_actions.Env(sealer=st.sealer, nenrin=None, loop=None, today=now.date())
        # 聊天代点（via='chat'）严禁放行 cinema_maintain 拍板卡
        chat_owner = Principal("owner", "chat", frozenset({"read", "write", "sealed"}), via="chat")
        async with pool.acquire() as conn:
            with pytest.raises(confirm_cards.ItemError):
                await confirm_cards.decide(conn, env, prop["confirm_item_id"], "accept", chat_owner)
        assert fake_media.quarantined == []

        owner = Principal("owner", "web", frozenset({"read", "write", "sealed"}))
        async with pool.acquire() as conn:
            decided = await confirm_cards.decide(conn, env, prop["confirm_item_id"], "accept", owner)
            assert decided["status"] == "accepted" and decided["can_undo"] is True
            assert fake_media.quarantined == [prop["batch_id"]]
            raw_undo = await conn.fetchval("SELECT undo FROM butler_items WHERE id=$1", prop["confirm_item_id"])
            undo_msg = await card_actions.undo(conn, env, json.loads(st.sealer.open(raw_undo)))
            assert "无损恢复" in undo_msg
            assert fake_media.restored == [prop["batch_id"]]
    finally:
        mcp_tools.bind(prev)


def test_frontend_deep_link_allows_percent_encoded_cinema_capsules():
    from hakoniwa import cinema_curator

    cap = cinema_curator.deep_link_bring("[Oshi no Ko] 末日酒店 (2025) 1/2")
    assert "[" not in cap[1:cap.index("](")]
    assert "%282025%29" in cap and "%2F" in cap
    md_src = (Path(__file__).resolve().parents[1] / "frontend" / "src" / "ask-markdown.tsx").read_text(encoding="utf-8")
    bus_src = (Path(__file__).resolve().parents[1] / "hakoniwa" / "static" / "space" / "stage-bus.js").read_text(encoding="utf-8")
    assert "HAKONIWA_DEEP_LINK" in md_src and "%28" in md_src
    assert "want === 'cinema'" in bus_src and "views.cinema?.openTarget" in bus_src


NOW = datetime(2026, 11, 27, 12, tzinfo=timezone.utc)


async def _add_watch(conn, watch_id, item_id, title, *, duration=0, watched=0, position=0, finished=False, days_ago=20, owner="owner"):
    await conn.execute(
        """INSERT INTO cinema_watches(owner, watch_id, item_id, series_id, kind, title, episode_label,
                                      duration, watched, position, finished, player, started_at, updated_at)
           VALUES ($9, $1, $2, '', 'Episode', $3, 'S01E01', $4, $5, $6, $7, 'browser', $8, $8)""",
        watch_id, item_id, title, float(duration), float(watched), float(position), finished, NOW - timedelta(days=days_ago), owner,
    )


async def _signals(pool):
    from hakoniwa import cinema_curator

    async with pool.acquire() as conn:
        return await cinema_curator.load_watch_signals(conn, NOW, owner="owner")


@pytest.mark.asyncio(loop_scope="session")
async def test_shelved_needs_real_progress_scaled_to_duration(pool, clean):
    """shelved 只收确实推进到一定进度、之后超过 14 天没再看也没看完的记录；门槛按片长分三类。"""
    async with pool.acquire() as conn:
        # 常规片长：24 分钟一集，门槛 max(300, 1440×0.25) = 360 秒
        await _add_watch(conn, "w-anime-over-01", "1", "番剧过线", duration=1440, watched=480, position=480)
        await _add_watch(conn, "w-anime-under-01", "2", "番剧差一点", duration=1440, watched=355, position=355)
        # 两小时电影：门槛 max(300, 7200×0.25) = 1800 秒
        await _add_watch(conn, "w-film-over-01", "3", "电影过线", duration=7200, watched=1800, position=1800)
        await _add_watch(conn, "w-film-under-01", "4", "电影差一点", duration=7200, watched=1790, position=1790)
        # 同一集分两段连续看：合并相接区间后是 480 秒的实看进度。
        await _add_watch(conn, "w-split-part1-01", "5", "分两段看的", duration=1440, watched=240, position=240, days_ago=20)
        await _add_watch(conn, "w-split-part2-01", "5", "分两段看的", duration=1440, watched=240, position=480, days_ago=18)
    sig = await _signals(pool)

    shelved = {s["title"]: s for s in sig["shelved"]}
    assert sorted(shelved) == ["分两段看的", "电影过线", "番剧过线"]
    row = shelved["番剧过线"]
    assert (row["progress_min"], row["watched_min"], row["duration_min"], row["progress_ratio"], row["duration_kind"]) == (8.0, 8.0, 24.0, 0.333, "standard")
    assert (row["item_id"], row["episode"], row["last_watched"], row["series_id"]) == ("1", "S01E01", "2026-11-07", "")
    assert row["capsule"] == "[▶ 直接播放《番剧过线》](hakoniwa://space/cinema?play=1)"
    assert (shelved["电影过线"]["duration_kind"], shelved["电影过线"]["progress_min"]) == ("standard", 30.0)
    # 两次开片各看 4 分钟，位置相接：合计 8 分钟，过了 6 分钟的门槛
    assert (shelved["分两段看的"]["watched_min"], shelved["分两段看的"]["progress_min"]) == (8.0, 8.0)


@pytest.mark.asyncio(loop_scope="session")
async def test_shelved_rejects_replayed_intro_and_scrubbing(pool, clean):
    """每行估计实看区间，重播、拖动和跨会话不相接的区间都不能凑过线。"""
    async with pool.acquire() as conn:
        # 片头前 2 分钟反复放了 5 遍：停止位置不随实放秒数增长，最长实看段只有 120 秒
        await _add_watch(conn, "w-replay-intro-01", "1", "重播片头", duration=1440, watched=600, position=120)
        # 随手拖进度条：位置到过 1200 秒，实放只有 15 秒
        await _add_watch(conn, "w-scrub-only-0001", "2", "只拖了进度条", duration=1440, watched=15, position=1200)
        # 从头看到第 8 分钟，分两次开片，后一次从 4 分钟处续看
        await _add_watch(conn, "w-real-part1-001", "3", "认真看了", duration=1440, watched=240, position=240, days_ago=20)
        await _add_watch(conn, "w-real-part2-001", "3", "认真看了", duration=1440, watched=240, position=480, days_ago=18)
    sig = await _signals(pool)

    assert [(s["title"], s["progress_min"], s["watched_min"]) for s in sig["shelved"]] == [("认真看了", 8.0, 8.0)]


@pytest.mark.asyncio(loop_scope="session")
async def test_shelved_rejects_cross_session_and_cross_key_progress_stitching(pool, clean):
    """跨会话及同源通行密钥的不同停止位置不能互相抬高实看进度。"""
    async with pool.acquire() as conn:
        await _add_watch(conn, "w-cross-a-0001", "1", "跨会话拼接", duration=1440, watched=340, position=340, days_ago=20)
        await _add_watch(conn, "w-cross-b-0001", "1", "跨会话拼接", duration=1440, watched=30, position=1000, days_ago=19)
        await _add_watch(conn, "w-key-a-00001", "2", "跨密钥拼接", duration=1440, watched=200, position=200, days_ago=20)
        await _add_watch(conn, "w-key-b-00001", "2", "跨密钥拼接", duration=1440, watched=200, position=1000, days_ago=19, owner="owner:dev")
        for i in range(5):
            await _add_watch(conn, f"w-replay-{i:05d}", "3", "多次重播片头", duration=1440, watched=120, position=120, days_ago=20 + i)
    sig = await _signals(pool)

    assert sig["shelved"] == []


@pytest.mark.asyncio(loop_scope="session")
async def test_shelved_accepts_contiguous_two_part_resume_and_duration_boundaries(pool, clean):
    """诚实连续续看仍通过；300 秒短片不再落入门槛等于片长的死区间，600 秒起按常规片长算。"""
    async with pool.acquire() as conn:
        await _add_watch(conn, "w-honest-a-001", "1", "诚实两段续看", duration=1440, watched=240, position=240, days_ago=20)
        await _add_watch(conn, "w-honest-b-001", "1", "诚实两段续看", duration=1440, watched=240, position=480, days_ago=19)
        await _add_watch(conn, "w-300-over-0001", "2", "五分钟短片过线", duration=300, watched=120, position=120)
        await _add_watch(conn, "w-300-under-001", "3", "五分钟短片不过线", duration=300, watched=100, position=100)
        await _add_watch(conn, "w-600-over-0001", "4", "十分钟常规过线", duration=600, watched=300, position=300)
    sig = await _signals(pool)

    shelved = {s["title"]: s for s in sig["shelved"]}
    assert set(shelved) == {"诚实两段续看", "五分钟短片过线", "十分钟常规过线"}
    assert (shelved["诚实两段续看"]["progress_min"], shelved["诚实两段续看"]["watched_min"]) == (8.0, 8.0)
    assert (shelved["五分钟短片过线"]["duration_kind"], shelved["五分钟短片过线"]["progress_min"]) == ("short", 2.0)
    assert (shelved["十分钟常规过线"]["duration_kind"], shelved["十分钟常规过线"]["progress_min"]) == ("standard", 5.0)


@pytest.mark.asyncio(loop_scope="session")
async def test_shelved_short_and_unknown_duration(pool, clean):
    """短视频不硬套 5 分钟门槛；片长没记录的不编片长；不足 1 分钟的极短片段不算。"""
    async with pool.acquire() as conn:
        # 2 分钟短片：门槛 max(45, 120×0.35) = 45 秒
        await _add_watch(conn, "w-short-over-0001", "1", "短片过线", duration=120, watched=50, position=50)
        await _add_watch(conn, "w-short-under-001", "2", "短片差一点", duration=120, watched=40, position=40)
        # 4 分 59 秒：门槛 max(45, 299×0.35) = 104.65 秒
        await _add_watch(conn, "w-short-tail-001", "3", "差一秒满五分钟", duration=299, watched=105, position=105)
        await _add_watch(conn, "w-unknown-00001", "4", "片长未知", duration=0, watched=300, position=300)
        await _add_watch(conn, "w-unknown-low-001", "5", "片长未知进度不够", duration=0, watched=299, position=299)
        await _add_watch(conn, "w-tiny-clip-0001", "6", "极短片段", duration=45, watched=45, position=45)
    sig = await _signals(pool)

    shelved = {s["title"]: s for s in sig["shelved"]}
    assert set(shelved) == {"差一秒满五分钟", "短片过线", "片长未知"}
    assert (shelved["短片过线"]["duration_kind"], shelved["短片过线"]["duration_min"], shelved["短片过线"]["progress_ratio"]) == ("short", 2.0, 0.417)
    assert (shelved["差一秒满五分钟"]["duration_kind"], shelved["差一秒满五分钟"]["progress_ratio"]) == ("short", 0.351)
    unknown = shelved["片长未知"]
    assert (unknown["duration_kind"], unknown["duration_min"], unknown["progress_ratio"]) == ("unknown", None, None)
    assert (unknown["progress_min"], unknown["watched_min"]) == (5.0, 5.0)
    # 平均片长只算片长超过 1 分钟的记录（120、120、299 秒）；片长未知的和不足 1 分钟的不进
    assert sig["avg_item_minutes"] == 3.0


@pytest.mark.asyncio(loop_scope="session")
async def test_shelved_keeps_existing_exclusions(pool, clean):
    """完播的、这部剧近 14 天还在看的、14 天内看过的，都不进 shelved。"""
    async with pool.acquire() as conn:
        await _add_watch(conn, "w-done-000001", "1", "看完了的", duration=1440, watched=1400, position=1400, finished=True)
        await _add_watch(conn, "w-series-old-001", "2", "还在追的剧", duration=1440, watched=480, position=480, days_ago=30)
        await _add_watch(conn, "w-series-new-001", "3", "还在追的剧", duration=1440, watched=480, position=480, days_ago=3)
        await _add_watch(conn, "w-recent-00001", "4", "两周内看过", duration=1440, watched=480, position=480, days_ago=10)
        await _add_watch(conn, "w-old-done-0001", "5", "很久前看完的剧", duration=1440, watched=480, position=480, days_ago=30)
        await _add_watch(conn, "w-old-done-0002", "6", "很久前看完的剧", duration=1440, watched=1400, position=1400, finished=True, days_ago=25)
    sig = await _signals(pool)

    assert sig["shelved"] == []
    assert sorted(sig["completed_recent"]) == ["很久前看完的剧", "看完了的"]


@pytest.mark.asyncio(loop_scope="session")
async def test_avg_item_minutes_is_none_without_duration_samples(pool, clean):
    """没有片长记录时不编 24 分钟：平均值是 None，口味画像原样带出。"""
    from hakoniwa import cinema_curator

    async with pool.acquire() as conn:
        await _add_watch(conn, "w-nodur-000001", "1", "片长未知", duration=0, watched=300, position=300)
    sig = await _signals(pool)

    assert sig["avg_item_minutes"] is None
    taste = cinema_curator.summarize_taste([], sig)
    assert taste["avg_item_minutes"] is None and taste["shelved_count"] == 1
    assert cinema_curator.summarize_taste([], {"avg_item_minutes": 37.5})["avg_item_minutes"] == 37.5


def test_shelved_wording_does_not_promise_the_user_wants_to_continue():
    """shelved 的说明保持中性：只说这些天没看，不替预期他还想接着看。"""
    import inspect

    from hakoniwa import cinema_curator, mcp_tools

    texts = {
        "load_watch_signals": inspect.getdoc(cinema_curator.load_watch_signals),
        "hakoniwa_nijika_cinema": inspect.getdoc(mcp_tools.hakoniwa_nijika_cinema),
        "companion skill": (Path(__file__).resolve().parents[1] / "deploy" / "runtime" / "hakoniwa-companion-SKILL.md").read_text(encoding="utf-8"),
    }
    for name, text in texts.items():
        assert "不代表用户还想" in text, f"{name} 的说明没写清 shelved 不代表用户还想接着看"
        assert "半途搁置" not in text, name
