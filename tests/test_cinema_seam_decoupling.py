"""Step 5.2 PR 1 永久 AST 守门与解耦行为测试（Cinema 拆仓前置防回潮）。

锁死以下接缝边界：
1. 核心模块 context_builder.py、cellar.py、data_sources.py、sense_distill.py 绝不再直接 import cinema*；
2. cellar.py 与 data_sources.py 绝不再包含 cinema_watches / cinema_subscriptions / cinema_media_jobs / cinema_continue_hidden 裸 SQL；
3. 全部 cinema*.py 绝不再横向 import music*，且绝不包含对 music_brought 等 music_* 表的裸 SQL；
4. 注册态与卸载降级态下，cellar / data_sources / sense_distill / cinema_ops 均行为正确且零跨界 SQL。
"""

from __future__ import annotations

import ast
from datetime import date, datetime, timezone
from pathlib import Path
import re
from types import SimpleNamespace
from typing import Any

import httpx
import pytest

ROOT = Path(__file__).resolve().parents[1]
PKG = ROOT / "hakoniwa"

_CINEMA_IMPORT_PREFIXES = ("cinema",)
_FORBIDDEN_CINEMA_SQL_TOKENS = (
    "cinema_watches",
    "cinema_subscriptions",
    "cinema_media_jobs",
    "cinema_continue_hidden",
)
_FORBIDDEN_MUSIC_SQL_TOKENS = (
    "music_brought",
    "music_plays",
    "music_sessions",
    "music_moment",
    "music_rec_picks",
    "music_song_art",
    "music_song_notes",
)
_SQL_RX = re.compile(r"\b(?:SELECT|FROM|INSERT|UPDATE|DELETE|JOIN|TO_REGCLASS)\b", re.I)


def _imported_internal_modules(py_path: Path) -> set[str]:
    tree = ast.parse(py_path.read_text(encoding="utf-8"), filename=str(py_path))
    found: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                name = alias.name
                if name.startswith("hakoniwa."):
                    found.add(name.removeprefix("hakoniwa.").split(".")[0])
                else:
                    found.add(name.split(".")[0])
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
    src = py_path.read_text(encoding="utf-8")
    tree = ast.parse(src, filename=str(py_path))
    return [
        node.value
        for node in ast.walk(tree)
        if isinstance(node, ast.Constant)
        and isinstance(node.value, str)
        and _SQL_RX.search(node.value)
        and any(tok in node.value for tok in tokens)
    ]


def test_core_modules_do_not_import_cinema():
    for rel in ("context_builder.py", "cellar.py", "data_sources.py", "sense_distill.py"):
        mods = _imported_internal_modules(PKG / rel)
        bad = sorted(
            m for m in mods
            if any(m == p or m.startswith(f"{p}_") for p in _CINEMA_IMPORT_PREFIXES)
        )
        assert not bad, f"hakoniwa/{rel} 不允许直接导入 Cinema 域模块：{bad}"


def test_cellar_and_data_sources_contain_no_raw_cinema_sql():
    from hakoniwa import data_sources

    cellar_src = (PKG / "cellar.py").read_text(encoding="utf-8")
    cellar_bad = sorted(tok for tok in _FORBIDDEN_CINEMA_SQL_TOKENS if tok in cellar_src)
    assert not cellar_bad, f"hakoniwa/cellar.py 不允许保留 Cinema 裸 SQL 或表名耦合：{cellar_bad}"

    ds_hits = _raw_sql_hits(PKG / "data_sources.py", _FORBIDDEN_CINEMA_SQL_TOKENS)
    assert not ds_hits, f"hakoniwa/data_sources.py 不允许保留 Cinema 裸 SQL：{ds_hits}"

    src_obj = data_sources.BY_KEY["cinema"]
    assert src_obj.latest_sql == "", "data_sources.cinema 不允许硬编码 latest_sql"
    assert src_obj.latest_fn is not None, "data_sources.cinema 必须经 latest_fn 提供器查询"


def test_cinema_modules_do_not_import_music_or_query_music_tables():
    targets = sorted(PKG.glob("cinema*.py"))
    assert targets, "未找到 Cinema 模块文件"
    for p in targets:
        mods = _imported_internal_modules(p)
        bad = sorted(m for m in mods if m == "music" or m.startswith("music_"))
        assert not bad, f"{p.relative_to(ROOT)} 不允许横向导入 Music 模块：{bad}"

        sql_hits = _raw_sql_hits(p, _FORBIDDEN_MUSIC_SQL_TOKENS)
        assert not sql_hits, f"{p.relative_to(ROOT)} 不允许包含对 Music 表的裸 SQL：{sql_hits}"


@pytest.mark.asyncio
async def test_cinema_providers_registration_and_graceful_degradation():
    from hakoniwa import cellar, cinema_ops, cinema_providers, data_sources, domain_registry, music_bring, sense_distill
    from hakoniwa.seal import Sealer

    ts_watch = datetime(2026, 12, 15, 20, 0, tzinfo=timezone.utc)
    ts_event = datetime(2026, 12, 16, 2, 0, tzinfo=timezone.utc)

    class _FakeConn:
        def __init__(self) -> None:
            self.queries: list[str] = []

        async def fetchrow(self, sql: str, *args: Any) -> dict[str, Any] | None:
            self.queries.append(sql)
            if "FROM cinema_subscriptions WHERE id = $1" in sql and args == (7,):
                return {
                    "id": 7,
                    "title": "葬送的芙莉莲",
                    "season": 2,
                    "status": "subscribing",
                    "message": "自动追更中",
                    "created_at": ts_watch,
                    "updated_at": ts_watch,
                }
            return None

        async def fetch(self, sql: str, *args: Any) -> list[dict[str, Any]]:
            self.queries.append(sql)
            if "FROM cinema_subscriptions ORDER BY" in sql:
                return [{
                    "id": 7,
                    "title": "葬送的芙莉莲",
                    "season": 2,
                    "status": "subscribing",
                    "updated_at": ts_watch,
                }]
            if "FROM cinema_watches WHERE title <> ''" in sql:
                return [{
                    "title": "葬送的芙莉莲",
                    "episode_label": "S01E01",
                    "player": "browser",
                    "watched": 1400.0,
                    "finished": True,
                    "started_at": ts_watch,
                }]
            if "FROM cinema_media_jobs" in sql:
                return []
            if "FROM cinema_subscriptions" in sql:
                return []
            if "FROM music_brought" in sql:
                return [{
                    "id": 9,
                    "ref": "netease:99",
                    "title": "晴る",
                    "artist": "ヨルシカ",
                    "status": "submitted",
                    "message": "排队中",
                    "library_id": "",
                    "day": date(2026, 12, 16),
                    "updated_at": ts_event,
                }]
            return []

        async def fetchval(self, sql: str, *args: Any) -> Any:
            self.queries.append(sql)
            if "to_regclass('public.cinema_subscriptions')" in sql:
                return True
            if "FROM cinema_watches" in sql:
                return ts_watch
            if "FROM events WHERE source = 'cinema'" in sql:
                return ts_event
            return None

    conn = _FakeConn()
    sealer = Sealer("")
    cinema_providers.register_cinema_providers()
    music_bring.register_music_queue_provider()
    try:
        # 1. 注册态：cellar / data_sources / sense_distill / cinema_ops 均经 domain_registry 正常工作
        provider = domain_registry.get_cellar_provider_for_kind("cinema")
        assert provider is not None
        sheet = await provider.sheet_fn(conn, "7")
        assert sheet is not None and sheet["kind"] == "cinema_item" and "葬送的芙莉莲" in sheet["title"]
        hits = await provider.search_fn(conn, ["芙莉莲"], 10, cellar._matches_terms)
        assert len(hits) == 1 and hits[0]["id"] == "7" and hits[0]["kind"] == "cinema_item"

        assert await data_sources.BY_KEY["cinema"].latest_fn(conn) == ts_watch

        recall = await sense_distill._more_cinema(conn, sealer, "芙莉莲", on=None, nenrin=None)
        assert len(recall) == 1 and recall[0]["domain"] == "cinema" and "葬送的芙莉莲" in recall[0]["excerpt"]

        q_reg = await cinema_ops.download_queues(conn, "owner:dev", None, limit=8)
        assert len(q_reg["music_brought"]) == 1 and q_reg["music_brought"][0]["ref"] == "netease:99"

        # 2. 卸载/拆仓降级态：核心模块零 Cinema SQL，cinema_ops 零 Music SQL，全部平滑降级
        cinema_providers.unregister_cinema_providers()
        music_bring.unregister_music_queue_provider()
        conn.queries.clear()

        assert domain_registry.get_cellar_provider_for_kind("cinema") is None
        assert await data_sources.BY_KEY["cinema"].latest_fn(conn) == ts_event
        assert await sense_distill._more_cinema(conn, sealer, "芙莉莲", on=None, nenrin=None) == []
        assert all("cinema_watches" not in q and "cinema_subscriptions" not in q for q in conn.queries)

        conn.queries.clear()
        q_deg = await cinema_ops.download_queues(conn, "owner:dev", None, limit=8)
        assert q_deg["music_brought"] == []
        assert all("music_brought" not in q for q in conn.queries)
    finally:
        cinema_providers.register_cinema_providers()
        music_bring.register_music_queue_provider()


# ---------- Step 5.2 PR 2：历史轨切流 + space_sessions / confirm_cards 反转守门 ----------


def test_day_page_day_techo_and_cinema_projection_have_no_cinema_coupling():
    for rel in ("day_page.py", "day_techo.py"):
        p = PKG / rel
        mods = _imported_internal_modules(p)
        bad = sorted(
            m for m in mods
            if m != "cinema_projection"
            and (m == "cinema" or m.startswith("cinema_"))
        )
        assert not bad, f"hakoniwa/{rel} 不允许直接导入 Cinema 域模块：{bad}"
        assert "cinema_projection" in mods, f"hakoniwa/{rel} 必须经 cinema_projection 投影观影"
        sql_hits = _raw_sql_hits(p, _FORBIDDEN_CINEMA_SQL_TOKENS)
        assert not sql_hits, f"hakoniwa/{rel} 不允许包含 cinema_watches 等裸 SQL：{sql_hits}"

    cp_path = PKG / "cinema_projection.py"
    cp_mods = _imported_internal_modules(cp_path)
    bad_cp = sorted(m for m in cp_mods if m == "cinema" or m.startswith("cinema_"))
    assert not bad_cp, f"hakoniwa/cinema_projection.py 必须零 Cinema 域导入：{bad_cp}"
    assert not _raw_sql_hits(cp_path, _FORBIDDEN_CINEMA_SQL_TOKENS), "cinema_projection.py 不得直查 cinema_* 表"


def test_cinema_and_curator_have_no_space_sessions_or_confirm_cards_coupling():
    cin_path = PKG / "cinema.py"
    assert not _raw_sql_hits(cin_path, ("space_sessions",)), "hakoniwa/cinema.py 不允许保留对核心 space_sessions 表的跨表 SQL"

    cur_path = PKG / "cinema_curator.py"
    cur_mods = _imported_internal_modules(cur_path)
    bad_cur = sorted(m for m in cur_mods if m in ("card_actions", "confirm_cards"))
    assert not bad_cur, f"hakoniwa/cinema_curator.py 不允许直接导入核心拍板卡模块：{bad_cur}"
    assert not _raw_sql_hits(cur_path, ("butler_chat_items", "butler_items")), (
        "hakoniwa/cinema_curator.py 不允许包含对 butler_chat_items / butler_items 的裸 SQL"
    )

    bridge_path = PKG / "maintain_card_bridge.py"
    b_mods = _imported_internal_modules(bridge_path)
    bad_b = sorted(m for m in b_mods if m == "cinema" or m.startswith("cinema_"))
    assert not bad_b, f"hakoniwa/maintain_card_bridge.py 不允许反向导入 Cinema 模块：{bad_b}"
    assert not _raw_sql_hits(bridge_path, _FORBIDDEN_CINEMA_SQL_TOKENS), "maintain_card_bridge.py 不得包含 cinema_* SQL"


@pytest.mark.asyncio(loop_scope="session")
async def test_backfill_cinema_events_idempotent_and_reconciles_all_days(pool, clean, settings):
    """PR 2 观影历史回填幂等性 + reconcile_day_cinema 与 day_techo 细粒度口径全历史零差异。"""
    import importlib.util
    from datetime import timedelta

    from hakoniwa import cinema, cinema_projection, media_shadow_events
    from hakoniwa.seal import Sealer

    spec = importlib.util.spec_from_file_location("backfill_cinema_events", ROOT / "scripts" / "backfill_cinema_events.py")
    assert spec and spec.loader
    bf_mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(bf_mod)

    sealer = Sealer(settings.seal_key.get_secret_value())
    jst = timezone(timedelta(hours=9))
    d1_t1 = datetime(2026, 12, 10, 21, 0, tzinfo=jst)
    d1_t2 = datetime(2026, 12, 10, 22, 0, tzinfo=jst)
    d2_t1 = datetime(2026, 12, 11, 20, 30, tzinfo=jst)

    async with pool.acquire() as conn:
        # D1: 浏览器看满 15 分钟 + 看了 75 秒（60s<=w<120s：日页计入「看了 1 分钟」、手账不计入）+ 试播 20 秒（不计入）+ IINA 外播
        await conn.execute(
            """INSERT INTO cinema_watches(owner, watch_id, item_id, series_id, kind, title, episode_label, duration, watched, position, finished, player, started_at, updated_at)
               VALUES
                 ('owner', 'w-d1-1', 'ep1', 's1', 'Episode', '葬送的芙莉莲', 'S01E01', 1440, 900, 900, false, 'browser', $1, $1),
                 ('owner', 'w-d1-1m', 'ep1b', 's1', 'Episode', '电锯人剧场版', '', 5400, 75, 75, false, 'browser', $1, $1),
                 ('owner', 'w-d1-peek', 'ep2', 's1', 'Episode', '点开即关', 'S01E02', 1440, 20, 20, false, 'browser', $1, $1),
                 ('owner', 'w-d1-iina', 'mv1', '', 'Movie', '沙丘', '', 9300, 0, 0, false, 'iina', $2, $2),
                 ('owner', 'w-d2-fin', 'ep3', 's1', 'Episode', '葬送的芙莉莲', 'S01E03', 1440, 1440, 1440, true, 'browser', $3, $3)""",
            d1_t1, d1_t2, d2_t1,
        )
        # 模拟 w-d2-fin 已有旧版 300s 影子事件，回填应只补最终 1440s/finished=true 而不重复双计
        await media_shadow_events.emit_cinema_watch(
            conn,
            watch_id="w-d2-fin",
            item_id="ep3",
            series_id="s1",
            kind="Episode",
            title="葬送的芙莉莲",
            episode_label="S01E03",
            duration=1440,
            watched=300,
            position=300,
            finished=False,
            player="browser",
            started_at=d2_t1,
            updated_at=d2_t1,
            owner="owner",
            sealer=sealer,
            actor="cinema",
        )

        # Dry-run：零写库
        dry = await bf_mod.apply_cinema_backfill(conn, sealer, dry_run=True)
        assert dry["dry_run"] is True and dry["total_watches_in_db"] == 5
        assert dry["to_backfill"] == 5 and dry["inserted"] == 0 and dry["distinct_dates_count"] == 2

        # 实跑第一次
        run1 = await bf_mod.apply_cinema_backfill(conn, sealer, dry_run=False)
        assert run1["inserted"] == 5

        # 实跑第二次：100% 幂等，inserted=0
        run2 = await bf_mod.apply_cinema_backfill(conn, sealer, dry_run=False)
        assert run2["to_backfill"] == 0 and run2["inserted"] == 0 and run2["already_covered"] == 5

        # 全历史日期对账（日页 + 手账双口径）零差异
        vf = await bf_mod.verify_all_cinema_days(conn, sealer, tz_name="Asia/Tokyo")
        assert vf["all_matched"] is True and vf["total_days"] == 2 and vf["mismatched_days"] == 0

        # 验证投影与主表一致（含 75s 边界：日页计入「看了 1 分钟」，手账仅计 watched>=120）
        d1_lo = datetime(2026, 12, 10, tzinfo=jst)
        d1_hi = d1_lo + timedelta(days=1)
        d1_lines = await cinema_projection.day_watches_from_events(conn, sealer, d1_lo, d1_hi)
        assert d1_lines == await cinema.day_watches(conn, d1_lo, d1_hi)
        assert any("电锯人剧场版" in ln and "看了 1 分钟" in ln for ln in d1_lines)
        techo = await cinema_projection.day_techo_watches_from_events(conn, sealer, d1_lo, d1_hi)
        assert len(techo) == 1 and techo[0]["title"] == "葬送的芙莉莲" and techo[0]["episode_label"] == "S01E01"


@pytest.mark.asyncio(loop_scope="session")
async def test_cinema_watching_now_live_item_ids_injection_and_degradation(pool, clean):
    """watching_now() 零 space_sessions SQL：支持核心显式传入 live_item_ids，未注册探针时平滑降级为近2h看过。"""
    from hakoniwa import cinema, domain_registry, space_control

    now = datetime.now(timezone.utc)

    async def brief():
        return {"kind": "Episode", "title": "孤独摇滚", "episode_label": "S01E08", "series_id": "s1", "year": 2022, "duration": 1440.0}

    async with pool.acquire() as conn:
        await cinema.record_watch(conn, "owner", "w-live-inject-1", "ep-live-8", brief, watched=300, position=300)
        domain_registry.unregister_live_session_probe("cinema")
        try:
            # 未注册探针且不传 live_item_ids：不碰 space_sessions，降级为「近2h看过」
            assert await cinema.watching_now(conn, now) == "近2h看过：《孤独摇滚》S01E08（看了 5 分钟）"
            # 核心显式传入匹配 owner/item_id：识别为「正在看」
            assert await cinema.watching_now(conn, now, live_item_ids={"owner": {"ep-live-8"}}) == "正在看：《孤独摇滚》S01E08"
            assert await cinema.watching_now(conn, now, live_item_ids={"ep-live-8"}) == "正在看：《孤独摇滚》S01E08"
            # 不同 owner 不误判为正在看
            assert await cinema.watching_now(conn, now, live_item_ids={"other": {"ep-live-8"}}) == "近2h看过：《孤独摇滚》S01E08（看了 5 分钟）"
        finally:
            space_control.register_live_session_probes()


@pytest.mark.asyncio(loop_scope="session")
async def test_cinema_curator_maintain_card_bridge_degrades_cleanly_when_unregistered(pool, clean, settings):
    """未注册 maintain_card_bridge 时，cinema_curator 绝不写 butler_items，返回结构化提案载荷并优雅降级。"""
    from hakoniwa import cinema_curator, domain_registry, maintain_card_bridge
    from hakoniwa.seal import Sealer

    sealer = Sealer(settings.seal_key.get_secret_value())
    today_d = date(2026, 12, 16)
    async with pool.acquire() as conn:
        domain_registry.unregister_maintain_card_bridge()
        try:
            deg = await cinema_curator.propose_maintain_card(
                conn,
                sealer,
                today_d,
                mode="popular_on",
                title="开启全自动热榜订阅",
                why="测试未注册降级态",
                batch_id="deg-pop-1",
                popular={"enabled": "on"},
            )
            assert deg["ok"] is True and deg["requires_confirm"] is True
            assert deg["persisted"] is False and deg["confirm_item_id"] is None
            assert deg["card_proposal"]["raw_action"]["type"] == "cinema_maintain"
            assert await conn.fetchval("SELECT count(*) FROM butler_items") == 0
        finally:
            maintain_card_bridge.register_maintain_card_bridge()

        # 重新注册核心桥后正常创建拍板卡
        created = await cinema_curator.propose_maintain_card(
            conn,
            sealer,
            today_d,
            mode="popular_on",
            title="开启全自动热榜订阅",
            why="测试注册态落卡",
            batch_id="reg-pop-1",
            popular={"enabled": "on"},
        )
        assert created["ok"] is True and isinstance(created["confirm_item_id"], int)
        assert await conn.fetchval("SELECT count(*) FROM butler_items WHERE id = $1", created["confirm_item_id"]) == 1


# ---------- Step 5.2 PR 3：实时轨双模适配器 + 独立 cinema_app ASGI 守门与端到端测试 ----------


def test_core_realtime_modules_only_depend_on_cinema_runtime_adapter():
    """PR 3 永久 AST 守门：6 个核心实时模块零直接导入 cinema*，仅经 cinema_runtime_adapter 通信；cinema_mcp 零核心反向耦合。"""
    targets: dict[str, set[str]] = {
        "mcp_tools.py": {"cinema_runtime_adapter"},
        "nijika_mcp.py": {"cinema_runtime_adapter", "cinema_projection"},
        "nijika_bridge.py": {"cinema_runtime_adapter"},
        "card_actions.py": {"cinema_runtime_adapter"},
        "media_routines.py": {"cinema_runtime_adapter"},
        "brain/schedule.py": {"cinema_runtime_adapter"},
    }
    for rel, allowed in targets.items():
        mods = _imported_internal_modules(PKG / rel)
        bad = sorted(
            m for m in mods
            if m not in allowed
            and any(m == p or m.startswith(f"{p}_") for p in _CINEMA_IMPORT_PREFIXES)
        )
        assert not bad, f"hakoniwa/{rel} 不允许直接导入 Cinema 域模块，请改走 cinema_runtime_adapter：{bad}"
        assert "cinema_runtime_adapter" in mods, f"hakoniwa/{rel} 必须经 cinema_runtime_adapter 访问 Cinema 实时能力"

    cmcp_mods = _imported_internal_modules(PKG / "cinema_mcp.py")
    forbidden_core = {
        "nijika_mcp", "nijika_bridge", "routines", "media_routines",
        "card_actions", "confirm_cards", "maintain_card_bridge", "http_core", "server",
    }
    bad_core = sorted(m for m in cmcp_mods if m in forbidden_core or m == "music" or m.startswith("music_"))
    assert not bad_core, f"hakoniwa/cinema_mcp.py 不允许反向耦合核心编排/音乐模块：{bad_core}"


def test_mount_cinema_in_core_toggle_controls_core_api_cinema_routes():
    """mount_cinema_in_core=True（默认）保持现网零变化；False 时核心彻底不挂载 /api/cinema/*，由独立 cinema_app 承接。"""
    from hakoniwa import cinema, cinema_app, config, seal, server

    valid_key = seal.new_key()
    s_default = config.Settings(
        _env_file=None,
        database_url="postgresql://x:x@127.0.0.1:5432/x",
        seal_key=valid_key,
    )
    assert s_default.mount_cinema_in_core is True
    core_default = server.build_app(s_default)
    default_cinema_paths = {p for r in core_default.routes if (p := getattr(r, "path", "")).startswith("/api/cinema")}
    assert "/api/cinema" in default_cinema_paths and "/api/cinema/media/jobs" in default_cinema_paths

    s_detached = config.Settings(
        _env_file=None,
        database_url="postgresql://x:x@127.0.0.1:5432/x",
        seal_key=valid_key,
        mount_cinema_in_core=False,
    )
    core_detached = server.build_app(s_detached)
    detached_cinema_paths = sorted(
        p for r in core_detached.routes if (p := getattr(r, "path", "")).startswith("/api/cinema")
    )
    assert not detached_cinema_paths, f"mount_cinema_in_core=False 时核心不应挂载 /api/cinema/*：{detached_cinema_paths}"

    standalone = cinema_app.create_cinema_app(s_detached, internal_token="tok-cinema-check")
    standalone_paths = {getattr(r, "path", "") for r in standalone.routes}
    assert "/health" in standalone_paths
    for internal_path in (
        "/internal/cinema/watching-now",
        "/internal/cinema/mcp-op",
        "/internal/cinema/maintain",
        "/internal/cinema/routine",
        "/internal/cinema/discovery-tick",
    ):
        assert internal_path in standalone_paths
    expected_cinema_paths = {getattr(r, "path", "") for r in cinema.routes()}
    assert expected_cinema_paths.issubset(standalone_paths)
    assert len(cinema.routes()) >= 32


@pytest.mark.asyncio
async def test_cinema_app_internal_endpoints_reject_missing_wrong_or_unconfigured_token():
    """内部端点强制常量时间校验 X-Hakoniwa-Internal-Token：未配置/缺失/错误一律拒止（401/403），绝不裸奔。"""
    from hakoniwa import cinema_app, config

    internal_paths = (
        "/internal/cinema/watching-now",
        "/internal/cinema/mcp-op",
        "/internal/cinema/maintain",
        "/internal/cinema/routine",
        "/internal/cinema/discovery-tick",
    )

    s_no_tok = config.Settings(
        _env_file=None,
        database_url="postgresql://x:x@127.0.0.1:5432/x",
        cinema_internal_token="",
    )
    app_no_tok = cinema_app.create_cinema_app(s_no_tok)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app_no_tok), base_url="http://cinema.test") as cli:
        for path in internal_paths:
            r = await cli.post(path, json={"op": "catalog"})
            assert r.status_code == 403 and r.json()["error"] == "internal_token_not_configured"

    s_tok = config.Settings(
        _env_file=None,
        database_url="postgresql://x:x@127.0.0.1:5432/x",
        cinema_internal_token="secret-cinema-internal-token",
    )
    app_tok = cinema_app.create_cinema_app(s_tok)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app_tok), base_url="http://cinema.test") as cli:
        for path in internal_paths:
            r_missing = await cli.post(path, json={"op": "catalog"})
            assert r_missing.status_code == 401 and r_missing.json()["error"] == "internal_unauthorized"
            r_wrong = await cli.post(
                path,
                json={"op": "catalog"},
                headers={"X-Hakoniwa-Internal-Token": "wrong-token"},
            )
            assert r_wrong.status_code == 403 and r_wrong.json()["error"] == "internal_forbidden"


@pytest.mark.asyncio(loop_scope="session")
async def test_cinema_runtime_adapter_dual_mode_e2e_and_graceful_degradation(pool, clean, settings, tmp_path):
    """PR 3 双模端到端验收：
    ① 进程内默认模式与 ② create_cinema_app() 独立 ASGI HTTP 模式均支持 watching-now / mcp-op / maintain / routine / discovery-tick；
    ③ 独立服务下 popular_on 仅返回结构化 card_proposal，由核心侧经 maintain_card_bridge 加密落盘 butler_items；
    ④ 独立服务不可达时 watching-now / discovery-tick / routine 平滑降级，mcp-op / maintain 明确抛 CinemaAdapterError。
    """
    from pydantic import SecretStr

    from hakoniwa import auth, cinema, cinema_app, cinema_runtime_adapter, maintain_card_bridge
    from hakoniwa.seal import Sealer

    key_file = tmp_path / "emby.key"
    key_file.write_text("fake-emby-key\n", encoding="utf-8")

    local_settings = settings.model_copy(
        update={
            "emby_url": "http://127.0.0.1:8096",
            "emby_key_file": str(key_file),
            "emby_user": "say",
            "cinema_internal_url": "",
            "cinema_internal_token": "",
        }
    )
    sealer = Sealer(local_settings.seal_key.get_secret_value())
    now_dt = datetime.now(timezone.utc)
    today_d = now_dt.date()
    nijika = auth.Principal(kind="key", name="nijika", scopes=frozenset({"read", "write", "sealed", "nijika"}))

    def _emby_handler(req: httpx.Request) -> httpx.Response:
        p = req.url.path
        if p == "/emby/Users":
            return httpx.Response(200, json=[{"Id": "u1", "Name": "say"}])
        if p == "/emby/path/to/user/Views":
            return httpx.Response(200, json={"Items": [{"Id": "v1", "Name": "动漫番剧", "CollectionType": "tvshows"}]})
        if p == "/emby/path/to/user/Items":
            return httpx.Response(
                200,
                json={
                    "TotalRecordCount": 1,
                    "Items": [{
                        "Id": "s-frieren",
                        "Type": "Series",
                        "Name": "葬送的芙莉莲",
                        "ProductionYear": 2023,
                        "Genres": ["动画", "奇幻"],
                        "CommunityRating": 9.1,
                        "UserData": {"Played": False, "IsFavorite": True},
                    }],
                },
            )
        return httpx.Response(200, json={})

    class _FakeAlice:
        def __init__(self) -> None:
            self.popular_enabled = False
            self.calls: list[tuple[str, dict[str, Any]]] = []

        async def __call__(self, op: str, payload: dict[str, Any]) -> dict[str, Any]:
            self.calls.append((op, dict(payload)))
            if op == "popular_status":
                return {
                    "ok": True,
                    "enabled": self.popular_enabled,
                    "movie_enabled": self.popular_enabled,
                    "tv_enabled": False,
                    "anime_enabled": self.popular_enabled,
                    "added_today": [{"title": "葬送的芙莉莲", "type": "动漫"}],
                    "added_today_count": 1,
                    "today_jst": "2026-12-16",
                    "history": [],
                    "recent": [],
                }
            if op == "popular_set":
                en = str(payload.get("enabled") or "").lower() in ("on", "true", "1")
                self.popular_enabled = en
                return {
                    "ok": True,
                    "enabled": en,
                    "movie_enabled": en,
                    "tv_enabled": False,
                    "anime_enabled": en,
                    "added_today": [],
                    "added_today_count": 0,
                    "today_jst": "2026-12-16",
                }
            return {"ok": True}

    emby_tr = httpx.MockTransport(_emby_handler)
    fake_alice = _FakeAlice()
    local_st = SimpleNamespace(
        pool=pool,
        sealer=sealer,
        settings=local_settings,
        brain=SimpleNamespace(now_fn=lambda: now_dt),
        cinema_transport=emby_tr,
        cinema_media_transport=fake_alice,
    )

    assert cinema_runtime_adapter.scrub_cinema_text("magnet:?xt=urn:btih:123 沙丘2 提取码: ab12", fallback="片") == "沙丘2"

    async def _brief():
        return {"kind": "Episode", "title": "葬送的芙莉莲", "episode_label": "S01E01", "series_id": "s-frieren", "year": 2023, "duration": 1440.0}

    async with pool.acquire() as conn:
        await cinema.record_watch(conn, "owner", "w-pr3-e2e-1", "ep-pr3-1", _brief, watched=360, position=360)

    # ① 进程内默认模式
    async with pool.acquire() as conn:
        inproc_live = await cinema_runtime_adapter.watching_now(
            conn, now_dt, live_item_ids={"owner": {"ep-pr3-1"}}, settings=local_settings,
        )
        inproc_recent = await cinema_runtime_adapter.watching_now(
            conn, now_dt, live_item_ids={"owner": set()}, settings=local_settings,
        )
    assert inproc_live == "正在看：《葬送的芙莉莲》S01E01"
    assert inproc_recent == "近2h看过：《葬送的芙莉莲》S01E01（看了 6 分钟）"

    inproc_cat = await cinema_runtime_adapter.call_cinema_mcp_op(local_st, nijika, op="catalog", settings=local_settings)
    assert inproc_cat["ok"] is True and inproc_cat["total"] == 1 and inproc_cat["items"][0]["name"] == "葬送的芙莉莲"

    # ② create_cinema_app() 独立 ASGI HTTP 模式（刻意不传核心 seal_key，证明 Cinema 独立服务零碰核心 butler_items）
    tok = "e2e-cinema-internal-token"
    cinema_svc_settings = local_settings.model_copy(
        update={"cinema_internal_token": tok, "seal_key": SecretStr("")}
    )
    standalone_app = cinema_app.create_cinema_app(
        cinema_svc_settings,
        pool=pool,
        cinema_transport=emby_tr,
        cinema_media_transport=fake_alice,
    )
    asgi_transport = httpx.ASGITransport(app=standalone_app)

    async with httpx.AsyncClient(transport=asgi_transport, base_url="http://cinema.internal") as cli:
        hr = await cli.get("/health")
        assert hr.status_code == 200 and hr.json()["ok"] is True and hr.json()["service"] == "hakoniwa-cinema"

        # 直接调独立服务 mcp-op(popular, enabled=on)：绝不直写核心 butler_items，只返回 deferred card_proposal
        raw_pop = await cli.post(
            "/internal/cinema/mcp-op",
            headers={"X-Hakoniwa-Internal-Token": tok},
            json={
                "principal": {"kind": "key", "name": "nijika", "scopes": ["read", "write", "sealed", "nijika"]},
                "op": "popular",
                "enabled": "on",
                "now": now_dt.isoformat(),
            },
        )
        assert raw_pop.status_code == 200
        raw_pop_body = raw_pop.json()
        assert raw_pop_body["ok"] is True and raw_pop_body["requires_confirm"] is True
        assert raw_pop_body["persisted"] is False and raw_pop_body["confirm_item_id"] is None
        assert raw_pop_body["card_proposal"]["raw_action"]["type"] == "cinema_maintain"

    async with pool.acquire() as conn:
        assert await conn.fetchval("SELECT count(*) FROM butler_items") == 0

    # 经 cinema_runtime_adapter 走 HTTP 独立模式全链路
    remote_core_settings = local_settings.model_copy(
        update={"cinema_internal_url": "http://cinema.internal", "cinema_internal_token": tok}
    )
    remote_st = SimpleNamespace(
        pool=pool,
        sealer=sealer,
        settings=remote_core_settings,
        brain=SimpleNamespace(now_fn=lambda: now_dt),
        cinema_internal_transport=asgi_transport,
    )

    async with pool.acquire() as conn:
        http_live = await cinema_runtime_adapter.watching_now(
            conn, now_dt, live_item_ids={"owner": {"ep-pr3-1"}},
            settings=remote_core_settings, transport=asgi_transport,
        )
        http_recent = await cinema_runtime_adapter.watching_now(
            conn, now_dt, live_item_ids={"owner": set()},
            settings=remote_core_settings, transport=asgi_transport,
        )
    assert http_live == inproc_live
    assert http_recent == inproc_recent

    http_cat = await cinema_runtime_adapter.call_cinema_mcp_op(remote_st, nijika, op="catalog")
    assert http_cat["ok"] is True and http_cat["items"][0]["name"] == "葬送的芙莉莲"

    # popular(enabled=on) 经适配器走 HTTP：核心侧接住 card_proposal 并通过 maintain_card_bridge 落盘 butler_items
    maintain_card_bridge.register_maintain_card_bridge()
    pop_card = await cinema_runtime_adapter.call_cinema_mcp_op(remote_st, nijika, op="popular", enabled="on")
    assert pop_card["ok"] is True and pop_card["requires_confirm"] is True
    assert isinstance(pop_card["confirm_item_id"], int) and pop_card["enabled"] is False
    async with pool.acquire() as conn:
        assert await conn.fetchval("SELECT count(*) FROM butler_items WHERE id = $1", pop_card["confirm_item_id"]) == 1

    # execute_cinema_maintain & undo_cinema_maintain 经 HTTP 端到端闭环
    async with pool.acquire() as conn:
        msg, undo_p, meta = await cinema_runtime_adapter.execute_cinema_maintain(
            conn,
            {"type": "cinema_maintain", "mode": "popular_on", "batch_id": "pop-e2e", "popular": {"enabled": "on"}},
            actor="owner",
            st=remote_st,
        )
        assert "MoviePilot" in msg and undo_p["type"] == "cinema_popular_off" and meta["popular"]["enabled"] is True
        assert fake_alice.popular_enabled is True

        undo_msg = await cinema_runtime_adapter.undo_cinema_maintain(conn, undo_p, st=remote_st)
        assert "撤回" in undo_msg and fake_alice.popular_enabled is False

        routine_res = await cinema_runtime_adapter.run_cinema_media_routine(
            conn, remote_st, {"op": "popular_report"}, owner="owner", day=today_d,
        )
        assert routine_res["ok"] is True and routine_res["op"] == "popular_report" and routine_res["added_today_count"] == 1

    tick_res = await cinema_runtime_adapter.trigger_cinema_discovery_tick(
        settings=remote_core_settings, transport=asgi_transport,
    )
    assert tick_res["ok"] is True and tick_res["dispatched"] is True

    # ④ 独立服务不可达时：watching-now / discovery-tick / routine 平滑降级；mcp-op / maintain 明确抛 CinemaAdapterError
    def _down_handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("connection refused", request=request)

    down_transport = httpx.MockTransport(_down_handler)
    async with pool.acquire() as conn:
        assert await cinema_runtime_adapter.watching_now(
            conn, now_dt, live_item_ids={"owner": {"ep-pr3-1"}},
            settings=remote_core_settings, transport=down_transport,
        ) == ""
        deg_routine = await cinema_runtime_adapter.run_cinema_media_routine(
            conn, remote_st, {"op": "popular_report"}, owner="owner", day=today_d,
            transport=down_transport,
        )
        assert deg_routine["ok"] is False and deg_routine["unavailable"] is True

    deg_tick = await cinema_runtime_adapter.trigger_cinema_discovery_tick(
        settings=remote_core_settings, transport=down_transport,
    )
    assert deg_tick["ok"] is False and deg_tick["dispatched"] is False

    with pytest.raises(cinema_runtime_adapter.CinemaAdapterError) as mcp_exc:
        await cinema_runtime_adapter.call_cinema_mcp_op(remote_st, nijika, op="catalog", transport=down_transport)
    assert mcp_exc.value.code == "cinema_unreachable" and mcp_exc.value.status_code == 503

    async with pool.acquire() as conn:
        with pytest.raises(cinema_runtime_adapter.CinemaAdapterError) as maint_exc:
            await cinema_runtime_adapter.execute_cinema_maintain(
                conn,
                {"type": "cinema_maintain", "mode": "popular_on", "batch_id": "pop-down", "popular": {"enabled": "on"}},
                actor="owner",
                st=remote_st,
                transport=down_transport,
            )
    assert maint_exc.value.code == "cinema_unreachable" and maint_exc.value.status_code == 503
