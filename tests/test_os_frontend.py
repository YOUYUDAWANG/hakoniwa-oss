"""剩余 views/os*.js 与通用对话/音乐/预览组件的接口与交互护栏。

2026-11-19：旧桌面 #/os 与 12 个经典页已彻底下线，仅保留仍被新空间（space/）复用的
os-music / os-music-widget / os-preview-win / os-app-mail / os-brain / os-audio / os-skin 等模块护栏。
"""

from __future__ import annotations

import re
from pathlib import Path

from starlette.routing import Mount, Route

from hakoniwa import server

VIEWS = Path(server.__file__).parent / "static" / "views"
OS_FILES = sorted(VIEWS.glob("os*.js"))
GONE = (
    "/api/butler/ask", "/api/butler/intake", "/api/butler/digest", "/api/mail/inbox",
    "/api/butler/inquiries", "/api/upload", "/api/c/health", "/api/finance/summary",
    "/api/devices/overview", "/api/people/graph", "/api/today/waiting/done",
    "/api/briefs/generate", "nijika-os-stickies", "customStickies",
)

_PARALLEL_API = (
    "/api/subscriptions/manual",
    "/api/subscriptions/mute",
    "/api/attention/rules",
)


def _routes(settings) -> list[list[str | None]]:
    """路由表里 /api/ 的路径，按段切开；{参数} 段记成 None，并展开 /api/* 子路由挂载。"""
    app = server.build_app(settings)
    paths: list[str] = []
    for r in app.routes:
        if isinstance(r, Route) and r.path.startswith("/api/"):
            paths.append(r.path)
        elif isinstance(r, Mount) and r.path.startswith("/api/"):
            prefix = r.path.rstrip("/")
            for sub in getattr(r, "routes", ()):
                if isinstance(sub, Route):
                    paths.append(f"{prefix}{sub.path}")
    return [[None if seg.startswith("{") else seg for seg in p.split("/")] for p in paths]


def _matches(route: list[str | None], path: str, whole: bool) -> bool:
    segs = path.split("/")
    if whole and len(segs) != len(route):
        return False
    if len(segs) > len(route):
        return False
    for i, seg in enumerate(segs):
        rs = route[i]
        last = i == len(segs) - 1
        if rs is None:
            continue
        if not (rs == seg or (last and not whole and rs.startswith(seg))):
            return False
    return True


def _api_paths(text: str) -> list[tuple[str, bool]]:
    found = []
    for m in re.finditer(r"(/api/[A-Za-z0-9_\-/.]*)(.)", text):
        path, nxt = m.group(1), m.group(2)
        found.append((path, nxt in "'\"`"))
    return found


def _route_stem(route: list[str | None]) -> str:
    parts: list[str] = []
    for seg in route:
        if seg is None:
            break
        parts.append(seg)
    return "/".join(parts).rstrip("/")


def _awaiting_parallel_backend(path: str, routes: list[list[str | None]]) -> bool:
    watched = next((p for p in _PARALLEL_API if path.rstrip("/") == p or path.startswith(p + "/")), None)
    if watched is None:
        return False
    landed = any(
        stem == watched or stem.startswith(watched + "/")
        for stem in (_route_stem(route) for route in routes)
    )
    return not landed


def test_os_frontend_only_calls_real_routes(settings):
    assert OS_FILES, "找不到剩余的 os*.js"
    routes = _routes(settings)
    missing = []
    for f in OS_FILES:
        for path, whole in _api_paths(f.read_text(encoding="utf-8")):
            ok = any(_matches(r, path, whole) for r in routes)
            if not ok and not _awaiting_parallel_backend(path, routes):
                missing.append(f"{f.name}: {path}")
    assert not missing, "调了不存在的接口：" + "、".join(sorted(set(missing)))


def test_os_frontend_has_no_invented_endpoints_or_local_stickies():
    for f in OS_FILES:
        text = f.read_text(encoding="utf-8")
        for bad in GONE:
            assert bad not in text, f"{f.name} 里又出现了 {bad}"


def test_os_delegations_go_through_intents():
    """剩余前端模块使用的 runIntent 必须属于服务端 brain/intents.py 的 KINDS。"""
    from hakoniwa.chat_bridge_runtime import KINDS
    text = "\n".join(f.read_text(encoding="utf-8") for f in OS_FILES)
    used = set(re.findall(r"runIntent\(\{ kind: '([a-z_]+)'", text))
    assert "kind: 'suggest_decide'" in (VIEWS / "chat-core.js").read_text(encoding="utf-8")
    assert used <= set(KINDS), f"用了服务端不认识的意图：{used - set(KINDS)}"


def test_chat_marks_answers_cut_short_by_token_cap():
    js = (VIEWS / "chat-core.js").read_text(encoding="utf-8")
    assert "if (r.status !== 'done' || !r.error) return null;" in js
    assert "const cut = cutNotice(r);" in js and "const cutHist = cutNotice(t);" in js
    assert "'接着说完'" in js


def test_brief_card_motto_matches_kind_and_cut_note_stays_visible():
    js = (VIEWS / "butler.js").read_text(encoding="utf-8")
    assert "BRIEF_MOTTO[b.kind] || BRIEF_MOTTO.早报" in js
    for kind in ("早报", "晚间整理", "周回顾", "月报", "年度回顾"):
        assert f"  {kind}: '「" in js, kind
    assert "晚间整理: '「早安" not in js
    assert "cutNote = el('p', { class: 'brief-cut' }" in js
    assert "blocks.slice(4)),\n    cutNote);" in js, "说明要在折叠区外面"


def test_os_audio_warms_up_at_idle_and_skips_missing_samples():
    audio = (VIEWS / "os-audio.js").read_text(encoding="utf-8")
    assert "export function warmAudio()" in audio and "idle(() => warmAudio(), { timeout: 4000 });" in audio
    skin = (VIEWS / "os-skin.js").read_text(encoding="utf-8")
    assert "if (src && !missingSamples.has(src) && typeof Audio !== 'undefined') {" in skin
    assert "a.addEventListener('error', () => missingSamples.add(src), { once: true });" in skin


def test_done_items_link_to_where_the_record_lives():
    js = (VIEWS / "chat-core.js").read_text(encoding="utf-8")
    assert "const PAGE_OF = {" in js
    for col in ("goal_logs", "interactions", "life_events", "transactions", "health_metrics", "documents", "devices"):
        assert f"{col}: ['" in js, col
    assert "['add', 'update'].includes(i.action?.type) ? PAGE_OF[i.action.collection]" in js
    assert "`在「${where[1]}」里看 ›`" in js


def test_project_detail_speaks_plainly_and_split_close_is_trailing():
    lib = (VIEWS.parent / "lib.js").read_text(encoding="utf-8")
    assert "待\\\\s*agent|待\\\\s*Agent)\\\\s*[：:]" in lib or "待\\s*agent|待\\s*Agent)\\s*[：:]" in lib
    brain = (VIEWS / "os-brain.js").read_text(encoding="utf-8")
    assert "class: split ? 'os-drawer-close' : 'os-drawer-back'" in brain and "split ? '✕' : backText" in brain
    assert "(split ? titleEl : backBtn).focus({ preventScroll: true })" in brain


def test_chat_known_failure_offers_resend_instead_of_do_not_resubmit():
    js = (VIEWS / "chat-core.js").read_text(encoding="utf-8")
    assert "err.run = r; throw err;" in js and "if (e.run) {" in js
    assert "'重新发送')" in js and "没有改动任何记录，可以放心重发。" in js
    assert "勿重复提交" not in js
    css = (VIEWS.parent / "app.css").read_text(encoding="utf-8")
    assert ".os-window .error { color: var(--danger);" in css


def test_dispatch_status_text_has_no_raw_ids():
    js = (VIEWS / "butler.js").read_text(encoding="utf-8")
    for bad in ("#${x.next}", "#${x.event}", "#${x.closed_by}", "中台事件 #"):
        assert bad not in js, bad


def test_music_session_heartbeat_is_adaptive():
    js = re.sub(r"\s+", "", (VIEWS / "music-session.js").read_text(encoding="utf-8"))
    assert "constFAST=1500;constIDLE=6000;constHIDDEN=12000;" in js and "setInterval(tick,1500)" not in js
    assert "window.addEventListener('hk-agent-run',onRun);" in js and "removeEventListener('hk-agent-run',onRun)" in js
    assert "new CustomEvent('hk-agent-run', { detail: { running: on } })" in (VIEWS / "chat-core.js").read_text(encoding="utf-8")
    mc = (VIEWS.parents[1] / "music_control.py").read_text(encoding="utf-8")
    assert "interval '15 seconds'" in mc, "改了在线判定就要同步改心跳上限"


def test_preview_window_header_pills():
    src = (VIEWS / "os-preview-win.js").read_text(encoding="utf-8")
    assert "headerMetaEl.replaceChildren(...metaPills)" in src and "previewHeaderPills(d)" in src
