"""新空间（#/space）底部对话：必须显示虹夏的真回复，不许用写死的成功话兜底。

2026-11-12 线上事故：/api/butler/run 返回 {"run": 编号}，前端当对象读，取不到回复，
每句都回「已经替你办妥啦！」，她实际回的 550 字被丢掉。纯逻辑在 static/space/converse-core.js，这里用 node 直接跑。"""

from __future__ import annotations

import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SPACE = ROOT / "hakoniwa" / "static" / "space"


def test_converse_core_logic():
    r = subprocess.run(["node", str(Path(__file__).parent / "space_converse_check.mjs")], capture_output=True, text=True, timeout=60)
    assert r.returncode == 0, r.stdout + r.stderr


def test_converse_submits_once_and_displays_polled_reply():
    r = subprocess.run(["node", str(Path(__file__).parent / "space_converse_behavior.mjs")], capture_output=True, text=True, timeout=60)
    assert r.returncode == 0, r.stdout + r.stderr


def test_talk_stays_on_the_current_view():
    """说话留在当前这一页，不跳回当下台面。

    和主干已经上线的行为叠在一起：整页对话、开口说话的侧脸、气泡浮层、「说说这首」仍是她在听歌里说一句。
    哈希没写姿态时不改页；写了旧的全景视界仍按镜头换成现在的入口。
    """
    r = subprocess.run(["node", str(Path(__file__).parent / "space_talk_stays.mjs")], capture_output=True, text=True, timeout=60)
    assert r.returncode == 0, r.stdout + r.stderr
    shell = (SPACE / "space-shell.js").read_text(encoding="utf-8")
    app = (ROOT / "hakoniwa" / "static" / "app.js").read_text(encoding="utf-8")
    stage = (SPACE / "music-stage-view.js").read_text(encoding="utf-8")
    parts = (SPACE / "music-parts.js").read_text(encoding="utf-8")
    css = (SPACE / "space-clear.css").read_text(encoding="utf-8")
    assert "createSpaceTalkController" in shell and "postureAfterHash" in shell and "postureInHash" in shell
    # 侧面那颗对话按钮 2026-11-16 删了（需求：「左边的这个对话图标可以删掉」，别的页也选了「全部删掉」）；只剩顶栏「说话」和 ⌘K
    assert "sp-chat-edge" not in shell and "sideChatBtn" not in shell
    assert "spIcon('speak'), el('span', {}, '说话')" in shell
    assert "if (!fromHash) return;" in shell and "resolvePosture(postureAfterHash(" in shell
    # 2026-11-15：整页对话换成了新对话页（askInstance）；旧页 11-16 删了（计划阶段 7.1），#/space/talk-old 只是别名
    assert "if (activePosture === 'talk' && askInstance)" in shell and "talkInstance" not in shell
    assert "'talk-old': 'talk'" in shell
    assert "keepSpaceMounted" in app
    # 跟她聊走同一条对话；说说这首仍是听歌页里她说的那一句，不改道成自动发送
    assert "songTalkContext" in stage and "autoSend: musicPlayer.has()" not in stage
    assert "musicAuto.say('about')" in stage and "chip('说说这首', 'sparkles'" in stage
    assert "songTalkContext(s)" in parts and "songTalkContext(song)" in parts
    assert "songTalkContext(s, { autoSend: true })" not in parts
    assert "musicAuto.say('about')" in parts and "music-lyric-model.js" in parts
    # 浮层保持主干的底和听歌页让位，叫出来时浮在内容上（不是钉死在窗口上）
    dock = css.split("/* ---------- 和虹夏说话的那一栏", 1)[1].split("@keyframes spDockIn", 1)[0]
    assert "--sp-blur:" in css and "position: fixed" not in dock


def test_omni_converse_reads_real_reply_and_keeps_thread():
    src = (SPACE / "omni-converse.js").read_text(encoding="utf-8")
    # 不许再有写死的成功兜底
    assert "已经替你办妥" not in src
    # 2026-11-16 计划阶段 2.2：气泡和整页对话是同一份——走 /api/chat/bubble 读事件流，不再用 /api/butler/run 和轮询
    assert "/api/chat/bubble" in src and "streamPost(" in src and "/api/butler/run" not in src and "waitRun" not in src
    # 接着「当前这一段」（他最后说过话的那段，整页对话落的也是它，2026-11-22；30 分钟内有没有动静由服务端说）；
    # 点「新的一段」就不接（fresh）；接着哪段写在气泡上
    assert "/api/chat/current" in src and "/api/chat/threads?limit=1" not in src
    assert "thread_id: chatThread" in src and "fresh: freshNext" in src and "接着「" in src and "新的一段" in src
    # 2026-12-01 回归：邮件页带去对话、加日历、拟草稿与 getTalkContext 共享同一 threadTalkContext，
    # 保证 scope 与 focus.collection='mail' 一致且不再往用户可见输入里塞内部 mail_id=
    mail_js = (SPACE / "mail-view.js").read_text(encoding="utf-8")
    assert "function threadTalkContext(" in mail_js
    assert mail_js.count("threadTalkContext(") >= 5
    assert "collection: 'mail'" in mail_js
    assert "mail_id=${" not in mail_js


def test_talk_page_is_its_own_entry_with_full_history_and_attachments():
    """用户 2026-11-12：「有时候就想要一整页的对话 想要 我能给他发图片」「用入口来区分形态 不要强行融合」。
    整页对话是新空间里单独的一个界面：有自己的入口和输入栏，回复不折叠，能发图片。"""
    shell = (SPACE / "space-shell.js").read_text(encoding="utf-8")
    loader = (SPACE / "space-loader.js").read_text(encoding="utf-8")
    assert "createAskView" in shell and "createTalkView" not in shell
    # 2026-11-14 快捷键可在设置里改：姿态键走 postureChord / eventMatchesChord，不再写死 numKey === e.key
    assert "postureChord" in shell and "eventMatchesChord" in shell and "if (byKey) {" in shell and "switchPosture(byKey[0]);" in shell
    # 打字 / IME 组字时不抢 ⌘K 与数字切页（须在 onKeyDown 里、这些快捷键之前判断）
    assert "keysShouldYieldToTyping" in shell
    on_key = shell.split("const onKeyDown = (e) => {", 1)[1].split("\n  };", 1)[0]
    assert on_key.index("keysShouldYieldToTyping(e)") < on_key.index("getBinding('global.chat')")
    assert on_key.index("keysShouldYieldToTyping(e)") < on_key.index("switchPosture(byKey[0])")
    assert "space-talk.css" in (shell + loader)
    # 整页对话是新对话页（frontend/src/ask.tsx）：附件走 /api/chat/files，能发图；回复不折叠；有「新对话」。旧页 talk-view.js 11-16 删了
    view = (ROOT / "frontend" / "src" / "ask.tsx").read_text(encoding="utf-8")
    assert "/api/chat/files" in (SPACE / "conversation-draft.js").read_text() and "AttachmentAdapter" in view   # 图片随这一句发出去
    assert "addEventListener('paste'" in (SPACE / "conversation-draft.js").read_text() and "addEventListener('drop'" in (SPACE / "conversation-draft.js").read_text()             # 粘贴和拖入都收
    assert "展开全文" not in view                                                                # 整页里不折叠
    assert "新对话" in view and "ACTIVE_THREAD_KEY" in (SPACE / "converse-core.js").read_text(encoding="utf-8")
    css = (SPACE / "space-talk.css").read_text(encoding="utf-8")
    ask_css = (ROOT / "frontend" / "src" / "ask.css").read_text(encoding="utf-8")
    assert '[data-posture="talk"] .sp-omni-dock' in css      # 这一页不再叠一条底部对话栏
    assert "blur(" not in css                                # 气泡消息不上磨砂玻璃
    assert ".ask-side" in ask_css
    # 2026-11-13 / 11-15：整页对话（ask.css）的字浮在壁纸上，你的话靠右，没有实心底和描边
    said = ask_css.split(".ask-said {", 1)[1].split("}", 1)[0]
    assert "align-self: flex-end" in said and "38rem" in said
    assert "background" not in said and "border" not in said
    # 会话列表能归档（旧页那几条 matureChat / mountThreadList 的检查随 talk-view.js 删了）
    assert "archive" in (ROOT / "frontend" / "src" / "ask-api.ts").read_text(encoding="utf-8")


def test_escape_retreats_along_the_real_entry_trail():
    """用户 2026-11-14：「我希望esc键可以退出到上一层」。

    退回用真实的进入记录，不写死回台面。2026-11-15 起切页写进地址、记一步浏览器历史（刷新停在当前页、后退回上一页）；
    Esc 退回的正好是上一步时走浏览器后退，不让历史越积越多。
    """
    stay = (SPACE / "space-stay.js").read_text(encoding="utf-8")
    shell = (SPACE / "space-shell.js").read_text(encoding="utf-8")
    shortcuts = (SPACE / "space-shortcuts.js").read_text(encoding="utf-8")
    assert "export function createPostureTrail" in stay
    assert "createPostureTrail('desk')" in shell
    assert "postureTrail.note(" in shell and "record: false" in shell
    assert "function syncPostureHash" in shell and "fromHistory: true" in shell and "history.go" not in shell
    assert "global.back" in shell and "getBinding('global.back')" in shell
    assert "id: 'global.back'" in shortcuts and "回到上一层" in shortcuts and "defaultChord: 'Escape'" in shortcuts
    # 已经在台面，或没有来处，就停住
    assert "if (current === homeId || stack.length === 0) return null;" in stay


def test_switching_views_does_not_snapshot_the_whole_page():
    """用户 2026-11-12：「现在切换界面的时候还有顿挫感 感觉不太舒服」。
    原来切界面用 document.startViewTransition，要先给整页连同背景画拍一张快照，开头那一下是冻住的。"""
    shell = (SPACE / "space-shell.js").read_text(encoding="utf-8")
    body = shell.split("function switchPosture(", 1)[1].split("\n  function ", 1)[0]
    assert "runViewTransition(" not in body and "startViewTransition(" not in body   # 注释里提到它不算，查的是有没有调用
    # 2026-11-16 动效阶段 2 起，新的一幕淡入上浮交给 motion.js 的 enter()（WAAPI，减弱动态时不动），不再在这里手写 .animate
    motion = (SPACE / "motion.js").read_text(encoding="utf-8")
    assert "enter(node" in body and "from './motion.js'" in shell
    assert "prefers-reduced-motion" in motion and "if (!node || reduced()) return;" in motion
    from hakoniwa import presence

    assert "talk" in presence.VALID_POSTURES and presence.POSTURE_LABELS["talk"] == "对话"


def test_bubble_entry_keeps_the_reply_next_to_the_input():
    """用户 2026-11-12：「现在说话的时候有点割裂 还得跳转」「有时候想要气泡」「用入口来区分形态」。
    ⌘K 那一栏是气泡入口：回复贴在输入栏上方，只留眼前这一来一回；不再有右侧那块浮动小面板。"""
    omni = (SPACE / "omni-converse.js").read_text(encoding="utf-8")
    assert "sp-chat-bubble" in omni and "sp-chat-sheet" not in omni and "拉高" not in omni
    assert "is-chat-open" not in omni                          # 不再让舞台往左收、给右侧面板让位
    assert "/api/chat/bubble" in omni                          # 气泡入口：服务端按气泡的形态交给她（短着回）
    assert '"reply_form": b.get("reply_form") or "bubble"' in (SPACE.parent.parent / "plain_chat.py").read_text(encoding="utf-8")
    # 长回复就地展开；要换形态才点「整页」（2026-11-14 审计 #6 #8）
    assert "onOpenPage" in omni and "在气泡里展开" in omni and "整页对话" in omni
    assert "… 全文" not in omni and "bubbleExpanded" in omni
    # 等回复的秒数就地改字；流式分块也原地更新并差量同步子节点，不销毁重建节点、不再用 is-under-bubble 隐藏舞台块
    assert "paintWaited(" in omni and "syncWaitedSpan(" in omni
    assert 't.waited || \'\'' not in omni.split("function turnNode", 1)[1].split("function syncWaitedSpan", 1)[0]
    assert "syncChildren(" in omni and "is-under-bubble" not in omni
    # 「整页」的交接 2026-11-22 从壳里拆到 bubble-handoff.js（壳文件只许变短）
    handoff = (SPACE / "bubble-handoff.js").read_text(encoding="utf-8")
    assert "switchPosture('talk')" in handoff and "summonChat(false)" in handoff
    shell = (SPACE / "space-shell.js").read_text(encoding="utf-8")
    assert "handoff.toPage()" in shell
    css = (SPACE / "space-talk.css").read_text(encoding="utf-8")
    bubble = css.split(".hk-space-root .sp-chat-bubble {", 1)[1].split("}", 1)[0]
    assert "bottom: calc(100%" in bubble and "left:" in bubble   # 贴在输入栏正上方，和它同一侧
    assert "1.8em * 8" in css and "is-expanded" in css   # 最后一条回复默认八行（行高跟整页对话一样是 1.8）
    assert "tone: 'blocked'" in (SPACE / "converse-core.js").read_text(encoding="utf-8")
    # 侧面按钮整个删了：哪一页的样式里都不该再有它
    for f in [*SPACE.glob("*.css"), ROOT / "hakoniwa" / "static" / "agent-ui" / "ask.css", ROOT / "frontend" / "src" / "ask.css"]:
        assert "sp-chat-edge" not in f.read_text(encoding="utf-8"), f.name


def test_mobile_music_hero_cascade():
    """「现在听」双舞台卡片的移动端规则要盖过基础规则，避免标题裁切。"""
    music_css = (SPACE / "space-music.css").read_text(encoding="utf-8")
    base_idx = music_css.index(".spm-hero-stage {")
    mobile_idx = music_css.rindex(".spm-hero-stage {")
    assert mobile_idx > base_idx, "移动端 .spm-hero-stage 覆盖规则必须位于基础规则之后"
    tail = music_css[mobile_idx - 40 : mobile_idx + 280]
    assert "@media (max-width: 720px)" in tail
    assert ".spm-stage-body h2" in tail and "white-space: normal;" in tail
