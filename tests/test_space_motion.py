"""新空间动效守门（docs/plans/motion-20261116.md 阶段 1）。

样式里的缓动和时长必须走 ui/tokens.css 的变量；写死的只许出现在带 motion-keep 的行，
且 keep 行数、infinite 循环动画数、查 prefers-reduced-motion 的文件数只降不升。
"""

from __future__ import annotations

import re
from pathlib import Path

from hakoniwa import server

STATIC = Path(server.__file__).parent / "static"
ROOT = Path(server.__file__).resolve().parents[1]
SPACE_CSS = sorted((STATIC / "space").glob("*.css"))
FRONT_CSS = [ROOT / "frontend" / "src" / "ask.css", ROOT / "frontend" / "src" / "chat.css"]
SPACE_JS = sorted((STATIC / "space").glob("*.js"))
TOKENS = STATIC / "ui" / "tokens.css"

# 2026-11-16 阶段 1 实测。只许改小。
MOTION_KEEP_MAX = 13  # space + ask/chat；复盘 details keep 已收进 space-motion.css
INFINITE_MAX = 4
# creation-theme / footprint-map / stage-fx 可留；motion.js 必须有；其余只降不升
REDUCED_MOTION_FILES_MAX = 4

DECL_RE = re.compile(
    r"(?:transition|animation)(?:-[a-z]+)?\s*:\s*[^;{}]+;",
    re.DOTALL,
)
BARE_EASE_RE = re.compile(r"(?<![\w-])(?:ease-in-out|ease-in|ease-out|ease|linear)(?![\w-])")
BARE_FUNC_RE = re.compile(r"(?:cubic-bezier|linear)\(")
BARE_DUR_RE = re.compile(r"(?<![\w.-])(?:\d*\.\d+|\d+)(?:ms|s)\b")
FORBIDDEN_PROP_RE = re.compile(
    r"transition(?:-property)?\s*:\s*(?:all\b|[^;]*(?:\bwidth\b|\bheight\b|\btop\b|\bleft\b|\bmargin\b|\bpadding\b|\bfont-size\b|filter\s*:|\bbackdrop-filter\b))",
    re.IGNORECASE,
)


def _css_targets() -> list[Path]:
    return [p for p in SPACE_CSS + FRONT_CSS if p.name != "space-motion.css" and p.is_file()]


def _strip_keep_spans(text: str) -> str:
    """去掉带 motion-keep 的声明（含紧跟的注释），再查裸值。"""
    out = []
    i = 0
    for m in DECL_RE.finditer(text):
        out.append(text[i : m.start()])
        trail = text[m.end() : m.end() + 48]
        if "motion-keep" in trail or "motion-keep" in m.group(0):
            i = m.end()
            # 吞掉紧跟的 keep 注释
            cm = re.match(r"\s*/\*\s*motion-keep\s*\*/", text[m.end() :])
            if cm:
                i = m.end() + cm.end()
            continue
        out.append(m.group(0))
        i = m.end()
    out.append(text[i:])
    return "".join(out)


def test_tokens_define_space_motion_vars_and_reduce_to_zero():
    css = TOKENS.read_text(encoding="utf-8")
    for name in (
        "--dur-4",
        "--ease-out",
        "--ease-in",
        "--ease-in-out",
        "--spring-smooth",
        "--spring-snappy",
        "--spring-bouncy",
        "--dur-spring-smooth",
        "--dur-spring-snappy",
        "--dur-spring-bouncy",
    ):
        assert f"{name}:" in css, f"tokens.css 缺 {name}"
    reduce_block = css[css.index("@media (prefers-reduced-motion: reduce)") :]
    reduce_block = reduce_block[: reduce_block.index("}", reduce_block.index("{")) + 1]
    for name in (
        "--dur-1",
        "--dur-2",
        "--dur-3",
        "--dur-4",
        "--dur-spring-smooth",
        "--dur-spring-snappy",
        "--dur-spring-bouncy",
    ):
        assert re.search(rf"{re.escape(name)}\s*:\s*0ms", reduce_block), f"减弱动态未归零 {name}"


def test_space_and_front_css_transitions_use_tokens_or_motion_keep():
    keep_total = 0
    problems: list[str] = []
    for path in _css_targets():
        text = path.read_text(encoding="utf-8")
        keep_total += text.count("motion-keep")
        scanned = _strip_keep_spans(text)
        for m in DECL_RE.finditer(scanned):
            decl = m.group(0)
            if BARE_EASE_RE.search(decl) or BARE_FUNC_RE.search(decl):
                problems.append(f"{path.name}: 裸缓动 → {decl[:120]!r}")
            for dm in BARE_DUR_RE.finditer(decl):
                tok = dm.group(0)
                if tok == "0.01ms":
                    continue
                window = decl[max(0, dm.start() - 28) : dm.end()]
                if "var(--dur" not in window:
                    problems.append(f"{path.name}: 裸时长 {tok} → {decl[:120]!r}")
                    break
        if FORBIDDEN_PROP_RE.search(scanned):
            # 允许带 motion-keep 的 height/font-size；上面已剥 keep。这里再拦 transition: all
            if re.search(r"transition\s*:\s*all\b", scanned):
                problems.append(f"{path.name}: 不许 transition: all")
    assert keep_total <= MOTION_KEEP_MAX, f"motion-keep 超标：{keep_total} > {MOTION_KEEP_MAX}"
    assert not problems, "动效变量守门失败：\n" + "\n".join(problems[:40])


def test_infinite_animations_only_go_down():
    n = 0
    for path in _css_targets():
        n += len(re.findall(r"\binfinite\b", path.read_text(encoding="utf-8")))
    assert n <= INFINITE_MAX, f"infinite 超标：{n} > {INFINITE_MAX}"


def test_animate_only_inside_motion_js():
    offenders = []
    for path in SPACE_JS:
        if path.name == "motion.js":
            continue
        text = path.read_text(encoding="utf-8")
        if re.search(r"\.animate\s*\(", text):
            offenders.append(path.name)
    assert not offenders, f".animate( 只许出现在 motion.js：{offenders}"


def test_prefers_reduced_motion_file_count_only_goes_down():
    hit = []
    for path in SPACE_JS:
        text = path.read_text(encoding="utf-8")
        # 忽略纯注释行
        code = "\n".join(
            ln for ln in text.splitlines() if not ln.lstrip().startswith("//") and "/*" not in ln.split("prefers-reduced-motion")[0][-3:]
        )
        if "prefers-reduced-motion" in code:
            hit.append(path.name)
    assert "motion.js" in hit, "motion.js 必须查减弱动态"
    assert len(hit) <= REDUCED_MOTION_FILES_MAX, f"查 prefers-reduced-motion 的文件过多：{hit}"


def test_space_shell_loads_space_motion_css():
    js = (STATIC / "space" / "space-shell.js").read_text(encoding="utf-8")
    assert "space-motion.css" in js
    assert (STATIC / "space" / "space-motion.css").is_file()
    assert (STATIC / "space" / "motion.js").is_file()
    assert (STATIC / "space" / "motion-lab.html").is_file()


def test_talk_ask_fills_stage_before_ask_css_loads():
    """整页对话 .sp-ask 必须在常驻 CSS 里铺满舞台：ask.css 首次才加载，否则进场像小方块变大。"""
    clear = (STATIC / "space" / "space-clear.css").read_text(encoding="utf-8")
    assert ".sp-stage-main > .sp-ask" in clear
    shell = (STATIC / "space" / "space-shell.js").read_text(encoding="utf-8")
    assert "talkLike" in shell
    assert "talkLike || !firstBuild ? 'fade'" in shell


def test_veil_is_one_shape_with_animated_degrees():
    """全空间共用一套暗纱形态；切页只过渡 --sp-veil-a/b/c 程度。
    2026-11-16 用户纠正：不要各页各换一套渐变再交叉淡入（）。"""
    css = (STATIC / "space" / "space.css").read_text(encoding="utf-8")
    assert "@property --sp-veil-a" in css and "@property --sp-veil-b" in css and "@property --sp-veil-c" in css
    block = css.split(".sp-bg-vignette {", 1)[1].split("}", 1)[0]
    assert "var(--sp-veil-a)" in block and "var(--sp-veil-b)" in block and "var(--sp-veil-c)" in block
    assert "--sp-veil-a" in block.split("transition:", 1)[1]
    assert "sp-bg-vignette-ghost" not in css
    clear = (STATIC / "space" / "space-clear.css").read_text(encoding="utf-8")
    assert "--sp-veil-a: 0.84" in clear and "--sp-veil-c: 0.58" in clear
    assert '[data-posture="talk"]' in clear and "is-pure-wallpaper" in clear
    # 2026-11-16 ：各页尽量同一档；邮件/复盘/日历/屏幕不再自定程度
    for name in ("space-mail.css", "space-review.css", "space-calendar.css", "space-screen.css"):
        assert "--sp-veil-" not in (STATIC / "space" / name).read_text(encoding="utf-8"), name
    assert 'data-music-mode="clean"]' not in clear or "--sp-veil-" not in clear.split('data-music-mode="clean"]', 1)[-1][:120]
    fx = (STATIC / "space" / "stage-fx.js").read_text(encoding="utf-8")
    shell = (STATIC / "space" / "space-shell.js").read_text(encoding="utf-8")
    assert "beginVeilCrossfade" not in fx and "beginVeilCrossfade" not in shell
    assert "sp-bg-vignette-ghost" not in fx
    assert "hakoniwa:veil-will-change" not in shell
