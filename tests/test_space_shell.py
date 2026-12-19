"""新空间外壳的入口和排版约定（静态检查）。2026-11-12 的三处问题：
已安装的应用启动地址是 /#/today，打开的是旧桌面；顶栏胶囊在 1024–1280 宽度下全部折成两行；
卡片标题被右侧读数挤成竖排。"""

from __future__ import annotations

import ast
import json
import re
import subprocess
from pathlib import Path

STATIC = Path(__file__).resolve().parent.parent / "hakoniwa" / "static"


def test_top_nav_sfx_has_an_ascending_note_for_every_page_on_web_and_mac():
    space = STATIC / "space"
    postures = (space / "space-postures.js").read_text(encoding="utf-8").split("const POSTURES = [", 1)[1].split("];", 1)[0]
    rows = [ast.literal_eval(line.strip().rstrip(",")) for line in postures.splitlines() if line.strip()]
    page_count = sum(len(row) < 6 for row in rows)

    web = (space / "space-sfx.js").read_text(encoding="utf-8")
    mac = (STATIC.parents[1] / "clients/mac/Sources/WoodSfx.swift").read_text(encoding="utf-8")
    web_notes = ast.literal_eval(re.search(r"const NOTES = (\[[^\]]*\])", web)[1])
    mac_notes = ast.literal_eval(re.search(r"let notes: \[Double\] = (\[[^\]]*\])", mac)[1])

    assert 0 < page_count <= len(web_notes), "每个顶栏页面都需要一个切页音"
    assert web_notes == mac_notes
    assert all(lower < higher for lower, higher in zip(web_notes, web_notes[1:]))


def test_default_entry_is_space_and_legacy_is_secondary():
    """2026-11-19：光学空间（#/space）为唯一主界面，旧桌面 #/os 与经典页已彻底下线并自动映射至新空间。"""
    manifest = json.loads((STATIC / "manifest.webmanifest").read_text(encoding="utf-8"))
    assert manifest["start_url"] == "/"
    app = (STATIC / "app.js").read_text(encoding="utf-8")
    assert "spaceView" in app and "LEGACY_TO_SPACE" in app
    assert "./views/os.js" not in app
    route_fn = app[app.index("async function route("):]
    assert "localStorage" not in route_fn and "prefer_os" not in app
    shell = (STATIC / "space" / "space-shell.js").read_text(encoding="utf-8")
    assert "href: '#/os'" not in shell
    settings = (STATIC / "space" / "space-settings.js").read_text(encoding="utf-8")
    assert "href: '#/os'" not in settings
    assert "openSpaceSettings" in shell


def test_topbar_pills_never_wrap_and_collapse_in_order():
    css = (STATIC / "space" / "space.css").read_text(encoding="utf-8")
    m = re.search(r"\.sp-brand-cluster,\s*\.sp-posture-tab,\s*\.sp-cart-btn,\s*\.sp-top-pill\s*\{\s*white-space:\s*nowrap;", css)
    assert m, "顶栏胶囊要 white-space: nowrap"
    assert "@media (max-width: 1140px)" in css and ".sp-cart-btn > span:not(.sp-ico)" in css
    assert re.search(r"\.sp-card-head-compact > \.sp-card-h2\s*\{[^}]*white-space:\s*nowrap", css)
    assert re.search(r"@media \(max-width: 1211px\).*?\.sp-posture-tabs\s*\{[^}]*overflow-x:\s*auto", css, re.S)


def test_rhythm_view_has_no_sample_numbers():
    view = (STATIC / "space" / "observatory-view.js").read_text(encoding="utf-8")
    api = (STATIC / "space" / "space-api.js").read_text(encoding="utf-8")
    for fake in ("rt.scorePct || 86", "'上午专注写作'", "display: '7h 25m', detail: '' }", "(h.minutes || 12)"):
        assert fake not in view, fake
    assert "rt.score_pct ?? 84" not in api
    assert "rt.score_pct == null ? null" in api
    assert "rt.nijika_note || '今天专注节奏很稳" not in api


def test_phone_row_separates_not_synced_from_not_used():
    """手机的屏幕使用是隔几个小时到一天才同步过来的：还没同步到的小时不能画成「没在用」；从没同步到过就不画这一栏。"""
    view = (STATIC / "space" / "observatory-view.js").read_text(encoding="utf-8")
    api = (STATIC / "space" / "space-api.js").read_text(encoding="utf-8")
    css = (STATIC / "space" / "space.css").read_text(encoding="utf-8")
    assert "phone: normPhone(rt.phone)" in api and "if (!raw || typeof raw !== 'object') return null;" in api
    assert "if (!phone) return null;" in view
    assert "以后还没同步到" in view and "没在用" in view and "上次到" in view
    assert "const unknown = idx >= from && !liveHour;" in view and "is-unknown" in view
    # 手机实时报的小时接在后面：只含勾选的 App，要写明并且柱子淡一档
    assert "快捷指令仅覆盖已配置 App，最后事件" in view and "stamp(live.last)" in view and "is-live" in view and "live: liveSince ?" in api
    assert re.search(r"\.sp-phone-cell\.is-live \.sp-phone-bar\s*\{[^}]*opacity", css)
    assert re.search(r"\.sp-phone-cell\.is-unknown \.sp-phone-track\s*\{[^}]*dashed", css)
    assert "'电脑 · 今天的屏幕节律'" in view        # 同一页有手机一栏，上面那张要写明是电脑
    assert re.search(r"\.sp-phone-bar\s*\{[^}]*var\(--sp-ring-1\)", css)   # 和上面「屏幕活跃」同色，不借「精读输入」的蓝
    assert re.search(r"\.sp-phone-card\s*\{[^}]*grid-column:\s*1\s*/\s*-1", css)


def test_top_nav_is_split_into_nine_entries_and_the_observatory_layer_is_gone():
    """用户 2026-11-13：「现在的顶部导航条得拆分一下 全景视界里面功能太多了」，选了拆成五个。
    原来全景视界里的五块各是一个顶部入口；页面里不再有那排三选一的切换；旧链接还能进到对应的那一块。"""
    shell = (STATIC / "space" / "space-shell.js").read_text(encoding="utf-8")
    loader = (STATIC / "space" / "space-loader.js").read_text(encoding="utf-8")
    shell_and_loader = shell + "\n" + loader
    view = (STATIC / "space" / "observatory-view.js").read_text(encoding="utf-8")
    css = (STATIC / "space" / "space.css").read_text(encoding="utf-8")
    table = (STATIC / "space" / "space-postures.js").read_text(encoding="utf-8").split("const POSTURES = [", 1)[1].split("];", 1)[0]
    # 2026-12-14 用户决定：迁至 Mac Studio 后箱庭远程屏幕（#/space/screen）已退役，不再出现在导航与启动台
    assert "'screen'," not in table
    assert "createScreenView" not in shell and not (STATIC / "space" / "screen-view.js").exists()
    mail_loader = (STATIC / "space" / "mail-deferred.js").read_text(encoding="utf-8")
    assert "createDeferredMailView" in shell and "data-hk-space-mail-css" in shell_and_loader
    assert "new URL('./mail-view.js', import.meta.url)" in mail_loader and "module.createMailView" in mail_loader
    assert (STATIC / "space" / "mail-view.js").is_file()
    assert (STATIC / "space" / "space-mail.css").is_file()
    # 2026-11-16：打字以外左右键切顶栏姿态；看图鉴赏开着时不切
    assert "ArrowLeft" in shell and "ArrowRight" in shell
    assert "sp-gal-viewer:not([hidden])" in shell
    # 2026-11-15 用户将「身心节律」收进「复盘」模块；复盘页仍保留该维度
    assert "['review', '复盘', 'review'," in table
    review_loader = (STATIC / "space" / "review-deferred.js").read_text(encoding="utf-8")
    assert "createDeferredReviewView" in shell and "data-hk-space-review-css" in shell_and_loader
    assert "new URL('./review-view.js', import.meta.url)" in review_loader and "module.createReviewView" in review_loader
    assert (STATIC / "space" / "review-view.js").is_file()
    assert (STATIC / "space" / "space-review.css").is_file()
    assert "'身心节律'" in (STATIC / "space" / "review-view.js").read_text(encoding="utf-8")
    assert "'observatory'," not in table and "全景视界" not in table and "'rhythm'," not in table
    assert "['economy', '经济', 'wallet'," in table
    for name in ("经济", "项目", "机器"):
        assert f"'{name}'" in table
    # 2026-11-15 用户分了四本账：经济页按账本切
    assert all(f"'{b}'" in view for b in ("个人收支", "代购", "合伙卡牌", "自营生意"))
    assert "sp-econ-tracks" in view and "sp-econ-tracks" in css
    assert "is-group-start" in shell and re.search(r"\.sp-posture-tab\.is-group-start\s*\{[^}]*margin-left", css)
    # 验收意见：圆底只给当前页，指针停留不再出圆底；五页标题从同一条线开始；「项目」「机器」不和别的图标撞脸
    assert re.search(r"\.hk-space-root \.sp-topbar \.sp-posture-tab:not\(\.is-active\):hover\s*\{[^}]*background:\s*transparent", css)
    # 项目、机器各占一页后，里面的列表跟着整页滚，不再自己限高露半行
    assert re.search(r"\.sp-obs-body\.is-solo \.sp-proj-list,\s*\.sp-obs-body\.is-solo \.sp-hand-list\s*\{[^}]*max-height:\s*none", css)
    # 内容滚上去不和透明顶栏里的歌词、图标叠在一起
    assert re.search(r'\[data-posture="observatory"\] \.sp-stage-main\s*\{[^}]*mask-image:\s*linear-gradient', css)
    assert re.search(r"\.sp-obs-posture\s*\{\s*justify-content:\s*flex-start;", css)
    assert "['projects', '项目', 'flag'," in table and "['fleet', '机器', 'server'," in table
    icons = (STATIC / "space" / "space-icons.js").read_text(encoding="utf-8")
    assert "\n  flag: '" in icons and "\n  server: '" in icons and "\n  wallet: '" in icons
    # 用户 2026-11-13 答「换掉」：台面、对话等图标；2026-12-17 自留地展示入口已退役，成长升为独立入口
    assert "['desk', '台面', 'home'," in table and "'sanctuary'," not in table
    assert "['talk', '对话', 'chats'," in table
    assert "\n  sprout: '" in icons and "\n  chats: '" in icons and "\n  calendar: '" in icons and "\n  mail: '" in icons and "\n  review: '" in icons
    # 2026-12-16 Wave 41 收起 5 个消费 App；2026-12-17 退役无用自留地展示页，主栏共 10 个姿态（7 顶栏 + 2 启动台 + 1 子页），成长独立进启动台。
    for retired in ("'books',", "'cinema',", "'music',", "'gallery',", "'mail',", "'sanctuary',"):
        assert retired not in table, f"已退役的入口 {retired} 不应再留在主空间 POSTURES"
    assert "['atelier', '画桌', 'pencil', 'studio', '看与做']" in table
    used = re.findall(r"\['[a-z]+', '[^']+', '([a-zA-Z]+)'", table)
    assert len(used) == len(set(used)) == 10
    assert re.search(r"\.sp-posture-tab\.is-secondary-tab\s*\{\s*display:\s*none", css) and "sp-more-nav-menu" not in css and "createLaunchpad(" in shell
    assert "['growth', '成长', 'activity'," in table and "\n  grid: '" in icons and "\n  activity: '" in icons
    # 不和顶栏上别的按钮（右上角的说话、等你定、搜索、全屏、设置……）撞脸：那些都是外壳里直接写的 spIcon('…')；
    # 「等你定」的入口在 decide-sheet.js 里画（2026-11-15 原「待验收」并进来）
    decide_src = (STATIC / "space" / "decide-sheet.js").read_text(encoding="utf-8")
    others = set(re.findall(r"spIcon\('([a-zA-Z]+)'\)", shell + decide_src))
    assert {"layers", "search", "settings"} <= others and not (set(used) & others)
    # 用户 2026-11-13「换一个」：右上角「说话」按钮不再是气泡，免得和左边整页对话的两个气泡面对面。
    # 用开口说话的侧脸；键盘（像快捷键设置）、星芒（听歌页里她的动作已经用它）、她的头像（太跳）都试过不行
    toggle = shell[shell.index("const chatBtn = el('button', {"):shell.index("function summonChat(open)")]
    assert "spIcon('speak'), el('span', {}, '说话')" in toggle
    assert "\n  speak: '" in icons and "keyboard" not in others and "sparkles" not in others
    # 只有图标不好认：指针停上去马上出名字
    clear = (STATIC / "space" / "space-clear.css").read_text(encoding="utf-8")
    assert ".sp-posture-tab::after" not in css + clear
    assert shell.count("class: 'sp-top-tip', role: 'tooltip'") == 1
    assert "btn.dataset.tip = chordLabel ?" in shell
    assert re.search(r"\.sp-top-tip\.is-on\s*\{[^}]*opacity:\s*1", clear)
    hover = shell.split("topBar.addEventListener('pointerover'", 1)[1].split("topBar.addEventListener('focusin'", 1)[0]
    assert "placeTip(btn, text)" in hover and "setTimeout" not in hover
    # 页面里那排「财务与煤炉 / 身心节律 / 主线与算力」和旧的个人账/煤炉顶栏切换都没有了
    for gone in ("sp-obs-lenses", "sp-track-switch", "'财务与煤炉'", "'主线与算力'", "lensTabs", "trackSwitch"):
        assert gone not in view, gone
    assert "function renderProjectsBoard(" in view and "function renderFleetBoard(" in view
    # 旧链接（posture=observatory&lens=…&track=… / mercari / ledger）换成现在的入口；样式里按全景视界写的规则照用
    assert "export function resolvePosture(posture, lens, track)" in shell
    assert "export function resolveEconomyTrack(posture, track)" in shell
    assert "spaceRoot.dataset.posture = BOARD_IDS.has(nextPosture) ? 'observatory' : nextPosture;" in shell   # 2026-11-16：旧整页对话（talk-old）删了，名字不再换算


def test_top_nav_order_numbers_arrows_and_child_navigation():
    """实际渲染方案 A，验证数字键、方向键、旧键位、两处父子入口和手机启动台。"""
    r = subprocess.run(
        ["node", str(Path(__file__).parent / "space_nav_order_behavior.mjs")],
        capture_output=True, text=True, timeout=120,
    )
    assert r.returncode == 0, (r.stdout + r.stderr)[-4000:]


def test_observatory_pages_show_sample_time_and_say_unreadable():
    """2026-11-15 后端审查「显示的和实际的不一样」（docs/backend-standard.md 规范 1）。
    真的把外壳画出来、接口用假服务给：过期的机器读数带时间不亮绿灯、读不到写读不到；
    页面开着每 60 秒重取（不可见时不取）、标题行写这份数是什么时候的；
    接口失败时看板写「读不到」不画 ¥0，台面写「台面读不到」不是「台面是空的」，底册不写「完好保存」，卡带没存上返回失败。"""
    r = subprocess.run(
        ["node", str(Path(__file__).parent / "space_observatory_honest_behavior.mjs")],
        capture_output=True, text=True, timeout=180,
    )
    assert r.returncode == 0, (r.stdout + r.stderr)[-4000:]


def test_retired_consumer_hashes_fall_back_gracefully_to_desk():
    """Wave 41：5 个消费 App（books / cinema / music / gallery / mail）独立为原生 App 后，
    主空间直接访问旧 hash（#/space/mail 等）优雅回退到核心台面（desk），不白屏不报错。"""
    shell = (STATIC / "space" / "space-shell.js").read_text(encoding="utf-8")
    postures = (STATIC / "space" / "space-postures.js").read_text(encoding="utf-8")
    app = (STATIC / "app.js").read_text(encoding="utf-8")
    assert "RETIRED_CONSUMER_POSTURES" in postures and "RETIRED_CONSUMER_POSTURES" in shell
    for pid in ("books", "cinema", "music", "gallery", "mail"):
        assert f"'{pid}'" in postures
        assert f"{pid}: '#/space'" in app
    # 后端 /api/* 与共享静态资源未被误删
    assert (STATIC / "space" / "mail-view.js").is_file()
    assert (STATIC / "space" / "books-view.js").is_file()
    assert (STATIC / "space" / "cinema-view.js").is_file()
    assert (STATIC / "space" / "music-stage-view.js").is_file()
    assert (STATIC / "space" / "wallpaper-picker.js").is_file()


def test_space_review_posture_daily_and_audio_flow():
    """用户 2026-11-14：「箱庭想要做一个复盘模块 里面有一日复盘 录音复盘等等」。
    按 R 进复盘，验证一日复盘收口撤销、光谱锚点直达录音复盘、日语先提示后展开、音栖原话高亮与日历联动。"""
    r = subprocess.run(
        ["node", str(Path(__file__).parent / "space_review_behavior.mjs")],
        capture_output=True, text=True, timeout=120,
    )
    assert r.returncode == 0, (r.stdout + r.stderr)[-4000:]


def test_space_shortcut_settings_rebind_and_reset():
    """用户 2026-11-14：「想要有一个快捷键的设置功能」。
    设置里可改键；给邮箱绑 m 后按 m 进邮箱；全部恢复默认后邮箱回到 5。"""
    logic = subprocess.run(
        ["node", str(Path(__file__).parent / "space_shortcuts_logic.mjs")],
        capture_output=True, text=True, timeout=30,
    )
    assert logic.returncode == 0, (logic.stdout + logic.stderr)[-2000:]
    r = subprocess.run(
        ["node", str(Path(__file__).parent / "space_shortcuts_behavior.mjs")],
        capture_output=True, text=True, timeout=120,
    )
    assert r.returncode == 0, (r.stdout + r.stderr)[-4000:]


def test_escape_returns_to_the_previous_page():
    """用户 2026-11-14：「我希望esc键可以退出到上一层」。

    从台面进整页对话，回到上一层应回台面；从听歌进整页对话，应回听歌。
    听歌页的菜单和右栏先收一层。输入框里不换页。已经在台面则不动。
    切页写进地址、记一步浏览器历史（2026-11-15）；按键退回由同一条「回到上一层」完成，退回的正好是上一步时走浏览器后退。
    """
    shell = (STATIC / "space" / "space-shell.js").read_text(encoding="utf-8")
    music = (STATIC / "space" / "music-stage-view.js").read_text(encoding="utf-8")
    shortcuts = (STATIC / "space" / "space-shortcuts.js").read_text(encoding="utf-8")
    assert "createPostureTrail('desk')" in shell and "postureTrail.note(" in shell and "record: false" in shell
    assert "function syncPostureHash" in shell and "history.go" not in shell
    assert "getBinding('global.back')" in shell and "chooseBackStep" in shell and "dismissBackLayer" in shell
    assert "dismissBackLayer" in music and "hasBackLayer" in music
    assert "id: 'global.back'" in shortcuts and "回到上一层" in shortcuts and "defaultChord: 'Escape'" in shortcuts
    logic = subprocess.run(
        ["node", str(Path(__file__).parent / "space_back_logic.mjs")],
        capture_output=True, text=True, timeout=30,
    )
    assert logic.returncode == 0, (logic.stdout + logic.stderr)[-2000:]


def test_escape_returns_to_the_page_you_came_from():
    """用户 2026-11-14：「我希望esc键可以退出到上一层」「全局都想要有」。

    先关最上面那一层，没有了再回到进来之前的那一页。不是一律回台面。
    输入框里不换页。听歌页仍是菜单 / 右栏 / 曲库回清爽，然后才离开这一页。
    """
    logic = subprocess.run(
        ["node", str(Path(__file__).parent / "space_back_logic.mjs")],
        capture_output=True, text=True, timeout=30,
    )
    assert logic.returncode == 0, (logic.stdout + logic.stderr)[-2000:]
    behavior = subprocess.run(
        ["node", str(Path(__file__).parent / "space_back_behavior.mjs")],
        capture_output=True, text=True, timeout=180,
    )
    assert behavior.returncode == 0, (behavior.stdout + behavior.stderr)[-4000:]
    shell = (STATIC / "space" / "space-shell.js").read_text(encoding="utf-8")
    music = (STATIC / "space" / "music-stage-view.js").read_text(encoding="utf-8")
    shortcuts = (STATIC / "space" / "space-shortcuts.js").read_text(encoding="utf-8")
    assert "getBinding('global.back')" in shell and "chooseBackStep" in shell
    assert "function syncPostureHash" in shell and "fromHistory: true" in shell
    assert "dismissBackLayer" in music and "hasBackLayer" in music
    assert "label: '回到上一层'" in shortcuts and "defaultChord: 'Escape'" in shortcuts


def test_old_observatory_links_land_on_the_right_board():
    r = subprocess.run(["node", "--input-type=module", "-e", """
      const src = (await import('node:fs')).readFileSync(process.argv[1], 'utf8');
      const body = src.slice(src.indexOf('export function resolvePosture'), src.indexOf('function inferReviewTab'));
      const fns = new Function(body
        .replace('export function resolvePosture', 'function resolvePosture')
        .replace('export function resolveEconomyTrack', 'function resolveEconomyTrack')
        + '; return { resolvePosture, resolveEconomyTrack };')();
      const got = [['observatory', 'rhythm', null], ['rhythm', null, null], ['observatory', 'projects', null], ['observatory', 'finance', 'personal'],
                   ['observatory', 'finance', 'mercari'], ['observatory', null, null], ['music', 'rhythm', null], ['books', null, null],
                   ['cinema', null, null], ['gallery', null, null], ['mail', null, null], ['fleet', null, null],
                   ['mercari', null, null], ['ledger', null, null], ['talk-old', null, null], ['ask', null, null]]
        .map((a) => fns.resolvePosture(...a));
      const tracks = [['ledger', null], ['mercari', null], ['economy', 'company'], ['economy', '煤炉'], ['economy', null],
                      ['economy', 'daigou'], ['economy', '自营生意']]
        .map((a) => fns.resolveEconomyTrack(...a));
      console.log(JSON.stringify({ got, tracks }));
    """, str(STATIC / "space" / "space-shell.js")], capture_output=True, text=True, timeout=30)
    assert r.returncode == 0, r.stderr[-800:]
    assert r.stdout.strip() == (
        '{"got":["review","review","projects","economy","economy","economy","desk","desk","desk","desk","desk","fleet","economy","economy","talk","talk"],'
        '"tracks":["personal","partner","partner","partner","personal","daigou","own"]}'
    )


def test_only_one_theme_is_offered():
    """用户 2026-11-12：「先只要一个主题界面就好了 不要把摊子铺太大 把一套东西做好做尖」。
    界面上只有晴窗琉璃一套，不摆布景切换、动态实景和固定按钮；默认钉住，解开后才吃 SSE 换布景。"""
    shell = (STATIC / "space" / "space-shell.js").read_text(encoding="utf-8")
    assert "const SINGLE_THEME = 'sunlit';" in shell
    # 默认钉住（return true）；用户解开写入 hk.space.pinned=0，刷新后仍记得（ref）
    assert "hk.space.pinned" in shell
    assert "return true;" in shell[shell.index("let cartridgePinned"):shell.index("const initialSlug")]
    top_right = shell[shell.index("el('div', { class: 'sp-top-right' },"):]
    top_right = top_right[:top_right.index("const spaceRoot = el(")]
    # 设置走 openSettingsFromChrome（说话栏开着先收起再开，ref），仍落到 openSpaceSettings
    assert "searchBtn" in top_right and "openSettingsFromChrome" in top_right and "classicOsLink" not in top_right
    assert "openSpaceSettings" in shell
    for gone in ("cartridgeGroup", "pinBtn", "videoBtn", "onVideo"):
        assert gone not in top_right, gone
    assert "videoBtn" not in shell and "hk.space.video" not in shell  # 2026-12-01 拍板（ref）：移除动态窗景
    assert "localStorage.getItem('hk.space.cartridge')" not in shell


def test_topbar_omits_consumer_music_widget_while_keeping_shared_assets():
    """Wave 41：箱庭主壳顶栏收掉音栖迷你播控、顶栏歌词与音乐浮窗，共享模块文件仍保留不删。"""
    shell = (STATIC / "space" / "space-shell.js").read_text(encoding="utf-8")
    topline = (STATIC / "space" / "music-topline.js").read_text(encoding="utf-8")
    capsule_js = (STATIC / "space" / "music-capsule.js").read_text(encoding="utf-8")
    assert "buildMusicPopover" not in shell and "createTopLyric" not in shell and "createMusicCapsule" not in shell
    assert "topLyric.root" not in shell and "topCapsule.root" not in shell and "musicPopover.root" not in shell
    assert "打开音乐小组件" in topline
    assert "aria-label': '下一首'" in capsule_js


def test_phone_topbar_gives_posture_tabs_full_row():
    """顶栏精简为 4 个固定主入口（台面/听歌/对话/启动台）后，390 宽手机顶栏收归单行（≤56px）：
    左侧 4 个主入口，右侧隐藏无用全屏钮并在整页对话页隐藏冗余打开对话钮，去除过时的两行与右淡出遮罩。"""
    clear = (STATIC / "space" / "space-clear.css").read_text(encoding="utf-8")
    narrow = clear.split("@media (max-width: 640px)", 1)[1]
    topbar = narrow.split(".hk-space-root .sp-topbar {", 1)[1].split("}", 1)[0]
    assert "grid-template-columns: minmax(0, 1fr) auto" in topbar
    assert "grid-template-rows: auto;" in topbar and "auto auto" not in topbar
    assert "min-height: 0" in topbar
    tabs = narrow.split(".hk-space-root .sp-topbar .sp-posture-tabs {", 1)[1].split("}", 1)[0]
    assert "grid-column: 1" in tabs and "grid-row: 1" in tabs and "overflow-x: auto" in tabs
    assert "padding-right: 28px" not in narrow and "calc(100% - 28px)" not in narrow
    right = narrow.split(".hk-space-root .sp-topbar .sp-top-right {", 1)[1].split("}", 1)[0]
    assert "grid-column: 2" in right and "grid-row: 1" in right and "justify-self: end" in right
    assert ".hk-space-root .sp-topbar .sp-fullscreen-btn" in narrow
    assert '.hk-space-root[data-posture="talk"] .sp-topbar .sp-chat-toggle' in narrow
    stage = narrow.split(".hk-space-root .sp-stage-main {", 1)[1].split("}", 1)[0]
    assert "96px" not in stage and "+ 48px" in stage
    talk_stage = narrow.split('.hk-space-root[data-posture="talk"] main.sp-stage-main {', 1)[1].split("}", 1)[0]
    assert "+ 50px" in talk_stage
    more_btn = narrow.split(".hk-space-root .sp-topbar .sp-more-nav-btn {", 1)[1].split("}", 1)[0]
    assert "width: 34px" in more_btn and "padding: 0;" in more_btn
    more_label = narrow.split(".hk-space-root .sp-topbar .sp-more-nav-btn .sp-more-label:not(:empty) {", 1)[1].split("}", 1)[0]
    assert "display: none" in more_label


def test_phone_secondary_pages_keep_topbar_tabs_unclipped():
    """390×844 窄屏带音乐胶囊切到启动台二级页（含三字页名「放映厅」）时，顶栏四颗固定入口不溢出、不左裁、不跳动；
    桌面 1280×800 仍保留启动台当前页名称胶囊。"""
    r = subprocess.run(
        ["node", str(Path(__file__).parent / "space_phone_topbar_behavior.mjs")],
        capture_output=True, text=True, timeout=120,
    )
    assert r.returncode == 0, (r.stdout + r.stderr)[-4000:]


def test_login_touch_targets_on_phone():
    """登录页走查：折叠条 summary 实测 28px，登记按钮窄屏只有半宽；补到 44 触控并拉满。"""
    css = (STATIC / "app.css").read_text(encoding="utf-8")
    assert ".login details.more > summary" in css
    summary = css.split(".login details.more > summary {", 1)[1].split("}", 1)[0]
    assert "min-block-size: 44px" in summary
    # 紧跟登录折叠条之后的窄屏块（别误抓文件里更早的 743px 媒体查询）
    after_summary = css.split(".login details.more > summary {", 1)[1]
    narrow = after_summary.split("@media (max-width: 743px)", 1)[1]
    reg = narrow.split(".login-reg .btn {", 1)[1].split("}", 1)[0]
    assert "inline-size: 100%" in reg and "min-block-size: 44px" in reg


def test_user_can_change_the_background_image():
    """用户 2026-11-12：「背景图片应该是可以让我自己换的」；2026-11-16：看图鉴赏为主、挂壁纸为附；同日改成整页 #/space/gallery。
    顶栏「看图」姿态；库图+她画的；点开鉴赏后再「用作背景」；背景层能换图并报告明暗。"""
    shell = (STATIC / "space" / "space-shell.js").read_text(encoding="utf-8")
    picker = (STATIC / "space" / "wallpaper-picker.js").read_text(encoding="utf-8")
    fx = (STATIC / "space" / "stage-fx.js").read_text(encoding="utf-8")
    wall_data = (STATIC / "space" / "wallpaper-data.js").read_text(encoding="utf-8")
    settings = (STATIC / "space" / "space-settings.js").read_text(encoding="utf-8")
    assert "createGalleryView(" in shell and "initialWallpaper: savedWallpaper()" in shell
    postures = (STATIC / "space" / "space-postures.js").read_text(encoding="utf-8")
    assert "['gallery', '看图'" not in postures
    assert "onWallpaper: () => switchPosture('gallery', { wallpaperPicker: true })" in shell
    assert "backdrop.applyWallpaper(src)" in shell and "--sp-boost" in shell
    loader = (STATIC / "space" / "space-loader.js").read_text(encoding="utf-8")
    assert "space-gallery.css" in shell + "\n" + loader
    assert "}, '选壁纸')" in settings
    assert "export { WALL_CATEGORIES, getAllWallpapers };" in wall_data
    choice = (STATIC / "space" / "wallpaper-choice.js").read_text(encoding="utf-8")
    assert "from './wallpaper-data.js'" in picker and "../views/os.js" not in picker and "hk.space.wallpaper" in choice and "WALLOPAPER_KEY" not in picker
    assert "WALLPAPER_KEY" in picker
    assert "/^\\/static\\/" in choice            # 存下来的值只认 /static/ 开头的站内图
    assert "localWallpaperSrc" in picker
    assert "用作背景" in picker and "她画的" in picker
    assert "createGalleryView(" in picker and "sp-gal-posture" in picker
    assert "mountModalDialog" not in picker
    assert "is-gal-viewing" in picker and "sp-gal-chrome" in picker
    mine = (STATIC / "space" / "gallery-mine.js").read_text(encoding="utf-8")
    assert "/api/nijika/drawings" in mine
    assert "drawings/${item.id}/mount" in picker
    assert "applyWallpaper(src)" in fx and "onTone" in fx
    css = (STATIC / "space" / "space.css").read_text(encoding="utf-8")
    gal = (STATIC / "space" / "space-gallery.css").read_text(encoding="utf-8")
    assert "var(--sp-boost)" in css and ".sp-wall-grid" in css
    assert 'data-posture="gallery"' in gal and ".sp-gal-viewer" in gal and ".sp-gal-posture" in gal
    assert "position: fixed" in gal and "is-gal-viewing" in gal and "--gal-gutter: 4px" in gal


def test_gallery_is_full_screen_masonry_and_viewer_backs_out():
    """用户 2026-11-16：「还是没有模仿到位 没有铺满屏 也不是瀑布流 而且点进了一张图片之后 就没法回到原来的视图了」。
    ①多列布局套在定高容器里，20 张只排出 8 张、下半屏空着：改成整屏一个滚动面、按列往最矮的一列放；
    ②壁纸全是 3:2，原比例排出来是方格：图块取几种高矮裁切；
    ③鉴赏不占浏览器历史，触控板左滑/鼠标侧键/返回直接离开看图页：打开时 pushState，popstate 先关鉴赏。"""
    picker = (STATIC / "space" / "wallpaper-picker.js").read_text(encoding="utf-8")
    gal = (STATIC / "space" / "space-gallery.css").read_text(encoding="utf-8")
    remote = (STATIC / "space" / "gallery-remote.js").read_text(encoding="utf-8")
    assert "sp-wall-col" in picker and "colHeights[k]" in picker and "TILE_RATIOS" in remote
    assert "columns: 4" not in gal and "columns: 3" not in gal
    assert "inset: 0" in gal and "overflow-y: auto" in gal and "radial-gradient" in gal
    assert "hkGalView" in picker and "history.pushState" in picker
    assert "addEventListener('popstate', onPop)" in picker and "history.back()" in picker
    assert "removeEventListener('popstate', onPop)" in picker
    # 点图外空白关鉴赏；离开看图页后左右键不再被这里吃掉
    assert "closeViewer();" in picker and "getClientRects().length > 0" in picker
    # Esc 先关鉴赏，再退回上一页
    shell = (STATIC / "space" / "space-shell.js").read_text(encoding="utf-8")
    assert "galleryInstance?.hasBackLayer?.()" in shell and ".dismissBackLayer?.()" in shell
    assert "hasBackLayer()" in picker and "dismissBackLayer()" in picker


def test_gallery_can_delete_and_restore_pictures():
    """2026-11-16 需求：「我想要一个图片删除功能」。鉴赏底栏有删除，删了能撤销；删掉的进末尾「已删除」，那里能恢复。"""
    picker = (STATIC / "space" / "wallpaper-picker.js").read_text(encoding="utf-8")
    gal = (STATIC / "space" / "space-gallery.css").read_text(encoding="utf-8")
    assert "/api/gallery/trash" in picker and "TRASH_CAT" in picker and "已删除" in picker
    assert "'撤销'" in picker and "'恢复'" in picker and "ev.key === 'Delete'" in picker
    assert ".sp-gal-del-btn" in gal


def test_gallery_has_pixiv_and_pinterest_sources():
    """2026-11-16 需求：「干脆把我的pinpix的那些都接进来好了 拼趣 和pixiv的那些东西不放进来也可惜了」（年轮 ref）。
    顶上来源切换「我的图 / pixiv / 拼趣」；原比例瀑布流、滚到底接着载入；大图里收藏（玫红只给收藏）；没接上时告诉人去 PinPix 同步。"""
    picker = (STATIC / "space" / "wallpaper-picker.js").read_text(encoding="utf-8")
    gal = (STATIC / "space" / "space-gallery.css").read_text(encoding="utf-8")
    assert "['pixiv', 'pixiv'], ['pinterest', '拼趣']" in picker and "'我的图'" in picker
    assert "/api/gallery/feed?" in picker and "/api/gallery/fav" in picker and "/api/gallery/sources" in picker
    assert "appendTiles(" in picker and "loadRemote({ more: true })" in picker
    remote = (STATIC / "space" / "gallery-remote.js").read_text(encoding="utf-8")
    assert "item.h / item.w" in remote            # 远程图按原比例
    assert "同步到箱庭" in picker
    assert ".sp-gal-fav-btn" in gal and "#e11d48" in gal and ".sp-gal-search" in gal


def test_gallery_viewer_feels_like_an_image_app():
    """2026-11-16 需求：「我感觉还原不出来pinpix的感觉 是网页浏览器本身的局限 还是没有专门去做那方面优化呢」（问题 #99）。
    打开从格子放大、关上缩回；拖着走翻页、下拉关闭；捏合/双击缩放；多图作品一页页翻；前后预载；网格图淡入。"""
    picker = (STATIC / "space" / "wallpaper-picker.js").read_text(encoding="utf-8")
    gal = (STATIC / "space" / "space-gallery.css").read_text(encoding="utf-8")
    assert "startViewTransition" in picker and "gal-hero" in picker and "::view-transition-group(gal-hero)" in gal
    assert "setFrame(" in picker and "slideTo(" in picker and "settleFrame()" in picker
    assert "zoomAt(" in picker and "'dblclick'" in picker and "ev.ctrlKey" in picker
    assert "function onImage(ev)" in picker and picker.index("drag.moved = true") < picker.index("setPointerCapture")   # 一按就锁指针会让点图变成点空白
    assert "pagesOf(" in picker and ".sp-gal-viewer-count" in gal
    remote = (STATIC / "space" / "gallery-remote.js").read_text(encoding="utf-8")
    assert "page_full: Array.isArray(it.page_full)" in remote      # 接口给的每一页要带进前端的条目（上线后实测漏过一次）
    assert "prefetchAround()" in picker and "clientHeight * 2.5" in picker
    assert "is-loaded" in picker and "img.is-loaded" in gal and "--gal-dim" in gal


def test_gallery_has_pinpix_filters_and_app_chrome():
    """2026-11-16 需求：「还有原来的pinpix还有一些设置 可以筛选看什么 然后很多地方还是浏览器的感觉 不是一种看图软件设计的感觉」。
    设置照 PinPix（列数、隐藏 AI、显示敏感、标识、私密收藏）；去掉网页感：顶栏往下滚收起、没有「已载入 N 张」、按压反馈、大图不动就淡出。"""
    picker = (STATIC / "space" / "wallpaper-picker.js").read_text(encoding="utf-8")
    gal = (STATIC / "space" / "space-gallery.css").read_text(encoding="utf-8")
    shell = (STATIC / "space" / "space-shell.js").read_text(encoding="utf-8")
    assert "/api/gallery/prefs" in picker and "'隐藏 AI 作品', 'hide_ai'" in picker and "'显示敏感作品', 'show_sensitive'" in picker
    assert "prefs.show_sensitive || remoteCat[source] === 'r18' || !it.sensitive" in picker and "prefs.columns >= 2" in picker
    assert "已载入" not in picker                      # 网页式的状态条去掉了
    assert "is-gal-scrolled" in picker and ".hk-space-root.is-gal-scrolled .sp-topbar" in gal
    assert "'is-gal-viewing', 'is-gal-scrolled'" in shell
    assert ".sp-wall-card:active" in gal and ".sp-gal-viewer.is-idle" in gal and "sp-wall-badge is-ai" in picker


def test_gallery_pinpix_extras_search_filter_quick_menu_and_mute():
    """2026-11-16 用户回「接着做」：照 PinPix 补搜索筛选、R18 / 动图 / 漫画、屏蔽作品作者标签、长按收藏下载。"""
    picker = (STATIC / "space" / "wallpaper-picker.js").read_text(encoding="utf-8")
    gal = (STATIC / "space" / "space-gallery.css").read_text(encoding="utf-8")
    assert "['ugoira', '动图'], ['r18', 'R18'], ['manga', '漫画']" in picker and "id !== 'r18' || prefs.show_sensitive" in picker
    assert "optRow('最少收藏', 'min_bm'" in picker and "optRow('时间', 'since'" in picker and "optRow('AI 作品', 'no_ai'" in picker
    assert "'contextmenu'" in picker and "openQuick(" in picker and "下载原图" in picker and "屏蔽作者" in picker
    assert "isMuted(it)" in picker and "muted_tags" in picker and "item.ugoira" in picker
    assert ".sp-gal-menu" in gal and ".sp-gal-filter" in gal


def test_gallery_interaction_copies_macos_photos_and_eagle():
    """2026-11-16 用户嫌原生放大镜廉价，要照成熟设计重做交互，点选「先做看图」「macOS 照片 + Eagle」（年轮 ref）；
    又说「按空格的时候就像是mac的预览一样 可以看大图 然后松了就回去 左右键可以前后翻看看图组里的图」。"""
    picker = (STATIC / "space" / "wallpaper-picker.js").read_text(encoding="utf-8")
    gal = (STATIC / "space" / "space-gallery.css").read_text(encoding="utf-8")
    shell = (STATIC / "space" / "space-shell.js").read_text(encoding="utf-8")
    # 工具条：每组一块玻璃；搜索是「搜索 + 本页速查键」胶囊（角标跟快捷键设置走，不写死 /），不是光秃秃的放大镜
    assert "gx-glass gx-search" in picker and "formatChord(getBinding('global.search')" in picker and ".gx-glass" in gal
    # Spotlight：本页速查键（默认 /）或 ⌘F 打开，最近 + 标签联想，↑↓ 回车
    assert "hk-gallery-search" in picker and "hk-gallery-search" in shell and "feed: 'suggest'" in picker and "recent_searches" in picker
    # 网格选框和快捷键（Eagle / 照片）
    assert "function moveSel(dir)" in picker and "setColumns(" in picker and ".sp-wall-card.is-sel" in gal
    # 按住空格预览、松开回去；不进浏览器历史
    assert "openViewer(idx, { peek: true })" in picker and "const onKeyUp" in picker and "if (!peek) pushViewerHistory()" in picker
    # 看图：顶部玻璃工具条、一体化下拉信息与标签区（外拆到 gallery-detail.js）
    detail = (STATIC / "space" / "gallery-detail.js").read_text(encoding="utf-8")
    assert "gx-vtop" in picker and "function toggleInfo(" in picker and ".gx-info" in gal
    assert "].filter(Boolean));" in detail[detail.index("function renderInfoBody("):detail.index("function renderAuthorStrip(")]   # 空行不能写成「null」


def test_open_page_and_presence_cover_new_top_bar_pages():
    """整体性 ref：虹夏「去看看」能打开听歌/看图/放映厅/画桌；共处意识登记这些页，标签跟顶栏一致。"""
    root = Path(__file__).resolve().parent.parent
    shell = (STATIC / "space" / "space-shell.js").read_text(encoding="utf-8")
    presence = (root / "hakoniwa" / "presence.py").read_text(encoding="utf-8")
    assert "'music', 'gallery', 'cinema', 'atelier', 'mail', 'talk', 'desk'" in shell
    for name in ('gallery', 'cinema', 'atelier'):
        assert f'"{name}"' in presence or f"'{name}'" in presence
    assert '"gallery": "看图"' in presence and '"cinema": "放映厅"' in presence
    assert '"atelier": "画桌"' in presence and '"atelier": "工坊"' not in presence


def test_gallery_remote_human_path_fixture(tmp_path):
    """模拟真人：pixiv 网格 → 动图就地播 → F/双击收藏 → R 相似作品（不依赖通行密钥）。"""
    r = subprocess.run(["node", str(Path(__file__).parent / "gallery_remote_audit.mjs"), str(tmp_path)],
                       capture_output=True, text=True, timeout=120)
    assert r.returncode == 0, (r.stdout[-4000:] + "\n" + r.stderr[-2000:])
    assert {p.name for p in tmp_path.glob("*.png")} == {"ugoira-inline.png", "dbl-fav.png", "related.png"}


def test_gallery_pixiv_unified_detail_and_stacks():
    """PinPix 详情、画师主页与回退；迟到资料不撤销已确认的关注操作。"""
    import os

    script = ["node", str(Path(__file__).parent / "gallery_pixiv_detail_behavior.mjs")]
    for options, marker in (
        ({}, "GALLERY_PIXIV_DETAIL_BEHAVIOR OK"),
        ({"GALLERY_PROFILE_ORDER": "1"}, "GALLERY_PIXIV_DETAIL_BEHAVIOR OK"),
        ({"GALLERY_DETAIL_ORDER": "1"}, "GALLERY_DETAIL_FOLLOW_ORDER_OK"),
    ):
        r = subprocess.run(script, env={**os.environ, **options}, capture_output=True, text=True, timeout=120)
        assert r.returncode == 0, (options, r.stdout[-4000:] + "\n" + r.stderr[-2000:])
        assert marker in r.stdout


def test_gallery_ugoira_plays_inline_double_click_fav_related_and_pinpix_feeds():
    """2026-11-16 需求：「鼠标移到上面还是有放大镜 悬停到上面还是有文字出现 r18还有一些东西的算法也是和pinpix不一样」
    「动图也不会动」「没有双击点赞 也没有相关图推荐」「为什么要等服务器合成呢 原生的不就是会动的图吗」。"""
    picker = (STATIC / "space" / "wallpaper-picker.js").read_text(encoding="utf-8")
    gal = (STATIC / "space" / "space-gallery.css").read_text(encoding="utf-8")
    assert "title:" not in picker                                  # 不要浏览器原生的悬停文字
    assert "cursor: zoom-in" not in gal.split("2026-11-16 续")[1] and ".sp-gal-posture .sp-wall-card,\n.sp-gal-viewer-img" in gal
    # 动图：网页自己拆包逐帧播，网格里看得见的也播；悬停先拆包，进视野更快开播
    assert "function readStoredZip(" in picker and "/meta`" in picker and "playUgoira(viewerImg" in picker and "tileWatch" in picker
    assert "onpointerenter: item.ugoira" in picker and "loadUgoira(item)" in picker
    # 双击收藏、相似作品、子分类、推荐带上看过的；开着双击收藏时单击进出裸图要推迟，避免双击第一下闪工具条
    assert "prefs.dbl_fav" in picker and "heartBurst(" in picker and "@keyframes gx-burst" in gal
    assert re.search(r"bareTimer = setTimeout\(\(\) => \{ if \(!viewer\.hidden && revision === tappedRevision && zoom\.s === 1\) viewer\.classList\.toggle\('is-bare'\); \}, 280\)", picker)
    related = (STATIC / "space" / "gallery-remote.js").read_text(encoding="utf-8")
    detail = (STATIC / "space" / "gallery-detail.js").read_text(encoding="utf-8")
    assert "feed: 'related'" in related and "qs.set('viewed'" in related
    assert "loadGalleryRelatedPage(item, viewedIds" in detail and "function openRelatedFeed(" in picker and ".gx-related" in gal
    assert "RANK_SUB" in picker and "'week_r18g'" in picker and "qs.set('viewed'" in picker


def test_gallery_multi_page_reader_like_jhentai():
    """2026-11-16 需求：「连续的图点进去了就不要一张一张的放了 我觉得可以学jhentai 那样的方式 可以有多种设置」「多学一些jhentai的方法吧」。
    照 JHenTai 的 ReadSetting：六种阅读方式、页间距、阅读区宽度、缩略图条和跳页滑杆、双页封面单独、自动翻页、读完接下一件、点击分区。"""
    picker = (STATIC / "space" / "wallpaper-picker.js").read_text(encoding="utf-8")
    controls = (STATIC / "space" / "gallery-reader-controls.js").read_text(encoding="utf-8")
    gal = (STATIC / "space" / "space-gallery.css").read_text(encoding="utf-8")
    assert "galleryReaderOptions" in picker
    for mode in ("'scroll', '上下连续'", "'hlist', '左右连续'", "'rtl', '单页 右→左'", "'double', '双页'", "'double_rtl', '双页 右→左'"):
        assert mode in controls
    assert "function buildReader(" in picker and "function spreads()" in picker and "reader_first_alone" in picker
    assert "function toggleAuto()" in picker and "reader_next" in picker and "readerSlider" in picker and "gx-rthumb" in picker
    assert "isRtlMode(rMode()) ? -fwd : fwd" in picker            # 右→左时左键是下一页
    assert "readerTrack.addEventListener('scroll'" in picker and "im.style.aspectRatio" in picker   # 长图页码按滚动位置算
    assert '.gx-reader[data-mode="scroll"]' in gal and '.gx-reader[data-mode="double_rtl"] .gx-reader-track' in gal
    assert "createGalleryReaderScrollGuard(" in picker and "readerScroll.jumpTo(" in picker and "readerScroll.onScroll" in picker
    # 直接驱动生产协同器 createGalleryReaderScrollGuard：验证横向与纵向连续模式下
    # 触底前后 scroll 派发竞态、短首页零位移回到第 1 页及用户主动滚离后的页码恢复
    r = subprocess.run(["node", "--input-type=module", "-e", """
      import assert from 'node:assert/strict';
      import { createGalleryReaderScrollGuard } from './hakoniwa/static/space/gallery-reader-controls.js';
      const runMode = (mode) => {
        const horiz = mode === 'hlist';
        const prop = horiz ? 'scrollLeft' : 'scrollTop';
        const sim = (starts, maxScroll, size = 1280) => {
          let rPage = 0, pos = 0, nextId = 1;
          const ensured = [], rafs = new Map();
          const track = {
            get scrollLeft() { return horiz ? pos : 0; },
            set scrollLeft(v) { if (horiz) pos = Math.max(0, Math.min(maxScroll, v)); },
            get scrollTop() { return horiz ? 0 : pos; },
            set scrollTop(v) { if (!horiz) pos = Math.max(0, Math.min(maxScroll, v)); },
            getBoundingClientRect: () => ({ left: 0, top: 0, width: size, height: size }),
          };
          const imgs = starts.map((s) => ({ getBoundingClientRect: () => ({ left: s - pos, top: s - pos }) }));
          const guard = createGalleryReaderScrollGuard({
            track, getMode: () => mode, isActive: () => true, getImages: () => imgs,
            getPage: () => rPage, ensurePage: (i) => ensured.push(i),
            onSyncPage: (cur) => { rPage = cur; },
            raf: (fn) => { const id = nextId++; rafs.set(id, fn); return id; },
            cancelRaf: (id) => { rafs.delete(id); },
          });
          const flush = () => { for (const [id, fn] of [...rafs]) { rafs.delete(id); fn(); } };
          const jump = (i) => { rPage = i; guard.jumpTo(i, { scroll: true }); };
          return {
            get page() { return rPage; },
            get pos() { return pos; },
            setPos(v, fire = true) { track[prop] = v; if (fire) guard.onScroll(); },
            dispatchScroll: () => guard.onScroll(),
            flush, jump,
          };
        };
        // 1) 触底且 scroll 尚未派发 → 点第 2 页（位移 0）→ 旧 scroll 派发 → rAF：保持第 2 页
        let s = sim([40, 696], 106, 1280);
        s.setPos(106, false); s.jump(1); s.dispatchScroll(); s.flush();
        assert.equal(s.page, 1, `${mode}: pending scroll after clamped jump`);
        // 2) 触底且 scroll 已派发 → 点第 2 页 → rAF：旧 rAF 被取消并保持第 2 页
        s = sim([40, 696], 106, 1280);
        s.setPos(106, true); s.jump(1); s.flush();
        assert.equal(s.page, 1, `${mode}: queued rAF before clamped jump`);
        // 3) 点第 2 页后主动滚回超过 2px → 立即恢复正常页码计算
        s.setPos(0, true); s.flush();
        assert.equal(s.page, 0, `${mode}: manual scroll back`);
        // 4) 短首页（40% 基准线已在第 2 页）scroll=0 且旧 rAF 已挂起 → 显式点第 1 页：保持第 1 页
        s = sim([40, 200], 200, 1280);
        s.setPos(0, true); s.jump(0); s.flush();
        assert.equal(s.page, 0, `${mode}: short first page queued rAF`);
        // 5) 短首页 scroll=0 且旧 scroll 尚未派发 → 显式点第 1 页 → scroll 派发 → rAF：保持第 1 页
        s = sim([40, 200], 200, 1280);
        s.jump(0); s.dispatchScroll(); s.flush();
        assert.equal(s.page, 0, `${mode}: short first page pending scroll`);
      };
      runMode('hlist');
      runMode('scroll');
    """], cwd=str(Path(__file__).resolve().parent.parent), capture_output=True, text=True, timeout=30)
    assert r.returncode == 0, r.stderr + r.stdout


def test_gallery_online_view_does_not_jank():
    """2026-11-16 需求：「现在在线看图的这块性能问题有点大 很卡」。实测卡在三处：
    动图逐帧换 img 地址，每帧都要重新解码（四张一起播掉到每秒二十几帧）；多图作品一铺开就解几十张几 MB 的原图（单帧最长 685ms）；
    滚动事件里读 scrollHeight 逼浏览器当场重排（一次 77ms）。"""
    picker = (STATIC / "space" / "wallpaper-picker.js").read_text(encoding="utf-8")
    gal = (STATIC / "space" / "space-gallery.css").read_text(encoding="utf-8")
    # 动图：先在后台解成位图，画在 canvas 上
    assert "createImageBitmap(b)" in picker and "canvas.gx-ugo" in gal and "ctx.drawImage(frames[i], 0, 0)" in picker
    assert "im.decode().catch" not in picker                      # 不再一载入就把每帧都解码一遍
    # 2026-11-29 用户明确要求「图片不要先加载小图了，现在bug很多，小图不会自动变成大图」：
    # 大图与阅读器一律直接加载大图，彻底移除先塞缩略图再后台 swapDecoded / upgradeViewerFull 替换的脆弱链路
    assert "function swapDecoded(" not in picker and "upgradeViewerFull" not in picker
    # 原图先请求、失败才退到高清预览，由 gallery_remote_audit.mjs 模拟真实图片响应验证。
    assert "pg.thumb || pg.src" in picker
    # 下一页靠看不见的标记触发，滚动事件里不读 scrollHeight
    scroll_handlers = picker.split("wrap.addEventListener('scroll'")[1:]
    assert scroll_handlers and "scrollHeight" not in scroll_handlers[0].split("});")[0]
    assert "rootMargin: '0px 0px 250% 0px'" in picker and "function recheckMore()" in picker
    # 多页作品点开不一次给几十页地址、不用 scrollIntoView（三十页的作品点开卡四百多毫秒）
    assert "ensurePage(last + 1)" in picker and "thumbObs = typeof IntersectionObserver" in picker
    reader = picker[picker.index("function setReaderPage("):picker.index("function readerStep(")]
    assert ".scrollIntoView(" not in reader and "im.src = pg.src || pg.full;\n      return im;" not in picker
    # 换分类不能被上一类还没回来的下一页挡住
    assert "if (more && (remoteLoading || !remoteNext)) return;" in picker and "if (remoteLoading ||" not in picker


def test_desk_card_has_no_fixed_secretary_labels():
    """主卡上方的小标由虹夏自己起，没写就不显示；不再固定写「眼下最顺手的一步」「我先替你铺好的半步底稿」
    （2026-11-12 验收：这层外壳把寄个快递撑成了一份阅读理解）。"""
    api = (STATIC / "space" / "space-api.js").read_text(encoding="utf-8")
    view = (STATIC / "space" / "desk-view.js").read_text(encoding="utf-8")
    normalize = api[api.index("export function normalizeDesk"):api.index("export function normalizeDesk") + 2600]
    assert "|| '眼下最顺手的一步'" not in normalize and "?? '我先替你铺好的半步底稿'" not in normalize
    assert "compass.kicker ? el('div', { class: 'sp-compass-top' }" in view


def test_handoff_drawer_offers_all_three_decisions():
    """卡上写「等你点头」，点开就得能定：上线、让它重改、不要这份。原来新空间里没有「不要」，
    重复的交付只能一直挂着（2026-11-12 agy 验收：写着等你点头却找不到点头入口）。"""
    drawer = (STATIC / "space" / "workshop-drawer.js").read_text(encoding="utf-8")
    for action in ("'merge'", "'revise'", "'discard'"):
        assert f"actOnDeliverable(item.deliverableId" in drawer and action in drawer, action
    assert "关联检查已通过" not in drawer   # 上线前照实说检查和复查情况，不一律写通过
    # 点开以后也得看得懂：原来是 cloning / test_gate 这类原始代号、「工位执行脉络」和一个假浏览器
    # （用户 2026-11-12：「我都完全不知道他做了什么」）。读不到记录时不替它写一句「已通过校验」。
    for gone in ("工位执行脉络", "分支校验已就绪", "sp-ws-mock-browser", "改动通过了关联测试校验", "分支构建与局部测试已完成"):
        assert gone not in drawer.split("\n\n", 1)[1], gone
    assert "没读到这份改动的记录" in drawer
    # 每一步怎么说只在统一的表里（hakoniwa/words.py → static/words.js），抽屉自己不再写一份
    words_js = (STATIC / "words.js").read_text(encoding="utf-8")
    for kept in ("接单，开了副本", "没有人接住，这次没有复查", "当时开过预览，现在已经关了"):
        assert kept in words_js and kept not in drawer, kept
    assert "describeRunStep(ev" in drawer
    # 抽屉里逐行改动折着、想看再展开（2026-11-23 阶段 1 精简已退役服务端实时 explainDeliverable 管线）
    assert "el('summary', {}, '逐行改动')" in drawer
    assert "展开看" not in drawer   # 折叠条点开以后还写着「展开看」是自相矛盾（agy 验收），开合靠小三角表示
    assert "这里只有文件清单，没有逐行的改动内容" not in drawer
    # 回归（2026-11-12 实测）：说明没有最后那句时，抽屉里冒出了一个裸的「null」——直接调 replaceChildren 的地方不能塞 null
    import re as _re
    for call in _re.findall(r"\.replaceChildren\((?!\.\.\.)(.*?)\);", drawer, _re.S):
        assert ": null" not in call, f"replaceChildren 里直接放了可能为 null 的东西：{call[:80]}"
    # 2026-11-24 Wave 3：退役不可达的假「试一试」预览桩，抽屉直达「看改动」且不再挂空页签栏
    assert "renderCurtainMode();" in drawer and "renderPreviewMode" not in drawer and "modeSeg" not in drawer
    # 手的名字用用户认得的应用名，不用「验证手」「架构手」这类内部角色名；名字表只有一张（见 tests/test_words.py）
    api = (STATIC / "space" / "space-api.js").read_text(encoding="utf-8")
    assert "验证手" not in api and "架构手" not in api and "const HAND_LABELS" not in api


def test_empty_desk_is_pure_wallpaper_without_scrim_or_placeholder_copy():
    """主页没有卡片时只要壁纸：暗纱幕透明，不留「都处理了」或「现在没有等你定的事」。
    用户 2026-11-13：「主页没有卡片的时候我想要 只是壁纸纯享 没有这种黑遮罩」。
    有主位卡、精选卡或交付卡时不带 is-pure-wallpaper，无边界那段的暗纱仍在。"""
    view = (STATIC / "space" / "desk-view.js").read_text(encoding="utf-8")
    css = (STATIC / "space" / "space-clear.css").read_text(encoding="utf-8")
    assert "export function deskIsPureWallpaper(" in view
    assert "is-pure-wallpaper" in view and "is-empty-desk" in view
    assert "这一版台面上的事你都处理了" not in view
    assert "刚才她摆这一版时的留言" not in view
    # 纯享必须盖过默认程度：先把 --sp-veil-* 置 0，再把纱层透明藏掉
    base_at = css.index("--sp-veil-a: 0.84")
    pure_root = css.index('[data-posture="desk"]:has(.is-pure-wallpaper) {')
    pure_at = css.index('[data-posture="desk"]:has(.is-pure-wallpaper) .sp-bg-vignette')
    assert pure_root > base_at and pure_at > pure_root
    assert "--sp-veil-a: 0" in css[pure_root:css.index("}", pure_root)]
    rule = css[pure_at:css.index("}", pure_at)]
    for piece in ("background: transparent", "background-image: none", "opacity: 0", "visibility: hidden"):
        assert piece in rule, piece
    img = css[css.index(":has(.is-pure-wallpaper) .sp-bg-img.is-active"):]
    img = img[:img.index("}")]
    assert "opacity: 1" in img and "filter: none" in img
    assert '[data-posture="observatory"]:has(.is-pure-wallpaper)' not in css


def test_desk_view_actually_renders_without_reference_errors():
    """2026-11-12 线上事故：desk-view.js 的 renderCompassFolder 里引用了只在 render() 里声明的 d，
    主卡折叠栏的默认标题去掉后，整个新空间报 "d is not defined" 打不开（约五分钟）。
    语法检查查不出这种错：这里用 node 把主卡真的画一遍。"""
    import shutil
    import subprocess

    import pytest

    if shutil.which("node") is None:
        pytest.skip("要本机的 node")
    r = subprocess.run(["node", str(Path(__file__).parent / "space_deskview_scope_check.mjs")], capture_output=True, text=True, timeout=60)
    assert r.returncode == 0, r.stdout + r.stderr


def test_listening_page_reads_what_the_music_api_returns():
    """2026-11-12 线上实测过的三处，听歌页重做后仍要守住：曲库读的是接口真给的 home.recent 等（原来读不存在的 albums，
    那一栏永远是空的）；「虹夏带来的」只列在库里的、播放用曲库的歌曲编号（原来拿带歌记录的编号，点了不播）；
    暂停着不写「正在聆听」。带曲库在真浏览器里点一遍的检查在 tests/test_space_music_ui.py。"""
    space = STATIC / "space"
    lib = (space / "music-library.js").read_text(encoding="utf-8")
    all_js = "".join((space / n).read_text(encoding="utf-8") for n in ("music-stage-view.js", "music-parts.js", "music-library.js"))
    assert "h.recent" in lib and "h.newest" in lib and "h.frequent" in lib and "libData" not in all_js
    assert "s.status === 'in_library' && s.library_id" in lib and "id: s.library_id" in lib
    assert "正在聆听" not in all_js and "曲库正在同步" not in all_js
    assert "FIXTURE_SONG" not in all_js                    # 演示用的假歌不留在线上代码里
    # replaceChildren 会把 null 画成「null」四个字：传可能为空的子节点前要滤掉
    assert "page.replaceChildren(" in lib and ".filter(Boolean));" in lib


def test_music_art_playback_controls_skip_unchanged_rendering():
    """Curve-art preferences can change without repainting unchanged playback controls."""
    r = subprocess.run(
        ["node", str(Path(__file__).parent / "music_art_controls_stable_paint.mjs")],
        capture_output=True, text=True, timeout=30,
    )
    assert r.returncode == 0, (r.stdout + r.stderr)[-4000:]


def test_lyric_time_model_node_suite():
    """歌词的时间模型（逐字时间、间奏、正在唱第几条）在 node 里单测：static/space/music-lyric-model.js。"""
    import subprocess

    r = subprocess.run(["node", "--test", str(Path(__file__).parent / "test_music_lyric_model.mjs"), str(Path(__file__).parent / "test_space_lyrics_controls.mjs")], capture_output=True, text=True, timeout=60)
    assert r.returncode == 0, r.stdout[-2000:] + r.stderr[-2000:]


def test_projects_and_fleet_view_has_no_fake_percentages_or_sparklines():
    """主线与算力透镜：不截断前 4 个项目，不塞假折线默认数组或 18%/20% 假额度占用，支持切换查看机器实时资源波动曲线并从项目底册点开改动抽屉。"""
    view = (STATIC / "space" / "observatory-view.js").read_text(encoding="utf-8")
    api = (STATIC / "space" / "space-api.js").read_text(encoding="utf-8")
    cellar = (STATIC / "space" / "cellar-dialog.js").read_text(encoding="utf-8")

    assert "projects.slice(0, 4)" not in view
    for fake in ("[3, 4, 5, 6, 7]", "[2, 4, 3, 5, 6]", "Math.max(12, 100 -", "h.usagePct || 20"):
        assert fake not in view, fake
    for fake_api in ("[2, 3, 4, 3, 5, 6, 5]", "h.usage_pct ?? 18", "p.progress || 70"):
        assert fake_api not in api, fake_api

    assert "buildMachineTelemetryChart(" in view
    assert "buildReal7dPulse(" in view
    assert "'aria-pressed': String(isSel)" in view
    assert "sp-sheet-deliv-btn" in cellar and "import('./workshop-drawer.js')" in cellar


def test_awaiting_handoffs_modal_shows_why_waiting_from_state_short_without_blank_lines():
    """2026-11-13：等你验收的改动每一份要依据已有的 stateShort 用平常话看出为什么还停着
    （有冲突、没上成、等你点头），保留原本的检查和复查那行；没有 stateShort 时保持原来一行，不多出空行或空白原因。
    2026-11-15 起原来的「待验收」弹窗并进顶栏「等你定」，这些改动是那一层里的卡片。"""
    r = subprocess.run(
        ["node", str(Path(__file__).parent / "space_awaiting_handoffs_behavior.mjs")],
        capture_output=True, text=True, timeout=90,
    )
    assert r.returncode == 0, (r.stdout + r.stderr)[-4000:]


def test_decide_sheet_brings_old_today_cards_into_space():
    """2026-11-15 需求：「老版的桌面里面的今天 那种卡片式的提案 请求确认之类的做的还挺好的 … 重写一下放进新版界面」。
    新空间顶栏「等你定」：旧「今天」的排序和定事卡逻辑，新空间的样子；点了等服务器回话，能撤销，失败写明原因，Esc 能关。"""
    r = subprocess.run(
        ["node", str(Path(__file__).parent / "space_decide_behavior.mjs")],
        capture_output=True, text=True, timeout=150,
    )
    assert r.returncode == 0, (r.stdout + r.stderr)[-4000:]
    shell = (STATIC / "space" / "space-shell.js").read_text(encoding="utf-8")
    loader = (STATIC / "space" / "space-loader.js").read_text(encoding="utf-8")
    assert "data-hk-space-decide-css" in shell + "\n" + loader and "createDecideCenter" in shell
    assert (STATIC / "space" / "space-decide.css").is_file()
    css = (STATIC / "space" / "space-decide.css").read_text(encoding="utf-8")
    assert "backdrop-filter" not in css   # 二级界面不要毛玻璃（ref）


def test_space_fullscreen_toggle_and_safe_area():
    """2026-11-16 需求：「做一个全屏模式吧 最好顶上的刘海栏都能利用上」。
    顶栏有全屏入口与快捷键；壁纸铺进刘海，控件用 safe-area 垫开。"""
    shell = (STATIC / "space" / "space-shell.js").read_text(encoding="utf-8")
    icons = (STATIC / "space" / "space-icons.js").read_text(encoding="utf-8")
    shortcuts = (STATIC / "space" / "space-shortcuts.js").read_text(encoding="utf-8")
    clear = (STATIC / "space" / "space-clear.css").read_text(encoding="utf-8")
    css = (STATIC / "space" / "space.css").read_text(encoding="utf-8")
    assert "sp-fullscreen-btn" in shell and "toggleFullscreen" in shell
    assert "global.fullscreen" in shortcuts and "mod+shift+f" in shortcuts
    assert "\n  compress: '" in icons and "\n  expand: '" in icons
    assert "safe-area-inset-top" in clear and ".hk-space-root.is-fullscreen" in clear
    assert "safe-area-inset-top" in css


def test_desk_lead_card_decides_in_place_instead_of_jumping_to_chat():
    """2026-11-15 需求：「点击拍板是去是留竟然是对话 我觉得这种就完全没有智能」。
    台面主卡片关联了还在等你定的提案：选项就在卡上，点了走原来的回答接口；「虹夏先做了的」是她查过的事和两种选法的后果；
    进对话的按钮写明「到对话里聊这件事」；定完过一会儿这张卡记成做完了。"""
    r = subprocess.run(
        ["node", str(Path(__file__).parent / "space_desk_decide_behavior.mjs")],
        capture_output=True, text=True, timeout=150,
    )
    assert r.returncode == 0, (r.stdout + r.stderr)[-4000:]
    view = (STATIC / "space" / "desk-view.js").read_text(encoding="utf-8")
    assert "我们顺着你铺好的底稿推进这件事" not in view   # 不再替他往对话框里塞一句话
    assert "spIcon('arrowUpRight')" not in view          # 进对话的按钮不再画成外链箭头


def test_every_page_has_one_name_everywhere():
    """2026-11-17 顶栏改名，只去修饰语（谁定的见那次提交的说明）：
    当下台面→台面、画室听歌→听歌、整页对话→对话、机器与算力→机器、虹夏自留地→自留地，右上的「底册」→「搜索」。
    改名前同一页在各处叫法就不一样（顶栏「机器与算力」、去看看「机器」；顶栏「经济」、去看看「经营台」）。
    顶栏的名字是准：快捷键设置、虹夏听到的「他在看哪页」、「去看看」都照它。"""
    from hakoniwa import agent_ui, presence
    shell = (STATIC / "space" / "space-shell.js").read_text(encoding="utf-8")
    table = (STATIC / "space" / "space-postures.js").read_text(encoding="utf-8").split("const POSTURES = [", 1)[1].split("];", 1)[0]
    names = dict(re.findall(r"\['([a-z]+)', '([^']+)', '[a-zA-Z]+'", table))
    assert names == {"desk": "台面", "talk": "对话", "economy": "经济", "review": "复盘", "projects": "项目",
                     "fleet": "机器", "calendar": "日历",
                     "atelier": "画桌", "growth": "成长", "workshop": "工坊"}
    shortcuts = (STATIC / "space" / "space-shortcuts.js").read_text(encoding="utf-8")
    assert "POSTURES.map(([id, label" in shortcuts
    for pid, name in names.items():
        assert presence.POSTURE_LABELS[pid] == name, pid
        if pid in agent_ui.PAGES:
            assert agent_ui.PAGES[pid] == name, pid
    assert "el('span', {}, '搜索'), searchKbd" in shell and "底册'), searchKbd" not in shell
    for old in ("当下台面", "画室听歌", "整页对话", "机器与算力", "虹夏自留地"):
        assert f"'{old}'" not in table and f"同看 · {old}" not in shell and f"同处 · {old}" not in shell


def test_growth_hash_switches_like_calendar_and_cinema():
    """成长页挂进导航后漏在地址识别名单外：箱庭已打开时把地址改成 #/space/growth，画面和顶栏仍停在上一页。

    识别走和日历、放映厅同一份名单。1280×800 与 390×844 都从放映厅改地址进去，再离开再回来。
    """
    behavior = subprocess.run(
        ["node", str(Path(__file__).parent / "space_growth_hash_behavior.mjs")],
        capture_output=True, text=True, timeout=120,
    )
    assert behavior.returncode == 0, (behavior.stdout + behavior.stderr)[-4000:]


def test_gallery_reveal_and_topbar_tooltips_never_scroll_space_root():
    """进看图页后不能再把 .hk-space-root 横向偷滚卡死，顶栏长提示也不得把 .sp-topbar 撑超视口；
    窄屏（≤720px）看图工具条改为两行排布，分类横滑胶囊独占第二行全宽且不遮挡首行图片。"""
    css = (STATIC / "space" / "space.css").read_text(encoding="utf-8")
    root_block = css.split("/* ---------- 严谨三段式视口主骨架 ---------- */", 1)[1].split("}", 1)[0]
    assert "overflow: clip;" in root_block
    gal = (STATIC / "space" / "space-gallery.css").read_text(encoding="utf-8")
    assert "flex-wrap: wrap;" in gal and "flex-basis: 100%;" in gal
    picker = (STATIC / "space" / "wallpaper-picker.js").read_text(encoding="utf-8")
    reveal_block = picker.split("    reveal(", 1)[1].split("hasBackLayer()", 1)[0]
    assert "scrollIntoView" not in reveal_block and "centerActiveCat" in reveal_block
    behavior = subprocess.run(
        ["node", str(Path(__file__).parent / "space_gallery_scroll_bleed_behavior.mjs")],
        capture_output=True, text=True, timeout=120,
    )
    assert behavior.returncode == 0, (behavior.stdout + behavior.stderr)[-4000:]


def test_global_search_quick_actions_instant_jump_and_launchpad_auto_close():
    """全局搜索空态显示 4 个高频快捷胶囊（记一笔原地记账不切页、记日程/写信/换壁纸直达）、
    输入中文/拼音/英文别名 0ms 即时命中顶部「直达」区且保留未选中回车问她；启动台切页/hashchange 自动关闭。"""
    behavior = subprocess.run(
        ["node", str(Path(__file__).parent / "space_search_jump_behavior.mjs")],
        capture_output=True, text=True, timeout=120,
    )
    assert behavior.returncode == 0, (behavior.stdout + behavior.stderr)[-4000:]
    launchpad = subprocess.run(
        ["node", str(Path(__file__).parent / "space_launchpad_focus_behavior.mjs")],
        capture_output=True, text=True, timeout=120,
    )
    assert launchpad.returncode == 0, (launchpad.stdout + launchpad.stderr)[-4000:]


def test_economy_mobile_tracks_chart_readout_and_recent_actions_never_clip():
    """390×844 手机经济页四轨胶囊单行不折字、三条账本曲线（个人收支/合伙卡牌/自营生意）头部无溢出且读数与明细按钮不超卡片与视口；
    1280×800 桌面端保持原有横向一行排布无退化。"""
    behavior = subprocess.run(
        ["node", str(Path(__file__).parent / "space_economy_responsive_behavior.mjs")],
        capture_output=True, text=True, timeout=120,
    )
    assert behavior.returncode == 0, (behavior.stdout + behavior.stderr)[-4000:]


def test_mac_notch_settings_panel_wiring():
    """Mac 客户端在「设置」中显示「灵动岛」分页（普通网页不显示），支持实时同步与直达打开。"""
    notch_panel = (STATIC / "space" / "settings-notch.js").read_text(encoding="utf-8")
    settings = (STATIC / "space" / "space-settings.js").read_text(encoding="utf-8")
    shell = (STATIC / "space" / "space-shell.js").read_text(encoding="utf-8")
    shim = (Path(__file__).resolve().parents[1] / "clients" / "mac" / "Resources" / "shim.js").read_text(encoding="utf-8")

    assert "export function createNotchSettingsPanel" in notch_panel
    for key in ("triggerMode", "hoverDelaySec", "gestureEnabled", "hapticEnabled",
                "animStyle", "sizePreset", "albumGlow", "screenMode", "hideInFullscreenApps",
                "earMusic", "earFocus", "earBurn", "autoOpenShelfOnDrag", "defaultTab", "enabledTabs"):
        assert key in notch_panel, key
    assert "setNotchPrefs" in notch_panel and "previewNotch" in notch_panel
    assert "window.__hkShell?.modules" in settings and "key: 'notch'" in settings
    assert "window.__hkOpenSettings = (tab)" in shell and "initialTab" in shell
    for fn in ("requestNotchPrefs", "setNotchPrefs", "previewNotch", "onNotchPrefs", "musicSeek"):
        assert fn in shim, fn


def test_wave4_ux_redtests_and_focus_rollback_behavior():
    """Wave 4 回归：壁纸永久删非阻塞 confirmDialog 与焦点归还、简报开关、待办保焦与失败回滚、日程空白校验与防误删复位、手机触控热区。"""
    behavior = subprocess.run(
        ["node", str(Path(__file__).parent / "space_ux_redtests_behavior.mjs")],
        capture_output=True, text=True, timeout=120,
    )
    assert behavior.returncode == 0, (behavior.stdout + behavior.stderr)[-4000:]


def test_wave5_hci_primitives_behavior():
    """Wave 5 HCI 原语回归：浮层视口碰撞/裁剪、焦点归还与 LIFO 退栈/IME 防误关、⌘K 缩写跳字与 combobox 无障碍、移动端软键盘 visualViewport 适配。"""
    behavior = subprocess.run(
        ["node", str(Path(__file__).parent / "space_hci_primitives_behavior.mjs")],
        capture_output=True, text=True, timeout=120,
    )
    assert behavior.returncode == 0, (behavior.stdout + behavior.stderr)[-4000:]
