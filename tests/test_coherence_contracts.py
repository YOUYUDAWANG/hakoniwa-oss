"""跨端连贯性与防腐契约守门测试（2026-12-01，零库 <2 秒，随 affected_tests.ALWAYS_RUN 每次上线必跑）。

把四类「悄悄发霉/前后端脱节/新模块成孤岛」挡在上线之前：
1. 前端网页（static/space/*.js）与 Mac / iOS 客户端里写死的 `/api/...` 路径，必须全部命中服务端真实注册路由（防 404）；
2. 听歌曲绘主力画风目录（music-song-art.js vs music_art_catalog.py）必须 1:1 同步（防前后端各写一份）；
3. 用户拍板删除的假开关/冗余项（daily_tokens、动态窗景 hk.space.video、自立规矩 rule:*）绝不死灰复燃；
4. migrations/*.sql 新增的数据表必须登记进 hakoniwa/data_sources.py（接入 /api/sources 新鲜度监控与虹夏读路）或明确归类为内部基础表。
"""

from __future__ import annotations

import pathlib
import re

from hakoniwa import config, data_sources, music_art_catalog, server

ROOT = pathlib.Path(__file__).resolve().parent.parent

# 仅限内部基础/鉴权/缓存/子表（非独立用户域数据源）；新增用户域表请登记进 hakoniwa/data_sources.py，不要往这里塞！
_INTERNAL_OR_AUX_TABLES: frozenset[str] = frozenset({
    "accounts", "api_keys", "app_insights", "atelier_jobs", "atelier_materials", "atelier_versions",
    "attention_rules", "audit_log", "auth_challenges", "backfill_docs", "balance_snapshots",
    "book_chapter_artifacts", "book_compilations", "book_compile_jobs",
    "briefs", "budgets", "butler_chat_items", "butler_items", "butler_notes", "butler_runs",
    "butler_schedule", "calendar_gcal_instances", "calendar_gcal_master_sync", "calendar_gcal_reconcile",
    "calendar_gcal_series", "chat_attachments", "chat_files", "chat_message_marks", "chat_messages",
    "persona_cards", "persona_callback_receipts",  # 本人安装目录、线程归属与回叫幂等收据，不属于虹夏的采集源。
    "chat_secret_deliveries", "chat_threads", "cinema_continue_hidden", "cinema_media_jobs",
    "cinema_subscriptions", "cluster_epoch", "concerns", "conclusions", "daily_reviews", "day_pages",
    "desk_card_marks", "desk_state", "devices", "document_recognition_attempts", "documents",
    "dossiers", "event_people", "excerpts", "fanear_deliveries", "fanear_notes", "gallery_media",
    "gallery_sources", "gallery_trash", "gdrive_accounts", "gdrive_transfer_items",
    "gdrive_transfer_jobs", "goal_observations", "growth_pairs", "growth_proposals",
    "hand_reports", "hand_run_events", "hands", "health_metrics", "health_records",
    "health_tombstones", "heart_beats", "heart_senses", "her_reach_log", "invites",
    "iphone_snapshots", "journal_embeddings", "journal_rag_embeddings", "lesson_log", "lesson_outcomes", "life_days",
    "life_dirty", "life_episodes", "life_events", "loop_cards", "mail_image_trust",
    "mail_outbox", "mail_sender_routes", "mail_threads", "mailbox_list_cache",
    "manual_subscriptions", "map_match_cache", "mission_slices", "missions", "model_calls",
    "music_artist_links", "music_audio_features", "music_avoid", "music_brought",
    "music_commands", "music_cover_cache", "music_foryou", "music_lore_cache",
    "music_lore_ext_cache", "music_lyrics_cache", "music_lyrics_check", "music_lyrics_hidden",
    "music_lyrics_offset", "music_lyrics_playback", "music_mv", "music_mv_subs",
    "music_platform_map", "music_playlist_waits", "music_rec_picks", "music_ref_image_cache",
    "music_sessions", "music_song_art_album_prefs", "music_song_art_artist_prefs",
    "music_song_art_song_prefs", "music_song_notes", "music_title_clean",
    "narrative_embeddings", "native_insights", "nenrin_closed", "nijika_bridge_state",
    "nijika_drawings", "nijika_inbox", "nijika_inner", "nijika_offers", "oauth_auth_codes",
    "oauth_clients", "oauth_states", "oauth_tokens", "observational_memory", "ops_health",
    "passkeys", "person_contacts", "photo_ocr_notes", "portrait_embeddings", "portrait_items", "proactivity_reach_decisions", "probe_history",
    "project_digests", "project_repos", "push_deliveries", "push_endpoints",
    "push_subscriptions", "recording_sentences", "recording_sessions", "review_analysis_items",
    "review_day_cuts", "review_runs", "routines", "row_history", "sanctuary_kv",
    "relayed_consents", "relayed_consent_uses",  # 具名转达授权与开工留痕内部审计表
    "sanctuary_versions", "screen_hourly_cache", "screen_hourly_watermark",
    "search_index_watermark", "search_tokens_index", "sessions", "settings", "shield_events", "shop_orders", "site_message_states",
    "space_commands", "space_friction_signals", "space_presence", "space_sessions",
    "space_wallpaper", "speaker_aliases", "stage_cartridges", "subscription_mail_links",
    "subscription_mutes", "t3_activity_events",
    "task_approval_denials", "task_approval_grants", "task_approval_resumes", "task_artifact_evidence", "task_event_triggers", "task_executions", "task_receipts", "task_receipts_dedup_archive", "task_tool_journal", "task_turns",  # 任务子线程审批、审批续跑意图、执行器绑定、可信产物证据、事件发件箱、意图日志、回合代际映射与主线程回执去重
    "together_talks", "collab_letters", "told", "viewer_sessions",
    "voice_asr_failures", "voice_asr_jobs", "voice_chunks", "voice_embeddings", "voice_marks",
    "voiceprints", "watch_bookmarks", "watch_fingerprints", "watch_state", "workshop_start_receipts",
})


# Swift 里以 "api/ 开头的字符串字面量（相对路径），内容可含 \(插值)，插值里允许一层括号与引号外的任意字符
_SWIFT_REL_API = re.compile(r'"(api/(?:[^"\\\n]|\\\((?:[^()"]|\([^()]*\))*\))*)"')


def _compiled_api_routes() -> tuple[list[re.Pattern[str]], list[str]]:
    app = server.build_app(
        config.Settings(database_url="postgresql://x:x@127.0.0.1:5432/x", seal_key="k" * 32)
    )
    regexes: list[re.Pattern[str]] = []
    raw_paths: list[str] = []
    for r in app.routes:
        path = getattr(r, "path", None)
        if path and path.startswith("/api/"):
            raw_paths.append(path)
            rx = re.sub(r"\{[^}]+\}", r"[^/]+", path)
            regexes.append(re.compile(rf"^{rx}$"))
    return regexes, raw_paths


def test_frontend_and_client_api_routes_exist_on_server():
    """网页端与 Mac / iOS 客户端调用的所有静态 /api/... 路径必须在服务端有对应路由。"""
    route_regexes, raw_paths = _compiled_api_routes()
    route_prefixes = set()
    for p in raw_paths:
        parts = p.split("/")
        if len(parts) >= 3:
            route_prefixes.add("/".join(parts[:-1]))

    def _matches(raw_url: str) -> bool:
        cleaned = re.split(r"[?#]", raw_url, 1)[0]
        # 去掉末尾紧贴路径的查询串占位符（如 `/api/space/review/sessions${qs}`）
        cleaned = re.sub(r"\$\{(?:q|qs|query|search|params)\}$", "", cleaned).rstrip("/")
        if not cleaned.startswith("/api/"):
            return True
        norm = re.sub(r"\$\{[^}]+\}|\\\([^)]+\)", "PARAM", cleaned)
        if any(rx.match(norm) for rx in route_regexes):
            return True
        # 动作枚举路径如 /api/dev/deliverables/${id}/${action}：前缀命中服务端真实子动作路由即放行
        if norm.endswith("/PARAM"):
            parent = norm[: -len("/PARAM")]
            for p in raw_paths:
                p_parent = "/".join(p.split("/")[:-1])
                p_rx = re.compile(rf"^{re.sub(r'\{[^}]+\}', '[^/]+', p_parent)}$")
                if p_rx.match(parent):
                    return True
        return False

    misses: list[str] = []
    scan_globs = (
        "hakoniwa/static/space/*.js",
        "clients/mac/Sources/*.swift",
        "clients/gallery-mac/Shared/*.swift",
        "clients/gallery-mac/Sources/**/*.swift",
        "clients/ios/iOS/**/*.swift",
        "clients/books-ios/Sources/**/*.swift",
    )
    for pat in scan_globs:
        for path in sorted(ROOT.glob(pat)):
            rel = path.relative_to(ROOT).as_posix()
            txt = path.read_text(encoding="utf-8", errors="ignore")
            for m in re.finditer(r"""['"`](/api/[a-zA-Z0-9_./:${}()\\-]+)['"`]""", txt):
                raw = m.group(1)
                if raw.endswith("/") or raw.endswith("=") or "..." in raw:
                    continue
                if not _matches(raw):
                    misses.append(f"{rel}: {raw}")
            if path.suffix == ".swift":
                # Swift 客户端把相对路径 "api/..." 交给 APIClient（get / getData / getWithRaw / post / postVoid / put / patch /
                # delete / buildRequest / streamChat / path: …），调用写法五花八门：只按调用名匹配会漏（2026-12-07 前漏了七十多条）。
                # 所以扫每一个以 "api/ 开头的 Swift 字符串字面量，允许其中带 \(插值)。
                for m in _SWIFT_REL_API.finditer(txt):
                    raw = "/" + m.group(1)
                    if raw.endswith("/") or raw.endswith("="):
                        continue
                    if not _matches(raw):
                        misses.append(f"{rel}: {raw}")

    assert not misses, "发现前端/客户端调用了服务端不存在的 API 路由（上线必 404）：\n" + "\n".join(sorted(set(misses)))


def test_song_art_style_catalog_stays_in_sync():
    """听歌曲绘前端 STYLE_CATALOG 必须与后端 music_art_catalog.STYLE_CATALOG 保持 1:1 同步。"""
    js_txt = (ROOT / "hakoniwa" / "static" / "space" / "music-song-art.js").read_text(encoding="utf-8")
    m = re.search(r"export const STYLE_CATALOG = \[(.*?)\];", js_txt, re.S)
    assert m, "music-song-art.js 缺少 export const STYLE_CATALOG"
    js_keys = re.findall(r"\['([a-z0-9_]+)',", m.group(1))
    assert js_keys == list(music_art_catalog.STYLE_CATALOG.keys()), (
        f"曲绘画风目录前后端漂移：JS={js_keys} vs PY={list(music_art_catalog.STYLE_CATALOG.keys())}"
    )


def test_deleted_fake_settings_and_rules_stay_gone():
    """用户 2026-12-01 拍板删除的假开关/死功能（ref ref）不得死灰复燃。"""
    settings_models = (ROOT / "hakoniwa" / "static" / "space" / "settings-models.js").read_text(encoding="utf-8")
    assert "daily_tokens" not in settings_models and "每日用量上限" not in settings_models

    space_shell = (ROOT / "hakoniwa" / "static" / "space" / "space-shell.js").read_text(encoding="utf-8")
    space_settings = (ROOT / "hakoniwa" / "static" / "space" / "space-settings.js").read_text(encoding="utf-8")
    assert "hk.space.video" not in space_shell and "videoBtn" not in space_shell
    assert "动态窗景" not in space_settings

    growth_view = (ROOT / "hakoniwa" / "static" / "space" / "growth-view.js").read_text(encoding="utf-8")
    assert "她给自己立的规矩" not in growth_view


def test_new_migration_tables_are_registered_or_classified():
    """新增用户域数据表必须登记进 hakoniwa/data_sources.py，避免建成无人维护的信息孤岛。"""
    tables: set[str] = set()
    for p in sorted((ROOT / "hakoniwa" / "migrations").glob("*.sql")):
        txt = p.read_text(encoding="utf-8", errors="ignore")
        for m in re.finditer(r"CREATE\s+TABLE\s+(?:IF\s+NOT\s+EXISTS\s+)?([a-zA-Z_][a-zA-Z0-9_]*)", txt, re.I):
            tables.add(m.group(1).lower())
        for m in re.finditer(r"DROP\s+TABLE\s+(?:IF\s+EXISTS\s+)?([a-zA-Z_][a-zA-Z0-9_]*)", txt, re.I):
            tables.discard(m.group(1).lower())

    ds_blob = "\n".join(f"{s.stored} {s.latest_sql}" for s in data_sources.SOURCES).lower()
    registered = {t for t in tables if re.search(rf"\b{re.escape(t)}\b", ds_blob)}
    unclassified = sorted(tables - registered - _INTERNAL_OR_AUX_TABLES)
    assert not unclassified, (
        "发现未接入箱庭数据登记表的新表（防止建成孤岛）：\n  "
        + ", ".join(unclassified)
        + "\n请把用户域表登记进 hakoniwa/data_sources.py（给虹夏读路与新鲜度监控），纯内部缓存/基础表再加入 _INTERNAL_OR_AUX_TABLES。"
    )


def test_swift_relative_api_scanner_sees_every_call_form():
    """回归（年轮 ref）：Swift 相对路径扫描不能只认几个调用名，patch / getData / buildRequest / 变量赋值都得扫到。"""
    sample = '''
        try await client.patch("api/books/\\(bookId)/highlights/\\(highlightId)", body: b)
        let d = try await client.getData("api/books/\\(book.id)/cover")
        let req = try client.buildRequest("api/chat/threads/\\(tid)?limit=80&before_id=\\(beforeID)")
        var path = "api/t3/threads/\\(encTid)/diff?\\(query.joined(separator: "&"))"
        APIClient.shared.delete("api/books/\\(id)/bookmarks/\\(bm.id)")
        guard lowTarget.hasPrefix("api/") else { return }
    '''
    got = [m.group(1) for m in _SWIFT_REL_API.finditer(sample)]
    assert got == [
        "api/books/\\(bookId)/highlights/\\(highlightId)",
        "api/books/\\(book.id)/cover",
        "api/chat/threads/\\(tid)?limit=80&before_id=\\(beforeID)",
        'api/t3/threads/\\(encTid)/diff?\\(query.joined(separator: "&"))',
        "api/books/\\(id)/bookmarks/\\(bm.id)",
        "api/",
    ]


def test_apple_app_site_association_includes_shuxi_bundle_id(monkeypatch):
    """独立阅读 App「书栖」（org.hakoniwa.shuxi）默认纳入关联域名，支持 Passkey 一键登录。"""
    from starlette.applications import Starlette
    from starlette.routing import Route
    from starlette.testclient import TestClient

    app = Starlette(routes=[Route("/.well-known/apple-app-site-association", server.apple_app_site_association)])
    monkeypatch.setattr(server.state, "settings", server.Settings(
        _env_file=None, ios_team_id="", ios_bundle_id="org.hakoniwa.hibi",
    ), raising=False)
    with TestClient(app) as tc:
        r = tc.get("/.well-known/apple-app-site-association")
    assert r.status_code == 200
    apps = r.json()["webcredentials"]["apps"]
    assert ".org.hakoniwa.shuxi" in apps
    assert ".example.com" in apps
    assert ".org.hakoniwa.gallery" in apps
