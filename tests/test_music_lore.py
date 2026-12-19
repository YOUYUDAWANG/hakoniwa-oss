"""听歌时查得到出处的背景资料（2026-11-11，第三版第 5 块）。

联网部分全用 httpx.MockTransport：维基百科（日中英）、Bangumi、VocaDB 命中；标题或歌手对不上的丢掉；带出处和网址；缓存。
"""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone

import httpx
import pytest
import pytest_asyncio

from hakoniwa import music_lore as ml

TITLE, ARTIST, ALBUM = "青春コンプレックス", "結束バンド", "結束バンド"


def page(pid, title, extract, lang="ja"):
    return {"pageid": pid, "title": title, "index": pid, "extract": extract, "fullurl": f"https://{lang}.wikipedia.org/wiki/{title}"}


JA_PAGES = [
    page(1, "青春コンプレックス (他のバンドの曲)", "「青春コンプレックス」は、別のバンドが歌う楽曲。"),     # 歌名同じで歌手違い：丢掉
    page(2, "青春コンプレックス", "「青春コンプレックス」は、結束バンドの1stシングル。アニメ『ぼっち・ざ・ろっく!』のオープニングテーマ。"),
    page(3, "結束バンド (アルバム)", "『結束バンド』は、結束バンドの1stアルバム。2022年12月28日発売。"),
    page(4, "結束バンド", "結束バンドは、アニメ『ぼっち・ざ・ろっく!』に登場する4人組のバンド。"),
    page(5, "ぼっち・ざ・ろっく!", "『ぼっち・ざ・ろっく!』は、はまじあきによる漫画。"),                  # 无关
]
SONG_FULL = ("「青春コンプレックス」は、結束バンドの1stシングル。\n\n== 制作背景 ==\n作詞はクリタミノリ、作曲は廣晃。ギターのリフから作られた。\n\n"
             "== 収録アルバム ==\n1stアルバムに収録。\n\n== 脚注 ==\nref")


class Net:
    """联网的假世界：记下每次请求，按来源给回话。"""

    def __init__(self, *, wiki=None, bgm=None, voca=None, fail=()):
        self.calls: list[str] = []
        self.wiki = wiki if wiki is not None else {"ja": JA_PAGES}
        self.bgm = bgm if bgm is not None else []
        self.voca = voca if voca is not None else []
        self.fail = set(fail)

    def handler(self, req: httpx.Request) -> httpx.Response:
        host = req.url.host
        assert "mzh.moegirl" not in host and "moegirl" not in host        # 不依赖萌娘（机房 IP 会 403）
        assert "HakoniwaNijika" in req.headers["user-agent"]                 # 合规 User-Agent
        self.calls.append(host)
        if host in self.fail:
            return httpx.Response(500, json={})
        if host.endswith("wikipedia.org"):
            lang, q = host.split(".")[0], dict(req.url.params)
            assert req.url.path == "/w/api.php"
            if "pageids" in q:
                return httpx.Response(200, json={"query": {"pages": [{"pageid": int(q["pageids"]), "title": "x", "extract": SONG_FULL}]}})
            search = q["gsrsearch"]
            pages = self.wiki.get(lang, [])
            if search == ARTIST:
                pages = [p for p in pages if p["title"].startswith("結束バンド")]        # 搜歌手名：歌手页和专辑页
            return httpx.Response(200, json={"query": {"pages": pages}} if pages else {"batchcomplete": True})
        if host == "api.bgm.tv":
            assert req.method == "POST" and req.url.path == "/v0/search/subjects" and json.loads(req.content)["filter"] == {"type": [3]}
            return httpx.Response(200, json={"total": len(self.bgm), "data": self.bgm})
        if host == "vocadb.net":
            assert req.url.path == "/api/songs"
            return httpx.Response(200, json={"items": self.voca})
        raise AssertionError(f"没想到会连这里：{host}")


def bgm_subject(sid, name, artist, summary="", date="2022-12-28"):
    return {"id": sid, "name": name, "name_cn": "", "summary": summary, "date": date,
            "infobox": [{"key": "艺术家", "value": artist}, {"key": "厂牌", "value": [{"v": "Aniplex"}]}, {"key": "别名", "value": "Seishun Complex"}]}


def run(net):
    return ml.fetch(TITLE, ARTIST, ALBUM, transport=httpx.MockTransport(net.handler))


@pytest_asyncio.fixture(loop_scope="session")
async def fresh(pool, clean):
    async with pool.acquire() as c:
        await c.execute("DELETE FROM music_song_notes")
        await c.execute("DELETE FROM music_lore_cache")


def test_same_song_different_versions_share_a_key():
    k = ml.song_key("青春コンプレックス", "結束バンド")
    assert k == ml.song_key("青春コンプレックス (TV size)", "結束バンド") == ml.song_key("青春コンプレックス - 2023 Remaster", "結束バンド feat. 誰か")
    assert k == ml.song_key("青春コンプレックス（Live）", "結束バンド") == ml.song_key("青春コンプレックス【アニメver.】", " 結束バンド ")
    assert ml.song_key("Lemon", "米津玄師") == ml.song_key("LEMON (Instrumental)", "米津玄師") == ml.song_key("Lemon  ", "米津 玄師")
    assert ml.song_key("Lemon", "米津玄師") != ml.song_key("Lemon", "別の人")           # 同名不同歌手不是同一首
    assert ml.song_key("Lemon (Lemon)", "A") != ml.song_key("Lemon", "A")               # 括号里不是版本说明就保留
    assert ml.song_key("Re:Re:", "ASIAN KUNG-FU GENERATION") != ml.song_key("Re", "ASIAN KUNG-FU GENERATION")


@pytest.mark.asyncio(loop_scope="session")
async def test_wikipedia_hits_song_album_artist_with_sections_and_filters_wrong_ones():
    net = Net()
    got = await run(net)
    texts = [f["text"] for f in got["facts"]]
    assert any("1stシングル" in t and "オープニングテーマ" in t for t in texts)                     # 歌曲页摘要
    assert any(t.startswith("〔制作背景〕") and "廣晃" in t for t in texts)                          # 章节
    assert not any("脚注" in t or "ref" == t for t in texts)                                       # 不相关章节不要
    assert any(t.startswith("所在专辑：") and "1stアルバム" in t for t in texts)                    # 收录专辑页
    assert any(t.startswith("关于歌手：") and "4人組のバンド" in t for t in texts)                   # 歌手页
    assert not any("別のバンド" in t or "はまじあき" in t for t in texts)                           # 歌手对不上、无关页面全被过滤
    for f in got["facts"]:
        assert f["source"].startswith("日语维基百科《") and f["url"].startswith("https://ja.wikipedia.org/wiki/")
    assert {s["url"] for s in got["sources"]} == {f["url"] for f in got["facts"]}
    assert set(net.calls) >= {"ja.wikipedia.org", "zh.wikipedia.org", "en.wikipedia.org", "api.bgm.tv", "vocadb.net"} and got["errors"] == []


@pytest.mark.asyncio(loop_scope="session")
async def test_chinese_and_english_wikipedia_are_labelled_by_language():
    zh = [page(1, "青春Complex", "《青春Complex》是结束乐队的单曲。", "zh")]
    zh[0]["title"] = "青春コンプレックス"
    en = [page(1, "Seishun Complex", "x", "en")]
    got = await run(Net(wiki={"zh": zh, "en": en}))
    assert [f["source"] for f in got["facts"]] == []                    # 中文页标题对上了但摘要里没有歌手：不采用；英文标题对不上
    zh[0]["extract"] = "《青春コンプレックス》是結束バンド的单曲。"
    got = await run(Net(wiki={"zh": zh}))
    assert [f["source"] for f in got["facts"]][:1] == ["中文维基百科《青春コンプレックス》"]


@pytest.mark.asyncio(loop_scope="session")
async def test_bangumi_hit_and_mismatch_filter():
    ok = bgm_subject(10, "青春コンプレックス", "結束バンド", "TV动画《孤独摇滚！》片头曲单曲。")
    wrong_artist = bgm_subject(11, "青春コンプレックス", "别的乐队", "同名但不是这一首。")
    wrong_title = bgm_subject(12, "完全无关的专辑", "結束バンド", "歌手对但标题对不上。")
    got = await run(Net(wiki={}, bgm=[wrong_artist, wrong_title, ok]))
    assert {f["url"] for f in got["facts"]} == {"https://bgm.tv/subject/10"}
    texts = [f["text"] for f in got["facts"]]
    assert "条目：发售日期 2022-12-28；厂牌 Aniplex；艺术家 結束バンド" in texts
    assert any("片头曲单曲" in t for t in texts) and all(f["source"].startswith("Bangumi 番组计划《") for f in got["facts"])
    # 专辑条目：歌名对不上，但专辑名和歌手对得上，标成收录专辑
    album = bgm_subject(13, "結束バンド", "結束バンド", "1st 专辑。")
    got = await run(Net(wiki={}, bgm=[album]))
    assert got["facts"] and got["facts"][0]["about"] == "album" and got["facts"][0]["text"].startswith("收录专辑条目：")


@pytest.mark.asyncio(loop_scope="session")
async def test_vocadb_hit_artist_check_and_mismatch_filter():
    miku = {"id": 7, "name": "千本桜", "defaultName": "千本桜", "artistString": "黒うさP feat. 初音ミク", "publishDate": "2011-09-17T00:00:00Z", "songType": "Original",
            "favoritedTimes": 12345, "names": [{"language": "English", "value": "Senbonzakura"}],
            "artists": [{"name": "黒うさP", "categories": "Producer", "isSupport": False, "artist": {"name": "黒うさP", "additionalNames": "Kurousa-P", "artistType": "Producer"}},
                        {"name": "初音ミク", "categories": "Vocalist", "isSupport": False, "artist": {"name": "初音ミク", "additionalNames": "Hatsune Miku", "artistType": "Vocaloid"}}],
            "albums": [{"id": 1, "name": "ONE OFF MIND"}]}
    other = {**miku, "id": 8, "artistString": "別人P", "artists": [{"name": "別人P", "categories": "Producer", "artist": {"name": "別人P"}}]}
    got = await ml.fetch("千本桜", "黒うさP", "", transport=httpx.MockTransport(Net(wiki={}, voca=[other, miku]).handler))
    assert len(got["facts"]) == 1 and got["facts"][0]["url"] == "https://vocadb.net/S/7" and got["facts"][0]["source"] == "VocaDB《千本桜》"
    t = got["facts"][0]["text"]
    assert "发布日期 2011-09-17" in t and "制作 黒うさP" in t and "演唱 初音ミク" in t and "《ONE OFF MIND》" in t and "12345 人收藏" in t
    # 英文名也能对上，歌手名别名也算
    got = await ml.fetch("Senbonzakura", "Kurousa-P", "", transport=httpx.MockTransport(Net(wiki={}, voca=[miku]).handler))
    assert len(got["facts"]) == 1
    got = await ml.fetch("千本桜", "完全不是的人", "", transport=httpx.MockTransport(Net(wiki={}, voca=[miku]).handler))
    assert got["facts"] == []                                                                    # 歌手对不上就不采用


@pytest.mark.asyncio(loop_scope="session")
async def test_one_source_down_does_not_hide_the_others():
    got = await run(Net(fail={"ja.wikipedia.org", "api.bgm.tv"}, wiki={"ja": JA_PAGES}, voca=[]))
    assert got["facts"] == [] and sorted(e.split("：")[0] for e in got["errors"]) == ["Bangumi 番组计划", "日语维基百科"]
    got = await run(Net(fail={"api.bgm.tv"}, wiki={"ja": JA_PAGES}))
    assert got["facts"] and got["errors"] == ["Bangumi 番组计划：HTTPStatusError"]


@pytest.mark.asyncio(loop_scope="session")
async def test_lookup_caches_same_song_across_versions_and_expires(pool, fresh):
    net = Net()
    tr = httpx.MockTransport(net.handler)
    now = datetime(2026, 11, 11, 12, 0, tzinfo=timezone.utc)
    first = await ml.lookup(pool, TITLE, ARTIST, ALBUM, transport=tr, now=now)
    assert first["found"] and first["cached"] is False
    n = len(net.calls)
    again = await ml.lookup(pool, "青春コンプレックス (TV size)", "結束バンド feat. 誰か", ALBUM, transport=tr, now=now + timedelta(days=20))
    assert again["cached"] is True and len(net.calls) == n and again["facts"] == first["facts"] and again["key"] == first["key"]
    async with pool.acquire() as c:
        row = await c.fetchrow("SELECT song_key, title, artist, facts, sources FROM music_lore_cache")
    assert row["song_key"] == ml.song_key(TITLE, ARTIST) and row["facts"] == first["facts"] and row["sources"] == first["sources"]
    assert (await ml.lookup(pool, TITLE, ARTIST, ALBUM, transport=tr, now=now + timedelta(days=31)))["cached"] is False       # 30 天后重查
    assert len(net.calls) > n
    cached_only = await ml.cached(pool, TITLE, ARTIST, now=datetime.now(timezone.utc))
    assert cached_only is None or cached_only["cached"]                                                                      # 只看缓存的入口不联网
    text = ml.render(first)
    assert "（出处：日语维基百科《青春コンプレックス》 https://ja.wikipedia.org/wiki/青春コンプレックス）" in text


@pytest.mark.asyncio(loop_scope="session")
async def test_nothing_found_is_cached_briefly_but_all_down_is_not_cached(pool, fresh):
    now = datetime(2026, 11, 11, 12, 0, tzinfo=timezone.utc)
    empty = Net(wiki={})
    tr = httpx.MockTransport(empty.handler)
    r = await ml.lookup(pool, "没有资料的歌", "没人知道", transport=tr, now=now)
    assert r["found"] is False and r["facts"] == [] and r["errors"] == []
    n = len(empty.calls)
    assert ml.TTL_EMPTY == timedelta(hours=6)
    assert (await ml.lookup(pool, "没有资料的歌", "没人知道", transport=tr, now=now + timedelta(hours=2)))["cached"] is True and len(empty.calls) == n
    assert (await ml.lookup(pool, "没有资料的歌", "没人知道", transport=tr, now=now + timedelta(hours=7)))["cached"] is False   # 没查到的只缓存 6 小时
    down = Net(fail={"ja.wikipedia.org", "zh.wikipedia.org", "en.wikipedia.org", "api.bgm.tv", "vocadb.net"})
    r = await ml.lookup(pool, "另一首", "另一个人", transport=httpx.MockTransport(down.handler), now=now)
    assert r["found"] is False and len(r["errors"]) == 5
    async with pool.acquire() as c:
        assert await c.fetchval("SELECT count(*) FROM music_lore_cache WHERE song_key=$1", ml.song_key("另一首", "另一个人")) == 0   # 全连不上不当成「没有」


@pytest.mark.asyncio(loop_scope="session")
async def test_title_only_query_needs_a_song_page():
    pages = [page(1, "青春コンプレックス", "青春コンプレックスは、結束バンドの楽曲。"), page(2, "春の歌", "春の歌は、ある町の名前。")]
    got = await ml.fetch(TITLE, "", "", transport=httpx.MockTransport(Net(wiki={"ja": pages}).handler))
    assert any("楽曲" in f["text"] for f in got["facts"])
    pages = [page(1, "青春コンプレックス", "青春コンプレックスは、1990年に建てられた建物。")]                  # 没给歌手，页面也不是歌：不采用
    assert (await ml.fetch(TITLE, "", "", transport=httpx.MockTransport(Net(wiki={"ja": pages}).handler)))["facts"] == []


@pytest.mark.asyncio(loop_scope="session")
async def test_without_artist_still_queries_all_sources_and_marks_title_only():
    """没给歌手时也可查维基 / Bangumi / VocaDB，并统一标 title_only=True 提醒模型核对；给了歌手时歌手对不上的仍过滤。"""
    miku = {"id": 7, "name": "Lemon", "defaultName": "Lemon", "artistString": "某V家P", "publishDate": "2015-01-01T00:00:00Z", "songType": "Original",
            "artists": [{"name": "某V家P", "categories": "Producer", "artist": {"name": "某V家P"}}]}
    same_name = bgm_subject(21, "Lemon", "另一位歌手", "同名但不是米津的那首。")
    net = Net(wiki={"ja": [page(1, "Lemon (米津玄師の曲)", "「Lemon」は、米津玄師の楽曲。")]}, bgm=[same_name], voca=[miku])
    got = await ml.fetch("Lemon", "", "", transport=httpx.MockTransport(net.handler))
    assert got["title_only"] is True and "api.bgm.tv" in net.calls and "vocadb.net" in net.calls
    assert "日语维基百科《Lemon (米津玄師の曲)》" in {f["source"] for f in got["facts"]}
    assert any("https://bgm.tv/subject/21" == f["url"] for f in got["facts"])
    assert any("https://vocadb.net/S/7" == f["url"] for f in got["facts"])
    text = ml.render(got)
    assert text.startswith("（注意：没给歌手，只对上了歌名，可能是同名的另一首") and "米津玄師の楽曲" in text
    # 给了歌手，歌手对不上的同名条目仍过滤
    got = await ml.fetch("Lemon", "米津玄師", "", transport=httpx.MockTransport(Net(wiki={}, bgm=[same_name], voca=[miku]).handler))
    assert got["facts"] == [] and got["title_only"] is False
    # 副标题容错与合唱歌手拆分
    sub_page = [page(9, "青春コンプレックス 〜TV动画版〜", "「青春コンプレックス」は、結束バンドの楽曲。")]
    sub_got = await ml.fetch("青春コンプレックス", "結束バンド / 喜多郁代", "", transport=httpx.MockTransport(Net(wiki={"ja": sub_page}).handler))
    assert sub_got["facts"] and "結束バンドの楽曲" in sub_got["facts"][0]["text"]


@pytest.mark.asyncio
async def test_character_and_artist_search_hits_persons_vocadb_and_filters_svg():
    """花譜 / 理芽 等虚拟歌手在 Bangumi persons 与 VocaDB/UtaiteDB 里，且精确名必须排在单字路人前，维基 SVG 占位图被滤除。"""
    def handler(req: httpx.Request) -> httpx.Response:
        if req.url.host == "api.bgm.tv" and req.url.path == "/v0/search/characters":
            return httpx.Response(200, json={"data": [
                {"id": 1, "name": "花", "name_cn": "", "summary": "无关路人", "images": {"large": "https://img.test/hana.jpg"}},
            ]})
        if req.url.host == "api.bgm.tv" and req.url.path == "/v0/search/persons":
            return httpx.Response(200, json={"data": [
                {"id": 34900, "name": "花譜", "career": ["artist"], "summary": "虚拟歌手", "images": {"large": "https://img.test/kaf_bgm.jpg"}},
                {"id": 999, "name": "政治家", "career": ["politician"], "summary": "非艺人", "images": {"large": "https://img.test/pol.jpg"}},
            ]})
        if req.url.host == "vocadb.net" and req.url.path == "/api/artists":
            return httpx.Response(200, json={"items": [{
                "id": 83929, "defaultName": "花譜", "additionalNames": "KAF", "artistType": "OtherVocalist",
                "description": "神椿所属。", "mainPicture": {"urlOriginal": "https://static.vocadb.net/img/Artist/mainOrig/83929.jpg"},
                "webLinks": [{"category": "Official", "description": "官网", "url": "https://kamitsubaki.jp/artist/kaf/", "disabled": False}],
            }]})
        if req.url.host == "utaitedb.net" and req.url.path == "/api/artists":
            return httpx.Response(200, json={"items": []})
        if req.url.host.endswith("wikipedia.org"):
            return httpx.Response(200, json={"query": {"pages": [{
                "pageid": 5, "title": "花譜", "extract": "日本のバーチャルシンガー。",
                "fullurl": "https://ja.wikipedia.org/wiki/%E8%8A%B1%E8%AD%9C",
                "original": {"source": "https://upload.wikimedia.org/wikipedia/commons/1/1b/Gthumb.svg?x=1"},
            }]}})
        return httpx.Response(404)

    res = await ml.search_media_and_refs("花譜", kind="character", transport=httpx.MockTransport(handler))
    names = [it["name"] for it in res["items"]]
    assert names[0] == "花譜" and "花" in names
    assert not hasattr(ml, "_PERSON_OK_CAREERS")   # 已去掉 4 职业窄白名单
    urls = [im["url"] for im in res["images"]]
    assert "https://static.vocadb.net/img/Artist/mainOrig/83929.jpg" not in urls  # VocaDB 歌手方形社交头像不充当全身立绘
    assert any(w["url"] == "https://kamitsubaki.jp/artist/kaf/" for w in res["items"][0].get("web_links", []))
    assert "https://img.test/kaf_bgm.jpg" in urls
    assert not any("Gthumb.svg" in u for u in urls)


@pytest.mark.asyncio
async def test_search_public_web_and_read_public_page_images():
    next_payload = {
        "props": {"pageProps": {"initialProps": {"pageData": {"algos": [
            {"title": "<b>花譜</b>｜KAMITSUBAKI", "url": "https://kamitsubaki.jp/artist/kaf/", "description": "公式页"},
            {"title": "Yahoo内部", "url": "https://search.yahoo.co.jp/x", "description": "skip"},
        ]}}}},
    }
    html_page = (
        '<html><head><title>花譜 | KAMITSUBAKI</title><meta property="og:image" content="https://kamitsubaki.jp/og.jpg"></head>'
        '<body><img src="/assets/img/common/footer_logo_kamitsubaki.svg" width="118" height="129">'
        '<img src="https://kamitsubaki.jp/wp-content/uploads/KAF_Visual.jpg" alt="花譜 主视觉">'
        '<img data-src="https://kamitsubaki.jp/wp-content/uploads/KAF_icon.png" width="32" height="32">'
        '<img srcset="/img/kaf_small.png 300w, /img/kaf_hd.png 1200w" alt="高清立绘"></body></html>'
    )

    def handler(req: httpx.Request) -> httpx.Response:
        if req.url.host == "search.yahoo.co.jp":
            return httpx.Response(200, text=f'<html><script id="__NEXT_DATA__" type="application/json">{json.dumps(next_payload)}</script></html>')
        if req.url.host == "kamitsubaki.jp":
            return httpx.Response(200, text=html_page)
        if req.url.host == "gated.example":
            return httpx.Response(403, text="cf-turnstile")
        return httpx.Response(404)

    tr = httpx.MockTransport(handler)
    web = await ml.search_public_web("花譜 公式", transport=tr)
    assert web["ok"] is True and web["source"] == "yahoo_jp"
    assert len(web["results"]) == 1 and web["results"][0]["url"] == "https://kamitsubaki.jp/artist/kaf/"
    assert web["results"][0]["title"] == "花譜｜KAMITSUBAKI"

    page_res = await ml.read_public_page("https://kamitsubaki.jp/artist/kaf/", transport=tr)
    assert page_res["ok"] is True
    img_urls = [x["url"] for x in page_res["images"]]
    assert "https://kamitsubaki.jp/wp-content/uploads/KAF_Visual.jpg" in img_urls
    assert "https://kamitsubaki.jp/img/kaf_hd.png" in img_urls
    assert not any("footer_logo" in u or "KAF_icon.png" in u for u in img_urls)

    def yahoo_blocked_bing_ok(req: httpx.Request) -> httpx.Response:
        if req.url.host == "search.yahoo.co.jp":
            return httpx.Response(403, text="cf-turnstile")
        if req.url.host == "www.bing.com":
            return httpx.Response(200, text='<ul><li class="b_algo"><h2><a href="https://kamitsubaki.jp/artist/rim/">理芽 Official</a></h2><p>KAMITSUBAKI STUDIO</p></li></ul>')
        return httpx.Response(404)

    bing = await ml.search_public_web("理芽 公式", transport=httpx.MockTransport(yahoo_blocked_bing_ok))
    assert bing["ok"] is True and bing["source"] == "bing"
    assert bing["results"][0]["url"] == "https://kamitsubaki.jp/artist/rim/"
