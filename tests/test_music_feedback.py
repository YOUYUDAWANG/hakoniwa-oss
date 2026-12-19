"""点了红心的在线歌自动入库；少放、听过的歌回写平台（music_feedback）。"""

from __future__ import annotations

import pytest

from hakoniwa import music, music_feedback, music_match, music_online


class Gateway:
    """假的在线音乐客户端：记下被调了什么。"""

    def __init__(self, tracks=(), submit_error: str = ""):
        self.calls: list[tuple] = []
        self.tracks, self.submit_error, self.closed = list(tracks), submit_error, False

    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        self.closed = True

    async def aclose(self):
        self.closed = True

    async def candidate_meta(self, ref):
        self.calls.append(("meta", ref))
        return {"title": "问来的歌名", "artist": "问来的歌手"}

    async def workflow_submit(self, payload):
        self.calls.append(("submit", payload))
        if self.submit_error:
            raise music_online.OnlineMusicError(self.submit_error, 409)
        return {"queued": 1}

    async def workflow_jobs(self, limit=120, timeout=20.0):
        return {"jobs": [{"ref": "youtube:vid1", "status": "complete", "libraryId": "L9", "title": "夜の歌 (Cover)", "artist": "甲歌手"}]}

    async def search(self, q, *, kind="all", sources="all", offset=0):
        self.calls.append(("search", q, sources))
        return {"tracks": self.tracks}

    async def _call(self, method, path, **kw):
        self.calls.append((method, path, kw.get("json")))
        return {"ok": True}


class Library:
    def __init__(self):
        self.starred: list[str] = []

    async def star(self, sid, on, kind="id"):
        self.starred.append(sid)

    async def song(self, sid):
        return {"id": sid}

    async def playlist_add(self, pid, ids):
        raise AssertionError("红心不该加进歌单")


async def waits(conn):
    return [dict(r) for r in await conn.fetch("SELECT playlist_id, ref, title, artist, status, library_id FROM music_playlist_waits ORDER BY id")]


@pytest.mark.asyncio(loop_scope="session")
async def test_liked_online_song_is_sent_to_the_library_and_starred_when_it_lands(pool, clean):
    gw, lib = Gateway(), Library()
    async with pool.acquire() as conn:
        out = await music_feedback.like_ingest(conn, gw, lib, "owner", "online:youtube:vid1", True,
                                               title="【歌ってみた】夜の歌 covered by 甲歌手", artist="甲歌手 Official", index=None)
        assert out == {"state": "submitted"}
        assert gw.calls == [("submit", {"ref": "youtube:vid1", "force": False, "labels": {"name": "夜の歌 (Cover)", "artist": "甲歌手"}})]      # 视频标题拆成干净的歌名歌手
        assert await waits(conn) == [{"playlist_id": music_feedback.STAR_WAIT, "ref": "youtube:vid1", "title": "夜の歌 (Cover)", "artist": "甲歌手",
                                      "status": "waiting", "library_id": ""}]
        assert lib.starred == []
        # 入库任务完成后对一遍：曲库里那首点上红心，不是加进哪张歌单
        assert await music_online.settle_playlist_waits(conn, Gateway(), lib, "", "owner") == 1
        assert lib.starred == ["L9"] and (await waits(conn))[0] | {"title": "", "artist": ""} == {
            "playlist_id": music_feedback.STAR_WAIT, "ref": "youtube:vid1", "title": "", "artist": "", "status": "added", "library_id": "L9"}


@pytest.mark.asyncio(loop_scope="session")
async def test_like_uses_the_library_copy_when_there_is_one_and_unlike_stops_waiting(pool, clean):
    index = music_match.Index([{"id": "L1", "title": "夜の歌 (Cover)", "artist": "甲歌手"}])
    gw, lib = Gateway(), Library()
    async with pool.acquire() as conn:
        out = await music_feedback.like_ingest(conn, gw, lib, "owner", "online:netease:123", True, title="夜の歌", artist="甲歌手", index=index)
        assert out == {"state": "in_library", "libraryId": "L1"} and lib.starred == ["L1"] and gw.calls == [] and await waits(conn) == []
        # 没带歌名：向入库服务问；正规音源的歌名不用改标签
        assert (await music_feedback.like_ingest(conn, gw, lib, "owner", "online:kuwo:9", True, index=index))["state"] == "submitted"
        assert gw.calls == [("meta", "kuwo:9"), ("submit", {"ref": "kuwo:9", "force": False})]
        assert await music_feedback.like_ingest(conn, gw, lib, "owner", "online:kuwo:9", False) == {"state": "cancelled"}
        assert [w["status"] for w in await waits(conn)] == ["cancelled"]
        # 入库服务没收下：照实说，不记等待
        bad = await music_feedback.like_ingest(conn, Gateway(submit_error="入库服务满了"), lib, "owner", "online:kuwo:10", True, title="别的歌", artist="乙歌手")
        assert bad == {"state": "failed", "detail": "入库服务满了"} and len(await waits(conn)) == 1


@pytest.mark.asyncio(loop_scope="session")
async def test_listen_is_reported_only_when_the_same_song_is_found_and_looked_up_once(pool, clean):
    hit = {"id": "online:youtube:vidA", "title": "【歌ってみた】夜の歌 covered by 甲歌手", "artist": "甲歌手 Official"}
    wrong = [{"id": "online:youtube:x1", "title": "夜の歌 (Instrumental)", "artist": "甲歌手"}, {"id": "online:youtube:x2", "title": "夜の歌", "artist": "同名的别人"},
             {"id": "online:youtube:x3", "title": "朝の歌", "artist": "甲歌手"}]
    gw = Gateway(wrong + [hit])
    song = {"id": "L1", "title": "夜の歌 (Cover)", "artist": "甲歌手"}
    assert await music_feedback.listen_on_ytm(pool, gw, "L1", song) is True
    assert gw.calls == [("search", "夜の歌 甲歌手", "youtube"), ("POST", "/ytm-history", {"id": "vidA"})] and gw.closed
    again = Gateway()
    assert await music_feedback.listen_on_ytm(pool, again, "L1", song) is True
    assert again.calls == [("POST", "/ytm-history", {"id": "vidA"})]                    # 第二次不再找
    none = Gateway(wrong)
    other = {"id": "L2", "title": "昼の歌", "artist": "甲歌手"}
    assert await music_feedback.listen_on_ytm(pool, none, "L2", other) is False and [c[0] for c in none.calls] == ["search"]
    quiet = Gateway([hit])
    assert await music_feedback.listen_on_ytm(pool, quiet, "L2", other) is False and quiet.calls == []      # 没找到的记着，短期内不再找
    # 回归（2026-12-06）：网易云、QQ 来源的歌听完没进 YTM 收听记录；现在同样先找 YTM 上的同一首再记
    ne = Gateway([hit])
    assert await music_feedback.listen_on_ytm(pool, ne, "online:netease:123", {"title": "夜の歌", "artist": "甲歌手", "duration": 200}) is True
    assert ne.calls == [("search", "夜の歌 甲歌手", "youtube"), ("POST", "/ytm-history", {"id": "vidA"})]
    yt = Gateway()
    assert await music_feedback.listen_on_ytm(pool, yt, "online:youtube:vidZ", {}) is True and yt.calls == [("POST", "/ytm-history", {"id": "vidZ"})]
    blind = Gateway([hit])
    assert await music_feedback.listen_on_ytm(pool, blind, "online:qq:abc", {}) is False and blind.calls == []      # 不知道歌名不去找


@pytest.mark.asyncio(loop_scope="session")
async def test_library_star_syncs_like_and_unlike_to_ytm_and_reuses_mapping(pool, clean):
    hit = {"id": "online:youtube:vidStar", "title": "【歌ってみた】夜の歌 covered by 甲歌手", "artist": "甲歌手 Official"}
    song = {"id": "L99", "title": "夜の歌 (Cover)", "artist": "甲歌手"}

    gw_like = Gateway([hit])
    assert await music_feedback.library_star(pool, gw_like, song, True) is True
    assert gw_like.calls == [("search", "夜の歌 甲歌手", "youtube"), ("POST", "/ytm-like", {"id": "vidStar", "liked": True})] and gw_like.closed

    gw_unlike = Gateway()
    assert await music_feedback.library_star(pool, gw_unlike, song, False) is True
    assert gw_unlike.calls == [("POST", "/ytm-like", {"id": "vidStar", "liked": False})] and gw_unlike.closed

    class FailingGateway(Gateway):
        async def _call(self, method, path, **kw):
            raise music_online.OnlineMusicError("未连接 YouTube Music", 401)

    gw_fail = FailingGateway()
    assert await music_feedback.library_star(pool, gw_fail, song, True) is False and gw_fail.closed

    gw_miss = Gateway([])
    assert await music_feedback.library_star(pool, gw_miss, {"id": "L100", "title": "不存在的歌", "artist": "乙歌手"}, True) is False and gw_miss.closed


@pytest.mark.asyncio(loop_scope="session")
async def test_avoid_marks_dislike_on_netease_and_thumbs_down_on_ytm(pool, clean):
    """「以后少放这首」：网易云标不喜欢，YouTube Music 点踩（取消就撤回），曲库的歌找到 YTM 上同一首再点踩。YTM 电台据此少放。"""
    gw = Gateway()
    assert await music_feedback.avoid_on_platform(gw, "online:netease:123") is True
    assert gw.calls == [("POST", "/cloud-trash", {"id": "123"})] and gw.closed
    yt = Gateway()
    assert await music_feedback.avoid_on_platform(yt, "online:youtube:vid1") is True
    assert yt.calls == [("POST", "/ytm-like", {"id": "vid1", "liked": False, "disliked": True})] and yt.closed
    undo = Gateway()
    assert await music_feedback.avoid_on_platform(undo, "online:youtube:vid1", on=False) is True
    assert undo.calls == [("POST", "/ytm-like", {"id": "vid1", "liked": False, "disliked": False})]
    lib = Gateway([{"id": "online:youtube:vidLib", "title": "夜の歌", "artist": "甲歌手"}])
    assert await music_feedback.avoid_on_platform(lib, "L77", pool=pool, song={"title": "夜の歌", "artist": "甲歌手"}) is True
    assert lib.calls[-1] == ("POST", "/ytm-like", {"id": "vidLib", "liked": False, "disliked": True})
    kuwo = Gateway()
    assert await music_feedback.avoid_on_platform(kuwo, "online:kuwo:9") is False and kuwo.calls == [] and kuwo.closed


def test_clean_labels_keep_ordinary_titles():
    assert music_feedback.clean_labels("夜の歌", "甲歌手") == ("夜の歌", "甲歌手", False)
    assert music_feedback.clean_labels("夜の歌 (Cover)", "甲歌手") == ("夜の歌 (Cover)", "甲歌手", False)
    assert music_feedback.clean_labels("光 / Hikari", "宇多田ヒカル") == ("光 / Hikari", "宇多田ヒカル", False)
    # 支持直接复用缓存的模型清洗结果，并走统一翻唱标注格式
    cached = {"title": "Prema", "performer": "理芽 Official", "origin": "藤井風", "cover": True, "by": "model"}
    assert music_feedback.clean_labels("raw", "理芽", clean=cached) == ("Prema (原唱: 藤井風) (Cover)", "理芽", True)
    assert isinstance(music.online_ref("online:youtube:vid1"), str)
    # 负缓存缩短为 1-3 天，不再锁死 30 天
    assert 1 <= music_feedback.MAP_RETRY_DAYS <= 3


def test_duplicate_error_prefers_structured_fields_with_409_fallback():
    class StructuredDup(Exception):
        code = "already_exists"

    assert music_feedback._is_duplicate_error(StructuredDup("conflict")) is True
    assert music_feedback._is_duplicate_error(music_online.OnlineMusicError("曲库已有同名同歌手", 409)) is True
    assert music_feedback._is_duplicate_error(music_online.OnlineMusicError("入库服务满了", 409)) is False


@pytest.mark.asyncio
async def test_like_ingest_forgets_match_cache_after_star_or_submit():
    class FakeConn:
        async def fetchrow(self, *a, **kw):
            return None

        async def execute(self, *a, **kw):
            return None

    idx = music_match.Index([{"id": "L1", "title": "夜の歌", "artist": "甲歌手"}])
    music_match._CACHE[("db", "u")] = (999999999.0, idx)
    out = await music_feedback.like_ingest(FakeConn(), Gateway(), Library(), "owner", "online:netease:1", True,
                                           title="夜の歌", artist="甲歌手", index=idx)
    assert out == {"state": "in_library", "libraryId": "L1"}
    assert music_match._CACHE == {}

    music_match._CACHE[("db", "u")] = (999999999.0, idx)
    out2 = await music_feedback.like_ingest(FakeConn(), Gateway(), Library(), "owner", "online:netease:2", True,
                                            title="新歌", artist="乙歌手", index=idx)
    assert out2 == {"state": "submitted"}
    assert music_match._CACHE == {}
