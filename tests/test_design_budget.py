"""设计系统护栏（2026-11-09 苹果化第 0、1 批，规范见 docs/design-system.md）。

1. 设计变量文件 static/ui/tokens.css 在 app.css 之前引入，旧变量名只是别名。
2. 文字配色的对比度按 WCAG 公式验算：主次文字、强调色、主按钮上的字，浅色深色都要过线。
3. 「只降不升」预算：app.css 经典区（桌面形态段之前）的 !important、写死的字号种类、色值种类、毛玻璃、写死的圆角种类不许变多
   （用 tokens.css 的 var(--text-*) / var(--r-*) 不算），
   最小字号不低于 11px。迁完一页、删掉旧样式后，把下面的数字改小。桌面形态段归前端会话管，这里不卡它。
"""

from __future__ import annotations

import re
from pathlib import Path

from hakoniwa import server

STATIC = Path(server.__file__).parent / "static"
TOKENS = STATIC / "ui" / "tokens.css"
COMPONENTS = STATIC / "ui" / "components.css"
APP_CSS = STATIC / "app.css"
OS_MARKER = "★ NIJIKA OS × SPOTLIGHT DYNAMIC ISLAND"

# 第 3 批之后的数字（2026-11-19 裁剪 6403 行旧经典/桌面死样式后同步收紧）。只许改小。
BUDGET = {"important": 36, "font_sizes": 2, "hex": 99, "backdrop": 4, "radius": 8}
APP_CSS_MAX_LINES = 7850


def _classic_css() -> str:
    css = APP_CSS.read_text(encoding="utf-8")
    assert OS_MARKER in css, "找不到桌面形态段的起始注释；改了它的话同步改这里的 OS_MARKER"
    return css[: css.index(OS_MARKER)]


def _block(css: str, selector: str) -> str:
    """取某个选择器第一个块里的声明（不处理嵌套，tokens.css 里够用）。"""
    i = css.index(selector)
    j = css.index("{", i)
    return css[j + 1 : css.index("}", j)]


def _vars(block: str) -> dict[str, str]:
    return {m.group(1): m.group(2).strip() for m in re.finditer(r"(--[\w-]+)\s*:\s*([^;]+);", block)}


def _lum(hex_: str) -> float:
    h = hex_.lstrip("#")
    if len(h) == 3:
        h = "".join(c * 2 for c in h)
    rgb = [int(h[i : i + 2], 16) / 255 for i in (0, 2, 4)]
    lin = [c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4 for c in rgb]
    return 0.2126 * lin[0] + 0.7152 * lin[1] + 0.0722 * lin[2]


def contrast(a: str, b: str) -> float:
    la, lb = _lum(a), _lum(b)
    return (max(la, lb) + 0.05) / (min(la, lb) + 0.05)


def test_contrast_formula_matches_wcag_reference():
    assert round(contrast("#000000", "#FFFFFF"), 1) == 21.0
    assert round(contrast("#8c7d6e", "#f7f1e5"), 2) == 3.54   # 第 1 批之前的次要文字，不过线


def test_tokens_load_before_app_css_and_old_names_alias_them():
    html = (STATIC / "index.html").read_text(encoding="utf-8")
    assert html.index("/static/ui/tokens.css") < html.index("/static/ui/components.css") < html.index("/static/app.css")
    root = _vars(_block(APP_CSS.read_text(encoding="utf-8"), ":root {"))
    for old, new in {"--paper": "--bg", "--panel": "--bg-elevated", "--ink": "--label", "--muted": "--label-2", "--line": "--separator"}.items():
        assert root[old] == f"var({new})", f"{old} 应该是 {new} 的别名"
    assert "!important" not in TOKENS.read_text(encoding="utf-8")


def test_text_colors_meet_contrast_in_light_and_dark():
    css = TOKENS.read_text(encoding="utf-8")
    light = _vars(_block(css, ":root {"))
    dark = _vars(_block(css, ':root[data-theme="dark"]'))
    media_dark = _vars(_block(css, ':root:not([data-theme="light"])'))
    assert {k: v for k, v in media_dark.items()} == {k: dark[k] for k in media_dark}, "跟系统的深色块和手动深色块要一样"
    for name, t in (("浅色", light), ("深色", dark)):
        for surface in ("--bg", "--bg-elevated"):
            for text, need in (("--label", 7.0), ("--label-2", 4.5), ("--accent", 4.5)):
                ratio = contrast(t[text], t[surface])
                assert ratio >= need, f"{name} {text} 在 {surface} 上只有 {ratio:.2f}:1，要 ≥ {need}"
        assert contrast(t["--on-accent"], t["--accent"]) >= 4.5, f"{name}主按钮上的字对比度不够"
        assert contrast(t["--danger"], t["--bg-elevated"]) >= 4.5
        assert contrast("#FFFFFF", t["--danger-fill"]) >= 4.5, f"{name}红色实心按钮上的白字对比度不够"
        assert contrast(t["--success"], t["--bg-elevated"]) >= 4.5


def test_type_scale_minimum_is_11px():
    css = TOKENS.read_text(encoding="utf-8")
    for m in re.finditer(r"--text-[\w-]+:\s*([0-9.]+)rem", css):
        assert float(m.group(1)) * 16 >= 11, m.group(0)
    for m in re.finditer(r"font-size:\s*([0-9.]+)(px|rem)\b", _classic_css()):
        px = float(m.group(1)) * (16 if m.group(2) == "rem" else 1)
        assert px >= 11, f"经典区有小于 11px 的字：{m.group(0)}"


def test_classic_css_budget_only_goes_down():
    css = _classic_css()
    now = {
        "important": css.count("!important"),
        "font_sizes": len({v for v in (re.sub(r"\s+", " ", x).strip() for x in re.findall(r"font-size:\s*([^;}]+)", css)) if not v.startswith("var(--text-")}),
        "hex": len({h.lower() for h in re.findall(r"#[0-9a-fA-F]{6}\b|#[0-9a-fA-F]{3}\b", css)}),
        "backdrop": len(re.findall(r"(?<!-webkit-)backdrop-filter\s*:", css)),
        "radius": len({v for v in (re.sub(r"\s+", " ", x).strip() for x in re.findall(r"border-radius:\s*([^;}]+)", css)) if not v.startswith("var(--r-")}),
    }
    over = {k: (now[k], BUDGET[k]) for k in BUDGET if now[k] > BUDGET[k]}
    assert not over, f"经典区样式超预算（现在, 上限）：{over}。用 static/ui/tokens.css 的变量，别新加写死的值"


def test_components_use_only_tokens():
    css = COMPONENTS.read_text(encoding="utf-8")
    assert "!important" not in css
    assert not re.findall(r"#[0-9a-fA-F]{3,8}\b", css), "组件里不写死色值，用 tokens.css 的变量"


def test_no_native_browser_dialogs():
    """第 2 批：确认用 lib.js 的 confirmDialog，邀请码用弹层，不再用 window.confirm / prompt / alert。"""
    files = [*STATIC.glob("*.js"), *(STATIC / "views").glob("*.js")]
    hits = [f"{f.name}:{n}" for f in files for n, line in enumerate(f.read_text(encoding="utf-8").splitlines(), 1)
            if re.search(r"window\.(confirm|prompt|alert)\(|(?<![\w.])(confirm|prompt|alert)\(", line)]
    assert not hits, f"还在用浏览器原生弹窗：{hits}"
    lib = (STATIC / "lib.js").read_text(encoding="utf-8")
    for name in ("export function confirmDialog", "export function sheet", "export const showInviteCode"):
        assert name in lib
    invite = lib[lib.index("export const showInviteCode"):]
    invite = invite[: invite.index("\n};") ]
    assert "sheet(" in invite and "clipboard" in invite, "邀请码要用弹层显示并能复制"


def test_classic_dark_rules_also_follow_system_dark():
    """回归（2026-11-09）：对话输入框、开启新对话按钮写死白色渐变，深色只写在 [data-theme="dark"] 下；
    主题选「跟随系统」时根元素没有 data-theme，系统深色里它们成了白底、字看不清。
    经典区按选择器写的深色规则必须同时有跟随系统的那一份；能用 tokens.css 变量的就别写深色规则。"""
    css = _classic_css()
    for m in re.finditer(r'\[data-theme="dark"\]\s+([^{,]+?)\s*[{,]', css):
        sel = m.group(1).strip()
        assert f':root:not([data-theme="light"]) {sel}' in css, f"{sel} 只有手动深色的规则，跟随系统深色时不生效"
    for sel in (".nijika-input-pill {", ".nijika-brief-card {", ".chat-pending-top {"):   # owui-placeholder-hero / owui-newchat-btn 已随旧经典页删除
        body = _block(css, "\n" + sel)
        assert "#fff" not in body.lower() and "var(--bg-elevated)" in body, f"{sel} 的底色要用 var(--bg-elevated)"


def test_classic_chat_hides_desktop_only_bubble_parts():
    """经典对话页没有 Telegram 式气泡样式，尾巴和气泡内时间会变成散落的小三角和重复时间。"""
    assert ".chat-bubble .tg-tail-wrap,\n.chat-bubble .tg-msg-meta { display: none; }" in _classic_css()


def test_classic_composer_send_button_on_the_right():
    """经典页输入框：上面输入，下面左工具右发送（原来三段竖着堆，发送按钮落在左下角）。"""
    css = _classic_css()
    assert 'grid-template-areas: "input input" "tools send";' in css


def test_collapsible_buttons_use_matching_icons():
    """折叠面板按钮原来一律是加号，还有标签里自带「+ 」变成两个加号。"""
    forms = (STATIC / "forms.js").read_text(encoding="utf-8")
    assert "export function collapsible(label, buildBody, { icon: iconName = 'plus' } = {})" in forms
    views = {f.name: f.read_text(encoding="utf-8") for f in (STATIC / "views").glob("*.js")}
    assert not any("collapsible('+ " in s for s in views.values()), "标签里不要再写「+ 」，图标由 collapsible 给"


def test_segmented_control_stays_on_one_line():
    """分段控件一行排开、放不下横向滑动，不折行（2026-11-09 手机资源页的六段折成三行）；只留一份规则。"""
    css = _classic_css()
    block = _block(css, "\n.subtabs {")
    assert "flex-wrap: nowrap" in block and "overflow-x: auto" in block
    assert css.count("\n.subtabs {") == 1


def test_phone_banner_keeps_art_as_side_strip():
    """手机上页顶横幅原来插画 16:9 铺满宽度，加上文字占掉整个首屏；现在插画缩成右边一窄条。"""
    css = _classic_css()
    i = css.index("@media (max-width: 743px) {\n  .nijika-companion-banner {")
    block = css[i: css.index("\n}\n", i)]
    assert "grid-template-columns: minmax(0, 1fr) 96px" in block and "aspect-ratio: 16 / 9" not in block


def test_people_cards_have_no_tape_decoration():
    """人脉旧经典页（views/people.js）已退役，确认胶带装饰与旧列表样式不回流。"""
    css = _classic_css()
    assert ".polaroid-people-grid > li::before" not in css


def test_phone_rows_put_actions_below_content():
    """手机上带操作按钮的行：按钮挪到内容下面一行。"""
    css = _classic_css()
    assert ".ledger-row:has(> .q-acts) > .q-titles { flex: 1 1 100%; min-inline-size: 0; }" in css


def test_reviews_generate_buttons_live_outside_banner():
    """回顾页「写今日早报 / 做晚间整理…」五个按钮原来塞在横幅里，手机上把横幅撑到 340px；现在在横幅下面一行。"""
    js = (STATIC / "views" / "reviews.js").read_text(encoding="utf-8")
    banner = js[js.index("const reviewsBanner"): js.index("render(host,")]
    assert "genBar" not in banner
    assert "reviewsBanner,\n    genBar,\n    runOut," in js


def test_app_css_lines_only_shrink():
    """2026-11-19 裁剪 6403 行退役旧样式后的硬行数上限，防止 app.css 再次膨胀。"""
    lines = APP_CSS.read_text(encoding="utf-8").count("\n")
    assert lines <= APP_CSS_MAX_LINES, f"app.css 行数反弹：{lines} > {APP_CSS_MAX_LINES}"


def test_composer_mode_pills_use_svg_icons_and_aria_pressed():
    """对话输入框「✦ 深想」「✎ 随手记」原来用字符当图标、开启时在文字后面拼「×」。
    现在用 lib.js 的 SVG 图标，开关状态用 aria-pressed 表达；没人调用的 createChatQuickPills 删掉。"""
    core = (STATIC / "views" / "chat-core.js").read_text(encoding="utf-8")
    assert "'✦ 深想" not in core and "'✎ 随手记" not in core and "createChatQuickPills" not in core
    assert "icon('sparkles'), el('span', {}, '深想')" in core and "setAttribute('aria-pressed', String(isDeep))" in core


def test_no_rules_for_removed_decorations():
    """2026-11-09 删掉了只针对已不存在元素的样式（对话气泡小人、思考行、页顶旧横幅、拍立得、星空均衡器等），
    !important 85 → 79。这些类名在 JS/HTML 里已经没有，不要再加回 app.css。"""
    css = APP_CSS.read_text(encoding="utf-8")
    for k in ("owui-task-items", "starry-eq", "nijika-brief-stamp", "bento-thinking-row", "page-hero-banner",
              "bento-speech-bubble", "spatial-cursor-glow", "nijika-hero-polaroid"):
        assert f".{k}" not in css, k


def test_long_chat_replies_collapse_by_length():
    """2026-11-09 用户：查证出来一大串很长的字很难看。原来按段落数（>7）折叠，一个很长的列表只算一段折不住；
    现在超过 LONG_REPLY_CHARS 字的回复先显示开头几行，「展开全文 / 收起」。"""
    js = (STATIC / "views" / "chat-core.js").read_text(encoding="utf-8")
    assert "const LONG_REPLY_CHARS = 420;" in js and "if (cleaned.length > LONG_REPLY_CHARS)" in js
    assert "展开其余回复内容" not in js
    css = COMPONENTS.read_text(encoding="utf-8")
    assert ".chat-md.is-collapsible.is-collapsed {" in css and ".chat-more-btn {" in css


def test_legacy_settings_shell_is_removed():
    """2026-11-23：旧后台设置壳（views/settings.js）彻底退役删除，新空间使用原生六分页设置且无假深浅色开关与空「更多」页。"""
    assert not (STATIC / "views" / "settings.js").exists()
    js = (STATIC / "space" / "space-settings.js").read_text(encoding="utf-8")
    assert "../views/settings.js" not in js
    assert "hk-theme" not in js and "旧版功能留在这里" not in js
    for gone in ("skin-gallery-desc", "skin-cap-tag", "skin-gallery-swatches", "skin-gallery-mascot", "skin-handnote"):
        assert gone not in APP_CSS.read_text(encoding="utf-8"), gone


def test_stopped_turn_says_what_took_effect():
    """vision「用户取消或停止」：要清楚停了什么、已生效什么、原话还能接着做。原来只写「已停下这一轮」。"""
    js = (STATIC / "views" / "chat-core.js").read_text(encoding="utf-8")
    assert "const stopSummary = (r, originalText) =>" in js
    assert "'没有改动任何记录。'" in js and "'接着做完'" in js
    assert "stopSummary(t, userText)" in js and "stopSummary(r, displayUserText)" in js
    assert "'已停下这一轮。'" not in js


def test_only_two_page_forms_remain():
    """docs/design-system.md「两种形态的定位」（2026-11-09 用户决定）：桌面形态日常用、经典网页当后台。
    早期的「箱庭漫游 / 画报跨页 / 手账拼贴桌」仍能切进去，CSS 里还有 36 条专门规则（带 8 个 !important）；撤掉，存过的旧值按经典网页打开。"""
    spatial = (STATIC / "spatial.js").read_text(encoding="utf-8")
    assert "export const FORM_ORDER = ['os', 'classic'];" in spatial
    assert "if (RETIRED_FORMS.includes(saved)) return 'classic';" in spatial
    css = APP_CSS.read_text(encoding="utf-8")
    assert not re.search(r'\[data-form="(room|magazine|desk)"\]', css)


def test_classic_rules_use_semantic_colors_not_hardcoded():
    """经典区里写死在具体规则上的颜色（不是皮肤调色板定义）换成语义变量（2026-11-09）：
    「替我处理」红橙渐变 → 主按钮；目标圆环琥珀 / 鼠尾草 → --warning / --success；白边、气泡底 → --bg-elevated。
    只剩遮罩里用来控制透明度的 #000。"""
    css = _classic_css()
    rule_hex = set()
    for m in re.finditer(r"([^{}]+)\{([^{}]*)\}", css):
        for d in m.group(2).split(";"):
            if not d.strip().startswith("--"):
                rule_hex |= {h.lower() for h in re.findall(r"#[0-9a-fA-F]{6}\b|#[0-9a-fA-F]{3}\b", d)}
    assert rule_hex <= {"#000"}, rule_hex


def test_toast_action_contract():
    """撤销按钮要和提示文字同色，强调色在反色底上看不清；toast 支持 action 选项。"""
    lib = (STATIC / "lib.js").read_text(encoding="utf-8")
    assert "export function toast(msg, kind = 'ok', { action } = {})" in lib
    comp = COMPONENTS.read_text(encoding="utf-8")
    assert "color: var(--bg);" in _block(comp, ".toast-pop .toast-act {"), "撤销按钮要和提示文字同色，强调色在反色底上看不清"


def test_small_controls_get_44pt_hit_area_on_phone():
    """回归（2026-11-09）：手机上对话页图标按钮 28×24、回复按钮高 27、人名和服务名链接高 24–27，低于 HIG 移动端 44。
    外观不变，手机上用透明伪元素把点击区扩到至少 44。"""
    css = _classic_css()
    i = css.index("@media (max-width: 743px), (pointer: coarse) {\n  :is(.owui-icon-btn, .chat-act-btn, .linkish, a.pname, button.pname, a.sname) { position: relative; }")
    block = css[i: css.index("\n}\n", i)]
    assert "::after" in block and "calc((100% - 44px) / 2)" in block


def test_page_head_has_gap_and_compact_tiles_do_not_stretch():
    """回归（2026-11-09）：标题行和下面的面板卡之间保留间距。"""
    css = _classic_css()
    assert ".head + .panel-card { margin-block-start: 12px; }" in css



def test_classic_rules_use_color_tokens_not_hex():
    """经典区的写死色值只许出现在设计变量的定义里（皮肤调色板），样式规则一个都不许有（2026-11-09 清零：
    飘浮音符的 #f59e0b 改成 var(--nijika-gold)，遮罩的 #000 改成 black）。hex 预算数的是种类，混着调色板，卡不住这件事。"""
    css = _classic_css()
    decls = re.findall(r"(?:^|[;{\s])([a-zA-Z-]+)\s*:\s*([^;{}]+);", css)
    bad = [f"{p}: {v.strip()[:60]}" for p, v in decls if not p.startswith("--") and re.search(r"#[0-9a-fA-F]{3,8}\b", v)]
    assert not bad, "样式规则里写死了色值，用 tokens.css 或皮肤变量：\n" + "\n".join(bad)


def test_appearance_settings_speak_plainly_with_real_switches():
    """设置里一律使用自然人话与系统拨动开关（ui-switch），不露内部取值与技术黑话。"""
    for rel in ("space/space-settings.js", "space/settings-models.js", "space/her-routines.js"):
        js = (STATIC / rel).read_text(encoding="utf-8")
        for bad in ("(light dark)", "(light)", "(dark)", "sprite-gen", "2.5D", "Canvas", "Bento", "'已开启'", "明暗外观模式"):
            assert bad not in js, (rel, bad)
        assert "role: 'switch'" in js and "class: 'ui-switch'" in js, rel


def test_nijika_os_css_budget_and_material_discipline():
    """ACT-504（docs/archive/optimization_plan.md §2.4 D5.4 & docs/design-system.md）：
    从 app.css 第一个 'NIJIKA OS' 标记起到文件末尾：
    1. !important 数量 <= 15（验收线 <= 20），且仅用于 [hidden] 与 prefers-reduced-* 无障碍覆盖；
    2. 裸 hex 色值（#[0-9a-fA-F]{3,8}\\b）<= 5（验收线 <= 10），统一消费语义 CSS 变量；
    3. 内容层（长文阅读台、窗口内卡片、聊天气泡）用纯色不糊毛玻璃；音乐组件保留通透特色（不强盖纯色底）。"""
    raw = APP_CSS.read_text(encoding="utf-8")
    m = re.search(r"NIJIKA OS", raw)
    assert m is not None, "app.css 缺少 NIJIKA OS 区段标记"
    nijika_css = raw[m.start():]

    imp_cnt = nijika_css.count("!important")
    hex_matches = re.findall(r"#[0-9a-fA-F]{3,8}\b", nijika_css)
    assert imp_cnt <= 15, f"NIJIKA OS 区段 !important 超标：{imp_cnt} > 15"
    assert len(hex_matches) <= 5, f"NIJIKA OS 区段裸 hex 超标：{len(hex_matches)} > 5 ({hex_matches})"

    # 校验长文阅读台与助手气泡均为 backdrop-filter: none，且未在 NIJIKA OS 区段强盖音乐组件 .omw-* / .om-*
    assert ".os-making-reader" in nijika_css and "backdrop-filter: none;" in _block(nijika_css, ".os-making-reader {")
    assert ".omw-" not in nijika_css, "保留音乐界面用户认可的透明特色（docs/vision.md:107）"


# 新空间主战场（hakoniwa/static/space/*.css）只减不增硬预算（2026-11-19 纳入真门禁，结束 2 万行脱管）
SPACE_CSS_BUDGET = {"important": 38, "half_px_font": 125}


def test_space_css_budget_only_shrinks():
    space_dir = STATIC / "space"
    raw = "\n".join(p.read_text(encoding="utf-8") for p in sorted(space_dir.glob("*.css")))
    imp_cnt = len(re.findall(r"!important", raw))
    half_px_cnt = len(re.findall(r"font-size\s*:\s*\d+\.5px", raw))
    assert imp_cnt <= SPACE_CSS_BUDGET["important"], (
        f"hakoniwa/static/space/*.css 的 !important 涨了：{imp_cnt} > {SPACE_CSS_BUDGET['important']}。禁止继续叠加 !important 膏药。"
    )
    assert half_px_cnt <= SPACE_CSS_BUDGET["half_px_font"], (
        f"hakoniwa/static/space/*.css 的半像素字号（*.5px）涨了：{half_px_cnt} > {SPACE_CSS_BUDGET['half_px_font']}。请改用 tokens.css 标准字阶。"
    )

