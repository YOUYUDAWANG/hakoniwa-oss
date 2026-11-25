"""主页 placement=desk 的小组件按内容高度显示。

代买清单有七行时，画框以前被最小高度 220px 和父级 height:100% 钉死，只露出四行。
现在画框跟着内容长，上限 70vh，超过才在画框里滚动。自留地自己那一页仍是全高画框。

主干比对只看这份工作树里有没有冲突标记，以及手头工具的无边界和嵌入画框的内容高度是否同时在。
不跨目录读实时主干，也不用文件白名单限制全仓能改哪些文件。
"""

from __future__ import annotations

import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
CLEAR = ROOT / "hakoniwa" / "static" / "space" / "space-clear.css"
DESK = ROOT / "hakoniwa" / "static" / "space" / "desk-view.js"
SANCTUARY = ROOT / "hakoniwa" / "static" / "space" / "sanctuary-view.js"


def _embed_slice(css: str) -> str:
    embedded = css.split(".hk-space-root .sp-sanctuary-posture.is-embedded-creation{", 1)[1]
    return embedded.split(".hk-space-root .sp-desk-column > .is-embedded-creation{", 1)[0]


def test_desk_embed_css_drops_the_fixed_frame_and_keeps_the_full_page():
    css = CLEAR.read_text(encoding="utf-8")
    embedded = _embed_slice(css)
    compact = embedded.replace(" ", "").replace("\n", "")
    assert "max-height:70vh" in compact
    assert "220px" not in embedded
    assert "560px" not in embedded
    assert "height:100%" not in compact
    # 自留地全页是已合上的整页可滚：想法区不被截死，画廊里的画框仍拉满，不走嵌入的内容高度。
    full = css.split("自留地：整页可滚", 1)[1].split("听歌：", 1)[0]
    assert "height: 100%" in full
    assert "overflow-y: auto" in full
    assert "min-height: 280px" in full
    narrow = css.split("@media (max-width: 760px)", 1)[1].split("@media (max-width: 640px)", 1)[0]
    assert ".hk-space-root .sp-sanc-frame-wrap" in narrow and "min-height: 300px" in narrow


def test_merge_keeps_borderless_kit_and_content_height_embed():
    """对齐主干时冲突标记不能留下，手头工具的无边界和嵌入画框的内容高度要同时在。"""
    css = CLEAR.read_text(encoding="utf-8")
    assert "<<<<<<<" not in css and ">>>>>>>" not in css
    kit = css[css.index("主页手头工具") : css.index(".is-embedded-creation")]
    kit_compact = kit.replace(" ", "").replace("\n", "")
    assert "background:transparent" in kit_compact
    assert "border:0" in kit_compact
    assert "box-shadow:none" in kit_compact
    assert "sp-kit-widget" in kit
    embedded = _embed_slice(css)
    compact = embedded.replace(" ", "").replace("\n", "")
    assert "max-height:70vh" in compact
    assert "grid-template-columns:none" in compact
    assert "220px" not in embedded
    assert "560px" not in embedded
    assert "640px" not in embedded
    assert "75vh" not in compact
    assert "height:100%" not in compact
    placed = css.split(".hk-space-root .sp-desk-column > .is-embedded-creation{", 1)[1].split("}", 1)[0]
    placed_compact = placed.replace(" ", "").replace("\n", "")
    assert "grid-column:1/-1" in placed_compact
    assert "align-self:start" in placed_compact
    assert "justify-self:stretch" in placed_compact
    desk = DESK.read_text(encoding="utf-8")
    assert "createDeskKitWidget" in desk and "isDeskKitCreation" in desk
    assert "createSanctuaryView" in desk
    assert "embedded: true" in desk or "embedded:true" in desk.replace(" ", "")


def test_desk_embed_shows_seven_rows_without_scrolling():
    script = Path(__file__).parent / "desk_embed_height.mjs"
    result = subprocess.run(["node", str(script)], capture_output=True, text=True, timeout=240)
    assert result.returncode == 0, (result.stdout + result.stderr)[-4000:]


def test_head_contains_target_main_and_keeps_its_changes():
    """只检查没有冲突标记，并且两边的样式和功能同时成立。

    不读取别的目录里的实时主干，也不限制整仓相对主干只能改一份文件白名单。
    """
    markers = subprocess.run(
        ["git", "-C", str(ROOT), "grep", "-n", "-I", "-E", r"^<<<<<<< |^>>>>>>> "],
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert markers.returncode == 1, f"还有冲突标记：{(markers.stdout or markers.stderr)[:500]}"

    css = CLEAR.read_text(encoding="utf-8")
    desk = DESK.read_text(encoding="utf-8")
    sanctuary = SANCTUARY.read_text(encoding="utf-8")
    for text in (css, desk, sanctuary):
        assert "<<<<<<<" not in text and ">>>>>>>" not in text

    kit = css[css.index("主页手头工具") : css.index(".is-embedded-creation")]
    kit_compact = kit.replace(" ", "").replace("\n", "")
    assert "background:transparent" in kit_compact
    assert "border:0" in kit_compact
    assert "box-shadow:none" in kit_compact
    assert "sp-kit-widget" in kit

    embedded = _embed_slice(css)
    compact = embedded.replace(" ", "").replace("\n", "")
    assert "max-height:70vh" in compact
    assert "grid-template-columns:none" in compact
    assert "220px" not in embedded
    assert "height:100%" not in compact
    placed = css.split(".hk-space-root .sp-desk-column > .is-embedded-creation{", 1)[1].split("}", 1)[0]
    placed_compact = placed.replace(" ", "").replace("\n", "")
    assert "align-self:start" in placed_compact
    assert "justify-self:stretch" in placed_compact

    full = css.split("自留地：整页可滚", 1)[1].split("听歌：", 1)[0]
    assert "height: 100%" in full
    assert "min-height: 280px" in full

    mount = desk[desk.index("const kitItems") : desk.index("if (disposed) return")]
    assert "createDeskKitWidget" in desk and "isDeskKitCreation" in desk
    assert ".slice(0, 1)" in mount and "kitItems.length" in mount
    assert "createSanctuaryView" in desk
    assert "embedded: true" in desk or "embedded:true" in desk.replace(" ", "")

    assert "EMBED_FIT_SCRIPT" in sanctuary
    assert "frame.resize" in sanctuary
    assert "attributeFilter: ['class', 'style', 'hidden', 'open']" in sanctuary
    assert "function applyEmbeddedHeight" in sanctuary
