"""箱庭新空间 interface-details 手感打磨回归测试（2026-11-27）。"""

from __future__ import annotations

import json
import re
import subprocess
from pathlib import Path

from hakoniwa import server

STATIC = Path(server.__file__).parent / "static"
SPACE = STATIC / "space"


def test_code_fence_enter_behavior_in_conversation_draft():
    """对话输入栏在未闭合 Markdown 代码块内按回车应换行而非直接发送。"""
    js_path = (SPACE / "conversation-draft.js").resolve()
    script = f"""
import {{ isCaretInCodeFence }} from {json.dumps(js_path.as_uri())};
const cases = [
  ['hello', 5, false],
  ['```js\\nconst a = 1', 17, true],
  ['```js\\nconst a = 1\\n```\\nnext', 26, false],
  ['~~~py\\nprint(1)', 14, true],
  ['```\\na\\n```\\n```\\nb', 15, true],
];
for (const [text, pos, expect] of cases) {{
  const got = isCaretInCodeFence(text, pos);
  if (got !== expect) {{
    console.error('MISMATCH', {{ text, pos, expect, got }});
    process.exit(1);
  }}
}}
console.log('OK');
"""
    res = subprocess.run(["node", "--input-type=module", "-e", script], capture_output=True, text=True, check=False)
    assert res.returncode == 0, res.stderr or res.stdout


def test_all_audited_enter_inputs_guard_cjk_ime():
    """体检发现的 9 处输入框 Enter 监听均具备 CJK IME 组字保护。"""
    targets = [
        ("cellar-dialog.js", r"e\.key === 'Enter' && !e\.isComposing && e\.keyCode !== 229"),
        ("mail-view.js", r"e\.key === 'Enter' && !e\.isComposing && e\.keyCode !== 229"),
        ("cinema-view.js", r"e\.key === 'Enter' && !e\.isComposing && e\.keyCode !== 229"),
        ("music-parts.js", r"e\.key === 'Enter' && !e\.isComposing && e\.keyCode !== 229"),
        ("atelier-view.js", r"ev\.key === 'Enter' && !ev\.isComposing && ev\.keyCode !== 229"),
        ("atelier-view.js", r"e\.key === 'Enter' && !e\.isComposing && e\.keyCode !== 229"),
        ("review-view.js", r"ev\.key === 'Enter' && !ev\.isComposing && ev\.keyCode !== 229"),
        ("wallpaper-picker.js", r"ev\.key === 'Enter' && !ev\.isComposing && ev\.keyCode !== 229"),
        ("her-routines.js", r"e\.key === 'Enter' && !e\.isComposing && e\.keyCode !== 229"),
    ]
    for fname, pat in targets:
        text = (SPACE / fname).read_text(encoding="utf-8")
        assert re.search(pat, text), f"{fname} 缺少 IME 组字保护: {pat}"


def test_scroll_containment_cursor_restraint_and_mask_scrollbar_gap():
    """横向防后退、嵌套滚动隔离、原生光标收敛、渐隐不压滚动条与小叉号热区外扩。"""
    clear_css = (SPACE / "space-clear.css").read_text(encoding="utf-8")
    space_css = (SPACE / "space.css").read_text(encoding="utf-8")
    talk_css = (SPACE / "space-talk.css").read_text(encoding="utf-8")
    motion_css = (SPACE / "space-motion.css").read_text(encoding="utf-8")

    assert "overscroll-behavior-x: none;" in clear_css
    assert "overscroll-behavior: contain;" in clear_css
    assert ".sp-top-tip" in clear_css and ".is-mod-hint" in clear_css
    assert "cursor: default;" in clear_css
    assert "mask-composite: add;" in space_css
    assert "mask-composite: add;" in clear_css
    assert ".sp-talk-file-x::after" in talk_css
    assert "spring-bouncy" not in motion_css


def test_t3_iframe_shortcut_bridge_and_topbar_polish():
    """顶栏具备共享提示、修饰键提示与重按回顶；favicon 支持浅色模式（旧 /t3-app/ iframe 桥接已于 Step 2D 退役）。"""
    shell_js = (SPACE / "space-shell.js").read_text(encoding="utf-8")
    icon_svg = (STATIC / "icon.svg").read_text(encoding="utf-8")

    assert "sp-top-tip" in shell_js and "is-mod-hint" in shell_js and "resetCurrentPosture" in shell_js
    assert "prefers-color-scheme: light" in icon_svg


def test_web_full_audit_batch1_regressions():
    """第一批全站 Web 手感体检修复回归检查。"""
    mail_js = (SPACE / "mail-view.js").read_text(encoding="utf-8")
    wp_js = (SPACE / "wallpaper-picker.js").read_text(encoding="utf-8")
    sanc_js = (SPACE / "sanctuary-view.js").read_text(encoding="utf-8")
    cal_js = (SPACE / "calendar-view.js").read_text(encoding="utf-8")
    cin_js = (SPACE / "cinema-view.js").read_text(encoding="utf-8")
    ask_tsx = (Path(server.__file__).resolve().parents[1] / "frontend" / "src" / "ask.tsx").read_text(encoding="utf-8")
    ask_css = (Path(server.__file__).resolve().parents[1] / "frontend" / "src" / "ask.css").read_text(encoding="utf-8")

    # 邮箱发完退出写信态、不销毁焦点的 syncListSelection、空态/报错恢复按钮
    assert "syncListSelection" in mail_js
    assert "keepComposeOnLoad = false;\n        readPane.replaceChildren();" in mail_js
    # 看图 Spotlight 先判 IME 再 preventDefault、翻页可取消
    assert "if (ev.isComposing || ev.keyCode === 229) return;" in wp_js
    assert "syncSpotSelection" in wp_js
    # 自留地收藏不重刷 iframe
    assert "syncHeartBtn" in sanc_js
    # 日历整串删除二次确认与时间区间校验
    assert "结束时间需要晚于开始时间" in cal_js
    # 放映厅不再用 window.prompt、切窗复位 2x 速
    assert "window.prompt(" not in cin_js
    assert "window.addEventListener('blur', resetHoldSpeed)" in cin_js
    # React 整页对话代码块回车换行、去高频回弹、热区外扩
    assert "isCaretInCodeFence" in ask_tsx
    assert "scale var(--dur-spring-snappy)" not in ask_css
    assert ".ask-topic-x::after" in ask_css


def test_debrowserize_gesture_and_native_feel_across_web_and_mac():
    """全站脱浏览器化：禁用两指前进后退手势、拦截纯 UI 浏览器右键与幽灵拖图、收敛非链接手型光标。"""
    repo = Path(server.__file__).resolve().parents[1]
    space_css = (SPACE / "space.css").read_text(encoding="utf-8")
    clear_css = (SPACE / "space-clear.css").read_text(encoding="utf-8")
    shell_js = (SPACE / "space-shell.js").read_text(encoding="utf-8")
    mac_win = (repo / "clients" / "mac" / "Sources" / "ShellWindowController.swift").read_text(encoding="utf-8")
    mac_app = (repo / "clients" / "mac" / "Sources" / "AppDelegate.swift").read_text(encoding="utf-8")
    mac_shim = (repo / "clients" / "mac" / "Resources" / "shim.js").read_text(encoding="utf-8")

    # 1. 根级禁用两指横滑前进/后退与越界回弹
    assert "html:has(body.is-space-mode)" in space_css
    assert "overscroll-behavior: none;" in space_css
    assert "overscroll-behavior-x: none;" in space_css

    # 2. 全局防误选字（内容阅读区显式放行）+ 防图片/链接幽灵拖拽 + 纯 UI 拦截浏览器右键菜单
    assert "user-select: none;" in clear_css and "user-select: text;" in clear_css
    assert "-webkit-user-drag: none;" in clear_css
    assert "spaceRoot.addEventListener('contextmenu'" in shell_js
    assert "spaceRoot.addEventListener('dragstart'" in shell_js

    # 3. Mac 外壳彻底禁用浏览器双指前进后退、整页捏合缩放、链接预览与浏览器右键项
    assert "allowsBackForwardNavigationGestures = false" in mac_win
    assert "allowsBackForwardNavigationGestures = true" not in mac_win
    assert "allowsMagnification = false" in mac_win
    assert "allowsLinkPreview = false" in mac_win
    assert "override func willOpenMenu(" in mac_win
    assert "WKMenuItemIdentifierGoBack" in mac_win and "WKMenuItemIdentifierReload" in mac_win
    assert "func goBack(" not in mac_win and "func goForward(" not in mac_win
    assert "AppDelegate.goBack" not in mac_app and "AppDelegate.goForward" not in mac_app
    assert "cursor:pointer" not in mac_shim and "cursor: pointer" not in mac_shim

    # 4. 所有新空间样式表中 cursor: pointer 仅允许出现在真实链接选择器上
    keep_link = re.compile(
        r'a\[href\]|\[role="link"\]|\.sp-turn-link\b|\.ask-link\b|\.sp-cm-ext\b'
        r'|\.sp-cin-link\b|\.say-link\b|\.spm-link\b|\.spm-linkish\b'
        r'|\.spm-artist-link\b|\.sp-ghost-link\b|\.desk-whisper-wish-link\b'
        r'|\.ask-her-row\.is-link\b|\.sp-cal-trace-row\.is-link\b'
    )
    rule_re = re.compile(r"([^{};/]+)\{[^{}]*cursor\s*:\s*pointer\b[^{}]*\}")
    css_files = sorted(SPACE.glob("*.css")) + [repo / "frontend" / "src" / "ask.css"]
    leaks = []
    for path in css_files:
        txt = path.read_text(encoding="utf-8")
        for m in rule_re.finditer(txt):
            sel = " ".join(m.group(1).split())
            if not keep_link.search(sel):
                leaks.append(f"{path.name}: {sel}")
    assert not leaks, f"非链接元素仍残留 cursor: pointer: {leaks[:10]}"


