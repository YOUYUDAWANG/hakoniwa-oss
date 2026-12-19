"""新空间听歌页带曲库点一遍（2026-11-12）：听歌页重做成两种待法——清爽（歌词 + 唱机舱）和曲库（左栏 + 内容 + 播放条），
右栏歌词 / 接下来 / 虹夏，每首歌有菜单。这里用 test_music 的假网关起一个真服务，让 tests/space_music_sweep.mjs 在真浏览器里点一遍：
两种待法来回切、进专辑放歌、右栏三个页签、歌曲菜单、各页、搜索、记住上次待的那种。"""

from __future__ import annotations

import asyncio
import json
import os
import shutil
import socket
from pathlib import Path

import httpx
import pytest
import uvicorn

from fakes import FakeNenrin
from hakoniwa import http_core, music, nenrin, server
from test_music import PASSWORD, FakeGateway

SWEEP = Path(__file__).parent / "space_music_sweep.mjs"
STAGE = Path(__file__).resolve().parent.parent / "hakoniwa" / "static" / "space" / "music-stage-view.js"
from browser_env import HAVE_BROWSER, needs_browser
pytestmark = pytest.mark.filterwarnings("ignore:The HMAC key is")


def test_her_pick_tag_does_not_share_a_class_with_the_lyrics_picker():
    """「虹夏挑的」小标签和「换一份歌词」面板原来都叫 spm-pick，样式互相串：面板被套上标签的琥珀底和 999px 圆角（一大块黄），
    标签被面板的 flex: 1 拉成一长条（2026-11-17 线上）。两处不能同名；标签还是那颗不撑开的小胶囊，面板没有底、没有圆角。"""
    import re
    parts = (STAGE.parent / "music-parts.js").read_text(encoding="utf-8")
    css = (STAGE.parent / "space-music.css").read_text(encoding="utf-8")
    tag = re.search(r"el\('span', \{ class: '([\w-]+)', hidden: true \}, '推荐选曲'\)", parts).group(1)
    picker = re.search(r"el\('div', \{ class: '([\w-]+)', hidden: true, role: 'region', 'aria-label': '换一份歌词' \}", parts).group(1)
    assert tag != picker
    tag_rules = re.findall(rf"^[^\n{{}}]*\.{re.escape(tag)} \{{([^}}]*)\}}", css, flags=re.M)
    assert len(tag_rules) == 1 and "999px" in tag_rules[0] and "flex: none" in tag_rules[0]
    picker_rules = re.findall(rf"^[^\n{{}}]*\.{re.escape(picker)} \{{([^}}]*)\}}", css, flags=re.M)
    assert picker_rules, "面板自己的规则还在"
    for rule in picker_rules:
        assert "999px" not in rule and "accent-soft" not in rule


def test_blurred_lyric_rows_are_promoted_to_their_own_layer():
    """歌词里正在唱的前后几行带虚化（filter: blur）。这些行不各自成层时，WebKit（Safari、Mac 外壳）会在行里那颗
    缩到 0.95、带文字阴影的按钮的阴影右缘多画一列品红像素：行右边一条紫色竖线，静止时也在（2026-11-17 线上，Mac 外壳实机）。
    实机对比十几种写法：去掉虚化、文字阴影、缩放任何一样，或者让行成层（will-change），都不再出现。虚化还在的时候，成层这一条不能丢。"""
    import re
    css = (STAGE.parent / "space-music.css").read_text(encoding="utf-8")
    blurred = re.findall(r"^\.sp-lyrics-scroller\.is-synced \.sp-lyric-row\[data-d=[^{]*\{[^}]*filter:\s*blur\(", css, flags=re.M)
    if not blurred:
        return      # 近行不再虚化了，就没有这个问题
    layer = re.search(r"^\.sp-lyrics-scroller\.is-synced \.sp-lyric-row\[data-d\]\s*\{([^}]*)\}", css, flags=re.M)
    assert layer and re.search(r"will-change:[^;]*\bfilter\b", layer.group(1)), "带虚化的歌词行要各自成层（will-change 里有 filter）"


def test_escape_on_music_closes_one_layer_before_leaving():
    """听歌页 Esc 仍是菜单 → 右栏 → 回清爽。收掉一层就停，不把这一下交给外壳去换页。"""
    stage = STAGE.read_text(encoding="utf-8")
    body = stage.split("if (e.key === 'Escape') {", 1)[1].split("if (typing) return;", 1)[0]
    assert body.index("songMenuOpen()") < body.index("dialog[open]")
    assert body.index("dialog[open]") < body.index("is-chat-summoned")
    assert body.index("is-chat-summoned") < body.index("stageLyrics.isCalibrating()")
    assert body.index("stageLyrics.isCalibrating()") < body.index("right.closeCalibration()")
    assert body.index("right.closeCalibration()") < body.index("right.isOpen()")
    assert body.index("right.isOpen()") < body.index("setMode('clean')")
    assert "if (consumed) e.stopPropagation();" in body


@pytest.mark.skip(reason="Wave 41 retired #/space/music from main space-shell into standalone music app")
@needs_browser
@pytest.mark.asyncio(loop_scope="session")
async def test_listening_page_with_a_library(pool, clean, settings, monkeypatch):
    gw = FakeGateway()
    music._INTERNAL.clear()
    music._INTERNAL.update(at=0.0, value=None)
    fake = FakeNenrin()
    real = nenrin.NenrinClient
    monkeypatch.setattr(server, "NenrinClient", lambda s: real(s, transport=httpx.MockTransport(fake.handler)))
    monkeypatch.setattr(server.state, "music_transport", httpx.MockTransport(gw.handler), raising=False)
    # space_music_sweep.mjs 通过 performance resource 查找 os-music.js 同源模块地址；打包态会内联进 app-*.js，测试内切回源码 ESM 模式
    monkeypatch.setattr(http_core, "_load_dist_manifest", lambda _dir: None)
    with socket.socket() as so:
        so.bind(("127.0.0.1", 0))
        port = so.getsockname()[1]
    s = settings.model_copy(update={"dev_owner": True, "host": "127.0.0.1", "port": port, "navidrome_db": ""})
    srv = uvicorn.Server(server.uvicorn_config(server.build_app(s), s, grace=1))
    task = asyncio.create_task(srv.serve())
    try:
        for _ in range(200):
            if srv.started or task.done():
                break
            await asyncio.sleep(0.05)
        assert srv.started
        async with httpx.AsyncClient(base_url=f"http://127.0.0.1:{port}") as c:
            r = await c.post("/api/music/config", json={"url": "http://127.0.0.1:4535", "user": "demo_user", "password": PASSWORD}, headers={"Origin": s.origin})
            assert r.status_code == 200, r.text
        proc = await asyncio.create_subprocess_exec("node", str(SWEEP), f"http://127.0.0.1:{port}", *([os.environ["SPACE_MUSIC_SHOTS"]] if os.environ.get("SPACE_MUSIC_SHOTS") else []), stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
        out, err = await asyncio.wait_for(proc.communicate(), timeout=120)
        assert proc.returncode == 0, err.decode()[-1500:]
    finally:
        srv.should_exit = True
        if not task.done():
            await asyncio.wait_for(task, timeout=10)
    res = json.loads(out.decode().strip().splitlines()[-1])
    assert res["errors"] == [], res["errors"]
    assert res["checks"] and all(res["checks"].values()), {k: v for k, v in res["checks"].items() if not v}


MV = Path(__file__).resolve().parent.parent / "hakoniwa" / "static" / "space" / "music-mv.js"


def test_mv_lyrics_follow_mv_time_one_to_one_not_scaled():
    """用户 2026-11-16：「这个原歌词的时间轴不要跟着mv缩放 不然永远时间轴都不对」。
    MV 开着时，歌词（曲库的也好、MV 字幕也好）一比一跟 MV 的时间走；曲库歌词差的那一点用这支 MV 自己的校准（mv:<视频>）补。
    开 MV 时从哪开始、关 MV 时歌接着放到哪，也按这个校准换算，不按长度比例缩放。
    （本地无头浏览器实测：MV 停在 1.45 秒时亮第二行（1.5 秒），延后 0.5 秒后回到第一行，校准记在 mv:Q3K0TOvTOno。）"""
    src = MV.read_text(encoding="utf-8")
    state = src.split("function state() {", 1)[1].split("\n  }", 1)[0]
    assert "lyricPos: t" in state and "share()" not in state
    assert "offsetKey: `mv:${cuedId}`" in src                                  # 曲库歌词跟 MV：每支 MV 一份校准
    show = src.split("async function show() {", 1)[1].split("\n  }\n", 1)[0]
    hide = src.split("function hide(", 1)[1].split("\n  }\n", 1)[0]
    assert "mvShift(" in show and "startShare" not in show                     # 开 MV：同一时刻（减校准），不按比例
    assert "mvShift()" in hide and "part * dur" not in hide                    # 关 MV：歌接着放到同一时刻（加校准）


def test_mv_is_strictly_lazy_and_destroys_player_on_close():
    """2026-11-23 性能回归：未点开 MV 时零 YouTube iframe_api 注入、零隐藏 4K 播放器；关闭/离开销毁回收。"""
    src = MV.read_text(encoding="utf-8")
    # 初始化不得无条件注入 YouTube 脚本
    assert "loadYouTube().catch(" not in src
    # setSong 仅做轻量 lookup 亮按钮，不得预建播放器
    set_song = src.split("function setSong(", 1)[1].split("\n  }", 1)[0]
    assert "ensurePlayer(" not in set_song and "prepare(" not in set_song
    # hide / finished / dispose 必须销毁播放器回收 iframe
    assert "function destroyPlayer()" in src
    hide = src.split("function hide(", 1)[1].split("\n  }\n", 1)[0]
    finished = src.split("function finished(", 1)[1].split("\n  }\n", 1)[0]
    assert "destroyPlayer()" in hide and "destroyPlayer()" in finished


def test_frontend_perf_guards_queue_key_and_lyrics_disposal():
    """2026-11-23 性能回归：队列缓存键剔除 revision、歌词补全 dispose。"""
    parts = (STAGE.parent / "music-parts.js").read_text(encoding="utf-8")
    session = (STAGE.parent.parent / "views" / "music-session.js").read_text(encoding="utf-8")
    widget = (STAGE.parent.parent / "views" / "os-music-widget.js").read_text(encoding="utf-8")
    assert "c.snap.queueVersion" in parts and "${c.snap.revision}|${c.snap.index}" not in parts
    assert "s.queueVersion" in widget and "${s.revision}|${s.epoch}" not in widget
    assert "lyricViews.delete(view)" in parts and "ro?.disconnect()" in parts
    assert "lastKickSig" in session and "2500" in session


def test_lyrics_live_invalidation_wired_across_space_and_widget():
    """2026-11-26 回归：歌词写入广播经 resource-changed 失效前端缓存并刷新主舞台、顶栏与迷你浮层。"""
    parts = (STAGE.parent / "music-parts.js").read_text(encoding="utf-8")
    shell = (STAGE.parent / "space-shell.js").read_text(encoding="utf-8")
    stage_bus = (STAGE.parent / "stage-bus.js").read_text(encoding="utf-8")
    widget = (STAGE.parent.parent / "views" / "os-music-widget.js").read_text(encoding="utf-8")
    assert "hakoniwa:resource-changed" in parts and "music_lyrics" in parts
    assert (
        "music_lyrics: detail?.source === 'nijika' ? '听歌' : ''" in shell
        or "detail?.collection === 'music_lyrics' && detail?.source === 'nijika' ? '听歌' : ''" in stage_bus
    )
    assert "window.addEventListener('hk-lyrics-change', onLyricsChange)" in widget
    assert "window.removeEventListener('hk-lyrics-change', onLyricsChange)" in widget
    assert "lyricsView.load(cur, { force: true })" in widget


def test_music_immersion_assets_wired_and_budget_clean():
    """2026-12-11 听歌沉浸体验守门：独立样式已挂进按需加载与打包清单，且零 !important / 零半像素字号。"""
    import re
    root = STAGE.resolve().parent.parent.parent.parent
    loader = (STAGE.parent / "space-loader.js").read_text(encoding="utf-8")
    build = (root / "frontend" / "build-space.mjs").read_text(encoding="utf-8")
    css = (STAGE.parent / "space-music-immersion.css").read_text(encoding="utf-8")
    assert "/static/space/space-music-immersion.css" in loader
    assert "space-music-immersion.css" in build
    assert "!important" not in css
    assert not re.search(r"font-size\s*:\s*\d+\.5px", css)


@pytest.mark.skip(reason="Wave 41 retired #/space/music from main space-shell into standalone music app")
@needs_browser
def test_music_immersion_browser_behavior():
    """2026-12-11 听歌沉浸体验浏览器实测：亮画深炭墨字、画风字体、静息隐退与边缘显露、纵排诗笺与展廊纯赏。"""
    import subprocess
    script = Path(__file__).parent / "space_music_immersion_behavior.mjs"
    res = subprocess.run(["node", str(script)], capture_output=True, text=True, timeout=60, check=False)
    assert res.returncode == 0, f"stdout:\n{res.stdout[-800:]}\nstderr:\n{res.stderr[-1200:]}"
    assert "space_music_immersion_behavior OK" in res.stdout


@needs_browser
def test_library_window_keeps_queue_and_scroll_position():
    import subprocess

    script = SWEEP.with_name("music_library_window_browser.mjs")
    subprocess.run(["node", str(script)], check=True, timeout=40)
