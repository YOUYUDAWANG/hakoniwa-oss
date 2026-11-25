"""听歌曲绘 v2：分镜解绑 + 工具联网查歌 + 网络/封面参考图 + 画桌串行队列 + 重画与解绑专辑复用。"""

from __future__ import annotations

import base64
import json
import subprocess
import time
from pathlib import Path

import httpx
import pytest
from starlette.testclient import TestClient

from hakoniwa import atelier, music_lore, music_song_art, nenrin, server
from hakoniwa.auth import create_key
from hakoniwa.seal import Sealer

from fakes import FakeNenrin
from test_image_model import SECRET_MARK, _Gateway, _no_secret
from test_space_wallpaper import _image

ROOT = Path(__file__).resolve().parents[1]
LYRIC = "雨の夜に泣いた"
FILM = music_song_art.FILM_ZH
SLENDER = music_song_art.SLENDER_ZH


def test_parse_board_and_build_segments_unbind_composition_and_isolate_refs():
    raw = (
        '先记个草稿 {draft}\n```json\n'
        '{"summary": "雨站奔跑", "subject": "Lilja 奔跑", "scene": "雨后的月台", '
        '"camera": "低角度广角。", "style": "1980s city-pop", '
        '"avoid": "汽车、cars", '
        '"refs": [{"source": "album_cover", "role_note": "取紫金配色"}, '
        '{"source": "url", "url": "https://i.ytimg.com/vi/abc/hqdefault.jpg", "role_note": "MV缩略图"}, '
        '{"source": "url", "url": "https://art.test/c.png", "role_note": "参考发型"}, '
        '{"source": "url", "url": "ftp://bad.test/x.png"}]}\n```\n补充 {done}'
    )
    auto = music_song_art.parse_board(raw, style="auto")
    assert auto["summary"] == "雨站奔跑" and auto["style"] == "1980s city-pop"
    # 停用专辑封面传图与 MV 缩略图，仅保留合法角色人设 URL
    assert len(auto["refs"]) == 1 and auto["refs"][0]["url"] == "https://art.test/c.png"
    assert auto["camera"] == "低角度广角。"
    assert "汽车" in auto["avoid"] and "cars" in auto["avoid"]

    film = music_song_art.parse_board(raw, style="preset", allow_refs=False)
    assert film["style"] == ""
    assert film["refs"] == []

    with pytest.raises(music_song_art.BoardError):
        music_song_art.parse_board("没有 JSON", style="auto")
    with pytest.raises(music_song_art.BoardError):
        music_song_art.parse_board('{"summary": "x", "subject": "y", "scene": "z", "camera": ""}', style="preset")
    with pytest.raises(music_song_art.BoardError):
        music_song_art.parse_board('{"summary": "x", "subject": "y", "scene": "z", "camera": "c", "style": ""}', style="auto")

    # 画这首歌：不硬塞助手、不写死左2/3模板、不在正向提示词塞歌名与专辑名诱发出字
    segs = music_song_art.build_segments(
        title="Campus mode!!", artist="Unlisted Singer", album="Some LIVE3",
        subject="song", style="auto", board=auto, ref_notes=["参考发型"],
    )
    assert "箱庭助手" not in segs["subject"] and "5.5 头身" not in segs["subject"]
    assert "参考图说明（第 1 张：参考发型）" in segs["subject"] and "不要照搬参考图的构图" in segs["subject"]
    assert "Campus mode!!" not in segs["subject"] and "Campus mode!!" not in segs["scene"]
    assert "Some LIVE3" not in segs["subject"] and "Some LIVE3" not in segs["scene"]
    assert "左边" not in segs["scene"] and "右侧三分之一" not in segs["subject"]
    assert "左下角要相对安静" in segs["scene"] and "大色块干净透气" in segs["scene"]
    assert segs["style"] == "1980s city-pop"
    assert "照搬参考图的构图" in segs["avoid"] and "cars" in segs["avoid"]
    assert "16:10 横幅插画" in segs["scene"] and "Wide" not in segs["scene"] and "photorealistic" not in segs["avoid"]
    assert '"scene": "中文：' in music_song_art.BOARD_SYSTEM and "英文：" not in music_song_art.BOARD_SYSTEM
    assert "album_cover" not in music_song_art.BOARD_SYSTEM and "黑名单" not in music_song_art.BOARD_SYSTEM

    # 画助手 + 胶片预设：写死纯 2D 助手 V2 母版和胶片水彩，大远景自动精简锁骨手腕微距词；负面词只守画质底线
    her = music_song_art.build_segments(
        title="光れ", artist="鹿乃", album="yuanfen",
        subject="nijika", style="preset", board=film, ref_notes=[],
    )
    assert music_song_art.NIJIKA_LOOK in her["subject"] and SLENDER in her["subject"]
    assert "《示例乐队！》的箱庭助手" in her["subject"] and "Nijika Ijichi" not in her["subject"]
    assert her["style"] == FILM and "35mm 胶片颗粒" in her["style"] and "Portra 400" in her["style"]
    assert "100% 纯 2D" in her["style"] and "温暖的琥珀金光" not in her["style"]
    assert "画面崩坏" in her["avoid"] and "油亮皮肤" not in her["avoid"] and "glossy" not in her["avoid"]

    her_far = music_song_art.build_segments(
        title="光れ", artist="鹿乃", album="yuanfen",
        subject="nijika", style="preset", board=dict(film, camera="高机位俯拍的大远景"), ref_notes=[],
    )
    assert music_song_art.SLENDER_FAR_ZH in her_far["subject"] and "细锁骨" not in her_far["subject"]
    assert music_song_art.prompt_segments("旧模板文字")["subject"] == "旧模板文字"
    assert music_song_art.atelier_title("星の夜", "nijika-preset") == "曲绘 · 星の夜（助手 · 胶片水彩）"


@pytest.mark.asyncio
async def test_music_lore_character_search_and_public_page_reader():
    def handler(req: httpx.Request) -> httpx.Response:
        if req.url.host == "api.bgm.tv" and req.url.path == "/v0/search/characters":
            return httpx.Response(200, json={"data": [{
                "id": 99, "name": "井芹仁菜", "name_cn": "井芹仁菜", "summary": "GIRLS BAND CRY 主唱。",
                "images": {"large": "https://img.test/nina.jpg"},
            }]})
        if req.url.host.endswith("wikipedia.org"):
            return httpx.Response(200, json={"query": {"pages": [{
                "pageid": 1, "title": "井芹仁菜", "extract": "主角。", "fullurl": "https://ja.wikipedia.org/wiki/nina",
                "original": {"source": "https://upload.test/nina_wiki.png"},
            }]}})
        if req.url.host == "official.test" and req.url.path == "/about":
            return httpx.Response(200, text='<html><head><title>公式</title><meta property="og:image" content="https://official.test/kv.jpg"></head><body><script>x=1</script><p>川崎の駅前。</p></body></html>')
        if req.url.host == "gated.test":
            return httpx.Response(403, text="cf-turnstile")
        return httpx.Response(404)

    tr = httpx.MockTransport(handler)
    res = await music_lore.search_media_and_refs("井芹仁菜", kind="character", transport=tr)
    assert any(it["name"] == "井芹仁菜" and it["image_url"] == "https://img.test/nina.jpg" for it in res["items"])
    assert any(im["url"] == "https://upload.test/nina_wiki.png" for im in res["images"])

    page = await music_lore.read_public_page("https://official.test/about", transport=tr)
    assert page["ok"] is True and page["image_url"] == "https://official.test/kv.jpg" and "川崎の駅前" in page["text"] and "x=1" not in page["text"]

    gated = await music_lore.read_public_page("https://gated.test/p", transport=tr)
    assert gated["ok"] is False
    blocked = await music_lore.read_public_page("http://127.0.0.1:8000/secret", transport=tr)
    assert blocked["ok"] is False


class _ToolStory:
    """假网关：支持先调工具（get_lyrics / search_music_lore）再输出分镜 JSON，并支持 /images/edits 多图参考。"""

    def __init__(self, gw: _Gateway):
        self.gw = gw
        self.mode = "tools"
        self.asks: list[list[dict]] = []
        self.edits: list[dict] = []
        self.count = 0

    def handler(self, req: httpx.Request) -> httpx.Response:
        if req.url.path.endswith("/images/edits"):
            self.edits.append({"path": req.url.path, "raw": req.content})
            return httpx.Response(200, json={"data": [{"b64_json": base64.b64encode(self.gw.png).decode()}]})
        if req.url.path.endswith("/chat/completions"):
            body = json.loads(req.content)
            msgs = body["messages"]
            self.asks.append(msgs)
            if self.mode == "bad":
                return httpx.Response(200, json={"choices": [{"message": {"role": "assistant", "content": "不是JSON"}, "finish_reason": "stop"}],
                                                 "usage": {"prompt_tokens": 5, "completion_tokens": 5}})
            has_tool_reply = any(m.get("role") == "tool" for m in msgs)
            if self.mode == "tools" and not has_tool_reply:
                return httpx.Response(200, json={
                    "choices": [{"message": {
                        "role": "assistant", "content": "",
                        "tool_calls": [
                            {"id": "call_1", "type": "function", "function": {"name": "get_lyrics", "arguments": "{}"}},
                            {"id": "call_2", "type": "function", "function": {"name": "search_music_lore", "arguments": '{"kind":"character","query":"井芹仁菜"}'}},
                        ],
                    }, "finish_reason": "tool_calls"}],
                    "usage": {"prompt_tokens": 10, "completion_tokens": 10},
                })
            self.count += 1
            n = self.count
            user_txt = next(str(m.get("content") or "") for m in msgs if m.get("role") == "user")
            title = json.loads(user_txt.split("这首歌：", 1)[1].split("\n", 1)[0])["歌名"]
            refs = [{"source": "url", "url": "https://art.test/nina.png", "role_note": "参考井芹仁菜外貌"}] if n == 1 else (
                [{"source": "url", "url": "https://art.test/403.png", "role_note": "坏图降级测试"}] if n == 2 else []
            )
            content = json.dumps({
                "summary": f"{title}·第{n}张",
                "subject": f"subject-{title}-{n} 井芹仁菜 singing passionately",
                "scene": f"scene-{title}-{n} kawasaki station dusk overpass",
                "camera": f"camera-{n} dramatic low angle, warm amber and indigo",
                "style": f"style-{n} bold anime cel painting",
                "refs": refs,
            }, ensure_ascii=False)
            return httpx.Response(200, json={"choices": [{"message": {"role": "assistant", "content": content}, "finish_reason": "stop"}],
                                             "usage": {"prompt_tokens": 10, "completion_tokens": 10}})
        return self.gw.handler(req)


def _gens(gw: _Gateway) -> list[dict]:
    return [s for s in gw.seen if str(s["path"]).endswith("/images/generations") and isinstance(s.get("body"), dict) and s["body"].get("prompt")]


def _edits(gw: _Gateway) -> list[dict]:
    return [s for s in gw.seen if str(s["path"]).endswith("/images/edits")]


def _poll_until_done(tc: TestClient, song_id: str, variant: str, headers: dict[str, str], timeout: float = 10.0) -> dict:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        r = tc.get(f"/api/music/song-art/{song_id}/status?v={variant}", headers=headers)
        assert r.status_code == 200
        body = r.json()
        if body.get("mode") != "wait":
            return body
        time.sleep(0.03)
    raise AssertionError(f"song_art {song_id}/{variant} 轮询超时")


@pytest.mark.asyncio(loop_scope="session")
async def test_song_art_v2_tools_refs_atelier_queue_redraw_and_album_unlock(pool, clean, settings, monkeypatch):
    secret = f"sk-image-{SECRET_MARK}"
    png_a = _image("PNG", (40, 120, 200))
    png_b = _image("PNG", (220, 80, 40))
    png_c = _image("PNG", (90, 200, 90))
    png_ref = _image("PNG", (180, 150, 210))

    gw = _Gateway(secret, png_a)
    gw.set_png(png_a)
    gw.mode = "plain"
    fake = FakeNenrin()
    real = nenrin.NenrinClient
    monkeypatch.setattr(server, "NenrinClient", lambda s: real(s, transport=httpx.MockTransport(fake.handler)))
    story = _ToolStory(gw)
    monkeypatch.setattr(server.state, "llm_transport", httpx.MockTransport(story.handler), raising=False)

    def lore_handler(req: httpx.Request) -> httpx.Response:
        if req.url.host == "api.bgm.tv":
            return httpx.Response(200, json={"data": [{"id": 7, "name": "井芹仁菜", "name_cn": "井芹仁菜", "summary": "主唱",
                                                       "images": {"large": "https://art.test/nina.png"}}]})
        return httpx.Response(200, json={"batchcomplete": True})

    def web_handler(req: httpx.Request) -> httpx.Response:
        if req.url.path == "/nina.png":
            return httpx.Response(200, content=png_ref, headers={"content-type": "image/png"})
        return httpx.Response(403, text="forbidden")

    monkeypatch.setattr(server.state, "lore_transport", httpx.MockTransport(lore_handler), raising=False)
    monkeypatch.setattr(atelier, "_fetch_transport", httpx.MockTransport(web_handler))
    weather_asks: list[str] = []

    def weather_handler(req: httpx.Request) -> httpx.Response:
        weather_asks.append(str(req.url))
        return httpx.Response(200, json={"current": {"weather_code": 61, "temperature_2m": 12.4}})

    monkeypatch.setattr(server.state, "weather_transport", httpx.MockTransport(weather_handler), raising=False)
    music_song_art._weather_cache.update(at=0.0, value=None)

    async with pool.acquire() as conn:
        key = await create_key(conn, "song-art-not-owner", ["read", "write"])
        await conn.execute(
            """INSERT INTO music_lyrics_cache(song_id, synced, lines, source, note, expires_at, fmt)
               VALUES ('s1', true, $1, 'test', '', now() + interval '1 day', 1)""",
            [{"t": 0, "text": LYRIC}],
        )
    h = {"Origin": settings.origin}
    body = {"song_id": "s1", "title": "雑踏、僕らの街", "artist": "トゲナシトゲアリ", "album": "棘アリ", "album_id": "al1"}

    with TestClient(server.build_app(settings.model_copy(update={"dev_owner": True})), client=("127.0.0.1", 5000)) as tc:
        assert tc.post("/api/music/song-art", json=body, headers={"Authorization": f"Bearer {key}"}).status_code == 403
        early = tc.post("/api/music/song-art", json=body, headers=h).json()
        assert early["ok"] is False and "生图模型" in early["error"]

        assert tc.post("/api/butler/config", json={
            "api_key": secret, "base_url": "https://gw.test/v1", "model_deep": "gpt-4o",
            "model_fast": "gpt-4o", "model_image": "gpt-image-1", "enabled": True,
        }, headers=h).status_code == 200

        # 设置（2026-11-17 用户拍板）：跟着此刻走默认关，手动开启才拉天气并严格按此刻画；收藏自动画默认开
        prefs0 = tc.get("/api/music/song-art/settings", headers=h).json()
        assert prefs0["moment"] is False and prefs0["auto_favorites"] is True
        assert prefs0["style_pool"] == list(music_song_art.STYLE_CATALOG) and len(prefs0["style_pool"]) == 16
        # 固定一种画风：默认胶片；换成别的画风后这首按新画风另存一张（不拿胶片那张旧图），不认识的画风 400
        assert prefs0["style_fixed"] == "film"
        # 自动画先听满几秒：默认 10，可调（0 是一放就画）；不是 0–600 的整数 400
        assert prefs0["auto_after"] == 10
        for bad in (-1, 601, "30", True, 1.5):
            assert tc.post("/api/music/song-art/settings", json={"auto_after": bad}, headers=h).status_code == 400
        assert tc.post("/api/music/song-art/settings", json={"auto_after": 0}, headers=h).json()["auto_after"] == 0
        assert tc.post("/api/music/song-art/settings", json={"auto_after": 30}, headers=h).json()["auto_after"] == 30
        assert tc.get("/api/music/song-art/settings", headers=h).json()["auto_after"] == 30
        tc.post("/api/music/song-art/settings", json={"auto_after": 10}, headers=h)
        assert tc.post("/api/music/song-art/settings", json={"style_fixed": "oil"}, headers=h).status_code == 400
        assert tc.post("/api/music/song-art/settings", json={"style_fixed": "pencil"}, headers=h).json()["style_fixed"] == "pencil"
        tc.post("/api/music/song-art/settings", json={"style_fixed": "film"}, headers=h)
        assert [k for k, _ in prefs0["subjects"]] == list(music_song_art.SUBJECTS)
        assert tc.post("/api/music/song-art/settings", json={"subject": "dog"}, headers=h).status_code == 400
        assert tc.post("/api/music/song-art/settings", json={"style_pool": ["nope"]}, headers=h).status_code == 400
        assert tc.post("/api/music/song-art/settings", json={"moment": "yes"}, headers=h).status_code == 400
        saved = tc.post("/api/music/song-art/settings", json={"style_pool": ["rella", "film"], "auto_favorites": False}, headers=h).json()
        assert saved["style_pool"] == ["film", "rella"] and saved["auto_favorites"] is False and saved["moment"] is False
        # 关了「收藏的歌自动画」：自动请求直接不画
        off = tc.post("/api/music/song-art", json=body | {"auto": True}, headers=h).json()
        assert off["mode"] == "off"
        # 2026-11-18「自动曲绘」开关：默认关；关着时每首都画的自动请求不画；开着时收藏的也算（收藏自动画关着也画）
        assert prefs0["auto_all"] is False and prefs0["everywhere"] is True
        # 「曲绘留作桌面」：默认关；开着时记下留着的是哪张（只认曲绘和画桌自己的图片地址），关掉就清掉
        assert prefs0["keep"] is False and prefs0["pinned"] is None
        assert tc.post("/api/music/song-art/settings", json={"keep": "yes"}, headers=h).status_code == 400
        assert tc.post("/api/music/song-art/settings", json={"keep": True}, headers=h).json()["keep"] is True
        assert tc.post("/api/music/song-art/pin", json={"song_id": "s1", "variant": "song-auto", "url": "https://evil.test/x.png"}, headers=h).status_code == 400
        assert tc.post("/api/music/song-art/pin", json={"song_id": "s1", "variant": "nope", "url": "/api/atelier/images/3/image"}, headers=h).status_code == 400
        pinned = tc.post("/api/music/song-art/pin", json={"song_id": "s1", "variant": "song-auto", "url": "/api/music/song-art/s1/image?v=song-auto&t=12"}, headers=h).json()
        assert pinned["ok"] is True and pinned["pinned"]["song_id"] == "s1"
        assert tc.get("/api/music/song-art/settings", headers=h).json()["pinned"] == {"song_id": "s1", "variant": "song-auto", "url": "/api/music/song-art/s1/image?v=song-auto&t=12"}
        assert tc.post("/api/music/song-art/pin", json={"url": ""}, headers=h).json()["pinned"] is None
        tc.post("/api/music/song-art/pin", json={"song_id": "s1", "variant": "song-auto", "url": "/api/atelier/images/3/image"}, headers=h)
        off_keep = tc.post("/api/music/song-art/settings", json={"keep": False}, headers=h).json()
        assert off_keep["keep"] is False and off_keep["pinned"] is None
        assert tc.post("/api/music/song-art/settings", json={"keep": True}, headers=h).json()["pinned"] is None    # 关过就不再留着
        tc.post("/api/music/song-art/settings", json={"keep": False}, headers=h)
        assert tc.post("/api/music/song-art/settings", json={"auto_all": "on"}, headers=h).status_code == 400
        assert tc.post("/api/music/song-art", json=body | {"auto": "all"}, headers=h).json()["mode"] == "off"
        on = tc.post("/api/music/song-art/settings", json={"auto_all": True, "everywhere": False}, headers=h).json()
        assert on["auto_all"] is True and on["everywhere"] is False and on["auto_favorites"] is False
        async with pool.acquire() as conn:       # 锁住卡带：过了开关检查就停在「不换」，不真去画
            await conn.execute("UPDATE stage_cartridges SET is_locked = true WHERE is_active")
        assert tc.post("/api/music/song-art", json=body | {"auto": True}, headers=h).json()["mode"] == "hold"
        assert tc.post("/api/music/song-art", json=body | {"auto": "all"}, headers=h).json()["mode"] == "hold"
        async with pool.acquire() as conn:
            await conn.execute("UPDATE stage_cartridges SET is_locked = false WHERE is_active")
        tc.post("/api/music/song-art/settings", json={"auto_all": False, "everywhere": True}, headers=h)
        # 手动打开「跟着此刻走」以验证严格此刻与分桶重画
        tc.post("/api/music/song-art/settings", json={"auto_favorites": True, "moment": True}, headers=h)

        # 1) 工具循环 + 网络参考图走 /images/edits + 画桌队列
        req1 = tc.post("/api/music/song-art", json=body, headers=h).json()
        assert req1["ok"] is True and req1["mode"] == "wait"
        done1 = _poll_until_done(tc, "s1", "song-auto", h)
        assert done1["ok"] is True and done1["mode"] == "art" and done1["atelier_work_id"]
        _no_secret(json.dumps(done1))

        # 工具结果里确实带进了歌词与 Bangumi 角色资料；参考图走了 /images/edits，且未向分镜提示专辑封面可用
        assert len(story.asks) == 2
        tool_msgs = [m["content"] for m in story.asks[1] if m.get("role") == "tool"]
        assert any(LYRIC in c for c in tool_msgs) and any("井芹仁菜" in c for c in tool_msgs)
        first_user = next(str(m.get("content") or "") for m in story.asks[0] if m.get("role") == "user")
        assert "此刻（用户开了「跟着此刻走」）" in first_user and "偏冷小雨" in first_user and "12°C" not in first_user
        assert "有专辑封面可用作参考" not in first_user
        assert weather_asks and "latitude=35.6895" in weather_asks[0]
        assert len(story.edits) == 1 and png_ref in story.edits[0]["raw"]
        assert tc.get(done1["url"], headers=h).content == png_a

        # 画桌作品带上了 refs、作者=song_art，且 author=mine 不会把曲绘混进「我画的」
        mine_works = tc.get("/api/atelier/works?author=mine", headers=h).json()["works"]
        assert mine_works == []
        art_works = tc.get("/api/atelier/works?author=song_art", headers=h).json()["works"]
        assert len(art_works) == 1 and art_works[0]["id"] == done1["atelier_work_id"]
        work_detail = tc.get(f"/api/atelier/works/{done1['atelier_work_id']}", headers=h).json()
        assert len(work_detail["versions"][0]["refs"]) == 1
        assert work_detail["versions"][0]["images"][0]["model"] == "gpt-image-1"

        # 2) 再次点击命中缓存：立刻返回，不重跑队列
        cached = tc.post("/api/music/song-art", json=body, headers=h).json()
        assert cached["mode"] == "art" and cached["generated"] is False and cached["reason"] == "cached"

        # 3) 重画（含外链参考图 403 自动降级文生图 + 携带用户意见）
        gw.set_png(png_b)
        story.mode = "direct"
        redraw = tc.post("/api/music/song-art", json=body | {"redraw": True, "note": "换成清晨天台"}, headers=h).json()
        assert redraw["mode"] == "wait"
        done2 = _poll_until_done(tc, "s1", "song-auto", h)
        assert done2["mode"] == "art" and tc.get(done2["url"], headers=h).content == png_b
        assert len(_gens(gw)) == 1  # 403 外链图自动降级到了 /images/generations
        assert any("换成清晨天台" in str(m.get("content") or "") for m in story.asks[-1])
        # 画桌同一个作品下多了一版（version_count == 2）
        work_detail2 = tc.get(f"/api/atelier/works/{done1['atelier_work_id']}", headers=h).json()
        assert len(work_detail2["versions"]) == 2
        # 一首歌多张可切换（）：这首画过的两张都列得出来，新的在前，地址能取到图
        imgs = tc.get("/api/music/song-art/s1/images", headers=h).json()["images"]
        assert len(imgs) == 2 and imgs[0]["variant"] == "song-auto" and imgs[0]["label"] == "这首歌 · 按歌挑"
        assert tc.get(imgs[0]["url"], headers=h).content == png_b and tc.get(imgs[1]["url"], headers=h).content == png_a

        # 跟着此刻走：画过的那张不是这个此刻画的（季节、时段或天气变了），再点就按此刻再画一张，旧的还在
        async def later(transport=None, at=None):
            return "东京 12 月 24 日（仲冬）夜里 21 点 00 分，天气雪", "仲冬·夜里·雪"
        monkeypatch.setattr(music_song_art, "moment_now", later)
        moved = tc.post("/api/music/song-art", json=body, headers=h).json()
        assert moved["mode"] == "wait"
        done_m = _poll_until_done(tc, "s1", "song-auto", h)
        assert done_m["mode"] == "art"
        assert len(tc.get("/api/music/song-art/s1/images", headers=h).json()["images"]) == 3
        again_m = tc.post("/api/music/song-art", json=body, headers=h).json()
        assert again_m["mode"] == "art" and again_m["reason"] == "cached"

        # 4) 同专辑共用 -> 关掉共用后点旧歌会解锁重新按自己这首歌画
        tc.post("/api/music/song-art/settings", json={"album_reuse": True}, headers=h)
        s3_album = tc.post("/api/music/song-art", json=body | {"song_id": "s3", "title": "運命の華"}, headers=h).json()
        assert s3_album["mode"] == "art" and s3_album["reason"] == "album"
        assert tc.get(s3_album["url"], headers=h).content == png_b

        tc.post("/api/music/song-art/settings", json={"album_reuse": False}, headers=h)
        gw.set_png(png_c)
        s3_own = tc.post("/api/music/song-art", json=body | {"song_id": "s3", "title": "運命の華"}, headers=h).json()
        assert s3_own["mode"] == "wait"
        done_s3 = _poll_until_done(tc, "s3", "song-auto", h)
        assert done_s3["mode"] == "art" and tc.get(done_s3["url"], headers=h).content == png_c

        # 5) 分镜失败时 /status 返回 failed + 错误信息
        story.mode = "bad"
        tc.post("/api/music/song-art", json=body | {"song_id": "s_bad"}, headers=h)
        bad_res = _poll_until_done(tc, "s_bad", "song-auto", h)
        assert bad_res["ok"] is False and bad_res["mode"] == "failed" and "没读成这首歌" in bad_res["error"]

        # 6) 旧图回填进画桌 + 补齐 atelier_work_id
        async with pool.acquire() as conn:
            await conn.execute(
                """INSERT INTO music_song_art(song_id, variant, title, prompt, image, content_type, source, status)
                   VALUES ('old1', 'legacy', '宝さがし', $1, $2, 'image/png', 'generated', 'ready')""",
                server.state.sealer.seal("Soft airy illustration, the song 宝さがし"), png_b,
            )
            n = await music_song_art.backfill_atelier(conn, server.state.sealer)
            assert n >= 1
            assert await music_song_art.backfill_atelier(conn, server.state.sealer) == 0
            row_old = await conn.fetchrow("SELECT atelier_image_id, atelier_work_id FROM music_song_art WHERE song_id='old1' AND variant='legacy'")
            assert row_old["atelier_image_id"] and row_old["atelier_work_id"]


def test_player_wiring_v2_and_node_suite():
    fx = (ROOT / "hakoniwa/static/space/stage-fx.js").read_text(encoding="utf-8")
    assert "onSongArtCleared" in fx
    shell = (ROOT / "hakoniwa/static/space/space-shell.js").read_text(encoding="utf-8")
    assert "data-song-art" in shell and "syncSongArtCleared" in shell and "songArt.dispose()" in shell.split("const cleanup =", 1)[1]
    stage = (ROOT / "hakoniwa/static/space/music-stage-view.js").read_text(encoding="utf-8")
    assert "suspendSongArt()" in stage and "redrawSongArt" in stage and "switchSongArtVariant" in stage
    parts = (ROOT / "hakoniwa/static/space/music-parts.js").read_text(encoding="utf-8")
    assert "重画这一张" in parts and "在画桌里微调" in parts
    r = subprocess.run(["node", str(Path(__file__).parent / "test_music_song_art.mjs")], capture_output=True, text=True, timeout=30)
    assert r.returncode == 0, r.stdout + r.stderr


def test_storyboard_fields_are_not_cut_mid_word():
    """回归（11-16）：分镜每项原来截在 700 字，线上场景和镜头被从半个词处截断（「Nobody else i」）。"""
    sentence = "Rough concrete pillars march into the distance, stained with rain streaks. "
    long_scene = sentence * 12 + "Nobody else is there."          # 约 900 字：原来会被截断
    raw = json.dumps({"summary": "高架桥下", "subject": "she crouches", "scene": long_scene, "camera": "low angle", "style": "x"})
    board = music_song_art.parse_board(raw, style="auto")
    assert board["scene"].endswith("Nobody else is there.")
    huge = music_song_art.parse_board(json.dumps({"summary": "s", "subject": "y", "scene": sentence * 40, "camera": "c", "style": "x"}), style="auto")
    assert len(huge["scene"]) <= music_song_art.BOARD_FIELD_MAX and huge["scene"].endswith("streaks.")

LILJA_URL = "https://gakuen.idolmaster-official.jp/assets/img/idol/lilja/default_pc.png"
SUMIKA_URL = "https://gakuen.idolmaster-official.jp/assets/img/idol/sumika/default_pc.png"
_REF_MARK = "已按角色名字顺序附上官方立绘作为参考图"


def test_character_song_cast_and_official_art_urls(monkeypatch):
    """角色曲、团体曲从曲库歌手/专辑认出日文原名与官方立绘地址，五人以上最多取四张；有人缺图整组退回纯日文名。"""
    urls = music_song_art.official_art_urls("Lilja Katsuragi & Sumika Shiun", "Gakuen Idolmaster")
    assert urls == [LILJA_URL, SUMIKA_URL]
    cast = music_song_art.library_cast("Lilja Katsuragi & Sumika Shiun", "Gakuen Idolmaster")
    assert cast is not None and cast.line == "『学園アイドルマスター』（学マス）の葛城リーリヤ と 紫雲清夏"

    # 顺序跟歌手署名走
    jp_cast = music_song_art.library_cast("紫雲清夏、葛城リーリヤ", "学マス")
    assert jp_cast is not None and jp_cast.line == "『学園アイドルマスター』（学マス）の紫雲清夏 と 葛城リーリヤ"

    # 团体曲识别出全员日文名；乐队群像没有官网立绘表，返回空列表
    band_cast = music_song_art.library_cast("example_band Band", "example_band the Alex!")
    assert band_cast is not None and band_cast.line == "『示例乐队！』（ぼざろ）の示例成员A と 箱庭助手 と 示例成员B と 示例成员C"
    assert music_song_art.official_art_urls("example_band Band", "example_band the Alex!") == []

    # 专辑只有作品名而歌手不是角色、跨作品冲突、或只有助手一人时，返回 None
    assert music_song_art.library_cast("YOASOBI", "学園アイドルマスター") is None
    assert music_song_art.library_cast("葛城リーリヤ", "示例乐队！") is None
    assert music_song_art.library_cast("Nijika Ijichi", "example_band the Alex!") is None

    # 五个人都有图：只取前四张，顺序跟歌手署名走
    capped = music_song_art.official_art_urls(
        "Temari Tsukimura, Lilja Katsuragi, Sumika Shiun, Kotone Fujita, Saki Hanami",
        "学マス",
    )
    assert [u.rsplit("/", 2)[-2] for u in capped] == ["temari", "lilja", "sumika", "kotone"]

    # 两个人里有一个缺地址：不再一人缺图全员连坐，有谁的图带谁的图
    monkeypatch.delitem(music_song_art._OFFICIAL_ART, ("学園アイドルマスター", "紫雲清夏"))
    assert music_song_art.official_art_urls("Lilja Katsuragi & Sumika Shiun", "Gakuen Idolmaster") == [LILJA_URL]


def test_player_wiring_is_click_only_and_the_player_script_passes():
    fx = (ROOT / "hakoniwa/static/space/stage-fx.js").read_text(encoding="utf-8")
    assert "function previewSongArt" in fx and "function clearSongArt" in fx
    shell = (ROOT / "hakoniwa/static/space/space-shell.js").read_text(encoding="utf-8")
    assert "previewSongArt(src, false)" in shell and "clearSongArt()" in shell
    stage = (ROOT / "hakoniwa/static/space/music-stage-view.js").read_text(encoding="utf-8")
    assert "曲绘背景" in stage and "toggleSongArt()" in stage and "曲绘设置" in stage
    assert "画什么" in stage and "画风" in stage and "同专辑共用一张" in stage and "自动画" in stage and "当壁纸" in stage
    r = subprocess.run(["node", str(Path(__file__).parent / "test_music_song_art.mjs")], capture_output=True, text=True, timeout=30)
    assert r.returncode == 0, r.stdout + r.stderr


def test_prompt_segments_split_on_markers_and_fall_back_to_subject():
    legacy = (
        "Wide 16:10 illustration used as a music-player background. "
        "SUBJECT: Nijika Ijichi in the right third. "
        "SCENE: rainy platform. LIGHT: low angle. STYLE: film grain. Mood: 雨. AVOID: text, letters."
    )
    segs = music_song_art.prompt_segments(legacy)
    assert segs["subject"].startswith("Nijika Ijichi") and "right third" in segs["subject"]
    assert segs["style"] == "film grain."
    assert segs["scene"].startswith("Wide 16:10") and "Mood: 雨" in segs["scene"]
    assert segs["light"] == "low angle."
    assert segs["avoid"].startswith("text, letters")
    assert music_song_art.prompt_segments("一段没有标记的旧提示词")["subject"] == "一段没有标记的旧提示词"
    assert music_song_art.atelier_title("星の夜", "nijika-preset") == "曲绘 · 星の夜（助手 · 胶片水彩）"


def test_segments_keep_known_cast_and_isolate_scenery_and_kessoku():
    """角色曲写日文原名与中文参考图说明（无中英硬粘连）；风景与乐队群像绝不混入外部作品角色。"""
    board = {
        "summary": "雨站", "subject": "并肩跑过走廊", "scene": "雨后的教学楼走廊", "camera": "低角度中景",
        "style": "city-pop cel", "avoid": "", "refs": [],
    }
    segs = music_song_art.build_segments(
        title="Campus mode!!", artist="Lilja Katsuragi & Sumika Shiun", album="Gakuen Idolmaster",
        subject="song", style="auto", board=board, attach_official=True,
    )
    assert "『学園アイドルマスター』（学マス）の葛城リーリヤ と 紫雲清夏" in segs["subject"]
    assert _REF_MARK in segs["subject"] and "头身比例" in segs["subject"]
    assert "Draw these characters" not in segs["subject"]
    assert "5.5 头身" not in segs["subject"] and music_song_art.NIJIKA_LOOK not in segs["subject"]
    assert "左下角要相对安静" in segs["scene"] and segs["style"] == "city-pop cel"

    bare = music_song_art.build_segments(
        title="Campus mode!!", artist="Lilja Katsuragi & Sumika Shiun", album="Gakuen Idolmaster",
        subject="song", style="preset", board=board, attach_official=False,
    )
    assert _REF_MARK not in bare["subject"] and "葛城リーリヤ" in bare["subject"] and bare["style"] == FILM

    hers = music_song_art.build_segments(
        title="Campus mode!!", artist="Lilja Katsuragi & Sumika Shiun", album="Gakuen Idolmaster",
        subject="nijika", style="preset", board=board,
    )
    assert music_song_art.NIJIKA_LOOK in hers["subject"] and SLENDER in hers["subject"]
    assert "葛城リーリヤ" not in hers["subject"] and _REF_MARK not in hers["subject"]

    # 回归（2026-11-17）：选「只画风景」听角色曲时，不能把角色名字、立绘说明或人物皮肤禁词塞进提示词
    scenery = music_song_art.build_segments(
        title="Campus mode!!", artist="Lilja Katsuragi & Sumika Shiun", album="Gakuen Idolmaster",
        subject="scenery", style="preset", board=board, attach_official=False,
    )
    assert "葛城リーリヤ" not in scenery["subject"] and _REF_MARK not in scenery["subject"]
    assert "任何人物、人影" in scenery["avoid"] and "油亮皮肤" not in scenery["avoid"]

    # 回归（2026-11-17）：选「助手同框」听角色曲时，既带助手母版，也写明同框角色日文原名与专属参考图说明
    pair = music_song_art.build_segments(
        title="Campus mode!!", artist="Lilja Katsuragi & Sumika Shiun", album="Gakuen Idolmaster",
        subject="nijika_cast", style="preset", board=board, attach_official=True,
    )
    assert music_song_art.NIJIKA_LOOK in pair["subject"] and "同框角色：『学園アイドルマスター』" in pair["subject"]
    assert "切勿套用到箱庭助手身上" in pair["subject"]


class _DirectStory:
    """假网关：文字模型直接回分镜，不调工具。带参考图的生图记在 edits 里。"""

    def __init__(self, gw: _Gateway):
        self.gw = gw
        self.mode = "ok"
        self.asks: list[str] = []
        self.edits: list[dict] = []

    def handler(self, req: httpx.Request) -> httpx.Response:
        if req.url.path.endswith("/images/edits"):
            self.edits.append({"path": req.url.path, "raw": req.content})
            return httpx.Response(200, json={"data": [{"b64_json": base64.b64encode(self.gw.png).decode()}]})
        if req.url.path.endswith("/chat/completions"):
            body = json.loads(req.content)
            ask = next(str(m.get("content") or "") for m in body["messages"] if m.get("role") == "user")
            self.asks.append(ask)
            if self.mode == "cut_once" and len(self.asks) == 1:   # 思考占满输出上限，正文是空的
                self.max_tokens = body.get("max_tokens")
                return httpx.Response(200, json={
                    "choices": [{"message": {"role": "assistant", "content": ""}, "finish_reason": "length"}],
                    "usage": {"prompt_tokens": 10, "completion_tokens": 4096},
                })
            if self.mode == "bad":
                content = "不是JSON"
            else:
                title = json.loads(ask.split("这首歌：", 1)[1].split("\n", 1)[0])["歌名"]
                n = len(self.asks)
                content = json.dumps({
                    "summary": f"{title}·第{n}张",
                    "subject": f"subject-{title}-{n} running through rain",
                    "scene": f"scene-{title}-{n} a rainy train platform at dawn",
                    "camera": f"camera-{n} low angle wide shot, teal and coral",
                    "style": f"style-{n} 1980s city-pop cel animation",
                }, ensure_ascii=False)
            return httpx.Response(200, json={
                "choices": [{"message": {"role": "assistant", "content": content}, "finish_reason": "stop"}],
                "usage": {"prompt_tokens": 10, "completion_tokens": 10},
            })
        return self.gw.handler(req)


def _boot_direct(monkeypatch, settings, story: _DirectStory):
    fake = FakeNenrin()
    real = nenrin.NenrinClient
    monkeypatch.setattr(server, "NenrinClient", lambda s: real(s, transport=httpx.MockTransport(fake.handler)))
    monkeypatch.setattr(server.state, "llm_transport", httpx.MockTransport(story.handler), raising=False)
    return server.build_app(settings.model_copy(update={"dev_owner": True}))


def _save_gateway(tc: TestClient, settings, secret: str) -> dict[str, str]:
    h = {"Origin": settings.origin}
    saved = tc.post("/api/butler/config", json={
        "api_key": secret, "base_url": "https://gw.test/v1", "model_deep": "gpt-4o",
        "model_fast": "gpt-4o", "model_image": "gpt-image-1", "enabled": True,
    }, headers=h)
    assert saved.status_code == 200, saved.text
    _no_secret(saved.text)
    return h


@pytest.mark.asyncio(loop_scope="session")
async def test_board_retries_when_thinking_ate_the_output_budget(pool, clean, settings, monkeypatch):
    """回归（11-18 线上）：写分镜的模型换成会把思考算进输出的模型后，4096 的输出上限被思考占满，正文是空的，
    直接报「模型没按格式回」。现在上限调大，正文没写出来时再要一次。"""
    secret = f"sk-image-{SECRET_MARK}"
    png = _image("PNG", (20, 120, 200))
    gw = _Gateway(secret, png)
    gw.set_png(png)
    gw.mode = "plain"
    story = _DirectStory(gw)
    story.mode = "cut_once"
    with TestClient(_boot_direct(monkeypatch, settings, story), client=("127.0.0.1", 5000)) as tc:
        h = _save_gateway(tc, settings, secret)
        made = tc.post("/api/music/song-art", json={"song_id": "c1", "title": "星の夜", "artist": "歌手", "album": "专辑", "album_id": "al-c"}, headers=h)
        assert made.json()["mode"] == "wait"
        done = _poll_until_done(tc, "c1", "song-auto", h)
        assert done["mode"] == "art" and done["generated"] is True, done
        assert len(story.asks) == 2 and story.max_tokens == music_song_art.BOARD_MAX_TOKENS >= 12000


@pytest.mark.asyncio(loop_scope="session")
async def test_restart_resumes_song_art_stuck_at_storyboard(pool, clean, settings, monkeypatch):
    """回归（11-18 线上）：别处上线重启了服务，正在写分镜的两首被打断，那两行停在 pending，页面一直显示构思。
    启动时接着做：刚被打断的接着写分镜并出图；太久以前的、认不出设置的记成失败，不再一直挂着。"""
    secret = f"sk-image-{SECRET_MARK}"
    png = _image("PNG", (20, 120, 200))
    gw = _Gateway(secret, png)
    gw.set_png(png)
    gw.mode = "plain"
    story = _DirectStory(gw)
    with TestClient(_boot_direct(monkeypatch, settings, story), client=("127.0.0.1", 5000)) as tc:
        h = _save_gateway(tc, settings, secret)

        async def seed():
            async with server.state.pool.acquire() as conn:
                await conn.execute(
                    """INSERT INTO music_song_art
                       (song_id, variant, album_id, title, artist, album, content_type, prompt, source, origin_song_id, status, error, created_at)
                       VALUES ('r1', 'song-auto', '', '星の夜', '歌手', '专辑', '', '', 'generated', '', 'pending', '', now()),
                              ('r2', 'character-preset.tv', '', '旧歌', '歌手', '专辑', '', '', 'generated', '', 'pending', '', now() - interval '20 minutes'),
                              ('r3', 'bogus-what', '', '怪歌', '', '', '', '', 'generated', '', 'pending', '', now())"""
                )

        async def rows():
            async with server.state.pool.acquire() as conn:
                return {r["song_id"]: (r["status"], r["error"]) for r in await conn.fetch("SELECT song_id, status, error FROM music_song_art")}

        tc.portal.call(seed)
        assert tc.portal.call(music_song_art.resume_pending, server.state) == 1
        done = _poll_until_done(tc, "r1", "song-auto", h)
        assert done["mode"] == "art" and done["generated"] is True, (done, tc.portal.call(rows))
        assert "星の夜" in story.asks[0]
        got = tc.portal.call(rows)
        assert got["r1"][0] == "ready"
        assert got["r2"][0] == "failed" and got["r3"][0] == "failed" and "重启" in got["r2"][1] and "重启" in got["r3"][1]
        assert tc.portal.call(music_song_art.resume_pending, server.state) == 0      # 没有被打断的就什么都不做


@pytest.mark.asyncio(loop_scope="session")
async def test_draw_character_song_sends_official_art_through_the_queue(pool, clean, settings, monkeypatch):
    """角色曲有官方图：参考图按名字顺序进画桌队列的 /images/edits，提示词里没有 5.5 头身。
    画风照设置。选了胶片仍带参考图和胶片水彩。"""
    secret = f"sk-image-{SECRET_MARK}"
    png = _image("PNG", (220, 80, 40))
    lilja = _image("PNG", (11, 22, 33))
    sumika = _image("PNG", (44, 55, 66))
    gw = _Gateway(secret, png)
    gw.set_png(png)
    gw.mode = "plain"
    story = _DirectStory(gw)
    fetched: list[str] = []

    async def fetch(url: str) -> bytes:
        fetched.append(url)
        if url == LILJA_URL:
            return lilja
        if url == SUMIKA_URL:
            return sumika
        raise atelier.AtelierError("没有这张")

    monkeypatch.setattr(atelier, "fetch_web_image", fetch)
    with TestClient(_boot_direct(monkeypatch, settings, story), client=("127.0.0.1", 5000)) as tc:
        h = _save_gateway(tc, settings, secret)
        made = tc.post("/api/music/song-art", json={
            "song_id": "g1", "title": "Campus mode!!", "artist": "Lilja Katsuragi & Sumika Shiun",
            "album": "Gakuen Idolmaster", "album_id": "al-g",
        }, headers=h)
        assert made.status_code == 200, made.text
        _no_secret(made.text)
        assert made.json()["mode"] == "wait"
        done = _poll_until_done(tc, "g1", "song-auto", h)
        assert done["ok"] is True and done["mode"] == "art" and done["generated"] is True
        assert fetched == [LILJA_URL, SUMIKA_URL]
        assert _gens(gw) == []
        assert len(story.edits) == 1
        raw = story.edits[0]["raw"]
        assert raw.count(b'name="image[]"') == 2
        assert lilja in raw and sumika in raw and raw.index(lilja) < raw.index(sumika)
        assert "葛城リーリヤ".encode() in raw and "紫雲清夏".encode() in raw and _REF_MARK.encode() in raw
        assert b"5.5-head" not in raw and "5.5 头身".encode() not in raw and SLENDER.encode() not in raw
        assert "左下角要相对安静".encode() in raw and b"left two-thirds" not in raw and b"right third" not in raw
        assert b"style-1 1980s city-pop" in raw
        assert b"watercolor-paper" not in raw and b"film grain" not in raw
        assert music_song_art.NIJIKA_LOOK.encode() not in raw
        assert tc.get(done["url"], headers=h).content == png
        async with pool.acquire() as conn:
            stored = await conn.fetchval("SELECT prompt FROM music_song_art WHERE song_id='g1' AND variant='song-auto'")
        assert str(stored).startswith("enc:") and "葛城" not in str(stored) and "5.5-head" not in str(stored)
        work = tc.get(f"/api/atelier/works/{done['atelier_work_id']}", headers=h).json()
        segs = work["versions"][0]["segments"]
        assert "葛城リーリヤ" in segs["subject"] and "左下角要相对安静" in segs["scene"]
        assert "left two-thirds" not in segs["scene"] and segs["style"] == "style-1 1980s city-pop cel animation"

        turned = tc.post("/api/music/song-art/settings", json={"style": "preset"}, headers=h)
        assert turned.status_code == 200
        filmed = tc.post("/api/music/song-art", json={
            "song_id": "g1f", "title": "Campus mode!!", "artist": "Lilja Katsuragi & Sumika Shiun",
            "album": "Gakuen Idolmaster", "album_id": "al-gf",
        }, headers=h)
        assert filmed.status_code == 200, filmed.text
        done_f = _poll_until_done(tc, "g1f", "song-preset", h)
        assert done_f["mode"] == "art" and done_f["generated"] is True and done_f["variant"] == "song-preset"
        assert fetched == [LILJA_URL, SUMIKA_URL, LILJA_URL, SUMIKA_URL]
        film_raw = story.edits[-1]["raw"]
        assert _REF_MARK.encode() in film_raw and "葛城リーリヤ".encode() in film_raw
        assert "水彩纸".encode() in film_raw and "胶片颗粒".encode() in film_raw
        assert b"5.5-head" not in film_raw and SLENDER.encode() not in film_raw
        assert music_song_art.NIJIKA_LOOK.encode() not in film_raw
        # 选了胶片水彩时自动跑 PIL 三步暗房后处理（与原图字节不同且仍是合法 PNG），按歌挑（auto）保留原图
        film_bytes = tc.get(done_f["url"], headers=h).content
        assert film_bytes != png and film_bytes.startswith(b"\x89PNG\r\n\x1a\n")

        # 选「只画风景」或「乐队群像四人」听学マス角色曲时，绝不下载角色官方立绘
        fetched.clear()
        story.edits.clear()
        tc.post("/api/music/song-art/settings", json={"subject": "scenery", "style": "auto"}, headers=h)
        sc = tc.post("/api/music/song-art", json={
            "song_id": "g1s", "title": "Campus mode!!", "artist": "Lilja Katsuragi & Sumika Shiun",
            "album": "Gakuen Idolmaster", "album_id": "al-gs",
        }, headers=h).json()
        assert sc["mode"] == "wait"
        done_sc = _poll_until_done(tc, "g1s", "scenery-auto", h)
        assert done_sc["mode"] == "art" and fetched == [] and story.edits == []
        sc_prompt = _gens(gw)[-1]["body"]["prompt"]
        assert "葛城リーリヤ" not in sc_prompt and "任何人物、人影" in sc_prompt


@pytest.mark.asyncio(loop_scope="session")
async def test_draw_character_song_without_official_art_uses_japanese_names(pool, clean, settings, monkeypatch):
    """没有官方图，或图下不来：走文生图。提示词只有日文名，不说附了参考图，也不写 5.5 头身。"""
    secret = f"sk-image-{SECRET_MARK}"
    png = _image("PNG", (90, 200, 90))
    gw = _Gateway(secret, png)
    gw.set_png(png)
    gw.mode = "plain"
    story = _DirectStory(gw)
    fetched: list[str] = []

    async def down(url: str) -> bytes:
        fetched.append(url)
        raise atelier.AtelierError("下不来")

    monkeypatch.setattr(atelier, "fetch_web_image", down)
    with TestClient(_boot_direct(monkeypatch, settings, story), client=("127.0.0.1", 5000)) as tc:
        h = _save_gateway(tc, settings, secret)
        band = tc.post("/api/music/song-art", json={
            "song_id": "b1", "title": "ギターと孤独と蒼い惑星", "artist": "example_band Band",
            "album": "example_band the Alex!", "album_id": "al-b",
        }, headers=h)
        assert band.status_code == 200, band.text
        done = _poll_until_done(tc, "b1", "song-auto", h)
        assert done["mode"] == "art" and done["generated"] is True
        assert fetched == [] and story.edits == []
        prompt = _gens(gw)[-1]["body"]["prompt"]
        assert "『示例乐队！』（ぼざろ）の示例成员A と 箱庭助手 と 示例成员B と 示例成员C" in prompt
        assert _REF_MARK not in prompt and "reference image" not in prompt
        assert SLENDER not in prompt and "5.5-head" not in prompt
        assert "scene-ギターと孤独と蒼い惑星-1" in prompt and "style-1 1980s city-pop" in prompt
        assert "watercolor-paper" not in prompt and "film grain" not in prompt
        assert "左下角要相对安静" in prompt and "left two-thirds" not in prompt

        missed = tc.post("/api/music/song-art", json={
            "song_id": "g2", "title": "Campus mode!!", "artist": "Lilja Katsuragi & Sumika Shiun",
            "album": "Gakuen Idolmaster", "album_id": "al-g2",
        }, headers=h)
        assert missed.status_code == 200, missed.text
        done2 = _poll_until_done(tc, "g2", "song-auto", h)
        assert done2["generated"] is True
        assert fetched == [LILJA_URL, SUMIKA_URL]
        assert story.edits == []
        fallback = _gens(gw)[-1]["body"]["prompt"]
        assert "葛城リーリヤ" in fallback and "紫雲清夏" in fallback
        assert _REF_MARK not in fallback and SLENDER not in fallback and "5.5-head" not in fallback
        assert "style-2 1980s city-pop" in fallback and "film grain" not in fallback
        assert tc.get(done2["url"], headers=h).content == png


@pytest.mark.asyncio(loop_scope="session")
async def test_draw_nijika_keeps_the_master_and_skips_official_art(pool, clean, settings, monkeypatch):
    """主角是助手：生图提示词里仍是她的母版，不去下官方立绘。角色曲也一样。"""
    secret = f"sk-image-{SECRET_MARK}"
    png = _image("PNG", (40, 120, 200))
    gw = _Gateway(secret, png)
    gw.set_png(png)
    gw.mode = "plain"
    story = _DirectStory(gw)
    fetched: list[str] = []

    async def forbid(url: str) -> bytes:
        fetched.append(url)
        raise AssertionError(url)

    monkeypatch.setattr(atelier, "fetch_web_image", forbid)
    async with pool.acquire() as conn:
        await conn.execute(
            """INSERT INTO music_lyrics_cache(song_id, synced, lines, source, note, expires_at, fmt)
               VALUES ('n1', true, $1, 'test', '', now() + interval '1 day', 1)""",
            [{"t": 0, "text": LYRIC, "sub": "在下雨的夜里哭了"}],
        )
    with TestClient(_boot_direct(monkeypatch, settings, story), client=("127.0.0.1", 5000)) as tc:
        h = _save_gateway(tc, settings, secret)
        turned = tc.post("/api/music/song-art/settings", json={"subject": "nijika", "style": "preset"}, headers=h)
        assert turned.status_code == 200
        made = tc.post("/api/music/song-art", json={
            "song_id": "n1", "title": "星の夜", "artist": "示例乐队", "album": "光", "album_id": "al-n",
        }, headers=h)
        assert made.status_code == 200, made.text
        done = _poll_until_done(tc, "n1", "nijika-preset", h)
        assert done["generated"] is True and done["variant"] == "nijika-preset"
        sent = _gens(gw)[-1]["body"]["prompt"]
        assert music_song_art.NIJIKA_LOOK in sent and SLENDER in sent and FILM in sent
        assert "subject-星の夜-1" in sent and "Mood:" not in sent
        assert story.edits == [] and fetched == []
        assert "箱庭助手" in story.asks[0] and "写空串" in story.asks[0]
        # 胶片水彩用经典写法：不给轮换构图，画风提示是原来那句，最近画过的照旧要求拉开景别
        assert "这一张的构图" not in story.asks[0] and "35mm 胶片实景与纸本水彩预设" in story.asks[0] and "请明显拉开景别" in story.asks[0]
        her_img = tc.get(done["url"], headers=h).content
        assert her_img != png and her_img.startswith(b"\x89PNG\r\n\x1a\n")

        cast_song = tc.post("/api/music/song-art", json={
            "song_id": "n2", "title": "Campus mode!!", "artist": "Lilja Katsuragi & Sumika Shiun",
            "album": "Gakuen Idolmaster", "album_id": "al-n2",
        }, headers=h)
        assert cast_song.status_code == 200, cast_song.text
        cast_done = _poll_until_done(tc, "n2", "nijika-preset", h)
        assert cast_done["generated"] is True
        cast_prompt = _gens(gw)[-1]["body"]["prompt"]
        assert music_song_art.NIJIKA_LOOK in cast_prompt and SLENDER in cast_prompt and FILM in cast_prompt
        assert "葛城リーリヤ" not in cast_prompt and _REF_MARK not in cast_prompt
        assert story.edits == [] and fetched == []


@pytest.mark.asyncio(loop_scope="session")
async def test_song_art_cache_variants_lock_and_wallpaper_survive_the_queue(pool, clean, settings, monkeypatch):
    """点了才画、同一种设置不重画、换设置另存一张、锁定不画、自己的壁纸不动、过期占位能重画。
    这些是主干上已经有的行为，改成画桌队列之后仍然成立。"""
    from hakoniwa import space_wallpaper

    secret = f"sk-image-{SECRET_MARK}"
    png_a = _image("PNG", (40, 120, 200))
    png_b = _image("PNG", (220, 80, 40))
    png_c = _image("PNG", (90, 200, 90))
    png_wall = _image("PNG", (10, 20, 30))
    gw = _Gateway(secret, png_a)
    gw.set_png(png_a)
    gw.mode = "plain"
    story = _DirectStory(gw)
    async with pool.acquire() as conn:
        await conn.execute(
            """INSERT INTO music_lyrics_cache(song_id, synced, lines, source, note, expires_at, fmt)
               VALUES ('s1', true, $1, 'test', '', now() + interval '1 day', 1)""",
            [{"t": 0, "text": LYRIC}],
        )
    body = {"song_id": "s1", "title": "星の夜", "artist": "示例乐队", "album": "光", "album_id": "al1"}
    with TestClient(_boot_direct(monkeypatch, settings, story), client=("127.0.0.1", 5000)) as tc:
        h = {"Origin": settings.origin}
        assert tc.post("/api/music/song-art", json=body, headers=h).json()["ok"] is False
        h = _save_gateway(tc, settings, secret)
        assert tc.get("/api/music/song-art/settings", headers=h).json() == {
            "ok": True, "album_reuse": False, "subject": "song", "style": "auto",
            "style_pool": list(music_song_art.DEFAULT_POOL), "style_fixed": "film",
            "moment": False, "auto_favorites": True, "auto_all": False, "auto_after": 10, "everywhere": True, "keep": False, "pinned": None,
            "subjects": [[k, music_song_art.SUBJECT_NAMES[k]] for k in music_song_art.SUBJECTS],
            "styles": [[k, music_song_art.STYLE_NAMES[k]] for k in music_song_art.STYLES],
            "style_catalog": [[k, v[0]] for k, v in music_song_art.STYLE_CATALOG.items()],
        }
        assert tc.post("/api/music/song-art/settings", json={"subject": "cat"}, headers=h).status_code == 400
        assert tc.post("/api/music/song-art/settings", json={"style": "film"}, headers=h).status_code == 400
        assert tc.post("/api/music/song-art/settings", json={}, headers=h).status_code == 400
        assert tc.post("/api/music/song-art", json=body | {"song_id": "有空格"}, headers=h).status_code == 400

        story.mode = "bad"
        tc.post("/api/music/song-art", json=body, headers=h)
        bad = _poll_until_done(tc, "s1", "song-auto", h)
        assert bad["ok"] is False and bad["mode"] == "failed" and "没读成这首歌" in bad["error"]
        assert _gens(gw) == []
        story.mode = "ok"
        story.asks.clear()

        made = tc.post("/api/music/song-art", json=body | {"played_seconds": 1}, headers=h)
        assert made.json()["mode"] == "wait"
        done = _poll_until_done(tc, "s1", "song-auto", h)
        # 队列完成后 /status 用 cached 表示这张已经画好（source=generated），不再用旧的同步返回值 fresh
        assert done["mode"] == "art" and done["generated"] is True and done["variant"] == "song-auto"
        assert "today" not in done and "daily_limit" not in done
        prompt = _gens(gw)[0]["body"]["prompt"]
        assert LYRIC in story.asks[0] and "星の夜" in story.asks[0]
        assert "这一张的构图" not in story.asks[0] and "姿态表情" not in story.asks[0]      # 所有画风都用经典写法，不轮换构图
        assert "scene-星の夜-1" in prompt and "style-1 1980s city-pop" in prompt and LYRIC not in prompt
        assert tc.get(done["url"], headers=h).content == png_a
        assert tc.get("/api/space/wallpaper", headers=h).json()["present"] is False
        again = tc.post("/api/music/song-art", json=body, headers=h).json()
        assert again["mode"] == "art" and again["generated"] is False and again["reason"] == "cached"
        assert len(_gens(gw)) == 1

        turned = tc.post("/api/music/song-art/settings", json={"subject": "nijika", "style": "preset"}, headers=h).json()
        assert turned["subject"] == "nijika" and turned["style"] == "preset"
        gw.set_png(png_b)
        her = tc.post("/api/music/song-art", json=body, headers=h).json()
        assert her["mode"] == "wait"
        her_done = _poll_until_done(tc, "s1", "nijika-preset", h)
        assert her_done["generated"] is True and her_done["variant"] == "nijika-preset"
        her_prompt = _gens(gw)[-1]["body"]["prompt"]
        assert music_song_art.NIJIKA_LOOK in her_prompt and FILM in her_prompt and "style-2" not in her_prompt
        her_bytes = tc.get(her_done["url"], headers=h).content
        assert her_bytes != png_b and her_bytes.startswith(b"\x89PNG\r\n\x1a\n")
        assert tc.get(done["url"], headers=h).content == png_a
        tc.post("/api/music/song-art/settings", json={"subject": "song", "style": "auto"}, headers=h)
        back = tc.post("/api/music/song-art", json=body, headers=h).json()
        assert back["generated"] is False and back["variant"] == "song-auto"
        assert len(_gens(gw)) == 2

        # 不设上限：超过旧的每天 15 张也照画，不退成封面
        for i in range(16):
            gw.set_png(png_c)
            many = tc.post("/api/music/song-art", json=body | {"song_id": f"m{i}", "album_id": f"am{i}"}, headers=h).json()
            assert many["mode"] == "wait"
            got = _poll_until_done(tc, f"m{i}", "song-auto", h, timeout=20)
            assert got["mode"] == "art" and got["generated"] is True
            assert tc.get(got["url"], headers=h).content == png_c
        assert len(_gens(gw)) == 18

        async with pool.acquire() as conn:
            await conn.execute("UPDATE stage_cartridges SET is_locked = true WHERE is_active")
        held = tc.post("/api/music/song-art", json=body | {"song_id": "s6", "album_id": "al6"}, headers=h).json()
        assert held["mode"] == "hold" and held["reason"] == "locked"
        assert len(_gens(gw)) == 18
        async with pool.acquire() as conn:
            row = await conn.fetchrow("SELECT slug, is_locked FROM stage_cartridges WHERE is_active")
            assert row["slug"] == "sunlit" and row["is_locked"] is True
            await conn.execute("UPDATE stage_cartridges SET is_locked = false WHERE is_active")
            await space_wallpaper.put_image(conn, png_wall, actor="owner:dev")
        own = tc.post("/api/music/song-art", json=body | {"song_id": "s7", "album_id": "al7"}, headers=h).json()
        assert own["mode"] == "wait"
        own_done = _poll_until_done(tc, "s7", "song-auto", h)
        assert own_done["mode"] == "art" and own_done["generated"] is True
        assert tc.get("/api/space/wallpaper/image", headers=h).content == png_wall

        gw.mode = "leak"
        tc.post("/api/music/song-art", json=body | {"song_id": "s10", "album_id": "al4"}, headers=h)
        failed = _poll_until_done(tc, "s10", "song-auto", h)
        assert failed["ok"] is False and "生图网关返回 500" in failed["error"]
        _no_secret(failed["error"])
        gw.mode = "plain"
        gw.set_png(png_b)
        before = len(_gens(gw))
        retry = tc.post("/api/music/song-art", json=body | {"song_id": "s10", "album_id": "al4"}, headers=h).json()
        assert retry["mode"] == "wait"
        retry_done = _poll_until_done(tc, "s10", "song-auto", h)
        assert retry_done["mode"] == "art" and len(_gens(gw)) == before + 1

        async with pool.acquire() as conn:
            await conn.execute(
                """INSERT INTO music_song_art(song_id, variant, album_id, title, source, status, created_at)
                   VALUES ('s11', 'song-auto', 'al5', '旧占位', 'generated', 'pending', now() - interval '16 minutes')"""
            )
        recovered = tc.post("/api/music/song-art", json=body | {"song_id": "s11", "album_id": "al5"}, headers=h).json()
        assert recovered["mode"] == "wait"
        recovered_done = _poll_until_done(tc, "s11", "song-auto", h)
        assert recovered_done["mode"] == "art" and recovered_done["generated"] is True

        async with pool.acquire() as conn:
            await conn.execute(
                """INSERT INTO music_song_art(song_id, variant, source, status, created_at)
                   VALUES ('s12', 'song-auto', 'generated', 'pending', now())"""
            )
        pending = tc.post("/api/music/song-art", json=body | {"song_id": "s12"}, headers=h).json()
        assert pending["mode"] == "wait" and pending["reason"] == "pending"
        assert len(_gens(gw)) == before + 2


@pytest.mark.asyncio
async def test_live_lyrics_fetch_closes_the_music_client_and_json_repair_recovers(monkeypatch):
    """回归：1）现场拉歌词结束时关 client.http；2）分镜首次输出带未转义引号的坏 JSON 时自动补救一轮恢复。"""
    from hakoniwa import music, music_media
    from hakoniwa.brain.llm import Config

    conf = music.Conf(url="https://nd.test", user="u", password="p")
    closed: list[str] = []

    class _Pool:
        def acquire(self):
            class _Ctx:
                async def __aenter__(self_inner):
                    return object()

                async def __aexit__(self_inner, *a):
                    return None
            return _Ctx()

    async def fake_load(conn, sealer, settings):
        return conf

    async def fake_lyrics(pool, client, song_id, **kw):
        orig = client.http.aclose

        async def track():
            closed.append(song_id)
            await orig()
        client.http.aclose = track
        return {"lines": [{"t": 0, "text": "雨の夜に泣いた"}]}

    monkeypatch.setattr(music, "load", fake_load)
    monkeypatch.setattr(music_media, "resolve_lyrics", fake_lyrics)
    st = type("St", (), {"pool": _Pool(), "sealer": None, "settings": None, "music_transport": httpx.MockTransport(lambda r: httpx.Response(404)),
                         "music_media_transport": httpx.MockTransport(lambda r: httpx.Response(404))})()
    text = await music_song_art._fetch_live_lyrics(st, "s9")
    assert "雨の夜に泣いた" in text and "s9" in closed

    calls = 0

    def repair_handler(req: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        if calls == 1:
            bad_json = '{"summary": "坏引号", "subject": "她说着"晚安"挥手", "scene": "月台", "camera": "中景", "style": ""}'
            return httpx.Response(200, json={"choices": [{"message": {"role": "assistant", "content": bad_json}, "finish_reason": "stop"}],
                                             "usage": {"prompt_tokens": 5, "completion_tokens": 5}})
        fixed = '{"summary": "好引号", "subject": "她说着「晚安」挥手", "scene": "月台", "camera": "中景", "style": ""}'
        return httpx.Response(200, json={"choices": [{"message": {"role": "assistant", "content": fixed}, "finish_reason": "stop"}],
                                         "usage": {"prompt_tokens": 5, "completion_tokens": 5}})

    cfg = Config(kind="openai", enabled=True, base_url="https://gw.test/v1", api_key="sk-test", model_deep="gpt-4o", model_fast="gpt-4o")
    repaired = await music_song_art.storyboard(
        st, cfg, song_id="s9", title="夜", artist="歌手", album="专",
        subject="nijika", style="preset", material={"lyrics": "词", "lore": "", "mv": ""}, recent=[],
        transport=httpx.MockTransport(repair_handler),
    )
    assert calls == 2 and repaired["summary"] == "好引号" and "「晚安」" in repaired["subject"]


@pytest.mark.asyncio
async def test_unexpected_error_in_background_marks_the_row_failed(monkeypatch):
    """回归（11-16 线上）：后台准备画图时意外出错，这一行不能停在「画着」不报错，要记成失败让页面说出来。"""
    marked: list[tuple[str, str, str]] = []

    async def boom(st, **kw):
        raise AttributeError("'Client' object has no attribute 'aclose'")

    async def fake_mark(st, song_id, variant, error):
        marked.append((song_id, variant, error))

    monkeypatch.setattr(music_song_art, "_prepare_and_enqueue_inner", boom)
    monkeypatch.setattr(music_song_art, "_mark_failed", fake_mark)
    await music_song_art._prepare_and_enqueue(object(), song_id="s1", variant="nijika-auto", prefs={}, cfg=None)
    assert marked and marked[0][:2] == ("s1", "nijika-auto") and "AttributeError" in marked[0][2]


def test_new_subjects_styles_and_moment_helpers():
    """2026-11-16 用户点选（）的几项：画什么四种、画风「轮换」「限定范围」、跟着此刻走的季节和时段。"""
    raw = '{"summary": "排练室", "subject": "四人在排练", "scene": "示例街区 STARRY", "camera": "广角", "style": "别的画风", "style_key": "rella"}'
    lim = music_song_art.parse_board(raw, style="limited", pool=("film", "rella"))
    assert lim["style_key"] == "rella" and lim["style"] == ""
    with pytest.raises(music_song_art.BoardError):     # 挑了范围外的
        music_song_art.parse_board(raw, style="limited", pool=("film", "hechima"))
    rot = music_song_art.parse_board(raw.replace(', "style_key": "rella"', ""), style="rotate")
    assert rot["style"] == ""

    band = music_song_art.build_segments(title="あのバンド", artist="示例乐队", album="示例乐队", subject="example_band",
                                         style="limited", board=lim, ref_notes=[])
    assert band["subject"].startswith(music_song_art.KESSOKU_LOOK) and "示例成员A" in band["subject"]
    assert band["style"] == music_song_art.STYLE_CATALOG["rella"][1]
    view = music_song_art.build_segments(title="t", artist="a", album="b", subject="scenery", style="auto",
                                         board=music_song_art.parse_board(raw, style="auto"), ref_notes=[])
    assert "任何人物、人影" in view["avoid"] and view["style"] == "别的画风"
    pair = music_song_art.build_segments(title="t", artist="a", album="b", subject="nijika_cast", style="rotate",
                                         board=dict(rot, style_key="hechima"), ref_notes=["参考那位角色"])
    assert music_song_art.NIJIKA_LOOK in pair["subject"] and pair["style"] == music_song_art.STYLE_CATALOG["hechima"][1]
    for k in music_song_art.SUBJECTS:
        assert k in music_song_art.WHO_TEXT
    assert "style_key" in music_song_art.look_text("limited", pool=("film", "rella"))
    assert "Rella" in music_song_art.look_text("rotate", style_key="rella")
    assert music_song_art.clean_pool("") == music_song_art.DEFAULT_POOL
    assert music_song_art.clean_pool(["mignon", "x"]) == ("mignon",)
    assert music_song_art.atelier_title("夢", "example_band-rotate") == "曲绘 · 夢（乐队群像 · 轮换）"

    assert music_song_art._season(11, 16) == "晚秋" and music_song_art._season(1, 5) == "仲冬" and music_song_art._season(3, 1) == "初春"
    assert music_song_art._daypart(15) == "下午" and music_song_art._daypart(18) == "傍晚" and music_song_art._daypart(2) == "深夜"
    assert music_song_art._weather_word(61) == "小雨" and music_song_art._weather_word(3) == "阴" and music_song_art._weather_word("x") == ""


@pytest.mark.asyncio
async def test_rotation_picks_the_style_used_longest_ago():
    sealer = Sealer(base64.b64encode(b"k" * 32).decode())

    class _Conn:
        def __init__(self, keys):
            self.rows = [{"board": sealer.seal(json.dumps({"style_key": k}))} for k in keys]

        async def fetch(self, *a):
            return self.rows

    pool = ("film", "hechima", "rella")
    assert await music_song_art.pick_rotation(_Conn(["film", "hechima"]), sealer, pool) == "rella"   # 没用过的先
    assert await music_song_art.pick_rotation(_Conn(["rella", "film", "hechima"]), sealer, pool) == "hechima"   # 最久没用的
    assert await music_song_art.pick_rotation(_Conn([]), sealer, pool) == "film"


@pytest.mark.asyncio
async def test_moment_now_uses_weather_and_survives_its_failure():
    from datetime import datetime
    music_song_art._weather_cache.update(at=0.0, value=None)
    ok = httpx.MockTransport(lambda r: httpx.Response(200, json={"current": {"weather_code": 0, "temperature_2m": 18}}))
    text, bucket = await music_song_art.moment_now(ok, at=datetime(2026, 7, 3, 18, 5))
    # 传自然氛围描述，不再塞具体钟点或摄氏度数字自造陷阱
    assert text == "东京仲夏傍晚，微凉晴" and bucket == "仲夏·傍晚·晴"
    assert not any(ch.isdigit() for ch in text)
    music_song_art._weather_cache.update(at=0.0, value=None)
    bad = httpx.MockTransport(lambda r: httpx.Response(500))
    text2, bucket2 = await music_song_art.moment_now(bad, at=datetime(2026, 7, 3, 9, 0))
    assert text2 == "东京仲夏上午" and bucket2 == "仲夏·上午"
    music_song_art._weather_cache.update(at=0.0, value=None)


@pytest.mark.asyncio(loop_scope="session")
async def test_song_art_stored_in_gphotos_and_migrated(pool, clean, settings, monkeypatch, tmp_path):
    """连上 Google Photos 时曲绘自动上传进相册并清空数据库原图 bytea；历史曲绘也能一键迁过去。"""
    from test_gphotos import FakePhotos
    from hakoniwa import gphotos

    secret = f"sk-image-{SECRET_MARK}"
    png_new = _image("PNG", (60, 140, 220))
    png_old = _image("PNG", (210, 120, 40))

    class _PhotosWithBytes(FakePhotos):
        def __init__(self):
            super().__init__()
            self.stored: dict[str, bytes] = {}

        def handler(self, req: httpx.Request) -> httpx.Response:
            if req.url.path.endswith("/uploads") and req.method == "POST":
                self.uploads.append(req.content or b"")
                return httpx.Response(200, text=f"upload-token-{len(self.uploads)}")
            if req.url.path.endswith("/mediaItems:batchCreate"):
                body = json.loads(req.content)
                self._n += 1
                mid = f"media-{self._n}"
                tok = body["newMediaItemResults"] if "newMediaItemResults" in body else None
                _ = tok
                upload_tok = body["newMediaItems"][0]["simpleMediaItem"]["uploadToken"]
                idx = int(upload_tok.rsplit("-", 1)[-1]) - 1
                self.stored[mid] = self.uploads[idx]
                item = {
                    "id": mid,
                    "baseUrl": f"https://lh3.test/{mid}",
                    "productUrl": f"https://photos.google.com/{mid}",
                    "mediaMetadata": {"width": "10", "height": "20"},
                }
                self.media[mid] = item
                return httpx.Response(200, json={"newMediaItemResults": [{"status": {"code": 0}, "mediaItem": item}]})
            if "lh3.test" in str(req.url.host):
                mid = req.url.path.strip("/").split("=")[0]
                return httpx.Response(200, content=self.stored[mid], headers={"content-type": "image/png"})
            return super().handler(req)

    photos = _PhotosWithBytes()
    gw = _Gateway(secret, png_new)
    gw.set_png(png_new)
    gw.mode = "plain"
    story = _DirectStory(gw)

    monkeypatch.setattr(server.state, "google_transport", httpx.MockTransport(photos.handler), raising=False)
    local_settings = settings.model_copy(update={
        "dev_owner": True,
        "gallery_cache_dir": str(tmp_path / "gcache"),
    })

    with TestClient(_boot_direct(monkeypatch, local_settings, story), client=("127.0.0.1", 5000)) as tc:
        h = _save_gateway(tc, settings, secret)

        async with pool.acquire() as conn:
            await conn.execute(
                "INSERT INTO settings(key, value, updated_by) VALUES ($1, $2, 'test')",
                gphotos.KEY_TOKEN, server.state.sealer.seal("rt-test"),
            )
            await conn.execute(
                """INSERT INTO settings(key, value, updated_by) VALUES
                   ('mail.google_client_id', $1, 'test'), ('mail.google_client_secret', $2, 'test')
                   ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value""",
                "123-cid.apps.googleusercontent.com", server.state.sealer.seal("csec"),
            )
            # 造一条历史本地曲绘（未上相册）
            await conn.execute(
                """INSERT INTO music_song_art(song_id, variant, title, prompt, image, content_type, source, status)
                   VALUES ('legacy_s', 'song-auto', '旧曲绘', $1, $2, 'image/png', 'generated', 'ready')""",
                server.state.sealer.seal("old prompt"), png_old,
            )

        # 1) 新画的曲绘：自动存进 Google Photos，且数据库 image 被清空
        req = tc.post("/api/music/song-art", json={
            "song_id": "gp1", "title": "青い栞", "artist": "Galileo Galilei", "album": "Portal", "album_id": "al-gp",
        }, headers=h)
        assert req.status_code == 200 and req.json()["mode"] == "wait"
        done = _poll_until_done(tc, "gp1", "song-auto", h)
        assert done["mode"] == "art" and done["generated"] is True

        async with pool.acquire() as conn:
            row = await conn.fetchrow(
                "SELECT image, gallery_media_id, atelier_image_id FROM music_song_art WHERE song_id='gp1' AND variant='song-auto'"
            )
            ai_row = await conn.fetchrow(
                "SELECT image, gallery_media_id FROM atelier_images WHERE id=$1",
                int(row["atelier_image_id"]),
            )
        assert row["image"] is None and row["gallery_media_id"] is not None
        assert ai_row["image"] is None and ai_row["gallery_media_id"] == row["gallery_media_id"]

        # 仍可通过曲绘接口、画桌图片接口正常读回，且再次请求命中缓存
        assert tc.get(done["url"], headers=h).content == png_new
        assert tc.get(f"/api/atelier/images/{row['atelier_image_id']}/image", headers=h).content == png_new
        cached = tc.post("/api/music/song-art", json={
            "song_id": "gp1", "title": "青い栞", "artist": "Galileo Galilei", "album": "Portal", "album_id": "al-gp",
        }, headers=h).json()
        assert cached["mode"] == "art" and cached["reason"] == "cached"

        # 2) 历史曲绘一键迁进 Google Photos 并释放数据库 bytea
        mig = tc.post("/api/music/song-art/migrate-gphotos", json={"limit": 10}, headers=h)
        assert mig.status_code == 200
        mjson = mig.json()
        assert mjson["ok"] is True and mjson["migrated"] == 1 and mjson["failed"] == 0
        async with pool.acquire() as conn:
            old_row = await conn.fetchrow(
                "SELECT image, gallery_media_id, atelier_image_id FROM music_song_art WHERE song_id='legacy_s' AND variant='song-auto'"
            )
            old_ai = await conn.fetchrow(
                "SELECT image, gallery_media_id FROM atelier_images WHERE id=$1",
                int(old_row["atelier_image_id"]),
            )
        assert old_row["image"] is None and old_row["gallery_media_id"] is not None
        assert old_ai["image"] is None and old_ai["gallery_media_id"] == old_row["gallery_media_id"]
        assert tc.get("/api/music/song-art/legacy_s/image?v=song-auto", headers=h).content == png_old


def test_clean_refs_allows_four_and_filters_svg_and_ytimg():
    raw = [
        {"source": "url", "url": "https://upload.wikimedia.org/commons/1/Gthumb.svg", "role_note": "svg"},
        {"source": "url", "url": "https://i.ytimg.com/vi/abc/maxresdefault.jpg", "role_note": "yt"},
        {"source": "url", "url": "https://a.test/1.png", "role_note": "图1"},
        {"source": "url", "url": "https://a.test/2.jpg", "role_note": "图2"},
        {"source": "url", "url": "https://a.test/3.webp", "role_note": "图3"},
        {"source": "url", "url": "https://a.test/4.png", "role_note": "图4"},
        {"source": "url", "url": "https://a.test/5.png", "role_note": "超限丢掉"},
    ]
    cleaned = music_song_art._clean_refs(raw, allow_refs=True)
    assert [r["url"] for r in cleaned] == [
        "https://a.test/1.png", "https://a.test/2.jpg", "https://a.test/3.webp", "https://a.test/4.png",
    ]


@pytest.mark.asyncio
async def test_storyboard_can_search_web_and_read_page_images(monkeypatch):
    from hakoniwa.brain.llm import Config

    class _Pool:
        def acquire(self):
            class _Ctx:
                async def __aenter__(self):
                    return object()

                async def __aexit__(self, *a):
                    return None
            return _Ctx()

    def lore_handler(req: httpx.Request) -> httpx.Response:
        if req.url.host == "search.yahoo.co.jp":
            payload = {"props": {"pageProps": {"initialProps": {"pageData": {"algos": [
                {"title": "花譜 Official", "url": "https://kamitsubaki.example/artist/kaf/", "description": "官网"},
            ]}}}}}
            return httpx.Response(200, text=f'<script id="__NEXT_DATA__" type="application/json">{json.dumps(payload)}</script>')
        if req.url.host == "kamitsubaki.example":
            return httpx.Response(200, text='<html><title>KAF</title><body><img src="https://kamitsubaki.example/kaf_stand.jpg" alt="立绘"></body></html>')
        return httpx.Response(404)

    turn = 0

    def llm_handler(req: httpx.Request) -> httpx.Response:
        nonlocal turn
        turn += 1
        msgs = json.loads(req.content)["messages"]
        if turn == 1:
            return httpx.Response(200, json={"choices": [{"message": {"role": "assistant", "content": "", "tool_calls": [
                {"id": "c1", "type": "function", "function": {"name": "search_web", "arguments": '{"query":"花譜 公式"}'}},
            ]}, "finish_reason": "tool_calls"}], "usage": {"prompt_tokens": 5, "completion_tokens": 5}})
        if turn == 2:
            tool_out = json.loads(msgs[-1]["content"])
            assert tool_out["results"][0]["url"] == "https://kamitsubaki.example/artist/kaf/"
            return httpx.Response(200, json={"choices": [{"message": {"role": "assistant", "content": "", "tool_calls": [
                {"id": "c2", "type": "function", "function": {"name": "read_public_page", "arguments": '{"url":"https://kamitsubaki.example/artist/kaf/"}'}},
            ]}, "finish_reason": "tool_calls"}], "usage": {"prompt_tokens": 5, "completion_tokens": 5}})
        page_out = json.loads(msgs[-1]["content"])
        assert any(im["url"] == "https://kamitsubaki.example/kaf_stand.jpg" for im in page_out["images"])
        board = {
            "summary": "雨夜舞台前的花譜",
            "subject": "花譜站在灯影下轻轻举手",
            "scene": "空旷的暗红色剧场幕布前",
            "camera": "中景平视，冷蓝顶光与暖琥珀侧光",
            "style": "",
            "refs": [{"source": "url", "url": "https://kamitsubaki.example/kaf_stand.jpg", "role_note": "参考花譜发色与五官"}],
        }
        return httpx.Response(200, json={"choices": [{"message": {"role": "assistant", "content": json.dumps(board, ensure_ascii=False)}, "finish_reason": "stop"}],
                                         "usage": {"prompt_tokens": 5, "completion_tokens": 5}})

    st = type("St", (), {"pool": _Pool(), "sealer": None, "settings": None, "lore_transport": httpx.MockTransport(lore_handler)})()
    cfg = Config(kind="openai", enabled=True, base_url="https://gw.test/v1", api_key="sk-test", model_deep="gpt-4o", model_fast="gpt-4o")
    board = await music_song_art.storyboard(
        st, cfg, song_id="kaf-1", title="アクト", artist="花譜", album="アクト (Cover)",
        subject="character", style="preset", material={"lyrics": "歌词", "lore": "", "mv": ""}, recent=[],
        transport=httpx.MockTransport(llm_handler),
    )
    assert turn == 3 and board["refs"][0]["url"] == "https://kamitsubaki.example/kaf_stand.jpg"


@pytest.mark.asyncio(loop_scope="session")
async def test_nijika_mcp_lore_and_song_art_direct_draw(pool, clean, settings, monkeypatch):
    from types import SimpleNamespace
    from starlette.requests import Request
    from hakoniwa import mcp_tools
    from hakoniwa.auth import Principal

    png_out = _image("PNG", (60, 140, 210))
    png_ref = _image("PNG", (220, 120, 160))
    gw = _Gateway(f"sk-image-{SECRET_MARK}", png_out)
    gw.set_png(png_out)
    gw.mode = "plain"
    story = _ToolStory(gw)

    def web_handler(req: httpx.Request) -> httpx.Response:
        if req.url.host == "kamitsubaki.example" and req.url.path == "/kaf.jpg":
            return httpx.Response(200, content=png_ref, headers={"content-type": "image/png"})
        if req.url.host == "search.yahoo.co.jp":
            payload = {"props": {"pageProps": {"initialProps": {"pageData": {"algos": [
                {"title": "花譜 Official", "url": "https://kamitsubaki.example/artist/kaf/", "description": "公式"},
            ]}}}}}
            return httpx.Response(200, text=f'<script id="__NEXT_DATA__" type="application/json">{json.dumps(payload)}</script>')
        return httpx.Response(404)

    monkeypatch.setattr(atelier, "_fetch_transport", httpx.MockTransport(web_handler))
    monkeypatch.setattr(atelier, "_worker", {"loop": None, "tasks": set()})

    sealer = Sealer(settings.seal_key.get_secret_value())
    async with pool.acquire() as conn:
        await conn.execute(
            """INSERT INTO settings(key, value, updated_by) VALUES
               ('llm.enabled','1','test'), ('llm.base_url','https://gw.test/v1','test'),
               ('llm.api_key',$1,'test'), ('llm.model_image','gpt-image-1','test'),
               ('llm.model_deep','gpt-4o','test'), ('llm.model_fast','gpt-4o','test')
               ON CONFLICT (key) DO UPDATE SET value=EXCLUDED.value""",
            sealer.seal(f"sk-image-{SECRET_MARK}"),
        )

    async def _cfg():
        async with pool.acquire() as conn:
            from hakoniwa.brain.llm import load_config
            return await load_config(conn, sealer)

    st = SimpleNamespace(
        pool=pool, sealer=sealer, settings=settings,
        lore_transport=httpx.MockTransport(web_handler),
        llm_transport=httpx.MockTransport(story.handler),
        brain=SimpleNamespace(now_fn=lambda: __import__("datetime").datetime.now(__import__("datetime").timezone.utc), config=_cfg),
    )
    who = Principal(kind="key", name="nijika", scopes=frozenset({"nijika"}))
    ctx = SimpleNamespace(request_context=SimpleNamespace(request=Request({
        "type": "http", "http_version": "1.1", "method": "POST", "scheme": "http", "path": "/mcp",
        "raw_path": b"/mcp", "query_string": b"", "headers": [], "client": ("127.0.0.1", 5000),
        "server": ("test", 80), "state": {"principal": who},
    })))
    prev = mcp_tools._state
    mcp_tools.bind(st)
    try:
        web_out = await mcp_tools.hakoniwa_nijika_music("lore", ctx, kind="web", q="花譜 公式")
        assert web_out["ok"] is True and web_out["results"][0]["url"] == "https://kamitsubaki.example/artist/kaf/"

        drawn = await mcp_tools.hakoniwa_nijika_music(
            "song_art", ctx, action="draw", song_id="kaf-act", title="アクト", artist="花譜", album="アクト (Cover)",
            subject="character", style="preset",
            segments={"subject": "花譜站在剧场红幕前仰望晴空", "scene": "宽阔空灵的剧场舞台边缘", "camera": "中近景"},
            refs=[{"url": "https://kamitsubaki.example/kaf.jpg", "role_note": "花譜官方立绘"}],
            note="助手亲自找好花譜立绘来画",
        )
        assert drawn["ok"] is True and drawn["ref_count"] == 1 and drawn["variant"] == "character-preset"
        # 等画桌后台生成结束
        for _ in range(100):
            status = await mcp_tools.hakoniwa_nijika_music("song_art", ctx, action="status", song_id="kaf-act")
            if status["variants"] and status["variants"][0]["status"] == "ready":
                break
            await __import__("asyncio").sleep(0.03)
        assert status["variants"][0]["status"] == "ready"
        assert status["variants"][0]["refs"][0]["source"] == "https://kamitsubaki.example/kaf.jpg"
        assert len(story.edits) == 1
    finally:
        for t in list(atelier._worker.get("tasks") or ()):
            t.cancel()
        if atelier._worker.get("tasks"):
            await __import__("asyncio").gather(*list(atelier._worker["tasks"]), return_exceptions=True)
        mcp_tools.bind(prev)


@pytest.mark.asyncio
async def test_song_art_cleanup_no_dead_rotation_no_style_fighting_and_unified_film_check():
    """2026-11-23 瘦身重构验收：
    - 删除死掉的 COMPOSITION_ROTATION 轮换代码与 .replace() 提示词补丁；
    - 拆掉 BAN_ZH 与画风/情绪的正负打架，只守画质底线；
    - 统一自动分镜与助手直画两条路的胶片暗房后处理判定；
    - 放宽用户重画意见上限到 1000 字。"""
    m = music_song_art
    assert not hasattr(m, "COMPOSITION_ROTATION")
    assert not hasattr(m, "pick_composition")
    assert not hasattr(m, "BOARD_SYSTEM_CLASSIC")
    assert "@@" not in m.BOARD_SYSTEM and "黑名单" not in m.BOARD_SYSTEM
    assert m.USER_NOTE_MAX == 1000

    # 负面词不再与 mignon / 明快舞台曲打架
    board = {"summary": "s", "subject": "少女回头大笑", "scene": "春日街角", "camera": "中景", "style": "", "style_key": "mignon"}
    mig = m.build_segments(subject="nijika", style="rotate", board=board, ref_notes=[])
    assert mig["style"] == m.STYLE_CATALOG["mignon"][1]
    for bad in ("mignon", "油亮皮肤", "商业布光", "夸张裂嘴大笑"):
        assert bad not in mig["avoid"], bad

    # 统一暗房后处理判定口径
    assert m.should_apply_film_postprocess(style="preset", style_key="film") is True
    assert m.should_apply_film_postprocess(style="preset", style_key="pencil") is False
    assert m.should_apply_film_postprocess(style="rotate", style_key="film") is True
    assert m.should_apply_film_postprocess(variant="nijika-preset", style_text="") is True
    assert m.should_apply_film_postprocess(style="auto", style_text="35mm 胶片手绘") is True
    assert m.should_apply_film_postprocess(style="auto", style_text="1980s city-pop") is False

    # recent_boards 精简单一路径
    sealer = Sealer(base64.b64encode(b"k" * 32).decode())

    class _Conn:
        async def fetch(self, *a):
            return [{"title": "歌", "variant": "character-preset", "board": sealer.seal(json.dumps(board, ensure_ascii=False))}]

    recent = await m.recent_boards(_Conn(), sealer)
    assert len(recent) == 1 and "春日街角" in recent[0] and "中景" in recent[0]


@pytest.mark.asyncio
async def test_official_images_skip_single_failure_and_storyboard_keeps_model_refs_with_cast(monkeypatch):
    """官方立绘单张下载失败不连坐；命中已知作品时分镜仍允许模型联网补充 refs（不强制清空）。"""
    png = _image("PNG", (200, 120, 80))

    async def fake_fetch(url: str) -> bytes:
        if "sumika" in url:
            raise atelier.AtelierError("404")
        return png

    monkeypatch.setattr(atelier, "fetch_web_image", fake_fetch)
    got = await music_song_art._official_images("Lilja Katsuragi & Sumika Shiun", "Gakuen Idolmaster")
    assert len(got) == 1 and got[0][0] == LILJA_URL

    # 命中已知作品时 storyboard 依然保留模型查回来的 board["refs"]
    from hakoniwa.brain.llm import Config
    reply_json = json.dumps({
        "summary": "合唱舞台",
        "subject": "两人在舞台上并肩唱歌",
        "scene": "暮色礼堂",
        "camera": "中景平视",
        "style": "TV动画风",
        "refs": [{"source": "url", "url": "https://art.test/extra_role.png", "role_note": "补充另一位角色立绘"}],
    }, ensure_ascii=False)
    tr = httpx.MockTransport(lambda req: httpx.Response(200, json={
        "choices": [{"message": {"role": "assistant", "content": reply_json}, "finish_reason": "stop"}],
        "usage": {"prompt_tokens": 10, "completion_tokens": 10},
    }))
    cfg = Config("openai", "https://gw.test/v1", "sk", "m-deep", "m-fast", True)
    cast = music_song_art.library_cast("Lilja Katsuragi & Sumika Shiun", "Gakuen Idolmaster")
    board = await music_song_art.storyboard(
        object(), cfg, song_id="s1", title="Campus mode!!", artist="Lilja Katsuragi & Sumika Shiun",
        album="Gakuen Idolmaster", subject="song", style="auto", cast=cast,
        material={"lyrics": "", "lore": "", "mv": ""}, recent=[], transport=tr,
    )
    assert len(board["refs"]) == 1 and board["refs"][0]["url"] == "https://art.test/extra_role.png"


def test_fixed_style_gets_its_own_variant_and_prompt():
    """回归（11-18）：新加的画风只在「轮换」里看得到、没法直接选。现在可以固定任意一种：提示词用那种画风，
    每种固定画风各存一张（固定胶片还叫 xxx-preset，和以前画的接得上）。"""
    assert music_song_art.variant_of("character", "preset") == "character-preset"
    assert music_song_art.variant_of("character", "preset", "film") == "character-preset"
    assert music_song_art.variant_of("character", "preset", "pencil") == "character-preset.pencil"
    assert music_song_art.variant_of("character", "rotate", "pencil") == "character-rotate"
    assert "character-preset.pencil" in music_song_art.VARIANTS and "nijika-preset.riso" in music_song_art.VARIANTS
    assert "character-preset.film" not in music_song_art.VARIANTS and "character-preset.oil" not in music_song_art.VARIANTS
    assert music_song_art.variant_label("character-preset.pencil") == "原作角色 · 彩铅水粉绘本"
    assert music_song_art.variant_label("nijika-preset") == "助手 · 胶片水彩" and music_song_art.variant_label("x-y") == ""
    assert music_song_art.atelier_title("夢", "song-preset.citypop") == "曲绘 · 夢（这首歌 · City Pop）"
    assert "彩铅水粉绘本" in music_song_art.look_text("preset", style_key="pencil") and "35mm 胶片实景与纸本水彩" in music_song_art.look_text("preset")
    board = {"summary": "s", "subject": "少女回头", "scene": "春日街角", "camera": "中景", "style": "", "style_key": "pencil"}
    segs = music_song_art.build_segments(subject="song", style="preset", board=board, ref_notes=[])
    assert segs["style"] == music_song_art.STYLE_CATALOG["pencil"][1]
    assert music_song_art._PIN_URL_RE.match("/api/music/song-art/s1/image?v=character-preset.pencil&t=12")
    for k in ("tv", "movie", "citypop", "watercolor", "editorial", "popmanga", "gouache", "riso", "pencil", "pastel", "marker"):
        assert k in music_song_art.STYLE_CATALOG
