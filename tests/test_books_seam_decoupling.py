"""Step 5.1 PR 1 永久 AST 守门与解耦行为测试（Books 拆仓前置防回潮）。

锁死以下接缝边界：
1. 核心模块 attachments.py、plain_chat.py、cellar.py、data_sources.py 绝不再直接 import books* / book_media* / reading_*；
2. cellar.py 与 data_sources.py 绝不再包含 book_downloads / book_reading_* / cognitive_* 裸 SQL；
3. reading_tts_director.py 及全部 books*.py / book_*.py / reading_*.py 绝不再横向 import cinema*；
4. pdf_lock 真源在核心 hakoniwa.pdf_guard，book_media 保持向后兼容 re-export；
5. Books 提供器注册态与卸载降级态下 cellar / data_sources 均行为正确，且独立 Emby 客户端不泄漏 API key。
"""

from __future__ import annotations

import ast
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import pytest

ROOT = Path(__file__).resolve().parents[1]
PKG = ROOT / "hakoniwa"

_BOOKS_IMPORT_PREFIXES = ("books", "book_media", "reading_")
_FORBIDDEN_SQL_TOKENS = (
    "book_downloads",
    "book_reading_",
    "book_highlights",
    "book_bookmarks",
    "book_read_coverage",
    "cognitive_lexicon",
    "cognitive_grammar",
    "cognitive_concepts",
    "cognitive_observations",
)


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


def test_core_modules_do_not_import_books_or_book_media():
    for rel in ("attachments.py", "plain_chat.py", "cellar.py", "data_sources.py"):
        mods = _imported_internal_modules(PKG / rel)
        bad = sorted(m for m in mods if any(m == p or m.startswith(p) for p in _BOOKS_IMPORT_PREFIXES))
        assert not bad, f"hakoniwa/{rel} 不允许直接导入 Books 域模块：{bad}"


def test_cellar_and_data_sources_contain_no_raw_books_or_cognitive_sql():
    import re
    from hakoniwa import data_sources

    # 1) cellar.py 整文件不得出现任何 Books / Cognitive 表名或裸 SQL
    cellar_src = (PKG / "cellar.py").read_text(encoding="utf-8")
    cellar_bad = sorted(tok for tok in _FORBIDDEN_SQL_TOKENS if tok in cellar_src)
    assert not cellar_bad, f"hakoniwa/cellar.py 不允许保留 Books/Cognitive 裸 SQL 或表名耦合：{cellar_bad}"

    # 2) data_sources.py 不得包含任何查询 Books / Cognitive 表的裸 SQL，且三项 Books 数据源必须经 latest_fn 提供器查询
    ds_src = (PKG / "data_sources.py").read_text(encoding="utf-8")
    ds_tree = ast.parse(ds_src, filename="data_sources.py")
    sql_rx = re.compile(r"\b(?:SELECT|FROM|INSERT|UPDATE|DELETE|JOIN|TO_REGCLASS)\b", re.I)
    bad_sql_literals = [
        node.value
        for node in ast.walk(ds_tree)
        if isinstance(node, ast.Constant)
        and isinstance(node.value, str)
        and sql_rx.search(node.value)
        and any(tok in node.value for tok in _FORBIDDEN_SQL_TOKENS)
    ]
    assert not bad_sql_literals, f"hakoniwa/data_sources.py 不允许保留 Books/Cognitive 裸 SQL：{bad_sql_literals}"
    for key in ("books", "reading", "reading_cognition"):
        src_obj = data_sources.BY_KEY[key]
        assert src_obj.latest_sql == "", f"data_sources.{key} 不允许硬编码 latest_sql"
        assert src_obj.latest_fn is not None, f"data_sources.{key} 必须经 latest_fn 提供器查询"


def test_books_and_reading_modules_do_not_import_cinema():
    targets = sorted({
        *PKG.glob("books*.py"),
        *PKG.glob("book_*.py"),
        *PKG.glob("reading_*.py"),
    })
    assert targets, "未找到 Books/Reading 模块文件"
    for p in targets:
        mods = _imported_internal_modules(p)
        bad = sorted(m for m in mods if m == "cinema" or m.startswith("cinema_"))
        assert not bad, f"{p.relative_to(ROOT)} 不允许横向导入 cinema 模块：{bad}"


def test_pdf_lock_comes_from_core_pdf_guard_with_book_media_reexport():
    from hakoniwa import attachments, book_media, pdf_guard, plain_chat

    assert attachments.pdf_lock is pdf_guard.pdf_lock
    assert plain_chat.pdf_lock is pdf_guard.pdf_lock
    assert book_media.pdf_lock is pdf_guard.pdf_lock


@pytest.mark.asyncio
async def test_emby_audio_client_resolves_series_and_never_leaks_key(tmp_path):
    from hakoniwa import reading_tts_director

    key_file = tmp_path / "emby.key"
    key_file.write_text("secret-emby-token\n", encoding="utf-8")
    cfg = reading_tts_director._load_emby_conf(SimpleNamespace(
        emby_url="http://127.0.0.1:8096/",
        emby_key_file=str(key_file),
        emby_user="demo_user",
        emby_public_hosts="emby.example.test",
    ))
    assert cfg.ready and cfg.url == "http://127.0.0.1:8096" and cfg.key == "secret-emby-token"

    seen_headers: list[tuple[str, str | None]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen_headers.append((str(request.url), request.headers.get("x-emby-token")))
        path = request.url.path
        if path == "/emby/Users":
            return httpx.Response(200, json=[{"Id": "u1", "Name": "demo_user"}])
        if path == "/emby/path/to/user/Items":
            return httpx.Response(200, json={"Items": [{"Id": "s10", "Name": "安達としまむら"}]})
        if path == "/emby/Shows/s10/Seasons":
            return httpx.Response(200, json={"Items": [{"Id": "sea1", "Name": "Season 1", "IndexNumber": 1}]})
        if path == "/emby/Shows/s10/Episodes":
            return httpx.Response(200, json={"Items": [{"Id": "ep1", "Name": "E01"}]})
        if path == "/emby/path/to/user/Items/ep1":
            return httpx.Response(200, json={"MediaSources": [{"Id": "ms99", "Container": "mkv"}]})
        if path == "/emby/videos/ep1/stream.mkv":
            return httpx.Response(302, headers={"Location": "https://cdn.115.example/video.mkv?sig=ok"})
        return httpx.Response(404)

    async with reading_tts_director._EmbyAudioClient(cfg, transport=httpx.MockTransport(handler)) as emby:
        cat = await emby.catalog(q="安達としまむら", size=5)
        assert cat["items"] == [{"id": "s10", "name": "安達としまむら"}]
        detail = await emby.item("s10")
        assert detail["seasons"] == [{"id": "sea1", "name": "Season 1", "index": 1}]
        eps = await emby.episodes("s10", "sea1")
        assert eps == [{"id": "ep1", "name": "E01"}]
        pinfo = await emby.play_info("ep1")
        assert pinfo == {"source": "ms99", "container": "mkv"}
        resolved = await emby.resolve("ep1", "ms99", "mkv", "HakoniwaVoiceExtract/1.0")
        assert resolved == "https://cdn.115.example/video.mkv?sig=ok"

    assert all(
        tok == "secret-emby-token"
        for url, tok in seen_headers
        if url.startswith("http://127.0.0.1:8096/")
    )


@pytest.mark.asyncio
async def test_books_providers_registration_and_graceful_degradation():
    from hakoniwa import books_providers, cellar, data_sources, domain_registry

    ts_book = datetime(2026, 12, 16, 1, 0, tzinfo=timezone.utc)
    ts_event = datetime(2026, 12, 16, 2, 0, tzinfo=timezone.utc)

    class _FakeConn:
        def __init__(self) -> None:
            self.queries: list[str] = []

        async def fetchrow(self, sql: str, *args: Any) -> dict[str, Any] | None:
            self.queries.append(sql)
            if "FROM book_downloads WHERE id = $1" in sql and args == (42,):
                return {
                    "id": 42,
                    "title": "安達としまむら",
                    "authors": "入間人間",
                    "extension": "epub",
                    "weread_status": "none",
                    "weread_error": "",
                    "created_at": ts_book,
                    "updated_at": ts_book,
                }
            return None

        async def fetch(self, sql: str, *args: Any) -> list[dict[str, Any]]:
            self.queries.append(sql)
            if "FROM book_downloads ORDER BY" in sql:
                return [{
                    "id": 42,
                    "title": "安達としまむら",
                    "authors": "入間人間",
                    "extension": "epub",
                    "weread_status": "none",
                    "updated_at": ts_book,
                }]
            return []

        async def fetchval(self, sql: str, *args: Any) -> Any:
            self.queries.append(sql)
            if "to_regclass('public.book_downloads')" in sql:
                return True
            if "FROM book_downloads" in sql:
                return ts_book
            if "FROM book_reading_state" in sql:
                return ts_book
            if "FROM cognitive_lexicon_items" in sql:
                return ts_book
            if "FROM events WHERE source = 'books'" in sql:
                return ts_event
            return None

    conn = _FakeConn()
    books_providers.register_books_providers()
    try:
        # 1. 注册态：cellar 与 data_sources 走 Books 提供器，保持 100% 兼容结构
        provider = domain_registry.get_cellar_provider_for_kind("book")
        assert provider is not None
        sheet = await provider.sheet_fn(conn, "42")
        assert sheet is not None and sheet["kind"] == "book" and sheet["title"] == "安達としまむら"
        hits = await provider.search_fn(conn, ["安達"], 10, cellar._matches_terms)
        assert len(hits) == 1 and hits[0]["id"] == "42"
        assert await data_sources.BY_KEY["books"].latest_fn(conn) == ts_book
        assert await data_sources.BY_KEY["reading"].latest_fn(conn) == ts_book
        assert await data_sources.BY_KEY["reading_cognition"].latest_fn(conn) == ts_book

        # 2. 拆仓/卸载降级态：无任何 book_* SQL 执行，cellar 返回 None，data_sources 降级查 events / None
        books_providers.unregister_books_providers()
        conn.queries.clear()
        assert domain_registry.get_cellar_provider_for_kind("book") is None
        assert await data_sources.BY_KEY["books"].latest_fn(conn) == ts_event
        assert await data_sources.BY_KEY["reading"].latest_fn(conn) == ts_event
        assert await data_sources.BY_KEY["reading_cognition"].latest_fn(conn) is None
        assert all("book_downloads" not in q and "book_reading_" not in q and "cognitive_" not in q for q in conn.queries)
    finally:
        books_providers.register_books_providers()


def test_day_page_and_reading_projection_do_not_import_books_or_reading_partner():
    dp_mods = _imported_internal_modules(PKG / "day_page.py")
    bad_dp = sorted(
        m for m in dp_mods
        if m == "books" or m.startswith("books_") or m.startswith("book_") or m == "reading_partner"
    )
    assert not bad_dp, f"hakoniwa/day_page.py 不允许导入 Books 或 reading_partner：{bad_dp}"
    assert "reading_projection" in dp_mods

    rp_mods = _imported_internal_modules(PKG / "reading_projection.py")
    bad_rp = sorted(
        m for m in rp_mods
        if any(m == p or m.startswith(p) for p in _BOOKS_IMPORT_PREFIXES)
    )
    assert not bad_rp, f"hakoniwa/reading_projection.py 必须零 Books 域导入：{bad_rp}"


def test_books_and_reading_modules_contain_no_raw_excerpts_sql():
    import re

    targets = sorted({
        *PKG.glob("books*.py"),
        *PKG.glob("book_*.py"),
        *PKG.glob("reading_*.py"),
    })
    assert targets, "未找到 Books/Reading 模块文件"
    excerpts_sql_rx = re.compile(r"\b(?:FROM|INTO|UPDATE|JOIN)\s+excerpts\b", re.I)
    for p in targets:
        src = p.read_text(encoding="utf-8")
        tree = ast.parse(src, filename=str(p))
        hits = [
            node.value
            for node in ast.walk(tree)
            if isinstance(node, ast.Constant)
            and isinstance(node.value, str)
            and excerpts_sql_rx.search(node.value)
        ]
        assert not hits, f"{p.relative_to(ROOT)} 不允许包含对核心 excerpts 表的裸 SQL：{hits}"

    eb_mods = _imported_internal_modules(PKG / "excerpts_bridge.py")
    bad_eb = sorted(
        m for m in eb_mods
        if any(m == p or m.startswith(p) for p in _BOOKS_IMPORT_PREFIXES)
    )
    assert not bad_eb, f"hakoniwa/excerpts_bridge.py 不允许反向导入 Books 模块：{bad_eb}"
    eb_src = (PKG / "excerpts_bridge.py").read_text(encoding="utf-8")
    assert all(tok not in eb_src for tok in _FORBIDDEN_SQL_TOKENS), "excerpts_bridge.py 不得包含 book_* SQL"


@pytest.mark.asyncio(loop_scope="session")
async def test_backfill_books_events_idempotent_and_reconciles_cross_day_highlights(pool, clean, settings):
    """PR 2 历史回填幂等性 + 跨日划线更新/删除两段有界投影 + reconcile_day_reading 全日零差异。"""
    import importlib.util
    from datetime import timedelta

    from hakoniwa import books, books_events, reading_projection
    from hakoniwa.seal import Sealer

    spec = importlib.util.spec_from_file_location("backfill_books_events", ROOT / "scripts" / "backfill_books_events.py")
    assert spec and spec.loader
    bf_mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(bf_mod)

    sealer = Sealer(settings.seal_key.get_secret_value())
    jst = timezone(timedelta(hours=9))
    d1_start = datetime(2026, 12, 10, 21, 0, tzinfo=jst)
    d1_end = datetime(2026, 12, 10, 21, 35, tzinfo=jst)
    d2_start = datetime(2026, 12, 11, 9, 0, tzinfo=jst)
    d2_end = datetime(2026, 12, 11, 9, 20, tzinfo=jst)

    async with pool.acquire() as conn:
        bid = await conn.fetchval(
            "INSERT INTO book_downloads(title, authors, extension, file_name, file_path, file_size, actor) "
            "VALUES('金閣寺', '三島由紀夫', 'epub', 'kinkaku.epub', '/tmp/kinkaku.epub', 100, 'owner') RETURNING id"
        )
        # 1) 历史会话 s1（完全无影子事件）与 s2（已有部分实时影子事件 300s / 总 1200s，验证不双倍计时）
        await conn.fetchval(
            "INSERT INTO book_reading_sessions(book_id, started_at, ended_at, duration_seconds, end_fraction, chapter_title, client) "
            "VALUES($1, $2, $3, 2100, 0.25, '第一章', 'ios') RETURNING id",
            bid, d1_start, d1_end,
        )
        s2 = await conn.fetchval(
            "INSERT INTO book_reading_sessions(book_id, started_at, ended_at, duration_seconds, end_fraction, chapter_title, client) "
            "VALUES($1, $2, $3, 1200, 0.40, '第二章', 'web') RETURNING id",
            bid, d2_start, d2_end,
        )
        await books_events.emit_reading_session(
            conn, book_id=bid, title="金閣寺", authors="三島由紀夫",
            session_id=s2, started_at=d2_start, ended_at=d2_start + timedelta(minutes=5),
            delta_seconds=300, end_fraction=0.30, chapter_title="第二章", client="web", sealer=sealer,
        )
        # 2) 两条历史划线 h1、h2（创建于 D1）
        h1 = await conn.fetchval(
            "INSERT INTO book_highlights(book_id, cfi, quote, note, chapter_title, color, created_at, updated_at) "
            "VALUES($1, 'cfi-1', '美は永遠', '初记笔记', '第一章', 'amber', $2, $2) RETURNING id",
            bid, d1_start + timedelta(minutes=10),
        )
        h2 = await conn.fetchval(
            "INSERT INTO book_highlights(book_id, cfi, quote, note, chapter_title, color, created_at, updated_at) "
            "VALUES($1, 'cfi-2', '待删句子', '', '第一章', 'amber', $2, $2) RETURNING id",
            bid, d1_start + timedelta(minutes=15),
        )

        # Dry-run：零写库，准确报告待回填数量
        dry = await bf_mod.apply_books_backfill(conn, sealer, dry_run=True)
        assert dry["dry_run"] is True
        assert dry["sessions_to_backfill"] == 2 and dry["inserted_sessions"] == 0
        assert dry["highlights_to_backfill"] == 2 and dry["inserted_highlights"] == 0
        assert dry["distinct_dates_count"] == 2

        # 实跑第一次：回填 2 条 session（s1=2100s, s2 差额=900s）+ 2 条 highlight
        run1 = await bf_mod.apply_books_backfill(conn, sealer, dry_run=False)
        assert run1["inserted_sessions"] == 2 and run1["inserted_highlights"] == 2

        # 实跑第二次：100% 幂等，零重复插入
        run2 = await bf_mod.apply_books_backfill(conn, sealer, dry_run=False)
        assert run2["sessions_to_backfill"] == 0 and run2["inserted_sessions"] == 0
        assert run2["highlights_to_backfill"] == 0 and run2["inserted_highlights"] == 0

        # 全历史日期对账：100% 零差异
        vf = await bf_mod.verify_all_reading_days(conn, sealer, tz_name="Asia/Tokyo")
        assert vf["all_matched"] is True and vf["total_days"] == 2 and vf["mismatched_days"] == 0

        # 验证跨日（5 天后）更新 h1、删除 h2：两段有界高亮投影仍与主表 books.day_reading 100% 一致
        later = d1_start + timedelta(days=5)
        await conn.execute("UPDATE book_highlights SET note='跨日修订笔记', updated_at=$2 WHERE id=$1", h1, later)
        await books_events.emit_reading_highlight(
            conn, highlight_id=h1, book_id=bid, title="金閣寺", authors="三島由紀夫",
            quote="美は永遠", note="跨日修订笔记", chapter_title="第一章", cfi="cfi-1", color="amber",
            action="update", created_at=d1_start + timedelta(minutes=10), updated_at=later, sealer=sealer,
        )
        await conn.execute("DELETE FROM book_highlights WHERE id=$1", h2)
        await books_events.emit_reading_highlight(
            conn, highlight_id=h2, book_id=bid, title="金閣寺", authors="三島由紀夫",
            quote="待删句子", note="", chapter_title="第一章", cfi="cfi-2", color="amber",
            action="delete", created_at=d1_start + timedelta(minutes=15), updated_at=later, sealer=sealer,
        )
        d1_lo = datetime(2026, 12, 10, tzinfo=jst)
        d1_hi = d1_lo + timedelta(days=1)
        projected = await reading_projection.day_reading_from_events(conn, sealer, d1_lo, d1_hi)
        primary = await books.day_reading(conn, d1_lo, d1_hi)
        assert projected == primary
        assert len(projected["highlights"]) == 1 and projected["highlights"][0]["note"] == "跨日修订笔记"


@pytest.mark.asyncio(loop_scope="session")
async def test_reading_partner_excerpts_bridge_degrades_cleanly_when_unregistered(pool, clean, settings):
    """未注册 excerpts_bridge 时，Books 侧绝不碰 excerpts 表，返回结构化载荷并优雅降级。"""
    from hakoniwa import domain_registry, excerpts_bridge, reading_partner
    from hakoniwa.seal import Sealer

    sealer = Sealer(settings.seal_key.get_secret_value())
    async with pool.acquire() as conn:
        bid = await conn.fetchval(
            "INSERT INTO book_downloads(title, authors, extension, file_name, file_path, file_size, actor) "
            "VALUES('雪国', '川端康成', 'epub', 'yukiguni.epub', '/tmp/yukiguni.epub', 100, 'owner') RETURNING id"
        )
        domain_registry.unregister_excerpts_bridge()
        try:
            out = await reading_partner.save_reading_thought(
                conn, sealer, book_id=bid, quote="国境の長いトンネルを抜けると雪国であった",
                comment="开篇即确立审美距离", epistemic_role="user_view", actor="owner",
            )
            assert out["ok"] is True and out["persisted"] is False and out["excerpt_id"] is None
            assert out["thought_payload"]["origin"] == f"books:{bid}"
            assert await conn.fetchval("SELECT count(*) FROM excerpts WHERE origin = $1", f"books:{bid}") == 0
        finally:
            excerpts_bridge.register_excerpts_bridge()

        # 重新注册后，经核心 excerpts_bridge 正常落库
        saved = await reading_partner.save_reading_thought(
            conn, sealer, book_id=bid, quote="国境の長いトンネルを抜けると雪国であった",
            comment="开篇即确立审美距离", epistemic_role="user_view", actor="owner",
        )
        assert saved["ok"] is True and isinstance(saved["excerpt_id"], int)
        assert await conn.fetchval("SELECT count(*) FROM excerpts WHERE id = $1", saved["excerpt_id"]) == 1


# ---------- Step 5.1 PR 3：实时轨能力适配器与独立 ASGI 启动入口守门 ----------


def test_context_builder_and_mcp_tools_only_depend_on_books_runtime_adapter():
    """PR 3 永久 AST 守门：context_builder.py 与 mcp_tools.py 零直接导入 books* / book_media* / reading_*，仅经 books_runtime_adapter 通信。"""
    for rel in ("context_builder.py", "mcp_tools.py"):
        mods = _imported_internal_modules(PKG / rel)
        bad = sorted(
            m for m in mods
            if m != "books_runtime_adapter"
            and any(m == p or m.startswith(p) for p in _BOOKS_IMPORT_PREFIXES)
        )
        assert not bad, f"hakoniwa/{rel} 不允许直接导入 Books 域模块，请改走 books_runtime_adapter：{bad}"
        assert "books_runtime_adapter" in mods, f"hakoniwa/{rel} 必须经 books_runtime_adapter 访问 Books 实时能力"


def test_mount_books_in_core_toggle_controls_core_api_books_routes():
    """mount_books_in_core=True（默认）保持现网零变化；False 时核心彻底不挂载 /api/books/*，由独立 books_app 承接。"""
    from hakoniwa import books_app, config, seal, server

    valid_key = seal.new_key()
    s_default = config.Settings(
        _env_file=None,
        database_url="postgresql://x:x@127.0.0.1:5432/x",
        seal_key=valid_key,
    )
    assert s_default.mount_books_in_core is True
    core_default = server.build_app(s_default)
    default_paths = {getattr(r, "path", "") for r in core_default.routes}
    assert "/api/books/status" in default_paths and "/api/books/library" in default_paths

    s_detached = config.Settings(
        _env_file=None,
        database_url="postgresql://x:x@127.0.0.1:5432/x",
        seal_key=valid_key,
        mount_books_in_core=False,
    )
    core_detached = server.build_app(s_detached)
    detached_books_paths = sorted(
        p for r in core_detached.routes if (p := getattr(r, "path", "")).startswith("/api/books")
    )
    assert not detached_books_paths, f"mount_books_in_core=False 时核心不应挂载 /api/books/*：{detached_books_paths}"

    standalone = books_app.create_books_app(s_detached, internal_token="tok-check")
    standalone_paths = {getattr(r, "path", "") for r in standalone.routes}
    assert "/health" in standalone_paths
    assert "/internal/books/reading-pack" in standalone_paths
    assert "/internal/books/mcp-op" in standalone_paths
    assert "/api/books/status" in standalone_paths
    assert "/api/books/library" in standalone_paths


@pytest.mark.asyncio
async def test_books_app_internal_endpoints_reject_missing_wrong_or_unconfigured_token():
    """内部端点强制常量时间校验 X-Hakoniwa-Internal-Token：未配置/缺失/错误一律拒止（401/403），绝不裸奔。"""
    from hakoniwa import books_app, config

    # 1) 未配置 token 时必须拒绝（403）
    s_no_tok = config.Settings(
        _env_file=None,
        database_url="postgresql://x:x@127.0.0.1:5432/x",
        books_internal_token="",
    )
    app_no_tok = books_app.create_books_app(s_no_tok)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app_no_tok), base_url="http://books.test") as cli:
        for path in ("/internal/books/reading-pack", "/internal/books/mcp-op"):
            r = await cli.post(path, json={"op": "context"})
            assert r.status_code == 403 and r.json()["error"] == "internal_token_not_configured"

    # 2) 已配置 token：缺头 401、错令牌 403
    s_tok = config.Settings(
        _env_file=None,
        database_url="postgresql://x:x@127.0.0.1:5432/x",
        books_internal_token="secret-books-internal-token",
    )
    app_tok = books_app.create_books_app(s_tok)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app_tok), base_url="http://books.test") as cli:
        for path in ("/internal/books/reading-pack", "/internal/books/mcp-op"):
            r_missing = await cli.post(path, json={"op": "context"})
            assert r_missing.status_code == 401 and r_missing.json()["error"] == "internal_unauthorized"
            r_wrong = await cli.post(
                path,
                json={"op": "context"},
                headers={"X-Hakoniwa-Internal-Token": "wrong-token"},
            )
            assert r_wrong.status_code == 403 and r_wrong.json()["error"] == "internal_forbidden"


def _make_test_epub(path: Path, *, title: str, chapters: list[tuple[str, str]]) -> Path:
    import zipfile

    with zipfile.ZipFile(path, "w") as zf:
        zf.writestr("mimetype", "application/epub+zip")
        zf.writestr(
            "META-INF/container.xml",
            '<?xml version="1.0"?><container version="1.0" xmlns="urn:oasis:names:tc:opendocument:xmlns:container">'
            '<rootfiles><rootfile full-path="OEBPS/content.opf" media-type="application/oebps-package+xml"/></rootfiles></container>',
        )
        manifest = []
        spine = []
        for idx, (ch_title, body_text) in enumerate(chapters):
            fname = f"ch{idx}.xhtml"
            manifest.append(f'<item id="c{idx}" href="{fname}" media-type="application/xhtml+xml"/>')
            spine.append(f'<itemref idref="c{idx}"/>')
            zf.writestr(
                f"OEBPS/{fname}",
                f'<?xml version="1.0" encoding="utf-8"?><html xmlns="http://www.w3.org/1999/xhtml">'
                f'<head><title>{ch_title}</title></head><body><h1>{ch_title}</h1><p>{body_text}</p></body></html>',
            )
        zf.writestr(
            "OEBPS/content.opf",
            '<?xml version="1.0" encoding="utf-8"?><package xmlns="http://www.idpf.org/2007/opf" version="3.0">'
            f'<metadata xmlns:dc="http://purl.org/dc/elements/1.1/"><dc:title>{title}</dc:title><dc:language>zh</dc:language></metadata>'
            f'<manifest>{"".join(manifest)}</manifest><spine>{"".join(spine)}</spine></package>',
        )
    return path


@pytest.mark.asyncio(loop_scope="session")
async def test_books_runtime_adapter_dual_mode_e2e_spoiler_fence_and_excerpts_persistence(pool, clean, settings, tmp_path):
    """PR 3 双模端到端验收：
    ① 进程内默认模式（零网络开销）与 ② create_books_app() 独立 ASGI HTTP 模式均严守防剧透围栏；
    ③ 独立服务下 cognition/save_thought 由 Books 返回结构化载荷、由核心侧加密落盘 core excerpts；
    ④ 独立服务不可达时 reading-pack 平滑降级为空、mcp-op 明确抛出 BooksAdapterError。
    """
    import json

    from hakoniwa import auth, books, books_app, books_runtime_adapter, excerpts_bridge
    from hakoniwa.seal import Sealer

    local_settings = settings.model_copy(
        update={
            "books_dir": str(tmp_path / "books"),
            "books_internal_url": "",
            "books_internal_token": "",
        }
    )
    sealer = Sealer(local_settings.seal_key.get_secret_value())
    st = SimpleNamespace(pool=pool, settings=local_settings, sealer=sealer)
    nijika = auth.Principal(kind="key", name="nijika", scopes=frozenset({"read", "write", "sealed", "nijika"}))

    epub_a = _make_test_epub(
        tmp_path / "mystery.epub",
        title="孤岛推理集",
        chapters=[
            ("第一章 开端", "ALPHA_READ 雾气笼罩的码头上出现了第一封信。"),
            ("第二章 展开", "BETA_UNREAD 侦探在阁楼发现了暗门。"),
            ("第三章 真相", "GAMMA_SPOILER_SECRET 幕后黑手其实是老管家。"),
        ],
    )
    epub_b = _make_test_epub(
        tmp_path / "other.epub",
        title="另一部古典推理",
        chapters=[("序章", "跨书参照文本。")],
    )

    async with pool.acquire() as conn:
        with epub_a.open("rb") as fh:
            up_a = await books.import_upload(conn, fh, epub_a.name, actor="owner", settings=local_settings)
        bid_a = int(up_a["book"]["id"])
        with epub_b.open("rb") as fh:
            up_b = await books.import_upload(conn, fh, epub_b.name, actor="owner", settings=local_settings)
        bid_b = int(up_b["book"]["id"])

        # 只读完第 0 章（防剧透围栏硬屏蔽第 1、2 章）
        await books.save_reading(conn, bid_a, cfi="epubcfi(/6/2!/4/2/1:0)", fraction=0.1, chapter_index=0, session_seconds=40)
        await conn.execute(
            """INSERT INTO book_compilations (book_id, language, genre, spoiler_sensitive, chapter_count, status)
               VALUES ($1, 'zh', 'mystery', TRUE, 3, 'ready')""",
            bid_a,
        )
        for ch_idx, summary in (
            (0, "第一章概览：ALPHA_READ 码头信件引出谜团"),
            (1, "第二章概览：BETA_UNREAD 阁楼暗门线索"),
            (2, "第三章概览：GAMMA_SPOILER_SECRET 凶手是老管家"),
        ):
            await conn.execute(
                """INSERT INTO book_chapter_artifacts (book_id, chapter_index, chapter_title, digest_json)
                   VALUES ($1, $2, $3, $4)""",
                bid_a,
                ch_idx,
                f"第{ch_idx + 1}章",
                json.dumps({"summary": summary, "characters": [], "concepts": [{"concept_key": "古典推理"}]}, ensure_ascii=False),
            )
        # 在核心 excerpts 预埋一条来自 book_b 的跨书个人观点，验证跨书关联在 HTTP 独立模式下照常生效
        await excerpts_bridge.save_book_excerpt(
            conn,
            sealer,
            {
                "on_date": "2026-12-15",
                "quote": "古典推理讲求公平线索原则",
                "source_ref": "《另一部古典推理》",
                "comment_body": "我特别喜欢古典推理的线索对称感",
                "tags": "epistemic:user_view",
                "origin": f"books:{bid_b}",
                "actor": "owner",
                "epistemic_role": "user_view",
                "epistemic_label": "本人观点",
            },
        )

    scope = {"area": "books", "object": str(bid_a)}
    focus = {"id": str(bid_a), "chapter_index": 0, "chapter_title": "第一章 开端", "summary": "雾气笼罩的码头"}

    # ① 进程内默认模式
    async with pool.acquire() as conn:
        inproc_items = await books_runtime_adapter.build_reading_pack_items(
            conn, sealer, chat_scope=scope, focus_context=focus, user_text="古典推理的线索结构", settings=local_settings,
        )
    inproc_blob = "\n".join(it["excerpt"] for it in inproc_items)
    assert any(it["ref"] == f"reading:book:{bid_a}:ch:0" for it in inproc_items)
    assert "ALPHA_READ" in inproc_blob
    assert "GAMMA_SPOILER_SECRET" not in inproc_blob and "老管家" not in inproc_blob
    assert "线索对称感" in inproc_blob

    inproc_blocked = await books_runtime_adapter.call_books_mcp_op(
        st, nijika, op="passage", book_id=bid_a, chapter_index=2, settings=local_settings,
    )
    assert inproc_blocked["blocked_by_spoiler_fence"] is True
    inproc_ok = await books_runtime_adapter.call_books_mcp_op(
        st, nijika, op="passage", book_id=bid_a, chapter_index=0, query="ALPHA_READ", settings=local_settings,
    )
    assert inproc_ok["blocked_by_spoiler_fence"] is False and any("ALPHA_READ" in p["text"] for p in inproc_ok["passages"])

    with pytest.raises(books_runtime_adapter.BooksAdapterError):
        await books_runtime_adapter.call_books_mcp_op(
            st, nijika, op="cognition", book_id=bid_a, quote="测试", comment="非法标签", epistemic_role="invalid_role", settings=local_settings,
        )

    # ② create_books_app() 独立 ASGI HTTP 模式（刻意不给独立 Books 服务传核心 seal_key，证明它零碰核心 excerpts）
    from pydantic import SecretStr

    tok = "e2e-books-internal-token"
    books_svc_settings = local_settings.model_copy(
        update={"books_internal_token": tok, "seal_key": SecretStr("")}
    )
    standalone_app = books_app.create_books_app(books_svc_settings, pool=pool)
    asgi_transport = httpx.ASGITransport(app=standalone_app)

    async with httpx.AsyncClient(transport=asgi_transport, base_url="http://books.internal") as cli:
        hr = await cli.get("/health")
        assert hr.status_code == 200 and hr.json()["ok"] is True and hr.json()["service"] == "hakoniwa-books"

        # 直接调 Books 独立端点保存想法：绝不直写核心 excerpts，只返回 deferred thought_payload
        raw_cog = await cli.post(
            "/internal/books/mcp-op",
            headers={"X-Hakoniwa-Internal-Token": tok},
            json={
                "principal": {"kind": "key", "name": "nijika", "scopes": ["read", "write", "sealed", "nijika"]},
                "op": "cognition",
                "book_id": bid_a,
                "quote": "直调不写库测试",
                "comment": "Books 侧应仅返回载荷",
                "epistemic_role": "ai_explanation",
            },
        )
        assert raw_cog.status_code == 200
        raw_cog_body = raw_cog.json()
        assert raw_cog_body["ok"] is True and raw_cog_body["persisted"] is False and raw_cog_body["excerpt_id"] is None
        assert raw_cog_body["thought_payload"]["origin"] == f"books:{bid_a}"

    async with pool.acquire() as conn:
        assert await conn.fetchval("SELECT count(*) FROM excerpts WHERE origin = $1", f"books:{bid_a}") == 0

    # 经 books_runtime_adapter 走 HTTP 独立模式全链路
    remote_core_settings = local_settings.model_copy(
        update={"books_internal_url": "http://books.internal", "books_internal_token": tok}
    )
    remote_st = SimpleNamespace(pool=pool, settings=remote_core_settings, sealer=sealer, books_transport=asgi_transport)

    async with pool.acquire() as conn:
        http_items = await books_runtime_adapter.build_reading_pack_items(
            conn, sealer, chat_scope=scope, focus_context=focus, user_text="古典推理的线索结构",
            settings=remote_core_settings, transport=asgi_transport,
        )
    http_blob = "\n".join(it["excerpt"] for it in http_items)
    assert http_items == inproc_items
    assert "ALPHA_READ" in http_blob
    assert "GAMMA_SPOILER_SECRET" not in http_blob and "老管家" not in http_blob
    assert "线索对称感" in http_blob

    http_ctx = await books_runtime_adapter.call_books_mcp_op(
        remote_st, nijika, op="context", book_id=bid_a, query="古典推理",
    )
    assert http_ctx["ok"] is True and http_ctx["active"] is True
    assert http_ctx["spoiler_boundary"]["fence_active"] is True
    assert "GAMMA_SPOILER_SECRET" not in json.dumps(http_ctx, ensure_ascii=False)
    assert any("线索对称感" in n["note"] for n in http_ctx["cross_book_notes"])

    http_blocked = await books_runtime_adapter.call_books_mcp_op(
        remote_st, nijika, op="passage", book_id=bid_a, chapter_index=2,
    )
    assert http_blocked["blocked_by_spoiler_fence"] is True
    http_ok = await books_runtime_adapter.call_books_mcp_op(
        remote_st, nijika, op="passage", book_id=bid_a, chapter_index=0, query="ALPHA_READ",
    )
    assert http_ok["blocked_by_spoiler_fence"] is False and any("ALPHA_READ" in p["text"] for p in http_ok["passages"])

    # cognition 与 save_thought 经 adapter 走 HTTP：核心侧接住 thought_payload 并加密落盘 core excerpts
    saved_cog = await books_runtime_adapter.call_books_mcp_op(
        remote_st, nijika, op="cognition", book_id=bid_a,
        quote="雾气笼罩的码头上出现了第一封信",
        comment="这是虹夏整理的叙事结构说明",
        epistemic_role="ai_explanation",
    )
    assert saved_cog["ok"] is True and isinstance(saved_cog["excerpt_id"], int)
    assert saved_cog["epistemic_role"] == "ai_explanation"

    saved_th = await books_runtime_adapter.call_books_mcp_op(
        remote_st, nijika, op="save_thought", book_id=bid_a,
        chapter_title="第一章 开端",
        quote="第一封信设定了叙事视角",
        comment="我自己的阅读想法",
        epistemic_role="user_view",
    )
    assert saved_th["ok"] is True and isinstance(saved_th["excerpt_id"], int)
    assert saved_th["epistemic_role"] == "user_view"

    async with pool.acquire() as conn:
        row_cog = await conn.fetchrow("SELECT comment, tags, origin FROM excerpts WHERE id = $1", saved_cog["excerpt_id"])
        assert row_cog is not None and row_cog["origin"] == f"books:{bid_a}"
        assert "epistemic:ai_explanation" in row_cog["tags"]
        assert sealer.open(row_cog["comment"]) == "[AI 解释] 这是虹夏整理的叙事结构说明"

        row_th = await conn.fetchrow("SELECT comment, tags, origin FROM excerpts WHERE id = $1", saved_th["excerpt_id"])
        assert row_th is not None and row_th["origin"] == f"books:{bid_a}"
        assert "epistemic:user_view" in row_th["tags"]
        assert sealer.open(row_th["comment"]) == "我自己的阅读想法"

    # 错误语义一致：HTTP 模式下非法 epistemic_role 同样抛 BooksAdapterError
    with pytest.raises(books_runtime_adapter.BooksAdapterError):
        await books_runtime_adapter.call_books_mcp_op(
            remote_st, nijika, op="cognition", book_id=bid_a,
            quote="非法角色", comment="x", epistemic_role="invalid_role",
        )

    # ④ 独立服务不可达时：reading-pack 平滑降级为空，mcp-op 明确抛 BooksAdapterError
    def _down_handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("connection refused", request=request)

    down_transport = httpx.MockTransport(_down_handler)
    async with pool.acquire() as conn:
        degraded = await books_runtime_adapter.build_reading_pack_items(
            conn, sealer, chat_scope=scope, focus_context=focus, user_text="古典推理",
            settings=remote_core_settings, transport=down_transport,
        )
    assert degraded == []

    with pytest.raises(books_runtime_adapter.BooksAdapterError) as exc_info:
        await books_runtime_adapter.call_books_mcp_op(
            remote_st, nijika, op="context", book_id=bid_a, transport=down_transport,
        )
    assert exc_info.value.code == "books_unreachable" and exc_info.value.status_code == 503
