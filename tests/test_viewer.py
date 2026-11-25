"""只读旁观登录（2026-11-13，设计说明「开只读登录」）。

助手打开线上整页对话想看用户嫌它哪里不方便，停在通行密钥登录页。给她的旁观登录要做到：
看到的和本人一样；任何改动在入口挡掉；GET 里顺手写库的代码也写不进（连接只读），不污染用户的状态和她的反馈包；
审计照记；吊销后立刻失效；连接还回池子后恢复可写，不影响别人。
"""

from __future__ import annotations

import asyncpg
import httpx
import pytest
from starlette.testclient import TestClient

from hakoniwa import nenrin, server, viewer

from fakes import FakeNenrin

ORIGIN = "http://testserver"


@pytest.fixture
def app(settings, monkeypatch):
    fake = FakeNenrin()
    real = nenrin.NenrinClient
    monkeypatch.setattr(server, "NenrinClient", lambda s: real(s, transport=httpx.MockTransport(fake.handler)))
    return server.build_app(settings.model_copy(update={"origin": ORIGIN, "rp_id": "testserver", "beszel_db": ""}))


@pytest.mark.asyncio(loop_scope="session")
async def test_read_only_connection_rejects_writes_and_pool_recovers(pool, clean):
    tok = viewer.READ_ONLY.set(True)
    try:
        async with pool.acquire() as c:
            with pytest.raises(asyncpg.exceptions.ReadOnlySQLTransactionError):
                await c.execute("INSERT INTO settings(key, value, updated_by) VALUES ('viewer.probe', 'x', 'test')")
    finally:
        viewer.READ_ONLY.reset(tok)
    for _ in range(6):   # 把池子里的连接都借一遍：还回去以后都应恢复可写
        async with pool.acquire() as c:
            assert await c.fetchval("SHOW default_transaction_read_only") == "off"
    async with pool.acquire() as c:
        await c.execute("INSERT INTO settings(key, value, updated_by) VALUES ('viewer.probe', 'x', 'test')")


@pytest.mark.asyncio(loop_scope="session")
async def test_viewer_sees_pages_cannot_change_anything_and_is_audited(pool, clean, settings, app):
    async with pool.acquire() as c:
        token = await viewer.create(c, "nijika", days=30)
        audit_before = await c.fetchval("SELECT count(*) FROM audit_log")
    h = {"Origin": ORIGIN}
    with TestClient(app) as tc:
        assert tc.get("/auth/view").status_code == 200
        assert tc.post(viewer.EXCHANGE_PATH, json={"token": token}).status_code == 403          # 没 Origin：跨站
        assert tc.post(viewer.EXCHANGE_PATH, json={"token": "wrong"}, headers=h).status_code == 401
        r = tc.post(viewer.EXCHANGE_PATH, json={"token": token}, headers=h)
        assert r.status_code == 200 and r.json()["read_only"] is True
        st = tc.get("/api/auth/state").json()
        assert st["logged_in"] is True and st["device"] == "viewer:nijika"
        assert tc.get("/api/today").status_code == 200                                        # 能看本人看的页面数据
        bad = tc.post("/api/auth/invite", json={}, headers=h)                                 # 任何改动在入口挡掉
        assert bad.status_code == 403 and bad.json()["error"] == "read_only"
        assert tc.post("/api/notes", json={"key": "x", "body": "y"}, headers=h).status_code == 403
        async with pool.acquire() as c:
            assert await c.fetchval("SELECT count(*) FROM audit_log WHERE actor = 'owner:viewer:nijika'") >= 1   # 审计照记
            assert await c.fetchval("SELECT count(*) FROM invites") == 0
            await viewer.revoke(c, "nijika")
        assert tc.get("/api/today").status_code == 401                                        # 吊销立刻失效
    async with pool.acquire() as c:
        assert await c.fetchval("SELECT count(*) FROM audit_log") > audit_before


def test_viewer_detection_is_only_for_cookie_without_owner_session_or_key():
    def scope(cookie: str, auth: bool = False):
        h = [(b"cookie", cookie.encode())] + ([(b"authorization", b"Bearer hk_x")] if auth else [])
        return {"type": "http", "headers": h}
    assert viewer.is_viewer_request(scope("hk_view=abc"))
    assert not viewer.is_viewer_request(scope("hk_view=abc; hk_session=def"))   # 本人的浏览器不受影响
    assert not viewer.is_viewer_request(scope("hk_view=abc", auth=True))       # agent 的 key 请求不受影响
    assert not viewer.is_viewer_request(scope("other=1"))


ACTIONS_NOT_PAGES = {"/api/connect/gmail/callback"}   # 授权回调本身就是动作，旁观时失败是对的


@pytest.mark.asyncio(loop_scope="session")
async def test_every_read_endpoint_works_for_viewer_without_writing(pool, clean, settings, app):
    """回归：首页、理解、观测台、共处现场这些读接口里藏着顺手写库（标过期、取走一次性提示、补状态行），
    只读连接下会整页报错；她打开页面也不能替本人取走提示。以后新加的读接口要是顺手写库，这里会报出来。"""
    from starlette.routing import Route
    async with pool.acquire() as c:
        token = await viewer.create(c, "crawl")
    broken = []
    with TestClient(app, raise_server_exceptions=False) as tc:
        assert tc.post(viewer.EXCHANGE_PATH, json={"token": token}, headers={"Origin": ORIGIN}).status_code == 200
        for r in app.routes:
            if not isinstance(r, Route) or "{" in r.path or not r.path.startswith("/api/") or r.path in ACTIONS_NOT_PAGES:
                continue
            if (r.methods and "GET" not in r.methods) or any(w in r.path for w in ("stream", "events", "bridge")):
                continue
            # 只抓 500（只读连接下顺手写库会抛异常）。502「连不上」是接口照设计回的：测试环境里没有她的屏幕服务，
            # /api/nijika/screen/thumbnail 回 502（2026-11-16 起这条一直红，不是旁观写库的问题）
            if tc.get(r.path).status_code == 500:
                broken.append(r.path)
    assert broken == []


@pytest.mark.asyncio(loop_scope="session")
async def test_viewer_opening_a_brief_does_not_count_as_owner_having_read_it(pool, clean, settings, app):
    """早报「本人看过没有」是给她反馈的信号（迁移 072_brief_seen_at）；她自己用旁观登录打开早报，不能把它记成本人看过。"""
    from hakoniwa.seal import Sealer
    sealer = Sealer(settings.seal_key.get_secret_value())
    async with pool.acquire() as c:
        bid = await c.fetchval("INSERT INTO briefs(kind, on_date, title, body) VALUES ('早报', CURRENT_DATE, $1, $2) RETURNING id",
                               sealer.seal("今天的早报"), sealer.seal("正文"))
        token = await viewer.create(c, "nijika")
    with TestClient(app) as tc:
        tc.post(viewer.EXCHANGE_PATH, json={"token": token}, headers={"Origin": ORIGIN})
        r = tc.get("/api/cellar/sheet", params={"kind": "brief", "id": str(bid)})
        assert r.status_code == 200, r.text
        assert tc.post(f"/api/briefs/{bid}/seen", json={}, headers={"Origin": ORIGIN}).status_code == 403
    async with pool.acquire() as c:
        assert await c.fetchval("SELECT seen_at FROM briefs WHERE id=$1", bid) is None


@pytest.mark.asyncio(loop_scope="session")
async def test_viewer_can_open_the_talk_page_list_and_an_unread_thread(pool, clean, settings, app):
    """回归（2026-11-22）：旁观登录打开对话页，带常驻对话的列表和她先开口还没看的那一段都报 500
    （列表顺手建常驻段、打开顺手标已读，只读连接写不进）。旁观时照常给内容，不建、不标已读。"""
    from hakoniwa.seal import Sealer
    sealer = Sealer(settings.seal_key.get_secret_value())
    async with pool.acquire() as c:
        tid = await c.fetchval("INSERT INTO chat_threads(title, unread_at) VALUES ($1, now()) RETURNING id", sealer.seal("助手找你"))
        token = await viewer.create(c, "nijika")
    with TestClient(app, raise_server_exceptions=False) as tc:
        tc.post(viewer.EXCHANGE_PATH, json={"token": token}, headers={"Origin": ORIGIN})
        r = tc.get("/api/chat/threads", params={"archived": "0", "limit": "50", "pins": "1"})
        assert r.status_code == 200, r.text
        assert tid in [t["id"] for t in r.json()["threads"]] and r.json()["pinned"] == []
        r = tc.get(f"/api/chat/threads/{tid}")
        assert r.status_code == 200, r.text
        assert r.json()["thread"]["unread"] is True
    async with pool.acquire() as c:
        assert await c.fetchval("SELECT unread_at FROM chat_threads WHERE id=$1", tid) is not None   # 她看了不算他看过
        assert await c.fetchval("SELECT count(*) FROM chat_threads WHERE pin_key IS NOT NULL") == 0


@pytest.mark.asyncio(loop_scope="session")
async def test_read_only_music_lyrics_and_cover_skip_db_writes_and_share_inflight(pool, clean, settings, tmp_path):
    """回归（2026-11-24）：只读旁观下 resolve_lyrics/_save_auto_lyrics、resolve_cover 跳过 DB 写入，
    不抛 ReadOnlySQLTransactionError，也不毒化进程级共享单飞 Future（并发的本人请求正常拿到内容）；
    歌词解析失败时 _resolve_lyrics_impl 及时回收异常，不留 Future exception was never retrieved。"""
    import asyncio
    import contextvars
    import gc
    from datetime import datetime, timedelta, timezone
    from hakoniwa import music, music_media

    sid = "so-ro-lyric-1"
    cid = "al-ro-cover-1"
    fake_settings = settings.model_copy(update={"cover_cache_dir": str(tmp_path / "covers")})
    music_media._LYRIC_FLIGHTS.pop(sid, None)
    music_media._COVER_FLIGHTS.clear()
    music_media._COVER_HOT.clear()

    # 1. _save_auto_lyrics 在只读下跳过写入且不抛 ReadOnlySQLTransactionError
    tok = viewer.READ_ONLY.set(True)
    try:
        await music_media._save_auto_lyrics(
            pool,
            sid,
            {"synced": True, "lines": [{"t": 0, "text": "hello"}, {"t": 1000, "text": "world"}]},
            "netease",
            datetime.now(timezone.utc),
            timedelta(hours=1),
        )
    finally:
        viewer.READ_ONLY.reset(tok)
    async with pool.acquire() as c:
        assert await c.fetchval("SELECT count(*) FROM music_lyrics_cache WHERE song_id=$1", sid) == 0

    # 2. 歌词单飞：只读旁观先起飞，本人并发等待同一个 Future -> 两者都正常返回且不写库
    lyric_started = asyncio.Event()
    lyric_release = asyncio.Event()

    class LyricClient:
        async def lyrics(self, song_id):
            return {"synced": False, "lines": []}

        async def song(self, song_id):
            lyric_started.set()
            await lyric_release.wait()
            return {"id": song_id, "title": "Constellation", "artist": "example_band Band", "album": "example_band", "duration": 200}

    def lyric_http(req: httpx.Request) -> httpx.Response:
        if "lrclib.net" in str(req.url):
            return httpx.Response(200, json=[{
                "trackName": "Constellation",
                "artistName": "example_band Band",
                "duration": 200,
                "syncedLyrics": "[00:01.00]Line one\n[00:04.00]Line two\n",
            }])
        return httpx.Response(200, json={"result": {"songs": []}})

    lyric_tr = httpx.MockTransport(lyric_http)
    ro_ctx = contextvars.copy_context()
    ro_ctx.run(viewer.READ_ONLY.set, True)
    owner_ctx = contextvars.copy_context()
    owner_ctx.run(viewer.READ_ONLY.set, False)

    t_viewer = asyncio.create_task(
        music_media.resolve_lyrics(pool, LyricClient(), sid, settings=fake_settings, media_transport=lyric_tr, external_enabled=True, want_check=True),
        context=ro_ctx,
    )
    await asyncio.wait_for(lyric_started.wait(), timeout=3)
    assert sid in music_media._LYRIC_FLIGHTS
    t_owner = asyncio.create_task(
        music_media.resolve_lyrics(pool, LyricClient(), sid, settings=fake_settings, media_transport=lyric_tr, external_enabled=True),
        context=owner_ctx,
    )
    await asyncio.sleep(0)
    lyric_release.set()
    res_viewer, res_owner = await asyncio.gather(t_viewer, t_owner)
    assert res_viewer["synced"] is True and [ln["text"] for ln in res_viewer["lines"]] == ["Line one", "Line two"]
    assert not res_viewer.get("checking")
    assert res_owner["lines"] == res_viewer["lines"]
    async with pool.acquire() as c:
        assert await c.fetchval("SELECT count(*) FROM music_lyrics_cache WHERE song_id=$1", sid) == 0

    # 2b. 旧 fmt 缓存行在只读下触发重查且外部无更好结果：跳过 UPDATE music_lyrics_cache SET fmt，正常返回旧缓存
    old_sid = "so-ro-old-fmt"
    async with pool.acquire() as c:
        await c.execute(
            """INSERT INTO music_lyrics_cache(song_id, synced, lines, source, note, checked_at, expires_at, fmt)
               VALUES ($1, true, $2, 'netease', '', now(), now() + interval '1 day', 1)""",
            old_sid, [{"t": 1000, "text": "Old cached line"}],
        )
    tok = viewer.READ_ONLY.set(True)
    try:
        old_res = await music_media.resolve_lyrics(
            pool, LyricClient(), old_sid, settings=fake_settings,
            media_transport=httpx.MockTransport(lambda _r: httpx.Response(200, json=[])),
            external_enabled=True,
        )
        assert old_res["lines"][0]["text"] == "Old cached line"
    finally:
        viewer.READ_ONLY.reset(tok)
    async with pool.acquire() as c:
        assert await c.fetchval("SELECT fmt FROM music_lyrics_cache WHERE song_id=$1", old_sid) == 1

    # 3. 封面单飞（命中 + 未命中）：只读旁观先起飞，本人并发等待 -> 均正常返回且不写 music_cover_cache
    cover_started = asyncio.Event()
    cover_release = asyncio.Event()
    jpeg_bytes = b"\xff\xd8\xff\xe0" + b"0" * 64

    class CoverClient:
        async def cover(self, cover_id, size):
            raise music.MusicError("网关无封面")

        async def album(self, ident):
            cover_started.set()
            await cover_release.wait()
            return {"album": {"name": "example_band", "artist": "example_band Band"}}

    def cover_http(req: httpx.Request) -> httpx.Response:
        if "music.163.com/api/cloudsearch/pc" in str(req.url):
            return httpx.Response(200, json={"result": {"albums": [{
                "name": "example_band",
                "artists": [{"name": "example_band Band"}],
                "picUrl": "https://p1.music.126.net/example_band.jpg",
            }]}})
        if "p1.music.126.net" in str(req.url):
            return httpx.Response(200, content=jpeg_bytes, headers={"content-type": "image/jpeg"})
        return httpx.Response(404)

    cover_tr = httpx.MockTransport(cover_http)
    c_viewer = asyncio.create_task(
        music_media.resolve_cover(pool, CoverClient(), cid, 300, settings=fake_settings, media_transport=cover_tr, external_enabled=True),
        context=ro_ctx,
    )
    await asyncio.wait_for(cover_started.wait(), timeout=3)
    c_key = music_media.cover_cache_key(cid, 300)[0]
    assert c_key in music_media._COVER_FLIGHTS
    c_owner = asyncio.create_task(
        music_media.resolve_cover(pool, CoverClient(), cid, 300, settings=fake_settings, media_transport=cover_tr, external_enabled=True),
        context=owner_ctx,
    )
    await asyncio.sleep(0)
    cover_release.set()
    (d_v, ct_v), (d_o, ct_o) = await asyncio.gather(c_viewer, c_owner)
    assert d_v == jpeg_bytes and ct_v == "image/jpeg"
    assert d_o == jpeg_bytes and ct_o == "image/jpeg"
    async with pool.acquire() as c:
        assert await c.fetchval("SELECT count(*) FROM music_cover_cache WHERE cache_key=$1", c_key) == 0

    # 封面未命中路径（只读下不写 miss 记录，抛受控 MusicError 而非 ReadOnlySQLTransactionError）
    class MissCoverClient:
        async def cover(self, cover_id, size):
            raise music.MusicError("无封面")

        async def album(self, ident):
            return {"album": {"name": "UnknownAlbum", "artist": "Nobody"}}

    tok = viewer.READ_ONLY.set(True)
    try:
        with pytest.raises(music.MusicError):
            await music_media.resolve_cover(
                pool, MissCoverClient(), "al-ro-miss-1", 300,
                settings=fake_settings,
                media_transport=httpx.MockTransport(lambda _r: httpx.Response(200, json={"result": {}, "results": []})),
                external_enabled=True,
            )
    finally:
        viewer.READ_ONLY.reset(tok)
    async with pool.acquire() as c:
        assert await c.fetchval("SELECT count(*) FROM music_cover_cache") == 0

    # 4. _resolve_lyrics_impl 失败且无人等待时，不留 Future exception was never retrieved
    class BoomSongClient:
        async def lyrics(self, song_id):
            return {"synced": False, "lines": []}

        async def song(self, song_id):
            raise music.MusicError("曲库故障")

    loop = asyncio.get_running_loop()
    seen: list[str] = []
    old_handler = loop.get_exception_handler()
    loop.set_exception_handler(lambda _lp, ctx: seen.append(ctx.get("message", "")))
    try:
        with pytest.raises(music.MusicError):
            await music_media.resolve_lyrics(pool, BoomSongClient(), "so-ro-boom", settings=fake_settings, external_enabled=True)
        gc.collect()
        await asyncio.sleep(0)
    finally:
        loop.set_exception_handler(old_handler)
    assert not [m for m in seen if "never retrieved" in m]


@pytest.mark.asyncio(loop_scope="session")
async def test_read_only_fx_skips_db_writes_without_errors(pool, clean, caplog):
    """回归（2026-11-24）：只读旁观下 fx._persist_quote / _report_ok / _report_fail 与 latest_quote
    跳过 DB 写入，不抛 ReadOnlySQLTransactionError，也不在日志里留下写库失败 Traceback。"""
    import logging
    from datetime import datetime, timezone
    from hakoniwa import fx, ops_health

    now = datetime(2026, 11, 24, 6, 0, tzinfo=timezone.utc)
    quote = fx.FxQuote(rates_to_jpy={"JPY": 1.0, "CNY": 21.5}, fetched_at=now, rate_date="2026-11-24")
    fx.bind_pool(pool)
    fx.invalidate_cache()
    tok = viewer.READ_ONLY.set(True)
    try:
        with caplog.at_level(logging.WARNING, logger="hakoniwa.fx"):
            await fx._persist_quote(quote)
            await fx._report_ok(quote, now)
            await fx._report_fail("模拟失败", now)

            ok_tr = httpx.MockTransport(lambda _r: httpx.Response(200, json={
                "amount": 1.0, "base": "EUR", "date": "2026-11-24", "rates": {"JPY": "215", "CNY": "10"},
            }))
            got = await fx.latest_quote(now=now, transport=ok_tr, force=True, allow_stale=False)
            assert got.rates_to_jpy["CNY"] == 21.5

            fx.invalidate_cache()
            with pytest.raises(fx.FxUnavailable):
                await fx.latest_quote(now=now, transport=httpx.MockTransport(lambda _r: httpx.Response(503)), force=True, allow_stale=False)

            await ops_health.note("fx", True, pool=pool)
    finally:
        viewer.READ_ONLY.reset(tok)
        fx.bind_pool(None)
        fx.invalidate_cache()

    assert not any("写库失败" in r.message or "写入失败" in r.message for r in caplog.records)
    async with pool.acquire() as c:
        assert await c.fetchval("SELECT value FROM settings WHERE key='fx.last_quote'") is None
        assert await ops_health.get(c, "fx") is None


@pytest.mark.asyncio(loop_scope="session")
async def test_read_only_pixiv_expired_token_does_not_refresh_and_returns_source_error(pool, clean, settings, app, monkeypatch):
    """回归（2026-11-24）：只读旁观下 Pixiv access_token 过期时，_px_token 不调用 _px_refresh（绝不轮换服务端 refresh_token），
    抛出受控 SourceError（接口返回 502 source_error 而非 500）；Pinterest 换 csrf 时跳过写库正常返回 200。"""
    import time
    from hakoniwa import gallery_sources
    from hakoniwa.seal import Sealer

    sealer = Sealer(settings.seal_key.get_secret_value())
    async with pool.acquire() as c:
        await gallery_sources._save(
            c, sealer, "pixiv",
            {"access_token": "at-expired", "refresh_token": "rt-must-not-rotate", "expires_at": time.time() - 60, "user_id": "42", "name": "owner"},
            "owner", "owner",
        )
        await gallery_sources._save(
            c, sealer, "pinterest",
            {"sess": "SESS", "csrf": "csrf-old", "username": "owner"},
            "owner", "owner",
        )
        token = await viewer.create(c, "nijika")

    oauth_calls: list[str] = []

    def handler(req: httpx.Request) -> httpx.Response:
        if req.url.host == "oauth.secure.pixiv.net":
            oauth_calls.append(str(req.url))
            return httpx.Response(200, json={"access_token": "at-new", "refresh_token": "rt-rotated", "expires_in": 3600})
        if req.url.host == "www.pinterest.com":
            return httpx.Response(
                200,
                json={"resource_response": {"status": "success", "bookmark": "", "data": {"results": []}}},
                headers={"set-cookie": "csrftoken=csrf-rotated; Path=/"},
            )
        return httpx.Response(404)

    tr = httpx.MockTransport(handler)
    # 1. 直接调用 _px_token（只读事务连接）
    tok = viewer.READ_ONLY.set(True)
    try:
        async with httpx.AsyncClient(transport=tr) as http, pool.acquire() as c:
            with pytest.raises(gallery_sources.SourceError):
                await gallery_sources._px_token(c, sealer, http)
    finally:
        viewer.READ_ONLY.reset(tok)
    assert oauth_calls == []

    # 2. HTTP 旁观请求：Pixiv 返回受控 502 source_error（非 500），Pinterest 正常 200 且不改库里的 csrf
    monkeypatch.setattr(server.state, "gallery_transport", tr, raising=False)
    with TestClient(app, raise_server_exceptions=False) as tc:
        assert tc.post(viewer.EXCHANGE_PATH, json={"token": token}, headers={"Origin": ORIGIN}).status_code == 200
        r_px = tc.get("/api/gallery/feed?source=pixiv&feed=recommended")
        assert r_px.status_code == 502 and r_px.json()["error"] == "source_error"
        r_pin = tc.get("/api/gallery/feed?source=pinterest&feed=home")
        assert r_pin.status_code == 200 and r_pin.json()["ok"] is True

    assert oauth_calls == []
    async with pool.acquire() as c:
        px_after = await gallery_sources._load(c, sealer, "pixiv")
        pin_after = await gallery_sources._load(c, sealer, "pinterest")
    assert px_after["refresh_token"] == "rt-must-not-rotate"
    assert pin_after["csrf"] == "csrf-old"

    # 3. access_token 本地看似未过期但上游返回 401（触发 _px_get force=True 重试）：只读下仍不调 _px_refresh，返回受控 SourceError
    async with pool.acquire() as c:
        await gallery_sources._save(
            c, sealer, "pixiv",
            {"access_token": "at-revoked", "refresh_token": "rt-must-not-rotate", "expires_at": time.time() + 3600, "user_id": "42", "name": "owner"},
            "owner", "owner",
        )

    def handler_401(req: httpx.Request) -> httpx.Response:
        if req.url.host == "oauth.secure.pixiv.net":
            oauth_calls.append(str(req.url))
            return httpx.Response(200, json={"access_token": "at-new", "refresh_token": "rt-rotated", "expires_in": 3600})
        if req.url.host == "app-api.pixiv.net":
            return httpx.Response(401, json={"error": {"message": "Error occurred at the OAuth process"}})
        return httpx.Response(404)

    tok = viewer.READ_ONLY.set(True)
    try:
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler_401)) as http, pool.acquire() as c:
            with pytest.raises(gallery_sources.SourceError):
                await gallery_sources.pixiv_feed(c, sealer, http, "recommended")
    finally:
        viewer.READ_ONLY.reset(tok)
    assert oauth_calls == []
