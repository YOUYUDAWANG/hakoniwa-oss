"""阶段一第 3 批回归测试：放映厅归属统一、电子书强制重推、曲绘画风真源与偏好、单曲接口、邮箱精确发件人与平台簇按账号已读。"""

from __future__ import annotations

import inspect
import json
import subprocess
from datetime import datetime, timezone
from pathlib import Path

import pytest

from hakoniwa import books, cinema_media, mail_threads, mail_triage, music_art_catalog, server
from hakoniwa.seal import Sealer

STATIC = Path(__file__).resolve().parent.parent / "hakoniwa" / "static" / "space"


def test_song_art_catalog_matches_frontend_single_source_of_truth():
    """前端默认 STYLE_CATALOG 与后端 13 款实测主力画风完全一致，不再漂移出已隐藏款。"""
    for active_key in ("oil", "signac", "shinhanga", "xilmo", "impasto", "pissarro"):
        assert active_key in music_art_catalog.STYLE_CATALOG
    for hidden_key in ("nihonga", "movie", "editorial", "papercut", "aquatint", "genga", "mineral"):
        assert hidden_key not in music_art_catalog.STYLE_CATALOG
        assert hidden_key in music_art_catalog.LEGACY_STYLE_CATALOG
    assert len(music_art_catalog.STYLE_CATALOG) == 13

    res = subprocess.run(
        [
            "node",
            "-e",
            f"import({json.dumps(str(STATIC / 'music-song-art.js'))}).then(m => console.log(JSON.stringify(m.STYLE_CATALOG.map(([k]) => k))))",
        ],
        capture_output=True,
        text=True,
        timeout=15,
    )
    assert res.returncode == 0, res.stderr
    js_keys = json.loads(res.stdout.strip())
    assert js_keys == list(music_art_catalog.STYLE_CATALOG.keys())


def test_auto_style_slot_choices_boosts_preferred_styles():
    """5 星高频好评画风传入 auto_style_slot_choices 后能稳定进入非主力槽位候选，不再被忽略。"""
    slots = music_art_catalog.auto_style_slot_choices(
        4,
        recent_style_keys=("film", "bonnard", "film", "bonnard"),
        seed_text="song-pref-test",
        preferred_styles=("shinhanga", "xilmo"),
    )
    secondary = [s for s in slots if s != music_art_catalog.AUTO_PRIMARY_STYLES]
    assert secondary
    flat = {k for grp in secondary for k in grp}
    assert "shinhanga" in flat or "xilmo" in flat


def test_music_song_route_registered_and_books_force_param(settings):
    """GET /api/music/song/{song_id} 路由已注册（消除 404），电子书推送支持 force 参数。"""
    app = server.build_app(settings)
    paths = {getattr(r, "path", "") for r in app.routes}
    assert "/api/music/song/{song_id}" in paths
    sig = inspect.signature(books.send_library_book_to_weread)
    assert "force" in sig.parameters


def test_cinema_owner_actor_scope_unified():
    """网页 Passkey（owner:passkey）与虹夏（owner）共享同一媒体库任务/追更视图。"""
    assert cinema_media._is_owner_actor("owner") is True  # noqa: SLF001
    assert cinema_media._is_owner_actor("owner:passkey") is True  # noqa: SLF001
    assert cinema_media._is_owner_actor("guest") is False  # noqa: SLF001


@pytest.mark.asyncio(loop_scope="session")
async def test_mail_exact_sender_rule_and_account_scoped_bundle_read_all(pool, clean, settings):
    """1) 精确发件人规则在 sync_threads(sealer=...) 下真实命中新来信；
    2) 平台簇一键全部已读按选中账号隔离，不误标其他邮箱。"""
    sealer = Sealer(settings.seal_key.get_secret_value())
    now = datetime.now(timezone.utc)
    async with pool.acquire() as conn:
        await conn.execute(
            """INSERT INTO mail_accounts (email, refresh_token, scope, connected_by)
               VALUES ('a@example.com', $1, 'gmail.readonly', 'owner'),
                      ('b@example.com', $1, 'gmail.readonly', 'owner')""",
            sealer.seal("tok"),
        )
        try:
            await mail_triage.upsert_sender_route(
                conn,
                {"match_type": "sender", "match_value": "vip@partner.example", "route": "archive", "allow_urgent": False, "source": "user"},
            )
            await conn.execute(
                """INSERT INTO mail_messages (id, account, thread_id, sender, sender_domain, subject, received_at, box, unread, list_id, list_unsubscribe)
                   VALUES ('m-vip', 'a@example.com', 'th-vip', $1, 'partner.example', $2, $3, 'inbox', true, '', ''),
                          ('m-b1', 'a@example.com', 'th-b1', $4, 'shop.example', $5, $3, 'inbox', true, 'list-shop', ''),
                          ('m-b2', 'b@example.com', 'th-b2', $4, 'shop.example', $5, $3, 'inbox', true, 'list-shop', '')""",
                sealer.seal("VIP <vip@partner.example>"),
                sealer.seal("常规推广"),
                now,
                sealer.seal("Shop <news@shop.example>"),
                sealer.seal("周报"),
            )
            await mail_threads.sync_threads(conn, sealer=sealer)
            lane_vip = await conn.fetchval(
                "SELECT lane FROM mail_threads WHERE account='a@example.com' AND thread_key='th-vip'"
            )
            assert lane_vip == "archive"

            out = await mail_threads.bundle_action(conn, sealer, "shop.example", "read_all", account="a@example.com")
            assert out["ok"] is True and out["updated"] == 1
            u_a = await conn.fetchval("SELECT unread FROM mail_messages WHERE id='m-b1'")
            u_b = await conn.fetchval("SELECT unread FROM mail_messages WHERE id='m-b2'")
            assert u_a is False and u_b is True
        finally:
            await conn.execute("DELETE FROM mail_sender_routes WHERE match_value = 'vip@partner.example'")
