"""听歌时聊这首歌（2026-11-11，第三版第 5 块）：歌的全貌、他说过的话加密记住、对话里随时带着正在放的歌、查背景和记原话的工具、
「前前后后听了很多次」这个开口时机。"""

from __future__ import annotations

import json
import uuid
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import httpx
import pytest
import pytest_asyncio

from hakoniwa import music_control, music_lore, music_say, music_talk as mt, offers, server
from hakoniwa.seal import Sealer, SealError

from test_butler import FakeLLM, make_brain
from test_music import PASSWORD, client  # noqa: F401
from test_music_history import add, play
from test_music_lore import Net
from test_music_picks import Model

O = "owner:t"
TOKYO = ZoneInfo("Asia/Tokyo")
SONG = {"id": "so1", "title": "青春コンプレックス", "artist": "結束バンド", "album": "結束バンド"}


@pytest_asyncio.fixture(loop_scope="session")
async def fresh(pool, clean):
    async with pool.acquire() as c:
        for t in ("music_song_notes", "music_lore_cache"):
            await c.execute(f"DELETE FROM {t}")


@pytest.fixture
def sealer(settings):
    return Sealer(settings.seal_key.get_secret_value())


async def playing(conn, enabled, song=SONG, owner=O, status="playing"):
    await music_control.heartbeat(conn, str(uuid.uuid4()), owner, {"revision": 1, "status": status, "song": song}, enabled)


@pytest.mark.asyncio(loop_scope="session")
async def test_notes_are_sealed_verbatim_deduped_and_shared_by_versions(pool, fresh, sealer):
    quote = "前奏的吉他一出来我就起鸡皮疙瘩"
    async with pool.acquire() as c:
        a = await mt.remember_note(c, sealer, O, SONG, quote)
        live = {"id": "so1-live", "title": "青春コンプレックス (Live)", "artist": "結束バンド"}
        b = await mt.remember_note(c, sealer, O, live, "副歌的鼓很爽")
        again = await mt.remember_note(c, sealer, O, live, quote)             # 同一句话换个版本再说：还是同一首，不重复记
        assert a["duplicate"] is False and b["duplicate"] is False and again == {"id": a["id"], "duplicate": True}
        raw = await c.fetch("SELECT song_key, song_id, title, artist, quote FROM music_song_notes ORDER BY id")
        assert len(raw) == 2 and {r["song_key"] for r in raw} == {music_lore.song_key("青春コンプレックス", "結束バンド")}
        assert all(r["quote"].startswith("enc:v1:") for r in raw) and all("吉他" not in r["quote"] and "鼓" not in r["quote"] for r in raw)    # 库里是密文
        assert [r["title"] for r in raw] == ["青春コンプレックス", "青春コンプレックス (Live)"] and raw[1]["song_id"] == "so1-live"
        got = await mt.notes(c, sealer, O, "青春コンプレックス", "結束バンド feat. 谁")
        assert [n["quote"] for n in got] == ["副歌的鼓很爽", quote]                # 新的在前，逐字
        assert await mt.notes(c, sealer, O, "别的歌", "結束バンド") == [] and await mt.notes(c, sealer, "owner:other", "青春コンプレックス", "結束バンド") == []
        with pytest.raises(ValueError):
            await mt.remember_note(c, sealer, O, SONG, "   ")
        with pytest.raises(ValueError):
            await mt.remember_note(c, sealer, O, {"title": ""}, "x")
        with pytest.raises(SealError):                                             # 没配密钥不存明文
            await mt.remember_note(c, Sealer(""), O, SONG, "新的话")
        assert await c.fetchval("SELECT count(*) FROM music_song_notes") == 2
        block = await mt.notes_block(c, sealer, O, TOKYO)
    assert "《青春コンプレックス (Live)》結束バンド：「副歌的鼓很爽」" in block and f"「{quote}」" in block


@pytest.mark.asyncio(loop_scope="session")
async def test_context_collects_stats_notes_her_lines_lore_and_lyrics(pool, fresh, sealer):
    now = datetime.now(timezone.utc)
    evening = (now - timedelta(days=1)).astimezone(TOKYO).replace(hour=21, minute=0).astimezone(timezone.utc)
    async with pool.acquire() as c:
        for i in range(3):
            await add(c, "結束バンド", "青春コンプレックス", "finished", 200, evening - timedelta(days=20 + i), song_id="so1")
        await add(c, "結束バンド", "青春コンプレックス (TV size)", "finished", 90, evening, song_id="so1-tv")      # 另一个版本，算同一首
        await add(c, "結束バンド", "青春コンプレックス", "skipped", 5, evening, song_id="so1")
        await add(c, "別のバンド", "青春コンプレックス", "finished", 200, evening, song_id="other")                 # 同名不同歌手，不算
        await mt.remember_note(c, sealer, O, SONG, "前奏的吉他一出来我就起鸡皮疙瘩")
        await offers.log(c, O, offers.offer("music.about", "这段前奏的木吉他很干净。"), song_id="so1-tv")
        await offers.log(c, O, offers.offer("music.about", "别的歌的话"), song_id="zzz")
        await c.execute("INSERT INTO music_lyrics_cache(song_id, synced, lines, source, expires_at) VALUES ('so1', true, $1, 'x', now() + interval '1 day')",
                        [{"t": 0, "text": "ああ 青い春", "sub": "啊 青涩的春天"}, {"t": 1000, "text": "走り出す"}])
        await c.execute("INSERT INTO music_lore_cache(song_key, title, artist, facts, sources) VALUES ($1,'青春コンプレックス','結束バンド',$2,'[]')",
                        music_lore.song_key("青春コンプレックス", "結束バンド"),
                        [{"text": "1stシングル。", "source": "日语维基百科《青春コンプレックス》", "url": "https://ja.wikipedia.org/wiki/x", "about": "song"}])
        ctx = await mt.context(c, sealer, O, SONG | {"playing": True}, TOKYO, library_song={"playCount": 12, "starred": True, "album": "結束バンド", "year": 2022, "genre": "Rock"})
    st = ctx["stats"]
    assert (st["plays"], st["finished"], st["skipped"], st["plays_week"]) == (5, 4, 1, 2) and st["usual_time"] == "晚上" and st["ids"] == ["so1", "so1-tv"]
    assert st["first_heard"] == (evening - timedelta(days=22)).astimezone(TOKYO).date().isoformat() and st["library_plays"] == 12 and st["starred"] is True
    assert [x["line"] for x in ctx["said"]] == ["这段前奏的木吉他很干净。"] and [n["quote"] for n in ctx["notes"]] == ["前奏的吉他一出来我就起鸡皮疙瘩"]
    text = mt.render(ctx, TOKYO)
    for must in ("正在放：《青春コンプレックス》結束バンド（专辑《結束バンド》 · 2022 · Rock）", "他在箱庭里放过这首 5 次（听完 4、切掉 1），这周 2 次", "常在晚上听",
                 "曲库里所有设备合计播放 12 次，已收藏", "他以前说过的关于这首的原话", "「前奏的吉他一出来我就起鸡皮疙瘩」", "你以前对这首说过的话", "这段前奏的木吉他很干净。",
                 "1stシングル。（出处：日语维基百科《青春コンプレックス》 https://ja.wikipedia.org/wiki/x）", "ああ 青い春 / 啊 青涩的春天", "走り出す"):
        assert must in text, must
    assert "别的歌的话" not in text and "别のバンド" not in text
    async with pool.acquire() as c:
        bare = mt.render(await mt.context(c, sealer, O, {"id": "nope", "title": "没听过的歌", "artist": "某人"}, TOKYO), TOKYO)
    assert "他在箱庭里还没放过这首" in bare and "背景资料：没有查到可核对的" in bare and "music 工具 operation=lore" in bare and "原话" not in bare


@pytest.mark.asyncio(loop_scope="session")
async def test_current_song_is_known_even_when_cooperation_switch_is_off(pool, fresh, sealer):
    async with pool.acquire() as c:
        assert await mt.now_playing(c) is None and await mt.chat_block(c, sealer, TOKYO) == ""
        await playing(c, enabled=False)                                         # 「虹夏配合」关着
        np = await mt.now_playing(c)
        assert np and np["title"] == "青春コンプレックス" and np["playing"] is True and np["owner"] == O
        block = await mt.chat_block(c, sealer, TOKYO)
        assert "正在放：《青春コンプレックス》結束バンド" in block
        await playing(c, enabled=False, status="paused", song={"id": "so9", "title": "夜航星", "artist": "結束バンド"}, owner="owner:t2")
        assert "播放器停在：《夜航星》" in await mt.chat_block(c, sealer, TOKYO, owner="owner:t2")
        await c.execute("UPDATE music_sessions SET updated_at = now() - interval '40 seconds'")        # 播放器不再报告了：就是没在放
        assert await mt.now_playing(c) is None and await mt.chat_block(c, sealer, TOKYO) == ""


@pytest.mark.asyncio(loop_scope="session")
async def test_many_times_trigger_thresholds_and_not_repeated(pool, fresh):
    recent = datetime.now(timezone.utc)
    async with pool.acquire() as c:
        assert (await music_say.choose(c, O, "song", "old", {"playCount": 4, "title": "歌", "artist": "人"}, recent))[1] == "这首没什么特别的"
        kind, why, facts = await music_say.choose(c, O, "song", "old", {"playCount": 8, "title": "歌", "artist": "人"}, recent)         # 曲库 8 次
        assert kind == "music.many" and facts == {"曲库里所有设备合计播放": "8 次"}
        for i in range(5):                                                                                                                 # 箱庭里 5 次（含另一个版本）
            await add(c, "人", "另一首 (Live)" if i % 2 else "另一首", "partial", 100, recent - timedelta(days=i + 10), song_id=f"v{i}")
        kind, _, facts = await music_say.choose(c, O, "song", "v0", {"playCount": 1, "title": "另一首", "artist": "人"}, recent)
        assert kind == "music.many" and facts == {"曲库里所有设备合计播放": "1 次", "他在箱庭里放过": "5 次"}
        await c.execute("INSERT INTO settings(key, value, updated_by) VALUES ('music.many.library', '20', 't'), ('music.many.hakoniwa', '9', 't')")      # 阈值可调
        assert (await music_say.choose(c, O, "song", "old", {"playCount": 8, "title": "歌", "artist": "人"}, recent))[1] == "这首没什么特别的"
        assert (await music_say.choose(c, O, "song", "v0", {"playCount": 1, "title": "另一首", "artist": "人"}, recent))[1] == "这首没什么特别的"
        await c.execute("DELETE FROM settings")
        for _ in range(3):                                                                                                                 # 这周听完三次仍归「这周听完」
            await add(c, "人", "反复", "finished", 200, recent, song_id="rep")
        assert (await music_say.choose(c, O, "song", "rep", {"playCount": 30, "title": "反复", "artist": "人"}, recent))[0] == "music.repeat"
        await c.execute("INSERT INTO nijika_offers(owner, kind, song_id, line, shown_at) VALUES ($1,'music.many','old','x', now() - interval '12 days')", O)
        assert "30 天内已经说过" in (await music_say.choose(c, O, "song", "old", {"playCount": 8, "title": "歌", "artist": "人"}, recent))[1]   # 同一首隔 30 天才再说
        await c.execute("UPDATE nijika_offers SET shown_at = now() - interval '31 days'")
        assert (await music_say.choose(c, O, "song", "old", {"playCount": 8, "title": "歌", "artist": "人"}, datetime.now(timezone.utc)))[0] == "music.many"
        # 2026-11-23 解绑：不再有 10 分钟强制冷却，只保留用户显式静音
        await offers.log(c, O, offers.offer("music.first", "刚说过"), song_id="zzz")
        assert (await music_say.choose(c, O, "song", "old", {"playCount": 8, "title": "歌", "artist": "人"}, datetime.now(timezone.utc)))[0] == "music.many"
    assert "music.many" in offers.UNSOLICITED and "music.many" in offers.PACED


@pytest.mark.asyncio(loop_scope="session")
async def test_say_endpoint_many_uses_lore_notes_her_earlier_lines_and_longer_line(client, pool, fresh, monkeypatch):
    net = Net(wiki={"ja": __import__("test_music_lore").JA_PAGES})
    monkeypatch.setattr(server.state, "lore_transport", httpx.MockTransport(net.handler), raising=False)
    long_line = "我查了一下，" + "这首是动画片头曲，作词作曲的分工很有意思。" * 3          # 约 66 字，不会被截
    too_long = "很长的话。" * 60
    script = [{"line": long_line, "options": [{"label": "排专辑", "action": "music.queue_album"}]}, {"line": too_long, "options": []}]
    model = Model(lambda prompt: script.pop(0))
    monkeypatch.setattr(server.state, "llm_transport", httpx.MockTransport(model.handler), raising=False)
    client.post("/api/music/config", json={"user": "demo_user", "password": PASSWORD}, headers=client.h)
    client.post("/api/butler/config", json={"api_key": "sk-1", "model_deep": "m-deep", "model_fast": "m-fast", "enabled": True}, headers=client.h)
    say_song = lambda sid: client.post("/api/music/say", json={"trigger": "song", "song_id": sid}, headers=client.h)
    say_about = lambda sid: client.post("/api/music/say", json={"trigger": "about", "song_id": sid}, headers=client.h)
    # 2026-12-01 主动听歌小提案（song）已关闭，不再触发联网/模型；用户主动点「说说这首」（about）照常走 lore + 听歌记录 + 长度截断
    for i in range(5):
        assert client.post("/api/music/plays", json=play("so1", reason="closed", listened=60, position=60), headers=client.h).json()["outcome"] == "partial"
    assert say_song("so1").json() == {"offer": None, "reason": "听歌小提案已关闭"}
    assert model.requests == []
    async with pool.acquire() as c:
        owner = await c.fetchval("SELECT owner FROM music_plays LIMIT 1")
        await mt.remember_note(c, server.state.sealer, owner, SONG, "前奏的吉他一出来我就起鸡皮疙瘩")
        await c.execute("INSERT INTO nijika_offers(owner, kind, song_id, line, shown_at, outcome) VALUES ($1,'music.about','so1','这段前奏的木吉他很干净。', now() - interval '3 days', 'adopted')", owner)
    o = say_about("so1").json()["offer"]
    assert o["kind"] == "music.about" and o["line"] == long_line and o["mutable"] is False and o["options"] == []
    prompt = model.requests[-1]["messages"][-1]["content"]
    for must in ("「前奏的吉他一出来我就起鸡皮疙瘩」", "你以前对这首说过的话", "这段前奏的木吉他很干净。",
                 "（出处：日语维基百科《青春コンプレックス》 https://ja.wikipedia.org/wiki/青春コンプレックス）", "廣晃", "要说明是你的印象", "把 line 留空", f"不超过 {music_say.LINE_ASK} 个字"):
        assert must in prompt, must
    assert music_say.LINE_ASK > 60 and music_say.LINE_MAX >= 95
    async with pool.acquire() as c:
        assert await c.fetchval("SELECT count(*) FROM music_lore_cache") == 1                  # 查到的缓存了
    cut = say_about("so1b").json()["offer"]
    assert cut["kind"] == "music.about" and len(cut["line"]) <= music_say.LINE_MAX + 1 and cut["line"].endswith("。")        # 超长在句末截断


@pytest.mark.asyncio(loop_scope="session")
async def test_say_endpoint_without_network_still_speaks(client, pool, fresh, monkeypatch):
    """查背景全连不上时她照样能开口，只是没有「查到的背景资料」；也不缓存「没有」。"""
    net = Net(fail={"ja.wikipedia.org", "zh.wikipedia.org", "en.wikipedia.org", "api.bgm.tv", "vocadb.net"})
    monkeypatch.setattr(server.state, "lore_transport", httpx.MockTransport(net.handler), raising=False)
    model = Model(lambda prompt: {"line": "我印象里这是动画的片头曲。", "options": []})
    monkeypatch.setattr(server.state, "llm_transport", httpx.MockTransport(model.handler), raising=False)
    client.post("/api/music/config", json={"user": "demo_user", "password": PASSWORD}, headers=client.h)
    client.post("/api/butler/config", json={"api_key": "sk-1", "model_deep": "m-deep", "model_fast": "m-fast", "enabled": True}, headers=client.h)
    o = client.post("/api/music/say", json={"trigger": "about", "song_id": "so1"}, headers=client.h).json()["offer"]
    assert o["line"] == "我印象里这是动画的片头曲。"
    assert "背景资料：没有查到可核对的" in model.requests[-1]["messages"][-1]["content"]
    async with pool.acquire() as c:
        assert await c.fetchval("SELECT count(*) FROM music_lore_cache") == 0


def test_chat_song_entries_live_in_music_files():
    """旧桌面音乐窗已删除，以新空间听歌页与顶栏迷你浮层的「聊这首」入口为准。"""
    from pathlib import Path
    static = Path(__file__).parent.parent / "hakoniwa" / "static"
    widget = (static / "views" / "os-music-widget.js").read_text()
    space_parts = (static / "space" / "music-parts.js").read_text()
    assert widget.count("openSongChat(") == 1 and "'聊这首'" in widget                  # 顶栏弹层
    assert "heartBtn, talkBtn, chatBtn" not in widget
    assert "heartBtn, chatBtn" in widget
    assert "'跟她聊这首'" in space_parts                                                # 新空间歌曲菜单
    auto = (static / "views" / "music-auto.js").read_text()
    assert "export function openSongChat" in auto and "hakoniwa:chat-song" in auto


@pytest.mark.asyncio(loop_scope="session")
async def test_continue_picking_also_sees_what_he_said_about_songs(client, pool, fresh, monkeypatch):
    model = Model(lambda prompt: {"picks": [{"n": 1}], "line": "接了一首。", "options": []})
    monkeypatch.setattr(server.state, "llm_transport", httpx.MockTransport(model.handler), raising=False)
    client.post("/api/music/config", json={"user": "demo_user", "password": PASSWORD}, headers=client.h)
    client.post("/api/butler/config", json={"api_key": "sk-1", "model_deep": "m-deep", "model_fast": "m-fast", "enabled": True}, headers=client.h)
    client.post("/api/music/plays", json=play("so1"), headers=client.h)
    async with pool.acquire() as c:
        owner = await c.fetchval("SELECT owner FROM music_plays LIMIT 1")
        await mt.remember_note(c, server.state.sealer, owner, SONG, "喜欢它的鼓点")
    assert client.post("/api/music/continue", json={"queue": ["so1"]}, headers=client.h).json()["songs"]
    prompt = model.requests[-1]["messages"][-1]["content"]
    assert "他对一些歌说过的话" in prompt and "《青春コンプレックス》結束バンド：「喜欢它的鼓点」" in prompt


@pytest.mark.asyncio(loop_scope="session")
async def test_song_memory_plaque_notes_day_echoes_and_playing_priority(client, pool, fresh):
    from datetime import date
    from hakoniwa import day_page, server

    client.post("/api/music/plays", json=play("so1"), headers=client.h)
    client.post("/api/music/plays", json=play("so1"), headers=client.h)
    async with pool.acquire() as c:
        await c.execute(
            "INSERT INTO music_lore_cache (song_key, title, artist, facts, sources) VALUES ($1, $2, $3, $4::jsonb, '[]'::jsonb)",
            mt.song_key("青春コンプレックス", "結束バンド"),
            "青春コンプレックス",
            "結束バンド",
            '["动画《孤独摇滚！》片头曲。"]',
        )
        play_day = await c.fetchval(
            "SELECT (started_at AT TIME ZONE 'Asia/Tokyo')::date FROM music_plays WHERE song_id='so1' ORDER BY id DESC LIMIT 1"
        )
        dp_payload = {"places": [{"name": "下北泽 SHELTER"}], "journal": [{"body": "耳机里正好响到副歌。"}]}
        await c.execute(
            "INSERT INTO day_pages (on_date, version, payload, digest, counts) VALUES ($1, 1, $2, 'd1', '{}'::jsonb)",
            play_day if isinstance(play_day, date) else date.today(),
            server.state.sealer.seal(json.dumps(dp_payload, ensure_ascii=False)),
        )
        # Playing session must win over newer paused session in now_playing
        await playing(c, True, song={"id": "so1", "title": "青春コンプレックス", "artist": "結束バンド"}, owner="owner", status="playing")
        await playing(c, False, song={"id": "so2", "title": "暂停中的歌", "artist": "X"}, owner="owner", status="paused")
        np = await mt.now_playing(c, "owner")
        assert np is not None and np["id"] == "so1" and np["playing"] is True

    m1 = client.get("/api/music/song/so1/memory?title=青春コンプレックス&artist=結束バンド", headers=client.h)
    assert m1.status_code == 200
    d1 = m1.json()
    assert d1["ok"] is True and d1["plays"] >= 2
    assert d1["lore_facts"] == ["动画《孤独摇滚！》片头曲。"]
    assert d1["day_echoes"] and d1["day_echoes"][0]["place"] == "下北泽 SHELTER"
    assert "下北泽 SHELTER" in d1["whisper"]

    post = client.post("/api/music/song/so1/notes", json={
        "title": "青春コンプレックス", "artist": "結束バンド", "quote": "这首的前奏吉他永远起鸡皮疙瘩",
    }, headers=client.h)
    assert post.status_code == 200 and post.json()["ok"] is True

    m2 = client.get("/api/music/song/so1/memory?title=青春コンプレックス&artist=結束バンド", headers=client.h).json()
    assert m2["notes"] and m2["notes"][0]["quote"] == "这首的前奏吉他永远起鸡皮疙瘩"
    assert "前奏吉他永远起鸡皮疙瘩" in m2["whisper"]
