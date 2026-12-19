"""v2.1 Step 3B 回归测试：
消费 App（Music / Cinema / Gallery & Photos）静默影子事件双写、静默路由与日页逐字段对账：
1. events.ingest 对 source in ('books', 'music', 'cinema', 'gallery') 统一强制 urgency='quiet'；
   路由后全部 status='routed'、routed_to='media_shadow:...'，零 inbox、零 shield_events、零通知；
2. Music：有效播放 vs 跳过/瞬时短播过滤、play_id 幂等去重、reconcile_day_music 与 day_page 100% 一致及漂移检出；
3. Cinema：观看进度单调更新去重、外置播放器（IINA）与试播短看过滤、reconcile_day_cinema 与 day_page 100% 一致及漂移检出；
4. Gallery / Photos：清晰区分 Apple Photos 个人生活感知（photo.observed）与画廊鉴赏元数据（photo.curated），
   支持收藏/地名保留/跨日重归档/废纸篓撤下，reconcile_day_photos 与 day_page 100% 一致且不受画廊鉴赏污染及漂移检出；
5. 异常隔离：影子写入抛异常或未配置密钥时，四类主业务写入 100% 成功不受任何影响。
"""

from __future__ import annotations

import json
import uuid
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import pytest

from hakoniwa import cinema, day_page, events, gphotos, media_shadow_events, music_history, photos
from hakoniwa.seal import Sealer


def _sealer(settings) -> Sealer:
    return Sealer(settings.seal_key.get_secret_value())


def _music_body(
    song_id: str,
    *,
    title: str,
    artist: str,
    duration: float = 200.0,
    listened: float = 195.0,
    position: float = 200.0,
    reason: str = "ended",
    resumed: bool = False,
    started_at: datetime,
    play_id: str | None = None,
) -> dict:
    return {
        "play_id": play_id or str(uuid.uuid4()),
        "song": {
            "id": song_id,
            "title": title,
            "artist": artist,
            "album": "TestAlbum",
            "albumId": "al1",
            "duration": duration,
        },
        "duration": duration,
        "listened": listened,
        "position": position,
        "reason": reason,
        "resumed": resumed,
        "queued_by": "user",
        "started_by": "user",
        "started_ms": started_at.timestamp() * 1000.0,
        "ended_ms": (started_at + timedelta(seconds=listened)).timestamp() * 1000.0,
    }


def _brief(title: str, ep: str = "", *, kind: str | None = None, dur: float = 1440.0):
    async def _fn():
        return {
            "series_id": "se-1" if ep else "",
            "kind": kind or ("Episode" if ep else "Movie"),
            "title": title,
            "episode_label": ep,
            "year": 2024,
            "duration": dur,
        }

    return _fn


@pytest.mark.asyncio(loop_scope="session")
async def test_media_sources_forced_quiet_and_routed_without_inbox_or_shield(pool, clean, settings):
    """source in ('books', 'music', 'cinema', 'gallery') 在 ingest 阶段统一强制 quiet，路由后全部静默归档。"""
    sealer = _sealer(settings)
    env = events.Env(pool=pool, sealer=sealer, settings=settings, today_fn=lambda: date(2026, 12, 16))
    now = datetime(2026, 12, 16, 12, 0, tzinfo=timezone.utc)

    cases = [
        ("books", "reading.session", {"book_id": 1, "session_id": 7, "delta_seconds": 60}, "b-ext-1", "urgent", "books_shadow:session:7"),
        ("music", "play.recorded", {"play_id": "p-1", "song_id": "s-1", "outcome": "finished"}, "m-ext-1", "urgent", "media_shadow:music:play:p-1"),
        ("cinema", "watch.recorded", {"watch_id": "w-1", "item_id": "i-1", "watched": 180, "finished": False}, "c-ext-1", "normal", "media_shadow:cinema:watch:w-1"),
        ("gallery", "photo.observed", {"domain": "apple_photos", "uuid": "U-1", "on_date": "2026-12-16", "trashed": False}, "g-ext-1", "urgent", "media_shadow:photos:asset:U-1"),
        ("gallery", "photo.curated", {"domain": "gallery_curation", "kind": "wall", "local_key": "wall-01"}, "g-ext-2", "normal", "media_shadow:gallery:curated:wall:wall-01"),
    ]

    async with pool.acquire() as c:
        ids = []
        for src, kind, payload, ext, req_urg, _ in cases:
            res = await events.ingest(
                c,
                sealer,
                source=src,
                kind=kind,
                payload=payload,
                actor="test",
                external_id=ext,
                occurred_at=now,
                title=f"test-{src}-{kind}",
                urgency=req_urg,
            )
            assert res["created"] is True
            ids.append(res["id"])
        urgencies = await c.fetch("SELECT id, urgency FROM events WHERE id = ANY($1::bigint[]) ORDER BY id", ids)
        assert [u["urgency"] for u in urgencies] == ["quiet"] * len(cases)

    stats = await events.route_pending(env, limit=20)
    assert stats["routed"] == len(cases)
    assert stats["inbox"] == 0
    assert stats["ignored"] == 0
    assert stats["failed"] == 0
    assert stats["notified"] == 0

    async with pool.acquire() as c:
        rows = await c.fetch("SELECT source, kind, status, urgency, routed_to FROM events WHERE id = ANY($1::bigint[]) ORDER BY id", ids)
        assert [(r["source"], r["kind"], r["status"], r["urgency"], r["routed_to"]) for r in rows] == [
            (src, kind, "routed", "quiet", expected_target)
            for src, kind, _, _, _, expected_target in cases
        ]
        assert await events.inbox(c, sealer) == []
        assert await c.fetchval("SELECT count(*) FROM shield_events") == 0


@pytest.mark.asyncio(loop_scope="session")
async def test_music_shadow_filters_skips_and_reconciles_exact_with_day_page(pool, clean, settings):
    """Music：过滤跳过与瞬时短播，有效播放双写静默事件并与 day_page 主读路径 100% 逐字段一致。"""
    sealer = _sealer(settings)
    tz = ZoneInfo(settings.timezone or "Asia/Tokyo")
    now_local = datetime.now(tz)
    target_day = now_local.date() - timedelta(days=1)
    lo = datetime.combine(target_day, datetime.min.time(), tzinfo=tz)
    hi = lo + timedelta(days=1)
    t0 = lo + timedelta(hours=10)

    async with pool.acquire() as c:
        dup_pid = str(uuid.uuid4())
        # 1) 有效完播 × 2（同一首歌，含重复 play_id 幂等重试）
        r1 = await music_history.record(
            c, "owner",
            _music_body("s1", title="青春コンプレックス", artist="結束バンド", duration=204, listened=200, position=204, reason="ended", started_at=t0, play_id=dup_pid),
            sealer=sealer, actor="owner:test",
        )
        r1_dup = await music_history.record(
            c, "owner",
            _music_body("s1", title="青春コンプレックス", artist="結束バンド", duration=204, listened=200, position=204, reason="ended", started_at=t0, play_id=dup_pid),
            sealer=sealer, actor="owner:test",
        )
        assert r1["recorded"] is True and r1_dup["recorded"] is False

        await music_history.record(
            c, "owner",
            _music_body("s1", title="青春コンプレックス", artist="結束バンド", duration=204, listened=202, position=204, reason="ended", started_at=t0 + timedelta(minutes=10)),
            sealer=sealer, actor="owner:test",
        )
        # 2) 有效部分收听（>= 30s，关页）
        await music_history.record(
            c, "owner",
            _music_body("s2", title="晴る", artist="ヨルシカ", duration=270, listened=45, position=45, reason="closed", started_at=t0 + timedelta(minutes=20)),
            sealer=sealer, actor="owner:test",
        )
        # 3) 短曲听满一半（duration=40, listened=22 >= 20，关页）
        await music_history.record(
            c, "owner",
            _music_body("s3", title="Interlude", artist="結束バンド", duration=40, listened=22, position=22, reason="closed", started_at=t0 + timedelta(minutes=25)),
            sealer=sealer, actor="owner:test",
        )
        # 4) 切歌（skipped）与 2 秒关页瞬时残片（partial 但未达有效时长）→ 均不写入影子事件
        skip_res = await music_history.record(
            c, "owner",
            _music_body("s4", title="秒切歌", artist="某歌手", duration=200, listened=12, position=12, reason="changed", started_at=t0 + timedelta(minutes=30)),
            sealer=sealer, actor="owner:test",
        )
        assert skip_res["outcome"] == "skipped"
        short_res = await music_history.record(
            c, "owner",
            _music_body("s5", title="误触关页", artist="某歌手", duration=200, listened=2, position=2, reason="closed", started_at=t0 + timedelta(minutes=31)),
            sealer=sealer, actor="owner:test",
        )
        assert short_res["outcome"] == "partial"
        # 5) 前一天有效播放（不应落入 target_day 窗口）
        await music_history.record(
            c, "owner",
            _music_body("s6", title="前天的歌", artist="旧歌手", duration=180, listened=180, position=180, reason="ended", started_at=t0 - timedelta(days=1)),
            sealer=sealer, actor="owner:test",
        )

        # 验证 events 仅落 5 条有效播放（当日 4 + 前日 1），跳过/短播/重复 play_id 均未产生事件
        evs = await c.fetch("SELECT id, source, kind, urgency, payload FROM events WHERE source = 'music' ORDER BY id")
        assert len(evs) == 5
        assert all(e["kind"] == "play.recorded" and e["urgency"] == "quiet" for e in evs)

    env = events.Env(pool=pool, sealer=sealer, settings=settings, today_fn=lambda: now_local.date())
    stats = await events.route_pending(env, limit=20)
    assert stats["routed"] == 5 and stats["inbox"] == 0 and stats["notified"] == 0 and stats["failed"] == 0

    async with pool.acquire() as c:
        routed_rows = await c.fetch("SELECT status, urgency, routed_to FROM events WHERE source = 'music'")
        assert all(r["status"] == "routed" and r["urgency"] == "quiet" and r["routed_to"].startswith("media_shadow:music:play:") for r in routed_rows)
        assert await events.inbox(c, sealer) == []
        assert await c.fetchval("SELECT count(*) FROM shield_events") == 0

        # 与 day_page 现役主读路径逐字段 100% 一致
        dp = await day_page.collect(c, sealer, settings, target_day, now=now_local)
        rec = await media_shadow_events.reconcile_day_music(c, sealer, lo, hi)
        assert rec["matched"] is True, f"music reconcile diffs: {rec['diffs']}"
        assert rec["diffs"] == []
        assert rec["primary"] == dp["music"]
        assert rec["shadow"] == dp["music"]
        assert dp["music"] == {
            "plays": 4,
            "top": [
                {"title": "青春コンプレックス", "artist": "結束バンド", "times": 2},
                {"title": "Interlude", "artist": "結束バンド", "times": 1},
                {"title": "晴る", "artist": "ヨルシカ", "times": 1},
            ],
        }

        # 人为制造主表漂移 → 必须精确检出字段差异
        await c.execute("UPDATE music_plays SET artist = '漂移乐队' WHERE song_id = 's2'")
        drift = await media_shadow_events.reconcile_day_music(c, sealer, lo, hi)
        assert drift["matched"] is False
        assert any(d["section"] == "top" and d["field"] == "artist" and d["primary"] == "漂移乐队" and d["shadow"] == "ヨルシカ" for d in drift["diffs"])


@pytest.mark.asyncio(loop_scope="session")
async def test_cinema_shadow_dedups_progress_and_reconciles_exact_with_day_page(pool, clean, settings):
    """Cinema：观看进度单调更新去重、外置播放器与试播过滤，reconcile_day_cinema 与 day_page 100% 一致。"""
    sealer = _sealer(settings)
    tz = ZoneInfo(settings.timezone or "Asia/Tokyo")
    now_local = datetime.now(tz)
    target_day = now_local.date()
    lo = datetime.combine(target_day, datetime.min.time(), tzinfo=tz)
    hi = lo + timedelta(days=1)

    async with pool.acquire() as c:
        # 1) 同一 watch_id 多次心跳：30s → 180s → 重复 180s（幂等去重）→ 乱序回退 90s（幂等去重）→ 1420s finished=True
        await cinema.record_watch(c, "owner", "watch-bocchi-01", "ep101", _brief("孤独摇滚", "S01E05 第5话"), watched=30, position=30, sealer=sealer, actor="owner:test")
        await cinema.record_watch(c, "owner", "watch-bocchi-01", "ep101", _brief("孤独摇滚", "S01E05 第5话"), watched=180, position=180, sealer=sealer, actor="owner:test")
        await cinema.record_watch(c, "owner", "watch-bocchi-01", "ep101", _brief("孤独摇滚", "S01E05 第5话"), watched=180, position=180, sealer=sealer, actor="owner:test")
        await cinema.record_watch(c, "owner", "watch-bocchi-01", "ep101", _brief("孤独摇滚", "S01E05 第5话"), watched=90, position=90, sealer=sealer, actor="owner:test")
        await cinema.record_watch(c, "owner", "watch-bocchi-01", "ep101", _brief("孤独摇滚", "S01E05 第5话"), watched=1420, position=1440, finished=True, sealer=sealer, actor="owner:test")

        # 2) 浏览器看了一半的电影（900s = 15 分钟）
        await cinema.record_watch(c, "owner", "watch-dune-0001", "mv201", _brief("沙丘", dur=9300), watched=900, position=900, finished=False, sealer=sealer, actor="owner:test")

        # 3) 点开即关的试播（watched=15 < 60s, finished=False）→ 两者均不计入日页
        await cinema.record_watch(c, "owner", "watch-peek-0001", "mv202", _brief("试一下的片子"), watched=15, position=15, finished=False, sealer=sealer, actor="owner:test")

        # 4) 外置播放器 IINA（重复提交同一 watch_id 去重）
        await cinema.record_watch(c, "owner", "watch-iina-0001", "mv203", _brief("你的名字。", dur=6400), player="iina", sealer=sealer, actor="owner:test")
        await cinema.record_watch(c, "owner", "watch-iina-0001", "mv203", _brief("你的名字。", dur=6400), player="iina", sealer=sealer, actor="owner:test")

        # 核对去重效果：watch-bocchi-01 只有 3 条（30 / 180 / 1420+finished），重复 180 与乱序 90 被幂等折叠；iina 只有 1 条
        bocchi_evs = await c.fetch("SELECT external_id FROM events WHERE source='cinema' AND external_id LIKE 'watch:watch-bocchi-01:%' ORDER BY id")
        assert [r["external_id"] for r in bocchi_evs] == [
            "watch:watch-bocchi-01:w300:f0",
            "watch:watch-bocchi-01:w1800:f0",
            "watch:watch-bocchi-01:w14200:f1",
        ]
        iina_evs = await c.fetch("SELECT external_id FROM events WHERE source='cinema' AND external_id LIKE 'watch:watch-iina-0001:%'")
        assert [r["external_id"] for r in iina_evs] == ["watch:watch-iina-0001:w0:f0"]

    env = events.Env(pool=pool, sealer=sealer, settings=settings, today_fn=lambda: target_day)
    stats = await events.route_pending(env, limit=30)
    assert stats["routed"] == 6 and stats["inbox"] == 0 and stats["notified"] == 0 and stats["failed"] == 0

    async with pool.acquire() as c:
        routed_rows = await c.fetch("SELECT status, urgency, routed_to FROM events WHERE source = 'cinema'")
        assert len(routed_rows) == 6
        assert all(r["status"] == "routed" and r["urgency"] == "quiet" and r["routed_to"].startswith("media_shadow:cinema:watch:") for r in routed_rows)
        assert await events.inbox(c, sealer) == []
        assert await c.fetchval("SELECT count(*) FROM shield_events") == 0

        dp = await day_page.collect(c, sealer, settings, target_day, now=now_local)
        rec = await media_shadow_events.reconcile_day_cinema(c, sealer, lo, hi)
        assert rec["matched"] is True, f"cinema reconcile diffs: {rec['diffs']}"
        assert rec["diffs"] == []
        assert rec["primary"] == dp["watched"]
        assert rec["shadow"] == dp["watched"]
        assert dp["watched"] == [
            "《孤独摇滚》S01E05 第5话（看完了）",
            "《沙丘》（看了 15 分钟）",
            "《你的名字。》（交给 IINA 放的，看了多久不知道）",
        ]

        # 人为制造主表漂移 → 必须检出差异
        await c.execute("UPDATE cinema_watches SET finished = true WHERE watch_id = 'watch-dune-0001'")
        drift = await media_shadow_events.reconcile_day_cinema(c, sealer, lo, hi)
        assert drift["matched"] is False
        assert any(
            d["section"] == "watched" and d["index"] == 1 and d["field"] == "line"
            and d["primary"] == "《沙丘》（看完了）" and d["shadow"] == "《沙丘》（看了 15 分钟）"
            for d in drift["diffs"]
        )


@pytest.mark.asyncio(loop_scope="session")
async def test_gallery_photos_shadow_separates_curation_and_reconciles_exact_with_day_page(pool, clean, settings):
    """Gallery/Photos：Apple Photos 个人生活感知与画廊鉴赏元数据清晰隔离，支持更新/迁移/废纸篓且与 day_page 100% 一致。"""
    sealer = _sealer(settings)
    tz = ZoneInfo(settings.timezone or "Asia/Tokyo")
    target_day = date(2026, 12, 10)
    moved_day = date(2026, 12, 8)
    lo = datetime.combine(target_day, datetime.min.time(), tzinfo=tz)
    hi = lo + timedelta(days=1)
    lo_moved = datetime.combine(moved_day, datetime.min.time(), tzinfo=tz)
    hi_moved = lo_moved + timedelta(days=1)

    async with pool.acquire() as c:
        # 1) Apple Photos 初次采集（含 2 张照片 + 1 段视频 + 1 张废纸篓 + 1 张次日照片）
        batch1 = [
            {"uuid": "PH-1", "taken_at": "2026-12-10T01:00:00+00:00", "tz_offset": 32400, "place": "墨田区", "kind": "photo", "live": True, "favorite": False, "trashed": False},
            {"uuid": "PH-2", "taken_at": "2026-12-10T03:00:00+00:00", "tz_offset": 32400, "place": "墨田区", "kind": "video", "duration": 14.5, "favorite": True, "trashed": False},
            {"uuid": "PH-3", "taken_at": "2026-12-10T05:00:00+00:00", "tz_offset": 32400, "place": "渋谷区", "kind": "photo", "favorite": False, "trashed": False},
            {"uuid": "PH-4", "taken_at": "2026-12-10T06:00:00+00:00", "tz_offset": 32400, "place": "新宿区", "kind": "photo", "trashed": True},
            {"uuid": "PH-NEXT", "taken_at": "2026-12-10T16:30:00+00:00", "tz_offset": 32400, "place": "台东区", "kind": "photo"},  # 东京次日 12-11
        ]
        await photos.upsert(c, sealer, "macbook", batch1, "Asia/Tokyo", actor="collector:mac")
        count_after_first = await c.fetchval("SELECT count(*) FROM events WHERE source='gallery' AND kind='photo.observed'")
        assert count_after_first == 5

        # 2) 原样重复采集：无任何投影字段变化，不应产生冗余影子事件
        await photos.upsert(c, sealer, "macbook", batch1, "Asia/Tokyo", actor="collector:mac")
        assert await c.fetchval("SELECT count(*) FROM events WHERE source='gallery' AND kind='photo.observed'") == 5

        # 3) 元数据演进：
        #    - PH-1 设为收藏且传入空地名（应保留原「墨田区」）；
        #    - PH-3 改拍摄日期到 12-08（从 12-10 迁出、迁入 12-08）；
        #    - PH-2 移入废纸篓（从 12-10 撤下）
        await photos.upsert(
            c, sealer, "macbook",
            [
                {"uuid": "PH-1", "taken_at": "2026-12-10T01:00:00+00:00", "tz_offset": 32400, "place": "", "favorite": True, "trashed": False},
                {"uuid": "PH-3", "taken_at": "2026-12-08T04:00:00+00:00", "tz_offset": 32400, "place": "渋谷区", "favorite": False, "trashed": False},
                {"uuid": "PH-2", "taken_at": "2026-12-10T03:00:00+00:00", "tz_offset": 32400, "kind": "video", "duration": 14.5, "favorite": True, "trashed": True},
            ],
            "Asia/Tokyo",
            actor="collector:mac",
        )
        assert await c.fetchval("SELECT count(*) FROM events WHERE source='gallery' AND kind='photo.observed'") == 8

        # 4) 画廊鉴赏元数据入库（壁纸 / 虹夏画作 / 曲绘）→ 产生 gallery/photo.curated，绝不混入 Apple Photos 日页统计
        hung_wall = {"photos_media_id": "gp-wall-1", "photos_base_url": "https://example.invalid/w1", "width": 3840, "height": 2160, "nbytes": 204800}
        await gphotos.upsert_wall_row(c, local_key="sunset-01", local_src="/static/walls/sunset.jpg", cat="scenery", title="夕阳海岸", hung=hung_wall, sealer=sealer, actor="owner:test")
        # 重复幂等入库同一张壁纸不产生重复事件
        await gphotos.upsert_wall_row(c, local_key="sunset-01", local_src="/static/walls/sunset.jpg", cat="scenery", title="夕阳海岸", hung=hung_wall, sealer=sealer, actor="owner:test")
        await gphotos.upsert_drawing_row(c, drawing_id=42, title="虹夏素描", hung={"photos_media_id": "gp-draw-42", "photos_base_url": "https://example.invalid/d42", "width": 1024, "height": 1024, "nbytes": 90000}, sealer=sealer, actor="nijika")
        await gphotos.upsert_song_art_row(c, image_id=99, title="星座になれたら曲绘", hung={"photos_media_id": "gp-sa-99", "photos_base_url": "https://example.invalid/s99", "width": 1600, "height": 900, "nbytes": 120000}, sealer=sealer, actor="music")

        curated_rows = await c.fetch("SELECT kind, external_id, payload FROM events WHERE source='gallery' AND kind='photo.curated' ORDER BY id")
        assert len(curated_rows) == 3
        curated_payloads = [json.loads(sealer.open(r["payload"])) for r in curated_rows]
        assert [p["domain"] for p in curated_payloads] == ["gallery_curation", "gallery_curation", "gallery_curation"]
        assert [p["kind"] for p in curated_payloads] == ["wall", "drawing", "song_art"]

    env = events.Env(pool=pool, sealer=sealer, settings=settings, today_fn=lambda: date(2026, 12, 16))
    stats = await events.route_pending(env, limit=50)
    assert stats["routed"] == 11 and stats["inbox"] == 0 and stats["notified"] == 0 and stats["failed"] == 0

    async with pool.acquire() as c:
        all_gallery = await c.fetch("SELECT kind, status, urgency, routed_to FROM events WHERE source='gallery' ORDER BY id")
        assert len(all_gallery) == 11
        assert all(r["status"] == "routed" and r["urgency"] == "quiet" for r in all_gallery)
        assert all(r["routed_to"].startswith("media_shadow:photos:asset:") for r in all_gallery if r["kind"] == "photo.observed")
        assert all(r["routed_to"].startswith("media_shadow:gallery:curated:") for r in all_gallery if r["kind"] == "photo.curated")
        assert await events.inbox(c, sealer) == []
        assert await c.fetchval("SELECT count(*) FROM shield_events") == 0

        # 5) 12-10 与 12-08 两日的日页 photos 均与 reconcile_day_photos 100% 一致
        dp_target = await day_page.collect(c, sealer, settings, target_day, now=datetime(2026, 12, 16, 10, 0, tzinfo=tz))
        rec_target = await media_shadow_events.reconcile_day_photos(c, sealer, lo, hi)
        assert rec_target["matched"] is True, f"photos target diffs: {rec_target['diffs']}"
        assert rec_target["diffs"] == []
        assert rec_target["primary"] == dp_target["photos"]
        assert rec_target["shadow"] == dp_target["photos"]
        assert dp_target["photos"]["count"] == 1
        assert dp_target["photos"]["favorites"] == 1
        assert dp_target["photos"]["places"] == [{"name": "墨田区", "count": 1}]

        dp_moved = await day_page.collect(c, sealer, settings, moved_day, now=datetime(2026, 12, 16, 10, 0, tzinfo=tz))
        rec_moved = await media_shadow_events.reconcile_day_photos(c, sealer, lo_moved, hi_moved)
        assert rec_moved["matched"] is True, f"photos moved diffs: {rec_moved['diffs']}"
        assert rec_moved["primary"] == dp_moved["photos"]
        assert dp_moved["photos"]["count"] == 1
        assert dp_moved["photos"]["places"] == [{"name": "渋谷区", "count": 1}]

        # 6) 人为制造 photo_assets 漂移 → 必须检出字段差异
        await c.execute("UPDATE photo_assets SET favorite = false WHERE uuid = 'PH-1'")
        drift = await media_shadow_events.reconcile_day_photos(c, sealer, lo, hi)
        assert drift["matched"] is False
        assert any(
            d["section"] == "summary" and d["field"] == "favorites" and d["primary"] == 0 and d["shadow"] == 1
            for d in drift["diffs"]
        )


@pytest.mark.asyncio(loop_scope="session")
async def test_media_shadow_failure_never_blocks_primary_writes(pool, clean, settings, monkeypatch):
    """影子写入抛异常或未配置密钥时，Music / Cinema / Photos / Gallery 主表写入均 100% 成功。"""
    sealer = _sealer(settings)
    bad_sealer = Sealer("")  # ready == False

    class _ExplodingSealer(Sealer):
        def __init__(self) -> None:
            super().__init__("")

        @property
        def ready(self) -> bool:
            return True

        def seal(self, text: str) -> str:
            raise RuntimeError("simulated seal crash")

    now = datetime.now(timezone.utc)

    async with pool.acquire() as c:
        # 1) Music：未配置密钥与加密器抛异常均不阻断 music_plays 写入
        m1 = await music_history.record(
            c, "owner",
            _music_body("sm1", title="星が泳ぐ", artist="マカロニえんぴつ", started_at=now - timedelta(minutes=5)),
            sealer=bad_sealer,
        )
        m2 = await music_history.record(
            c, "owner",
            _music_body("sm2", title="忘れてやらない", artist="結束バンド", started_at=now - timedelta(minutes=2)),
            sealer=_ExplodingSealer(),
        )
        assert m1["ok"] is True and m1["recorded"] is True
        assert m2["ok"] is True and m2["recorded"] is True
        assert await c.fetchval("SELECT count(*) FROM music_plays") == 2

        # 2) Cinema：加密器抛异常不阻断 cinema_watches 写入与更新
        c1 = await cinema.record_watch(
            c, "owner", "watch-fail-0001", "mv901", _brief("铃芽之旅"),
            watched=300, position=300, sealer=_ExplodingSealer(),
        )
        c2 = await cinema.record_watch(
            c, "owner", "watch-fail-0001", "mv901", _brief("铃芽之旅"),
            watched=600, position=600, finished=True, sealer=bad_sealer,
        )
        assert c1 == {"recorded": True, "new": True}
        assert c2 == {"recorded": True, "new": False}
        wrow = await c.fetchrow("SELECT watched, finished FROM cinema_watches WHERE watch_id = 'watch-fail-0001'")
        assert float(wrow["watched"]) == 600.0 and wrow["finished"] is True

        # 3) Gallery curation：加密器抛异常不阻断 gallery_media 写入
        g1 = await gphotos.upsert_wall_row(
            c,
            local_key="crash-wall-1",
            local_src="/static/walls/c.jpg",
            cat="night",
            title="夜空",
            hung={"photos_media_id": "gp-crash-1", "photos_base_url": "https://example.invalid/c", "width": 1920, "height": 1080, "nbytes": 50000},
            sealer=_ExplodingSealer(),
        )
        assert g1["local_key"] == "crash-wall-1"
        assert await c.fetchval("SELECT count(*) FROM gallery_media WHERE local_key = 'crash-wall-1'") == 1

        # 4) Photos：影子事件写库抛 DB 异常（模拟 SAVEPOINT 回滚）绝不阻断 photo_assets 写入
        async def _broken_emit(*args, **kwargs):
            # 模拟内部直接以坏连接或爆炸加密器触发 _emit_quiet_event 的异常处理
            return await media_shadow_events._emit_quiet_event(
                c,
                _ExplodingSealer(),
                source="gallery",
                kind="photo.observed",
                external_id="photo:boom",
                occurred_at=now,
                title="boom",
                payload={"uuid": "PH-FAIL"},
                actor="photos",
            )

        monkeypatch.setattr(media_shadow_events, "emit_photo_observed", _broken_emit)
        p_out = await photos.upsert(
            c,
            sealer,
            "macbook",
            [{"uuid": "PH-FAIL", "taken_at": "2026-12-10T02:00:00+00:00", "tz_offset": 32400, "place": "目黒区", "kind": "photo"}],
            "Asia/Tokyo",
        )
        assert p_out == {"added": 1, "updated": 0, "skipped": 0}
        assert await c.fetchval("SELECT count(*) FROM photo_assets WHERE uuid = 'PH-FAIL'") == 1
        assert await c.fetchval("SELECT count(*) FROM events WHERE source IN ('music', 'cinema', 'gallery')") == 0
