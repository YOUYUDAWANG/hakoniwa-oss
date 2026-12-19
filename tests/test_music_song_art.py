"""听歌曲绘 v2：分镜解绑 + 工具联网查歌 + 网络/封面参考图 + 画桌串行队列 + 重画与解绑专辑复用。"""

from __future__ import annotations

import io
import contextlib
import base64
import json
import re
import subprocess
import time
from pathlib import Path

from types import SimpleNamespace

import httpx
from PIL import Image
import pytest
from starlette.testclient import TestClient

from hakoniwa import atelier, music_art_ideas, music_cast_catalog as mcc, music_lore, music_song_art, music_talk, nenrin, server
from hakoniwa.auth import create_key
from hakoniwa.seal import Sealer

from fakes import FakeNenrin
from test_image_model import SECRET_MARK, _Gateway, _no_secret
from test_space_wallpaper import _image

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture(autouse=True)
def _fixed_lyric_side(monkeypatch, request):
    """画完看图判歌词贴哪边是单独一次模型调用；别的测试固定回 left，免得混进假网关的分镜请求记录。"""
    if "locate_lyric_side" not in request.node.name:
        async def fixed(st, raw):
            return "left"

        monkeypatch.setattr(music_song_art, "locate_lyric_side", fixed)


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
    assert "avoid" not in auto      # 分镜不再自带禁词

    film = music_song_art.parse_board(raw, style="preset", allow_refs=False)
    assert film["style"] == ""
    assert film["refs"] == []

    with pytest.raises(music_song_art.BoardError):
        music_song_art.parse_board("没有 JSON", style="auto")
    with pytest.raises(music_song_art.BoardError):
        music_song_art.parse_board('{"summary": "x", "subject": "y", "scene": "z", "camera": ""}', style="preset")
    with pytest.raises(music_song_art.BoardError):
        music_song_art.parse_board('{"summary": "x", "subject": "y", "scene": "z", "camera": "c", "style": ""}', style="auto")

    # 画这首歌：不硬塞虹夏、不写死左2/3模板、不在正向提示词塞歌名与专辑名诱发出字
    segs = music_song_art.build_segments(
        title="Campus mode!!", artist="Unlisted Singer", album="Some LIVE3",
        subject="song", style="auto", board=auto, ref_notes=["参考发型"],
    )
    assert "伊地知虹夏" not in segs["subject"] and "5.5 头身" not in segs["subject"]
    assert "参考图说明（第 1 张：参考发型）" in segs["subject"] and "服装和动作按本次描述" in segs["subject"]
    assert "不要照搬参考图的构图" not in segs["subject"]
    assert "Campus mode!!" not in segs["subject"] and "Campus mode!!" not in segs["scene"]
    assert "Some LIVE3" not in segs["subject"] and "Some LIVE3" not in segs["scene"]
    assert "右侧三分之一" not in segs["subject"]
    # 2026-11-28 用户看对比样图后拍板：版式不写死，构图听分镜的，歌词由界面按主体落点换边
    assert "完全铺满" in segs["scene"]
    for pinned in ("右侧", "左侧", "左半幅", "留白"):
        assert pinned not in segs["scene"] and pinned not in music_song_art.BOARD_SYSTEM
    assert segs["style"] == "1980s city-pop"
    assert segs["avoid"] == music_song_art.BAN_ZH
    assert segs["avoid"].count("水印") == 1 and "杂乱文字" not in segs["avoid"]
    assert "16:10 横幅插画" in segs["scene"] and "Wide" not in segs["scene"] and "photorealistic" not in segs["avoid"]
    assert "用中文写" in music_song_art.BOARD_SYSTEM and "英文：" not in music_song_art.BOARD_SYSTEM
    assert "album_cover" not in music_song_art.BOARD_SYSTEM and "黑名单" not in music_song_art.BOARD_SYSTEM

    # 画虹夏 + 胶片预设：写死纯 2D 虹夏 V2 母版和胶片水彩，大远景自动精简锁骨手腕微距词；负面词只守画质底线
    her = music_song_art.build_segments(
        title="光れ", artist="鹿乃", album="yuanfen",
        subject="nijika", style="preset", board=film, ref_notes=[],
    )
    assert music_song_art.NIJIKA_LOOK in her["subject"] and SLENDER in her["subject"]
    assert "《ぼっち・ざ・ろっく！》的伊地知虹夏" in her["subject"] and "Nijika Ijichi" not in her["subject"]
    assert her["style"] == FILM and "35mm 胶片颗粒" in her["style"] and "Portra 400" in her["style"]
    assert "100% 纯 2D" in her["style"] and "温暖的琥珀金光" not in her["style"]
    assert her["avoid"] == music_song_art.BAN_ZH

    assert music_song_art.prompt_segments("旧模板文字")["subject"] == "旧模板文字"
    assert music_song_art.atelier_title("星の夜", "nijika-preset") == "曲绘 · 星の夜（虹夏 · 胶片水彩）"

    # 手机专属竖屏曲绘：默认归一化 iPhone 原生 9:19.5（852x1846，兼容旧 1024x1824 / 9:16 别名），亦可选 2:3 海报（1024x1536），桌面默认 1536x1024
    assert music_song_art.resolve_art_size("portrait") == "852x1846"
    assert music_song_art.resolve_art_size("mobile") == "852x1846"
    assert music_song_art.resolve_art_size("9:19.5") == "852x1846"
    assert music_song_art.resolve_art_size("9:16") == "852x1846"
    assert music_song_art.resolve_art_size("852x1846") == "852x1846"
    assert music_song_art.resolve_art_size("1024x1824") == "852x1846"
    assert music_song_art.resolve_art_size("2:3") == "1024x1536"
    assert music_song_art.resolve_art_size("1024x1536") == "1024x1536"
    assert music_song_art.resolve_art_size("") == "1536x1024"
    assert music_song_art.art_orientation(852, 1846) == "portrait"
    assert music_song_art.art_orientation(941, 1672) == "portrait"
    assert music_song_art.art_orientation(1536, 1024) == "landscape"
    assert music_song_art.size_orientation("852x1846") == "portrait"
    assert music_song_art.size_orientation("1024x1824") == "portrait"
    assert music_song_art.size_orientation("1536x1024") == "landscape"
    mobile_segs = music_song_art.build_segments(
        title="光れ", artist="鹿乃", album="yuanfen",
        subject="song", style="preset", board=film, ref_notes=[], size="852x1846",
    )
    assert "9:19.5 手机全屏竖屏画幅" in mobile_segs["scene"]
    assert "16:10 横幅插画" not in mobile_segs["scene"]
    poster_segs = music_song_art.build_segments(
        title="光れ", artist="鹿乃", album="yuanfen",
        subject="song", style="preset", board=film, ref_notes=[], size="1024x1536",
    )
    assert "2:3 竖幅手机海报插画" in poster_segs["scene"]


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
        assert prefs0["style_pool"] == list(music_song_art.STYLE_CATALOG) and len(prefs0["style_pool"]) == 13
        for added_key in ("cel90s", "monotype", "oilpastel", "oil", "signac", "shinhanga", "xilmo", "impasto", "pissarro"):
            assert added_key in music_song_art.STYLE_CATALOG
        for demoted_key in ("cyanotype", "riso", "aquatint", "papercut", "mineral", "genga", "fechin", "croquis", "nihonga", "movie", "editorial"):
            assert demoted_key not in music_song_art.STYLE_CATALOG and demoted_key in music_song_art.ALL_STYLE_CATALOG
        assert music_song_art.clean_pool(list(music_song_art._PREV_14_DEFAULT_POOL_SET)) == music_song_art.DEFAULT_POOL
        assert music_song_art.clean_pool(list(music_song_art._PREV_19_DEFAULT_POOL_SET)) == music_song_art.DEFAULT_POOL
        assert music_song_art.clean_pool(list(music_song_art._PREV_20_DEFAULT_POOL_SET)) == music_song_art.DEFAULT_POOL
        assert music_song_art.clean_pool(list(music_song_art._PREV_22_DEFAULT_POOL_SET)) == music_song_art.DEFAULT_POOL
        assert music_song_art.clean_pool(list(music_song_art._PREV_11_DEFAULT_POOL_SET)) == music_song_art.DEFAULT_POOL
        assert "double_exp" not in music_song_art.DIRECTOR_CHIPS
        merged_cam = music_song_art.merge_director_note("", ["double_exp", "frame_in_frame"])
        assert "双重曝光" not in merged_cam and "画中画框景" in merged_cam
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
        # 画图面板记住上次选的张数（2026-11-28 用户点选「记住上次选的」）
        assert prefs0["draw_count"] == 1
        for bad in (0, 10, "3", True, 1.5):
            assert tc.post("/api/music/song-art/settings", json={"draw_count": bad}, headers=h).status_code == 400
        assert tc.post("/api/music/song-art/settings", json={"draw_count": 6}, headers=h).json()["draw_count"] == 6
        assert tc.get("/api/music/song-art/settings", headers=h).json()["draw_count"] == 6
        tc.post("/api/music/song-art/settings", json={"draw_count": 1}, headers=h)
        assert tc.post("/api/music/song-art/settings", json={"style_fixed": "unknown_style"}, headers=h).status_code == 400
        assert tc.post("/api/music/song-art/settings", json={"style_fixed": "oil"}, headers=h).json()["style_fixed"] == "oil"
        assert tc.post("/api/music/song-art/settings", json={"style_fixed": "pencil"}, headers=h).json()["style_fixed"] == "pencil"
        tc.post("/api/music/song-art/settings", json={"style_fixed": "film"}, headers=h)
        assert {unit["key"] for work in prefs0["cast_catalog"] for unit in work["units"]} == set(mcc.CAST_CATALOG)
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
        # 一首歌多张可切换（ref）：这首画过的两张都列得出来，新的在前，地址能取到图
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
    assert "suspendSongArt()" in stage and "batchDrawSongArt" in stage and "songArtQueue" in stage
    popover = (ROOT / "hakoniwa/static/space/music-art-popover.js").read_text(encoding="utf-8")
    assert "生图队列" in popover and "STYLE_SWATCH_URL" not in popover
    space = ROOT / "hakoniwa/static/space"
    for name in ("music-art-popover.js", "music-parts.js", "music-song-art.js", "music-stage-view.js"):
        with (space / name).open("rb") as source:
            checked = subprocess.run(["node", "--input-type=module", "--check"], stdin=source, capture_output=True, text=True, timeout=10)
        assert checked.returncode == 0, f"{name}\n{checked.stderr}"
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

LILJA_URL = "https://gakuen.idolmaster-official.jp/assets/img/idol/lilja/default.png"
SUMIKA_URL = "https://gakuen.idolmaster-official.jp/assets/img/idol/sumika/default.png"
_REF_MARK = "参考图只用来认五官"


def test_character_song_cast_and_official_art_urls(monkeypatch):
    """角色曲、团体曲从曲库歌手/专辑认出日文原名与官方立绘地址，五人以上最多取四张；有人缺图整组退回纯日文名。"""
    urls = music_song_art.official_art_urls("Lilja Katsuragi & Sumika Shiun", "Gakuen Idolmaster")
    assert urls == [LILJA_URL, SUMIKA_URL]
    cast = music_song_art.library_cast("Lilja Katsuragi & Sumika Shiun", "Gakuen Idolmaster")
    assert cast is not None and cast.line == "『学園アイドルマスター』（学マス）の葛城リーリヤ と 紫雲清夏"

    # 顺序跟歌手署名走
    jp_cast = music_song_art.library_cast("紫雲清夏、葛城リーリヤ", "学マス")
    assert jp_cast is not None and jp_cast.line == "『学園アイドルマスター』（学マス）の紫雲清夏 と 葛城リーリヤ"

    # 团体曲识别出全员日文名与 4 人官方参考立绘
    band_cast = music_song_art.library_cast("Kessoku Band", "Bocchi the Rock!")
    assert band_cast is not None and band_cast.line == "『ぼっち・ざ・ろっく！』（ぼざろ）の後藤ひとり と 伊地知虹夏 と 山田リョウ と 喜多郁代"
    assert len(music_song_art.official_art_urls("Kessoku Band", "Bocchi the Rock!")) == 4

    # 专辑只有作品名而歌手不是角色、跨作品冲突、或只有虹夏一人时，返回 None
    assert music_song_art.library_cast("YOASOBI", "学園アイドルマスター") is None
    assert music_song_art.library_cast("葛城リーリヤ", "ぼっち・ざ・ろっく！") is None
    assert music_song_art.library_cast("Nijika Ijichi", "Bocchi the Rock!") is None

    # 五个人都有图：上限已放宽到 16 张，五张按歌手署名顺序全部保留
    capped = music_song_art.official_art_urls(
        "Temari Tsukimura, Lilja Katsuragi, Sumika Shiun, Kotone Fujita, Saki Hanami",
        "学マス",
    )
    assert [u.rsplit("/", 2)[-2] for u in capped] == ["temari", "lilja", "sumika", "kotone", "saki"]

    # 两个人里有一个缺地址：不再一人缺图全员连坐，有谁的图带谁的图
    monkeypatch.delitem(music_song_art._OFFICIAL_ART, ("学園アイドルマスター", "紫雲清夏"))
    assert music_song_art.official_art_urls("Lilja Katsuragi & Sumika Shiun", "Gakuen Idolmaster") == [LILJA_URL]


def test_player_wiring_is_click_only_and_the_player_script_passes():
    fx = (ROOT / "hakoniwa/static/space/stage-fx.js").read_text(encoding="utf-8")
    assert "function previewSongArt" in fx and "function clearSongArt" in fx
    shell = (ROOT / "hakoniwa/static/space/space-shell.js").read_text(encoding="utf-8")
    assert "previewSongArt(src, false)" in shell and "clearSongArt()" in shell
    stage = (ROOT / "hakoniwa/static/space/music-stage-view.js").read_text(encoding="utf-8")
    popover = (ROOT / "hakoniwa/static/space/music-art-popover.js").read_text(encoding="utf-8")
    ui = stage + "\n" + popover
    assert "曲绘背景" in stage and "toggleSongArt({ intent:" in stage and "画新的曲绘" in ui and "本曲曲绘" in ui
    assert "画谁" in ui and "画风" in ui and "同专辑共用一张" in ui and "自动画" in ui and "当壁纸" in ui
    r = subprocess.run(["node", str(Path(__file__).parent / "test_music_song_art.mjs")], capture_output=True, text=True, timeout=30)
    assert r.returncode == 0, r.stdout + r.stderr


@pytest.mark.parametrize("name", ["music_art_intent_behavior", "music_art_hydration_behavior", "music_art_casts_behavior"])
def test_new_art_state_node_contracts(name):
    r = subprocess.run(["node", str(Path(__file__).parent / f"{name}.mjs")], capture_output=True, text=True, timeout=15)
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
    assert music_song_art.atelier_title("星の夜", "nijika-preset") == "曲绘 · 星の夜（虹夏 · 胶片水彩）"


def test_segments_keep_known_cast_and_isolate_scenery_and_kessoku():
    """角色曲写日文原名与中文参考图说明（无中英硬粘连）；风景与结束バンド绝不混入外部作品角色。"""
    board = {
        "summary": "雨站", "subject": "并肩跑过走廊", "scene": "雨后的教学楼走廊", "camera": "低角度中景",
        "style": "city-pop cel", "avoid": "", "refs": [],
    }
    segs = music_song_art.build_segments(
        title="Campus mode!!", artist="Lilja Katsuragi & Sumika Shiun", album="Gakuen Idolmaster",
        subject="song", style="auto", board=board, attach_official=True,
    )
    assert "『学園アイドルマスター』（学マス）の葛城リーリヤ と 紫雲清夏" in segs["subject"]
    assert _REF_MARK in segs["subject"] and "头身" in segs["subject"]
    assert "Draw these characters" not in segs["subject"]
    assert "5.5 头身" not in segs["subject"] and music_song_art.NIJIKA_LOOK not in segs["subject"]
    assert "完全铺满" in segs["scene"] and segs["style"] == "city-pop cel"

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
    assert "任何人物、人影" in scenery["avoid"]

    # 回归（2026-11-17）：选「虹夏同框」听角色曲时，既带虹夏母版，也写明同框角色日文原名与专属参考图说明
    pair = music_song_art.build_segments(
        title="Campus mode!!", artist="Lilja Katsuragi & Sumika Shiun", album="Gakuen Idolmaster",
        subject="nijika_cast", style="preset", board=board, attach_official=True,
    )
    assert music_song_art.NIJIKA_LOOK in pair["subject"] and "同框角色：『学園アイドルマスター』" in pair["subject"]
    assert "不要套到伊地知虹夏身上" in pair["subject"]


class _DirectStory:
    """假网关：文字模型直接回分镜，不调工具。带参考图的生图记在 edits 里。"""

    def __init__(self, gw: _Gateway):
        self.gw = gw
        self.mode = "ok"
        self.asks: list[str] = []
        self.systems: list[str] = []
        self.edits: list[dict] = []

    def handler(self, req: httpx.Request) -> httpx.Response:
        if req.url.path.endswith("/images/edits"):
            self.edits.append({"path": req.url.path, "raw": req.content})
            return httpx.Response(200, json={"data": [{"b64_json": base64.b64encode(self.gw.png).decode()}]})
        if req.url.path.endswith("/chat/completions"):
            body = json.loads(req.content)
            ask = next(str(m.get("content") or "") for m in body["messages"] if m.get("role") == "user")
            self.asks.append(ask)
            self.systems.append(str(body["messages"][0]["content"]))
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
async def test_art_form_default_auto_and_manual_snapshot(pool, clean, settings, monkeypatch):
    secret = f"sk-image-{SECRET_MARK}"
    png = _image("PNG", (20, 120, 200))
    gw = _Gateway(secret, png)
    gw.set_png(png)
    gw.mode = "plain"
    story = _DirectStory(gw)
    root = "/api/music/song-art"
    with TestClient(_boot_direct(monkeypatch, settings, story), client=("127.0.0.1", 5000)) as tc:
        h = _save_gateway(tc, settings, secret)
        prefs = root + "/settings"
        assert tc.get(prefs, headers=h).json()["art_form"] == "classic"
        assert tc.post(prefs, json={"art_form": ["bad"]}, headers=h).status_code == 400
        assert tc.post(prefs, json={"art_form": "place"}, headers=h).json()["art_form"] == "place"
        base = {"title": "星座になれたら", "artist": "結束バンド"}
        for song, path, extra, choice in [
            ("form-fav", root, {"auto": True}, "place"),
            ("form-batch", root + "/batch", {"auto": True}, "place"),
            ("form-user", root + "/batch", {"intent": {"subject": "song", "cast": {}, "cast_count": "auto",
                "style": "auto", "style_pool": ["film"], "style_fixed": "film", "art_form": "rhythm"}}, "rhythm"),
        ]:
            made = tc.post(path, json={**base, "song_id": song, **extra}, headers=h).json()
            assert made["mode"] == "wait", made
            assert _poll_until_done(tc, song, "song-auto", h)["mode"] == "art"
            assert music_song_art.ART_FORMS[choice] in story.systems[-1]
            assert "画面以人物为中心" not in story.systems[-1]
            assert "按歌曲决定是否有人" in story.asks[-1]
        assert not story.edits
        assert tc.get(prefs, headers=h).json()["art_form"] == "place"
        assert tc.post(prefs, json={"art_form": "classic"}, headers=h).json()["art_form"] == "classic"


def test_art_form_respects_explicit_roles_and_no_people():
    art = music_song_art
    assert art._form_system({}) == art.BOARD_SYSTEM
    for subject, deck in (("cast", None), ("character", None), ("scenery", None), ("song", {"image_ids": [1]})):
        prefs = {"subject": subject, "art_form": "metaphor"}
        material = {}
        art._form_material(material, prefs, deck)
        assert not material.get("open_subject")
        assert art.ART_FORMS["metaphor"] in art._form_system(material, batch=True)
        assert art.draw_plan_context(prefs, "")["art_form"] == "metaphor"
    common = dict(artist="結束バンド", style="auto", board={"subject": "列车窗边映出人影"})
    segments = art.build_segments(subject="open", **common)
    assert "头身" not in segments["subject"] and segments["subject"].startswith("列车")
    assert "人影" not in segments["avoid"]
    assert "人影" in art.build_segments(subject="scenery", **common)["avoid"]


def test_song_art_character_lighting_reaches_board_and_image_once():
    art = music_song_art
    light = art.ideas.FIGURE_LIGHT
    for form in ("classic", "interpret", "shadow", "cinema", "place"):
        for batch in (True, False):
            assert art._form_system({"art_form": form}, batch=batch).count(light) == 1
        board = dict(form=form, scene="雨后的港口", camera="侧逆光", style_key="film")
        for subject in ("open", "nijika", "scenery"):
            seg = art.build_segments(subject=subject, style="preset", board=board)
            assert atelier.compose_prompt(seg).count(light) == (0 if subject == "scenery" else 1)
            assert "雨后的港口" in seg["scene"] and "侧逆光" in seg["light"]


def test_one_shot_look_is_validated_and_persisted_as_a_copy():
    from hakoniwa import music_art_catalog, music_art_presets

    with pytest.raises(ValueError, match="本次造型"):
        music_art_presets.normalize_look_snapshot({"params": {}, "note": {"unexpected": True}})
    look = music_art_presets.normalize_look_snapshot({
        "params": {"focus": "atmosphere", "extra": "ignored"}, "note": "合成  造型",
    })
    assert look["note"] == "合成 造型"
    assert "extra" not in look["params"]
    snapshot = music_art_catalog.draw_plan_context({"look_snapshot": look}, "")
    look["params"]["focus"] = "auto"
    assert snapshot["look_snapshot"]["params"]["focus"] == "atmosphere"
    assert music_art_catalog.draw_plan_context({}, "") is None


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
                await conn.execute(
                    """UPDATE music_song_art SET cast_plan =
                       '{"look_snapshot":{"params":{"focus":"atmosphere"},"note":"合成造型恢复标记"}}'::jsonb
                       WHERE song_id = 'r1'"""
                )
                await conn.execute(
                    """INSERT INTO music_song_art (song_id, variant, title, status, cast_plan)
                       VALUES ('r4', 'zzz_aod-auto', '旧指定', 'pending', '{"members":["爱芮"],"count":"all"}'::jsonb),
                              ('r5', 'mix-auto', '旧混搭', 'pending', '{"cast":{"zzz_aod":["南宫羽"]},"count":"all"}'::jsonb),
                              ('r6', 'mix-auto', '旧灵感', 'pending', '{"idea_cast":{"zzz_aod":["爱芮"]},"count":"all"}'::jsonb)"""
                )

        async def rows():
            async with server.state.pool.acquire() as conn:
                return {r["song_id"]: (r["status"], r["error"]) for r in await conn.fetch("SELECT song_id, status, error FROM music_song_art")}

        tc.portal.call(seed)
        assert tc.portal.call(music_song_art.resume_pending, server.state) == 1
        done = _poll_until_done(tc, "r1", "song-auto", h)
        assert done["mode"] == "art" and done["generated"] is True, (done, tc.portal.call(rows))
        assert "星の夜" in story.asks[0]
        assert "合成造型恢复标记" in story.asks[0]
        got = tc.portal.call(rows)
        assert got["r1"][0] == "ready"
        for retired in ("r4", "r5", "r6"):
            assert got[retired][0] == "failed" and "角色名单已更新" in got[retired][1]
        assert got["r2"][0] == "failed" and got["r3"][0] == "failed" and "重启" in got["r2"][1] and "重启" in got["r3"][1]
        assert tc.portal.call(music_song_art.resume_pending, server.state) == 0      # 没有被打断的就什么都不做


@pytest.mark.asyncio(loop_scope="session")
async def test_batch_look_override_does_not_change_saved_look(pool, clean, settings, monkeypatch):
    secret = f"sk-image-{SECRET_MARK}"
    png = _image("PNG", (20, 120, 200))
    gw = _Gateway(secret, png)
    gw.set_png(png)
    gw.mode = "plain"
    story = _DirectStory(gw)
    with TestClient(_boot_direct(monkeypatch, settings, story), client=("127.0.0.1", 5000)) as tc:
        h = _save_gateway(tc, settings, secret)
        path = "/api/music/song-art/presets"
        default = tc.get(path, headers=h).json()["effective_params"]
        request = {"song_id": "look-once", "title": "合成歌曲", "subjects": ["scenery"], "styles": ["film"]}
        bad = tc.post("/api/music/song-art/batch", json={**request, "look_snapshot": {"params": []}}, headers=h)
        assert bad.status_code == 400 and not story.asks
        made = tc.post("/api/music/song-art/batch", json={
            **request, "look_snapshot": {"params": {"focus": "atmosphere"}, "note": "合成一次性镜头"},
        }, headers=h)
        assert made.status_code == 200 and made.json()["mode"] == "wait", made.text
        done = _poll_until_done(tc, "look-once", made.json()["variants"][0], h)
        assert done["mode"] == "art" and done["generated"] is True, done
        assert "合成一次性镜头" in story.asks[0] and "环境光影" in story.asks[0]
        assert tc.get(path, headers=h).json()["effective_params"] == default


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
        assert "完全铺满".encode() in raw and b"left two-thirds" not in raw and b"right third" not in raw
        assert b"style-1 1980s city-pop" in raw
        assert b"watercolor-paper" not in raw and b"film grain" not in raw
        assert music_song_art.NIJIKA_LOOK.encode() not in raw
        assert tc.get(done["url"], headers=h).content == png
        async with pool.acquire() as conn:
            stored = await conn.fetchval("SELECT prompt FROM music_song_art WHERE song_id='g1' AND variant='song-auto'")
        assert str(stored).startswith("enc:") and "葛城" not in str(stored) and "5.5-head" not in str(stored)
        work = tc.get(f"/api/atelier/works/{done['atelier_work_id']}", headers=h).json()
        segs = work["versions"][0]["segments"]
        assert "葛城リーリヤ" in segs["subject"] and "完全铺满" in segs["scene"]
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
        assert fetched == [LILJA_URL, SUMIKA_URL]  # 第二首命中本地立绘缓存，不再重复外网下载
        film_raw = story.edits[-1]["raw"]
        assert lilja in film_raw and sumika in film_raw and film_raw.index(lilja) < film_raw.index(sumika)
        assert _REF_MARK.encode() in film_raw and "葛城リーリヤ".encode() in film_raw
        assert "水彩纸".encode() in film_raw and "胶片颗粒".encode() in film_raw
        assert b"5.5-head" not in film_raw and SLENDER.encode() not in film_raw
        assert music_song_art.NIJIKA_LOOK.encode() not in film_raw
        # 选了胶片水彩时自动跑 PIL 三步暗房后处理（与原图字节不同且仍是合法 PNG），按歌挑（auto）保留原图
        film_bytes = tc.get(done_f["url"], headers=h).content
        assert film_bytes != png and film_bytes.startswith(b"\x89PNG\r\n\x1a\n")

        # 选「只画风景」或「结束バンド四人」听学マス角色曲时，绝不下载角色官方立绘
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
    for r in mcc.CAST_CATALOG["kessoku"].members:
        monkeypatch.delitem(music_song_art._OFFICIAL_ART, ("ぼっち・ざ・ろっく！", r.ja), raising=False)
    with TestClient(_boot_direct(monkeypatch, settings, story), client=("127.0.0.1", 5000)) as tc:
        h = _save_gateway(tc, settings, secret)
        band = tc.post("/api/music/song-art", json={
            "song_id": "b1", "title": "ギターと孤独と蒼い惑星", "artist": "Kessoku Band",
            "album": "Bocchi the Rock!", "album_id": "al-b",
        }, headers=h)
        assert band.status_code == 200, band.text
        done = _poll_until_done(tc, "b1", "song-auto", h)
        assert done["mode"] == "art" and done["generated"] is True
        assert fetched == [] and story.edits == []
        prompt = _gens(gw)[-1]["body"]["prompt"]
        assert "『ぼっち・ざ・ろっく！』（ぼざろ）の後藤ひとり と 伊地知虹夏 と 山田リョウ と 喜多郁代" in prompt
        assert _REF_MARK not in prompt and "reference image" not in prompt
        assert SLENDER not in prompt and "5.5-head" not in prompt
        assert "scene-ギターと孤独と蒼い惑星-1" in prompt and "style-1 1980s city-pop" in prompt
        assert "watercolor-paper" not in prompt and "film grain" not in prompt
        assert "完全铺满" in prompt and "left two-thirds" not in prompt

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
    """主角是虹夏：生图提示词里仍是她的母版，不去下官方立绘。角色曲也一样。"""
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
            "song_id": "n1", "title": "星の夜", "artist": "结束乐队", "album": "光", "album_id": "al-n",
        }, headers=h)
        assert made.status_code == 200, made.text
        done = _poll_until_done(tc, "n1", "nijika-preset", h)
        assert done["generated"] is True and done["variant"] == "nijika-preset"
        sent = _gens(gw)[-1]["body"]["prompt"]
        assert music_song_art.NIJIKA_LOOK in sent and SLENDER in sent and FILM in sent
        assert "subject-星の夜-1" in sent and "Mood:" not in sent
        assert story.edits == [] and fetched == []
        assert "伊地知虹夏" in story.asks[0] and "写空串" in story.asks[0]
        # 胶片水彩沿用经典画风提示，分镜自己决定构图。
        assert "这一张的构图" not in story.asks[0] and "35mm 胶片实景与纸本水彩" in story.asks[0] and "本曲已画过或正在画的" in story.asks[0]
        her_img = tc.get(done["url"], headers=h).content
        drawn = tc.get("/api/music/song-art/n1/images", headers=h).json()["images"]
        assert drawn[0]["lyric_side"] == "left" and "lyric_box" not in drawn[0]      # 画完看成图判歌词贴哪边，随图片列表给听歌页
        iid = drawn[0]["image_id"]
        assert drawn[0]["rating"] == 0
        for value in (5, 1, 0, 4):
            r = tc.post(f"/api/music/song-art/images/{iid}/rate", json={"rating": value}, headers=h)
            assert r.status_code == 200 and r.json()["rating"] == value
        assert tc.get("/api/music/song-art/n1/images", headers=h).json()["images"][0]["rating"] == 4      # 五档（2026-11-28）
        for bad in (6, -1, "好", True, None):
            assert tc.post(f"/api/music/song-art/images/{iid}/rate", json={"rating": bad}, headers=h).status_code == 400
        assert tc.post("/api/music/song-art/images/999999/rate", json={"rating": 3}, headers=h).status_code == 404
        # 红心去掉后「好」以上就是收藏（2026-11-28 用户拍板）：打好评进收藏，改到普通以下就出来
        for value, kept in ((5, True), (3, False), (4, True), (0, False), (4, True), (1, False), (4, True)):
            assert tc.post(f"/api/music/song-art/images/{iid}/rate", json={"rating": value}, headers=h).status_code == 200
            assert tc.get("/api/music/song-art/n1/images", headers=h).json()["images"][0]["starred"] is kept, value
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
    body = {"song_id": "s1", "title": "星の夜", "artist": "结束乐队", "album": "光", "album_id": "al1"}
    with TestClient(_boot_direct(monkeypatch, settings, story), client=("127.0.0.1", 5000)) as tc:
        h = {"Origin": settings.origin}
        assert tc.post("/api/music/song-art", json=body, headers=h).json()["ok"] is False
        h = _save_gateway(tc, settings, secret)
        assert tc.get("/api/music/song-art/settings", headers=h).json() == {
            "ok": True, "album_reuse": False, "subject": "song", "style": "auto",
            "cast": {}, "count": "auto", "favorites": [], "cast_catalog": mcc.cast_catalog(),
            "style_pool": list(music_song_art.DEFAULT_POOL), "style_fixed": "film",
            "favorite_styles": list(music_song_art.DEFAULT_FAVORITE_STYLES),
            "moment": False, "auto_favorites": True, "auto_all": False, "auto_after": 10, "draw_count": 1, "everywhere": True, "keep": False, "pinned": None,
            "default_outfit": "original", "art_form": "classic", "form_rotation": music_song_art.forms.DEFAULT, "story_mode": "auto", "story_scenes": 6,
            "styles": [[k, music_song_art.STYLE_NAMES[k]] for k in music_song_art.STYLES],
            "style_catalog": [[k, v[0]] for k, v in music_song_art.STYLE_CATALOG.items()],
            "legacy_style_labels": {k: v[0] for k, v in music_song_art.LEGACY_STYLE_CATALOG.items()},
        }
        assert tc.post("/api/music/song-art/settings", json={"subject": "cat"}, headers=h).status_code == 400
        assert tc.post("/api/music/song-art/settings", json={"cast": ["nope"]}, headers=h).status_code == 400
        settings_url = "/api/music/song-art/settings"
        for invalid in ({"cast": {"mygo": ["虹夏"]}}, {"cast": ["lovelive"]}, {"count": "six"}, {"favorites": ["mygo"]}):
            assert tc.post(settings_url, json=invalid, headers=h).status_code == 400
        chosen = tc.post(settings_url, headers=h, json={
            "cast": {"mygo": None, "aqours": ["渡边曜", "高海千歌", "渡辺曜"]}, "count": "all", "favorites": ["虹夏"],
        }).json()
        assert chosen["ok"] and chosen["subject"] == "cast"
        assert chosen["cast"] == {"mygo": None, "aqours": ["渡辺曜", "高海千歌"]}
        assert chosen["count"] == "all" and chosen["favorites"] == ["伊地知虹夏"]
        cleared = tc.post(settings_url, json={"cast": {"aqours": []}}, headers=h).json()
        assert cleared["subject"] == "song" and cleared["cast"] == {}
        assert cleared["count"] == "all" and cleared["favorites"] == ["伊地知虹夏"]
        tc.post(settings_url, json={"count": "auto"}, headers=h)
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
        assert turned["subject"] == "cast" and turned["cast"] == {"kessoku": ["伊地知虹夏"]} and turned["style"] == "preset"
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
    """2026-11-16 用户点选（ref）的几项：画什么四种、画风「轮换」「限定范围」、跟着此刻走的季节和时段。"""
    raw = '{"summary": "排练室", "subject": "四人在排练", "scene": "下北泽 STARRY", "camera": "广角", "style": "别的画风", "style_key": "rella"}'
    lim = music_song_art.parse_board(raw, style="limited", pool=("film", "rella"))
    assert lim["style_key"] == "rella" and lim["style"] == ""
    with pytest.raises(music_song_art.BoardError):     # 挑了范围外的
        music_song_art.parse_board(raw, style="limited", pool=("film", "hechima"))
    rot = music_song_art.parse_board(raw.replace(', "style_key": "rella"', ""), style="rotate")
    assert rot["style"] == ""

    band = music_song_art.build_segments(title="あのバンド", artist="結束バンド", album="結束バンド", subject="kessoku",
                                         style="limited", board=lim, ref_notes=[])
    assert all(role.persona in band["subject"] for role in mcc.CAST_CATALOG["kessoku"].members)
    assert band["style"] == music_song_art.ALL_STYLE_CATALOG["rella"][1]
    view = music_song_art.build_segments(title="t", artist="a", album="b", subject="scenery", style="auto",
                                         board=music_song_art.parse_board(raw, style="auto"), ref_notes=[])
    assert "任何人物、人影" in view["avoid"] and view["style"] == "别的画风"
    pair = music_song_art.build_segments(title="t", artist="a", album="b", subject="nijika_cast", style="rotate",
                                         board=dict(rot, style_key="hechima"), ref_notes=["参考那位角色"])
    assert music_song_art.NIJIKA_LOOK in pair["subject"] and pair["style"] == music_song_art.ALL_STYLE_CATALOG["hechima"][1]
    assert "style_key" in music_song_art.look_text("limited", pool=("film", "rella"))
    assert "Rella" in music_song_art.look_text("rotate", style_key="rella")
    assert music_song_art.clean_pool("") == music_song_art.DEFAULT_POOL
    assert music_song_art.clean_pool(list(music_song_art._LEGACY_DEFAULT_POOL_SET)) == music_song_art.DEFAULT_POOL
    assert music_song_art.clean_pool(["mignon", "x"]) == ("mignon",)
    assert music_song_art.atelier_title("夢", "kessoku-rotate") == "曲绘 · 夢（结束バンド · 轮换）"
    assert music_song_art.atelier_title("迷星叫", "mygo-preset.cel90s") == "曲绘 · 迷星叫（MyGO!!!!! · 90年代赛璐珞）"


def test_cast_rosters_and_song_recognition():
    import asyncio

    sizes = {"muse": 9, "aqours": 9, "nijigasaki": 12, "liella": 11, "hasunosora": 14, "gakumas": 14}
    assert {key: len(mcc.CAST_CATALOG[key].members) for key in sizes} == sizes
    assert {"nijika", "lovelive"}.isdisjoint(mcc.CAST_CATALOG)
    assert music_song_art.variant_label("lovelive-auto") == "LoveLive! · 按歌挑"
    for key in (*mcc.CAST_CATALOG, "nijika", "lovelive"):
        assert music_song_art.is_draw_variant(f"{key}-auto")
        assert music_song_art.is_draw_variant(f"{key}-preset.cel90s")

    # 单字别名不吃「奏键盘」「唯一」「旋律」之类的普通文案。
    for team, subject, expected in (
        ("niigo", "宵崎奏戴着耳机低头弹奏键盘", "宵崎奏"),
        ("htt", "秋山澪站在舞台唯一的蓝色追光下，指尖随着旋律拨弦", "秋山澪"),
    ):
        picked = mcc.pick_band_members(team, subject, count="pick")
        assert [role.ja for role in picked] == [expected]
    assert music_song_art.library_cast("CYaRon!", "Love Live! Sunshine!!").roles_ja == ("高海千歌", "渡辺曜", "黒澤ルビィ")
    assert music_song_art.library_cast("DiverDiva", "").roles_ja == ("朝香果林", "宮下愛")

    # 曲库大团（Aqours 9人 / Liella! 11人）在「这首歌 / 原作角色」下同样自动裁剪为 1～3 人，不把 9～11 个名字全塞给生图模型
    aq_cast = music_song_art.library_cast("Aqours", "ラブライブ！サンシャイン!!")
    assert aq_cast is not None and aq_cast.is_large_group is True
    aq_seg = aq_cast.segment_look("高海千歌与桜内梨子并肩坐在内浦防波堤上看夕阳")
    assert "本次画面仅画这 2 人" in aq_seg and "高海千歌" in aq_seg and "桜内梨子" in aq_seg and "小原鞠莉" not in aq_seg

    # 4) 常听歌手与角色人设全覆盖 + 三次元歌手免查白名单
    assert music_song_art.library_cast("トゲナシトゲアリ", "棘アリ").roles_ja == ("井芹仁菜", "河原木桃香", "安和すばる", "海老塚智", "ルパ")
    assert music_song_art.library_cast("MyGO!!!!!", "BanG Dream! It's MyGO!!!!!").work_ja == "BanG Dream! It's MyGO!!!!!"
    assert music_song_art.library_cast("Ave Mujica", "BanG Dream! Ave Mujica").roles_ja[1] == "若葉睦"
    assert music_song_art.library_cast("放課後ティータイム", "けいおん!!").roles_ja[-1] == "中野梓"
    assert music_song_art.library_cast("JELEE", "夜のクラゲは泳げない").roles_ja[0] == "光月まひる"
    assert music_song_art.library_cast("25時、ナイトコードで。", "プロセカ").roles_ja[0] == "宵崎奏"
    assert music_song_art.library_cast("花譜 & 理芽", "神椿").roles_ja == ("花譜", "理芽")
    assert len(music_song_art.library_cast("V.W.P", "運命").roles_ja) == 5
    for fav_artist, exp_role in (
        ("ヰ世界情緒", "ヰ世界情緒"), ("CIEL", "CIEL"), ("明透", "明透"), ("鹿乃", "鹿乃"),
        ("椎名真昼（CV.石見舞菜香）", "椎名真昼"), ("高木さん（CV:高橋李依）", "高木さん"),
        ("音乃瀬奏", "音乃瀬奏"), ("東雪蓮", "東雪蓮"), ("ナナヲアカリ", "ナナヲアカリ"),
        ("初音ミク / GUMI", "初音ミク"), ("月見ヤチヨ (CV: 早見沙織)", "月見ヤチヨ"),
        ("Liella!", "澁谷かのん"), ("蓮ノ空女学院スクールアイドルクラブ", "日野下花帆"),
    ):
        hit_cast = music_song_art.library_cast(fav_artist, "")
        assert hit_cast is not None and exp_role in hit_cast.roles_ja and hit_cast.persona_text, f"漏认常听角色：{fav_artist}"
    assert mcc.is_known_real_artist("NewJeans", "Get Up") is True
    assert mcc.is_known_real_artist("许巍", "此时此刻") is True
    assert mcc.is_known_real_artist("YOASOBI", "学園アイドルマスター") is False   # 专辑指向二次元作品时不贸然标纯三次元

    # 5) 多选组合轮换（pick_subject_rotation）：优先挑最久没画的组合，3 连抽一次给出 3 支不同组合
    class _FakeRotConn:
        async def fetch(self, *_a):
            return [{"variant": "kessoku-auto"}, {"variant": "mygo-preset"}, {"variant": "togenashi-auto"}]

    rolled3 = asyncio.run(music_song_art.pick_subject_rotation(_FakeRotConn(), ("kessoku", "togenashi", "mygo", "mujica", "aqours"), count=3))
    assert rolled3[:2] == ["mujica", "aqours"] and len(set(rolled3)) == 3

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
        await music_song_art.wait_post_finish()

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


def test_clean_refs_allows_up_to_max_refs_and_filters_svg_and_ytimg():
    raw = [
        {"source": "url", "url": "https://upload.wikimedia.org/commons/1/Gthumb.svg", "role_note": "svg"},
        {"source": "url", "url": "https://i.ytimg.com/vi/abc/maxresdefault.jpg", "role_note": "yt"},
        {"source": "url", "url": "https://a.test/1.png", "role_note": "图1"},
        {"source": "url", "url": "https://a.test/2.jpg", "role_note": "图2"},
        {"source": "url", "url": "https://a.test/3.webp", "role_note": "图3"},
        *[
            {"source": "url", "url": f"https://a.test/{i}.png", "role_note": f"图{i}"}
            for i in range(4, music_song_art.MAX_REFS + 2)
        ],
    ]
    cleaned = music_song_art._clean_refs(raw, allow_refs=True)
    assert music_song_art.MAX_REFS == 16
    assert len(cleaned) == music_song_art.MAX_REFS
    assert [r["url"] for r in cleaned[:4]] == [
        "https://a.test/1.png", "https://a.test/2.jpg", "https://a.test/3.webp", "https://a.test/4.png",
    ]
    assert cleaned[-1]["url"] == f"https://a.test/{music_song_art.MAX_REFS}.png"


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
            note="虹夏亲自找好花譜立绘来画",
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

        single = await mcp_tools.hakoniwa_nijika_music("song_art", ctx, action="settings", subject="mygo")
        assert single["subject"] == "cast" and single["cast"] == {"mygo": None}
        role = await mcp_tools.hakoniwa_nijika_music("song_art", ctx, action="settings", subject="虹夏")
        assert role["cast"] == {"kessoku": ["伊地知虹夏"]}
        multi = await mcp_tools.hakoniwa_nijika_music(
            "song_art", ctx, action="settings", cast={"kessoku": ["虹夏"], "mygo": None}, count="all", favorites=["高松灯"],
        )
        assert multi["subject"] == "cast" and multi["cast"] == {"kessoku": ["伊地知虹夏"], "mygo": None}
        assert multi["count"] == "all" and multi["favorites"] == ["高松燈"]
        status = await mcp_tools.hakoniwa_nijika_music("song_art", ctx, action="status", song_id="kaf-act")
        assert status["active_variant"] == ""  # 已有的原作角色曲绘不属于当前选的范围。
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
    - 统一自动分镜与虹夏直画两条路的胶片暗房后处理判定；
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
    assert mig["style"] == m.ALL_STYLE_CATALOG["mignon"][1]
    for bad in ("mignon", "油亮皮肤", "商业布光", "夸张裂嘴大笑"):
        assert bad not in mig["avoid"], bad

    # 统一暗房后处理判定口径（含清冽青蓝/夜色冷调胶片与经典暖调胶片）
    assert m.should_apply_film_postprocess(style="preset", style_key="film") is True
    assert m.film_postprocess_mode(style="preset", style_key="film", style_text=m.FILM_COOL_ZH) == "cool_film"
    assert m.film_postprocess_mode(style="preset", style_key="film", style_text=m.FILM_ZH) == "film"
    assert m.should_apply_film_postprocess(style="preset", style_key="pencil") is False
    assert m.should_apply_film_postprocess(style="rotate", style_key="film") is True
    assert m.should_apply_film_postprocess(variant="nijika-preset", style_text="") is True
    assert m.should_apply_film_postprocess(style="auto", style_text="35mm 胶片手绘") is True
    assert m.should_apply_film_postprocess(style="auto", style_text="1980s city-pop") is False

    # recent_boards 只回喂歌名与简短概要，不回喂完整 scene/camera 原话（2026-11-26 防止左右构图与句式复读）
    sealer = Sealer(base64.b64encode(b"k" * 32).decode())
    rich_board = {
        "summary": "春日街角回头大笑",
        "subject": "少女回头大笑",
        "scene": "春日街角，右半幅留给浅紫灰天空",
        "camera": "横幅，35mm胶片视角，收在左侧三分线",
        "style": "35mm 胶片画风",
    }

    class _Conn:
        async def fetch(self, *a):
            return [{"title": "歌", "board": sealer.seal(json.dumps(rich_board, ensure_ascii=False))}]

    recent = await m.recent_boards(_Conn(), sealer)
    assert recent == ["《歌》春日街角回头大笑"]
    assert "左侧三分线" not in recent[0] and "浅紫灰天空" not in recent[0] and "胶片画风" not in recent[0]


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
    assert music_song_art.is_draw_variant("character-preset.pencil") and music_song_art.is_draw_variant("nijika-preset.riso")
    assert not music_song_art.is_draw_variant("character-preset.film") and not music_song_art.is_draw_variant("character-preset.unknown_style")
    assert music_song_art.is_draw_variant("character-preset.oil")
    assert music_song_art.variant_label("character-preset.pencil") == "原作角色 · 彩铅水粉绘本"
    assert music_song_art.variant_label("nijika-preset") == "虹夏 · 胶片水彩" and music_song_art.variant_label("x-y") == ""
    assert music_song_art.atelier_title("夢", "song-preset.citypop") == "曲绘 · 夢（这首歌 · City Pop）"
    assert "彩铅水粉绘本" in music_song_art.look_text("preset", style_key="pencil") and "35mm 胶片实景与纸本水彩" in music_song_art.look_text("preset")
    board = {"summary": "s", "subject": "少女回头", "scene": "春日街角", "camera": "中景", "style": "", "style_key": "pencil"}
    segs = music_song_art.build_segments(subject="song", style="preset", board=board, ref_notes=[])
    assert segs["style"] == music_song_art.STYLE_CATALOG["pencil"][1]
    assert music_song_art._PIN_URL_RE.match("/api/music/song-art/s1/image?v=character-preset.pencil&t=12")
    for k in ("film", "bonnard", "oil", "pencil", "pastel", "cel90s", "monotype", "oilpastel", "signac", "shinhanga", "xilmo", "impasto", "pissarro"):
        assert k in music_song_art.STYLE_CATALOG
    for legacy_k in ("movie", "nihonga", "editorial", "mineral", "genga", "fechin", "croquis", "aquatint", "papercut",
                     "cyanotype", "riso", "tv", "citypop", "watercolor", "popmanga", "gouache", "marker", "hechima", "rella", "mignon"):
        assert legacy_k in music_song_art.ALL_STYLE_CATALOG and music_song_art.is_draw_variant(f"song-preset.{legacy_k}")


@pytest.mark.asyncio
async def test_song_art_model_setting_fallback_and_anti_cliche_prompt_rules():
    """2026-11-26：
    1) 曲绘分镜模型 model_song_art 独立于深想模型 model_deep，优先使用 model_song_art，留空回退 model_deep；
    2) 分镜系统提示与主体文案明确反套路（亮眼视觉钩子 + 镜头机位变化）、团体曲多人互动与禁止 avoid 排斥队友、角色外貌核实防幻觉，
       同时保留左 40% 歌词留白与右置视觉焦点约束；
    3) 设置页 settings-models.js 暴露并提交 model_song_art。"""
    from hakoniwa.brain.llm import Config, public_config

    cfg_custom = Config(
        kind="openai", base_url="https://gw.test/v1", api_key="sk-test",
        model_deep="m-deep", model_fast="m-fast", model_song_art="m-song-art-custom", enabled=True,
    )
    assert cfg_custom.song_art_model() == "m-song-art-custom"
    assert public_config(cfg_custom)["model_song_art"] == "m-song-art-custom"

    cfg_fallback = Config(
        kind="openai", base_url="https://gw.test/v1", api_key="sk-test",
        model_deep="m-deep", model_fast="m-fast", model_song_art="", enabled=True,
    )
    assert cfg_fallback.song_art_model() == "m-deep"

    cfg_only_song_art = Config(
        kind="openai", base_url="https://gw.test/v1", api_key="sk-test",
        model_deep="", model_fast="", model_song_art="m-song-art-only", enabled=True,
    )
    assert cfg_only_song_art.ready is True and cfg_only_song_art.song_art_model() == "m-song-art-only"

    seen_models: list[str] = []
    reply_json = json.dumps({
        "summary": "舞台逆光三人击掌",
        "subject": "三位成员在舞台边缘击掌大笑",
        "scene": "深蓝夜空与斜切舞台光束",
        "camera": "极低广角仰拍",
        "style": "",
        "avoid": "",
        "refs": [],
    }, ensure_ascii=False)

    def handler(req: httpx.Request) -> httpx.Response:
        seen_models.append(json.loads(req.content)["model"])
        return httpx.Response(200, json={
            "choices": [{"message": {"role": "assistant", "content": reply_json}, "finish_reason": "stop"}],
            "usage": {"prompt_tokens": 10, "completion_tokens": 10},
        })

    for cfg in (cfg_custom, cfg_fallback):
        await music_song_art.storyboard(
            object(), cfg, song_id="ll-1", title="Jump Into the New World", artist="Liella!",
            album="Jump Into the New World", subject="character", style="preset",
            material={"lyrics": "歌词", "lore": "资料", "mv": ""}, recent=[],
            transport=httpx.MockTransport(handler),
        )
    assert seen_models == ["m-song-art-custom", "m-deep"]

    sys_prompt = music_song_art.BOARD_SYSTEM
    assert "不设人数上限" in sys_prompt and "不凭记忆编" in sys_prompt and "不用三次元真人照片" in sys_prompt
    prof = music_song_art.format_audio_profile({
        "bpm": 78.4, "energy": 18.0, "calm": 85.0, "brightness": 1120.0,
        "genres": ["Acoustic", "Indie"], "moods": ["安静", "夜色"], "related_work": "ぼっち・ざ・ろっく！",
    })
    assert "78 BPM" in prof and "安静克制" in prof and "低沉温润" in prof and "Acoustic" in prof and "ぼっち・ざ・ろっく！" in prof
    prof_bright = music_song_art.format_audio_profile({
        "bpm": 165.0, "energy": 84.0, "calm": 15.0, "brightness": 3180.0,
    })
    assert "疾速高燃" in prof_bright and "能量充沛" in prof_bright and "清亮通透" in prof_bright
    assert music_song_art.format_audio_profile({"bpm": float("nan"), "energy": float("inf"), "genres": None}) == ""
    favs = music_song_art.favorite_styles_from_scores({"oil": 6, "shinhanga": 4, "pastel": -2})
    assert favs[:2] == ["oil", "shinhanga"] and len(favs) == 4 and "pastel" not in favs

    js = (ROOT / "hakoniwa/static/space/settings-models.js").read_text(encoding="utf-8")
    assert "name: 'model_song_art'" in js
    assert "曲绘分镜模型" in js
    assert "model_song_art: songArt.value.trim()" in js
    assert "const manualFields = el('div', { class: 'sp-set-grid-2' }" in js
    assert "reviewField,\n    songArtField);" in js
    assert "defaultSlot: 'slot/hakoniwa-song-art'" in js


@pytest.mark.asyncio(loop_scope="session")
async def test_song_art_model_persists_through_butler_config_api(pool, clean, settings):
    """回归：/api/butler/config 读写 model_song_art，并落库到 settings.llm.model_song_art。"""
    h = {"Origin": settings.origin}
    with TestClient(server.build_app(settings.model_copy(update={"dev_owner": True})), client=("127.0.0.1", 5000)) as tc:
        r = tc.post("/api/butler/config", json={
            "api_key": f"sk-cfg-{SECRET_MARK}", "base_url": "https://gw.test/v1",
            "model_deep": "m-deep", "model_fast": "m-fast",
            "model_song_art": "claude-sonnet-5-5", "model_image": "gpt-image-1", "enabled": True,
        }, headers=h)
        assert r.status_code == 200
        assert r.json()["config"]["model_song_art"] == "claude-sonnet-5-5"

        g = tc.get("/api/butler/config", headers=h)
        assert g.status_code == 200
        assert g.json()["config"]["model_song_art"] == "claude-sonnet-5-5"

        r2 = tc.post("/api/butler/config", json={"model_song_art": ""}, headers=h)
        assert r2.status_code == 200
        assert r2.json()["config"]["model_song_art"] == ""


@pytest.mark.asyncio(loop_scope="session")
async def test_song_art_star_favorites_single_source_and_taste_review(pool, clean, settings):
    """2026-11-26：曲绘点赞收藏与画桌 atelier_images.starred_at 共用同一真源：
    1) POST /api/atelier/images/{id}/star 同步反映到 /song-art/{id}/images、/status、/song-art/starred、/atelier/works?starred=1 与 nijika_song_art(action='starred')；
    2) /api/music/song-art/starred 返回完整五段提示词、歌名歌手与画什么/画风分布统计，便于复盘审美偏好；
    3) 取消收藏后各处一致清空。"""
    from types import SimpleNamespace
    from hakoniwa.auth import Principal

    sealer = Sealer(settings.seal_key.get_secret_value())
    png_a = _image("PNG", (200, 120, 80))
    segs = {"subject": "四位成员在舞台逆光击掌", "scene": "斜切光束与深蓝夜空", "style": "35mm 胶片水彩", "light": "极低广角仰拍", "avoid": ""}
    board = {"summary": "舞台逆光四人击掌", "subject": segs["subject"], "scene": segs["scene"], "camera": segs["light"]}
    async with pool.acquire() as conn:
        made = await atelier.create_work(conn, sealer, title="曲绘 · Jump（原作角色 · 胶片水彩）", segments=segs, actor="song_art")
        await conn.execute("UPDATE atelier_works SET author = 'song_art' WHERE id = $1", made["work_id"])
        img = await atelier.store_image(conn, png_a, actor="song_art", role="result", version_id=made["version_id"], model="gpt-image-2.6", sealer=sealer)
        await conn.execute("UPDATE atelier_works SET cover_id = $2 WHERE id = $1", made["work_id"], img["id"])
        await conn.execute(
            """INSERT INTO music_song_art
               (song_id, variant, album_id, title, artist, album, content_type, prompt, board, source, status, atelier_work_id, atelier_image_id)
               VALUES ('ll-star-1', 'character-preset', 'al-ll', 'Jump Into the New World', 'Liella!', 'Jump', 'image/png', $1, $2, 'generated', 'ready', $3, $4)""",
            sealer.seal("prompt"), sealer.seal(json.dumps(board, ensure_ascii=False)), made["work_id"], img["id"],
        )

    h = {"Origin": settings.origin}
    with TestClient(server.build_app(settings.model_copy(update={"dev_owner": True})), client=("127.0.0.1", 5000)) as tc:
        # 初始未收藏
        st0 = tc.get("/api/music/song-art/ll-star-1/status?v=character-preset", headers=h).json()
        assert st0["mode"] == "art" and st0["image_id"] == img["id"] and st0["starred"] is False
        imgs0 = tc.get("/api/music/song-art/ll-star-1/images", headers=h).json()["images"]
        assert len(imgs0) == 1 and imgs0[0]["image_id"] == img["id"] and imgs0[0]["starred"] is False
        assert tc.get("/api/music/song-art/starred", headers=h).json()["total"] == 0
        assert tc.get("/api/atelier/works?starred=1", headers=h).json()["works"] == []

        # 点赞收藏
        starred = tc.post(f"/api/atelier/images/{img['id']}/star", json={"on": True}, headers=h).json()
        assert starred["starred"] is True

        st1 = tc.get("/api/music/song-art/ll-star-1/status?v=character-preset", headers=h).json()
        assert st1["image_id"] == img["id"] and st1["starred"] is True
        imgs1 = tc.get("/api/music/song-art/ll-star-1/images", headers=h).json()["images"]
        assert imgs1[0]["starred"] is True and imgs1[0]["starred_at"]

        favs = tc.get("/api/music/song-art/starred", headers=h).json()
        assert favs["ok"] is True and favs["total"] == 1
        item = favs["items"][0]
        assert item["image_id"] == img["id"] and item["work_id"] == made["work_id"]
        assert item["song_id"] == "ll-star-1" and item["artist"] == "Liella!"
        assert item["summary"] == "舞台逆光四人击掌" and item["segments"]["light"] == "极低广角仰拍"
        assert favs["breakdown"]["by_subject"]["原作角色"] == 1
        assert favs["breakdown"]["by_style"]["胶片水彩"] == 1

        atl_fav = tc.get("/api/atelier/works?starred=1", headers=h).json()["works"]
        assert len(atl_fav) == 1 and atl_fav[0]["id"] == made["work_id"]
        assert atl_fav[0]["starred_count"] == 1 and atl_fav[0]["starred_version_id"] == made["version_id"]

        # 虹夏 MCP action='starred' 也能直接取回收藏曲绘复盘数据
        st_ns = SimpleNamespace(pool=pool, sealer=sealer, settings=settings)
        mcp_out = await music_song_art.nijika_song_art(st_ns, Principal(kind="owner", name="owner", scopes=frozenset()), action="starred")
        assert mcp_out["ok"] is True and mcp_out["total"] == 1 and mcp_out["items"][0]["image_id"] == img["id"]

        # 取消收藏后各处同步清空
        un = tc.post(f"/api/atelier/images/{img['id']}/star", json={"on": False}, headers=h).json()
        assert un["starred"] is False
        assert tc.get("/api/music/song-art/ll-star-1/status?v=character-preset", headers=h).json()["starred"] is False
        assert tc.get("/api/music/song-art/starred", headers=h).json()["total"] == 0
        assert tc.get("/api/atelier/works?starred=1", headers=h).json()["works"] == []


def test_song_art_frontend_star_toggle_and_cycle_logic():
    """前端曲绘控制器：收藏/取消收藏乐观更新 + 失败回滚 + 换一张同步各张收藏态。"""
    mod = (ROOT / "hakoniwa/static/space/music-song-art.js").as_uri()
    script = f"""
import assert from 'node:assert/strict';
import {{ createSongArt, toggleSongArt, toggleSongArtStar, cycleSongArt, songArtMeta }} from {json.dumps(mod)};
const calls = [];
let failStar = false;
const ctrl = createSongArt({{
  getSnap: () => ({{ song: {{ id: 's1', title: 'Jump', artist: 'Liella!', album: 'A', albumId: 'al1' }}, listened: 30 }}),
  post: async (url, body) => {{
    calls.push([url, body]);
    if (url === '/api/music/song-art') return {{ ok: true, mode: 'art', url: '/api/music/song-art/s1/image?v=song-auto', variant: 'song-auto', atelier_work_id: 10, image_id: 101, starred: false }};
    if (url.endsWith('/star')) {{
      if (failStar) throw new Error('network');
      return {{ id: 101, starred: Boolean(body.on) }};
    }}
    return {{ ok: true }};
  }},
  get: async (url) => {{
    if (url.includes('/images')) return {{ ok: true, images: [
      {{ image_id: 101, work_id: 10, url: '/api/atelier/images/101/image', variant: 'song-auto', starred: false }},
      {{ image_id: 102, work_id: 10, url: '/api/atelier/images/102/image', variant: 'song-auto', starred: true }},
    ] }};
    return {{ ok: true }};
  }},
  showArt: () => {{}},
  restore: () => {{}},
  target: {{ addEventListener() {{}}, removeEventListener() {{}} }},
}});
await toggleSongArt();
await new Promise((r) => setTimeout(r, 10));
assert.equal(songArtMeta().imageId, 101);
assert.equal(songArtMeta().starred, false);

const r1 = await toggleSongArtStar();
assert.equal(r1.ok, true);
assert.equal(r1.starred, true);
assert.equal(songArtMeta().starred, true);

failStar = true;
const rFail = await toggleSongArtStar();
assert.equal(rFail.ok, false);
assert.equal(songArtMeta().starred, true);

const cyc = await cycleSongArt();
assert.equal(cyc.ok, true);
assert.equal(songArtMeta().imageId, 102);
assert.equal(songArtMeta().starred, true);
ctrl.dispose();
console.log('song_art_star_ok');
"""
    r = subprocess.run(["node", "--input-type=module", "-e", script], capture_output=True, text=True, timeout=30)
    assert r.returncode == 0, r.stdout + r.stderr
    assert "song_art_star_ok" in r.stdout


@pytest.mark.asyncio(loop_scope="session")
async def test_lore_and_character_ref_images_are_cached_locally(pool, clean, settings, monkeypatch):
    """2026-11-26：角色/作品资料、公开网页、网页搜索结果与立绘图片全部本地缓存，同角色同团体第二次直接命中不再联网重查重下。"""
    from types import SimpleNamespace

    sealer = Sealer(settings.seal_key.get_secret_value())
    http_hits = {"lore": 0, "page": 0, "web": 0, "img": 0}
    png_ref = _image("PNG", (240, 180, 120))

    def lore_handler(req: httpx.Request) -> httpx.Response:
        if req.url.host == "api.bgm.tv":
            http_hits["lore"] += 1
            return httpx.Response(200, json={"data": [{
                "id": 101, "name": "澁谷かのん", "name_cn": "涩谷香音", "summary": "Liella! 成员。",
                "images": {"large": "https://img.test/kanon.png"},
            }]})
        if req.url.host == "official.test":
            http_hits["page"] += 1
            return httpx.Response(200, text='<html><title>Liella</title><body><img src="https://img.test/kanon.png" alt="澁谷かのん"></body></html>')
        if req.url.host == "search.yahoo.co.jp":
            http_hits["web"] += 1
            payload = {"props": {"pageProps": {"initialProps": {"pageData": {"algos": [
                {"title": "Liella Official", "url": "https://official.test/liella", "description": "官网"},
            ]}}}}}
            return httpx.Response(200, text=f'<script id="__NEXT_DATA__" type="application/json">{json.dumps(payload)}</script>')
        return httpx.Response(200, json={"items": [], "query": {"pages": []}})

    def img_handler(req: httpx.Request) -> httpx.Response:
        http_hits["img"] += 1
        return httpx.Response(200, content=png_ref, headers={"content-type": "image/png"})

    tr = httpx.MockTransport(lore_handler)
    monkeypatch.setattr(atelier, "_fetch_transport", httpx.MockTransport(img_handler))

    # 1) 角色资料缓存：首次联网，第二次直接命中 DB 不再发 HTTP
    r1 = await music_lore.search_media_and_refs("澁谷かのん", kind="character", db=pool, transport=tr)
    assert any(im["url"] == "https://img.test/kanon.png" for im in r1["images"])
    hits_after_1 = http_hits["lore"]
    assert hits_after_1 >= 1
    r2 = await music_lore.search_media_and_refs("澁谷かのん", kind="character", db=pool, transport=tr)
    assert r2.get("cached") is True and http_hits["lore"] == hits_after_1

    # 2) 公开网页与网页搜索缓存
    p1 = await music_lore.read_public_page("https://official.test/liella", db=pool, transport=tr)
    assert p1["ok"] is True and http_hits["page"] == 1
    p2 = await music_lore.read_public_page("https://official.test/liella", db=pool, transport=tr)
    assert p2.get("cached") is True and http_hits["page"] == 1

    w1 = await music_lore.search_public_web("Liella 公式", db=pool, transport=tr)
    assert w1["ok"] is True and http_hits["web"] == 1
    w2 = await music_lore.search_public_web("Liella 公式", db=pool, transport=tr)
    assert w2.get("cached") is True and http_hits["web"] == 1

    # 3) 立绘图片本地缓存：首次下载存库，第二次直接复用同一 atelier_image_id 且 0 次外网下载
    st = SimpleNamespace(pool=pool, sealer=sealer, settings=settings)
    spec = [{"source": "url", "url": "https://img.test/kanon.png", "role_note": "仅参考澁谷かのん发色与五官"}]
    refs1, notes1 = await music_song_art._resolve_refs(st, spec, actor="owner", artist="Liella!")
    assert len(refs1) == 1 and http_hits["img"] == 1 and "澁谷かのん" in notes1[0]

    refs2, notes2 = await music_song_art._resolve_refs(st, spec, actor="owner", artist="Liella!")
    assert len(refs2) == 1 and refs2[0]["image_id"] == refs1[0]["image_id"] and http_hits["img"] == 1

    # 4) 同团体的下一首歌通过 song_material 直接预喂已缓存立绘
    async with pool.acquire() as conn:
        mat = await music_song_art.song_material(conn, song_id="ll-next", title="新歌", artist="Liella!", album="专辑")
    assert "https://img.test/kanon.png" in mat["cached_refs"] and "澁谷かのん" in mat["cached_refs"]


@pytest.mark.asyncio(loop_scope="session")
async def test_song_art_anatomy_coherence_prompt_and_tailscale_base_url(pool, clean, settings):
    """回归（2026-11-27）：
    1) 不禁创意机位（高空俯拍/广角仰拍仍开放），通过分镜与生图提示词确保头颈与身体朝向服从机位物理规律，不硬贴竖直正脸；
    2) 分镜轮数收紧至 5 轮；
    3) llm.save_config 允许 Tailscale CGNAT (100.64.0.0/10) 内网 HTTP 网关地址，仍拒绝任意公网明文 http。
    """
    from hakoniwa.brain import llm as brain_llm

    sys_prompt = music_song_art.BOARD_SYSTEM
    assert "身体做得到" in sys_prompt and "单人" not in sys_prompt
    assert music_song_art.MAX_TOOL_ROUNDS == 3

    board = {
        "summary": "被窝里的小睡",
        "subject": "双葉杏侧卧在被窝里，头随枕头自然横向贴放",
        "scene": "冬日黎明卧室，左侧留出深蓝被子阴影",
        "camera": "斜向高角度俯拍近景",
        "style": "",
        "avoid": "",
    }
    segs = music_song_art.build_segments(
        title="ルル", artist="五十嵐裕美", album="Cute jewelries!",
        subject="character", style="preset", board=board,
        ref_notes=["参考双葉杏的官方外貌与设定"],
    )
    assert "服装和动作按本次描述" in segs["subject"] and "头身" in segs["subject"]
    assert segs["avoid"] == music_song_art.BAN_ZH

    sealer = Sealer(settings.seal_key.get_secret_value())
    async with pool.acquire() as conn:
        await brain_llm.save_config(conn, sealer, {"base_url": "http://127.0.0.1:8317/v1"}, "owner:test")
        cfg = await brain_llm.load_config(conn, sealer)
        assert cfg.base_url == "http://127.0.0.1:8317/v1"
        with pytest.raises(brain_llm.LLMError):
            await brain_llm.save_config(conn, sealer, {"base_url": "http://example.com/v1"}, "owner:test")


def _mock_idea_doc(prompt, *, prefix="画面设想", style_key="bonnard", names=None):
    count = int(re.search(r"同一首歌要一次画 (\d+) 张插画", prompt)[1])
    return {"ideas": [
        {"idea": f"{prefix}编号{i}。", "style_key": style_key, "characters": (names or {}).get(i, [])}
        for i in range(1, count + 1)
    ]}


async def _mock_batch_ideas(*args, slots, **kwargs):
    return {
        "ideas": [{"idea": f"设想 {i}", "style_key": slot["style_key"], "characters": []} for i, slot in enumerate(slots)],
        "song_notes": "", "characters": {},
    }


@pytest.mark.asyncio(loop_scope="session")
async def test_song_art_batch_multi_variant_and_gacha_modes(pool, clean, settings, monkeypatch):
    """2026-11-27 批量抽卡与多版本并行绘制：
    1) 同画风「同画面抽卡（same）」：1 次分镜拆成 2 个独立并行任务，产出 2 张独立成图；
    2) 同画风「不同脑洞（diff）」：先一起构思，再并发跑 2 次分镜；
    3) 多主体 × 多画风组合（2 × 2 = 4 张）：同时入队 4 个变体，全部汇入 /images 列表；
    4) 超出单次 9 张上限时返回 400。
    """
    import asyncio
    from hakoniwa import space_wallpaper

    h = {"Origin": settings.origin}
    board_calls: list[str] = []
    img_calls: list[str] = []

    def llm_handler(req: httpx.Request) -> httpx.Response:
        if req.url.path.endswith("/chat/completions"):
            body = json.loads(req.content.decode())
            msg = next((m["content"] for m in reversed(body["messages"]) if m.get("role") == "user"), "")
            board_calls.append(msg)
            idx = len(board_calls)
            doc = {
                "summary": f"方案{idx}",
                "subject": f"角色在画面右侧自然站立，方案 {idx}",
                "scene": f"左侧留白承托歌词，场景 {idx}",
                "camera": "中近景自然平视",
                "style": "清透动画风",
                "avoid": "",
                "refs": [],
            }
            if "请先把这" in msg:
                doc = _mock_idea_doc(msg, style_key="pencil")  # 故意给固定画风的槽位另一个编号
            return httpx.Response(200, json={
                "choices": [{"message": {"role": "assistant", "content": json.dumps(doc, ensure_ascii=False)}}],
                "usage": {"prompt_tokens": 50, "completion_tokens": 60},
            })
        if req.url.path.endswith("/images/generations"):
            body = json.loads(req.content.decode())
            img_calls.append(body["prompt"])
            return httpx.Response(200, json={
                "data": [{"b64_json": base64.b64encode(_image("PNG", (180, 210, 240))).decode()}],
                "usage": {"input_tokens": 10, "output_tokens": 10},
            })
        return httpx.Response(404)

    tr = httpx.MockTransport(llm_handler)
    monkeypatch.setattr(server.state, "llm_transport", tr, raising=False)
    monkeypatch.setattr(atelier, "_worker", {"loop": None, "tasks": set()})
    app = server.build_app(settings.model_copy(update={"dev_owner": True}))

    with TestClient(app, client=("127.0.0.1", 5000)) as tc:
        tc.post("/api/butler/config", json={
            "api_key": f"sk-batch-{SECRET_MARK}", "base_url": "https://gw.test/v1",
            "model_deep": "m-deep", "model_fast": "m-fast", "model_image": "gpt-image-2.6", "enabled": True,
        }, headers=h)
        tc.post("/api/music/song-art/settings", json={"subject": "song", "style": "preset", "style_fixed": "film"}, headers=h)

        # 2 主体 × 2 画风 × 3 张 = 12，拒绝入队
        too_many = tc.post("/api/music/song-art/batch", json={
            "song_id": "batch-1", "title": "光", "artist": "歌手A",
            "subjects": ["song", "nijika"], "styles": ["film", "hechima"], "count": 3, "mode": "diff",
        }, headers=h)
        assert too_many.status_code == 400 and "最多同时画 9 张" in too_many.json()["error"]

        # 1) 同画风「同画面抽卡（same）」2 张：1 次分镜 + 2 次生图
        r_same = tc.post("/api/music/song-art/batch", json={
            "song_id": "batch-same", "title": "春风", "artist": "歌手A",
            "count": 2, "mode": "same", "note": "海边",
        }, headers=h)
        assert r_same.status_code == 200 and r_same.json()["total"] == 2 and r_same.json()["started"] == 2
        for _ in range(40):
            imgs = tc.get("/api/music/song-art/batch-same/images", headers=h).json()
            if len(imgs["images"]) == 2 and imgs["active_jobs"] == 0:
                break
            time.sleep(0.05)
        assert len(imgs["images"]) == 2 and imgs["active_jobs"] == 0
        assert len(board_calls) == 1 and len(img_calls) == 2

        # 2) 同画风「不同脑洞（diff）」2 张：一起构思 + 2 次分镜 + 2 次生图
        board_calls.clear()
        img_calls.clear()
        r_diff = tc.post("/api/music/song-art/batch", json={
            "song_id": "batch-diff", "title": "夏夜", "artist": "歌手B",
            "count": 2, "mode": "diff",
        }, headers=h)
        assert r_diff.status_code == 200 and r_diff.json()["total"] == 2
        for _ in range(40):
            imgs = tc.get("/api/music/song-art/batch-diff/images", headers=h).json()
            if len(imgs["images"]) == 2 and imgs["active_jobs"] == 0:
                break
            time.sleep(0.05)
        assert len(imgs["images"]) == 2 and imgs["active_jobs"] == 0
        assert len(board_calls) == 3 and len(img_calls) == 2
        assert "画风已定为 film" in board_calls[0] and "可选画风编号" not in board_calls[0]
        assert {next(i for i in (1, 2) if f"画面设想编号{i}。" in prompt) for prompt in board_calls[1:]} == {1, 2}
        assert {im["style_key"] for im in imgs["images"]} == {"film"}

        # 3) 多主体 × 多画风（2 × 2 = 4 张并行）
        board_calls.clear()
        img_calls.clear()
        r_combo = tc.post("/api/music/song-art/batch", json={
            "song_id": "batch-combo", "title": "星光", "artist": "歌手C",
            "subjects": ["character", "nijika"], "styles": ["film", "hechima"], "count": 1, "mode": "diff",
        }, headers=h)
        assert r_combo.status_code == 200 and r_combo.json()["total"] == 4
        assert set(r_combo.json()["variants"]) == {"character-preset", "character-preset.hechima", "nijika-preset", "nijika-preset.hechima"}
        for _ in range(50):
            imgs = tc.get("/api/music/song-art/batch-combo/images", headers=h).json()
            if len(imgs["images"]) == 4 and imgs["active_jobs"] == 0:
                break
            time.sleep(0.05)
        assert len(imgs["images"]) == 4 and imgs["active_jobs"] == 0
        assert {im["variant"] for im in imgs["images"]} == {"character-preset", "character-preset.hechima", "nijika-preset", "nijika-preset.hechima"}
        assert len(board_calls) == 5 and len(img_calls) == 4
        assert {im["style_key"] for im in imgs["images"]} == {"film", "hechima"}
        assert atelier.PARALLEL == 6


@pytest.mark.asyncio(loop_scope="session")
async def test_song_art_batch_shares_research_and_refs_once(pool, clean, settings, monkeypatch):
    """只在构思阶段查角色，按实际出场角色复用外貌与立绘。"""
    h = {"Origin": settings.origin}
    ref_url = "https://official.test/myu-stand.png"
    png_ref = _image("PNG", (220, 170, 240))
    png_out = _image("PNG", (160, 200, 240))
    sealer = Sealer(settings.seal_key.get_secret_value())

    chat_reqs: list[dict] = []
    img_downloads = 0
    image_gen_ref_counts: list[int] = []
    search_hits = 0

    def lore_handler(req: httpx.Request) -> httpx.Response:
        nonlocal search_hits
        if req.url.host == "api.bgm.tv":
            search_hits += 1
            return httpx.Response(200, json={"data": [{
                "id": 901, "name": "明石繆", "name_cn": "明石缪", "summary": "虚拟歌手。",
                "images": {"large": ref_url},
            }]})
        return httpx.Response(200, json={"items": [], "query": {"pages": []}})

    def ref_img_handler(req: httpx.Request) -> httpx.Response:
        nonlocal img_downloads
        if str(req.url) == ref_url:
            img_downloads += 1
            return httpx.Response(200, content=png_ref, headers={"content-type": "image/png"})
        return httpx.Response(404)

    def llm_handler(req: httpx.Request) -> httpx.Response:
        if req.url.path.endswith("/chat/completions"):
            body = json.loads(req.content.decode())
            has_tools = bool(body.get("tools"))
            msgs = body["messages"]
            has_tool_result = any(m.get("role") == "tool" for m in msgs)
            user_msg = next((m["content"] for m in msgs if m.get("role") == "user"), "")
            chat_reqs.append({"has_tools": has_tools, "has_tool_result": has_tool_result, "user": user_msg})
            # 只有构思的第一轮触发角色查询
            if has_tools and not has_tool_result:
                return httpx.Response(200, json={
                    "choices": [{
                        "message": {
                            "role": "assistant",
                            "content": "",
                            "tool_calls": [{
                                "id": f"tc-{len(chat_reqs)}",
                                "type": "function",
                                "function": {
                                    "name": "search_music_lore",
                                    "arguments": json.dumps({"query": "明石繆", "kind": "character"}, ensure_ascii=False),
                                },
                            }],
                        },
                        "finish_reason": "tool_calls",
                    }],
                    "usage": {"prompt_tokens": 80, "completion_tokens": 30},
                })
            idx = len(chat_reqs)
            doc = {
                "summary": f"雨夜场景{idx}",
                "subject": f"明石繆在雨夜窗边抬头望向窗外，方案 {idx}",
                "scene": f"细雨霓虹街景，左侧留白，方案 {idx}",
                "camera": "中近景平视",
                "style": "",
                "avoid": "",
                "refs": [{"source": "url", "url": ref_url, "role_note": "明石繆官方立绘"}] if has_tools else [],
            }
            if "请先把这" in user_msg:
                names = {int(i): ["明石繆"] for i in re.findall(r"(?m)^(\d+)\. 画原作角色", user_msg)}
                doc = _mock_idea_doc(user_msg, names=names) | {
                    "song_notes": "工具核实了歌曲原作背景",
                    "characters": [{"name": "明石繆", "appearance": "浅紫短发", "refs": doc["refs"]}],
                }
            return httpx.Response(200, json={
                "choices": [{"message": {"role": "assistant", "content": json.dumps(doc, ensure_ascii=False)}}],
                "usage": {"prompt_tokens": 100, "completion_tokens": 80},
            })
        if req.url.path.endswith("/images/edits"):
            # multipart 上传了参考图时走 /images/edits（统计每个表单字段，避免把 filename="image..." 算两遍）
            image_gen_ref_counts.append(req.content.count(b'form-data; name="image'))
            return httpx.Response(200, json={
                "data": [{"b64_json": base64.b64encode(png_out).decode()}],
                "usage": {"input_tokens": 10, "output_tokens": 10},
            })
        if req.url.path.endswith("/images/generations"):
            image_gen_ref_counts.append(0)
            return httpx.Response(200, json={
                "data": [{"b64_json": base64.b64encode(png_out).decode()}],
                "usage": {"input_tokens": 10, "output_tokens": 10},
            })
        return httpx.Response(404)

    monkeypatch.setattr(server.state, "llm_transport", httpx.MockTransport(llm_handler), raising=False)
    monkeypatch.setattr(server.state, "lore_transport", httpx.MockTransport(lore_handler), raising=False)
    monkeypatch.setattr(atelier, "_fetch_transport", httpx.MockTransport(ref_img_handler))
    monkeypatch.setattr(atelier, "_worker", {"loop": None, "tasks": set()})
    app = server.build_app(settings.model_copy(update={"dev_owner": True}))

    with TestClient(app, client=("127.0.0.1", 5000)) as tc:
        tc.post("/api/butler/config", json={
            "api_key": f"sk-share-{SECRET_MARK}", "base_url": "https://gw.test/v1",
            "model_deep": "m-deep", "model_fast": "m-fast", "model_image": "gpt-image-2.6", "enabled": True,
        }, headers=h)
        tc.post("/api/music/song-art/settings", json={"subject": "character", "style": "preset", "style_fixed": "film"}, headers=h)

        # 混合主体 4 张共用一个构思，只有实际出场的角色收到外貌与官方图。
        resp = tc.post("/api/music/song-art/batch", json={
            "song_id": "share-rain", "title": "私は雨 (Cover)", "artist": "明石繆",
            "subjects": ["nijika", "character"], "styles": ["film", "hechima"], "count": 1, "mode": "diff",
        }, headers=h)
        assert resp.status_code == 200 and resp.json()["total"] == 4
        for _ in range(60):
            imgs = tc.get("/api/music/song-art/share-rain/images", headers=h).json()
            if len(imgs["images"]) == 4 and imgs["active_jobs"] == 0:
                break
            time.sleep(0.05)
        assert len(imgs["images"]) == 4 and imgs["active_jobs"] == 0

        # 构思含一次工具轮，四张分镜各一次且免工具。
        tool_reqs = [c for c in chat_reqs if c["has_tools"]]
        fast_reqs = [c for c in chat_reqs if not c["has_tools"]]
        assert len(tool_reqs) == 2 and len(fast_reqs) == 4
        assert all("请先把这 4 张" in c["user"] for c in tool_reqs)
        for i in range(1, 5):
            prompt, = [c["user"] for c in fast_reqs if f"画面设想编号{i}。" in c["user"]]
            assert ("浅紫短发" in prompt) == ("画原作角色" in prompt)
            assert "工具核实了歌曲原作背景" in prompt
        assert search_hits >= 1
        hits_after_batch1 = search_hits
        assert img_downloads == 1  # 参考图只从外网下载一次，后续命中本地缓存
        # 2 个 character 变体各带 1 张参考图，2 个 nijika 变体各 0 张参考图
        assert sorted(image_gen_ref_counts) == [0, 0, 1, 1]

        # 核实数据库里 2 个 character 变体版本共享同一张缓存参考图，2 个 nijika 变体 refs 为空
        async with pool.acquire() as conn:
            rows = await conn.fetch(
                """SELECT a.variant, v.refs
                     FROM music_song_art a
                     JOIN atelier_versions v ON v.work_id = a.atelier_work_id
                    WHERE a.song_id = 'share-rain'""",
            )
            by_var = {r["variant"]: json.loads(r["refs"]) for r in rows}
            assert len(by_var["character-preset"]) == 1 and len(by_var["character-preset.hechima"]) == 1
            assert by_var["character-preset"][0]["image_id"] == by_var["character-preset.hechima"][0]["image_id"]
            assert by_var["nijika-preset"] == [] and by_var["nijika-preset.hechima"] == []

            # 3) 后续再读同一首歌素材时，即使歌手名变了，也能按 song_id 直接拿到本曲已核实的参考图
            mat = await music_song_art.song_material(
                conn, song_id="share-rain", title="私は雨 (Cover)", artist="其他翻唱标注", album="", sealer=sealer,
            )
            assert ref_url in mat["cached_refs"] and "本曲已核实" in mat["cached_refs"]

        # 同一变体也用一次构思，三张分镜从同一份角色资料取用参考图。
        chat_reqs.clear()
        image_gen_ref_counts.clear()
        r_diff = tc.post("/api/music/song-art/batch", json={
            "song_id": "share-diff3", "title": "夜雨", "artist": "新歌手X",
            "subjects": ["character"], "styles": ["film"], "count": 3, "mode": "diff",
        }, headers=h)
        assert r_diff.status_code == 200 and r_diff.json()["total"] == 3
        for _ in range(60):
            imgs2 = tc.get("/api/music/song-art/share-diff3/images", headers=h).json()
            if len(imgs2["images"]) == 3 and imgs2["active_jobs"] == 0:
                break
            time.sleep(0.05)
        assert len(imgs2["images"]) == 3 and imgs2["active_jobs"] == 0
        assert len([c for c in chat_reqs if c["has_tools"]]) == 2
        assert len([c for c in chat_reqs if not c["has_tools"]]) == 3
        assert image_gen_ref_counts == [1, 1, 1]
        assert img_downloads == 1  # 全程仍然命中本地缓存，0 次重复下载
        assert search_hits == hits_after_batch1  # 查同一角色也直接命中本地 lore 缓存，0 次新增外网搜索


@pytest.mark.asyncio(loop_scope="session")
async def test_nine_ideas_flow_into_later_batches_and_single_draw(pool, clean, settings, monkeypatch):
    import asyncio

    chats = []
    breakdown = asyncio.Event()
    write_boards = asyncio.Event()
    draw_images = asyncio.Event()
    started_boards = 0
    png = _image("PNG", (120, 170, 210))

    async def gateway(req):
        nonlocal started_boards
        if req.url.path.endswith("/images/generations"):
            await asyncio.wait_for(draw_images.wait(), timeout=15)
            return httpx.Response(200, json={"data": [{"b64_json": base64.b64encode(png).decode()}]})
        body = json.loads(req.content)
        prompt = next(msg["content"] for msg in body["messages"] if msg["role"] == "user")
        chats.append((prompt, bool(body.get("tools"))))
        if "请先把这" in prompt:
            doc = {"ideas": []} if "稍后另画" in prompt else _mock_idea_doc(prompt, prefix="九张同批设想", style_key="pencil")
        else:
            if "本张分到的画面设想" in prompt:
                started_boards += 1
                if started_boards == 9:
                    breakdown.set()
                await asyncio.wait_for(write_boards.wait(), timeout=15)
            doc = {"summary": "分镜概要", "subject": "海平面", "scene": "雨后的月台",
                   "camera": "自然平视", "style_key": "film", "refs": []}
        return httpx.Response(200, json={"choices": [{"message": {"role": "assistant", "content": json.dumps(doc)}}]})

    fetched = []

    async def lyrics(st, song_id):
        fetched.append(song_id)
        return LYRIC

    events = []
    original_publish = music_song_art.publish_space_event

    def publish(kind, data):
        if data.get("error"):
            events.append((kind, data))
        original_publish(kind, data)

    monkeypatch.setattr(music_song_art, "publish_space_event", publish)
    monkeypatch.setattr(music_song_art, "_fetch_live_lyrics", lyrics)
    monkeypatch.setattr(server.state, "llm_transport", httpx.MockTransport(gateway), raising=False)
    monkeypatch.setattr(atelier, "_worker", {"loop": None, "tasks": set()})
    with TestClient(server.build_app(settings.model_copy(update={"dev_owner": True})), client=("127.0.0.1", 5000)) as tc:
        h = _save_gateway(tc, settings, f"sk-nine-{SECRET_MARK}")
        root = "/api/music/song-art"
        payload = {"song_id": "batch-nine", "title": "哀悼", "artist": "歌手", "subjects": ["scenery"], "styles": ["limited"]}
        tc.post(root + "/settings", headers=h, json={"style_pool": ["pencil", "movie"]})
        too_many = tc.post(root + "/batch", headers=h, json=payload | {"count": 10})
        assert too_many.status_code == 400
        assert not chats
        out = tc.post(root + "/batch", headers=h, json=payload | {"count": 9, "note": "细雨", "chips": ["wide"]}).json()
        assert out["started"] == out["total"] == 9

        async def all_boards_started():
            await asyncio.wait_for(breakdown.wait(), timeout=10)

        tc.portal.call(all_boards_started)
        assert len(chats) == 10 and [tools for _, tools in chats] == [True] + [False] * 9
        first_prompt = chats[0][0]
        assert LYRIC in first_prompt and "细雨" in first_prompt and "大远景" in first_prompt
        assert "pencil" in first_prompt and "movie" in first_prompt
        first_ideas = [f"九张同批设想编号{i}。" for i in range(1, 10)]
        for idea in first_ideas:
            assert sum(idea in prompt for prompt, _ in chats[1:]) == 1
        assert fetched == ["batch-nine"]
        images_url = root + "/batch-nine/images"
        building = tc.get(images_url, headers=h).json()
        assert building["active_jobs"] == 9 and building["queue"][0]["count"] == 9

        second = tc.post(root + "/batch", headers=h, json=payload | {
            "count": 1, "note": "稍后另画", "styles": ["film", "movie"], "client_token": "opt-follow",
        }).json()
        assert second["started"] == 2
        for variant in second["variants"]:
            status = _poll_until_done(tc, "batch-nine", variant, h)
            assert status["mode"] == "failed" and "给齐 2 条设想" in status["error"]
        assert len(chats) == 12 and [tools for _, tools in chats[-2:]] == [True, False]
        assert all(idea in chats[-2][0] for idea in first_ideas)
        assert len(events) == 1 and events[0][1]["client_token"] == "opt-follow"

        tc.portal.call(write_boards.set)
        for _ in range(60):
            queued = tc.get(images_url, headers=h).json()
            if len(queued["queue"]) == 9:
                break
            time.sleep(0.05)
        assert queued["active_jobs"] == 9 and all(q["kind"] == "atelier" for q in queued["queue"])

        async with pool.acquire() as conn:
            stored = await conn.fetch(
                """SELECT v.song_art_idea FROM atelier_versions v JOIN music_song_art a ON a.atelier_work_id = v.work_id
                   WHERE a.song_id = $1 ORDER BY v.id DESC""", "batch-nine",
            )
            sealer = Sealer(settings.seal_key.get_secret_value())
            assert all(row["song_art_idea"].startswith("enc:") for row in stored)
            assert [sealer.open(row["song_art_idea"]) for row in stored] == first_ideas[::-1]
            assert await music_song_art.ideas.song_history(conn, sealer, "batch-nine", []) == first_ideas[::-1]

        tc.portal.call(draw_images.set)
        for _ in range(80):
            done = tc.get(images_url, headers=h).json()
            if len(done["images"]) == 9 and done["active_jobs"] == 0:
                break
            time.sleep(0.05)
        assert len(done["images"]) == 9 and {im["style_key"] for im in done["images"]} == {"pencil"}

        single = tc.post(root + "/batch", headers=h, json=payload | {"count": 1, "styles": ["movie"]}).json()
        assert single["started"] == 1 and _poll_until_done(tc, "batch-nine", single["variants"][0], h)["mode"] == "art"
        single_prompt, tools = chats[-1]
        assert len(chats) == 13 and tools and "本张分到的画面设想" not in single_prompt
        assert all(idea in single_prompt for idea in first_ideas)


@pytest.mark.asyncio(loop_scope="session")
@pytest.mark.parametrize("restart", [False, True])
async def test_interrupted_batch_ideas_release_all_variants(pool, clean, settings, monkeypatch, restart):
    import asyncio

    called = asyncio.Event()

    async def gateway(request):
        assert request.url.path.endswith("/chat/completions")
        called.set()
        await asyncio.Future()

    monkeypatch.setattr(server.state, "llm_transport", httpx.MockTransport(gateway), raising=False)
    monkeypatch.setattr(atelier, "_worker", {"loop": None, "tasks": set()})
    app = server.build_app(settings.model_copy(update={"dev_owner": True}))
    with TestClient(app, client=("127.0.0.1", 5000)) as tc:
        h = _save_gateway(tc, settings, f"sk-interrupt-{SECRET_MARK}")
        root = "/api/music/song-art"
        sid = "batch-interrupted"
        batch = tc.post(root + "/batch", headers=h, json={
            "song_id": sid, "subjects": ["mygo", "nijika"], "styles": ["pencil"], "client_token": f"opt-interrupt-{restart}",
        }).json()
        assert batch["started"] == 2

        async def started():
            await asyncio.wait_for(called.wait(), timeout=5)

        tc.portal.call(started)
        queue = tc.get(f"{root}/{sid}/images", headers=h).json()["queue"]
        assert len(queue) == 2

        if restart:
            async def stop_tasks():
                tasks = {music_song_art._TASKS[(sid, v)] for v in batch["variants"]}
                for task in tasks:
                    task.cancel()
                await asyncio.gather(*tasks, return_exceptions=True)

            tc.portal.call(stop_tasks)
            assert tc.portal.call(music_song_art.resume_pending, server.state) == 0
        else:
            assert tc.post(root + "/queue/cancel", headers=h, json={"id": queue[0]["id"]}).json()["ok"]
            surviving = tc.get(f"{root}/{sid}/images", headers=h).json()["queue"]
            assert [entry["id"] for entry in surviving] == [queue[1]["id"]]
            assert tc.post(root + "/queue/cancel", headers=h, json={"id": queue[1]["id"]}).json()["ok"]
        for variant in batch["variants"]:
            status = _poll_until_done(tc, sid, variant, h)
            if restart:
                assert status["mode"] == "failed" and "重启打断了整批曲绘" in status["error"]
            else:
                assert status["mode"] == "none"
        images = tc.get(f"{root}/{sid}/images", headers=h).json()
        assert images["active_jobs"] == 0 and images["queue"] == []


@pytest.mark.asyncio(loop_scope="session")
async def test_song_art_cover_archive_and_director_chips(pool, clean, settings, monkeypatch):
    """曲绘 2.0 第一期回归：
    1) 三组轻量导演筹码合并进分镜提示词；
    2) 单曲钦定默认主封面后在 /images 置顶并返回 cover_image_id；跨歌曲乱设主封面返回 400；
    3) 归档隐藏（不真删）把废片移出默认切图与收藏复盘，?include_archived=1 可查到并随时恢复；
    4) 归档主封面自动解除主封面锁定；把已归档图设为主封面自动取消归档。
    """
    assert "演出或舞台" in music_song_art.merge_director_note("", ["stage", "rain_night", "unknown"])
    assert "雨夜" in music_song_art.merge_director_note("多一点蓝色", ["rain_night"])
    assert music_song_art.merge_director_note("只要蓝天", []) == "只要蓝天"

    h = {"Origin": settings.origin}
    board_prompts: list[str] = []
    png_out = _image("PNG", (120, 170, 220))

    def llm_handler(req: httpx.Request) -> httpx.Response:
        if req.url.path.endswith("/chat/completions"):
            body = json.loads(req.content.decode())
            msg = next((m["content"] for m in body["messages"] if m.get("role") == "user"), "")
            board_prompts.append(msg)
            idx = len(board_prompts)
            doc = {
                "summary": f"选片测试{idx}",
                "subject": f"角色在雨夜舞台上自然站立 {idx}",
                "scene": f"雨夜霓虹与大远景留白 {idx}",
                "camera": "大远景平视",
                "style": "清透动画风",
                "avoid": "",
                "refs": [],
            }
            return httpx.Response(200, json={
                "choices": [{"message": {"role": "assistant", "content": json.dumps(doc, ensure_ascii=False)}}],
                "usage": {"prompt_tokens": 60, "completion_tokens": 50},
            })
        if req.url.path.endswith(("/images/generations", "/images/edits")):
            return httpx.Response(200, json={
                "data": [{"b64_json": base64.b64encode(png_out).decode()}],
                "usage": {"input_tokens": 10, "output_tokens": 10},
            })
        return httpx.Response(404)

    monkeypatch.setattr(server.state, "llm_transport", httpx.MockTransport(llm_handler), raising=False)
    monkeypatch.setattr(atelier, "_worker", {"loop": None, "tasks": set()})
    app = server.build_app(settings.model_copy(update={"dev_owner": True}))

    with TestClient(app, client=("127.0.0.1", 5000)) as tc:
        tc.post("/api/butler/config", json={
            "api_key": f"sk-curate-{SECRET_MARK}", "base_url": "https://gw.test/v1",
            "model_deep": "m-deep", "model_fast": "m-fast", "model_image": "gpt-image-2.6", "enabled": True,
        }, headers=h)
        tc.post("/api/music/song-art/settings", json={"subject": "song", "style": "preset", "style_fixed": "film"}, headers=h)

        # 1) 带三组导演筹码连抽 2 张
        r = tc.post("/api/music/song-art/batch", json={
            "song_id": "curate-s1", "title": "青空", "artist": "歌手A",
            "count": 2, "mode": "same", "chips": ["stage", "rain_night", "wide"], "note": "保留星光",
        }, headers=h)
        assert r.status_code == 200
        for _ in range(50):
            res = tc.get("/api/music/song-art/curate-s1/images", headers=h).json()
            if len(res["images"]) == 2 and res["active_jobs"] == 0:
                break
            time.sleep(0.05)
        assert len(res["images"]) == 2 and res["cover_image_id"] is None and res["archived_count"] == 0
        assert any("演出或舞台" in p and "雨夜" in p and "大远景" in p and "保留星光" in p for p in board_prompts)

        img_a = res["images"][0]["image_id"]
        img_b = res["images"][1]["image_id"]
        assert "thumb=1" in res["images"][0]["thumb_url"]

        # 2) 把第二张 img_b 钦定为主封面：置顶排第一位
        cov = tc.post("/api/music/song-art/curate-s1/cover", json={"image_id": img_b}, headers=h)
        assert cov.status_code == 200 and cov.json()["cover_image_id"] == img_b
        res2 = tc.get("/api/music/song-art/curate-s1/images", headers=h).json()
        assert res2["cover_image_id"] == img_b
        assert res2["images"][0]["image_id"] == img_b and res2["images"][0]["is_cover"] is True

        # 跨歌曲乱设主封面应被拒
        bad_cov = tc.post("/api/music/song-art/other-song/cover", json={"image_id": img_b}, headers=h)
        assert bad_cov.status_code == 400

        # 3) 先收藏 img_b，再归档隐藏它：应从默认列表和收藏复盘里隐去、解除主封面，但 ?include_archived=1 可找回
        tc.post(f"/api/atelier/images/{img_b}/star", json={"on": True}, headers=h)
        assert tc.get("/api/music/song-art/starred", headers=h).json()["total"] == 1

        arch = tc.post(f"/api/music/song-art/images/{img_b}/archive", json={"archived": True}, headers=h)
        assert arch.status_code == 200 and arch.json()["archived"] is True
        res3 = tc.get("/api/music/song-art/curate-s1/images", headers=h).json()
        assert [x["image_id"] for x in res3["images"]] == [img_a]
        assert res3["cover_image_id"] is None and res3["archived_count"] == 1
        assert tc.get("/api/music/song-art/starred", headers=h).json()["total"] == 0

        res_all = tc.get("/api/music/song-art/curate-s1/images?include_archived=1", headers=h).json()
        assert len(res_all["images"]) == 2
        arch_row = next(x for x in res_all["images"] if x["image_id"] == img_b)
        assert arch_row["archived"] is True

        # 4) 把已归档的 img_b 直接设为主封面：自动取消归档并置顶
        cov2 = tc.post("/api/music/song-art/curate-s1/cover", json={"image_id": img_b}, headers=h)
        assert cov2.status_code == 200 and cov2.json()["cover_image_id"] == img_b
        res4 = tc.get("/api/music/song-art/curate-s1/images", headers=h).json()
        assert [x["image_id"] for x in res4["images"]] == [img_b, img_a]
        assert res4["archived_count"] == 0
        assert tc.get("/api/music/song-art/starred", headers=h).json()["total"] == 1


def test_song_art_frontend_cover_archive_and_chips_logic():
    """前端曲绘控制器：主封面优先展示、归档隐藏自动切下一张、导演筹码目录与后端一致并透传。"""
    mod = (ROOT / "hakoniwa/static/space/music-song-art.js").as_uri()
    backend_keys = sorted(music_song_art.DIRECTOR_CHIPS.keys())
    script = f"""
import assert from 'node:assert/strict';
import {{
  createSongArt, toggleSongArt, setSongArtCover, archiveSongArtImage, redrawSongArt, songArtMeta, HIGHLIGHT_DIRECTOR_CHIPS,
}} from {json.dumps(mod)};
const backendKeys = new Set({json.dumps(backend_keys)});
assert.ok(HIGHLIGHT_DIRECTOR_CHIPS.every(([key]) => backendKeys.has(key)), '可见的镜头筹码都能被后端识别');

let shown = '';
const calls = [];
let imgState = [
  {{ image_id: 202, work_id: 20, url: '/api/atelier/images/202/image', thumb_url: '/api/atelier/images/202/thumb', variant: 'song-auto', starred: false, is_cover: true, archived: false }},
  {{ image_id: 201, work_id: 20, url: '/api/atelier/images/201/image', thumb_url: '/api/atelier/images/201/thumb', variant: 'song-auto', starred: false, is_cover: false, archived: false }},
];
let coverId = 202;
const ctrl = createSongArt({{
  getSnap: () => ({{ song: {{ id: 's2', title: 'Rain', artist: 'A', album: 'B', albumId: 'al2' }}, listened: 30 }}),
  post: async (url, body) => {{
    calls.push([url, body]);
    if (url === '/api/music/song-art') return {{ ok: true, mode: 'art', url: '/api/music/song-art/s2/image?v=song-auto', variant: 'song-auto', atelier_work_id: 20, image_id: 201, starred: false }};
    if (url.endsWith('/cover')) {{
      coverId = Number(body.image_id) || 0;
      return {{ ok: true, song_id: 's2', cover_image_id: coverId || null }};
    }}
    if (url.endsWith('/archive')) {{
      const iid = Number(url.match(/images\\/(\\d+)\\/archive/)[1]);
      imgState = imgState.filter((x) => x.image_id !== iid);
      if (coverId === iid) coverId = 0;
      return {{ ok: true, image_id: iid, song_id: 's2', archived: Boolean(body.archived) }};
    }}
    return {{ ok: true }};
  }},
  get: async (url) => {{
    if (url.includes('/images')) return {{ ok: true, images: imgState, cover_image_id: coverId, archived_count: 2 - imgState.length, active_jobs: 0 }};
    return {{ ok: true }};
  }},
  showArt: (u) => {{ shown = u; }},
  restore: () => {{ shown = ''; }},
  target: {{ addEventListener() {{}}, removeEventListener() {{}} }},
}});

await toggleSongArt();
await new Promise((r) => setTimeout(r, 15));
// 服务端锁定主封面 202 应自动优先生效
assert.equal(shown, '/api/atelier/images/202/image');
assert.equal(songArtMeta().imageId, 202);
assert.equal(songArtMeta().isCover, true);

// 归档当前展示的 202 后自动切到下一张 201
const ar = await archiveSongArtImage(202, true);
assert.equal(ar.ok, true);
assert.equal(shown, '/api/atelier/images/201/image');
assert.equal(songArtMeta().imageId, 201);
assert.equal(songArtMeta().archivedCount, 1);

// 设 201 为主封面
const cv = await setSongArtCover(201);
assert.equal(cv.ok, true);
assert.equal(songArtMeta().isCover, true);

// 带导演筹码重画透传 chips
await redrawSongArt('加点雨滴', {{ chips: ['rain_night', 'wide'] }});
const redrawCall = calls.find(([u, b]) => u === '/api/music/song-art' && b.redraw);
assert.deepEqual(redrawCall[1].chips, ['rain_night', 'wide']);

// P0-1 回归：选片灯箱无变更拉取 loadSongArtImages 绝不重入死循环触发 stateListeners，且跨变体主封面仍保持 shown 状态
const {{ loadSongArtImages, subscribeSongArtState, songArtState, applySongArtPrefs }} = await import({json.dumps(mod)});
let emitHits = 0;
const unsub = subscribeSongArtState(() => {{ emitHits += 1; }});
await loadSongArtImages({{ songId: 's2', includeArchived: true }});
assert.equal(emitHits, 0, '无状态变化时 fetchImages 不应重复广播 emit');
unsub();
applySongArtPrefs({{ subject: 'cast', cast: {{ kessoku: ['伊地知虹夏'] }},
  castCatalog: [{{ units: [{{ key: 'kessoku', members: [{{ name: '伊地知虹夏', solo_variant: 'nijika' }}] }}] }}], style: 'preset' }});
assert.equal(songArtState(), 'shown', '当前曲目展示跨变体主封面或专辑绑定画风时按钮保持 shown');

ctrl.dispose();
console.log('song_art_phase1_ok');
"""
    r = subprocess.run(["node", "--input-type=module", "-e", script], capture_output=True, text=True, timeout=30)
    assert r.returncode == 0, r.stdout + r.stderr
    assert "song_art_phase1_ok" in r.stdout


@pytest.mark.asyncio(loop_scope="session")
async def test_gpt_image2_prompt_order_seamless_ref_and_avatar_filter(pool, clean, monkeypatch):
    """回归（2026-11-27）：对齐 GPT-Image-2 官方规范：
    1) compose_prompt 先输出 Style 再 Scene 再主体，避免高保真参考图抢占赛璐珞画风；
    2) 彩铅/色粉/马克笔与角色主体锁定全身纯 2D 结构与约 6 头身匀称比例，去掉诱发头身割裂的「Avoid: 写实人脸」，参考图只认五官发色；
    3) 自动参考图过滤 1:1 实心社交头像裁图与小缩略图，保留透明底全身立绘与竖版立绘。"""
    import io
    from PIL import Image

    def _make_bytes(size: tuple[int, int], fmt: str, *, transparent: bool = False) -> bytes:
        mode = "RGBA" if transparent else "RGB"
        color = (200, 120, 140, 0) if transparent else (200, 120, 140)
        im = Image.new(mode, size, color)
        if transparent:
            im.putpixel((size[0] // 2, size[1] // 2), (200, 120, 140, 255))
        buf = io.BytesIO()
        im.save(buf, format=fmt)
        return buf.getvalue()

    # 800x800 实心方形头像 / 200x200 导航小图标被拒；2000x2000 透明底立绘与 800x1200 竖版立绘放行
    assert music_song_art.is_usable_auto_ref_image(_make_bytes((800, 800), "JPEG")) is False
    assert music_song_art.is_usable_auto_ref_image(_make_bytes((400, 400), "PNG", transparent=False)) is False
    assert music_song_art.is_usable_auto_ref_image(_make_bytes((200, 200), "PNG", transparent=True)) is False
    assert music_song_art.is_usable_auto_ref_image(_make_bytes((1200, 1200), "PNG", transparent=True)) is True
    assert music_song_art.is_usable_auto_ref_image(_make_bytes((800, 1200), "PNG", transparent=False)) is True
    assert music_lore._is_usable_ref_image_url("https://static.utaitedb.net/img/Artist/mainOrig/27871.png?v=5") is False

    board = {
        "summary": "夏末海边回眸",
        "subject": "湊あくあ穿浅蓝亚麻连衣裙赤脚走在沙滩上回头微笑",
        "scene": "夏末傍晚的海边小镇沙滩",
        "camera": "高位中景斜俯拍",
        "style": "",
        "style_key": "pencil",
        "avoid": "",
    }
    segs = music_song_art.build_segments(
        title="未だ、青い", artist="湊あくあ", album="未だ、青い",
        subject="character", style="preset", board=board, ref_notes=["参考湊あくあ的官方外貌"],
    )
    composed = atelier.compose_prompt(segs)
    assert composed.startswith(f"Style: {music_song_art.STYLE_CATALOG['pencil'][1][:12]}")
    assert composed.index("Style: ") < composed.index("Scene: ") < composed.index("参考图说明")
    assert "头身" in segs["subject"] and "只用来认五官" in segs["subject"]
    assert segs["avoid"] == music_song_art.BAN_ZH
    assert "纸纹" in segs["style"] and "深烟灰蓝" not in segs["style"]      # 画风不再指定底色

    # _resolve_refs 自动跳过下载回来才发现是 800x800 实心头像的网络图，不写进缓存
    sealer = Sealer(base64.b64encode(b"r" * 32).decode())

    class _St:
        pass

    st = _St()
    st.pool = pool
    st.sealer = sealer

    async def fake_fetch(url: str) -> bytes:
        if "avatar" in url:
            return _make_bytes((800, 800), "JPEG")
        return _make_bytes((800, 1200), "PNG")

    monkeypatch.setattr(atelier, "fetch_web_image", fake_fetch)
    refs, notes = await music_song_art._resolve_refs(
        st,
        [
            {"source": "url", "url": "https://official.test/avatar_crop.jpg", "role_note": "方形头像"},
            {"source": "url", "url": "https://official.test/stand_full.png", "role_note": "全身立绘"},
        ],
        actor="owner",
        artist="湊あくあ",
    )
    assert len(refs) == 1 and notes == ["全身立绘"]


@pytest.mark.asyncio(loop_scope="session")
async def test_song_art_v2_deck_gallery_album_series_delete_and_nijika_talk(pool, clean, settings, monkeypatch):
    """曲绘 2.0 第二～四期 + 彻底删除全链路回归：
    1) 角色底牌：本地粘贴/上传 data_url 锁定单曲角色与立绘 → 生图直挂该立绘且分镜带锁定人物（虹夏主体仍隔离）；
       歌手级锁定跨曲生效，clear_artist 一键恢复自动；/deck/search 返回候选官方图；
    2) 曲绘画册与专辑连载：专辑绑定默认画风后新曲自动沿用、/fill 只补画未画曲目、/gallery 多维筛选与分册计数准确；
    3) 虹夏共赏记忆：music_talk.render 自然输出本曲主封面/角色底牌/专辑画风，/starred 返回主封面数与连载专辑摘要；
    4) 彻底删除：删主封面自动回退到剩余图，删光最后一张自动清理空曲绘行与孤立画桌作品，非曲绘图片越权删除返回 404。
    """
    from datetime import timezone
    from hakoniwa import music_talk

    h = {"Origin": settings.origin}
    png_custom = _image("PNG", (230, 140, 190))
    png_out = _image("PNG", (140, 190, 230))
    data_url = "data:image/png;base64," + base64.b64encode(png_custom).decode()

    board_prompts: list[str] = []
    edits_ref_counts: list[int] = []
    edits_bodies: list[bytes] = []

    def lore_handler(req: httpx.Request) -> httpx.Response:
        if req.url.host == "api.bgm.tv":
            return httpx.Response(200, json={"data": [{
                "id": 777, "name": "星野アイ", "name_cn": "星野爱", "summary": "偶像。",
                "images": {"large": "https://official.test/ai.png"},
            }]})
        return httpx.Response(200, json={"items": [], "query": {"pages": []}})

    def llm_handler(req: httpx.Request) -> httpx.Response:
        if req.url.path.endswith("/chat/completions"):
            body = json.loads(req.content.decode())
            msg = next((m["content"] for m in body["messages"] if m.get("role") == "user"), "")
            board_prompts.append(msg)
            idx = len(board_prompts)
            doc = {
                "summary": f"月夜独白{idx}",
                "subject": f"人物在窗前静静回望 {idx}",
                "scene": f"透明水彩蓝调夜色 {idx}",
                "camera": "中近景平视",
                "style": "透明水彩",
                "avoid": "",
                "refs": [],
            }
            return httpx.Response(200, json={
                "choices": [{"message": {"role": "assistant", "content": json.dumps(doc, ensure_ascii=False)}}],
                "usage": {"prompt_tokens": 50, "completion_tokens": 50},
            })
        if req.url.path.endswith("/images/edits"):
            edits_ref_counts.append(req.content.count(b'form-data; name="image'))
            edits_bodies.append(req.content)
            return httpx.Response(200, json={
                "data": [{"b64_json": base64.b64encode(png_out).decode()}],
                "usage": {"input_tokens": 10, "output_tokens": 10},
            })
        if req.url.path.endswith("/images/generations"):
            edits_ref_counts.append(0)
            return httpx.Response(200, json={
                "data": [{"b64_json": base64.b64encode(png_out).decode()}],
                "usage": {"input_tokens": 10, "output_tokens": 10},
            })
        return httpx.Response(404)

    monkeypatch.setattr(server.state, "llm_transport", httpx.MockTransport(llm_handler), raising=False)
    monkeypatch.setattr(server.state, "lore_transport", httpx.MockTransport(lore_handler), raising=False)
    monkeypatch.setattr(atelier, "_worker", {"loop": None, "tasks": set()})
    app = server.build_app(settings.model_copy(update={"dev_owner": True}))
    sealer = Sealer(settings.seal_key.get_secret_value())

    with TestClient(app, client=("127.0.0.1", 5000)) as tc:
        tc.post("/api/butler/config", json={
            "api_key": f"sk-v2-{SECRET_MARK}", "base_url": "https://gw.test/v1",
            "model_deep": "m-deep", "model_fast": "m-fast", "model_image": "gpt-image-2.6", "enabled": True,
        }, headers=h)
        tc.post("/api/music/song-art/settings", json={"subject": "character", "style": "auto"}, headers=h)

        # 1) 搜索候选立绘 + 上传 data_url 锁定单曲角色底牌
        srch = tc.post("/api/music/song-art/v2-s1/deck/search", json={
            "title": "アイドル", "artist": "YOASOBI", "query": "星野アイ",
        }, headers=h)
        assert srch.status_code == 200 and any("ai.png" in c["url"] for c in srch.json()["candidates"])

        saved_deck = tc.post("/api/music/song-art/v2-s1/deck", json={
            "title": "アイドル", "artist": "明石繆", "album": "Cover Vol.1",
            "scope": "song", "character_name": "星野アイ（私服）", "data_url": data_url,
        }, headers=h)
        assert saved_deck.status_code == 200
        act_deck = saved_deck.json()["active"]
        assert act_deck["scope"] == "song" and act_deck["character_name"] == "星野アイ（私服）" and len(act_deck["image_ids"]) == 1

        # 2) 为专辑 alb-v2 绑定「透明水彩」连载画风
        alb_set = tc.post("/api/music/song-art/albums/alb-v2/prefs", json={
            "album_name": "Cover Vol.1", "artist_name": "明石繆", "style_key": "watercolor",
        }, headers=h)
        assert alb_set.status_code == 200 and alb_set.json()["style_label"] == "透明水彩"

        # 触发 v2-s1 生图：即使全局是 style=auto，因属于 alb-v2 应自动走 character-preset.watercolor，且挂上锁定的底牌图
        c1 = tc.post("/api/music/song-art", json={
            "song_id": "v2-s1", "title": "アイドル", "artist": "明石繆", "album": "Cover Vol.1", "album_id": "alb-v2",
        }, headers=h)
        assert c1.status_code == 200 and c1.json()["variant"] == "character-preset.watercolor"
        done1 = _poll_until_done(tc, "v2-s1", "character-preset.watercolor", h)
        assert done1["mode"] == "art"
        assert any("星野アイ（私服）" in p for p in board_prompts)
        assert edits_ref_counts[-1] == 1  # 上传了 1 张锁定参考图走 /images/edits
        # 锁定立绘要严格参考角色本身的特征（鹿乃的鹿角鹿耳这类），2026-12-06 曾被删成只认「外貌」
        assert "严格参考用户锁定的「星野アイ（私服）」长相与角色本身的特征".encode() in edits_bodies[-1]

        # 切 nijika 主体画同一首歌：外部锁定角色参考图绝不混入
        tc.post("/api/music/song-art/batch", json={
            "song_id": "v2-s1", "title": "アイドル", "artist": "明石繆", "album": "Cover Vol.1", "album_id": "alb-v2",
            "subjects": ["nijika"], "styles": ["film"], "count": 1,
        }, headers=h)
        for _ in range(50):
            imgs_s1 = tc.get("/api/music/song-art/v2-s1/images", headers=h).json()
            if len(imgs_s1["images"]) == 2 and imgs_s1["active_jobs"] == 0:
                break
            time.sleep(0.05)
        assert edits_ref_counts[-1] == 0

        # 歌手级底牌锁定跨歌生效 + 专辑一键补画未画曲目（即使开着全局 album_reuse，补画仍逐首真画而非假复用）
        tc.post("/api/music/song-art/settings", json={"album_reuse": True}, headers=h)
        tc.post("/api/music/song-art/v2-s1/deck", json={
            "title": "アイドル", "artist": "明石繆", "scope": "artist",
            "character_name": "明石繆本尊", "image_ids": act_deck["image_ids"], "data_url": data_url,
        }, headers=h)
        # 回归（2026-12-06 用户「为什么会搜到那么多无关的角色和图」）：用这位歌手的歌画别的作品角色时缓存在她名下的立绘不进候选
        async with pool.acquire() as conn:
            cols = [r["column_name"] for r in await conn.fetch(
                "SELECT column_name FROM information_schema.columns WHERE table_name = 'atelier_images' AND column_name <> 'id'")]
            col_sql = ", ".join(cols)
            for u, lbl in (("https://x/kaguya.png", "参考かぐや的官方外貌与设定"), ("https://x/mew.png", "明石繆 官方立绘")):
                iid = await conn.fetchval(
                    f"INSERT INTO atelier_images ({col_sql}) SELECT {col_sql} FROM atelier_images WHERE id = $1 RETURNING id",
                    act_deck["image_ids"][0],
                )
                await conn.execute(
                    "INSERT INTO music_ref_image_cache (url, atelier_image_id, label, artist_hint) VALUES ($1, $2, $3, '明石繆')",
                    u, iid, lbl,
                )
        deck_s2 = tc.get("/api/music/song-art/v2-s2/deck?artist=明石繆", headers=h).json()
        artist_labels = [c["label"] for c in deck_s2["candidates"] if c["source"] == "artist"]
        assert "明石繆 官方立绘" in artist_labels and not any("かぐや" in lbl for lbl in artist_labels)
        assert deck_s2["active"]["scope"] == "artist" and deck_s2["active"]["character_name"] == "明石繆本尊"
        # 回归（2026-12-06 用户「鹿乃有好几套不同的形象 只用一套的话就太死板了」）：一个角色能锁几套形象，候选里都标成已锁
        assert len(deck_s2["active"]["image_ids"]) == 2 and deck_s2["active"]["image_ids"][0] == act_deck["image_ids"][0]
        assert {c["image_id"] for c in deck_s2["candidates"] if c["source"] == "locked"} == set(deck_s2["active"]["image_ids"])

        fill_res = tc.post("/api/music/song-art/albums/alb-v2/fill", json={
            "album_name": "Cover Vol.1", "artist_name": "明石繆",
            "songs": [
                {"id": "v2-s1", "title": "アイドル", "artist": "明石繆", "album": "Cover Vol.1"},
                {"id": "v2-s2", "title": "夜に駆ける", "artist": "明石繆", "album": "Cover Vol.1"},
            ],
        }, headers=h).json()
        assert fill_res["ok"] is True and fill_res["already_ready"] == 1 and fill_res["queued"] == 1
        _poll_until_done(tc, "v2-s2", "character-preset.watercolor", h)
        tc.post("/api/music/song-art/settings", json={"album_reuse": False}, headers=h)

        # P0-2 回归：归档某首歌全部成图后，/status 变为 none、/image 返回 404，但 ?include_archived=1 可恢复并重新对齐状态
        s2_only_iid = tc.get("/api/music/song-art/v2-s2/images", headers=h).json()["images"][0]["image_id"]
        tc.post(f"/api/music/song-art/images/{s2_only_iid}/archive", json={"archived": True}, headers=h)
        assert tc.get("/api/music/song-art/v2-s2/status?v=character-preset.watercolor", headers=h).json()["mode"] == "none"
        assert tc.get("/api/music/song-art/v2-s2/image?v=character-preset.watercolor", headers=h).status_code == 404
        assert len(tc.get("/api/music/song-art/v2-s2/images?include_archived=1", headers=h).json()["images"]) == 1
        tc.post(f"/api/music/song-art/images/{s2_only_iid}/archive", json={"archived": False}, headers=h)
        assert tc.get("/api/music/song-art/v2-s2/status?v=character-preset.watercolor", headers=h).json()["mode"] == "art"
        assert tc.get("/api/music/song-art/v2-s2/image?v=character-preset.watercolor", headers=h).status_code == 200

        # 设主封面 + 收藏一张 -> 检查曲绘画册 /gallery 与虹夏共赏上下文
        first_iid = imgs_s1["images"][0]["image_id"]
        second_iid = imgs_s1["images"][1]["image_id"]
        tc.post("/api/music/song-art/v2-s1/cover", json={"image_id": first_iid}, headers=h)
        tc.post(f"/api/atelier/images/{first_iid}/star", json={"on": True}, headers=h)

        gal = tc.get("/api/music/song-art/gallery", headers=h).json()
        assert gal["ok"] is True and gal["facets"]["counts"]["all"] == 3 and gal["facets"]["counts"]["starred"] == 1
        assert any(a["album_id"] == "alb-v2" and a["style_label"] == "透明水彩" for a in gal["facets"]["albums"])
        gal_star = tc.get("/api/music/song-art/gallery?filter=starred", headers=h).json()
        assert len(gal_star["items"]) == 1 and gal_star["items"][0]["image_id"] == first_iid
        album_page = tc.get("/api/music/song-art/gallery?album_id=alb-v2&limit=1", headers=h).json()
        assert len(album_page["items"]) == 1 and album_page["next_offset"] == 1
        assert {t["id"] for t in album_page["playlist"]["tracks"]} == {"v2-s1", "v2-s2"}
        assert len(album_page["playlist"]["tracks"]) == 2
        assert "playlist" not in gal
        second_page = tc.get("/api/music/song-art/gallery?album_id=alb-v2&limit=1&offset=1", headers=h).json()
        assert "playlist" not in second_page and len(second_page["items"]) == 1


        starred_digest = tc.get("/api/music/song-art/starred", headers=h).json()
        assert starred_digest["pinned_covers_count"] == 1
        assert any(d["character_name"] == "明石繆本尊" for d in starred_digest["locked_artist_decks"])
        assert any(a["album_id"] == "alb-v2" for a in starred_digest["album_series"])

        async with pool.acquire() as conn:
            talk_ctx = await music_talk.context(
                conn, sealer, "owner",
                {"id": "v2-s1", "title": "アイドル", "artist": "明石繆", "album": "Cover Vol.1", "album_id": "alb-v2", "playing": True},
                timezone.utc,
            )
            rendered = music_talk.render(talk_ctx, timezone.utc)
            assert "曲绘共赏状态" in rendered and "明石繆本尊" in rendered and "透明水彩" in rendered

            # 越权保护：非曲绘的普通上传图（比如底牌上传的 ref 图）不允许通过曲绘删除接口删掉
            bad_del = tc.post(f"/api/music/song-art/images/{act_deck['image_ids'][0]}/delete", json={}, headers=h)
            assert bad_del.status_code == 404

        # 4) 彻底删除测试：删掉 v2-s1 的两张图后，v2-s1 的列表与主封面全部干净清空；删掉 v2-s2 的唯一一张图后连 music_song_art 行也清空
        d1 = tc.post(f"/api/music/song-art/images/{first_iid}/delete", json={}, headers=h)
        assert d1.status_code == 200 and d1.json()["deleted"] is True
        after_d1 = tc.get("/api/music/song-art/v2-s1/images", headers=h).json()
        assert [x["image_id"] for x in after_d1["images"]] == [second_iid] and after_d1["cover_image_id"] is None

        s2_iid = tc.get("/api/music/song-art/v2-s2/images", headers=h).json()["images"][0]["image_id"]
        d_s2 = tc.delete(f"/api/music/song-art/images/{s2_iid}", headers=h)
        assert d_s2.status_code == 200
        st_s2 = tc.get("/api/music/song-art/v2-s2/status?v=character-preset.watercolor", headers=h).json()
        assert st_s2["mode"] == "none"


@pytest.mark.asyncio(loop_scope="session")
async def test_manual_multi_draw_not_swallowed_by_auto_draw_pending_and_camera_discipline(pool, clean, settings, monkeypatch):
    """2026-11-27 回归（修复用户反馈「三连抽是假的 永远只会生成一张图片」）：
    1) 当「自动曲绘（auto_all=1, 10秒）」刚触发并把 (song_id, variant) 置为 pending 时，
       用户手动点击 3 连抽（/batch, count=3）不得被旧 pending 锁吞成 started=0，必须照常启动 3 张并挂入同一作品；
    2) 分镜尚未入队画桌期间，GET /images 的 active_jobs 立刻准报真实在画张数（>=3，不再谎报成 1）；
    3) 胶片水彩支持
    """
    import asyncio
    cool_txt, cool_post = music_song_art.resolve_film_stock(scene="清晨海风防波堤", camera="50mm平视")
    assert cool_post == "cool_film" and "Pro 400H" in cool_txt
    warm_txt, warm_post = music_song_art.resolve_film_stock(scene="黄昏夕阳坡道", camera="50mm平视")
    assert warm_post == "film" and "Portra 400" in warm_txt
    # P0/P1 审查回归：legacy 轮换池首项不抛 KeyError；auto 填短名或空串自动展开精选画风；轮换空键不误加胶片暗房
    rot_legacy = music_song_art.look_text("rotate", style_key="film", pool=("mignon", "rella"))
    assert "胶片水彩" in rot_legacy
    rot_fallback = music_song_art.look_text("rotate", style_key="", pool=("mignon", "rella"))
    assert "mignon" in rot_fallback
    auto_b = music_song_art.parse_board(
        json.dumps({"summary": "水彩海风", "subject": "少女", "scene": "海边", "camera": "50mm平视", "style": "水彩点彩手稿", "style_key": "signac"}),
        style="auto",
    )
    assert auto_b.get("style_key") == "signac" and "西涅克" in auto_b["style"]
    assert music_song_art.film_postprocess_mode(style="rotate", style_key="", variant="song-rotate") == ""

    h = {"Origin": settings.origin}
    png_out = _image("PNG", (140, 175, 225))
    auto_gate = asyncio.Event()
    batch_gate = asyncio.Event()
    cancel_gate = asyncio.Event()
    board_seq = 0

    async def slow_llm_handler(req: httpx.Request) -> httpx.Response:
        nonlocal board_seq
        if req.url.path.endswith("/chat/completions"):
            body = json.loads(req.content.decode())
            msg = next((m["content"] for m in body["messages"] if m.get("role") == "user"), "")
            board_seq += 1
            idx = board_seq
            # 让首张自动曲绘卡在写分镜阶段，模拟线上前 40 秒 pending 窗口
            if idx == 1:
                await asyncio.wait_for(auto_gate.wait(), timeout=10.0)
            if "请先把这" in msg:
                await asyncio.wait_for(batch_gate.wait(), timeout=10.0)
            if "待撤回单" in msg:
                await asyncio.wait_for(cancel_gate.wait(), timeout=10.0)
            doc = {
                "summary": f"海堤场景{idx}",
                "subject": f"角色在海堤散步 {idx}",
                "scene": f"夏末清冽海风海堤 {idx}",
                "camera": "50mm 自然平视中景",
                "style_key": "bonnard",
                "style": "",
                "avoid": "",
                "refs": [],
            }
            if "请先把这" in msg:
                doc = _mock_idea_doc(msg)
            return httpx.Response(200, json={
                "choices": [{"message": {"role": "assistant", "content": json.dumps(doc, ensure_ascii=False)}}],
                "usage": {"prompt_tokens": 50, "completion_tokens": 50},
            })
        if req.url.path.endswith(("/images/generations", "/images/edits")):
            return httpx.Response(200, json={
                "data": [{"b64_json": base64.b64encode(png_out).decode()}],
                "usage": {"input_tokens": 10, "output_tokens": 10},
            })
        return httpx.Response(404)

    monkeypatch.setattr(server.state, "llm_transport", httpx.MockTransport(slow_llm_handler), raising=False)
    monkeypatch.setattr(atelier, "_worker", {"loop": None, "tasks": set()})
    app = server.build_app(settings.model_copy(update={"dev_owner": True}))

    with TestClient(app, client=("127.0.0.1", 5000)) as tc:
        tc.post("/api/butler/config", json={
            "api_key": f"sk-real3-{SECRET_MARK}", "base_url": "https://gw.test/v1",
            "model_deep": "m-deep", "model_fast": "m-fast", "model_image": "gpt-image-2.6", "enabled": True,
        }, headers=h)
        tc.post("/api/music/song-art/settings", json={
            "subject": "character", "style": "auto", "auto_all": True,
        }, headers=h)

        # 1) 10 秒自动曲绘率先占位 pending（正在慢速写分镜）
        r_auto = tc.post("/api/music/song-art", json={
            "song_id": "race-3draw", "title": "未だ、青い", "artist": "湊あくあ", "auto": "all",
        }, headers=h)
        assert r_auto.status_code == 200 and r_auto.json()["mode"] == "wait"

        # 2) 自动曲绘还在 pending 时，用户手动点「连抽 3 张」：绝不能 started=0！
        r_batch = tc.post("/api/music/song-art/batch", json={
            "song_id": "race-3draw", "title": "未だ、青い", "artist": "湊あくあ",
            "count": 3, "mode": "diff",
        }, headers=h)
        bj = r_batch.json()
        assert r_batch.status_code == 200 and bj["total"] == 3 and bj["started"] == 3

        # 此时分镜尚未入队画桌，/images 必须准报 >= 3 张在画（而不是旧版的 1），且 queue 返回实时分镜条目
        mid_imgs = tc.get("/api/music/song-art/race-3draw/images", headers=h).json()
        assert mid_imgs["active_jobs"] >= 3
        assert len(mid_imgs["queue"]) >= 2 and all(q["state"] == "storyboarding" for q in mid_imgs["queue"])

        # 3) 再追加一单并立即取消该单，验证生图队列随时可加、单条可撤且不影响前序任务
        tc.post("/api/music/song-art/batch", json={
            "song_id": "race-3draw", "title": "未だ、青い", "artist": "湊あくあ",
            "styles": ["pencil"], "count": 1, "note": "待撤回单",
        }, headers=h)
        q_with_extra = tc.get("/api/music/song-art/race-3draw/images", headers=h).json()["queue"]
        extra_item = next(q for q in q_with_extra if q.get("note") == "待撤回单")
        cancel_res = tc.post("/api/music/song-art/queue/cancel", json={"id": extra_item["id"]}, headers=h).json()
        assert cancel_res["ok"] is True

        # 放行自动曲绘分镜，等全部（1 自动 + 3 连抽 = 4 张）落盘并归于同一作品
        tc.portal.call(auto_gate.set)
        tc.portal.call(batch_gate.set)
        for _ in range(80):
            done_imgs = tc.get("/api/music/song-art/race-3draw/images", headers=h).json()
            if len(done_imgs["images"]) == 4 and done_imgs["active_jobs"] == 0:
                break
            time.sleep(0.05)
        assert len(done_imgs["images"]) == 4 and done_imgs["active_jobs"] == 0 and done_imgs["queue"] == []
        assert len({im["work_id"] for im in done_imgs["images"]}) == 1
        # 缓存命中返回统一画桌图片地址，杜绝首次铺图把 3MB 原图下载两遍
        hit_art = tc.post("/api/music/song-art", json={"song_id": "race-3draw", "title": "未だ、青い"}, headers=h).json()
        assert hit_art["mode"] == "art" and hit_art["url"].startswith("/api/atelier/images/")


def test_style_key_backfill_and_clean_variant_parts_regressions() -> None:
    """回归 2026-11-28 线上实测：
    1) auto/rotate 生成记录能从提示词识别出真实画风（如博纳尔、赛璐珞、胶片水彩）；
    2) 画册 _variant_parts 绝不把 auto/rotate/limited 或脏串 nijika-preset/song-auto 塞入按画风筛选项；
    3) 画桌 normalize_params 保留真实 style_key，_job_out 解密备注且绝不泄露 enc:v1 密文。
    """
    from hakoniwa import atelier, music_song_art as msa, music_song_art_v2 as msa_v2
    from hakoniwa.seal import Sealer, new_key

    sealer = Sealer(new_key())

    # 1) 提示词画风反推
    assert msa.infer_style_key_from_text(msa.STYLE_CATALOG["bonnard"][1]) == "bonnard"
    assert msa.infer_style_key_from_text(msa.STYLE_CATALOG["cel90s"][1]) == "cel90s"
    assert msa.infer_style_key_from_text("包含 Pierre Bonnard 干色粉松散点彩肌理") == "bonnard"
    assert msa.infer_style_key_from_text("包含 35mm Natura 1600 银盐颗粒") == "film"

    # 2) _variant_parts 净化
    subj, sk, slabel = msa_v2._variant_parts("character-auto", "bonnard")
    assert (subj, sk, slabel) == ("character", "bonnard", "色粉斑驳点彩")

    subj2, sk2, slabel2 = msa_v2._variant_parts("character-auto", "")
    assert subj2 == "character" and sk2 == "" and slabel2 == "按歌挑"

    subj3, sk3, slabel3 = msa_v2._variant_parts("legacy-nijika-preset", "")
    assert (subj3, sk3, slabel3) == ("nijika", "film", "胶片水彩")

    subj4, sk4, slabel4 = msa_v2._variant_parts("v1-song-auto", "")
    assert subj4 == "song" and sk4 == "" and slabel4 == "按歌挑"

    # 3) normalize_params 与队列备注脱密
    norm = atelier.normalize_params({"size": "1536x1024", "quality": "high", "n": 1, "style_key": "cel90s"})
    assert norm["style_key"] == "cel90s"

    sealed_note = sealer.seal("海边雨夜（不同脑洞 1/3）")
    from datetime import datetime, timezone
    now = datetime.now(timezone.utc)
    fake_row = {
        "id": 9, "version_id": 3, "want": 1, "done": 0, "state": "queued", "error": "",
        "note": sealed_note, "created_by": "owner", "created_at": now, "started_at": None, "finished_at": None,
    }
    assert atelier._job_out(fake_row, sealer)["note"] == "海边雨夜（不同脑洞 1/3）"
    assert atelier._job_out(fake_row, None)["note"] == ""
    assert msa._clean_queue_note("听歌时画的曲绘（不同脑洞 1/3）") == ""
    assert msa._clean_queue_note("海边雨夜（不同脑洞 1/3）") == "海边雨夜（不同脑洞 1/3）"
    assert msa._display_label_for_variant_and_style("character-auto", "cel90s") == "原作角色 · 90年代赛璐珞"


@pytest.mark.asyncio(loop_scope="session")
async def test_song_queue_decrypts_note_and_cancel_purges_empty_work(pool, clean, settings) -> None:
    """回归 2026-11-28：队列解密 enc:v1 备注；取消 0 成图任务时自动回收画桌空壳作品；只读旁观下 get_work 不报 500。"""
    from hakoniwa import atelier, music_song_art as msa, viewer
    from hakoniwa.seal import Sealer

    sealer = Sealer(settings.seal_key.get_secret_value())
    async with pool.acquire() as conn:
        wid, vid = await atelier.enqueue_work_version(
            conn, sealer, existing_work_id=None, title="曲绘 · 测试曲", author=msa.SONG_ART,
            segments={"subject": "少女", "style": msa.STYLE_CATALOG["bonnard"][1]},
            params={"size": "1536x1024", "quality": "high", "n": 1, "style_key": "bonnard"},
            refs=[], actor="owner", purpose=msa.IMAGE_PURPOSE, awaiting=False, note="星空下奔跑",
        )
        await conn.execute(
            """INSERT INTO music_song_art (song_id, variant, album_id, title, artist, album, content_type, prompt, source, origin_song_id, status, atelier_work_id)
               VALUES ('s_q1', 'character-auto', 'alb1', '测试曲', '歌手A', '专辑A', '', '', 'generated', '', 'pending', $1)""",
            wid,
        )
        await conn.execute("UPDATE atelier_jobs SET client_token=$1 WHERE version_id=$2", "opt-test-queue", vid)
        q = await msa.song_queue(conn, "s_q1", sealer=sealer)
        assert len(q) == 1
        assert q[0]["note"] == "星空下奔跑"
        assert "enc:" not in q[0]["note"]
        assert q[0]["label"] == "原作角色 · 色粉斑驳点彩"
        assert msa._queue_label("旧队列名", "opt-other") == "旧队列名"
        assert msa._queue_label("尚未画出的画风", "opt-blind-test") == "画风盲盒"
        await conn.execute("UPDATE atelier_jobs SET client_token=$1 WHERE version_id=$2", "opt-blind-test", vid)
        assert (await msa.song_queue(conn, "s_q1", sealer=sealer))[0]["label"] == "画风盲盒"
        assert q[0]["variant"] == "character-auto"

        # 存量未写 style_key 的旧版曲绘经 backfill_song_art_style_keys 幂等回填后，get_work 与画册均准确读出真实画风
        legacy_made = await atelier.create_work(
            conn, sealer, title="曲绘 · 旧存量", segments={"subject": "少女", "style": msa.STYLE_CATALOG["cel90s"][1]},
            params={"size": "1536x1024", "quality": "high", "n": 1}, refs=[], actor=msa.SONG_ART,
        )
        lwid, lvid = int(legacy_made["work_id"]), int(legacy_made["version_id"])
        limg = await atelier.store_image(conn, _image("PNG", (80, 120, 200)), actor=msa.SONG_ART, role="result", version_id=lvid, sealer=sealer)
        await conn.execute(
            """INSERT INTO music_song_art (song_id, variant, album_id, title, artist, album, content_type, prompt, source, origin_song_id, status, atelier_work_id, atelier_image_id)
               VALUES ('s_leg1', 'character-auto', 'alb_leg', '旧歌', '歌手B', '专辑B', 'image/png', '', 'generated', '', 'ready', $1, $2)""",
            lwid, int(limg["id"]),
        )
        assert await msa.backfill_song_art_style_keys(conn, sealer) == 1
        assert await msa.backfill_song_art_style_keys(conn, sealer) == 0
        s_imgs = await msa.song_images(conn, sealer, "s_leg1")
        assert len(s_imgs) == 1 and s_imgs[0]["style_key"] == "cel90s" and s_imgs[0]["style_label"] == "90年代赛璐珞"

        # 只读旁观会话下读取画桌作品绝不抛 ReadOnlySQLTransactionError
        tok = viewer.READ_ONLY.set(True)
        try:
            await conn.execute("SET default_transaction_read_only = on")
            got = await atelier.get_work(conn, sealer, wid)
            assert got["work"]["id"] == wid
            got_leg = await atelier.get_work(conn, sealer, lwid)
            assert got_leg["versions"][0]["params"]["style_key"] == "cel90s"
        finally:
            await conn.execute("SET default_transaction_read_only = off")
            viewer.READ_ONLY.reset(tok)

    class _St:
        pass
    st = _St()
    st.pool = pool
    st.sealer = sealer
    res = await msa.cancel_song_art_queue_item(st, q[0]["id"])
    assert res["ok"] is True
    async with pool.acquire() as conn:
        rem = await conn.fetchval("SELECT count(*) FROM atelier_works WHERE id = $1", wid)
        assert rem == 0, "取消无成图的曲绘任务后必须顺手清掉画桌空壳作品"


@pytest.mark.asyncio(loop_scope="session")
async def test_bind_atelier_image_to_song_art_and_safe_unbind(pool, clean, settings, monkeypatch) -> None:
    """回归线上 chat_msg#884（2026-11-27 07:57）：
    1) 画桌里的用户自绘成图 / 别曲已有曲绘可通过 /api/music/song-art/bind 与虹夏 MCP song_art(action='set_cover'/'bind')
       直接绑定到当前在放（或指定）歌曲并设为主封面，零拷贝、不牵连原作品的其他版本；
    2) 绑定后点播放页「曲绘」直接命中主封面（mode='art'），不会误触发重新生图；「留作桌面」pin 也认 bound.<id>；
    3) 在新歌上隐藏或删除跨绑曲绘时，仅解除该曲绑定，绝不误归档或真删用户的画桌原图或原曲曲绘；未绑定的普通画作仍返回 404。
    """
    from hakoniwa import atelier, music_song_art as msa, nijika_mcp
    from hakoniwa.auth import Principal
    from hakoniwa.seal import Sealer

    sealer = Sealer(settings.seal_key.get_secret_value())
    h = {"Origin": settings.origin}

    async with pool.acquire() as conn:
        # 用户在画桌画了 2 个版本的作品（只绑 v2 的成图，v1 不能跟着串进曲绘列表）
        made = await atelier.create_work(
            conn, sealer, title="海风少女", segments={"subject": "海边少女"},
            params={"size": "1536x1024", "quality": "high", "n": 1, "style_key": "film"},
            refs=[], actor="owner",
        )
        owner_wid, v1 = int(made["work_id"]), int(made["version_id"])
        im_v1 = await atelier.store_image(conn, _image("PNG", (20, 40, 80)), actor="owner", role="result", version_id=v1, sealer=sealer)
        v2_out = await atelier.save_version(
            conn, sealer, parent_id=v1, segments={"subject": "海边少女第二版"},
            params={"size": "1536x1024", "quality": "high", "n": 1, "style_key": "film"},
            refs=[], actor="owner",
        )
        v2 = int(v2_out.get("version_id") or v2_out["version"]["id"])
        im_v2 = await atelier.store_image(conn, _image("PNG", (30, 120, 210)), actor="owner", role="result", version_id=v2, sealer=sealer)

        # 另一首歌 song_src 自己的原生曲绘
        src_made = await atelier.create_work(
            conn, sealer, title="曲绘 · 原曲", segments={"subject": "舞台"},
            params={"size": "1536x1024", "quality": "high", "n": 1, "style_key": "cel90s"},
            refs=[], actor=msa.SONG_ART,
        )
        swid, sv1 = int(src_made["work_id"]), int(src_made["version_id"])
        im_src = await atelier.store_image(conn, _image("PNG", (180, 60, 90)), actor=msa.SONG_ART, role="result", version_id=sv1, sealer=sealer)
        await conn.execute(
            """INSERT INTO music_song_art (song_id, variant, album_id, title, artist, album, content_type, prompt, source, origin_song_id, status, atelier_work_id, atelier_image_id)
               VALUES ('song_src', 'song-auto', 'alb_s', '原曲', '歌手S', '专辑S', 'image/png', '', 'generated', '', 'ready', $1, $2)""",
            swid, int(im_src["id"]),
        )
        # 模拟手机/其他标签页正在播放《未だ、青い》
        await conn.execute(
            """INSERT INTO music_sessions (id, owner, snapshot, updated_at)
               VALUES ('sess-aqua', 'owner', $1::jsonb, now())
               ON CONFLICT (id) DO UPDATE SET snapshot = EXCLUDED.snapshot, updated_at = now()""",
            json.dumps({"song": {"id": "aqua-ao", "title": "未だ、青い", "artist": "湊あくあ", "album": "未だ、青い"}}),
        )
        im_v1_id, im_v2_id, im_src_id = int(im_v1["id"]), int(im_v2["id"]), int(im_src["id"])

    monkeypatch.setattr(atelier, "_worker", {"loop": None, "tasks": set()})
    app = server.build_app(settings.model_copy(update={"dev_owner": True}))

    with TestClient(app, client=("127.0.0.1", 5000)) as tc:
        # 未绑定的用户画桌原图调用曲绘删除/归档接口仍严格拦截 404
        assert tc.post(f"/api/music/song-art/images/{im_v1_id}/delete", json={}, headers=h).status_code == 404
        assert tc.post(f"/api/music/song-art/images/{im_v1_id}/archive", json={"archived": True}, headers=h).status_code == 404

        # 1) 画桌「设为曲绘」不传 song_id 时，自动对齐活跃播放会话《未だ、青い》
        r_bind = tc.post("/api/music/song-art/bind", json={"image_id": im_v2_id}, headers=h)
        assert r_bind.status_code == 200, r_bind.text
        b_data = r_bind.json()
        assert b_data["ok"] is True
        assert b_data["song_id"] == "aqua-ao"
        assert b_data["title"] == "未だ、青い"
        assert b_data["cover_image_id"] == im_v2_id
        assert b_data["variant"] == f"bound.{im_v2_id}"

        # 只包含选定的 v2 成图，绝不把同作品的 v1 草稿混进这首歌的曲绘列表
        imgs_res = tc.get("/api/music/song-art/aqua-ao/images", headers=h).json()
        assert [x["image_id"] for x in imgs_res["images"]] == [im_v2_id]
        assert imgs_res["images"][0]["is_cover"] is True
        assert imgs_res["images"][0]["label"] == "画桌选定 · 胶片水彩"

        # 曲绘画册也能看到这张跨绑曲绘，且不会把 bound.<id> 污染进画风分面
        gal = tc.get("/api/music/song-art/gallery", headers=h).json()
        gal_ids = {it["image_id"] for it in gal["items"]}
        assert im_v2_id in gal_ids and im_v1_id not in gal_ids
        assert all(not str(s.get("style_key") or "").startswith("bound") for s in gal["facets"]["styles"])

        # 点「曲绘」按钮（POST /api/music/song-art）直接命中已绑定的主封面，零生图调用；pin 也放行 bound.<id>
        hit = tc.post("/api/music/song-art", json={"song_id": "aqua-ao", "title": "未だ、青い"}, headers=h).json()
        assert hit["ok"] is True and hit["mode"] == "art" and hit["image_id"] == im_v2_id
        pin_res = tc.post(
            "/api/music/song-art/pin",
            json={"song_id": "aqua-ao", "variant": b_data["variant"], "url": b_data["url"]},
            headers=h,
        )
        assert pin_res.status_code == 200 and pin_res.json()["ok"] is True

        # 2) 虹夏 MCP song_art(action='set_cover') 也能把另一首歌的曲绘绑给当前歌
        who_nj = Principal(kind="service", name="nijika", scopes=frozenset({"nijika", "write", "sealed"}))
        mcp_out = tc.portal.call(
            lambda: nijika_mcp.nijika_music_op(
                server.state, who_nj, op="song_art", action="set_cover", song_id="aqua-ao", image_id=im_src_id,
            )
        )
        assert mcp_out["ok"] is True and mcp_out["cover_image_id"] == im_src_id
        imgs_after_mcp = tc.get("/api/music/song-art/aqua-ao/images", headers=h).json()
        assert {x["image_id"] for x in imgs_after_mcp["images"]} == {im_v2_id, im_src_id}
        assert imgs_after_mcp["cover_image_id"] == im_src_id

        # 3) 在 aqua-ao 上删除跨绑过来的原曲曲绘 im_src_id：只解绑 aqua-ao，原曲 song_src 的曲绘完好无损
        del_cross = tc.post(f"/api/music/song-art/images/{im_src_id}/delete", json={"song_id": "aqua-ao"}, headers=h).json()
        assert del_cross["ok"] is True and del_cross.get("unbound") is True
        src_still = tc.get("/api/music/song-art/song_src/images", headers=h).json()
        assert [x["image_id"] for x in src_still["images"]] == [im_src_id]

        # 在 aqua-ao 上隐藏/删除用户自绘成图 im_v2_id：仅解除曲绘绑定，画桌作品与原图完好且未归档
        del_owner_bind = tc.post(f"/api/music/song-art/images/{im_v2_id}/delete", json={"song_id": "aqua-ao"}, headers=h).json()
        assert del_owner_bind["ok"] is True and del_owner_bind.get("unbound") is True
        assert tc.get("/api/music/song-art/aqua-ao/images", headers=h).json()["images"] == []
        work_check = tc.get(f"/api/atelier/works/{owner_wid}", headers=h).json()
        assert not work_check["work"].get("archived")
        assert tc.get(f"/api/atelier/images/{im_v2_id}/image", headers=h).status_code == 200




@pytest.mark.asyncio
@pytest.mark.parametrize(("answer", "expected"), [("right", "right"), (" Left. ", "left"), ("center", ""), ("放左边", "")])
async def test_locate_lyric_side_reads_the_finished_picture(monkeypatch, answer, expected):
    """回归（2026-11-28 洗衣房那张）：只按像素比哪边静，歌词放到了两个人身上；改成把成图交给模型问哪边压人最少。认不出就空着。"""
    from hakoniwa.brain.llm import Config

    async def fake_config(conn, sealer):
        return Config(kind="openai", base_url="https://gw.test/v1", api_key="sk-test", model_deep="m", model_fast="m", enabled=True)

    class _Pool:
        def acquire(self):
            return contextlib.nullcontext(None)

    sent: list[dict] = []

    def handler(req: httpx.Request) -> httpx.Response:
        sent.append(json.loads(req.content))
        return httpx.Response(200, json={"choices": [{"message": {"role": "assistant", "content": answer}, "finish_reason": "stop"}],
                                         "usage": {"prompt_tokens": 1, "completion_tokens": 1}})

    monkeypatch.setattr(music_song_art, "load_config", fake_config)
    buf = io.BytesIO()
    Image.new("RGB", (1536, 992), (40, 60, 90)).save(buf, format="PNG")
    st = SimpleNamespace(pool=_Pool(), sealer=None, llm_transport=httpx.MockTransport(handler))
    assert await music_song_art.locate_lyric_side(st, buf.getvalue()) == expected
    assert sent[0]["messages"][-1]["content"][1]["image_url"]["url"].startswith("data:image/jpeg;base64,")
    assert await music_song_art.locate_lyric_side(st, b"not an image") == ""


def test_cel90s_stays_selectable_and_only_its_face_description_changed():
    """回归（2026-11-28 用户：要改的是赛璐珞的画脸法，「他直接把画风禁用了」）：自动配歌照常能挑到它，
    快捷栏在原位；脸用正面描述，老写法存下来的成图仍认得出是这一款。"""
    look = music_song_art.look_text("auto", preferred_styles=["cel90s", "film"])
    assert "- cel90s：" in look and "90年代赛璐珞、胶片水彩" in look and "最近画过的" in look
    assert "cel90s" in music_song_art.DEFAULT_FAVORITE_STYLES
    text = music_song_art.STYLE_CATALOG["cel90s"][1]
    assert "脸颊圆润柔软" in text and "胶片颗粒" in text
    assert "绝不" not in text and "长脸" not in text
    assert music_song_art.infer_style_key_from_text(text) == "cel90s"
    for old in ("90 年代日本剧场版赛璐珞：手绘海报水粉背景，带色指定影线的赛璐珞人物，16mm 胶片质感。", "手绘海报水粉美术背景配色指定暖色影线（色トレス）"):
        assert music_song_art.infer_style_key_from_text(old) == "cel90s"


_LEGACY_MIGRATED_TEAMS = (
    "kessoku", "muse", "aqours", "nijigasaki", "liella", "hasunosora",
    "mygo", "mujica", "togenashi", "htt", "jelee", "gakumas", "niigo", "vwp",
)


@pytest.mark.asyncio(loop_scope="session")
@pytest.mark.parametrize(("subject", "old_pool", "expected"), [
    ("nijika", "kessoku", {"kessoku": ["伊地知虹夏"]}),
    ("mygo", "", {"mygo": None}),
    ("cast_rotate", " nijika ,mygo,mygo,lovelive", {
        "kessoku": ["伊地知虹夏"], "mygo": None,
        **dict.fromkeys(("muse", "aqours", "nijigasaki", "liella", "hasunosora")),
    }),
    ("cast_rotate", "nijika,kessoku,mygo", {"kessoku": None, "mygo": None}),
    ("cast_rotate", "", dict.fromkeys(_LEGACY_MIGRATED_TEAMS)),
    ("cast_rotate", None, dict.fromkeys(_LEGACY_MIGRATED_TEAMS)),
    ("character", "mygo,lovelive", {}),
])
async def test_cast_settings_migration(pool, clean, subject, old_pool, expected):
    migrations = ROOT / "hakoniwa/migrations"
    legacy = (migrations / "179_song_art_cast.sql").read_text()
    migration = (migrations / "183_song_art_cast_teams.sql").read_text()
    async with pool.acquire() as conn, conn.transaction():
        await conn.execute("DELETE FROM music_song_art_album_prefs WHERE album_id IN ('legacy','rotated','specific')")
        await conn.execute("INSERT INTO settings(key,value,updated_by) VALUES ($1,$2,'test')", music_song_art.SUBJECT_KEY, subject)
        if old_pool is not None:
            await conn.execute("INSERT INTO settings(key,value,updated_by) VALUES ('music.song_art.subject_pool',$1,'test')", old_pool)
        await conn.execute(
            """INSERT INTO music_song_art_album_prefs(album_id, style_key, subject)
                VALUES ('specific', 'film', 'mygo'), ('rotated', 'film', 'cast_rotate'), ('legacy', 'film', 'lovelive')"""
        )
        await conn.execute("INSERT INTO music_song_art(song_id,variant) VALUES ('finished','lovelive-preset')")
        await conn.execute(legacy)
        await conn.execute(migration)
        await conn.execute(migration)
        saved = await music_song_art.read_prefs(conn, include_affinity=False)
        assert saved["subject"] == ("cast" if expected else subject)
        assert saved["cast"] == expected
        assert saved["count"] == "auto" and saved["favorites"] == []
        assert await conn.fetchval("SELECT value FROM settings WHERE key='music.song_art.subject_pool'") is None
        assert [tuple(row) for row in await conn.fetch(
            "SELECT album_id, style_key, subject FROM music_song_art_album_prefs WHERE album_id IN ('legacy','rotated','specific') ORDER BY album_id"
        )] == [("legacy", "film", ""), ("rotated", "film", ""), ("specific", "film", "mygo")]
        assert await conn.fetchval("SELECT variant FROM music_song_art WHERE song_id='finished'") == "lovelive-preset"
        await music_song_art.write_prefs(conn, cast={"aqours": ["渡辺曜"]}, actor="test")
        await conn.execute(migration)
        assert (await music_song_art.read_prefs(conn, include_affinity=False))["cast"] == {"aqours": ["渡辺曜"]}


@pytest.mark.asyncio(loop_scope="session")
async def test_new_cast_entry_reaches_settings_titles_talk_and_atelier(pool, clean, settings, monkeypatch):
    member = mcc.Role("試奏花", ("Shiso Hana",), "蓝色短发")
    entry = mcc.Work("テスト作品", "", (), (member,), label="测试乐队", group="测试作品", unit_ja="テストバンド")
    monkeypatch.setitem(mcc.CAST_CATALOG, "test_band", entry)
    story = _DirectStory(_Gateway("test-key", _image("PNG", (20, 80, 120))))
    with TestClient(_boot_direct(monkeypatch, settings, story), client=("127.0.0.1", 5000)) as tc:
        h = {"Origin": settings.origin}
        prefs = tc.get("/api/music/song-art/settings", headers=h).json()
        group = next(work for work in prefs["cast_catalog"] if work["label"] == "测试作品")
        assert group["units"][0]["key"] == "test_band"
        assert group["units"][0]["members"] == [
            {"name": "試奏花", "aliases": ["Shiso Hana"], "solo_variant": "test_band"},
        ]
        assert mcc.band_official_urls(entry, entry.members) == []
        saved = tc.post("/api/music/song-art/settings", headers=h, json={"subject": "Shiso Hana"}).json()
        assert saved["cast"] == {"test_band": ["試奏花"]}
        materials = tc.get("/api/atelier/materials", headers=h).json()["materials"]
        generated = next(m for m in materials if m["id"] == "preset:band-test_band")
        assert generated["name"].startswith("测试乐队") and member.persona in generated["body"]
        old = next(m for m in materials if m["id"] == "preset:band-lovelive")
        assert old["body"].count("|") == 3 and "高海千歌" in old["body"]
    assert music_song_art.atelier_title("試し", "test_band-auto") == "曲绘 · 試し（测试乐队 · 按歌挑）"
    assert music_talk.variant_label("test_band-auto") == "测试乐队 · 按歌挑"
    assert music_song_art.is_draw_variant("test_band-auto")
    assert mcc.library_cast("Shiso Hana", "").roles_ja == ("試奏花",)


@pytest.mark.asyncio(loop_scope="session")
@pytest.mark.parametrize(("group_count", "counts"), [(1, [9]), (2, [5, 4]), (3, [3, 3, 3]), (5, [2, 2, 2, 2, 1])])
async def test_cast_batch_allocates_requested_total_per_style(pool, clean, settings, monkeypatch, group_count, counts):
    calls = {}
    assignments = []

    async def prepare(_state, *, song_id, variant, count, _sb_hold, ticket, **_):
        music_song_art._SB_TICKETS.pop(ticket)
        calls[variant] = count
        music_song_art._add_storyboarding(song_id, variant, -_sb_hold)

    async def plan(*args, slots, **kwargs):
        assignments.extend(slot["who"] for slot in slots)
        return await _mock_batch_ideas(*args, slots=slots, **kwargs)

    monkeypatch.setattr(music_song_art, "_prepare_and_enqueue", prepare)
    monkeypatch.setattr(music_song_art, "batch_ideas", plan)
    secret = f"sk-image-{SECRET_MARK}"
    story = _DirectStory(_Gateway(secret, _image("PNG", (20, 80, 120))))
    with TestClient(_boot_direct(monkeypatch, settings, story), client=("127.0.0.1", 5000)) as tc:
        h = _save_gateway(tc, settings, secret)
        cast = list(mcc.CAST_CATALOG)[:group_count]
        tc.post("/api/music/song-art/settings", headers=h, json={"subject": "cast", "cast": cast, "count": "all"})
        batch = tc.post("/api/music/song-art/batch", headers=h, json={
            "song_id": "cast-batch", "count": 9, "mode": "diff", "styles": ["pencil"],
        }).json()
        assert batch["started"] == batch["total"] == 9
        assert batch["count"] == 9
        expected = {
            music_song_art.variant_of(key, "preset", "pencil"): count
            for key, count in zip(cast, counts)
        }
        for _ in range(160):
            if len(calls) == len(expected):
                break
            time.sleep(0.025)
        assert calls == expected
        assert assignments == [
            mcc.band_who_text(mcc.CAST_CATALOG[key], count="all")
            for key, count in zip(cast, counts) for _ in range(count)
        ]


@pytest.mark.asyncio(loop_scope="session")
async def test_cast_repeated_non_redraw_waits_for_matching_pending(pool, clean, settings, monkeypatch):
    import asyncio

    async def prepare(_state, *, song_id, variant, _sb_hold, ticket="", **_):
        if ticket:
            music_song_art._SB_TICKETS.pop(ticket)
        music_song_art._add_storyboarding(song_id, variant, -_sb_hold)

    monkeypatch.setattr(music_song_art, "_prepare_and_enqueue", prepare)
    monkeypatch.setattr(music_song_art, "batch_ideas", _mock_batch_ideas)
    secret = f"sk-image-{SECRET_MARK}"
    story = _DirectStory(_Gateway(secret, _image("PNG", (20, 80, 120))))
    with TestClient(_boot_direct(monkeypatch, settings, story), client=("127.0.0.1", 5000)) as tc:
        h = _save_gateway(tc, settings, secret)
        tc.post("/api/music/song-art/settings", headers=h,
                json={"subject": "cast", "cast": ["mygo", "vwp"], "style": "preset", "auto_all": True})
        body = {"song_id": "cast-pending", "title": "歌"}
        a, b = await asyncio.gather(*(
            asyncio.to_thread(tc.post, "/api/music/song-art", json=body, headers=h) for _ in range(2)
        ))
        assert a.json()["variant"] == b.json()["variant"] == "mygo-preset"
        auto = tc.post("/api/music/song-art/batch", headers=h, json=body | {"auto": "all"}).json()
        assert auto["started"] == 0 and auto["variants"] == ["mygo-preset"]
        async with pool.acquire() as conn:
            assert await conn.fetchval("SELECT count(*) FROM music_song_art WHERE song_id='cast-pending'") == 1

        other_style = tc.post("/api/music/song-art/batch", headers=h, json=body | {"auto": "all", "styles": ["pencil"]}).json()
        assert other_style["started"] == 1 and other_style["variants"] == ["vwp-preset.pencil"]
        manual = tc.post("/api/music/song-art/batch", headers=h, json=body | {"count": 3, "mode": "diff"}).json()
        assert manual["started"] == 3 and set(manual["variants"]) == {"mygo-preset", "vwp-preset"}
        tc.post("/api/music/song-art/settings", headers=h, json={"cast": ["kessoku", "vwp"]})
        another_cast = tc.post("/api/music/song-art", headers=h, json=body | {"redraw": True}).json()
        assert another_cast["variant"] == "kessoku-preset"


@pytest.mark.asyncio(loop_scope="session")
@pytest.mark.parametrize(("subject", "cast", "variant"), [
    ("cast", ["mygo"], "mygo-preset"),
    ("character", [], "character-preset"),
])
async def test_auto_batch_waits_for_the_same_pending_variant(pool, clean, settings, monkeypatch, subject, cast, variant):
    async def prepare(_state, *, song_id, variant, _sb_hold, **_):
        music_song_art._add_storyboarding(song_id, variant, -_sb_hold)

    monkeypatch.setattr(music_song_art, "_prepare_and_enqueue", prepare)
    secret = f"sk-image-{SECRET_MARK}"
    story = _DirectStory(_Gateway(secret, _image("PNG", (20, 80, 120))))
    with TestClient(_boot_direct(monkeypatch, settings, story), client=("127.0.0.1", 5000)) as tc:
        h = _save_gateway(tc, settings, secret)
        assert tc.post("/api/music/song-art/settings", headers=h, json={
            "subject": subject, "cast": cast, "style": "preset", "auto_all": True,
        }).json()["ok"]
        body = {"song_id": "solo-pending", "title": "初回"}
        first = tc.post("/api/music/song-art/batch", headers=h, json=body | {"auto": "all"}).json()
        assert first["started"] == 1 and first["variants"] == [variant]
        repeated = tc.post("/api/music/song-art/batch", headers=h, json=body | {"auto": "all"}).json()
        assert repeated["mode"] == "wait" and repeated["started"] == 0 and repeated["variants"] == [variant]

        direct = tc.post("/api/music/song-art", headers=h, json=body | {
            "title": "重复自动请求", "auto": "all", "redraw": True, "count": 2,
        }).json()
        assert direct["mode"] == "wait" and direct["variant"] == variant
        async with pool.acquire() as conn:
            assert await conn.fetchval("SELECT title FROM music_song_art WHERE song_id='solo-pending'") == "初回"

        manual = tc.post("/api/music/song-art/batch", headers=h, json=body | {"count": 3}).json()
        assert manual["started"] == 3 and manual["variants"] == [variant]


@pytest.mark.parametrize("key", ["kessoku", "aqours"])
@pytest.mark.parametrize("named", [False, True], ids=["whole", "named"])
@pytest.mark.parametrize("count", mcc.CAST_COUNTS)
def test_cast_count_matrix_has_exact_prompt_roster(key, named, count):
    work = mcc.CAST_CATALOG[key]
    pool = work.members[1:] if named else work.members
    names = [role.ja for role in pool] if named else None
    first = pool[0]
    excluded = work.members[0] if named else work.members[-1]
    subject = f"{first.ja}往窗外看"
    board = {"subject": subject, "scene": "放学路上", "camera": "中近景", "style": "彩铅"}
    full = count == "all" or (count == "auto" and len(pool) <= 5)
    expected = list(pool) if full else [first]
    instructions = mcc.band_who_text(work, names=names, count=count)
    assert all(role.ja in instructions for role in pool)
    assert ("同一画面必须画齐" in instructions) == full
    if named:
        assert excluded.ja not in instructions
        # 分镜写进了候选池外的人，程序仍交付正确的演员表。
        board["subject"] += f"，{excluded.ja}在一旁冒头"
        board["camera"] += f"，{excluded.ja}进入镜头"
    rendered = music_song_art.build_segments(
        subject=key, style="auto", board=board, member_names=names, cast_count=count,
    )
    assert [role for role in work.members if role.persona in rendered["subject"]] == expected
    if named:
        assert excluded.ja not in " ".join(rendered.values())

    many_names = "、".join(role.ja for role in work.members)
    crowded = mcc.pick_band_members(key, many_names, names=names, count=count)
    limit = len(pool) if full else min(len(pool), 2 if count == "few" else work.max_per_shot)
    assert len(crowded) == limit and set(crowded) <= set(pool)


@pytest.mark.parametrize("count", mcc.CAST_COUNTS)
def test_cast_count_follows_candidate_pool_size(count):
    work = mcc.CAST_CATALOG["aqours"]
    single = work.members[-1]
    assert mcc.pick_band_members("aqours", "海边", names=[single.ja], count=count) == (single,)
    small = work.members[3:7]
    picked = mcc.pick_band_members("aqours", small[0].ja, names=[r.ja for r in small], count=count)
    assert picked == (small if count in ("auto", "all") else small[:1])


@pytest.mark.asyncio(loop_scope="session")
async def test_cast_redraw_keeps_cache_and_uses_new_count_and_official_refs(pool, clean, settings, monkeypatch):
    secret = f"sk-image-{SECRET_MARK}"
    png = _image("PNG", (20, 80, 120))
    gw = _Gateway(secret, png)
    gw.set_png(png)
    gw.mode = "plain"
    story = _DirectStory(gw)
    seen_urls = []

    async def fetch(url):
        seen_urls.append(url)
        return png

    monkeypatch.setattr(atelier, "fetch_web_image", fetch)
    work = mcc.CAST_CATALOG["gakumas"]
    with TestClient(_boot_direct(monkeypatch, settings, story), client=("127.0.0.1", 5000)) as tc:
        h = _save_gateway(tc, settings, secret)
        url = "/api/music/song-art"
        body = {"song_id": "cast-redraw", "title": "合照"}
        prefs = tc.post(url + "/settings", headers=h, json={"subject": "kessoku"}).json()
        assert prefs["cast"] == {"kessoku": None} and prefs["count"] == "auto"
        assert tc.post(url, headers=h, json=body).json()["variant"] == "kessoku-auto"
        done = _poll_until_done(tc, body["song_id"], "kessoku-auto", h)
        assert done["mode"] == "art" and "同一画面必须画齐这 4 位成员" in story.asks[0]
        tc.post(url + "/settings", headers=h, json={"cast": {"kessoku": ["後藤ひとり"]}, "count": "few"})
        assert tc.post(url, headers=h, json=body).json()["image_id"] == done["image_id"]
        assert tc.post(url, headers=h, json=body | {"redraw": True}).json()["variant"] == "kessoku-auto"
        redrawn = _poll_until_done(tc, body["song_id"], "kessoku-auto", h)
        assert redrawn["mode"] == "art"
        assert "候选成员仅限：後藤ひとり。" in story.asks[1]
        # 2026-12-01 参考图分级：孤独摇滚属底模自熟作品，自动出图跳过外站站姿立绘、直走文生图释放姿态自由度
        assert seen_urls == [] and story.edits == []
        assert "伊地知虹夏" not in _gens(gw)[-1]["body"]["prompt"]

        seen_urls.clear()
        settings_out = tc.post(url + "/settings", headers=h, json={
            "cast": {"gakumas": ["葛城リーリヤ", "紫雲清夏", "花海咲季", "月村手毬"]}, "count": "all",
        }).json()
        assert settings_out["count"] == "all"
        assert tc.post(url, headers=h, json=body | {"redraw": True}).json()["variant"] == "gakumas-auto"
        assert _poll_until_done(tc, body["song_id"], "gakumas-auto", h)["mode"] == "art"
        picked = mcc.candidate_pool(mcc.CAST_CATALOG["gakumas"], settings_out["cast"]["gakumas"])
        assert seen_urls == mcc.band_official_urls(work, picked) and len(seen_urls) == 4
        art_request = story.edits[-1]["raw"].decode("utf8", errors="ignore")
        assert all(role.persona in art_request for role in picked)
        assert "第 1 张对应花海咲季、第 2 张对应月村手毬、第 3 张对应葛城リーリヤ、第 4 张对应紫雲清夏" in art_request
        assert "藤田ことね" not in art_request

        async def mark_legacy():
            async with server.state.pool.acquire() as conn:
                await conn.execute(
                    "UPDATE music_song_art SET variant='lovelive-auto' WHERE song_id='cast-redraw' AND variant='kessoku-auto'",
                )

        tc.portal.call(mark_legacy)
        images = tc.get(f"{url}/{body['song_id']}/images", headers=h).json()["images"]
        legacy = next(image for image in images if image["variant"] == "lovelive-auto")
        assert legacy["label"].startswith("LoveLive! ·")
        assert tc.get(legacy["url"], headers=h).status_code == 200


@pytest.mark.asyncio(loop_scope="session")
async def test_explicit_members_album_batch_and_restart_keep_scope(pool, clean, settings, monkeypatch):
    secret = f"sk-image-{SECRET_MARK}"
    story = _DirectStory(_Gateway(secret, _image("PNG", (20, 80, 120))))
    calls = []

    async def prepare(_state, *, song_id, variant, prefs, _sb_hold, ticket="", **_):
        if ticket:
            music_song_art._SB_TICKETS.pop(ticket)
        calls.append((song_id, variant, prefs["member_names"], prefs["count"]))
        music_song_art._add_storyboarding(song_id, variant, -_sb_hold)

    monkeypatch.setattr(music_song_art, "_prepare_and_enqueue", prepare)
    monkeypatch.setattr(music_song_art, "batch_ideas", _mock_batch_ideas)
    with TestClient(_boot_direct(monkeypatch, settings, story), client=("127.0.0.1", 5000)) as tc:
        h = _save_gateway(tc, settings, secret)
        url = "/api/music/song-art"
        saved = tc.post(url + "/albums/members/prefs", headers=h, json={"subject": "渡边曜"}).json()
        assert saved["subject"] == "渡辺曜"
        style_only = tc.post(url + "/albums/members/prefs", headers=h, json={"style_key": "pencil"}).json()
        assert style_only["subject"] == "渡辺曜" and style_only["style_key"] == "pencil"
        tc.post(url + "/settings", headers=h, json={"count": "all"})
        out = tc.post(url, headers=h, json={"song_id": "album-member", "album_id": "members"}).json()
        assert out["variant"] == "aqours-preset.pencil"
        batch = tc.post(url + "/batch", headers=h, json={
            "song_id": "batch-members", "subjects": ["高海千歌", "渡边曜", "by", "虹夏"],
        }).json()
        assert batch["ok"] is False
        batch = tc.post(url + "/batch", headers=h, json={
            "song_id": "batch-members", "subjects": ["高海千歌", "渡边曜", "虹夏", "mygo"],
        }).json()
        assert set(batch["variants"]) == {"aqours-auto", "nijika-auto", "mygo-auto"}
        one = tc.post(url + "/batch", headers=h, json={
            "song_id": "batch-object", "subjects": {"aqours": ["渡辺曜"]},
        }).json()
        assert one["variants"] == ["aqours-auto"]
        for _ in range(40):
            if len(calls) == 5:
                break
            time.sleep(0.025)
        assert ("album-member", "aqours-preset.pencil", ["渡辺曜"], "all") in calls
        assert ("batch-members", "aqours-auto", ["高海千歌", "渡辺曜"], "all") in calls
        assert ("batch-members", "nijika-auto", ["伊地知虹夏"], "all") in calls
        assert ("batch-members", "mygo-auto", None, "all") in calls
        assert ("batch-object", "aqours-auto", ["渡辺曜"], "all") in calls

        tc.post(url + "/settings", headers=h, json={"cast": {"aqours": ["高海千歌"]}, "count": "few"})
        assert tc.portal.call(music_song_art.resume_pending, server.state) == 2
        for _ in range(40):
            if len(calls) == 7:
                break
            time.sleep(0.025)
        assert calls.count(("album-member", "aqours-preset.pencil", ["渡辺曜"], "all")) == 2
        assert calls.count(("batch-members", "aqours-auto", ["高海千歌", "渡辺曜"], "all")) == 1
        for variant in ("aqours-auto", "nijika-auto", "mygo-auto"):
            failed = tc.get(f"{url}/batch-members/status?v={variant}", headers=h).json()
            assert failed["mode"] == "failed" and "重启打断了整批曲绘" in failed["error"]

        async with pool.acquire() as conn:
            ctx = await music_talk.song_art_context_for_talk(
                conn, Sealer(settings.seal_key.get_secret_value()), song_id="album-member", album_id="members",
            )
        assert ctx["album_subject_label"] == "渡辺曜"


def test_song_art_proportion_anchor_prevents_bobblehead():
    """回归（2026-11-29）：头身比要写成数字（只写「比例正常」会退化成大头），同一张只说一次；多手这类恶性问题留一句避免项；
    分镜要求不堆禁止清单（会让分镜照抄、画面变窄）。风景不串入人物词。"""
    assert "禁" not in music_song_art.BOARD_SYSTEM
    board = {
        "summary": "和室描光斑",
        "subject": "篠澤広跪坐在榻榻米上，俯身用食指描四方光斑",
        "scene": "夏末午后的六叠和室",
        "camera": "微俯拍中近景",
        "style": "",
        "style_key": "papercut",
    }
    gakumas = music_song_art.build_segments(
        title="雲と幽霊", artist="ヨルシカ", album="負け犬にアンコールはいらない",
        subject="gakumas", style="preset", board=board, attach_official=True,
        member_names=["篠澤広"],
    )
    assert gakumas["subject"].count("约 6 头身") == 1 and "5.5 头身" not in gakumas["subject"]
    assert gakumas["avoid"] == music_song_art.BAN_ZH

    ext_ref = music_song_art.build_segments(
        title="14平米にスーベニア", artist="立花日菜", album="THE IDOLM@STER",
        subject="character", style="preset", board=board, ref_notes=["久川凪官方立绘"],
    )
    assert "约 6 头身" in ext_ref["subject"] and ext_ref["subject"].count("只用来认五官") == 1

    nijika = music_song_art.build_segments(
        title="光れ", artist="鹿乃", album="yuanfen",
        subject="nijika", style="preset", board=board,
    )
    assert "约 6 头身" in nijika["subject"] and "5.5 头身" not in nijika["subject"] and "大头娃娃" not in nijika["subject"]

    pair = music_song_art.build_segments(
        title="Campus mode!!", artist="Lilja Katsuragi", album="Gakuen Idolmaster",
        subject="nijika_cast", style="preset", board=board, attach_official=True,
    )
    assert pair["subject"].count("约 6 头身") == 2 and "5.5 头身" not in pair["subject"]

    scenery = music_song_art.build_segments(
        title="雲と幽霊", artist="ヨルシカ", album="負け犬にアンコールはいらない",
        subject="scenery", style="preset", board=board,
    )
    assert "头身" not in scenery["subject"] and "大头娃娃" not in scenery["subject"]
    assert scenery["avoid"] == "文字、logo、水印、任何人物、人影、剪影"


def test_cross_work_character_mix_roster_and_ref_attribution():
    """角色混搭（2026-11-29）：不同组合/作品的角色可混在同一画面，外貌按各自原作区分，部分角色有官方立绘时按张指明归属防串脸。"""
    trio_sel = {"kessoku": ["伊地知虹夏"], "mygo": ["高松燈"], "gakumas": ["篠澤広"]}
    who = mcc.mix_who_text(trio_sel, count="auto")
    assert "同一画面必须让这 3 位跨作品角色全部同框" in who
    assert all(name in who for name in ("伊地知虹夏", "高松燈", "篠澤広"))

    board = {
        "summary": "雨后天桥分耳机",
        "subject": "伊地知虹夏、高松燈与篠澤広在雨后天桥栏杆边并肩分听一副耳机，山田リョウ在远处走过",
        "scene": "傍晚湿润的街头天桥",
        "camera": "平视中景",
        "style": "彩铅",
    }
    picked = mcc.pick_mix_members(trio_sel, board["subject"], count="auto")
    assert [r.ja for _, r in picked] == ["伊地知虹夏", "高松燈", "篠澤広"]
    refs = mcc.mix_official_refs(picked)
    assert [name for _, name in refs] == ["伊地知虹夏", "高松燈", "篠澤広"]

    segs = music_song_art.build_segments(
        subject="mix", style="auto", board=board, attach_official=True,
        cast_selection=trio_sel, mix_members=picked, official_names=["篠澤広"],
    )
    assert "跨作品角色混搭同框" in segs["subject"]
    assert "《ぼっち・ざ・ろっく！》的伊地知虹夏" in segs["subject"]
    assert "《BanG Dream! It's MyGO!!!!!》的高松燈" in segs["subject"]
    assert "《学園アイドルマスター》的篠澤広" in segs["subject"]
    assert "第 1 张对应篠澤広" in segs["subject"]
    assert "约 6 头身" in segs["subject"]
    assert "山田リョウ" not in " ".join(segs.values())

    # 两整团混搭：few 必从两团各挑 1 人，all 上限 5 人防拥挤变形；分镜漏写第二团时自动补齐跨团搭档
    two_bands = {"kessoku": None, "mygo": None}
    duo = mcc.pick_mix_members(two_bands, "伊地知虹夏、喜多郁代与千早愛音在练习室", count="few")
    assert [r.ja for _, r in duo] == ["伊地知虹夏", "千早愛音"]
    supplemented = mcc.pick_mix_members(two_bands, "伊地知虹夏独自敲鼓", seed_text="s1", count="auto")
    assert len({w.ja for w, _ in supplemented}) == 2
    capped_all = mcc.pick_mix_members(two_bands, "、".join(
        r.ja for k in ("kessoku", "mygo") for r in mcc.CAST_CATALOG[k].members
    ), count="all")
    assert len(capped_all) == 5 and len({w.ja for w, _ in capped_all}) == 2

    # 单团锚定 + 混搭：保留锚定角色并自动拉入其他作品角色；全库自由混搭连抽各槽位推荐顺序错开
    anchor_mix = mcc.pick_mix_members({"kessoku": ["伊地知虹夏"]}, "街头偶遇", seed_text="s2", count="few")
    assert len(anchor_mix) == 2 and anchor_mix[0][1].ja == "伊地知虹夏" and anchor_mix[1][0].ja != "ぼっち・ざ・ろっく！"
    slot0 = mcc.mix_who_text({}, count="auto", seed_text="song:mix-auto:0", batch_slot=0)
    slot1 = mcc.mix_who_text({}, count="auto", seed_text="song:mix-auto:1", batch_slot=1)
    assert slot0 != slot1 and "连抽第 1 张" in slot0 and "连抽第 2 张" in slot1


@pytest.mark.asyncio(loop_scope="session")
async def test_mix_settings_preserve_cast_and_end_to_end_draw_and_resume(pool, clean, settings, monkeypatch):
    secret = f"sk-image-{SECRET_MARK}"
    png = _image("PNG", (30, 90, 140))
    gw = _Gateway(secret, png)
    gw.set_png(png)
    gw.mode = "plain"
    story = _DirectStory(gw)
    seen_urls: list[str] = []

    async def fetch(url):
        seen_urls.append(url)
        return png

    monkeypatch.setattr(atelier, "fetch_web_image", fetch)
    with TestClient(_boot_direct(monkeypatch, settings, story), client=("127.0.0.1", 5000)) as tc:
        h = _save_gateway(tc, settings, secret)
        url = "/api/music/song-art"
        sel = {"kessoku": ["伊地知虹夏"], "gakumas": ["篠澤広"], "vwp": ["花譜"]}
        first = tc.post(url + "/settings", headers=h, json={"cast": sel, "count": "auto"}).json()
        assert first["subject"] == "cast" and first["cast"] == sel

        # 切到角色混搭保留已勾选的跨作品名单；不选名单直接设 mix 也合法
        switched = tc.post(url + "/settings", headers=h, json={"subject": "mix"}).json()
        assert switched["subject"] == "mix" and switched["cast"] == sel

        out = tc.post(url, headers=h, json={"song_id": "mix-song", "title": "跨界合奏"}).json()
        assert out["variant"] == "mix-auto"
        done = _poll_until_done(tc, "mix-song", "mix-auto", h)
        assert done["mode"] == "art"
        expected_urls = [
            mcc.OFFICIAL_ART[("学園アイドルマスター", "篠澤広")],
            mcc.OFFICIAL_ART[("KAMITSUBAKI STUDIO", "花譜")],
        ]
        assert seen_urls == expected_urls
        raw_req = story.edits[-1]["raw"].decode("utf8", errors="ignore")
        assert "第 1 张对应篠澤広、第 2 张对应花譜" in raw_req
        assert "《ぼっち・ざ・ろっく！》的伊地知虹夏" in raw_req

        imgs = tc.get(f"{url}/mix-song/images", headers=h).json()["images"]
        assert imgs[0]["variant"] == "mix-auto" and imgs[0]["label"].startswith("角色混搭 ·")

        # 空选全库混搭 + 重启恢复保留 cast_plan
        free = tc.post(url + "/settings", headers=h, json={"subject": "mix", "cast": {}, "count": "few"}).json()
        assert free["subject"] == "mix" and free["cast"] == {} and free["count"] == "few"
        resumed_calls = []

        async def capture_resume(_state, *, song_id, variant, prefs, _sb_hold, **_):
            resumed_calls.append((song_id, variant, prefs["subject"], prefs["cast"], prefs["count"]))
            music_song_art._add_storyboarding(song_id, variant, -_sb_hold)

        monkeypatch.setattr(music_song_art, "_prepare_and_enqueue", capture_resume)
        tc.post(url + "/settings", headers=h, json={"subject": "mix", "cast": sel, "count": "all"})
        queued = tc.post(url, headers=h, json={"song_id": "mix-resume", "title": "重启续画"}).json()
        assert queued["variant"] == "mix-auto"
        tc.post(url + "/settings", headers=h, json={"subject": "song"})
        resumed_calls.clear()
        assert tc.portal.call(music_song_art.resume_pending, server.state) == 1
        for _ in range(40):
            if resumed_calls:
                break
            time.sleep(0.025)
        assert resumed_calls == [("mix-resume", "mix-auto", "mix", sel, "all")]


@pytest.mark.asyncio(loop_scope="session")
async def test_saved_lineups_atomic_cross_client_updates(pool, clean, settings, monkeypatch):
    import asyncio
    from hakoniwa import music_art_collections as combos

    a = [{"team": "kessoku", "name": "山田リョウ"}, {"team": "mygo", "name": "高松燈"}]
    b = [{"team": "kessoku", "name": "後藤ひとり"}, {"team": "mygo", "name": "高松燈"},
         {"team": "vwp", "name": "花譜"}]
    async def add(roles):
        async with pool.acquire() as conn:
            return await combos.change_lineups(conn, "add", roles, "test-device")
    await asyncio.gather(add(a), add(b))
    async with pool.acquire() as conn:
        assert {combos.lineup_key(x) for x in await combos.read_lineups(conn)} == {combos.lineup_key(a), combos.lineup_key(b)}
        non_owner = await create_key(conn, "lineup-external-test", ["read", "write"])
    secret = f"sk-image-{SECRET_MARK}"
    png = _image("PNG", (30, 100, 130))
    gw = _Gateway(secret, png)
    with TestClient(_boot_direct(monkeypatch, settings, _DirectStory(gw)), client=("127.0.0.1", 5000)) as tc:
        h = _save_gateway(tc, settings, secret)
        path = "/api/music/song-art/lineups"
        assert tc.get(path, headers={"Authorization": f"Bearer {non_owner}"}).status_code == 403
        assert len(tc.get(path, headers=h).json()["lineups"]) == 2
        assert tc.get(path + "?history=1", headers=h).json()["history"] == []
        bad = tc.post(path, headers=h, json={"operation":"add", "roles":[a[0], {"team":"mygo", "name":"山田リョウ"}]})
        assert bad.status_code == 400
        assert tc.post(path, headers=h, json={"operation":"remove", "roles": a[::-1]}).json()["lineups"] == [b]
        assert tc.get(path, headers=h).json()["lineups"] == [b]


@pytest.mark.asyncio(loop_scope="session")
async def test_manual_draw_intent_survives_changed_prefs_and_restart(pool, clean, settings, monkeypatch):
    secret = f"sk-image-{SECRET_MARK}"
    png = _image("PNG", (30, 100, 130))
    gw = _Gateway(secret, png)
    gw.set_png(png)
    calls = []

    async def capture(_st, *, song_id, variant, prefs, client_token, count, _sb_hold, **_):
        calls.append((song_id, variant, prefs["cast"], prefs["count"], prefs["style_pool"], prefs["moment"], count, client_token))
        music_song_art._add_storyboarding(song_id, variant, -_sb_hold)

    monkeypatch.setattr(music_song_art, "_prepare_and_enqueue", capture)
    with TestClient(_boot_direct(monkeypatch, settings, _DirectStory(gw)), client=("127.0.0.1", 5000)) as tc:
        h = _save_gateway(tc, settings, secret)
        url = "/api/music/song-art"
        other = {"subject": "character", "style": "preset", "style_fixed": "movie", "style_pool": ["movie"]}
        assert tc.post(url + "/settings", headers=h, json=other).status_code == 200
        cast = {"kessoku": ["山田リョウ"], "mygo": ["高松燈"]}
        intent = {"subject": "mix", "cast": cast, "cast_count": "all", "style": "limited",
                  "style_fixed": "film", "style_pool": ["film", "cel90s"], "moment": False}
        body = {"song_id": "click-snapshot", "title": "合成歌曲", "count": 1, "client_token": "opt-snapshot",
                "intent": intent}
        bad = tc.post(url + "/batch", headers=h, json=body | {"intent": intent | {"cast": {"mygo": ["山田リョウ"]}}})
        assert bad.status_code == 400
        data = tc.post(url + "/batch", headers=h, json=body).json()
        assert data["started"] == data["total"] == 1 and data["variants"] == ["mix-limited"]
        for _ in range(50):
            if calls:
                break
            time.sleep(.02)
        expected = ("click-snapshot", "mix-limited", cast, "all", ["film", "cel90s"], False, 1, "opt-snapshot")
        assert calls == [expected]
        calls.clear()
        assert tc.portal.call(music_song_art.resume_pending, server.state) == 1
        for _ in range(50):
            if calls:
                break
            time.sleep(.02)
        assert calls == [expected]
        assert tc.get(url + "/settings", headers=h).json()["style_fixed"] == "movie"


@pytest.mark.asyncio(loop_scope="session")
async def test_idea_cast_uses_only_this_draw_and_stays_with_finished_version(pool, clean, settings, monkeypatch):
    secret = f"sk-image-{SECRET_MARK}"
    png = _image("PNG", (50, 100, 160))
    gw = _Gateway(secret, png)
    gw.set_png(png)
    gw.mode = "plain"
    story = _DirectStory(gw)
    async def fetch(_url):
        return png
    monkeypatch.setattr(atelier, "fetch_web_image", fetch)
    with TestClient(_boot_direct(monkeypatch, settings, story), client=("127.0.0.1", 5000)) as tc:
        h = _save_gateway(tc, settings, secret)
        url = "/api/music/song-art"
        original = tc.get(url + "/settings", headers=h).json()
        cast = {"kessoku": ["山田リョウ"], "mygo": ["高松燈"]}
        body = {"song_id": "idea-cast", "title": "隔离样曲", "idea_cast": cast, "styles": ["film"],
                "count": 1, "client_token": "opt-blind-idea-proof", "note": "在另一座城重听这首歌"}
        for invalid in ({"count": 2}, {"idea_cast": {"kessoku": None}}, {"idea_cast": {"mygo": ["山田リョウ"]}}):
            assert tc.post(url + "/batch", headers=h, json=body | invalid).status_code == 400
        out = tc.post(url + "/batch", headers=h, json=body).json()
        assert out["total"] == 1 and out["variants"] == ["mix-preset"]
        assert _poll_until_done(tc, "idea-cast", "mix-preset", h)["mode"] == "art"
        imgs = tc.get(url + "/idea-cast/images", headers=h).json()["images"]
        assert len(imgs) == 1 and imgs[0]["idea_cast"] == cast and imgs[0]["style_key"] == "film"
        evidence = tc.get(url + "/lineups?history=1", headers=h).json()["history"]
        assert evidence == [{"image_id": imgs[0]["image_id"], "idea_cast": cast, "starred": False}]
        after = tc.get(url + "/settings", headers=h).json()
        assert {k: after[k] for k in ["cast","subject","count","style"]} == {k: original[k] for k in ["cast","subject","count","style"]}
        assert "高松燈" in story.edits[-1]["raw"].decode("utf8", errors="ignore")
        solo = tc.post(url + "/batch", headers=h, json=body | {
            "song_id": "idea-solo", "client_token": "opt-idea-solo", "idea_cast": {"kessoku": ["伊地知虹夏"]},
        }).json()
        assert solo["variants"] == ["kessoku-preset"], "新玩法对所有人只用通用选角，不进入旧专属通道"
        assert _poll_until_done(tc, "idea-solo", "kessoku-preset", h)["mode"] == "art"

        calls = []
        async def fake_prepare(_state, *, song_id, variant, prefs, client_token, _sb_hold, **_):
            calls.append((prefs["idea_cast"], client_token))
            music_song_art._add_storyboarding(song_id, variant, -_sb_hold)

        monkeypatch.setattr(music_song_art, "_prepare_and_enqueue", fake_prepare)
        tc.post(url + "/batch", headers=h, json=body | {
            "song_id": "idea-restart", "client_token": "opt-blind-idea-restart",
        })
        for _ in range(40):
            if calls:
                break
            time.sleep(0.025)
        calls.clear()
        assert tc.portal.call(music_song_art.resume_pending, server.state) == 1
        for _ in range(40):
            if calls:
                break
            time.sleep(0.025)
        assert calls == [(cast, "opt-blind-idea-restart")]



@pytest.mark.asyncio
async def test_song_art_20261129_four_empirical_taste_improvements():
    """回归（2026-11-29 用户基于 102 张真实打分拍板的 4 项曲绘改进）：
    1) 恢复 20 款精选画风的大师锚点与纸面/笔触肌理（>=70 字，不锁深色底纸），零好评的 riso / cyanotype 移出默认池；
    2) rating=3（普通=不喜欢）记负向亲和度，且多版本同作品按各版本自身的 params/segments 识别真实画风；
    3) 参考图与头身比提示词互补去重（不再在同一段 subject 里重复两遍「5.5～6.5 头身」）；
    4) 分镜提示词写入反假奇观、反说明书式全身站桩、3人以上中景/七分身群像与光影暗部重量准则。"""
    assert len(music_song_art.STYLE_CATALOG) == 13
    assert music_song_art.DEFAULT_FAVORITE_STYLES == ("film", "bonnard", "pencil", "cel90s")
    for k, (_label, desc) in music_song_art.STYLE_CATALOG.items():
        assert len(desc) >= 70, f"{k} 画风描述过短，丢失媒材与笔触肌理"
        assert "深烟灰蓝" not in desc and "深炭蓝" not in desc, f"{k} 不应重新锁死深色底纸"
        assert music_song_art.infer_style_key_from_text(desc) == k

    # 兼容识别 11-28 极短版存量提示词
    assert music_song_art.infer_style_key_from_text("纳比派干色粉斑驳点簇，毛茸松散。") == "bonnard"
    assert music_song_art.infer_style_key_from_text("新海誠式剧场版背景美术与干净动画线稿人物。") == "movie"

    # rating=3（普通）扣分，且从 version.params 精确读取每张版本的 style_key（不被 work 最新 board 覆盖）
    sealer = Sealer(base64.b64encode(b"k" * 32).decode())
    latest_board = sealer.seal(json.dumps({"style_key": "film"}))

    class _FakeConn:
        async def fetch(self, _sql, *_args):
            return [
                {
                    "image_id": 1, "starred_at": None, "archived_at": None, "rating": 5,
                    "params": {"style_key": "bonnard"}, "segments": "",
                    "variant": "character-auto", "board": latest_board, "cover_image_id": None,
                },
                {
                    "image_id": 2, "starred_at": None, "archived_at": None, "rating": 3,
                    "params": json.dumps({"style_key": "movie"}), "segments": "",
                    "variant": "character-auto", "board": latest_board, "cover_image_id": None,
                },
                {
                    "image_id": 3, "starred_at": None, "archived_at": None, "rating": 3,
                    "params": {}, "segments": sealer.seal(json.dumps({"style": "Risograph 孔版丝网印刷"})),
                    "variant": "character-auto", "board": latest_board, "cover_image_id": None,
                },
            ]

    scores = await music_song_art.style_affinity(_FakeConn(), sealer)
    assert scores["bonnard"] == 4
    assert scores["movie"] == -2
    assert scores["riso"] == -2
    assert scores.get("film", 0) == 0

    # 头身比在 attach_official / ref_notes 下只出现 1 次，不重复啰嗦
    board = {"summary": "窗边", "subject": "葛城リーリヤ在窗边翻谱", "scene": "午后练习室", "camera": "平视中近景", "style": "", "style_key": "bonnard"}
    segs = music_song_art.build_segments(
        title="白線", artist="葛城リーリヤ", album="学マス",
        subject="gakumas", style="preset", board=board, attach_official=True, member_names=["葛城リーリヤ"],
    )
    assert segs["subject"].count("约 6 头身") == 1


def test_song_art_20261129_expanded_girl_cast_rosters():
    """回归（2026-11-29 用户钦定扩充少女选角墙与排除清单）：
    1) 选角墙包含点兔、别当哥哥了、BA（放课后甜点部/游戏开发部/圣三一/阿拜多斯与什亭之匣）、绝区零（千夏与席德）、
       学生会也有洞4人、超辉夜姬（常服JK三人组+常服辉夜）、小司（柊つかさ/由崎司）、栗山未来、黄金拼图、街角魔族、天使降临、
       悠哉日常大王（一条蛍/越谷小鞠）、幸运星、败北女角、莉可丽丝、吹响与青鸟、明日小路、摇曳露营、芙莉莲、少女终末旅行、
       魔女之旅、Summer Pockets、赛马娘及歌姬与V（鹿乃/湊あくあ/星街すいせい/初音ミク）、椎名真昼；
    2) 选角墙明确排除：孤独摇滚大人组（廣井きくり/伊地知星歌/PAさん）、高木さん、月見ヤチヨ、重音テト、宮内れんげ、東雲なの；
    3) 全部新角色均具备有效外貌描述与 OFFICIAL_ART 官方参考立绘，且别名解析无冲突。"""
    wall_members = {r.ja for w in mcc.CAST_CATALOG.values() for r in w.members}
    for banned in ("廣井きくり", "伊地知星歌", "PAさん", "高木さん", "月見ヤチヨ", "重音テト", "宮内れんげ", "東雲なの"):
        assert banned not in wall_members, f"用户明确不要的 {banned} 不应出现在选角墙"

    required_groups = {
        "vsinger": ("鹿乃", "湊あくあ", "星街すいせい", "初音ミク", "名取さな"),
        "imas_cg": (
            "依田芳乃", "久川凪", "久川颯", "藤原肇",
            "橘ありす", "櫻井桃華", "双葉杏", "輿水幸子", "神崎蘭子", "鷺沢文香",
            "諸星きらり", "二宮飛鳥", "白坂小梅", "星輝子",
        ),
        "imas_ml": ("周防桃子", "箱崎星梨花", "望月杏奈", "七尾百合子", "中谷育", "北沢志保"),
        "imas_sc": (
            "杜野凛世", "福丸小糸", "浅倉透", "樋口円香", "市川雛菜",
            "小宮果穂", "大崎甜花", "大崎甘奈", "西城樹里", "桑山千雪",
        ),
        "ba_sweets": ("柚鳥ナツ", "杏山カズサ", "伊原木ヨシミ", "栗村アイリ"),
        "ba_gamedev": ("天童アリス", "才羽モモイ", "才羽ミドリ", "花岡ユズ"),
        "ba_trinity": ("白洲アズサ", "聖園ミカ", "伊落マリー", "下江コハル", "阿慈谷ヒフミ"),
        "ba_kivotos": ("小鳥遊ホシノ", "砂狼シロコ", "アロナ", "プラナ", "春原ココナ", "丹花イブキ"),
        "zzz_aod": ("千夏", "席德"),
        "wuthering": ("达妮娅", "西格莉卡"),
        "gochiusa": ("香風智乃", "保登心愛", "天々座理世", "宇治松千夜", "桐間紗路"),
        "onimai": ("緒山まひろ", "緒山みはり", "穂月もみじ"),
        "kinmoza": ("九条カレン", "アリス・カータレット", "大宮忍"),
        "machikado": ("吉田優子", "千代田桃"),
        "wataten": ("白咲花", "星野ひなた", "姫坂乃愛"),
        "nonnon": ("一条蛍", "越谷小鞠"),
        "luckystar": ("泉こなた", "柊かがみ", "柊つかさ"),
        "seitokai_ana": ("陸奥こまろ", "照井有栖", "古都吹寿子", "尾鳥たん"),
        "chokaguya": ("かぐや", "酒寄彩葉", "綾紬芦花", "諌山真実"),
        "makeine": ("八奈見杏菜", "小鞠知花", "焼塩檸檬"),
        "lycoris": ("錦木千束", "井ノ上たきな"),
        "eupho": ("黄前久美子", "高坂麗奈", "鎧塚みぞれ", "傘木希美"),
        "kyokai": ("栗山未来",),
        "tonikawa": ("由崎司",),
        "otonari": ("椎名真昼",),
        "akebi": ("明日小路",),
        "yurucamp": ("志摩リン", "各務原なでしこ"),
        "frieren": ("フリーレン", "フェルン"),
        "shuumatsu": ("チト", "ユーリ"),
        "majotabi": ("イレイナ",),
        "sumpoke": ("鳴瀬しろは", "空門蒼", "久島鴎"),
        "umamusume": ("ライスシャワー", "マヤノトップガン", "サトノダイヤモンド", "キタサンブラック"),
    }
    # 官网确认无干净单人校服立绘、刻意留空走纯文字人设的例外角色（严禁用二传描图或婚纱图凑数）
    allowed_no_art = {
        ("らき☆すた", "柊かがみ"),
        ("らき☆すた", "柊つかさ"),
        # Bangumi 唯一立绘带巨大红字「ざ〜こ♥」易污染出图，刻意留空走纯文字人设
        ("バーチャルシンガー", "名取さな"),
    }
    for key, expected_names in required_groups.items():
        work = mcc.CAST_CATALOG[key]
        assert tuple(r.ja for r in work.members) == expected_names
        for role in work.members:
            assert len(role.look) >= 15
            if (work.ja, role.ja) not in allowed_no_art:
                assert mcc.OFFICIAL_ART.get((work.ja, role.ja), "").startswith("https://"), f"{key}:{role.ja} 缺少官方参考图"
            assert mcc.resolve_cast_name(role.ja) == (key, role.ja)

    # 选角墙角色除明确记录的无官图例外外均覆盖 OFFICIAL_ART 官方参考图，4～5 人同框不截断第 4/5 人
    for key, work in mcc.CAST_CATALOG.items():
        for role in work.members:
            if (work.ja, role.ja) in allowed_no_art:
                continue
            url = mcc.OFFICIAL_ART.get((work.ja, role.ja), "")
            assert url.startswith("https://"), f"{key}:{role.ja} 缺少 OFFICIAL_ART 官方立绘"
    assert all("cho-kaguyahime.com" in u for u in mcc.band_official_urls(mcc.CAST_CATALOG["chokaguya"], mcc.CAST_CATALOG["chokaguya"].members))
    assert len(mcc.band_official_refs(mcc.CAST_CATALOG["chokaguya"], mcc.CAST_CATALOG["chokaguya"].members)) == 4
    assert len(mcc.band_official_refs(mcc.CAST_CATALOG["seitokai_ana"], mcc.CAST_CATALOG["seitokai_ana"].members)) == 4
    assert len(mcc.band_official_refs(mcc.CAST_CATALOG["mygo"], mcc.CAST_CATALOG["mygo"].members)) == 5

    # 关键中文昵称与小分队均可准确解析
    assert mcc.resolve_cast_name("小夏") == ("ba_sweets", "柚鳥ナツ")
    assert mcc.resolve_cast_name("真寻") == ("onimai", "緒山まひろ")
    assert mcc.resolve_cast_name("智乃") == ("gochiusa", "香風智乃")
    assert mcc.resolve_cast_name("小司") == ("tonikawa", "由崎司")
    assert mcc.resolve_cast_name("柊司") == ("luckystar", "柊つかさ")
    assert mcc.resolve_cast_name("栗山未来") == ("kyokai", "栗山未来")
    assert mcc.resolve_cast_name("席德") == ("zzz_aod", "席德")
    assert dict(mcc.CAST_CATALOG["chokaguya"].subunits)["常服JK三人组"] == ("酒寄彩葉", "綾紬芦花", "諌山真実")
    assert dict(mcc.CAST_CATALOG["zzz_aod"].subunits)["妄想天使"] == ("千夏",)


def test_song_art_20261129_taste_survey_calibration_and_40_60_auto_split():
    """回归（2026-11-29 口味调查表 + 20 张实测样图定稿）：
    1) 主力画风池为 19 款：捞回 editorial，淘汰 aquatint 与 papercut 进历史兼容表；旧默认池自动升级；
    2) 按歌挑 auto_style_slot_choices 让主力 2 款（film / bonnard）稳定占约 40%，其余 17 款随机均匀参与（约 60%）；
    3) 生图段保留 6 头身匀称比例锚点（中景/背影等构图偏好 2026-12-05 已移出构思，见趋同实验）。"""
    for active_key in ("oil", "signac", "shinhanga", "xilmo", "impasto", "pissarro"):
        assert active_key in music_song_art.STYLE_CATALOG
    for demoted in ("aquatint", "papercut", "nihonga", "movie", "editorial", "mineral", "genga", "fechin", "croquis"):
        assert demoted not in music_song_art.STYLE_CATALOG
        assert demoted in music_song_art.LEGACY_STYLE_CATALOG
        assert music_song_art.is_draw_variant(f"song-preset.{demoted}")

    assert music_song_art.clean_pool(list(music_song_art._PREV_11_DEFAULT_POOL_SET)) == music_song_art.DEFAULT_POOL
    assert music_song_art.clean_pool(list(music_song_art._PREV_19_DEFAULT_POOL_SET)) == music_song_art.DEFAULT_POOL
    assert music_song_art.clean_pool(list(music_song_art._PREV_20_DEFAULT_POOL_SET)) == music_song_art.DEFAULT_POOL
    assert music_song_art.AUTO_PRIMARY_STYLES == ("film", "bonnard")
    assert len(music_song_art.AUTO_SECONDARY_STYLES) == 11

    # 批量 6 连抽：主力 2～3 槽（围绕 40%），其余槽从 9 款里随机抽取 3 款候选
    batch6 = music_song_art.auto_style_slot_choices(6, seed_text="song-demo:1")
    assert len(batch6) == 6
    primary_cnt = sum(1 for c in batch6 if c == ("film", "bonnard"))
    assert primary_cnt in (2, 3)

    # 跨多次抽取统计：主力比例稳定落在 40% 附近，且全部 9 款其他画风都能被随机覆盖
    primary_hits = 0
    total_slots = 0
    seen_secondary: set[str] = set()
    recent: list[str] = []
    for i in range(60):
        chosen = music_song_art.auto_style_slot_choices(5, recent_style_keys=recent, seed_text=f"s:{i}")
        for grp in chosen:
            total_slots += 1
            if grp == ("film", "bonnard"):
                primary_hits += 1
                recent.insert(0, "film" if i % 2 == 0 else "bonnard")
            else:
                seen_secondary.update(grp)
                recent.insert(0, grp[0])
        recent = recent[:12]
    ratio = primary_hits / total_slots
    assert 0.35 <= ratio <= 0.45, f"主力占比偏离 40%: {ratio:.2f}"
    assert seen_secondary == set(music_song_art.AUTO_SECONDARY_STYLES)

    # look_text 在传入 auto_choices 时仅展示该槽位候选
    slot_look = music_song_art.look_text("auto", auto_choices=("film", "bonnard"))
    assert "- film：胶片水彩" in slot_look and "- bonnard：色粉斑驳点彩" in slot_look
    assert "- aquatint：" not in slot_look and "- papercut：" not in slot_look

    # 分镜与人体比例底线（去掉 SD 式负面词堆砌与 5.5 大头触发词，保留精致小脸与 6～6.5 头身锚点）
    assert "禁" not in music_song_art.BOARD_SYSTEM
    assert "约 6 头身" in music_song_art.ANIME_PROPORTION_ZH and "5.5" not in music_song_art.ANIME_PROPORTION_ZH
    assert "约 6 头身" in music_song_art.SLENDER_ZH and "5.5" not in music_song_art.SLENDER_ZH
    assert "balanced 6-head" not in music_song_art.ANIME_PROPORTION_ZH
    assert music_song_art.BAN_CHAR_ZH == ""


@pytest.mark.asyncio
async def test_song_art_20261207_taste_v3_calibration():
    """回归（2026-12-07 30 张网页盲评定稿，年轮 ref / ref）：
    1) 11 款实测高分画风池（含柔润古典油彩 oil），历史 19 款默认池自动升级、自定义池保留不动；
    2) 分镜提示词包含清澈可爱底线、活互动、面料分散与随穿搭的轻偏好（少用牛津鞋/普通细带凉鞋）；
    3) recent_boards 零新表提取画风与面料/亲密线索，同时不回喂 scene/camera 原句；
    4) 参考图引导显式去除商业油腻高光。"""
    assert music_song_art.clean_pool(["film", "oil"]) == ("film", "oil")
    assert music_song_art.infer_style_key_from_text(music_song_art.STYLE_CATALOG["oil"][1]) == "oil"
    assert "中近景" in music_song_art.STYLE_CATALOG["pastel"][1]
    assert "商业油腻高光" in music_song_art.REF_USE_ZH
    from hakoniwa.music_art_presets import build_preset_prompt

    # 2026-12-13：这些搭配仍能手选，不在每次自动分镜中反复列举。
    for key, label in (("mary_jane", "玛丽珍"), ("plush_slippers", "毛绒拖鞋")):
        assert label not in music_song_art.BOARD_SYSTEM
        assert label in build_preset_prompt({"shoes": key})
    assert "牛津鞋" in music_song_art.BOARD_SYSTEM and "空气距离" in music_song_art.BOARD_SYSTEM
    assert "全身或坐姿中全景" in music_song_art.BOARD_SYSTEM and "鞋袜自然入画时" in music_song_art.BOARD_SYSTEM
    assert "不堆衣料细节" not in music_song_art.BOARD_SYSTEM
    # 单张按歌挑刚画过 bonnard 时不再连续把 bonnard 排进下一张候选
    single_next = music_song_art.auto_style_slot_choices(1, recent_style_keys=("bonnard", "oil", "pencil", "cel90s"), seed_text="no-repeat-primary")
    assert single_next == [("film",)]

    sealer = Sealer(base64.b64encode(b"v" * 32).decode())
    board = {
        "summary": "温室微雨浇花",
        "subject": "少女穿软针织开衫配轻古典蕾丝小洋装、白花边短袜与玛丽珍鞋，双手提铜水壶浇花",
        "scene": "玻璃温室左侧窗台，右半幅留出雨雾",
        "camera": "中全景平视，柔和散射光",
        "style_key": "oil",
        "style": "",
    }

    class _Conn:
        async def fetch(self, *a):
            return [{"title": "愛属性", "board": sealer.seal(json.dumps(board, ensure_ascii=False))}]

    recent = await music_song_art.recent_boards(_Conn(), sealer)
    assert len(recent) == 1
    assert "《愛属性》温室微雨浇花" in recent[0]
    assert "画风：柔润古典油彩" in recent[0]
    assert "毛线针织" in recent[0]
    # 2026-12-08 用户决定：不向历史避重里塞鞋袜标签，避免分镜为了避重强换怪鞋袜
    assert "玛丽珍" not in recent[0] and "花边短袜" not in recent[0]
    assert "左侧窗台" not in recent[0] and "中全景平视" not in recent[0]







@pytest.mark.asyncio(loop_scope="session")
async def test_restart_reconciles_dispatched_failed_job_without_new_storyboard(pool, clean, settings, monkeypatch):
    msa = music_song_art
    sealer = Sealer(settings.seal_key.get_secret_value())
    st = SimpleNamespace(pool=pool, sealer=sealer)
    builds = []

    async def draft(*args, **kwargs):
        builds.append(kwargs["song_id"])

    async def config(*args, **kwargs):
        return SimpleNamespace(ready=True)

    monkeypatch.setattr(msa, "_prepare_and_enqueue", draft)
    monkeypatch.setattr(msa, "load_config", config)
    monkeypatch.setattr(atelier, "kick", lambda state: None)
    async with pool.acquire() as conn:
        prefs = await msa.read_prefs(conn)
        for sid, state in [("swept-after-send", "failed"), ("queued-after-send", "queued")]:
            work, version = await atelier.enqueue_work_version(
                conn, sealer, title=sid, author=msa.SONG_ART, segments={"subject": "雪地小站"},
                params={"style_key": "film"}, refs=[], actor="owner", purpose=msa.IMAGE_PURPOSE,
            )
            await conn.execute(
                """INSERT INTO music_song_art(song_id,variant,title,status,atelier_work_id,created_at)
                   VALUES($1,'song-auto',$1,'pending',$2,now()-interval '1 minute')""", sid, work,
            )
            await conn.execute(
                """UPDATE atelier_jobs SET state=$2,request_started_at=clock_timestamp(),
                     error='请求发出后未收到结果' WHERE version_id=$1""", version, state,
            )

    async def auto_prefs(*args, **kwargs):
        return dict(prefs, subject="song", style="auto", moment=False, auto_all=True)

    monkeypatch.setattr(msa, "read_prefs", auto_prefs)
    await atelier.startup(st)
    assert await msa.resume_pending(st) == 0
    assert builds == []
    async with pool.acquire() as conn:
        art = await conn.fetch("SELECT song_id, status, error FROM music_song_art ORDER BY song_id")
        jobs = await conn.fetch("SELECT state, request_started_at FROM atelier_jobs")
    assert len(art) == len(jobs) == 2
    assert all(r["status"] == "failed" and r["error"] for r in art)
    assert all(r["state"] == "failed" and r["request_started_at"] for r in jobs)
    result = await msa.consider(
        st, song_id="swept-after-send", title="雪地小站", album="", album_id="", artist="", auto="all",
    )
    assert result["ok"] is False and "未收到" in result["error"]
    assert builds == []


@pytest.mark.asyncio(loop_scope="session")
async def test_auto_style_balance_reads_each_finished_image_in_a_batch(pool, clean, settings, monkeypatch):
    msa = music_song_art
    sealer = Sealer(settings.seal_key.get_secret_value())
    st = SimpleNamespace(pool=pool, sealer=sealer)
    raw = _image("PNG", (20, 120, 200))
    async with pool.acquire() as conn:
        # 摘要只记第一张主力画风。同一份作品实际画了 1 张主力、3 张其他风格。
        wid, first = await atelier.enqueue_work_version(
            conn, sealer, title="一批四张", author=msa.SONG_ART, segments={"subject": "小站"},
            params={"style_key": "film"}, refs=[], actor="owner", purpose=msa.IMAGE_PURPOSE,
        )
        await conn.execute(
            "INSERT INTO music_song_art(song_id,variant,title,status,atelier_work_id,board) VALUES('art-history','song-auto','一批四张','ready',$1,$2)",
            wid, sealer.seal(json.dumps({"summary": "小站", "style_key": "film"})),
        )
        await atelier.store_image(conn, raw, role="result", version_id=first, actor="owner")
        _, other = await atelier.enqueue_work_version(
            conn, sealer, existing_work_id=wid, title="一批四张", author=msa.SONG_ART,
            segments={"subject": "雨夜"}, params={"style_key": "cel90s"}, refs=[], actor="owner", purpose=msa.IMAGE_PURPOSE,
        )
        for _ in range(3):
            await atelier.store_image(conn, raw, role="result", version_id=other, actor="owner")
        await atelier.enqueue_work_version(
            conn, sealer, existing_work_id=wid, title="一批四张", author=msa.SONG_ART,
            segments={"subject": "还没画"}, params={"style_key": "bonnard"}, refs=[], actor="owner", purpose=msa.IMAGE_PURPOSE,
        )
        prefs = dict(await msa.read_prefs(conn), subject="song", style="auto")

    choices = []

    async def storyboard(*args, **kwargs):
        choices.append(kwargs["auto_choices"])
        raise msa.BoardError("测试只取传给分镜的画风")

    monkeypatch.setattr(msa, "storyboard", storyboard)
    await msa._prepare_and_enqueue_inner(
        st, song_id="next-art", variant="song-auto", prefs=prefs, cfg=None,
        title="下一首", artist="", album="", existing_work_id=None, user_note="", actor="owner",
    )
    assert choices == [msa.AUTO_PRIMARY_STYLES]


@pytest.mark.asyncio(loop_scope="session")
async def test_on_atelier_job_finished_decouples_post_tasks_and_locate_lyric_side_uses_fast_model(pool, clean, settings, monkeypatch):
    """回归（2026-12-01 #1）：成图落盘后立刻 ready 释放画手槽，判歌词侧边与上传相册走后台异步；判侧边改走轻量 model_fast。"""
    import asyncio

    msa = music_song_art
    sealer = Sealer(settings.seal_key.get_secret_value())
    raw = _image("PNG", (24, 90, 180))
    async with pool.acquire() as conn:
        wid, vid = await atelier.enqueue_work_version(
            conn, sealer, title="异步收尾", author=msa.SONG_ART, segments={"subject": "海边"},
            params={"style_key": "film"}, refs=[], actor="owner", purpose=msa.IMAGE_PURPOSE,
        )
        await conn.execute(
            "INSERT INTO music_song_art(song_id,variant,title,status,atelier_work_id) VALUES('decouple-1','song-auto','异步收尾','pending',$1)",
            wid,
        )
        stored = await atelier.store_image(conn, raw, role="result", version_id=vid, actor="owner")

    gate = asyncio.Event()
    called: list[str] = []

    async def slow_side(st, image_id, raw=None):
        called.append("side:start")
        await gate.wait()
        called.append("side:done")
        return "right"

    async def slow_gphotos(st, raw, *, mime, title, image_id):
        called.append("gp:start")
        await gate.wait()
        called.append("gp:done")
        return None

    monkeypatch.setattr(msa, "judge_lyric_side", slow_side)
    monkeypatch.setattr(msa, "_upload_song_art_gphotos", slow_gphotos)
    st = SimpleNamespace(pool=pool, sealer=sealer, settings=settings)

    # 1) on_atelier_job_finished 不等待慢速后台任务，立刻返回并标记 ready
    await asyncio.wait_for(msa.on_atelier_job_finished(st, version_id=vid, image_id=int(stored["id"])), timeout=2.0)
    async with pool.acquire() as conn:
        row = await conn.fetchrow("SELECT status, atelier_image_id FROM music_song_art WHERE song_id='decouple-1'")
    assert tuple(row) == ("ready", int(stored["id"]))
    assert "side:done" not in called and "gp:done" not in called

    gate.set()
    await msa.wait_post_finish()
    assert "side:done" in called and "gp:done" in called

    # 2) locate_lyric_side 沿用 song_art_model()（实测比带思考链的 model_fast 快 3.4 倍）、max_tokens=256、purpose="music.song_art.side"
    seen_req: dict[str, Any] = {}
    seen_purpose: list[str] = []
    seen_timeout: list[Any] = []

    def handler(req: httpx.Request) -> httpx.Response:
        seen_req.update(json.loads(req.content))
        return httpx.Response(200, json={"choices": [{"message": {"content": "left"}}]})

    from hakoniwa.brain import llm as llm_mod
    async def fake_cfg(conn, s):
        return SimpleNamespace(
            ready=True, kind="openai", base_url="https://gw.test/v1", api_key="k",
            model_fast="slot/hakoniwa-fast", song_art_model=lambda: "gpt-6.2-sol", fallback_chain=lambda m: (),
        )
    orig_init = llm_mod.LLM.__init__
    def spy_init(self, *args, **kwargs):
        seen_purpose.append(kwargs.get("purpose", ""))
        seen_timeout.append(kwargs.get("timeout"))
        return orig_init(self, *args, **kwargs)
    monkeypatch.setattr(msa, "load_config", fake_cfg)
    monkeypatch.setattr(llm_mod.LLM, "__init__", spy_init)
    st_vision = SimpleNamespace(pool=pool, sealer=sealer, llm_transport=httpx.MockTransport(handler))
    side = await msa.locate_lyric_side(st_vision, raw)
    assert side == "left"
    assert seen_req["model"] == "gpt-6.2-sol"
    assert seen_req["max_tokens"] == 256
    assert seen_purpose == [msa.SIDE_PURPOSE]
    assert seen_timeout == [60]


@pytest.mark.asyncio(loop_scope="session")
async def test_batch_ideas_single_call_full_boards_skips_storyboard_fanout(pool, clean, settings, monkeypatch):
    """小批一步直出，四张以上并行补造型。兼容只返回旧版 idea 的分镜。"""
    msa = music_song_art
    sealer = Sealer(settings.seal_key.get_secret_value())
    llm_prompts: list[str] = []

    def handler_two(req: httpx.Request) -> httpx.Response:
        body = json.loads(req.content)
        system = body["messages"][0]["content"]
        for key in msa.forms.FREE:
            assert system.count(msa.ART_FORMS[key]) == 1
        llm_prompts.append(str(body["messages"][-1]["content"]))
        doc = {
            "song_notes": "夏日海边轻快曲",
            "characters": {},
            "ideas": [
                {"summary": f"镜头{i}", "subject": f"少女在站台{i}回头微笑", "scene": f"夏末站台{i}", "camera": "中景微俯拍", "style_key": "film", "characters": []}
                for i in (1, 2, 3)
            ],
        }
        return httpx.Response(200, json={"choices": [{"message": {"content": json.dumps(doc, ensure_ascii=False)}}]})

    async def boom_storyboard(*args, **kwargs):
        raise AssertionError("<=3 张一步直出完整分镜时不应再逐张调用 storyboard")

    monkeypatch.setattr(msa, "storyboard", boom_storyboard)
    monkeypatch.setattr(atelier, "kick", lambda state: None)

    cfg = SimpleNamespace(
        ready=True, kind="openai", base_url="https://gw.test/v1", api_key="k",
        model_fast="slot/hakoniwa-fast", song_art_model=lambda: "gpt-6.2-sol", fallback_chain=lambda m: (),
    )
    st2 = SimpleNamespace(pool=pool, sealer=sealer, llm_transport=httpx.MockTransport(handler_two))
    async with pool.acquire() as conn:
        await conn.execute(
            "INSERT INTO music_song_art(song_id,variant,title,status) VALUES('batch-2direct','song-auto','两张直出','pending')"
        )
        prefs = dict(await msa.read_prefs(conn), subject="song", style="auto")

    prefs["art_form"] = "interpret"
    await msa._prepare_distinct_batch(
        st2, song_id="batch-2direct", title="两张直出", artist="Indies", album="EP",
        targets=[{"variant": "song-auto", "prefs": prefs, "cfg": cfg, "count": 3, "existing_work_id": None}],
        user_note="", actor="owner", moment_text="", moment_bucket="", auto=False, client_token="",
    )
    assert len(llm_prompts) == 1 and "完整分镜" in llm_prompts[0]
    async with pool.acquire() as conn:
        jobs2 = await conn.fetch("SELECT id FROM atelier_jobs WHERE purpose = $1", msa.IMAGE_PURPOSE)
    assert len(jobs2) == 3

    # 新协议先给 scene。这里只返回旧版 idea，仍能并发扩写。
    fanout_ideas: list[str] = []

    def handler_three(req: httpx.Request) -> httpx.Response:
        body = json.loads(req.content)
        llm_prompts.append(str(body["messages"][-1]["content"]))
        doc = {
            "song_notes": "夏日海边轻快曲",
            "characters": {},
            "ideas": [{"idea": f"构思{i}：海边车站日落", "style_key": "film", "characters": []} for i in (1, 2, 3, 4)],
        }
        return httpx.Response(200, json={"choices": [{"message": {"content": json.dumps(doc, ensure_ascii=False)}}]})

    async def spy_storyboard(*args, idea="", style_key="film", **kwargs):
        fanout_ideas.append(idea)
        return {
            "summary": idea[:16], "subject": "少女站在站台", "scene": "日落海边站台",
            "camera": "中景", "style": "", "style_key": style_key, "refs": [],
        }

    monkeypatch.setattr(msa, "storyboard", spy_storyboard)
    st3 = SimpleNamespace(pool=pool, sealer=sealer, llm_transport=httpx.MockTransport(handler_three))
    async with pool.acquire() as conn:
        await conn.execute(
            "INSERT INTO music_song_art(song_id,variant,title,status) VALUES('batch-3fanout','song-auto','三张并行','pending')"
        )
    await msa._prepare_distinct_batch(
        st3, song_id="batch-3fanout", title="三张并行", artist="Indies", album="EP",
        targets=[{"variant": "song-auto", "prefs": prefs, "cfg": cfg, "count": 4, "existing_work_id": None}],
        user_note="", actor="owner", moment_text="", moment_bucket="", auto=False, client_token="",
    )
    assert len(llm_prompts) == 2 and '"scene":' in llm_prompts[1] and '"camera":' not in llm_prompts[1]
    assert len(fanout_ideas) == 4
    async with pool.acquire() as conn:
        jobs_all = await conn.fetch("SELECT id FROM atelier_jobs WHERE purpose = $1", msa.IMAGE_PURPOSE)
    assert len(jobs_all) == 7


@pytest.mark.asyncio(loop_scope="session")
async def test_ref_dedupe_one_per_character_with_official_failure_fallback(pool, clean, settings, monkeypatch):
    """回归（2026-12-01 #3）：单角色官方立绘拉成功时不再叠加外链双参考图；官方图拉失败时自动回退外链参考图。"""
    msa = music_song_art
    sealer = Sealer(settings.seal_key.get_secret_value())
    # 1) 单元测试 _dedupe_extra_refs：官方已覆盖的角色 + 同角色多外链均去重
    deduped = msa._dedupe_extra_refs(
        [
            {"source": "url", "url": "https://cdn.test/kano_tw.png", "character": "鹿乃", "role_note": "鹿乃立绘"},
            {"source": "url", "url": "https://cdn.test/other_1.png", "character": "花たん", "role_note": "花たん立绘1"},
            {"source": "url", "url": "https://cdn.test/other_2.png", "character": "花たん", "role_note": "花たん立绘2"},
        ],
        official_urls={"https://cdn.test/kano_bgm.png"},
        official_names=["鹿乃"],
        limit=4,
    )
    assert [r["url"] for r in deduped] == ["https://cdn.test/other_1.png"]

    # 2) 端到端：鹿乃官方图成功时总 refs=1（丢弃重复外链）；官方图失败时回退外链总 refs=1
    buf = io.BytesIO()
    Image.new("RGB", (600, 900), (80, 120, 200)).save(buf, format="PNG")
    portrait = buf.getvalue()
    official_ok = True

    kano_official = mcc.OFFICIAL_ART[("バーチャルシンガー", "鹿乃")]

    async def fake_fetch(url: str) -> bytes:
        if url == kano_official:
            if not official_ok:
                raise atelier.AtelierError("404")
            return portrait
        return portrait

    async def fake_board(*args, **kwargs):
        return {
            "summary": "鹿乃雨夜", "subject": "鹿乃在窗边唱歌", "scene": "雨夜书房", "camera": "中景",
            "style": "", "style_key": "film", "avoid": "",
            "refs": [{"source": "url", "url": "https://ext.test/kano_extra.png", "role_note": "Kano 官方视觉图"}],
        }

    monkeypatch.setattr(atelier, "fetch_web_image", fake_fetch)
    monkeypatch.setattr(msa, "storyboard", fake_board)
    monkeypatch.setattr(atelier, "kick", lambda state: None)
    st = SimpleNamespace(pool=pool, sealer=sealer)

    for idx, ok_flag in enumerate((True, False), start=1):
        official_ok = ok_flag
        sid = f"kano-dedupe-{idx}"
        async with pool.acquire() as conn:
            await conn.execute("DELETE FROM music_ref_image_cache")
            await conn.execute(
                "INSERT INTO music_song_art(song_id,variant,title,status) VALUES($1,'song-preset','光れ','pending')",
                sid,
            )
            prefs = dict(await msa.read_prefs(conn), subject="song", style="preset", style_fixed="film")
        await msa._prepare_and_enqueue_inner(
            st, song_id=sid, variant="song-preset", prefs=prefs, cfg=None,
            title="光れ", artist="鹿乃", album="yuanfen", existing_work_id=None, user_note="", actor="owner",
        )
        async with pool.acquire() as conn:
            wid = await conn.fetchval("SELECT atelier_work_id FROM music_song_art WHERE song_id=$1", sid)
            refs_raw = await conn.fetchval("SELECT refs FROM atelier_versions WHERE work_id=$1 ORDER BY id DESC LIMIT 1", wid)
            refs = json.loads(refs_raw) if isinstance(refs_raw, str) else list(refs_raw)
        assert len(refs) == 1


@pytest.mark.asyncio(loop_scope="session")
async def test_closeup_skips_proportion_movie_skips_film_and_hidden_lyrics_suppressed(pool, clean, settings):
    """回归（2026-12-01 #4/#6/#7）：纯手部特写不灌全身头身比；movie 不误触发胶片后处理；music_lyrics_hidden 同时拦截取材与工具。"""
    msa = music_song_art
    sealer = Sealer(settings.seal_key.get_secret_value())

    # 1) 纯手部/静物特写不塞全身 5.5~6.5 头身锚点；有人物时正常保留
    closeup_segs = msa.build_segments(
        title="静物曲", artist="Indies", album="EP", subject="song", style="preset",
        board={"summary": "指尖落雨", "subject": "一只握着透明伞柄的手的特写", "scene": "梅雨站台", "camera": "手部微距特写", "style": "", "style_key": "movie"},
    )
    assert "约 6 头身" not in closeup_segs["subject"]
    person_segs = msa.build_segments(
        title="人像曲", artist="Indies", album="EP", subject="song", style="preset",
        board={"summary": "站台少女", "subject": "少女靠在栏杆边抬头看云", "scene": "梅雨站台", "camera": "中景", "style": "", "style_key": "movie"},
    )
    assert "约 6 头身" in person_segs["subject"]

    # 2) movie 画风描述含「胶片」字样时绝不误触发胶片颗粒后处理
    assert msa.film_postprocess_mode(style="auto", style_key="movie", style_text=msa.LEGACY_STYLE_CATALOG["movie"][1]) == ""
    assert msa.film_postprocess_mode(style="preset", style_key="movie", variant="song-preset.movie", style_text=msa.LEGACY_STYLE_CATALOG["movie"][1]) == ""
    assert msa.film_postprocess_mode(style="auto", style_key="film", style_text=msa.STYLE_CATALOG["film"][1]) == "film"

    # 3) music_lyrics_hidden 拦截缓存错歌词（song_material 与 get_lyrics 工具均返回空）
    async with pool.acquire() as conn:
        await conn.execute(
            "INSERT INTO music_lyrics_cache(song_id, source, lines, expires_at) VALUES('hid-1', 'netease', $1::jsonb, now() + interval '1 day')",
            json.dumps([{"ms": 1000, "text": "错误的旧歌词"}]),
        )
        await conn.execute("INSERT INTO music_lyrics_hidden(song_id) VALUES('hid-1')")
        mat = await msa.song_material(conn, song_id="hid-1", title="歌", artist="人", album="辑", sealer=sealer)
    assert mat["lyrics"] == "" and mat["lyrics_hidden"] == "1"
    st = SimpleNamespace(pool=pool, sealer=sealer)
    tool_res = await msa._run_board_tool(st, "get_lyrics", {}, song_id="hid-1", title="歌", artist="人", album="辑")
    assert tool_res == {"lyrics": "", "source": "hidden"}


@pytest.mark.asyncio(loop_scope="session")
async def test_song_art_landscape_portrait_strict_isolation_and_dual_covers(pool, clean, settings):
    """回归（2026-12-01）：横屏与竖屏曲绘在单曲列表、主封面、缓存复用与画册查询全链路彻底隔离，互不串门。"""
    from hakoniwa import music_song_art_v2 as msa2

    sealer = Sealer(settings.seal_key.get_secret_value())
    async with pool.acquire() as conn:
        work_id = await conn.fetchval(
            "INSERT INTO atelier_works(title, author) VALUES($1, $2) RETURNING id",
            sealer.seal("曲绘 · 隔离测试"), music_song_art.SONG_ART,
        )
        v_land = await conn.fetchval(
            "INSERT INTO atelier_versions(work_id, segments, params, change) VALUES($1, '{}'::jsonb, $2::jsonb, 'land') RETURNING id",
            work_id, json.dumps({"size": "1536x1024", "quality": "high", "n": 1, "style_key": "film"}),
        )
        v_port = await conn.fetchval(
            "INSERT INTO atelier_versions(work_id, segments, params, change) VALUES($1, '{}'::jsonb, $2::jsonb, 'port') RETURNING id",
            work_id, json.dumps({"size": "1024x1824", "quality": "high", "n": 1, "style_key": "cel90s"}),
        )
        img_land = await conn.fetchval(
            "INSERT INTO atelier_images(version_id, role, content_type, image, width, height, model) VALUES($1, 'result', 'image/png', $2, 1536, 1024, 'gpt-image-2.6') RETURNING id",
            v_land, b"\x89PNG\r\n\x1a\nland",
        )
        img_port = await conn.fetchval(
            "INSERT INTO atelier_images(version_id, role, content_type, image, width, height, model) VALUES($1, 'result', 'image/png', $2, 941, 1672, 'gpt-image-2.6') RETURNING id",
            v_port, b"\x89PNG\r\n\x1a\nport",
        )
        await conn.execute(
            """INSERT INTO music_song_art(song_id, variant, title, artist, album, content_type, prompt, source, origin_song_id, status, error, atelier_work_id, atelier_image_id)
               VALUES('iso-1', 'song-auto', '隔离测试曲', '测试歌手', '测试专', 'image/png', '', 'generated', '', 'ready', '', $1, $2)""",
            work_id, img_port,
        )

        # 1) 双朝向独立主封面：先设横屏封面，再设竖屏封面，二者互不覆盖
        await music_song_art.set_song_cover(conn, "iso-1", img_land)
        await music_song_art.set_song_cover(conn, "iso-1", img_port)
        assert await music_song_art.get_song_cover_id(conn, "iso-1", orientation="landscape") == img_land
        assert await music_song_art.get_song_cover_id(conn, "iso-1", orientation="portrait") == img_port

        # 2) song_images 按 orientation 严格过滤
        land_imgs = await music_song_art.song_images(conn, sealer, "iso-1", orientation="landscape")
        port_imgs = await music_song_art.song_images(conn, sealer, "iso-1", orientation="portrait")
        assert [im["image_id"] for im in land_imgs] == [img_land]
        assert land_imgs[0]["orientation"] == "landscape" and land_imgs[0]["is_cover"] is True
        assert [im["image_id"] for im in port_imgs] == [img_port]
        assert port_imgs[0]["orientation"] == "portrait" and port_imgs[0]["is_cover"] is True

        # 3) _claim 即使行上最新 atelier_image_id 是竖图，请求横图也命中横图缓存而绝不返回竖图
        claim_land = await music_song_art._claim(
            conn, sealer, song_id="iso-1", variant="song-auto", title="隔离测试曲", artist="测试歌手",
            album="测试专", album_id="", album_reuse=False, redraw=False, size="1536x1024",
        )
        assert claim_land["action"] == "ready" and claim_land["atelier_image_id"] == img_land

        claim_port = await music_song_art._claim(
            conn, sealer, song_id="iso-1", variant="song-auto", title="隔离测试曲", artist="测试歌手",
            album="测试专", album_id="", album_reuse=False, redraw=False, size="1024x1824",
        )
        assert claim_port["action"] == "ready" and claim_port["atelier_image_id"] == img_port

        # 4) 画册接口按 orientation 精确分流与统计
        gal_port = await msa2.gallery_items(conn, sealer, orientation="portrait")
        gal_land = await msa2.gallery_items(conn, sealer, orientation="landscape")
        assert [it["image_id"] for it in gal_port["items"]] == [img_port]
        assert [it["image_id"] for it in gal_land["items"]] == [img_land]
        assert (gal_land["items"][0]["work_id"], gal_land["items"][0]["version_id"]) == (work_id, v_land)
        assert (gal_port["items"][0]["work_id"], gal_port["items"][0]["version_id"]) == (work_id, v_port)
        assert gal_port["facets"]["counts"]["portrait"] == 1
        assert gal_port["facets"]["counts"]["landscape"] == 1

        # 5) status_of 轮询按 orientation 严格隔离：行上最新是竖图时，横屏轮询仍回落到同作品横图，绝不返回竖图
        st_land = await music_song_art.status_of(conn, "iso-1", "song-auto", orientation="landscape")
        assert st_land["mode"] == "art" and st_land["image_id"] == img_land and st_land["orientation"] == "landscape"
        st_port = await music_song_art.status_of(conn, "iso-1", "song-auto", orientation="portrait")
        assert st_port["mode"] == "art" and st_port["image_id"] == img_port and st_port["orientation"] == "portrait"

        # 6) 只有竖图的歌 + album_reuse + pinned 竖图刷新恢复：桌面均彻底隔离
        work_p = await conn.fetchval(
            "INSERT INTO atelier_works(title, author) VALUES($1, $2) RETURNING id",
            sealer.seal("曲绘 · 仅竖图"), music_song_art.SONG_ART,
        )
        vp = await conn.fetchval(
            "INSERT INTO atelier_versions(work_id, segments, params, change) VALUES($1, '{}'::jsonb, $2::jsonb, 'p') RETURNING id",
            work_p, json.dumps({"size": "1024x1824", "quality": "high", "n": 1}),
        )
        img_only_port = await conn.fetchval(
            "INSERT INTO atelier_images(version_id, role, content_type, image, width, height, model) VALUES($1, 'result', 'image/png', $2, 941, 1672, 'gpt-image-2.6') RETURNING id",
            vp, b"\x89PNG\r\n\x1a\nonlyp",
        )
        await conn.execute(
            """INSERT INTO music_song_art(song_id, variant, album_id, title, artist, album, content_type, prompt, source, origin_song_id, status, error, atelier_work_id, atelier_image_id)
               VALUES('port-only-1', 'song-auto', 'alb-port-only', '仅竖图曲', '歌手', '同专', 'image/png', '', 'generated', '', 'ready', '', $1, $2)""",
            work_p, img_only_port,
        )
        assert (await music_song_art.status_of(conn, "port-only-1", "song-auto", orientation="landscape"))["mode"] == "none"
        assert (await music_song_art.status_of(conn, "port-only-1", "song-auto", orientation="portrait"))["image_id"] == img_only_port
        # 同专辑另一首歌开启 album_reuse 时，桌面绝不复用竖图
        claim_album_land = await music_song_art._claim(
            conn, sealer, song_id="port-only-2", variant="song-auto", title="同专新歌", artist="歌手",
            album="同专", album_id="alb-port-only", album_reuse=True, redraw=False, size="1536x1024",
        )
        assert claim_album_land["action"] != "ready"
        # pinned 存了竖图时，read_prefs(orientation='landscape') 过滤掉，portrait 正常返回
        await music_song_art.write_prefs(conn, keep=True, actor="owner", sealer=sealer)
        await music_song_art.write_pin(conn, song_id="port-only-1", variant="song-auto", url=f"/api/atelier/images/{img_only_port}/image", actor="owner")
        prefs_land = await music_song_art.read_prefs(conn, sealer, include_affinity=False, orientation="landscape")
        prefs_port = await music_song_art.read_prefs(conn, sealer, include_affinity=False, orientation="portrait")
        assert prefs_land["pinned"] is None
        assert prefs_port["pinned"] is not None and prefs_port["pinned"]["orientation"] == "portrait"


def test_portrait_canvas_direction_camera_sanitization_and_wrapped_520_error():
    """纯单测回归（2026-12-01）：手机竖屏默认原生 9:19.5，分镜提示词不含 16:10/9:16 冲突，JSON 包裹的 Cloudflare 520 HTML 报错可读。"""
    from hakoniwa import space_wallpaper

    assert "9:19.5" in music_song_art._canvas_direction("852x1846")
    assert "9:19.5" in music_song_art._canvas_direction("1024x1824")
    assert "严禁写横幅" in music_song_art._canvas_direction("852x1846")
    assert "16:10" in music_song_art._canvas_direction("1536x1024")

    segs = music_song_art.build_segments(
        title="小さな恋のうた", artist="歌手", album="专",
        subject="song", style="preset",
        board={
            "summary": "傍晚窗边",
            "subject": "少女站在窗边",
            "scene": "黄昏教室",
            "camera": "16:10 横幅中景，9:16 构图，斜拍人物三分之二侧面",
            "style_key": "film",
        },
        ref_notes=[], size="852x1846",
    )
    assert "16:10" not in segs["light"] and "横幅" not in segs["light"] and "9:16" not in segs["light"]
    assert segs["light"].startswith("竖屏构图")

    # 横屏请求时反向剥离竖屏冲突词
    segs_land = music_song_art.build_segments(
        title="小さな恋のうた", artist="歌手", album="专",
        subject="song", style="preset",
        board={
            "summary": "傍晚窗边",
            "subject": "少女站在窗边",
            "scene": "黄昏教室",
            "camera": "9:19.5 竖屏特写，逆光侧脸",
            "style_key": "film",
        },
        ref_notes=[], size="1536x1024",
    )
    assert "9:19.5" not in segs_land["light"] and "竖屏" not in segs_land["light"]
    assert segs_land["light"].startswith("横幅构图")

    # JSON 包裹的 Cloudflare 520 HTML 错误应清洗成简明可读中文
    wrapped_520 = json.dumps({"error": {"message": "<html><head></head><body>520 Origin Error</body></html>"}})
    assert space_wallpaper._gateway_error(520, wrapped_520, "") == "生图网关返回 520（网关暂时不可用）"


@pytest.mark.asyncio(loop_scope="session")
async def test_portrait_storyboard_direction_sanitization_and_flipped_failure_visibility(pool, clean, settings, monkeypatch):
    """回归（2026-12-01）：手机竖屏曲绘原生 9:19.5 上游传标准竖屏 1024x1536 兜底；连续横竖相反不能当成功入库，失败原因须对手机轮询可见。"""
    from types import SimpleNamespace
    from hakoniwa import atelier, space_wallpaper
    from hakoniwa.seal import Sealer

    # 1) 分镜 camera 混入横幅词时，竖屏 build_segments 必须剥离冲突比例词，防止误导生图模型出横图
    segs = music_song_art.build_segments(
        title="小さな恋のうた", artist="歌手", album="专",
        subject="song", style="preset",
        board={
            "summary": "傍晚窗边",
            "subject": "少女站在窗边",
            "scene": "黄昏教室",
            "camera": "16:10 横幅中景，斜拍人物三分之二侧面",
            "style_key": "film",
        },
        ref_notes=[], size="852x1846",
    )
    assert "16:10" not in segs["light"] and "横幅" not in segs["light"]
    assert segs["light"].startswith("竖屏构图")
    assert "9:19.5" in music_song_art._canvas_direction("852x1846")

    # 2) 网关 JSON 包裹的 Cloudflare 520 HTML 错误应清洗成简明可读中文
    wrapped_520 = json.dumps({"error": {"message": "<html><head></head><body>520 Origin Error</body></html>"}})
    cleaned_520 = space_wallpaper._gateway_error(520, wrapped_520, "")
    assert cleaned_520 == "生图网关返回 520（网关暂时不可用）"

    # 3) 画桌执行 image.song_art 竖屏任务时，若上游连续返回横图（1586x992）：
    #    - 上游发标准竖屏 size=1024x1536 兜底方向，同时 prompt 锁死 9:19.5
    #    - 最多只调用 2 次（首画 + 1 次带「9:19.5 手机全屏竖屏构图」强化的重试）
    #    - 必须标记为 failed（不能把横图当 done 保存入库）
    #    - recent_song_art_error 对手机竖屏轮询立即可见，且不会悄悄消失；新竖图画成后自动清空
    sealer = Sealer(settings.seal_key.get_secret_value())
    async with pool.acquire() as conn:
        await conn.execute("INSERT INTO settings(key, value, updated_by) VALUES('llm.base_url', 'https://gw.test/v1', 'owner') ON CONFLICT (key) DO UPDATE SET value=EXCLUDED.value, updated_by='owner'")
        await conn.execute("INSERT INTO settings(key, value, updated_by) VALUES('llm.api_key', $1, 'owner') ON CONFLICT (key) DO UPDATE SET value=EXCLUDED.value, updated_by='owner'", sealer.seal("sk-test-secret-key"))
        await conn.execute("INSERT INTO settings(key, value, updated_by) VALUES('llm.model_image', 'gpt-image-2.6', 'owner') ON CONFLICT (key) DO UPDATE SET value=EXCLUDED.value, updated_by='owner'")
        made = await atelier.create_work(
            conn, sealer, title="曲绘 · 竖屏防翻转测试",
            segments=segs, params={"size": "852x1846", "quality": "high", "n": 1},
            actor=music_song_art.SONG_ART,
        )
        await conn.execute(
            """INSERT INTO music_song_art(song_id, variant, album_id, title, artist, album, content_type, prompt, source, origin_song_id, status, error, atelier_work_id)
               VALUES('flip-song-1', 'song-auto', '', '防翻转曲', '歌手', '', '', '', 'generated', '', 'pending', '', $1)""",
            made["work_id"],
        )
        job = await atelier.enqueue(conn, made["version_id"], actor="owner", purpose=music_song_art.IMAGE_PURPOSE)

    def make_png(w: int, h: int) -> bytes:
        buf = io.BytesIO()
        Image.new("RGB", (w, h), (120, 140, 180)).save(buf, format="PNG")
        return buf.getvalue()

    landscape_b64 = base64.b64encode(make_png(1586, 992)).decode()
    seen_prompts: list[str] = []
    seen_sizes: list[str] = []

    def handler(req: httpx.Request) -> httpx.Response:
        body = json.loads(req.content.decode())
        seen_prompts.append(str(body.get("prompt") or ""))
        seen_sizes.append(str(body.get("size") or ""))
        return httpx.Response(200, json={"data": [{"b64_json": landscape_b64}]})

    st = SimpleNamespace(pool=pool, sealer=sealer, settings=settings, llm_transport=httpx.MockTransport(handler))
    async with pool.acquire() as conn:
        claimed = await conn.fetchrow(
            "UPDATE atelier_jobs SET state='running', started_at=clock_timestamp() WHERE id=$1 RETURNING *",
            job["id"],
        )
    await atelier.run_job(st, claimed)

    assert len(seen_prompts) == 2
    assert seen_sizes == ["1024x1536", "1024x1536"]
    assert "9:19.5" in seen_prompts[0]
    assert "严格采用 9:19.5 手机全屏竖屏构图" in seen_prompts[1]

    async with pool.acquire() as conn:
        # 首画失败时 _mark_failed 会标记 music_song_art='failed' 并自动清理空壳作品（不留无图垃圾作品）
        sa_row = await conn.fetchrow("SELECT status, error, atelier_image_id FROM music_song_art WHERE song_id='flip-song-1' AND variant='song-auto'")
        assert sa_row is not None and sa_row["status"] == "failed"
        assert sa_row["atelier_image_id"] is None
        assert "横竖相反" in sa_row["error"]
        saved_cnt = await conn.fetchval("SELECT count(*) FROM atelier_images WHERE role='result'")
        assert saved_cnt == 0
        # 手机切歌后回来查曲绘列表时，能看到明确失败原因而不是空空如也
        err_port = await music_song_art.recent_song_art_error(conn, "flip-song-1", orientation="portrait")
        err_all = await music_song_art.recent_song_art_error(conn, "flip-song-1", orientation="")
        assert "横竖相反" in err_port
        assert "横竖相反" in err_all
        # 若后续真正画出一张竖屏图，旧报错自动消退
        made_ok = await atelier.create_work(
            conn, sealer, title="曲绘 · 正常竖屏",
            segments=segs, params={"size": "852x1846", "quality": "high", "n": 1},
            actor=music_song_art.SONG_ART,
        )
        ok_img_id = await conn.fetchval(
            "INSERT INTO atelier_images(version_id, role, content_type, image, width, height, model, created_at) VALUES($1, 'result', 'image/png', $2, 852, 1846, 'gpt-image-2.6', now() + interval '2 seconds') RETURNING id",
            made_ok["version_id"], make_png(852, 1846),
        )
        await conn.execute(
            "UPDATE music_song_art SET status='ready', error='', atelier_work_id=$1, atelier_image_id=$2 WHERE song_id='flip-song-1' AND variant='song-auto'",
            made_ok["work_id"], ok_img_id,
        )
        assert await music_song_art.recent_song_art_error(conn, "flip-song-1", orientation="portrait") == ""


@pytest.mark.asyncio(loop_scope="session")
async def test_song_art_root_cure_20261201_prompt_refs_and_local_repair(pool, clean, settings, monkeypatch):
    """回归（2026-12-01 194 张实测根治畸形四板斧）：
    1) 分镜系统词保持正面引导无「禁」字，人体只留一句双手落点要求（四条细则 2026-12-05 移出构思）；
    2) 底模自熟作品（ぼっち・ざ・ろっく！）默认跳过自动挂外站立绘，MyGO/学马仕等继续挂官方立绘；
    3) POST /api/music/song-art/images/{id}/repair 对空意见 400、缺图 404，正常请求走原图 edit_image、
       不二次叠暗房滤镜（postprocess=''）、保留原画风与画幅，修完自动把原主封面升级为新图且保留原图。
    """
    assert "禁" not in music_song_art.BOARD_SYSTEM
    assert "四条落点" in music_song_art.BOARD_SYSTEM
    assert mcc.is_self_known_work("ぼっち・ざ・ろっく！")
    assert not mcc.is_self_known_work("BanG Dream! It's MyGO!!!!!")
    assert mcc.band_official_refs(mcc.CAST_CATALOG["kessoku"], mcc.CAST_CATALOG["kessoku"].members, skip_self_known=True) == []
    assert len(mcc.band_official_refs(mcc.CAST_CATALOG["mygo"], mcc.CAST_CATALOG["mygo"].members, skip_self_known=True)) == 5

    secret = f"sk-image-{SECRET_MARK}"
    orig_png = _image("PNG", (60, 110, 190))
    fixed_png = _image("PNG", (90, 170, 120))
    gw = _Gateway(secret, orig_png)
    gw.set_png(orig_png)
    gw.mode = "plain"
    story = _DirectStory(gw)
    with TestClient(_boot_direct(monkeypatch, settings, story), client=("127.0.0.1", 5000)) as tc:
        h = _save_gateway(tc, settings, secret)
        tc.post("/api/music/song-art/settings", headers=h, json={"subject": "nijika", "style": "preset", "style_fixed": "film"})
        made = tc.post("/api/music/song-art", headers=h, json={
            "song_id": "repair-s1", "title": "星座になれたら", "artist": "結束バンド", "album": "結束バンド",
        })
        assert made.status_code == 200
        done = _poll_until_done(tc, "repair-s1", "nijika-preset", h)
        assert done["mode"] == "art"
        orig_iid = int(done["image_id"])

        # 先把原图设为主封面
        cov0 = tc.post("/api/music/song-art/repair-s1/cover", headers=h, json={"image_id": orig_iid}).json()
        assert cov0["ok"] is True and cov0["cover_image_id"] == orig_iid

        # 校验参数边界
        assert tc.post(f"/api/music/song-art/images/{orig_iid}/repair", headers=h, json={"note": "   "}).status_code == 400
        assert tc.post("/api/music/song-art/images/999999/repair", headers=h, json={"note": "删掉多余手臂"}).status_code == 404

        # 发起局部无痕修补：原图作为 base 进 /images/edits，不二次叠胶片暗房
        gw.set_png(fixed_png)
        rep = tc.post(
            f"/api/music/song-art/images/{orig_iid}/repair",
            headers=h,
            json={"note": "删掉长椅上多余的第三只手", "song_id": "repair-s1"},
        )
        assert rep.status_code == 200, rep.text
        rep_body = rep.json()
        assert rep_body["ok"] is True and rep_body["repair_of"] == orig_iid and rep_body["song_id"] == "repair-s1"

        # 等待局修任务完成并核对结果
        repaired_iid = 0
        for _ in range(120):
            imgs_res = tc.get("/api/music/song-art/repair-s1/images", headers=h).json()
            ids = [int(im["image_id"]) for im in imgs_res["images"]]
            if imgs_res["active_jobs"] == 0 and imgs_res.get("cover_image_id") not in (None, orig_iid) and any(x != orig_iid for x in ids):
                repaired_iid = next(x for x in ids if x != orig_iid)
                break
            time.sleep(0.05)
        assert repaired_iid > 0, "局部修补任务未按时产出新图"
        assert len(story.edits) == 1
        edit_raw = story.edits[0]["raw"].decode("utf8", errors="ignore")
        assert "按这句话修改原图：删掉长椅上多余的第三只手" in edit_raw and "只修补" not in edit_raw

        # 修好的新图覆盖原图：接管主封面，原图归档不再出现在列表里（2026-12-06 用户「也不是覆盖原图 会保留原来的错图」）；
        # 新图继承 film 画风且 postprocess=''
        imgs_after = tc.get("/api/music/song-art/repair-s1/images", headers=h).json()
        assert imgs_after["cover_image_id"] == repaired_iid
        by_id = {int(im["image_id"]): im for im in imgs_after["images"]}
        assert orig_iid not in by_id and repaired_iid in by_id
        assert by_id[repaired_iid]["style_key"] == "film"

        async def check_version_params():
            async with server.state.pool.acquire() as conn:
                raw_p = await conn.fetchval(
                    "SELECT v.params FROM atelier_versions v JOIN atelier_images i ON i.version_id = v.id WHERE i.id = $1",
                    repaired_iid,
                )
                return json.loads(raw_p) if isinstance(raw_p, str) else dict(raw_p or {})

        vparams = tc.portal.call(check_version_params)
        assert not vparams.get("postprocess")
        assert vparams.get("repair_of") == orig_iid
        assert vparams.get("style_key") == "film"


def test_cast_catalog_audit_integrity_vocaloid_and_multi_ref_labels():
    """2026-12-01 回归：全量角色目录人设与官方立绘审计收口：
    1) OFFICIAL_ART 每个 (work_ja, role_ja) 键都在目录内精确对应角色，零悬空键；
    2) VOCALOID 专辑下初音未来单唱与初音×镜音铃合唱均稳定命中人设与立绘；
    3) 关键纠偏角色外貌准确且全库外貌卡不焊死具体服装；
    4) 按歌识别出多角色同框并附多张官方立绘时，提示词显式按角色逐图标名。
    """
    from hakoniwa import music_cast_catalog as mcc

    all_role_keys: set[tuple[str, str]] = set()
    role_looks: dict[str, str] = {}
    for w in (*mcc.CAST_CATALOG.values(), *mcc.OTHER_WORKS):
        for r in (*w.roles, *w.extra_roles):
            all_role_keys.add((w.ja, r.ja))
            role_looks[r.ja] = r.look

    dangling = sorted(set(mcc.OFFICIAL_ART.keys()) - all_role_keys)
    assert dangling == [], f"悬空 OFFICIAL_ART 键: {dangling}"

    # 权威信源红线：严禁使用图站/二传/维基搬运链接作为官方立绘；Bangumi 仅限逐条登记的历史/WAF 官方镜像例外，锁定角色与 URL
    banned_hosts = ("safebooru", "danbooru", "gelbooru", "yande.re", "zerochan", "moegirl", "vocadb", "fandom", "wikia")
    bad_urls = [(k, u) for k, u in mcc.OFFICIAL_ART.items() if any(b in u.lower() for b in banned_hosts)]
    assert bad_urls == [], f"存在非权威图站/维基搬运链接: {bad_urls}"
    allowed_bgm_mirrors = {
        # Aniplex 官网（bocchi.rocks / lycoris-recoil.com / makeine-anime.com）CloudFront WAF 封锁 OCI 机房 IP（403）
        ("ぼっち・ざ・ろっく！", "後藤ひとり"): "https://lain.bgm.tv/pic/crt/l/b1/9c/87968_crt_z9LaF.jpg",
        ("ぼっち・ざ・ろっく！", "伊地知虹夏"): "https://lain.bgm.tv/pic/crt/l/6c/af/87973_crt_3iKWh.jpg",
        ("ぼっち・ざ・ろっく！", "山田リョウ"): "https://lain.bgm.tv/pic/crt/l/63/6b/87974_crt_WflM9.jpg",
        ("ぼっち・ざ・ろっく！", "喜多郁代"): "https://lain.bgm.tv/pic/crt/l/d4/f4/87975_crt_ADa0q.jpg",
        ("リコリス・リコイル", "錦木千束"): "https://lain.bgm.tv/pic/crt/l/64/38/108663_crt_jS7Xi.jpg",
        ("リコリス・リコイル", "井ノ上たきな"): "https://lain.bgm.tv/pic/crt/l/5e/a4/108664_crt_0ZBrr.jpg",
        ("負けヒロインが多すぎる！", "八奈見杏菜"): "https://lain.bgm.tv/pic/crt/l/87/fc/111328_crt_mW5Z8.jpg",
        ("負けヒロインが多すぎる！", "小鞠知花"): "https://lain.bgm.tv/pic/crt/l/8e/66/111330_crt_C5zCe.jpg",
        ("負けヒロインが多すぎる！", "焼塩檸檬"): "https://lain.bgm.tv/pic/crt/l/95/e0/111329_crt_lAAxq.jpg",
        # 2007-2009 京阿尼老番官网已无干净单人高清透明立绘（TBS 轻音仅存双像 GIF，lucky-ch 无立绘）
        ("けいおん！", "平沢唯"): "https://lain.bgm.tv/pic/crt/l/17/ad/466_crt_yeyF2.jpg",
        ("けいおん！", "秋山澪"): "https://lain.bgm.tv/pic/crt/l/2c/b7/467_crt_xTYj0.jpg",
        ("けいおん！", "田井中律"): "https://lain.bgm.tv/pic/crt/l/76/86/468_crt_qRE66.jpg",
        ("けいおん！", "琴吹紬"): "https://lain.bgm.tv/pic/crt/l/3a/14/469_crt_g6Z0U.jpg",
        ("けいおん！", "中野梓"): "https://lain.bgm.tv/pic/crt/l/49/89/604_crt_PB055.jpg",
        ("らき☆すた", "泉こなた"): "https://lain.bgm.tv/pic/crt/l/e9/de/275_crt_Cb3dp.jpg",
        # 蔚蓝档案官网角色页与 5 周年站未收录这 5 位单人无字原皮立绘
        ("ブルーアーカイブ", "聖園ミカ"): "https://lain.bgm.tv/pic/crt/l/69/3d/114601_crt_x4DvV.jpg",
        ("ブルーアーカイブ", "伊落マリー"): "https://lain.bgm.tv/pic/crt/l/42/61/115861_crt_xxB1W.jpg",
        ("ブルーアーカイブ", "プラナ"): "https://lain.bgm.tv/pic/crt/l/fe/88/126786_crt_xX8N5.jpg",
        ("ブルーアーカイブ", "春原ココナ"): "https://lain.bgm.tv/pic/crt/l/22/37/115880_crt_7fSiP.jpg",
        ("ブルーアーカイブ", "丹花イブキ"): "https://lain.bgm.tv/pic/crt/l/73/b1/115879_crt_LGdo0.jpg",
        # 个人势虚拟歌手无独立官网立绘页
        ("バーチャルシンガー", "東雪蓮"): "https://lain.bgm.tv/pic/crt/l/30/d3/105455_crt_1IE41.jpg?r=1683616907",
        # 283prostyle 官网立绘戴深沿渔夫帽易带跑造型，故用 Bangumi 干净脱帽官图镜像
        ("アイドルマスター シャイニーカラーズ", "樋口円香"): "https://lain.bgm.tv/pic/crt/l/8c/00/76321_crt_NAucH.jpg?r=1584966517",
    }
    actual_bgm_mirrors = {k: u for k, u in mcc.OFFICIAL_ART.items() if "lain.bgm.tv" in u.lower()}
    assert actual_bgm_mirrors == allowed_bgm_mirrors, f"Bangumi 镜像例外漂移: {actual_bgm_mirrors.keys() ^ allowed_bgm_mirrors.keys()}"

    # VOCALOID 专辑上下文下初音未来单唱与合唱均正常命中
    miku_solo = mcc.library_cast("初音ミク", "VOCALOID")
    assert miku_solo is not None and miku_solo.roles_ja == ("初音ミク",)
    assert len(mcc.urls_for_cast(miku_solo)) == 1

    miku_rin = mcc.library_cast("初音ミク & 鏡音リン", "VOCALOID")
    assert miku_rin is not None and miku_rin.roles_ja == ("初音ミク", "鏡音リン")
    assert len(mcc.urls_for_cast(miku_rin)) == 2

    # 关键角色纠偏与外貌卡不焊死具体服装
    assert "哥特荷叶边礼服" not in role_looks["ヰ世界情緒"]
    assert "淡紫蓝色" in role_looks["稀羽すう"] and "暖琥珀" not in role_looks["稀羽すう"]
    assert "右眼金黄" in role_looks["要楽奈"]
    assert "蓝色" in role_looks["井芹仁菜"]
    assert "浅蓝色" in role_looks["伊落マリー"] and "猫耳" in role_looks["伊落マリー"]
    assert "深蓝黑" in role_looks["久島鴎"]
    assert "左侧小短马尾" in role_looks["星野ひなた"] and "双侧小发揪" not in role_looks["星野ひなた"]
    for kw in ("礼服", "卫衣", "制服", "水手服", "连衣裙", "夹克", "穿搭"):
        offenders = [name for name, lk in role_looks.items() if kw in lk]
        assert offenders == [], f"外貌卡残留服装词 {kw!r}: {offenders}"

    # 按歌识别双人同框附双官方立绘时，提示词逐图标名；多视图/双形态官方原图显式指定参考侧
    segs = music_song_art.build_segments(
        title="二重唱", artist="初音ミク & 鏡音リン", album="VOCALOID",
        subject="character", style="preset",
        board={"summary": "二重唱", "subject": "初音ミク与鏡音リン并肩唱歌", "scene": "晴空屋顶", "camera": "中景平视", "style_key": "film"},
        attach_official=True,
        official_names=["初音ミク", "鏡音リン"],
    )
    assert "第 1 张对应初音ミク" in segs["subject"] and "第 2 张对应鏡音リン" in segs["subject"]
    nozomi_segs = music_song_art.build_segments(
        title="吹奏", artist="傘木希美", album="響け！ユーフォニアム",
        subject="character", style="preset",
        board={"summary": "吹奏", "subject": "傘木希美在音乐室", "scene": "音乐室", "camera": "中景", "style_key": "film"},
        attach_official=True,
        official_names=["傘木希美"],
    )
    assert "仅参考左侧正面人物" in nozomi_segs["subject"]

    # 自动补图防护：非权威图站域名直接拒绝，且目录内刻意留空的角色不被外部 Bangumi 婚纱图补回
    from hakoniwa import music_lore
    assert not music_lore._is_usable_ref_image_url("https://safebooru.org/images/1/a.png")
    assert not music_lore._is_usable_ref_image_url("https://files.yande.re/image/x.png")
    assert not music_lore._is_usable_ref_image_url("https://storage.moegirl.org.cn/moegirl/commons/a.png")
    filtered = music_song_art._dedupe_extra_refs(
        [{"source": "url", "url": "https://lain.bgm.tv/pic/crt/l/31/62/1667_crt_V9hI9.jpg", "character": "柊かがみ", "role_note": "柊かがみ"}],
        official_urls=set(),
        official_names=["柊かがみ"],
        limit=4,
    )
    assert filtered == []


@pytest.mark.asyncio(loop_scope="session")
async def test_curated_no_art_blocks_wedding_ref_and_cross_work_duet_fallback(pool, clean, settings, monkeypatch):
    """回归（2026-12-02 GPT 终审发现 2 项）：
    1) 泉こなた & 柊かがみ同框且泉こなた官图 404 时，标成中文别名「柊镜」或无署名「角色参考」的 Bangumi 婚纱图均不得入队；
       批量构思路径也不得下载婚纱图或把外部「婚纱白头纱」写进提示词；
    2) 跨作品合唱（鹿乃 & 澁谷かのん）中澁谷かのん官图 404 时，仍正常接受澁谷かのん的备用官图回退。
    """
    from types import SimpleNamespace
    from PIL import Image
    from hakoniwa import atelier, music_cast_catalog as mcc

    msa = music_song_art
    sealer = Sealer(settings.seal_key.get_secret_value())
    buf = io.BytesIO()
    Image.new("RGB", (600, 900), (110, 140, 210)).save(buf, format="PNG")
    portrait = buf.getvalue()

    konata_url = mcc.OFFICIAL_ART[("らき☆すた", "泉こなた")]
    kano_url = mcc.OFFICIAL_ART[("バーチャルシンガー", "鹿乃")]
    kanon_url = mcc.OFFICIAL_ART[("ラブライブ！スーパースター!!", "澁谷かのん")]
    wedding_url = "https://lain.bgm.tv/pic/crt/l/31/62/1667_crt_V9hI9.jpg"
    kanon_fallback_url = "https://fallback.test/kanon_alt.png"
    fetched_urls: list[str] = []

    async def fake_fetch(url: str) -> bytes:
        fetched_urls.append(url)
        if url in (konata_url, kanon_url):
            raise atelier.AtelierError("404")
        return portrait

    monkeypatch.setattr(atelier, "fetch_web_image", fake_fetch)
    monkeypatch.setattr(atelier, "kick", lambda state: None)
    st = SimpleNamespace(pool=pool, sealer=sealer)

    # 1) 单张入队：泉此方 404 + 柊镜刻意留空，别名「柊镜」与无署名「角色参考」婚纱图全部拦截
    async def fake_board_kagami(*args, **kwargs):
        return {
            "summary": "放学街角", "subject": "泉こなた与柊かがみ并肩走在放学路上", "scene": "夕阳商店街",
            "camera": "中景平视", "style": "", "style_key": "film", "avoid": "",
            "refs": [
                {"source": "url", "url": wedding_url, "character": "柊镜", "role_note": "柊镜立绘"},
                {"source": "url", "url": wedding_url + "?v=2", "character": "", "role_note": "角色参考"},
            ],
        }

    monkeypatch.setattr(msa, "storyboard", fake_board_kagami)
    async with pool.acquire() as conn:
        await conn.execute("DELETE FROM music_ref_image_cache")
        await conn.execute("INSERT INTO music_song_art(song_id,variant,title,status) VALUES('kagami-1','song-preset','もってけ','pending')")
        prefs = dict(await msa.read_prefs(conn), subject="song", style="preset", style_fixed="film")
    await msa._prepare_and_enqueue_inner(
        st, song_id="kagami-1", variant="song-preset", prefs=prefs, cfg=None,
        title="もってけ", artist="泉こなた & 柊かがみ", album="らき☆すた",
        existing_work_id=None, user_note="", actor="owner",
    )
    async with pool.acquire() as conn:
        wid = await conn.fetchval("SELECT atelier_work_id FROM music_song_art WHERE song_id='kagami-1'")
        refs_raw = await conn.fetchval("SELECT refs FROM atelier_versions WHERE work_id=$1 ORDER BY id DESC LIMIT 1", wid)
        refs = json.loads(refs_raw) if isinstance(refs_raw, str) else list(refs_raw)
    assert refs == []
    assert not any(wedding_url in u for u in fetched_urls)

    # 2) 批量构思：柊镜的外部婚纱图不得下载缓存，「婚纱白头纱」不得进入提示词
    async def fake_material(*args, **kwargs):
        return ({"lyrics": "", "lore": "", "mv": ""}, [], [], None, [])

    async def fake_batch_ideas(*args, **kwargs):
        return {
            "song_notes": "",
            "characters": {
                "柊镜": {
                    "appearance": "身穿白色婚纱白头纱捧花",
                    "refs": [{"source": "url", "url": wedding_url, "role_note": "柊镜婚纱图"}],
                },
            },
            "ideas": [
                {"idea": "教室窗边", "characters": ["柊镜"], "scene": "午后教室", "camera": "中景", "style_key": "film"},
                {"idea": "天台微风", "characters": ["柊镜"], "scene": "学校天台", "camera": "中景", "style_key": "film"},
            ],
        }

    async def fake_board_from_shot(*args, **kwargs):
        shot = kwargs.get("shot") or {}
        return {
            "summary": shot.get("idea", ""), "subject": f"柊かがみ：{shot.get('appearance', '')}",
            "scene": shot.get("scene", ""), "camera": shot.get("camera", ""),
            "style": "", "style_key": "film", "avoid": "", "refs": shot.get("refs", []),
        }

    monkeypatch.setattr(msa, "_drawing_material", fake_material)
    monkeypatch.setattr(msa, "batch_ideas", fake_batch_ideas)
    monkeypatch.setattr(msa, "storyboard", fake_board_from_shot)
    fetched_urls.clear()
    async with pool.acquire() as conn:
        await conn.execute("DELETE FROM music_ref_image_cache")
        await conn.execute("INSERT INTO music_song_art(song_id,variant,title,status) VALUES('kagami-batch','song-preset','もってけ','pending')")
    await msa._prepare_distinct_batch(
        st, song_id="kagami-batch", title="もってけ", artist="泉こなた & 柊かがみ", album="らき☆すた",
        targets=[{"variant": "song-preset", "prefs": prefs, "cfg": None, "count": 2, "existing_work_id": None}],
        user_note="", actor="owner", moment_text="", moment_bucket="day", auto=False, client_token="tok-kagami",
    )
    assert not any(wedding_url in u for u in fetched_urls)
    async with pool.acquire() as conn:
        wid = await conn.fetchval("SELECT atelier_work_id FROM music_song_art WHERE song_id='kagami-batch'")
        rows = await conn.fetch("SELECT refs, segments FROM atelier_versions WHERE work_id=$1", wid)
    assert len(rows) >= 1
    for row in rows:
        refs = json.loads(row["refs"]) if isinstance(row["refs"], str) else list(row["refs"])
        segs_text = sealer.open(row["segments"])
        assert refs == []
        assert "婚纱白头纱" not in segs_text
        assert "浅紫罗兰色长双马尾" in segs_text

    # 3) 跨作品合唱：鹿乃 & 澁谷かのん，澁谷かのん官图 404 时仍正常接收备用官图
    async def fake_board_duet(*args, **kwargs):
        return {
            "summary": "跨界合唱", "subject": "鹿乃与澁谷かのん并肩合唱", "scene": "夕阳天台",
            "camera": "中景", "style": "", "style_key": "film", "avoid": "",
            "refs": [{"source": "url", "url": kanon_fallback_url, "character": "澁谷かのん", "role_note": "澁谷かのん官方立绘"}],
        }

    monkeypatch.setattr(msa, "storyboard", fake_board_duet)
    fetched_urls.clear()
    async with pool.acquire() as conn:
        await conn.execute("DELETE FROM music_ref_image_cache")
        await conn.execute("INSERT INTO music_song_art(song_id,variant,title,status) VALUES('duet-cross','song-preset','星光','pending')")
    await msa._prepare_and_enqueue_inner(
        st, song_id="duet-cross", variant="song-preset", prefs=prefs, cfg=None,
        title="星光", artist="鹿乃 & 澁谷かのん", album="",
        existing_work_id=None, user_note="", actor="owner",
    )
    async with pool.acquire() as conn:
        wid = await conn.fetchval("SELECT atelier_work_id FROM music_song_art WHERE song_id='duet-cross'")
        refs_raw = await conn.fetchval("SELECT refs FROM atelier_versions WHERE work_id=$1 ORDER BY id DESC LIMIT 1", wid)
        refs = json.loads(refs_raw) if isinstance(refs_raw, str) else list(refs_raw)
    assert len(refs) == 2
    assert kano_url in fetched_urls and kanon_url in fetched_urls and kanon_fallback_url in fetched_urls


@pytest.mark.asyncio(loop_scope="session")
async def test_premature_end_fixes_sync_ticket_error_publish_and_side_cooldown(pool, clean, monkeypatch):
    """回归（2026-12-04 线上「生图总是自己就结束了」）：
    1. _start_draws 同步注册 _SB_TICKETS，且带 orientation 查询 active_job_count 涵括 DB pending，消灭刚提交返回 active_jobs=0 空窗；
    2. _mark_failed 与已有成图后再次失败（on_atelier_job_finished）均回传 error 事件，不静默吞错；
    3. backfill_lyric_sides 对判失败图片冷却 10 分钟，避免轮询自造 503 风暴。
    """
    import asyncio
    from hakoniwa import atelier, music_song_art as msa
    from hakoniwa.seal import Sealer

    sealer = Sealer("MDEyMzQ1Njc4OWFiY2RlZjAxMjM0NTY3ODlhYmNkZWY=")
    st = SimpleNamespace(pool=pool, sealer=sealer, settings=SimpleNamespace(blob_dir=None))

    # 1) 同步注册 _SB_TICKETS + 带 orientation 统计 DB pending
    started_gate = asyncio.Event()

    async def fake_prepare_batch(st_arg, **kw):
        await started_gate.wait()

    monkeypatch.setattr(msa, "_prepare_distinct_batch", fake_prepare_batch)
    msa._SB_TICKETS.clear()
    msa._STORYBOARDING_COUNT.clear()
    try:
        msa._start_draws(
            st, song_id="sync-s1", mode="diff", allow_parallel=True, client_token="opt-sync-1",
            targets=[
                {"variant": "mygo-auto", "count": 2, "prefs": {}, "cfg": None, "existing_work_id": None},
                {"variant": "kessoku-auto", "count": 1, "prefs": {}, "cfg": None, "existing_work_id": None},
            ],
            title="水星", artist="A", album="", user_note="", actor="owner",
            moment_text="", moment_bucket="", auto=False, size="1536x1024",
        )
        # 在事件循环尚未让出给后台协程前，_SB_TICKETS 与 active_job_count 已立即非零
        assert len(msa._SB_TICKETS) == 2
        async with pool.acquire() as conn:
            assert await msa.active_job_count(conn, "sync-s1", orientation="landscape") == 3
            assert await msa.active_job_count(conn, "sync-s1", orientation="portrait") == 0
    finally:
        started_gate.set()
        await asyncio.sleep(0)
        msa._SB_TICKETS.clear()
        msa._STORYBOARDING_COUNT.clear()

    # DB pending 行（即便无内存 _SB_TICKETS）带 orientation 查询也必须计入；超过 15 分钟的孤儿 pending 不再计入
    async with pool.acquire() as conn:
        await conn.execute(
            """INSERT INTO music_song_art(song_id, variant, title, status, cast_plan)
               VALUES ('sync-pending', 'mygo-auto', '水星', 'pending', '{"size": "1536x1024", "draw_count": 4}'::jsonb)"""
        )
        await conn.execute(
            """INSERT INTO music_song_art(song_id, variant, title, status, cast_plan, created_at)
               VALUES ('sync-pending', 'kessoku-auto', '水星', 'pending', '{"size": "1536x1024", "draw_count": 2}'::jsonb, now() - interval '20 minutes')"""
        )
        assert await msa.active_job_count(conn, "sync-pending", orientation="landscape") == 4
        assert await msa.active_job_count(conn, "sync-pending", orientation="portrait") == 0

    # 2) _mark_failed 与已有成图重画失败都必须推送 error 字段
    published: list[tuple[str, str, dict]] = []
    monkeypatch.setattr(msa, "_publish_song_art", lambda sid, var, **kw: published.append((sid, var, kw)))

    await msa._mark_failed(st, "sync-pending", "mygo-auto", "文字模型没接上（网关忙：503）")
    assert any(sid == "sync-pending" and kw.get("error") == "文字模型没接上（网关忙：503）" for sid, _, kw in published)

    published.clear()
    async with pool.acquire() as conn:
        wid = await conn.fetchval("INSERT INTO atelier_works(title, author) VALUES ($1, $2) RETURNING id", sealer.seal("曲绘"), msa.SONG_ART)
        vid = await conn.fetchval(
            "INSERT INTO atelier_versions(work_id, segments, params, refs, change, created_by) VALUES ($1, $2, '{}'::jsonb, '[]'::jsonb, 'v1', 'owner') RETURNING id",
            wid, sealer.seal("{}"),
        )
        await conn.execute(
            "INSERT INTO music_song_art(song_id, variant, title, status, atelier_work_id) VALUES ('ready-song', 'song-auto', '旧图歌', 'ready', $1)",
            wid,
        )
    await msa.on_atelier_job_finished(st, version_id=int(vid), image_id=None, error="生图网关超时")
    assert any(sid == "ready-song" and kw.get("error") == "生图网关超时" for sid, _, kw in published)

    # 3) backfill_lyric_sides 失败后冷却，不随 2.2s 轮询反复轰炸网关
    side_calls = 0

    async def fake_locate_fail(st_arg, raw):
        nonlocal side_calls
        side_calls += 1
        return ""

    monkeypatch.setattr(msa, "locate_lyric_side", fake_locate_fail)
    monkeypatch.setattr(atelier, "image_bytes", lambda *a, **kw: asyncio.sleep(0, result=(b"fake", "image/jpeg")))
    msa._SIDE_FAIL_UNTIL.clear()
    await msa.judge_lyric_side(st, 998877)
    assert side_calls == 1
    assert 998877 in msa._SIDE_FAIL_UNTIL
    msa.backfill_lyric_sides(st, [{"image_id": 998877, "lyric_side": ""}])
    await asyncio.sleep(0.02)
    assert side_calls == 1, "判侧边失败后冷却期内再次轮询不得重复打文字模型网关"
    msa._SIDE_FAIL_UNTIL.clear()







def test_song_art_20261205_art_first_storyboard_and_female_default():
    """回归（2026-12-05 曲绘趋同实验 + 用户盲选）：历史只当避重清单；构思以人物和有情绪的光为中心、不画谜语式象征；
    原创人物与配角默认画女性（设计约定「我不太喜欢看男的 所以不要轻易的画男的的图片」）。"""
    sys_prompt = music_song_art.BOARD_SYSTEM
    for gone in ("一件物、一种现实里不可能的景象",):
        assert gone not in sys_prompt
    assert "只用来避免重复" in sys_prompt and "画面以人物为中心" in sys_prompt and "不画谜语式的象征" in sys_prompt
    assert "原作角色的团体曲" in sys_prompt
    for subject in ("song", "character", "nijika_cast"):
        who = music_song_art.WHO_TEXT[subject]
        assert "配角" in who and "非男性不可" not in who and "一眼看得出是女性" in who
    # 回归（2026-12-06 用户「现在画的图貌似比之前容易畸形了」）：12-05 删掉的四条肢体落点是 12-01 实测把重度畸形从 20% 压到 2% 的规则，必须留着；多人接触只写一处。
    assert "四条落点" in sys_prompt and "一处主要接触" in sys_prompt and "原创人物默认只画一个人" in sys_prompt
    # 回归（2026-12-06 用户「你的改动又把之前修好的bug带回来了 仔细看一下以前的提示词修改历史」）：12-05 重写还删了这几条有出处的旧修复，
    # 少纯背影是 11-29 口味调查的偏好；mineral 藏手、分镜字数、左右手落点是 12-01 实测压畸形的规则；锁定立绘要严格参考角色本身的特征（鹿角兽耳）。
    # 11-27 定的是「服装可沿用原版也可按画面搭配」，换装规则不能把原版服装挤掉（2026-12-06 用户「参考图里面的公式衣服现在也完全没有了」）
    assert "穿立绘里的原版服装" in sys_prompt
    assert "少画纯背影" in sys_prompt and "200～300" in sys_prompt and "左右手落点清楚" in sys_prompt
    assert "双手自然清晰露在身前或道具上" in music_song_art.LEGACY_STYLE_CATALOG["mineral"][1]
    # 回归（2026-12-06 用户「衣服换了 但是帽子 头饰 还保留原设定 搭配起来就不协调」）：实测给生图模型写「别照搬帽子」反而招来帽子，
    # 正面写清头上有什么才管用，所以只在分镜导演这层要求换装时写清头上有什么，生图那层不提帽子。
    assert "头上只戴" in sys_prompt
    assert "分镜里不要另写" in music_song_art._deck_direction({"character_name": "鹿乃", "image_ids": [1]}, "鹿乃")
    for sentence in (music_song_art.REF_USE_ZH, music_song_art._REF_CAST_ONLY_SENTENCE):
        assert "帽子" not in sentence
    slots = [{"who": "画谁由你决定", "deck_hint": "", "allow_refs": False, "style_key": "film", "choices": (), "auto_slot": False}] * 3
    parts = music_art_ideas.batch_prompt(slots, [], {"lyrics": "x"})
    joined = "\n".join(parts)
    assert '"camera":' in joined and "中景平衡" not in joined


# 回归（2026-12-06 用户「为什么会搜到那么多无关的角色和图」）：资料站按名字模糊匹配，搜「鹿乃」带回鹿乃子のこ、山中鹿乃子、鹿泉区的照片；
# 用她的歌画别的作品角色时，那些立绘又被记到她名下。只留标签说的就是这个人的。
def test_deck_candidates_only_name_the_character():
    names = mcc.character_names("鹿乃")
    for ok in ("鹿乃", "鹿乃まほろ", "鹿乃（私服）", "Kano Mahoro", "参考鹿乃まほろ的官方外貌", "用户锁定的「鹿乃」外貌"):
        assert mcc.label_names(ok, names), ok
    for bad in ("鹿乃縁", "鹿乃子のこ", "山中鹿乃子", "紅葉谷鹿乃", "かの仔", "鹿泉区", "諌山真実", "Shibuya Kanon"):
        assert not mcc.label_names(bad, names), bad
    # 团体名连成员一起认：Liella! 的歌缓存的成员立绘仍记在团体名下
    assert mcc.label_names("仅参考澁谷かのん发色与五官", mcc.character_names("Liella!"))


async def test_deck_search_drops_fuzzy_name_matches(monkeypatch):
    async def fake_search(q, **_kw):
        return {"images": [
            {"url": "https://x/kano.png", "label": "鹿乃", "source": "Bangumi 人物"},
            {"url": "https://x/other-kano.png", "label": "鹿乃", "source": "Bangumi 角色"},
            {"url": "https://x/noko.png", "label": "鹿乃子のこ"},
            {"url": "https://x/yamanaka.png", "label": "山中鹿乃子"},
            {"url": "https://x/rokusen.jpg", "label": "鹿泉区"},
        ]}

    monkeypatch.setattr(music_lore, "search_media_and_refs", fake_search)
    from hakoniwa import music_song_art_v2
    res = await music_song_art_v2.search_deck_candidates(
        SimpleNamespace(pool=None), song_id="s", title="t", artist="鹿乃", album="", query="鹿乃",
    )
    # 同名真人在时，别的作品里同叫「鹿乃」的动画角色也不要（2026-12-06 线上候选里混进三个同名角色）
    assert [c["url"] for c in res["candidates"]] == ["https://x/kano.png"]
    # 搜动画角色本身（没有同名真人）时角色图照常保留
    assert music_song_art_v2._own_images([{"url": "u", "label": "星野アイ", "source": "Bangumi 角色"}], ("星野アイ",))



def test_non_anime_songs_draw_one_anime_girl_tied_to_the_song():
    """回归（2026-12-06 用户）：非二次元的歌「太偏向画两个人」「画的都是女人」「和曲子不太相关」；用户选「换成动画少女」。"""
    sys_prompt = music_song_art.BOARD_SYSTEM
    assert "原创人物默认只画一个人" in sys_prompt and "不另画成人物" in sys_prompt
    # 回归（2026-12-06 用户「现在总感觉画的和歌没那么相关」）：「另一个人用留下的痕迹来画」让每首歌都画空座位、第二杯茶，换哪首歌都成立。
    assert "留下的东西或痕迹" not in sys_prompt and "换一首歌就不成立" in sys_prompt
    assert "歌名字面上的东西不一定是这首歌的意象" in sys_prompt
    for key in ("song", "character"):
        who = music_song_art.WHO_TEXT[key]
        assert "日系动画少女" in who and "不画成年女人" in who and "只有原作角色本身是男性时才画男性" in who


@pytest.mark.asyncio(loop_scope="session")
async def test_album_ambient_art_fallback_in_images_endpoint(pool, clean, settings):
    """曲库某首歌尚无自有曲绘时，/images?album_id=... 返回同专辑高优先曲绘作零延迟氛围兜底；已有自有画作的朝向则不返回兜底。"""
    sealer = Sealer(settings.seal_key.get_secret_value())
    buf_p = io.BytesIO()
    Image.new("RGB", (1080, 1920), (30, 80, 140)).save(buf_p, format="PNG")
    png_port = buf_p.getvalue()
    buf_l = io.BytesIO()
    Image.new("RGB", (1920, 1080), (140, 80, 30)).save(buf_l, format="PNG")
    png_land = buf_l.getvalue()
    h = {"Origin": settings.origin}

    with TestClient(server.build_app(settings.model_copy(update={"dev_owner": True})), client=("127.0.0.1", 5000)) as tc:
        async def _seed() -> tuple[int, int]:
            async with server.state.pool.acquire() as conn, conn.transaction():
                wid_p, vid_p = await atelier.enqueue_work_version(
                    conn, sealer, title="同专竖版", segments={"subject": "s"}, params={"style_key": "film"}, refs=[], actor="song_art",
                )
                img_p = await atelier.store_image(conn, png_port, actor="song_art", role="result", version_id=vid_p, sealer=sealer)
                await conn.execute("UPDATE atelier_images SET starred_at = now(), rating = 5 WHERE id = $1", int(img_p["id"]))
                await conn.execute(
                    """INSERT INTO music_song_art (song_id, variant, album_id, title, artist, album, content_type, prompt, status, atelier_work_id, atelier_image_id)
                       VALUES ('alb-s1', 'song-auto', 'alb-1', '同专第一首', '歌手', '大专辑', '', '', 'ready', $1, $2)""",
                    wid_p, int(img_p["id"]),
                )

                wid_l, vid_l = await atelier.enqueue_work_version(
                    conn, sealer, title="同专横版", segments={"subject": "l"}, params={"style_key": "bonnard"}, refs=[], actor="song_art",
                )
                img_l = await atelier.store_image(conn, png_land, actor="song_art", role="result", version_id=vid_l, sealer=sealer)
                await conn.execute(
                    """INSERT INTO music_song_art (song_id, variant, album_id, title, artist, album, content_type, prompt, status, atelier_work_id, atelier_image_id)
                       VALUES ('alb-s1', 'song-land', 'alb-1', '同专第一首', '歌手', '大专辑', '', '', 'ready', $1, $2)""",
                    wid_l, int(img_l["id"]),
                )

                # s2 已经有自己的竖版曲绘，但没有横版曲绘
                wid_own, vid_own = await atelier.enqueue_work_version(
                    conn, sealer, title="s2自有竖版", segments={"subject": "o"}, params={"style_key": "nihonga"}, refs=[], actor="song_art",
                )
                img_own = await atelier.store_image(conn, png_port, actor="song_art", role="result", version_id=vid_own, sealer=sealer)
                await conn.execute(
                    """INSERT INTO music_song_art (song_id, variant, album_id, title, artist, album, content_type, prompt, status, atelier_work_id, atelier_image_id)
                       VALUES ('alb-s2', 'song-auto', 'alb-1', '第二首', '歌手', '大专辑', '', '', 'ready', $1, $2)""",
                    wid_own, int(img_own["id"]),
                )
                return int(img_p["id"]), int(img_l["id"])

        img_p_id, img_l_id = tc.portal.call(_seed)

        # s3 完全没有自己的图 -> 同时拿到竖版与横版同专辑氛围兜底
        r3 = tc.get("/api/music/song-art/alb-s3/images?album_id=alb-1", headers=h).json()
        assert r3["ok"] is True and r3["images"] == []
        assert r3["album_ambient_portrait"]["image_id"] == img_p_id
        assert r3["album_ambient_portrait"]["is_album_ambient"] is True
        assert r3["album_ambient_portrait"]["source_song_id"] == "alb-s1"
        assert r3["album_ambient_landscape"]["image_id"] == img_l_id

        # s2 已有竖版 -> 竖版不再返回兜底，横版仍返回兜底
        r2 = tc.get("/api/music/song-art/alb-s2/images?album_id=alb-1", headers=h).json()
        assert len(r2["images"]) == 1
        assert r2["album_ambient_portrait"] is None
        assert r2["album_ambient_landscape"]["image_id"] == img_l_id


@pytest.mark.asyncio(loop_scope="session")
async def test_song_art_defect_tags_archive_and_gallery_filter(pool, clean, settings):
    """曲绘结构化畸形标注：支持多选清洗、与好感分联动、一键标畸形并归档，以及画册 filter=defects 筛选。"""
    sealer = Sealer(settings.seal_key.get_secret_value())
    buf = io.BytesIO()
    Image.new("RGB", (1080, 1920), (45, 70, 120)).save(buf, format="PNG")
    png_bytes = buf.getvalue()
    h = {"Origin": settings.origin}

    with TestClient(server.build_app(settings.model_copy(update={"dev_owner": True})), client=("127.0.0.1", 5000)) as tc:
        async def _seed() -> int:
            async with server.state.pool.acquire() as conn, conn.transaction():
                wid, vid = await atelier.enqueue_work_version(
                    conn, sealer, title="畸形标注样图", segments={"subject": "s"}, params={"style_key": "film"}, refs=[], actor="song_art",
                )
                img = await atelier.store_image(conn, png_bytes, actor="song_art", role="result", version_id=vid, sealer=sealer)
                await conn.execute(
                    """INSERT INTO music_song_art (song_id, variant, album_id, title, artist, album, content_type, prompt, status, atelier_work_id, atelier_image_id)
                       VALUES ('def-s1', 'song-auto', 'alb-def', '测试曲', '歌手', '专辑', '', '', 'ready', $1, $2)""",
                    wid, int(img["id"]),
                )
                return int(img["id"])

        img_id = tc.portal.call(_seed)

        # 仅保存畸形标注（自动过滤未知标签、去重保序，并自动将未打分图片降为 2 分）
        r1 = tc.post(
            f"/api/music/song-art/images/{img_id}/defects",
            json={"defect_tags": ["大头/比例", "手/多指", "手/多指", "非法标签"], "song_id": "def-s1"},
            headers=h,
        )
        assert r1.status_code == 200, r1.text
        d1 = r1.json()
        assert d1["ok"] is True
        assert d1["defect_tags"] == ["手/多指", "大头/比例"]
        assert d1["rating"] == 2
        assert d1["archived"] is False

        # 单曲列表回传 defect_tags
        imgs = tc.get("/api/music/song-art/def-s1/images", headers=h).json()["images"]
        assert len(imgs) == 1 and imgs[0]["defect_tags"] == ["手/多指", "大头/比例"]

        # 一键标畸形并归档
        r2 = tc.post(
            f"/api/music/song-art/images/{img_id}/defects",
            json={"defect_tags": ["手/多指", "肢体错位"], "rating": 1, "archive": True, "song_id": "def-s1"},
            headers=h,
        )
        assert r2.status_code == 200, r2.text
        d2 = r2.json()
        assert d2["archived"] is True and d2["rating"] == 1 and d2["defect_tags"] == ["手/多指", "肢体错位"]

        # 单曲默认列表不再展示已归档畸形图
        assert tc.get("/api/music/song-art/def-s1/images", headers=h).json()["images"] == []

        # 画册 filter=defects 可筛出所有已标畸形图（含已归档）且 facets.counts.defects 准确
        gal = tc.get("/api/music/song-art/gallery?filter=defects", headers=h).json()
        assert gal["ok"] is True
        assert gal["facets"]["counts"]["defects"] == 1
        assert len(gal["items"]) == 1
        assert gal["items"][0]["image_id"] == img_id
        assert gal["items"][0]["defect_tags"] == ["手/多指", "肢体错位"]
        assert gal["items"][0]["rating"] == 1


@pytest.mark.asyncio(loop_scope="session")
async def test_song_art_defect_tags_supports_bound_cross_work_images(pool, clean, settings):
    """跨作品 bound.* 绑定的画坊图也能正常标畸形与归档，不再 404。"""
    sealer = Sealer(settings.seal_key.get_secret_value())
    buf = io.BytesIO()
    Image.new("RGB", (1080, 1920), (35, 50, 90)).save(buf, format="PNG")
    png_bytes = buf.getvalue()
    h = {"Origin": settings.origin}

    with TestClient(server.build_app(settings.model_copy(update={"dev_owner": True})), client=("127.0.0.1", 5000)) as tc:
        async def _seed_bound() -> int:
            async with server.state.pool.acquire() as conn, conn.transaction():
                wid, vid = await atelier.enqueue_work_version(
                    conn, sealer, title="画坊原图", segments={"subject": "s"}, params={"style_key": "film"}, refs=[], actor="atelier",
                )
                img = await atelier.store_image(conn, png_bytes, actor="atelier", role="result", version_id=vid, sealer=sealer)
                await conn.execute(
                    """INSERT INTO music_song_art (song_id, variant, album_id, title, artist, album, content_type, prompt, status, atelier_work_id, atelier_image_id)
                       VALUES ('def-bound-s1', 'bound.1', 'alb-b', '绑定曲', '歌手', '专辑', '', '', 'ready', NULL, $1)""",
                    int(img["id"]),
                )
                return int(img["id"])

        img_id = tc.portal.call(_seed_bound)

        r = tc.post(
            f"/api/music/song-art/images/{img_id}/defects",
            json={"defect_tags": ["脸/不像"], "rating": 2, "archive": True, "song_id": "def-bound-s1"},
            headers=h,
        )
        assert r.status_code == 200, r.text
        body = r.json()
        assert body["ok"] is True
        assert body["defect_tags"] == ["脸/不像"]
        assert body["archived"] is True


def test_auto_wardrobe_keeps_footwear_incidental():
    from hakoniwa import music_art_taste as taste
    from hakoniwa import music_song_art as art

    # 旧版种子会随自动进化开关一同保存，只有自动默认文案跟随新偏好。
    old = "穿搭与互动：偏好精致可爱的日系少女日常穿搭与自然最优鞋袜。\n近期避雷：避免僵硬复杂动作及硬凑违和鞋袜。"
    seed = taste._clean_dna_doc({"summary": old, "source": "seed"})
    assert "鞋袜" not in seed["summary"]
    assert taste._clean_dna_doc({"summary": old, "source": "manual"})["summary"] == old
    for moment in ("深夜·寒冷·雪", "夏·炎热", "雨"):
        default = taste.default_taste_dna()["summary"]
        direction = "\n".join(art._drawing_direction("", moment, default))
        assert not any(word in direction for word in ("鞋", "袜", "赤足", "靴"))
    assert art.BOARD_SYSTEM.count("鞋袜") == 1
    assert "不为此调整景别" in art.BOARD_SYSTEM
    note = "穿原版的白袜"
    assert note in art._drawing_direction(note, "")[-1]


def test_song_art_20261208_cast_outfit_rules_moment_wardrobe_and_18_pool_upgrade():
    """回归（2026-12-08 喜爱角色扩充 + 角色专属穿搭原则 + 天气/深夜/节日换装 + 18款旧池迁移）：
    1) 灰姑娘女孩/闪耀色彩/名取さな完整入墙，小分队与昵称解析无冲突；
    2) 神椿/依田芳乃/月見ヤチヨ显式引导褪去夸张公式服，杜野凛世/久川姐妹/福丸小糸保留角色气质；
    3) moment_wardrobe_note 随真实天气、深夜时段与日本常见节日给出自然穿衣与场景呼应；
    4) 线上实存的 18 款无 xilmo 旧默认池同样自动迁到 11 款精选池。"""
    from datetime import datetime
    from zoneinfo import ZoneInfo
    from hakoniwa import music_art_catalog as mac, music_art_refs as art_refs, music_cast_catalog as mcc

    assert mcc.resolve_cast_name("芳乃") == ("imas_cg", "依田芳乃")
    assert mcc.resolve_cast_name("久川凪") == ("imas_cg", "久川凪")
    assert mcc.resolve_cast_name("凛世") == ("imas_sc", "杜野凛世")
    assert mcc.resolve_cast_name("小糸") == ("imas_sc", "福丸小糸")
    assert mcc.resolve_cast_name("名取さな") == ("vsinger", "名取さな")
    assert dict(mcc.CAST_CATALOG["imas_cg"].subunits)["miroir"] == ("久川凪", "久川颯")
    assert dict(mcc.CAST_CATALOG["imas_cg"].subunits)["U149"] == ("橘ありす", "櫻井桃華")
    assert dict(mcc.CAST_CATALOG["imas_cg"].subunits)["あんきら"] == ("双葉杏", "諸星きらり")
    assert dict(mcc.CAST_CATALOG["imas_cg"].subunits)["Dark Illuminate"] == ("神崎蘭子", "二宮飛鳥")
    assert dict(mcc.CAST_CATALOG["imas_cg"].subunits)["142's"] == ("輿水幸子", "白坂小梅", "星輝子")
    assert dict(mcc.CAST_CATALOG["imas_cg"].subunits)["文香＆ありす"] == ("鷺沢文香", "橘ありす")
    assert dict(mcc.CAST_CATALOG["imas_ml"].subunits)["成長Chu→LOVER!!"] == ("望月杏奈", "七尾百合子")
    assert dict(mcc.CAST_CATALOG["imas_ml"].subunits)["桃子＆育"] == ("周防桃子", "中谷育")
    assert dict(mcc.CAST_CATALOG["imas_ml"].subunits)["星梨花＆志保"] == ("箱崎星梨花", "北沢志保")
    assert dict(mcc.CAST_CATALOG["imas_sc"].subunits)["ノクチル"] == ("浅倉透", "樋口円香", "福丸小糸", "市川雛菜")
    assert dict(mcc.CAST_CATALOG["imas_sc"].subunits)["放課後クライマックスガールズ"] == ("小宮果穂", "杜野凛世", "西城樹里")
    assert dict(mcc.CAST_CATALOG["imas_sc"].subunits)["アルストロメリア"] == ("大崎甘奈", "大崎甜花", "桑山千雪")
    assert dict(mcc.CAST_CATALOG["imas_sc"].subunits)["甜甘姉妹"] == ("大崎甜花", "大崎甘奈")
    assert mcc.resolve_cast_name("橘爱丽丝") == ("imas_cg", "橘ありす")
    assert mcc.resolve_cast_name("樱井桃华") == ("imas_cg", "櫻井桃華")
    assert mcc.resolve_cast_name("双叶杏") == ("imas_cg", "双葉杏")
    assert mcc.resolve_cast_name("舆水幸子") == ("imas_cg", "輿水幸子")
    assert mcc.resolve_cast_name("神崎兰子") == ("imas_cg", "神崎蘭子")
    assert mcc.resolve_cast_name("鹭泽文香") == ("imas_cg", "鷺沢文香")
    assert mcc.resolve_cast_name("周防桃子") == ("imas_ml", "周防桃子")
    assert mcc.resolve_cast_name("箱崎星梨花") == ("imas_ml", "箱崎星梨花")
    assert mcc.resolve_cast_name("望月杏奈") == ("imas_ml", "望月杏奈")
    assert mcc.resolve_cast_name("七尾百合子") == ("imas_ml", "七尾百合子")
    assert mcc.resolve_cast_name("小宫果穗") == ("imas_sc", "小宮果穂")
    assert mcc.resolve_cast_name("大崎甜花") == ("imas_sc", "大崎甜花")
    assert mcc.resolve_cast_name("大崎甘奈") == ("imas_sc", "大崎甘奈")
    assert "羽翼" in mcc.cast_outfit_rules(["神崎蘭子"])
    assert "油彩" in mcc.cast_outfit_rules(["星輝子"])
    assert "私服" in mcc.cast_outfit_rules(["周防桃子"])
    assert mcc.resolve_cast_name("娅娅") == ("wuthering", "达妮娅")
    assert mcc.resolve_cast_name("ダーニャ") == ("wuthering", "达妮娅")
    assert mcc.resolve_cast_name("粑粑柑") == ("wuthering", "西格莉卡")
    assert mcc.resolve_cast_name("耙耙柑") == ("wuthering", "西格莉卡")
    assert mcc.resolve_cast_name("シグリカ") == ("wuthering", "西格莉卡")
    assert mcc.resolve_cast_name("鹿乃") == ("vsinger", "鹿乃")
    assert "手套" in mcc.cast_outfit_rules(["达妮娅"])
    assert "灯笼麻花辫" in mcc.cast_outfit_rules(["西格莉卡"])
    assert "贝雷帽" in mcc.cast_outfit_rules(["鹿乃"])

    # 角色气质换装规则：依田芳乃/ヰ世界情緒显式脱厚重公式服，杜野凛世保古典沉静感
    yoshino_rule = mcc.cast_outfit_rules(["依田芳乃"])
    assert "厚重" in yoshino_rule and "私服" in yoshino_rule
    isekai_rule = mcc.cast_outfit_rules(["ヰ世界情緒"])
    assert "公式" in isekai_rule and "日常" in isekai_rule
    rinze_rule = mcc.cast_outfit_rules(["杜野凛世"])
    assert "古典" in rinze_rule
    cg_who = mcc.band_who_text(mcc.CAST_CATALOG["imas_cg"], names=["依田芳乃"], count="all")
    assert "角色穿搭与气质守则" in cg_who and "依田芳乃" in cg_who

    # 天气/深夜/节日自动换装引导
    jst = ZoneInfo("Asia/Tokyo")
    xmas_note = art_refs.moment_wardrobe_note("冬·夜·晴朗微寒", at=datetime(2026, 12, 24, 21, 0, tzinfo=jst))
    assert "圣诞" in xmas_note and ("大衣" in xmas_note or "针织" in xmas_note)
    rain_night = art_refs.moment_wardrobe_note("冬·深夜·偏冷小雨", at=datetime(2026, 12, 8, 1, 30, tzinfo=jst))
    assert "透明伞" in rain_night and "居家针织" in rain_night

    # 18 款旧默认池（无 xilmo）与 11 款旧默认池均自动升级到最新 13 款精选池
    assert mac.clean_pool(list(mac._PREV_18_DEFAULT_POOL_SET)) == mac.DEFAULT_POOL
    assert mac.clean_pool(list(mac._PREV_11_DEFAULT_POOL_SET)) == mac.DEFAULT_POOL


@pytest.mark.asyncio(loop_scope="session")
async def test_song_art_20261208_taste_tags_defect_loop_and_vision_dna(pool, clean, settings):
    """回归（2026-12-08 正负向快标 + 畸形标注闭环 + 看实图进化私人美学 DNA）：
    1) POST /images/{id}/taste 清洗并持久化 taste_tags 与 defect_tags，单曲列表与画册均回传；
    2) 近期高频 defect_tags 与负向 taste_tags 自动聚合进入 recent_feedback_guard 与 build_taste_prompt；
    3) GET/POST /taste-dna 支持启停、编辑 summary 与 user_note；
    4) POST /taste-dna/analyze 真正读取高分/踩雷实图缩略图送视觉模型提炼 3 行 DNA，且保留用户亲笔 user_note。"""
    from hakoniwa import music_art_taste as art_taste
    from hakoniwa.brain import llm

    sealer = Sealer(settings.seal_key.get_secret_value())
    buf = io.BytesIO()
    Image.new("RGB", (640, 960), (220, 185, 165)).save(buf, format="PNG")
    png_bytes = buf.getvalue()
    h = {"Origin": settings.origin}

    seen_vision_requests: list[dict] = []

    def _vision_handler(req: httpx.Request) -> httpx.Response:
        payload = json.loads(req.content.decode("utf-8"))
        seen_vision_requests.append(payload)
        return httpx.Response(200, json={
            "choices": [{
                "message": {
                    "content": (
                        "光色与氛围：偏好通透暖光与干爽纸本笔触，雨夜人物面庞仍保持清澈。\n"
                        "穿搭与互动：偏好少女感轻古典私服与自然最优鞋袜，双人留出呼吸感空气距离。\n"
                        "近期避雷：避开大头短身、油腻反光与高危跨步手部扭曲。"
                    ),
                },
            }],
            "usage": {"prompt_tokens": 120, "completion_tokens": 60},
        })

    app = server.build_app(settings.model_copy(update={"dev_owner": True}))
    with TestClient(app, client=("127.0.0.1", 5000)) as tc:
        server.state.llm_transport = httpx.MockTransport(_vision_handler)

        async def _seed_and_cfg() -> tuple[int, int, int]:
            async with server.state.pool.acquire() as conn, conn.transaction():
                await llm.save_config(conn, sealer, {
                    "kind": "openai", "base_url": "https://gw.test/v1", "api_key": "sk-taste-test",
                    "model_deep": "gpt-6.2-sol", "model_fast": "gpt-6.2-sol", "model_song_art": "gpt-6.2-sol", "enabled": True,
                }, "owner")
                ids = []
                for idx in range(3):
                    wid, vid = await atelier.enqueue_work_version(
                        conn, sealer, title=f"快标样图{idx}", segments={"subject": "s"}, params={"style_key": "film"}, refs=[], actor="song_art",
                    )
                    img = await atelier.store_image(conn, png_bytes, actor="song_art", role="result", version_id=vid, sealer=sealer)
                    await conn.execute(
                        """INSERT INTO music_song_art (song_id, variant, album_id, title, artist, album, content_type, prompt, status, atelier_work_id, atelier_image_id)
                           VALUES ($1, 'song-auto', 'alb-taste', '样曲', '依田芳乃', '专辑', '', '', 'ready', $2, $3)""",
                        f"taste-s{idx}", wid, int(img["id"]),
                    )
                    ids.append(int(img["id"]))
                return ids[0], ids[1], ids[2]

        id_good, id_bad1, id_bad2 = tc.portal.call(_seed_and_cfg)

        # 1) 给高分图点正向快标、给两张踩雷图标负向快标与畸形标
        r_good = tc.post(
            f"/api/music/song-art/images/{id_good}/taste",
            json={"taste_tags": ["鞋袜戳", "画风绝", "画风绝", "无效标"], "rating": 5, "song_id": "taste-s0"},
            headers=h,
        )
        assert r_good.status_code == 200, r_good.text
        assert r_good.json()["taste_tags"] == ["画风绝", "鞋袜戳"]
        assert r_good.json()["rating"] == 5

        for iid, sid in ((id_bad1, "taste-s1"), (id_bad2, "taste-s2")):
            rb = tc.post(
                f"/api/music/song-art/images/{iid}/taste",
                json={"taste_tags": ["鞋袜违和"], "defect_tags": ["手/多指"], "rating": 2, "song_id": sid},
                headers=h,
            )
            assert rb.status_code == 200, rb.text

        # 单曲列表与画册均回传 taste_tags
        imgs = tc.get("/api/music/song-art/taste-s0/images", headers=h).json()["images"]
        assert imgs[0]["taste_tags"] == ["画风绝", "鞋袜戳"]
        gal = tc.get("/api/music/song-art/gallery", headers=h).json()
        by_id = {it["image_id"]: it for it in gal["items"]}
        assert by_id[id_good]["taste_tags"] == ["画风绝", "鞋袜戳"]

        # 2) 保存用户亲笔 user_note 并检查 build_taste_prompt 汇聚了高频 defect_tags + 负向 taste_tags
        r_set = tc.post(
            "/api/music/song-art/taste-dna",
            json={"enabled": True, "user_note": "日常私服优先，鞋袜走自然最优解"},
            headers=h,
        )
        assert r_set.status_code == 200 and r_set.json()["dna"]["user_note"] == "日常私服优先，鞋袜走自然最优解"

        async def _check_prompt() -> str:
            async with server.state.pool.acquire() as conn:
                return await art_taste.build_taste_prompt(conn)

        tp = tc.portal.call(_check_prompt)
        assert "日常私服优先，鞋袜走自然最优解" in tp
        assert "复杂交错手指" in tp and "避免生硬混搭" in tp

        # 3) 触发视觉看实图进化：必须真正发送 data:image/jpeg;base64 实图块，更新 summary 且保住 user_note
        r_ana = tc.post("/api/music/song-art/taste-dna/analyze", json={}, headers=h)
        assert r_ana.status_code == 200, r_ana.text
        ana = r_ana.json()
        assert ana["ok"] is True and ana["seen_images"] == 3
        assert ana["dna"]["source"] == "vision"
        assert "通透暖光" in ana["dna"]["summary"]
        assert ana["dna"]["user_note"] == "日常私服优先，鞋袜走自然最优解"
        assert len(seen_vision_requests) == 1
        user_content = seen_vision_requests[0]["messages"][-1]["content"]
        img_blocks = [b for b in user_content if isinstance(b, dict) and b.get("type") == "image_url"]
        assert len(img_blocks) == 3 and all(b["image_url"]["url"].startswith("data:image/jpeg;base64,") for b in img_blocks)

        # 4) GET /taste-dna 返回完整状态、标签表与样本数；仅改 user_note 且回传相同 summary 时不误把 source 改成 manual
        r_get = tc.get("/api/music/song-art/taste-dna", headers=h)
        assert r_get.status_code == 200
        gdata = r_get.json()
        assert gdata["ok"] is True and gdata["rated_count"] == 3
        assert "画风绝" in gdata["positive_tags"] and "鞋袜违和" in gdata["negative_tags"]
        assert gdata["dna"]["source"] == "vision"
        r_keep_src = tc.post(
            "/api/music/song-art/taste-dna",
            json={"summary": gdata["dna"]["summary"], "user_note": "光影跟随歌曲本身"},
            headers=h,
        )
        assert r_keep_src.status_code == 200 and r_keep_src.json()["dna"]["source"] == "vision"

        # 5) GET /starred 返回全量画风分布 style_stats
        r_st = tc.get("/api/music/song-art/starred", headers=h)
        assert r_st.status_code == 200
        stats = r_st.json()["style_stats"]
        assert stats["totals"]["active"] >= 3 and stats["totals"]["r5"] >= 1
        assert any(row["pool"] == "active" and row["total_active"] >= 1 for row in stats["rows"])


@pytest.mark.asyncio(loop_scope="session")
async def test_song_art_20261208_visual_presets_crud_and_proportion_override(pool, clean, settings):
    """回归（2026-12-08 自由画面参数与云端预设库）：
    1) GET /presets 返回 7 组完整参数（服装/袜子/鞋子/头身比/景别全身/视角/聚焦）与 5 套内置预设；
    2) POST /presets 支持切换内置预设、自由修改参数草稿、保存/删除自定义预设并持久化；
    3) 裸足 + 赤足自动合并为一条自然描写，头身比 5.5/6.5 同步替换 build_segments 锚点避免打架。"""
    from hakoniwa import music_art_presets as art_presets

    h = {"Origin": settings.origin}
    app = server.build_app(settings.model_copy(update={"dev_owner": True}))
    with TestClient(app, client=("127.0.0.1", 5000)) as tc:
        r0 = tc.get("/api/music/song-art/presets", headers=h)
        assert r0.status_code == 200, r0.text
        d0 = r0.json()
        assert d0["ok"] is True
        assert [c["key"] for c in d0["catalog"]] == ["outfit", "socks", "shoes", "proportion", "framing", "angle", "focus", "ref_mode"]
        assert len(d0["builtins"]) == 5
        assert d0["summary"] == "默认自动"

        # 切换到内置「居家赤足 · 暖光坐姿」
        r1 = tc.post("/api/music/song-art/presets", json={"action": "select", "preset_id": "preset_lounge_bare"}, headers=h)
        assert r1.status_code == 200 and r1.json()["effective_params"]["socks"] == "barefoot"
        assert r1.json()["effective_params"]["shoes"] == "barefoot"
        p_bare = art_presets.build_preset_prompt(r1.json()["effective_params"])
        assert "光脚不穿鞋袜" in p_bare and "不穿袜子" not in p_bare

        # 保存自定义预设（娇小 5.5 头身 + 完整全身 + 轻古典洋装 + 白花边短袜 + 玛丽珍）
        custom_params = {
            "outfit": "classic_dress",
            "socks": "frill_short",
            "shoes": "mary_jane",
            "proportion": "petite_55",
            "framing": "full_body",
            "angle": "high_angle",
            "focus": "feet_shoes",
        }
        r2 = tc.post(
            "/api/music/song-art/presets",
            json={"action": "save_custom", "name": "小巧古典全身", "params": custom_params},
            headers=h,
        )
        assert r2.status_code == 200, r2.text
        d2 = r2.json()
        assert d2["summary"] == "小巧古典全身"
        cid = d2["state"]["active_id"]
        assert cid.startswith("u_") and len(d2["state"]["custom"]) == 1
        assert {sh["key"] for sh in d2["shots"]} >= {"auto", "feet_low"}

        # 改了这套（加一句补充）→ 变成它的未存版本，能存回原名并带上补充
        r_note = tc.post("/api/music/song-art/presets",
                         json={"action": "update_draft", "params": custom_params, "note": "双马尾，坐在台阶上晃脚"}, headers=h)
        dn = r_note.json()
        assert dn["state"]["active_id"] == "custom_draft" and dn["state"]["based_on"] == cid
        assert dn["effective_note"] == "双马尾，坐在台阶上晃脚"
        r_back = tc.post("/api/music/song-art/presets",
                         json={"action": "save_custom", "preset_id": cid, "name": "小巧古典全身", "params": custom_params}, headers=h)
        db = r_back.json()
        assert db["state"]["active_id"] == cid and db["state"]["custom"][0]["note"] == "双马尾，坐在台阶上晃脚"
        assert db["effective_note"] == "双马尾，坐在台阶上晃脚"

        # 验证 build_segments 头身比联动覆盖（5.5 与 6.5 头身）
        board = {"summary": "庭院站姿", "subject": "少女站在庭院石阶上", "scene": "晴朗午后庭院", "camera": "微俯拍全身", "style": "", "style_key": "film"}
        seg55 = music_song_art.build_segments(subject="song", style="preset", board=board, proportion_key="petite_55")
        seg65 = music_song_art.build_segments(subject="song", style="preset", board=board, proportion_key="slender_65")
        assert "5.5 头身" in seg55["subject"] and "约 6 头身" not in seg55["subject"]
        assert "6.5 头身" in seg65["subject"] and "约 6 头身" not in seg65["subject"]

        # 回归（2026-12-08）：选了「鞋袜足部」画出来没聚焦——它只是分镜里一句软提示，被转述成「鞋袜齐全」。
        # 用户随后要求「在分镜设计的时候就穿进去」：镜头作为硬性条件单独交给分镜，生图段不再事后补焦点句。
        shot = art_presets.build_shot_directive({"angle": "low_angle", "focus": "feet_shoes"})
        assert shot.startswith("用户指定的镜头（硬性要求") and "脚踝与鞋袜" in shot and "微仰拍" in shot and "。。" not in shot
        assert art_presets.build_shot_directive({"focus": "auto"}) == ""
        assert "camera" not in art_presets.build_preset_prompt({"focus": "feet_shoes", "framing": "full_body"})
        seg_board = music_song_art.build_segments(subject="song", style="preset", board=board)
        assert seg_board["light"] == "微俯拍全身"
        # 「不穿鞋」配袜子 = 只穿袜子，不再同时要求穿袜和赤足
        feet = art_presets.build_preset_prompt({"socks": "loose_socks", "shoes": "barefoot"})
        assert "只穿着袜子" in feet and "赤足" not in feet
        assert "另外：双马尾" in art_presets.build_preset_prompt({}, "双马尾")

        # 删除自定义预设后自动回退到默认自动；再验证参考图三档（智能弱参考 / 不挂参考图 / 全身强还原）切换与局部草稿合并保留
        r3 = tc.post("/api/music/song-art/presets", json={"action": "delete_custom", "preset_id": cid}, headers=h)
        assert r3.status_code == 200 and r3.json()["state"]["active_id"] == "preset_auto"
        assert r3.json()["state"]["custom"] == []
        assert art_presets.build_preset_prompt(r3.json()["effective_params"]) == ""
        assert r3.json()["effective_params"]["ref_mode"] == "auto"

        r_noref = tc.post("/api/music/song-art/presets", json={"action": "update_draft", "params": {"ref_mode": "none"}}, headers=h)
        assert r_noref.status_code == 200 and r_noref.json()["effective_params"]["ref_mode"] == "none"
        assert r_noref.json()["summary"] == "不挂参考图"
        # 旧客户端局部提交未含 ref_mode 时仍保留已选的 ref_mode
        r_partial = tc.post("/api/music/song-art/presets", json={"action": "update_draft", "params": {"outfit": "winter_coat"}}, headers=h)
        assert r_partial.status_code == 200 and r_partial.json()["effective_params"]["ref_mode"] == "none"
        assert r_partial.json()["effective_params"]["outfit"] == "winter_coat"


@pytest.mark.asyncio
async def test_key_auth_middleware_returns_404_for_non_mcp_unknown_paths():
    """非 /mcp 未知路径不得落入 MCP Bearer 401 兜底，必须返回 404，防止 iOS/前端访问未上线路由误判掉登录。"""
    from hakoniwa import mcp_tools

    async def dummy_app(scope, receive, send):
        raise AssertionError("unauthenticated request should not reach inner app")

    mw = mcp_tools.KeyAuthMiddleware(dummy_app)

    async def call_asgi(path: str) -> tuple[int, dict[str, str], bytes]:
        events: list[dict] = []

        async def receive():
            return {"type": "http.request", "body": b"", "more_body": False}

        async def send(message):
            events.append(message)

        scope = {
            "type": "http",
            "http_version": "1.1",
            "method": "GET",
            "scheme": "https",
            "path": path,
            "raw_path": path.encode("ascii"),
            "query_string": b"",
            "headers": [],
            "client": ("127.0.0.1", 5000),
            "server": ("testserver", 443),
        }
        await mw(scope, receive, send)
        start = next(e for e in events if e["type"] == "http.response.start")
        hdrs = {k.decode().lower(): v.decode() for k, v in start.get("headers", [])}
        body = b"".join(e.get("body", b"") for e in events if e["type"] == "http.response.body")
        return start["status"], hdrs, body

    st_unknown, hdrs_unknown, _ = await call_asgi("/api/music/song-art/nonexistent-future-endpoint")
    assert st_unknown == 404
    assert "www-authenticate" not in hdrs_unknown

    st_mcp, hdrs_mcp, _ = await call_asgi("/mcp")
    assert st_mcp == 401
    assert "bearer" in hdrs_mcp.get("www-authenticate", "").lower()


def test_miroir_hair_survives_portrait_only_reference():
    """日常换装裁掉发尾后，送画桌的两人外貌仍要和完整设定图相符。"""
    names = ["久川凪", "久川颯"]
    board = {"summary": "回家", "subject": "久川凪与久川颯沿河散步", "scene": "河岸", "camera": "中景", "style_key": "film"}
    subject = music_song_art.build_segments(
        subject="imas_cg", member_names=names, cast_count="all", style="preset", board=board,
        attach_official=True, official_names=names,
    )["subject"]
    nagi = subject.split("久川凪（", 1)[1].split("）", 1)[0]
    hayate = subject.split("久川颯（", 1)[1].split("）", 1)[0]
    assert "短发" not in nagi and "双马尾" in nagi and "腰" in nagi
    assert "长发" in hayate and "辫" in hayate and "双马尾" not in hayate


def test_song_art_20261211_canonical_refs_u149_proportions_and_taste_decollapse():
    """回归（2026-12-11 参考图源头净化 + U149/百合子/桃子体型分级头身比 + taste_dna 防坍缩）：
    1) 34 张本地纯净全身设定图（含 U149 / 蔚蓝档案 / 少女终末旅行官图原件与比例校准设定图）全部存在且哈希缓存键生效；
    2) 橘ありす、櫻井桃華直连 U149 动画官网全身私服立绘，百万现场与本家直连百万动画官网全身私服立绘，福丸小糸发色瞳色纠偏且杏奈/桃子去舞台发饰锁词；
    3) 头身比选 auto 时，双葉杏/櫻井桃華/周防桃子等娇小角色自动走 ~5.2 头身锚点（不强拉 6 头身），杏×きらり同框保留真实身高差，百合子/久川凪等普通少女保持约 6 头身；
    4) 混搭模式透传 ROLE_OUTFIT_RULES，taste_dna 视觉摘要自动剥离锁死灰蓝低饱和/禁满幅橙光/右侧三分之一/荷叶领背带裙的坍缩句。"""
    from hakoniwa import music_art_catalog as mac, music_art_taste as art_taste, music_cast_catalog as mcc

    assert len(mcc.CANONICAL_REF_FILES) == 34
    for key, fname in mcc.CANONICAL_REF_FILES.items():
        url = mcc.OFFICIAL_ART.get(key, "")
        assert url.startswith("https://"), f"{key} 缺少 OFFICIAL_ART URL"
        raw = mcc.canonical_sheet_bytes_for_url(url)
        assert raw is not None and len(raw) > 5000, f"{key} -> {fname} 本地设定图缺失或损坏"
        assert "#canonical=" in mcc.canonical_cache_url(url)

    assert "u149_anime/assets/images/common/character/chara_img_1.png" in mcc.OFFICIAL_ART[("アイドルマスター シンデレラガールズ", "橘ありす")]
    assert "u149_anime/assets/images/common/character/chara_img_2.png" in mcc.OFFICIAL_ART[("アイドルマスター シンデレラガールズ", "櫻井桃華")]
    assert "millionlive-anime.idolmaster-official.jp" in mcc.OFFICIAL_ART[("アイドルマスター ミリオンライブ！", "望月杏奈")]

    koito_role = next(r for r in mcc.CAST_CATALOG["imas_sc"].roles if r.ja == "福丸小糸")
    assert "深紫绀色" in koito_role.look and "莓紫红" in koito_role.look and "灰棕色" not in koito_role.look
    anna_role = next(r for r in mcc.CAST_CATALOG["imas_ml"].roles if r.ja == "望月杏奈")
    assert "小呆毛" in anna_role.look and "配侧发饰" not in anna_role.look

    # 头身比 auto 按角色体型自动分级
    board_anzu = {"summary": "午后偷懒", "subject": "双葉杏站在窗边打哈欠，穿立绘里的原版服装", "scene": "午后房间", "camera": "平视全身", "style_key": "film"}
    seg_anzu = music_song_art.build_segments(
        subject="imas_cg", member_names=["双葉杏"], style="preset", board=board_anzu, attach_official=True, official_names=["双葉杏"],
    )
    assert "约 5.2 头身" in seg_anzu["subject"] and "约 6 头身纤细" not in seg_anzu["subject"]

    board_ankira = {"summary": "双人同行", "subject": "双葉杏与諸星きらり并肩走在商店街", "scene": "傍晚商店街", "camera": "平视全身", "style_key": "film"}
    seg_ankira = music_song_art.build_segments(
        subject="imas_cg", member_names=["双葉杏", "諸星きらり"], style="preset", board=board_ankira,
        attach_official=True, official_names=["双葉杏", "諸星きらり"],
    )
    assert "身高差自然分明" in seg_ankira["subject"]

    board_yuriko = {"summary": "书店窗边", "subject": "七尾百合子在书架前翻书", "scene": "午后旧书店", "camera": "平视全身", "style_key": "film"}
    seg_yuriko = music_song_art.build_segments(
        subject="imas_ml", member_names=["七尾百合子"], style="preset", board=board_yuriko, attach_official=True, official_names=["七尾百合子"],
    )
    assert mac.ANIME_PROPORTION_ZH in seg_yuriko["subject"]

    # 手动指定头身比时优先服从手动值
    seg_override = music_song_art.build_segments(
        subject="imas_cg", member_names=["双葉杏"], style="preset", board=board_anzu, proportion_key="slender_65",
    )
    assert "6.5 头身" in seg_override["subject"]

    # 混搭模式透传穿搭守则
    mix_prompt = mcc.mix_who_text({"imas_ml": ["望月杏奈"], "imas_cg": ["双葉杏"]}, count="all")
    assert "兔耳礼帽" in mix_prompt and "139cm" in mix_prompt

    # taste_dna 坍缩清洗（覆盖 source='manual' 误标场景与历史标题别名，且不篡改未变动的 vision source）
    collapsed = (
        "色彩与光影偏好：主色是灰蓝、米白，低饱和，不用满幅橙光；人物在画面右侧三分之一，左侧留白。\n"
        "穿搭与互动：偏好荷叶领泡泡袖衬衫配背带百褶裙与白花边短袜配玛丽珍。\n"
        "近期避雷：手脚落点清晰自然，严防手指粘连与塑料油光。"
    )
    healed = art_taste.sanitize_vision_summary(collapsed)
    assert "满幅橙光" not in healed and "三分之一" not in healed and "荷叶领" not in healed and "灰蓝" not in healed
    assert "手脚落点清晰自然" in healed
    cleaned_manual = art_taste._clean_dna_doc({"source": "manual", "summary": collapsed, "user_note": "保留我的亲笔备注"})
    assert "灰蓝" not in cleaned_manual["summary"] and "满幅橙光" not in cleaned_manual["summary"]
    assert cleaned_manual["user_note"] == "保留我的亲笔备注"

    # ROLE_OUTFIT_RULES 不诱导偷懒照搬原立绘衣服，Role.look 不含触发上游安全误拦的 11岁/12岁字眼
    for rname, rule in mcc.ROLE_OUTFIT_RULES.items():
        assert "可直接沿用" not in rule and "可直接写「穿立绘里的原版服装」" not in rule, f"{rname} 仍诱导偷懒照搬原立绘衣服"
    for w in mcc.CAST_CATALOG.values():
        for r in w.roles:
            assert "11岁" not in r.look and "12岁" not in r.look, f"{r.ja} look 含易误触审核字眼"

    # 三档参考图模式（智能弱参考 auto / 不挂参考图 none / 全身强还原 high）与头肩五官裁切验证
    import io
    from PIL import Image
    from hakoniwa import atelier, music_art_presets as art_presets

    keep_auto, prm_auto = art_presets.resolve_ref_execution("auto", outfit_key="auto", board_subject="穿秋日灯芯绒外套", has_refs=True)
    assert keep_auto is True and prm_auto == {"input_fidelity": "low", "ref_crop": "head"}
    keep_orig, prm_orig = art_presets.resolve_ref_execution("auto", outfit_key="original", board_subject="穿立绘里的原版服装", has_refs=True)
    assert keep_orig is True and prm_orig == {"input_fidelity": "high"}
    keep_none, prm_none = art_presets.resolve_ref_execution("none", outfit_key="auto", board_subject="穿冬日大衣", has_refs=True)
    assert keep_none is False and prm_none == {}
    keep_high, prm_high = art_presets.resolve_ref_execution("high", outfit_key="auto", board_subject="穿冬日大衣", has_refs=True)
    assert keep_high is True and prm_high == {"input_fidelity": "high"}

    # 真实全身设定图裁切为 768x768 白底头肩肖像（去除下半身裙装站姿），横幅图保持原样不误裁
    mika_raw = mcc.canonical_sheet_bytes_for_url(mcc.OFFICIAL_ART[("ブルーアーカイブ", "聖園ミカ")])
    assert mika_raw is not None
    cropped_bytes, cropped_mime = atelier.crop_head_portrait_ref(mika_raw, "image/webp")
    assert cropped_mime == "image/png" and cropped_bytes != mika_raw
    with Image.open(io.BytesIO(cropped_bytes)) as cim:
        assert cim.size == (768, 768)
    wide_buf = io.BytesIO()
    Image.new("RGB", (600, 400), (120, 140, 180)).save(wide_buf, format="JPEG")
    wide_raw = wide_buf.getvalue()
    assert atelier.crop_head_portrait_ref(wide_raw, "image/jpeg") == (wide_raw, "image/jpeg")


@pytest.mark.asyncio(loop_scope="session")
async def test_song_art_20261211_medium_quality_fast_storyboard_and_noref_short_circuit(pool, clean, settings, monkeypatch):
    """2026-12-11 曲绘提速回归：
    1) 曲绘与故事曲绘默认 quality='medium'（消除 high 档高频 5146 token 4× 自检重画）；
    2) 分镜调用传 reasoning_effort='low'（不支持的模型自动降级重试），工具轮次收紧为 2 轮；
    3) _drawing_material 已查过无歌词时不再提示补查 get_lyrics、工具也不重复二次外网拉取；
    4) 单张 ref_mode='none' 时 storyboard 不收外部立绘 URL、入队前不下载外部参考图。
    """
    from types import SimpleNamespace
    from hakoniwa import music_art_ideas, music_art_presets as art_presets, music_art_story

    assert music_song_art.SONG_ART_QUALITY == "medium"
    assert music_song_art.MAX_TOOL_ROUNDS == 3
    assert atelier.PARALLEL == 6

    _, story_params = music_art_story.compose_story_segments(
        scene={"scene_no": 1, "subject": "少女在窗边微笑", "scene": "午后教室", "camera": "16:10中景暖光"},
        style_key="film",
        orientation="landscape",
        cast_names=[],
        has_anchor=False,
        dialogue_mode="silent",
    )
    assert story_params["quality"] == "medium"

    # 已核查无歌词时，batch_prompt 不再诱导二次调用 get_lyrics，_run_board_tool 也直接秒回不二次外网超时
    slots = [{"who": "画角色", "deck_hint": "", "allow_refs": False, "style_key": "film", "choices": ("film",)}]
    bp_unchecked = "\n".join(music_art_ideas.batch_prompt(slots, ["这首歌"], {"lyrics": ""}))
    bp_checked = "\n".join(music_art_ideas.batch_prompt(slots, ["这首歌"], {"lyrics": "", "lyrics_checked": "1"}))
    assert "get_lyrics" in bp_unchecked and "get_lyrics" not in bp_checked

    live_calls = 0

    async def fake_live_lyrics(_st, _sid):
        nonlocal live_calls
        live_calls += 1
        return ""

    monkeypatch.setattr(music_song_art, "_fetch_live_lyrics", fake_live_lyrics)
    dummy_st = SimpleNamespace(pool=pool, sealer=Sealer(settings.seal_key.get_secret_value()))
    res_skip = await music_song_art._run_board_tool(
        dummy_st, "get_lyrics", {}, song_id="no-lyr-1", title="T", artist="A", album="B", lyrics_checked=True,
    )
    assert res_skip == {"lyrics": "", "source": "none"} and live_calls == 0

    # 单张 ref_mode='none' 时：分镜传 reasoning_effort='low'、剥离模型乱给的 refs URL、且零图片下载直达 medium 生图
    seen_chat_bodies: list[dict] = []
    seen_gen_bodies: list[dict] = []
    ref_downloads: list[str] = []
    png_out = _image("PNG", (180, 210, 230))

    def fast_handler(req: httpx.Request) -> httpx.Response:
        if req.url.path.endswith("/chat/completions"):
            body = json.loads(req.content.decode())
            seen_chat_bodies.append(body)
            doc = {
                "summary": "海边黄昏",
                "subject": "少女迎着海风走过木栈道",
                "scene": "暮色海岸与碎光水面",
                "camera": "16:10 中全景逆光",
                "style": "胶片水彩",
                "refs": [{"source": "url", "url": "https://art.test/should_not_download.png", "role_note": "不应下载"}],
            }
            return httpx.Response(200, json={
                "choices": [{"message": {"role": "assistant", "content": json.dumps(doc, ensure_ascii=False)}, "finish_reason": "stop"}],
                "usage": {"prompt_tokens": 30, "completion_tokens": 40},
            })
        if req.url.path.endswith("/images/generations"):
            body = json.loads(req.content.decode())
            seen_gen_bodies.append(body)
            return httpx.Response(200, json={
                "data": [{"b64_json": base64.b64encode(png_out).decode()}],
                "usage": {"input_tokens": 20, "output_tokens": 1287},
            })
        return httpx.Response(404)

    def forbidden_web_fetch(req: httpx.Request) -> httpx.Response:
        ref_downloads.append(str(req.url))
        return httpx.Response(200, content=png_out, headers={"content-type": "image/png"})

    monkeypatch.setattr(server.state, "llm_transport", httpx.MockTransport(fast_handler), raising=False)
    monkeypatch.setattr(atelier, "_fetch_transport", httpx.MockTransport(forbidden_web_fetch))
    monkeypatch.setattr(atelier, "_worker", {"loop": None, "tasks": set()})
    h = {"Origin": settings.origin}
    app = server.build_app(settings.model_copy(update={"dev_owner": True}))
    with TestClient(app, client=("127.0.0.1", 5000)) as tc:
        tc.post("/api/butler/config", json={
            "api_key": f"sk-fast-{SECRET_MARK}", "base_url": "https://gw.test/v1",
            "model_deep": "gpt-6.2-sol", "model_fast": "gpt-6.2-sol", "model_image": "gpt-image-2.6", "enabled": True,
        }, headers=h)
        r_draft = tc.post("/api/music/song-art/presets", json={"action": "update_draft", "params": {"ref_mode": "none"}}, headers=h)
        assert r_draft.status_code == 200 and r_draft.json()["effective_params"]["ref_mode"] == "none"
        r = tc.post("/api/music/song-art", json={
            "song_id": "fast-noref-1", "title": "Best FriendS", "artist": "スズ", "album": "Single",
        }, headers=h)
        assert r.status_code == 200
        done = _poll_until_done(tc, "fast-noref-1", "song-auto", h)
        assert done["mode"] == "art" and done["generated"] is True, done
    assert seen_chat_bodies and seen_chat_bodies[0].get("reasoning_effort") == "low"
    assert seen_gen_bodies and seen_gen_bodies[0].get("quality") == "medium"
    assert ref_downloads == []









def test_composition_rotation_selection_and_constraints():
    forms = music_song_art.forms
    cfg = dict(forms.DEFAULT, enabled=True)
    assert forms.order(cfg, [], "", 4) == ["cinema", "time", "detail", "shadow"]
    assert forms.order(cfg, ["time", "cinema"], "", 1) == ["detail"]
    assert forms.order(cfg, ["time", "cinema", "detail"], "", 1) == ["shadow"]
    assert forms.order(dict(cfg, stars=[]), [], "cinema", 1) == ["time"]
    assert forms.order(dict(cfg, pool=["shadow"], stars=[]), [], "", 3) == ["shadow"] * 3
    assert forms.fit(forms.slot({"art_form":"shadow"}), {}, "scenery")["key"] == "shadow"
    with pytest.raises(music_song_art.BoardError, match="全身"):
        forms.fit(forms.slot({"art_form":"detail"}), {"ref_mode":"high"}, "cast")
    with pytest.raises(music_song_art.BoardError):
        forms.finish(dict(strategy="rotate", key="time", pool=["time"]), {"form":"place","skip":"不合"}, "x")
    assert music_song_art.art_taste.normalize_taste_tags(["瞬间抓得好", "画面太满"]) == ["瞬间抓得好", "画面太满"]


@pytest.mark.asyncio(loop_scope="session")
async def test_rotation_saved_one_shot_duplicate_and_resume_nine(pool, clean, settings, monkeypatch):
    import asyncio
    art = music_song_art
    secret = f"sk-image-{SECRET_MARK}"
    png = _image("PNG", (20, 120, 200))
    gw = _Gateway(secret, png)
    gw.set_png(png)
    gw.mode = "plain"
    story = _DirectStory(gw)
    root = "/api/music/song-art"
    cfg = dict(art.forms.DEFAULT, enabled=True)
    slots_seen = []
    async def ideas(*args, slots, **kwargs):
        slots_seen.append(slots)
        if len(slots_seen) == 1:
            await asyncio.Future()
        return await _mock_batch_ideas(*args, slots=slots, **kwargs)
    monkeypatch.setattr(art, "batch_ideas", ideas)
    with TestClient(_boot_direct(monkeypatch, settings, story), client=("127.0.0.1", 5000)) as tc:
        h = _save_gateway(tc, settings, secret)
        def post(path, data):
            return tc.post(root+path, json=data, headers=h).json()
        assert not post("/settings", {"form_rotation":dict(cfg,pool=[])})["ok"]
        assert post("/settings", {"form_rotation":cfg})["form_rotation"] == cfg
        assert post("/settings", {"moment":False})["form_rotation"] == cfg
        base = {"title":"Test", "artist":"Indies"}
        for sid, expected in [("fav-first", "电影一帧"), ("fav-second","时间叠影")]:
            assert post("",dict(base,song_id=sid,auto=True))["mode"]=="wait"
            assert _poll_until_done(tc,sid,"song-auto",h)["mode"]=="art"
            rows=tc.get(root+"/"+sid+"/images",headers=h).json()["images"]
            assert len(rows)==1 and rows[0]["form_label"]=="轮换 → "+expected
        batch = dict(base,song_id="nine",client_token="opt-nine-rotation",count=9,styles=["pencil"])
        assert post("/batch",batch)["started"] == 9
        assert post("/batch",batch)["started"] == 0
        async def interrupt():
            for _ in range(250):
                if slots_seen:
                    break
                await asyncio.sleep(.02)
            assert len(slots_seen[0]) == 9
            task=art._TASKS[("nine","song-preset.pencil")]
            task.cancel()
            await asyncio.gather(task,return_exceptions=True)
        tc.portal.call(interrupt)
        post("/settings", {"form_rotation":dict(cfg,enabled=False)})
        assert tc.portal.call(art.resume_pending,server.state)==1
        for _ in range(400):
            state=tc.get(root+"/nine/images",headers=h).json()
            if len(state["images"])==9:
                break
            time.sleep(.025)
        assert len(state["images"])==9, state
        assert {row["form_label"] for row in state["images"]}=={"轮换 → "+art.forms.NAMES[k] for k in cfg["pool"]}
        assert slots_seen[0]==slots_seen[1]
        assert post("/batch",batch)["started"]==0
        assert tc.portal.call(art.resume_pending,server.state)==0


@pytest.mark.asyncio(loop_scope="session")
async def test_parallel_form_reservations_release_on_failure(pool, clean):
    import asyncio
    art = music_song_art
    cfg = dict(art.forms.DEFAULT, enabled=True)

    async def claim(sid):
        prefs = dict(form_rotation=cfg)
        async with pool.acquire() as conn, conn.transaction():
            await conn.execute("SELECT pg_advisory_xact_lock($1)", art._LOCK_KEY)
            await art.forms.reserve(conn, prefs, sid, 1, "diff")
            await conn.execute(
                """INSERT INTO music_song_art(song_id, variant, title, status, cast_plan)
                   VALUES($1, 'song-auto', 'test', 'pending', $2)""", sid, art.draw_plan_context(prefs, sid),
            )
        return prefs["form_plan"]["keys"][0]

    keys = await asyncio.gather(claim("rotation-a"), claim("rotation-b"))
    assert set(keys) == {"cinema", "time"}
    async with pool.acquire() as conn:
        await conn.execute("UPDATE music_song_art SET status='failed' WHERE song_id='rotation-b'")
    assert await claim("rotation-c") == keys[1]
    async with pool.acquire() as conn, conn.transaction():
        prefs = dict(form_rotation=cfg)
        await art.forms.reserve(conn, prefs, "rotation-d", 3, "diff")
        assert prefs["form_plan"]["keys"][0] == "detail"
        assert len(set(prefs["form_plan"]["keys"])) == 3
        await art.forms.reserve(conn, prefs, "rotation-d", 9, "same")
        assert len(prefs["form_plan"]["ids"]) == 1


def test_legacy_visual_direction_still_reaches_the_canvas():
    import json
    art = music_song_art
    data = dict(form="shadow", language="绘本跨页", lead="光影", layout="对角线留空",
                focus="影子擦过墙面", basis="节拍依据", skip="", subject="一片灯影",
                summary="灯影", scene="墙角", camera="远景")
    board = art.parse_board(json.dumps(data), style="preset")
    slot = dict(form_options="shadow", style_key="film", allow_refs=False, choices=(), who="", deck_hint="")
    for count in (3, 4):
        slots = [slot] * count
        prompt = art.ideas.batch_prompt(slots, [], {})[-1]
        assert all(f'"{k}"' not in prompt for k in ("language", "lead", "layout", "focus"))
        entry = data if count == 3 else dict(data, idea="灯影", subject="")
        shot = art.ideas.parse_batch({"ideas": [entry] * count}, slots)["ideas"][0]
        assert ("board" in shot) == (count == 3)
        expanded = art.forms.expand({}, "shadow", "open", shot)
        for k in ("language", "lead", "layout", "focus"):
            assert board[k] == shot[k] == data[k]
            assert shot[k] in art._form_system(expanded)
    segs = art.build_segments(subject="open", style="preset", board=board)
    assert segs["subject"].startswith("绘本跨页。光影。对角线留空。影子擦过墙面")
    assert "节拍依据" not in atelier.compose_prompt(segs)
    classic = art.build_segments(subject="song", style="preset", board=dict(board, form="classic"))
    assert "绘本跨页" not in atelier.compose_prompt(classic)


@pytest.mark.asyncio(loop_scope="session")
async def test_music_visual_direction_recent_layouts(pool, clean, settings):
    import json
    art = music_song_art
    sealer = Sealer(settings.seal_key.get_secret_value())
    async with pool.acquire() as conn:
        wid = await conn.fetchval("INSERT INTO atelier_works (title,author) VALUES ('test','song_art') RETURNING id")
        for notes, done in [("invalid", True), (dict(focus="旧画"), True),
                            (dict(language="装帧", lead="空间", layout="环形", focus="旧车站"), True),
                            (dict(language="海报", layout="折线"), False)]:
            sealed = sealer.seal(json.dumps(notes))
            vid = await conn.fetchval("""INSERT INTO atelier_versions (work_id,params,segments)
                VALUES ($1,$2,'{}') RETURNING id""", wid, {"composition": {"notes": sealed}})
            if done:
                await conn.execute("""INSERT INTO atelier_images (version_id,role,content_type)
                    VALUES ($1,'result','image/png')""", vid)
        layout = (await art.selection.history(conn, sealer, personalize=True)).layouts
        assert layout == "装帧 / 空间 / 环形"
        assert layout in art._form_system(dict(art_form="shadow", recent_layouts=layout))
        assert layout not in art._form_system(dict(art_form="classic", recent_layouts=layout))


def test_graphic_forms_are_opt_in_and_reach_the_canvas():
    art = music_song_art
    forms = art.forms
    keys = ["poster", "gesture", "snapshot", "mv"]
    cfg = forms.normalize(dict(enabled=True, pool=keys, stars=[]))
    assert forms.order(cfg, [], "", len(keys)) == keys
    assert not set(keys).intersection(forms.slot({"art_form": "interpret"})["pool"])
    assert not set(keys).intersection(forms.DEFAULT["pool"])
    for i, key in enumerate(keys):
        turn = forms.slot({"form_plan": dict(keys=keys, config=cfg, ids=keys)}, i)
        options = forms.options(turn)
        assert art.ART_FORMS[key] in options
        assert all(art.ART_FORMS[k] not in options for k in keys if k != key)
        result = forms.finish(turn, {"form": key}, "song")
        assert forms.label({"composition": result}) == "轮换 → " + forms.NAMES[key]
        material = {}
        forms.material_for(material, {"subject": "scenery", "art_form": key}, None)
        assert art.ART_FORMS[key] in art._form_system(material)
        segs = art.build_segments(subject="scenery", style="preset", board=dict(form=key, subject="河流"))
        assert art.ART_FORMS[key] in segs["scene"]
        assert "任何人物" in segs["avoid"]


def test_creation_params_formatting_and_look_record():
    from hakoniwa import music_art_presets as art_presets, music_song_art_view as view

    rec = art_presets.compact_look_record(
        {"outfit": "casual", "socks": "auto", "framing": "full_body", "ref_mode": "high"},
        note="窗边逆光",
    )
    assert rec == {"outfit": "casual", "framing": "full_body", "ref_mode": "high", "note": "窗边逆光"}
    assert art_presets.compact_look_record({"outfit": "auto"}, note="") == {}

    params = view.build_creation_params(
        {"look": rec, "postprocess": "film"},
        variant="song-preset.bonnard",
        style_label="色粉斑驳点彩",
        form_label="轮换 → 电影定格",
        width=1536,
        height=1024,
        orientation="landscape",
        idea_cast={"kessoku": ["伊地知虹夏"]},
    )
    by_key = {p["key"]: (p["label"], p["value"]) for p in params}
    assert by_key["form"] == ("曲绘模式", "轮换 → 电影定格")
    assert by_key["style"] == ("画风", "色粉斑驳点彩")
    assert by_key["subject"][0] == "主体"
    assert "伊地知虹夏" in by_key["cast"][1]
    assert by_key["look.outfit"] == ("服装", "日常私服")
    assert by_key["look.framing"] == ("景别/全身", "完整全身")
    assert by_key["look.ref_mode"] == ("参考图", "全身强还原")
    assert by_key["look.note"] == ("画面备注", "窗边逆光")
    assert by_key["size"] == ("画幅", "1536 × 1024（横屏）")
    assert by_key["postprocess"] == ("质感后期", "胶片颗粒")

    auto_params = view.build_creation_params({"look": {}}, variant="scenery-preset.film", width=1024, height=1536, orientation="portrait")
    assert any(p["key"] == "look.preset" and p["value"] == "全部自动" for p in auto_params)

    legacy_params = view.build_creation_params({"input_fidelity": "high"}, variant="song-preset.film")
    assert any(p["key"] == "look.ref_mode" and p["value"] == "全身强还原" for p in legacy_params)

