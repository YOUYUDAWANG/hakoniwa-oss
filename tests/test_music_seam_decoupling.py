"""Step 5.3 PR 1–3 永久 AST 守门与解耦行为测试（Music 拆仓前置防回潮）。

锁死以下接缝边界：
1. 核心模块 http_core.py、atelier.py、data_sources.py、sense_distill.py、day_page.py、
   day_techo.py、day_techo_analytics.py、nijika_bridge.py、feedback.py、memory_film.py、
   music_projection.py 绝不再直接 import Music 域模块，且绝不再包含 music_* 表的裸 SQL；
2. PR 3 实时轨核心模块 presence.py、context_builder.py、chat_bridge_runtime.py、plain_chat.py、
   butler_http.py、mcp_tools.py、nijika_mcp.py、media_routines.py 零直接 import music*（仅经
   music_runtime_adapter / music_projection），零 music_sessions/music_brought 等裸 SQL；
3. Music 模块去反向耦合：music_talk.py 零 import day_page、music_picks.py 零 import chat_bridge_runtime、
   music_lore.py 零 import wish_radar、music_control.py 零 import control_park、music_mcp.py 零核心编排反向导入；
4. music_http.py 不再定义 /api/space/sessions、/api/say、/api/offers 通用核心路由（已迁出至 space_routes.py）；
5. 行为测试覆盖：注册态 vs 卸载降级态、10 条迁出路由、MusicError → 502 异常映射、独立 SSRF 兜底、
   历史有效听歌幂等回填与全口径对账、day_techo/feedback/memory_film 双态降级，以及 PR 3 进程内 vs
   create_music_app() 独立 ASGI HTTP 双模端到端、6 内部端点 401/403 鉴权拒止、mount_music_in_core 开关与远端不可达平滑降级。
"""

from __future__ import annotations

import ast
from datetime import datetime, timezone
import json
from pathlib import Path
import re
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock

import httpx
import pytest
from starlette.applications import Starlette

ROOT = Path(__file__).resolve().parents[1]
PKG = ROOT / "hakoniwa"

_FORBIDDEN_MUSIC_SQL_TOKENS = (
    "music_plays",
    "music_audio_features",
    "music_sessions",
    "music_moment",
    "music_rec_picks",
    "music_brought",
    "music_song_art",
    "music_song_art_song_prefs",
    "music_song_art_artist_prefs",
    "music_song_art_album_prefs",
    "music_song_notes",
    "music_commands",
)
_SQL_RX = re.compile(r"\b(?:SELECT|FROM|INSERT|UPDATE|DELETE|JOIN|TO_REGCLASS)\b", re.I)

_EXTRACTED_SPACE_ROUTES: set[tuple[str, str]] = {
    ("POST", "/api/space/sessions/{sid}"),
    ("POST", "/api/space/sessions/{sid}/commands/{cid:int}"),
    ("POST", "/api/say/whisper"),
    ("POST", "/api/say/her"),
    ("POST", "/api/offers/context"),
    ("POST", "/api/offers/act"),
    ("POST", "/api/offers/undo"),
    ("GET", "/api/offers/stats"),
    ("POST", "/api/offers/mute"),
    ("POST", "/api/offers/{offer_id:int}"),
}


def _imported_internal_modules(py_path: Path) -> set[str]:
    tree = ast.parse(py_path.read_text(encoding="utf-8"), filename=str(py_path))
    found: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                name = alias.name
                found.add(name.removeprefix("hakoniwa.").split(".")[0] if name.startswith("hakoniwa.") else name.split(".")[0])
        elif isinstance(node, ast.ImportFrom):
            mod = node.module or ""
            if node.level > 0:
                if mod:
                    found.add(mod.split(".")[0])
                else:
                    for alias in node.names:
                        found.add(alias.name.split(".")[0])
            elif mod.startswith("hakoniwa."):
                found.add(mod.removeprefix("hakoniwa.").split(".")[0])
            elif mod == "hakoniwa":
                for alias in node.names:
                    found.add(alias.name.split(".")[0])
    return found


def _raw_sql_hits(py_path: Path, tokens: tuple[str, ...]) -> list[str]:
    tree = ast.parse(py_path.read_text(encoding="utf-8"), filename=str(py_path))
    return [
        node.value
        for node in ast.walk(tree)
        if isinstance(node, ast.Constant)
        and isinstance(node.value, str)
        and _SQL_RX.search(node.value)
        and any(tok in node.value for tok in tokens)
    ]


def test_core_modules_do_not_import_music_or_contain_raw_music_sql():
    from hakoniwa import data_sources

    pr1_core = ("http_core.py", "atelier.py", "data_sources.py", "sense_distill.py")
    pr2_core = (
        "day_page.py",
        "day_techo.py",
        "day_techo_analytics.py",
        "nijika_bridge.py",
        "feedback.py",
        "memory_film.py",
        "music_projection.py",
    )
    for rel in (*pr1_core, *pr2_core):
        p = PKG / rel
        mods = _imported_internal_modules(p)
        allowed = set() if rel == "music_projection.py" else {"music_projection"}
        bad = sorted(
            m for m in mods
            if (m == "music" or m.startswith("music_")) and m not in allowed
        )
        assert not bad, f"hakoniwa/{rel} 不允许直接导入 Music 域模块：{bad}"

        sql_hits = _raw_sql_hits(p, _FORBIDDEN_MUSIC_SQL_TOKENS)
        assert not sql_hits, f"hakoniwa/{rel} 不允许包含 Music 裸 SQL：{sql_hits}"

    src_obj = data_sources.BY_KEY["music"]
    assert src_obj.latest_sql == "", "data_sources.music 不允许硬编码 latest_sql"
    assert src_obj.latest_fn is not None, "data_sources.music 必须经 latest_fn 提供器查询"


def test_music_modules_have_no_forbidden_reverse_imports_or_host_routes():
    forbidden_by_file = {
        "music_talk.py": {"day_page"},
        "music_picks.py": {"chat_bridge_runtime"},
        "music_lore.py": {"wish_radar"},
        "music_control.py": {"control_park"},
        "music_http.py": {"space_control", "say", "goal_sync"},
    }
    for rel, forbidden in forbidden_by_file.items():
        mods = _imported_internal_modules(PKG / rel)
        bad = sorted(mods & forbidden)
        assert not bad, f"hakoniwa/{rel} 禁止反向导入核心模块：{bad}"

    from hakoniwa import music_http, space_routes

    music_paths = [r.path for r in music_http.routes()]
    bad_paths = [
        path for path in music_paths
        if path.startswith(("/api/space/sessions", "/api/say", "/api/offers"))
    ]
    assert not bad_paths, f"hakoniwa/music_http.py 不允许再定义通用核心路由：{bad_paths}"

    space_pairs: set[tuple[str, str]] = set()
    for r in space_routes.routes():
        for m in (r.methods or {"GET"}):
            if m != "HEAD":
                space_pairs.add((m, r.path))
    assert space_pairs == _EXTRACTED_SPACE_ROUTES


def test_music_error_maps_to_502_without_http_core_importing_music():
    from hakoniwa import http_core, music

    # 即使不依赖 _MODULE_ERRORS 注册，凭借通用协议属性也能精确映射 502 {"error": "music"}
    saved = list(http_core._MODULE_ERRORS)
    try:
        http_core._MODULE_ERRORS[:] = [e for e in http_core._MODULE_ERRORS if e[0] is not music.MusicError]
        resp = http_core._error_response(music.MusicError("navidrome down"), {})
        assert resp is not None and resp.status_code == 502
        assert json.loads(resp.body) == {"error": "music", "detail": "navidrome down"}
    finally:
        http_core._MODULE_ERRORS[:] = saved


@pytest.mark.asyncio
async def test_music_providers_registration_and_graceful_degradation():
    from hakoniwa import (
        atelier,
        data_sources,
        domain_registry,
        music_lore,
        music_picks,
        music_providers,
        music_song_art,
        music_song_art_v2,
        sense_distill,
    )
    from hakoniwa.seal import Sealer

    ts_play = datetime(2026, 12, 16, 1, 0, tzinfo=timezone.utc)
    ts_event = datetime(2026, 12, 16, 2, 0, tzinfo=timezone.utc)

    class _FakeConn:
        def __init__(self) -> None:
            self.queries: list[str] = []

        async def fetch(self, sql: str, *args: Any) -> list[dict[str, Any]]:
            self.queries.append(sql)
            if "FROM music_plays" in sql:
                return [{
                    "title": "星座になれたら",
                    "artist": "結束バンド",
                    "album": "結束バンド",
                    "started_at": ts_play,
                }]
            if "FROM atelier_materials" in sql:
                return []
            return []

        async def fetchval(self, sql: str, *args: Any) -> Any:
            self.queries.append(sql)
            if "FROM music_plays" in sql:
                return ts_play
            if "FROM events WHERE source = 'music'" in sql:
                return ts_event
            return None

    conn = _FakeConn()
    sealer = Sealer("")
    music_providers.register_music_providers()
    domain_registry.register_atelier_song_art_hooks(
        on_job_finished_fn=music_song_art.on_atelier_job_finished,
        delete_song_art_image_fn=music_song_art_v2.delete_song_art_image,
    )
    try:
        # 1. 注册态：探针、回忆、画桌角色预设均经 domain_registry 生效
        assert await data_sources.BY_KEY["music"].latest_fn(conn) == ts_play
        hits = await sense_distill._more_music(conn, sealer, "星座", on=None, nenrin=None)
        assert len(hits) == 1 and hits[0]["domain"] == "music" and "星座になれたら" in hits[0]["excerpt"]

        mats_reg = await atelier.list_materials(conn, sealer)
        assert any(str(m.get("id") or "").startswith("preset:band-") for m in mats_reg["materials"])
        assert domain_registry.get_atelier_song_art_hooks() is not None

        # 2. 卸载/拆仓降级态：零 music_plays 裸 SQL，平滑降级
        music_providers.unregister_music_providers()
        conn.queries.clear()

        assert await data_sources.BY_KEY["music"].latest_fn(conn) == ts_event
        assert await sense_distill._more_music(conn, sealer, "星座", on=None, nenrin=None) == []
        assert all("music_plays" not in q for q in conn.queries)

        mats_deg = await atelier.list_materials(conn, sealer)
        assert not any(str(m.get("id") or "").startswith("preset:band-") for m in mats_deg["materials"])
        # 卸载态下 _notify_song_art 安全静默返回
        await atelier._notify_song_art(SimpleNamespace(), {"purpose": "image.song_art", "version_id": 1})

        # 3. 独立降级：music_picks.persona 与 music_lore SSRF 守卫不依赖核心模块注册
        saved_persona = domain_registry._PERSONA_PROMPT_FN
        saved_guard = domain_registry.get_web_guard()
        try:
            domain_registry.unregister_persona_prompt()
            assert "小夏" in music_picks.persona()
            assert music_picks.persona("自定义提示") == "自定义提示"

            domain_registry.unregister_web_guard()
            blocked = await music_lore.read_public_page(
                "http://127.0.0.1:8890/secret",
                transport=httpx.MockTransport(lambda req: httpx.Response(200, text="nope")),
            )
            assert blocked["ok"] is False and "不允许访问" in blocked["error"]
        finally:
            if saved_persona is not None:
                domain_registry.register_persona_prompt(saved_persona)
            if saved_guard is not None:
                domain_registry.register_web_guard(
                    validate_public_url_fn=saved_guard.validate_public_url_fn,
                    is_gated_response_fn=saved_guard.is_gated_response_fn,
                    blocked_error_cls=saved_guard.blocked_error_cls,
                    max_redirect_hops=saved_guard.max_redirect_hops,
                )
    finally:
        music_providers.register_music_providers()
        domain_registry.register_atelier_song_art_hooks(
            on_job_finished_fn=music_song_art.on_atelier_job_finished,
            delete_song_art_image_fn=music_song_art_v2.delete_song_art_image,
        )


@pytest.mark.asyncio
async def test_extracted_space_routes_serve_http_requests(monkeypatch):
    from hakoniwa import auth, http_core, offers, say, space_control, space_routes

    owner = auth.Principal("owner", "kumo", frozenset({"read", "write", "sealed"}), "passkey")

    class _DummyPool:
        class _Ctx:
            async def __aenter__(self):
                return SimpleNamespace()

            async def __aexit__(self, *args):
                return False

        def acquire(self):
            return self._Ctx()

    st = SimpleNamespace(
        pool=_DummyPool(),
        sealer=SimpleNamespace(ready=True),
        settings=SimpleNamespace(origin="http://local.test", timezone="Asia/Tokyo", read_only_mode=False, expected_epoch=None, node_id=""),
        auth=SimpleNamespace(principal=AsyncMock(return_value=owner)),
        pinned_epoch=None,
    )
    monkeypatch.setattr(http_core, "state", st)
    monkeypatch.setattr(space_routes, "state", st)
    monkeypatch.setattr(http_core, "audit", AsyncMock())
    monkeypatch.setattr(space_control, "heartbeat", AsyncMock(return_value=[{"id": 1, "action": "next"}]))
    monkeypatch.setattr(say, "whisper", AsyncMock(return_value={"show": False}))
    monkeypatch.setattr(offers, "stats", AsyncMock(return_value={"muted": [], "totals": {}}))

    app = Starlette(routes=space_routes.routes())
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://local.test") as client:
        r1 = await client.post("/api/space/sessions/11111111-1111-1111-1111-111111111111", json={"surface": "gallery", "enabled": True})
        assert r1.status_code == 200 and r1.json() == {"commands": [{"id": 1, "action": "next"}]}

        r2 = await client.post("/api/say/whisper", json={})
        assert r2.status_code == 200 and r2.json() == {"show": False}

        r3 = await client.get("/api/offers/stats")
        assert r3.status_code == 200 and r3.json() == {"muted": [], "totals": {}}


@pytest.mark.asyncio(loop_scope="session")
async def test_music_backfill_idempotent_reconcile_and_projection(pool, clean, settings):
    """Step 5.3 PR 2：验证 scripts/backfill_music_events.py 幂等回填、全口径对账与 music_projection 纯事件投影。"""
    import importlib.util
    from datetime import timedelta
    from zoneinfo import ZoneInfo

    from hakoniwa import media_shadow_events, music_projection
    from hakoniwa.seal import Sealer

    spec = importlib.util.spec_from_file_location("backfill_music_events", ROOT / "scripts" / "backfill_music_events.py")
    assert spec and spec.loader
    bf_mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(bf_mod)

    sealer = Sealer(settings.seal_key.get_secret_value())
    tz = ZoneInfo("Asia/Tokyo")
    d1_t1 = datetime(2026, 12, 10, 21, 0, tzinfo=tz)
    d1_t2 = datetime(2026, 12, 10, 21, 5, tzinfo=tz)
    d1_skip = datetime(2026, 12, 10, 21, 8, tzinfo=tz)
    d1_short = datetime(2026, 12, 10, 21, 10, tzinfo=tz)
    d2_t1 = datetime(2026, 12, 11, 9, 30, tzinfo=tz)

    async with pool.acquire() as conn:
        await conn.execute(
            """INSERT INTO music_plays(owner, play_id, song_id, title, artist, album, duration, listened, position, reason, resumed, outcome, queued_by, started_by, started_at, ended_at)
               VALUES
                 ('owner', 'bf-m1', 's1', '星座になれたら', '結束バンド', '結束バンド', 240, 238, 240, 'ended', false, 'finished', 'user', 'user', $1, $2),
                 ('owner', 'bf-m2', 's2', '晴る', 'ヨルシカ', '', 260, 45, 45, 'closed', false, 'partial', 'user', 'auto', $3, $4),
                 ('owner', 'bf-skip', 's3', '秒切曲', '某歌手', '', 200, 4, 4, 'changed', false, 'skipped', 'nijika', 'user', $5, $6),
                 ('owner', 'bf-short', 's4', '短播曲', '某歌手', '', 200, 10, 10, 'closed', false, 'partial', 'user', 'user', $7, $8),
                 ('owner', 'bf-m3', 's1', '星座になれたら', '結束バンド', '結束バンド', 240, 240, 240, 'ended', false, 'finished', 'user', 'user', $9, $10)""",
            d1_t1, d1_t1 + timedelta(seconds=238),
            d1_t2, d1_t2 + timedelta(seconds=45),
            d1_skip, d1_skip + timedelta(seconds=4),
            d1_short, d1_short + timedelta(seconds=10),
            d2_t1, d2_t1 + timedelta(seconds=240),
        )
        # 模拟已有 1 条在线双写影子事件（bf-m3），验证回填不会重复插入
        await media_shadow_events.emit_music_play(
            conn, play_id="bf-m3", song_id="s1", title="星座になれたら", artist="結束バンド",
            album="結束バンド", duration=240, listened=240, position=240, reason="ended",
            outcome="finished", started_at=d2_t1, ended_at=d2_t1 + timedelta(seconds=240),
            owner="owner", sealer=sealer, actor="music",
        )
        before_plays_cnt = await conn.fetchval("SELECT count(*) FROM music_plays")

        # 1. dry-run：不写库，精准统计 3 条有效（1 已覆盖 + 2 待补齐）、2 条无效跳过
        dry = await bf_mod.apply_music_backfill(conn, sealer, dry_run=True, tz_name="Asia/Tokyo")
        assert dry["dry_run"] is True
        assert dry["total_plays_in_db"] == 5
        assert dry["effective_plays_in_db"] == 3
        assert dry["skipped_ineffective"] == 2
        assert dry["already_covered"] == 1
        assert dry["to_backfill"] == 2
        assert dry["inserted"] == 0
        assert dry["distinct_dates_count"] == 2

        # 2. 首次实跑：补齐 2 条，原表不动
        run1 = await bf_mod.apply_music_backfill(conn, sealer, dry_run=False, tz_name="Asia/Tokyo")
        assert run1["inserted"] == 2 and run1["skipped_conflict"] == 0
        assert await conn.fetchval("SELECT count(*) FROM music_plays") == before_plays_cnt

        # 3. 二次复跑：严格幂等 inserted=0
        run2 = await bf_mod.apply_music_backfill(conn, sealer, dry_run=False, tz_name="Asia/Tokyo")
        assert run2["to_backfill"] == 0 and run2["inserted"] == 0 and run2["already_covered"] == 3

        # 4. 全活跃日期 reconcile_day_music 零差异
        vf = await bf_mod.verify_all_music_days(conn, sealer, tz_name="Asia/Tokyo")
        assert vf["all_matched"] is True and vf["matched_days"] == 2 and vf["mismatched_days"] == 0

        # 5. music_projection 全部投影函数验证
        lo_d1 = datetime(2026, 12, 10, 0, 0, tzinfo=tz)
        hi_d1 = lo_d1 + timedelta(days=1)
        day_m = await music_projection.day_effective_music_from_events(conn, sealer, lo_d1, hi_d1)
        assert day_m["plays"] == 2 and len(day_m["top"]) == 2
        lines = await music_projection.day_music_lines_from_events(conn, sealer, lo_d1, hi_d1)
        assert any("星座になれたら" in x for x in lines) and any("晴る" in x for x in lines)
        recent = await music_projection.recent_plays_from_events(
            conn, sealer, d1_t1, d1_t2 + timedelta(minutes=10), limit=1,
        )
        assert len(recent) == 1 and recent[0]["title"] == "晴る"


@pytest.mark.asyncio(loop_scope="session")
async def test_techo_feedback_and_memory_film_music_dual_state(pool, clean, settings):
    """Step 5.3 PR 2：验证 day_techo_analytics / feedback / memory_film 在 Music 提供器注册态与卸载降级态下均行为正确。"""
    from datetime import date, timedelta
    from zoneinfo import ZoneInfo

    from hakoniwa import (
        day_techo_analytics,
        domain_registry,
        feedback,
        media_shadow_events,
        memory_film,
        music_lore,
        music_providers,
    )
    from hakoniwa.seal import Sealer

    sealer = Sealer(settings.seal_key.get_secret_value())
    tz = ZoneInfo("Asia/Tokyo")
    now_utc = datetime.now(timezone.utc)
    recent_ts = now_utc - timedelta(hours=1)
    today_jst = now_utc.astimezone(tz).date()

    music_providers.register_music_providers()
    domain_registry.register_music_analytics_providers(song_key_fn=music_lore.song_key)
    try:
        async with pool.acquire() as conn:
            await conn.execute(
                """INSERT INTO music_plays(owner, play_id, song_id, title, artist, album, duration, listened, position, reason, resumed, outcome, queued_by, started_by, started_at, ended_at)
                   VALUES
                     ('owner', 'ds-ok', 'song-ds-1', '忘れないで', '結束バンド', '結束バンド', 210, 208, 210, 'ended', false, 'finished', 'user', 'user', $1, $2),
                     ('owner', 'ds-skip', 'song-ds-2', '被切掉的歌', '测试歌手', '', 200, 10, 10, 'changed', false, 'skipped', 'nijika', 'user', $3, $4)""",
                recent_ts, recent_ts + timedelta(seconds=208),
                recent_ts + timedelta(minutes=5), recent_ts + timedelta(minutes=5, seconds=10),
            )
            await media_shadow_events.emit_music_play(
                conn, play_id="ds-ok", song_id="song-ds-1", title="忘れないで", artist="結束バンド",
                album="結束バンド", duration=210, listened=208, position=210, reason="ended",
                outcome="finished", queued_by="user", started_by="user",
                started_at=recent_ts, ended_at=recent_ts + timedelta(seconds=208),
                owner="owner", sealer=sealer, actor="music",
            )

            # 1. 注册态：feedback 捕获虹夏排歌秒切，memory_film 正常聚合
            fb_reg = await feedback.music(conn)
            assert fb_reg["her_picks"].get("skipped") == 1 and len(fb_reg["his_skips_early"]) == 1
            mf_reg = await memory_film.build_memory_film(conn, sealer, owner="owner", days=30)
            assert any(s["title"] == "忘れないで" for s in mf_reg["song_threads"])

            # 2. 卸载降级态：feedback 平滑返回空；memory_film 与 day_techo_analytics 经 music_projection 从 events 读回有效播放
            music_providers.unregister_music_providers()
            fb_deg = await feedback.music(conn)
            assert fb_deg == {"days": 7, "her_picks": {}, "his_picks": {}, "his_skips_early": []}

            mf_deg = await memory_film.build_memory_film(conn, sealer, owner="owner", days=30)
            assert any(s["title"] == "忘れないで" for s in mf_deg["song_threads"])

            lo = datetime(today_jst.year, today_jst.month, today_jst.day, tzinfo=tz)
            hi = lo + timedelta(days=1)
            ch = [{"time": f"{recent_ts.astimezone(tz).strftime('%H:%M')}–{(recent_ts + timedelta(minutes=10)).astimezone(tz).strftime('%H:%M')}", "text": "听歌"}]
            attached = await day_techo_analytics.attach_chapter_artifacts(conn, sealer, today_jst, lo, hi, tz, ch)
            assert isinstance(attached, list) and len(attached) == 1
    finally:
        music_providers.register_music_providers()
        domain_registry.register_music_analytics_providers(song_key_fn=music_lore.song_key)


@pytest.mark.asyncio(loop_scope="session")
async def test_music_day_top_collate_c_deterministic_across_cjk_jp_ascii(pool, clean, settings):
    """中/日/英混排同次数曲目且超过 15 首截断时，SQL COLLATE "C" 与纯事件 Python 投影排序 100% 一致。"""
    from datetime import timedelta
    from zoneinfo import ZoneInfo

    from hakoniwa import media_shadow_events, music_history, music_projection
    from hakoniwa.seal import Sealer

    sealer = Sealer(settings.seal_key.get_secret_value())
    tz = ZoneInfo("Asia/Tokyo")
    lo = datetime(2026, 11, 10, 0, 0, tzinfo=tz).astimezone(timezone.utc)
    hi = lo + timedelta(days=1)

    # 5 首 2 次播放（英/中/日及同题不同歌手混排）+ 16 首 1 次播放（ASCII / 假名 / 汉字混排，强制触发 top_limit=15 截断）
    tracks: list[tuple[str, str, int]] = [
        ("像风一样自由", "许巍", 2),
        ("青い珊瑚礁", "石見舞菜香", 2),
        ("Calc.", "鹿乃", 2),
        ("青春コンプレックス", "結束バンド", 2),
        ("青春コンプレックス", "Bocchi", 2),
        ("FREELY TOMORROW", "ヰ世界情緒", 1),
        ("ORION (Live Cover)", "理芽", 1),
        ("Re:Re:", "理芽", 1),
        ("Tokyo自由系*ガール", "No 1 feel alone", 1),
        ("sweety glitch", "初音ミク", 1),
        ("かいか", "理芽", 1),
        ("アディオス", "DAZBEE", 1),
        ("カタマリオンザドゥン", "花海咲季", 1),
        ("シリウスの心臓", "ヰ世界情緒", 1),
        ("チェリー", "Spitz", 1),
        ("ミラージュ・ミラー", "Charlotte・Charlotte", 1),
        ("ムリムリ進化論", "ナナヲアカリ", 1),
        ("晴天", "周杰伦", 1),
        ("夜曲", "周杰伦", 1),
        ("Zebra", "Alpha", 1),
        ("alpha", "Beta", 1),
    ]

    async with pool.acquire() as conn:
        idx = 0
        for title, artist, times in tracks:
            for rep in range(times):
                idx += 1
                pid = f"collate-play-{idx:03d}"
                sid = f"song-col-{idx:03d}"
                ts = lo + timedelta(minutes=idx)
                await conn.execute(
                    """INSERT INTO music_plays(owner, play_id, song_id, title, artist, album, duration, listened, position, reason, resumed, outcome, queued_by, started_by, started_at, ended_at)
                       VALUES ('owner', $1, $2, $3, $4, '', 200, 195, 200, 'ended', false, 'finished', 'user', 'user', $5, $6)""",
                    pid, sid, title, artist, ts, ts + timedelta(seconds=195),
                )
                await media_shadow_events.emit_music_play(
                    conn,
                    play_id=pid,
                    song_id=sid,
                    title=title,
                    artist=artist,
                    duration=200.0,
                    listened=195.0,
                    position=200.0,
                    reason="ended",
                    outcome="finished",
                    started_at=ts,
                    ended_at=ts + timedelta(seconds=195),
                    owner="owner",
                    sealer=sealer,
                    actor="music",
                )

        primary = await media_shadow_events.primary_day_music(conn, lo, hi, top_limit=15)
        legacy = await music_history.day_effective_music(conn, lo, hi, top_limit=15)
        shadow = await music_projection.day_effective_music_from_events(conn, sealer, lo, hi, top_limit=15)
        rec = await media_shadow_events.reconcile_day_music(conn, sealer, lo, hi, top_limit=15)

    expected_plays = sum(t[2] for t in tracks)
    assert primary["plays"] == legacy["plays"] == shadow["plays"] == expected_plays
    assert len(primary["top"]) == len(legacy["top"]) == len(shadow["top"]) == 15
    assert primary == legacy == shadow
    assert rec["matched"] is True and rec["diffs"] == []
    # 验证同次数（times=2）严格遵循 Unicode 码点序（ASCII < 中文 < 日文，且同曲名下 artist 也按码点序）
    assert [(x["title"], x["artist"]) for x in shadow["top"][:5]] == [
        ("Calc.", "鹿乃"),
        ("像风一样自由", "许巍"),
        ("青い珊瑚礁", "石見舞菜香"),
        ("青春コンプレックス", "Bocchi"),
        ("青春コンプレックス", "結束バンド"),
    ]


# ---------- Step 5.3 PR 3：实时轨双模适配器 + 独立 music_app ASGI 守门与端到端测试 ----------


def test_core_realtime_modules_only_depend_on_music_runtime_adapter():
    """PR 3 永久 AST 守门：8 个核心实时模块零直接导入 music* 且零 music_* 裸 SQL；music_mcp 零核心反向耦合。"""
    targets: dict[str, set[str]] = {
        "presence.py": {"music_runtime_adapter"},
        "context_builder.py": {"music_runtime_adapter"},
        "chat_bridge_runtime.py": {"music_runtime_adapter"},
        "plain_chat.py": {"music_runtime_adapter"},
        "butler_http.py": {"music_runtime_adapter"},
        "mcp_tools.py": {"music_runtime_adapter"},
        "nijika_mcp.py": {"music_runtime_adapter", "music_projection"},
        "media_routines.py": {"music_runtime_adapter"},
    }
    for rel, allowed in targets.items():
        p = PKG / rel
        mods = _imported_internal_modules(p)
        bad = sorted(
            m for m in mods
            if (m == "music" or m.startswith("music_")) and m not in allowed
        )
        assert not bad, f"hakoniwa/{rel} 不允许直接导入 Music 域模块，请改走 music_runtime_adapter：{bad}"
        assert "music_runtime_adapter" in mods, f"hakoniwa/{rel} 必须经 music_runtime_adapter 访问 Music 实时能力"

        sql_hits = _raw_sql_hits(p, _FORBIDDEN_MUSIC_SQL_TOKENS)
        assert not sql_hits, f"hakoniwa/{rel} 不允许包含 Music 裸 SQL：{sql_hits}"

    mmcp_mods = _imported_internal_modules(PKG / "music_mcp.py")
    forbidden_core = {
        "nijika_mcp",
        "nijika_bridge",
        "plain_chat",
        "butler_http",
        "portrait",
        "daytalk",
        "offers",
        "routines",
        "media_routines",
        "http_core",
        "server",
    }
    bad_core = sorted(
        m for m in mmcp_mods
        if m in forbidden_core or m in ("cinema", "books") or m.startswith(("cinema_", "books_"))
    )
    assert not bad_core, f"hakoniwa/music_mcp.py 不允许反向耦合核心编排或其他域模块：{bad_core}"


def test_mount_music_in_core_toggle_controls_core_api_music_routes():
    """mount_music_in_core=True（默认）保持现网零变化；False 时核心彻底不挂载 /api/music/*，由独立 music_app 承接。"""
    from hakoniwa import (
        config,
        http_core,
        music_app,
        music_artist,
        music_http,
        music_online,
        music_song_art_v2,
        seal,
        server,
    )

    valid_key = seal.new_key()
    s_default = config.Settings(
        _env_file=None,
        database_url="postgresql://x:x@127.0.0.1:5432/x",
        seal_key=valid_key,
    )
    assert s_default.mount_music_in_core is True
    core_default = server.build_app(s_default)
    default_music_paths = {p for r in core_default.routes if (p := getattr(r, "path", "")).startswith("/api/music")}
    assert "/api/music" in default_music_paths
    assert "/api/music/sessions/{sid}" in default_music_paths
    assert "/api/music/online/search" in default_music_paths
    assert "/api/music/artist-online" in default_music_paths

    s_detached = config.Settings(
        _env_file=None,
        database_url="postgresql://x:x@127.0.0.1:5432/x",
        seal_key=valid_key,
        mount_music_in_core=False,
    )
    core_detached = server.build_app(s_detached)
    detached_music_paths = sorted(
        p for r in core_detached.routes if (p := getattr(r, "path", "")).startswith("/api/music")
    )
    assert not detached_music_paths, f"mount_music_in_core=False 时核心不应挂载 /api/music/*：{detached_music_paths}"

    standalone = music_app.create_music_app(s_detached, internal_token="tok-music-check")
    standalone_paths = {getattr(r, "path", "") for r in standalone.routes}
    assert "/health" in standalone_paths
    for internal_path in (
        "/internal/music/now-playing",
        "/internal/music/context",
        "/internal/music/song-focus",
        "/internal/music/session-check",
        "/internal/music/mcp-op",
        "/internal/music/routine-ingest",
    ):
        assert internal_path in standalone_paths

    expected_routes = [
        *music_http.routes(),
        *music_online.routes(music_http),
        *music_artist.routes(music_http),
        *music_song_art_v2.build_routes(
            api_wrap=http_core.api, state=http_core.state, json_fn=http_core._json, body_fn=http_core._body,
        ),
    ]
    expected_music_paths = {getattr(r, "path", "") for r in expected_routes}
    assert expected_music_paths.issubset(standalone_paths)
    assert len(expected_routes) >= 120


@pytest.mark.asyncio
async def test_music_app_internal_endpoints_reject_missing_wrong_or_unconfigured_token():
    """6 个内部端点强制常量时间校验 X-Hakoniwa-Internal-Token：未配置/缺失/错误一律拒止（401/403），绝不裸奔。"""
    from hakoniwa import config, music_app

    internal_paths = (
        "/internal/music/now-playing",
        "/internal/music/context",
        "/internal/music/song-focus",
        "/internal/music/session-check",
        "/internal/music/mcp-op",
        "/internal/music/routine-ingest",
    )

    s_no_tok = config.Settings(
        _env_file=None,
        database_url="postgresql://x:x@127.0.0.1:5432/x",
        music_internal_token="",
    )
    app_no_tok = music_app.create_music_app(s_no_tok)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app_no_tok), base_url="http://music.test") as cli:
        for path in internal_paths:
            r = await cli.post(path, json={"op": "recent"})
            assert r.status_code == 403 and r.json()["error"] == "internal_token_not_configured"

    s_tok = config.Settings(
        _env_file=None,
        database_url="postgresql://x:x@127.0.0.1:5432/x",
        music_internal_token="secret-music-internal-token",
    )
    app_tok = music_app.create_music_app(s_tok)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app_tok), base_url="http://music.test") as cli:
        for path in internal_paths:
            r_missing = await cli.post(path, json={"op": "recent"})
            assert r_missing.status_code == 401 and r_missing.json()["error"] == "internal_unauthorized"
            r_wrong = await cli.post(
                path,
                json={"op": "recent"},
                headers={"X-Hakoniwa-Internal-Token": "wrong-token"},
            )
            assert r_wrong.status_code == 403 and r_wrong.json()["error"] == "internal_forbidden"


@pytest.mark.asyncio(loop_scope="session")
async def test_music_runtime_adapter_dual_mode_e2e_and_graceful_degradation(pool, clean, settings, monkeypatch):
    """PR 3 双模端到端验收：
    ① 进程内默认模式与 ② create_music_app() 独立 ASGI HTTP 模式均完整支持全部 6 个内部能力
      （now_playing / build_music_context / song_focus_line / verify_music_session / call_music_mcp_op / run_music_routine_ingest）；
    ③ 独立服务不可达时 now_playing / build_music_context / song_focus_line / verify_music_session / routine 平滑降级，
      call_music_mcp_op 明确抛出 MusicAdapterError(503, music_unreachable)。
    """
    from datetime import timedelta
    from zoneinfo import ZoneInfo

    from hakoniwa import (
        auth,
        music,
        music_app,
        music_bring,
        music_http,
        music_runtime_adapter,
        music_talk,
        nijika_mcp,
    )
    from hakoniwa.seal import Sealer

    local_settings = settings.model_copy(
        update={"music_internal_url": "", "music_internal_token": ""}
    )
    sealer = Sealer(local_settings.seal_key.get_secret_value())
    tz = ZoneInfo(local_settings.timezone)
    now_dt = datetime.now(timezone.utc)
    today_d = now_dt.astimezone(tz).date()
    nijika = auth.Principal(kind="key", name="nijika", scopes=frozenset({"read", "write", "sealed", "nijika"}))
    sid_uuid = "44444444-4444-4444-8444-444444444444"
    song_obj = {"id": "song-pr3-1", "title": "星座になれたら", "artist": "結束バンド"}
    focus_obj = {"kind": "song", "id": "song-pr3-1", "title": "星座になれたら", "subtitle": "結束バンド"}

    async with pool.acquire() as conn:
        await conn.execute(
            """INSERT INTO music_sessions(id, owner, revision, enabled, snapshot, updated_at)
               VALUES ($1, 'owner:dev', 7, true,
                       '{"revision":7,"status":"playing","song":{"id":"song-pr3-1","title":"星座になれたら","artist":"結束バンド","album":"結束バンド"}}'::jsonb,
                       now())""",
            sid_uuid,
        )
        await conn.execute(
            """INSERT INTO music_plays(owner, play_id, song_id, title, artist, album, duration, listened, position, reason, resumed, outcome, queued_by, started_by, started_at, ended_at)
               VALUES ('owner', 'pr3-play-1', 'song-pr3-1', '星座になれたら', '結束バンド', '結束バンド', 240, 236, 240, 'ended', false, 'finished', 'user', 'user', $1, $2)""",
            now_dt - timedelta(minutes=10),
            now_dt - timedelta(minutes=6),
        )
        await music_talk.remember_note(conn, sealer, "owner", song_obj, "副歌贝斯进来的瞬间特别亮")
        await conn.execute(
            """INSERT INTO music_lyrics_cache(song_id, synced, lines, source, expires_at, note)
               VALUES ('song-pr3-1', true, $1::jsonb, 'netease', now() + interval '1 day', '')""",
            [{"time": 10.0, "text": "もうすぐ時計は6時"}],
        )

    # Mock 在线带歌服务 + 曲库，覆盖 routine-ingest 双模闭环
    class _FakeOnline:
        async def search(self, source: str, q: str) -> list[dict[str, Any]]:
            return [{
                "ref": f"{source}:pr3-99",
                "source": source,
                "title": f"{q}",
                "artist": "結束バンド",
                "album": "結束バンド",
                "duration": 220,
            }]

        async def ingest(self, ref: str, labels: dict[str, str] | None = None) -> dict[str, Any]:
            return {"ok": True, "status": "submitted", "ref": ref, "title": (labels or {}).get("title") or ""}

        async def aclose(self) -> None:
            return None

    fake_library = music_bring.Library([{
        "id": "song-pr3-1",
        "title": "星座になれたら",
        "artist": "結束バンド",
        "album": "結束バンド",
        "duration": 240,
    }])

    async def _fake_conf() -> music.Conf:
        return music.Conf(url="http://navidrome.local", user="u", password="p")

    monkeypatch.setattr(music_http, "_music_conf", _fake_conf)
    monkeypatch.setattr(music_http, "_music_online", lambda _conf: _FakeOnline())
    monkeypatch.setattr(music_http, "_music_library", lambda: fake_library)

    local_st = SimpleNamespace(
        pool=pool,
        sealer=sealer,
        settings=local_settings,
        brain=SimpleNamespace(now_fn=lambda: now_dt),
    )

    # ① 进程内默认模式
    async with pool.acquire() as conn:
        inproc_np = await music_runtime_adapter.now_playing(conn, settings=local_settings)
        assert inproc_np is not None and inproc_np["id"] == "song-pr3-1" and inproc_np["playing"] is True

        inproc_ctx = await music_runtime_adapter.build_music_context(
            conn, sealer, owner="owner", song=song_obj, tz=tz, exact_version=True, settings=local_settings,
        )
        assert "星座になれたら" in inproc_ctx["rendered"]
        assert len(inproc_ctx["notes"]) == 1 and inproc_ctx["notes"][0]["quote"] == "副歌贝斯进来的瞬间特别亮"

        inproc_focus = await music_runtime_adapter.song_focus_line(conn, focus_obj, settings=local_settings)
        assert "song_id=song-pr3-1" in inproc_focus and "带时间轴" in inproc_focus

        inproc_sess = await music_runtime_adapter.verify_music_session(
            conn, sid_uuid, "owner:dev", max_age_seconds=15, settings=local_settings,
        )
        assert inproc_sess == {"session": sid_uuid, "revision": 7}
        with pytest.raises(ValueError, match="音乐会话无效"):
            await music_runtime_adapter.verify_music_session(conn, "bad-sid", "owner:dev", settings=local_settings)

    inproc_recent = await nijika_mcp.nijika_music_op(local_st, nijika, op="recent", limit=5)
    assert inproc_recent["ok"] is True and len(inproc_recent["plays"]) == 1
    assert inproc_recent["plays"][0]["title"] == "星座になれたら"

    async with pool.acquire() as conn:
        inproc_routine = await music_runtime_adapter.run_music_routine_ingest(
            conn, local_st, {"op": "music_ingest", "q": "忘れないで", "source": "netease"},
            owner="owner", day=today_d, settings=local_settings,
        )
    assert inproc_routine["ok"] is True and inproc_routine["op"] == "music_ingest"
    assert inproc_routine["ref"] == "netease:pr3-99"

    # ② create_music_app() 独立 ASGI HTTP 模式
    tok = "e2e-music-internal-token"
    svc_settings = local_settings.model_copy(update={"music_internal_token": tok})
    standalone_app = music_app.create_music_app(svc_settings, pool=pool, sealer=sealer)
    asgi_transport = httpx.ASGITransport(app=standalone_app)

    async with httpx.AsyncClient(transport=asgi_transport, base_url="http://music.internal") as cli:
        hr = await cli.get("/health")
        assert hr.status_code == 200 and hr.json()["ok"] is True and hr.json()["service"] == "hakoniwa-music"

    remote_settings = local_settings.model_copy(
        update={"music_internal_url": "http://music.internal", "music_internal_token": tok}
    )
    remote_st = SimpleNamespace(
        pool=pool,
        sealer=sealer,
        settings=remote_settings,
        brain=SimpleNamespace(now_fn=lambda: now_dt),
        music_internal_transport=asgi_transport,
    )

    async with pool.acquire() as conn:
        http_np = await music_runtime_adapter.now_playing(
            conn, settings=remote_settings, transport=asgi_transport,
        )
        assert http_np == inproc_np

        http_ctx = await music_runtime_adapter.build_music_context(
            conn, sealer, owner="owner", song=song_obj, tz=tz, exact_version=True,
            settings=remote_settings, transport=asgi_transport,
        )
        assert http_ctx["rendered"] == inproc_ctx["rendered"]
        assert http_ctx["notes"] == inproc_ctx["notes"]

        http_focus = await music_runtime_adapter.song_focus_line(
            conn, focus_obj, settings=remote_settings, transport=asgi_transport,
        )
        assert http_focus == inproc_focus

        http_sess = await music_runtime_adapter.verify_music_session(
            conn, sid_uuid, "owner:dev", max_age_seconds=30,
            settings=remote_settings, transport=asgi_transport,
        )
        assert http_sess == inproc_sess

    http_recent = await music_runtime_adapter.call_music_mcp_op(remote_st, nijika, op="recent", limit=5)
    assert http_recent["ok"] is True and http_recent["plays"][0]["title"] == "星座になれたら"

    http_ctrl = await music_runtime_adapter.call_music_mcp_op(remote_st, nijika, op="control", action="pause")
    assert http_ctrl["ok"] is True and http_ctrl["queued"] is True

    # 独立 HTTP 跑 routine-ingest（换个新曲关键词避免命同 ref 重复）
    async with pool.acquire() as conn:
        http_routine = await music_runtime_adapter.run_music_routine_ingest(
            conn, remote_st, {"op": "music_ingest", "q": "青春コンプレックス", "source": "qq"},
            owner="owner", day=today_d,
        )
    assert http_routine["ok"] is True and http_routine["op"] == "music_ingest"
    assert http_routine["ref"] == "qq:pr3-99"

    # ③ 远端不可达平滑降级 vs MCP 明确抛 MusicAdapterError
    def _down_handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("connection refused", request=request)

    down_transport = httpx.MockTransport(_down_handler)
    async with pool.acquire() as conn:
        assert await music_runtime_adapter.now_playing(
            conn, settings=remote_settings, transport=down_transport,
        ) is None
        assert await music_runtime_adapter.build_music_context(
            conn, sealer, owner="owner", song=song_obj, tz=tz,
            settings=remote_settings, transport=down_transport,
        ) == {"rendered": "", "notes": []}
        assert await music_runtime_adapter.song_focus_line(
            conn, focus_obj, settings=remote_settings, transport=down_transport,
        ) == ""
        assert await music_runtime_adapter.verify_music_session(
            conn, sid_uuid, "owner:dev", settings=remote_settings, transport=down_transport,
        ) is None
        with pytest.raises(ValueError, match="音乐会话无效"):
            await music_runtime_adapter.verify_music_session(
                conn, "not-a-uuid", "owner:dev", settings=remote_settings, transport=down_transport,
            )
        deg_routine = await music_runtime_adapter.run_music_routine_ingest(
            conn, remote_st, {"op": "music_ingest", "q": "测试", "source": "netease"},
            owner="owner", day=today_d, transport=down_transport,
        )
        assert deg_routine["ok"] is False and deg_routine["unavailable"] is True

    with pytest.raises(music_runtime_adapter.MusicAdapterError) as mcp_exc:
        await music_runtime_adapter.call_music_mcp_op(remote_st, nijika, op="recent", transport=down_transport)
    assert mcp_exc.value.code == "music_unreachable" and mcp_exc.value.status_code == 503
