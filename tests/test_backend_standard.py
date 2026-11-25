"""后端规范的守门测试（docs/backend-standard.md）。

2026-11-15 后端审查：同一种事被不同的会话各写了一遍——鉴权包装 5 套、切日 9 处各取各的、部署脚本 2 份、
心跳写了没人判。用词那一块没有分叉，是因为 words.py 一张表加 test_words.py 守着。这里把同一个办法用到别的地方。

怎么守：只减不增。现存的违规列在下面每条的白名单里；
- 新增一处，测试红：按规范用已有的那一套，不要再写一份；
- 清掉一处，测试也红：把白名单同步改小，免得以后有人又悄悄长回来。
确实要往白名单里加东西时，在提交说明里写清理由。

只读源码，不连库、不起服务，每次上线必跑（affected_tests.ALWAYS_RUN）。
"""

from __future__ import annotations

import ast
import re
from collections import Counter
from pathlib import Path

from hakoniwa import jobs_registry

ROOT = Path(__file__).resolve().parents[1]
PKG = ROOT / "hakoniwa"
DEPLOY = ROOT / "deploy"
SPACE = PKG / "static" / "space"
DOC = "docs/backend-standard.md"


def _rel(p: Path) -> str:
    return p.relative_to(ROOT).as_posix()


def _py_sources() -> dict[str, str]:
    return {_rel(p): p.read_text(encoding="utf-8") for p in sorted(PKG.rglob("*.py")) if "__pycache__" not in p.parts}


def _counts(pattern: str, sources: dict[str, str]) -> dict[str, int]:
    rx = re.compile(pattern)
    return {name: n for name, src in sources.items() if (n := len(rx.findall(src)))}


def _ratchet(found: dict[str, int] | set[str], allowed: dict[str, int] | set[str], rule: str, use_instead: str) -> None:
    """现状必须和白名单一模一样：多了是新长出来的，少了是白名单没跟着改小。"""
    if isinstance(found, set):
        found, allowed = dict.fromkeys(found, 1), dict.fromkeys(allowed, 1)
    grown = {k: (allowed.get(k, 0), n) for k, n in found.items() if n > allowed.get(k, 0)}
    shrunk = {k: (n, found.get(k, 0)) for k, n in allowed.items() if found.get(k, 0) < n}
    assert not grown, (
        f"{rule}：这些地方比白名单多了（白名单里的数 → 现在的数）{grown}。{use_instead} 见 {DOC}。")
    assert not shrunk, (
        f"{rule}：这些地方已经清掉了一部分（白名单里的数 → 现在的数）{shrunk}。"
        f"把 tests/test_backend_standard.py 里对应的白名单改成现在的数，白名单只许变短。")


# ---------- 规范 7：路由只用 server.api 一套包装 ----------

# 直接从请求里认出「是谁」的地方。http_core.py 的 api() 是规范的那一套；server.py 仅剩 auth_state。
IDENTITY_CALLS = {
    "hakoniwa/http_core.py": 1,      # 统一 api() 包装
    "hakoniwa/server.py": 1,         # auth_state（问一句登录了没有，没登录不是错误，不能走 api()）
    "hakoniwa/mcp_tools.py": 1,      # MCP 入口
}
# 各模块自己定义的路由类和鉴权包装（文件, 名字）。2026-11-15 并掉 sanctuary/workshop_live；2026-11-19 并掉 nijika_bridge 与 worktree_ops，白名单已清空。
OWN_WRAPPERS: set[tuple[str, str]] = set()


def test_request_identity_is_resolved_in_known_places():
    sources = _py_sources()
    _ratchet(_counts(r"\bauth\.principal\(", sources), IDENTITY_CALLS,
             "直接解析请求身份的地方", "接口的认证和作用域检查用 server.py 的 api(...)，不另包一层。")
    wrappers = set()
    for name, src in sources.items():
        for node in ast.parse(src).body:
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)) and (
                    node.name == "APIRouter" or re.fullmatch(r"_?auth_(guard|bridge|wrap\w*)", node.name)):
                wrappers.add(f"{name}::{node.name}")
    _ratchet(wrappers, {f"{f}::{n}" for f, n in OWN_WRAPPERS},
             "模块自己定义的路由类或鉴权包装", "用 server.py 的 api(...)；要自己的异常映射就往它里面注册。")


# ---------- 规范 4：「今天」只有一个出处 ----------

# 裸 date.today()、无参 datetime.now().date()（服务器在 UTC，取到的是服务器的日期）和按 UTC 取日
BARE_TODAY = r"\bdate\.today\(\)|datetime\.now\((?:(?:tz=)?(?:timezone\.utc|UTC))?\)\.date\(\)|\butcnow\(\)"
BARE_TODAY_ALLOWED: dict[str, int] = {}   # 2026-11-15 阶段 4 清空（mail.py 收信首次同步的 IMAP SINCE 改用 clock.today()）


def test_today_comes_from_one_place():
    _ratchet(_counts(BARE_TODAY, _py_sources()), BARE_TODAY_ALLOWED,
             "不经统一切日函数取「今天」的地方",
             "用调用方传进来的 today（server.today() 按用户时区算），不用 date.today() 和 UTC 取日。")


# 屏幕时长的原始事件（电脑 activitywatch、手机同步的 screentime、手机实时的 app_switch）只由 screen_time 读来算时长
# （2026-11-15 阶段 5：原来观测台、复盘总览、节律页、信号条各解析一遍，手机两路在复盘里相加）。其余提到它们的是：
SCREEN_EVENT_KINDS = r"""['"](?:activitywatch|screentime|app_switch)['"]"""
SCREEN_EVENT_ALLOWED = {
    "hakoniwa/screen_time.py": 3,   # 出处（2026-11-16 收成 MAC、SYNCED_KIND、LIVE_KIND 三个常量）
    "hakoniwa/events.py": 9,        # 进料：只留需要的字段、路由
    "hakoniwa/cellar.py": 2,        # 底册：点开一小时看原件，不算时长
}


def test_screen_time_is_read_in_one_place():
    _ratchet(_counts(SCREEN_EVENT_KINDS, _py_sources()), SCREEN_EVENT_ALLOWED,
             "直接读屏幕时长原始事件的地方",
             "电脑和手机每小时多久用 hakoniwa/screen_time.py 的 load()，切日的起止由调用方传进去。")


# 年轮变更流的消费者：只有 events.pull_nenrin 一个、一份游标（2026-11-15 阶段 5 把 follow 那一份并进来；
# events.py 里还提到 follow 旧游标的名字，是为了第一次拉时把它并进来）
NENRIN_FEED_CONSUMERS = {"hakoniwa/events.py"}


def test_nenrin_change_feed_has_known_consumers():
    found = set(_counts(r"changes_cursor|cursor\.nenrin_changes", _py_sources()))
    _ratchet(found, NENRIN_FEED_CONSUMERS, "自己存游标拉年轮变更流的模块",
             "要用年轮的变更，挂到已有的消费者上分发，不再开一个新的循环和游标。")


# ---------- 规范 8：调模型只经一处 ----------

MODEL_ENDPOINTS = r"chat/completions|generateContent|/v1/messages|/v1/responses|images/generations|images/edits"
MODEL_GATEWAYS = {"hakoniwa/brain/llm.py", "hakoniwa/space_wallpaper.py"}   # 后者只管生图


def test_model_calls_go_through_one_gateway():
    _ratchet(set(_counts(MODEL_ENDPOINTS, _py_sources())), MODEL_GATEWAYS, "自己发请求调模型的模块",
             "调模型用 hakoniwa/brain/llm.py 的 LLM，用量和上限以后在那一处记。")


# ---------- 规范 6：改记录要写明是谁改的 ----------

# domains.update / domains.delete 没传 actor 的调用数（修改历史里操作人是空的）。
# 2026-11-15 阶段 4 清空：actor 改成必填关键字参数，不传直接 TypeError；这里再守一道，免得有人给它加回默认值。
WRITES_WITHOUT_ACTOR: dict[str, int] = {}


def _writes_without_actor(src: str) -> int:
    n = 0
    for node in ast.walk(ast.parse(src)):
        if (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr in ("update", "delete")
                and isinstance(node.func.value, ast.Name) and node.func.value.id == "domains"
                and not any(k.arg == "actor" for k in node.keywords)):
            n += 1
    return n


def test_record_writes_name_who_did_it():
    found = {name: n for name, src in _py_sources().items() if (n := _writes_without_actor(src))}
    _ratchet(found, WRITES_WITHOUT_ACTOR, "改、删记录时没写操作人的调用",
             "调 domains.update / domains.delete 时传 actor=（是谁改的）。")


# ---------- 规范 3：周期任务都登记，心跳写了有人判 ----------
# 登记表是 hakoniwa/jobs_registry.py 的 JOBS。这里核对它和别处对得上：deploy/ 下的 timer、两条部署路径启用的 timer、
# 源码里写的心跳名、server.py 里启动的循环、/health/deep 的实现、文档里的表。

JOBS = jobs_registry.JOBS
# 部署没启用的 timer（2026-11-15 阶段 2：insight 补进 push.sh，清空了；阶段 3 启用挪进 deploy/apply.sh）
TIMERS_PUSH_DOES_NOT_ENABLE: set[str] = set()
# 「采纳上线」那条路比 push.sh 少启用的。阶段 3（2026-11-15）两条路都调 deploy/apply.sh，清空了，以后只许是空的。
TIMERS_RELEASE_MISSES: set[str] = set()
# 登记了但不进 /health/deep 判定的任务。要往里加，在提交说明里写清为什么它停了不该让健康检查变红。
JOBS_NOT_IN_HEALTH_DEEP: set[str] = {"hg_quota",     # workstation_3 上的推送：停了在观测台照实显示，不算箱庭自己坏了
                                      "music_webm"}   # workstation_3 换 Ogg 为 WebM：停了只是新入库的 Ogg 暂时照旧给 115 直链（时长会错一次），不算箱庭坏了


def _enabled_timers(script: Path, marker: str) -> set[str]:
    lines = [ln for ln in script.read_text(encoding="utf-8").splitlines() if "enable --now" in ln and marker in ln]
    assert lines, f"{_rel(script)} 里找不到启用 timer 的那一行"
    return {m for ln in lines for m in re.findall(r"hakoniwa-([a-z-]+)\.timer", ln)}


def test_every_timer_is_registered_and_enabled_by_both_deploy_paths():
    on_disk = {p.stem.removeprefix("hakoniwa-") for p in DEPLOY.glob("hakoniwa-*.timer")}
    registered = {j.by.removeprefix("hakoniwa-").removesuffix(".timer") for j in JOBS if j.trigger == jobs_registry.TIMER}
    assert on_disk == registered, (
        f"deploy/ 下的定时任务和登记表对不上：只在 deploy/ 里的 {sorted(on_disk - registered)}，只在登记表里的 {sorted(registered - on_disk)}。"
        f"新的定时任务先在 hakoniwa/jobs_registry.py 登记（触发、心跳、多久算停了）。见 {DOC}。")
    # 换代码只有 deploy/apply.sh 一份（规范 9）：push.sh 和「采纳上线」都调它，启用的 timer 就是它启用的那些。
    # 哪条路自己又写了一行 enable --now，就按它自己写的算。
    applied = _enabled_timers(DEPLOY / "apply.sh", "hakoniwa-backup.timer")

    def _path_timers(script: Path) -> set[str]:
        src = script.read_text(encoding="utf-8")
        if "enable --now" in src:
            return _enabled_timers(script, "hakoniwa-backup.timer")
        assert "deploy/apply.sh" in src, f"{_rel(script)} 既不调 deploy/apply.sh，也不自己启用 timer"
        return applied

    push = _path_timers(DEPLOY / "push.sh")
    release = _path_timers(DEPLOY / "hands" / "t3-release.sh")
    install_timers = _enabled_timers(DEPLOY / "install.sh", "hakoniwa-backup.timer")
    _ratchet(on_disk - push, TIMERS_PUSH_DOES_NOT_ENABLE, "push.sh 没启用的定时任务",
             "加了 timer 就在 deploy/apply.sh 的 enable --now 那一行带上它。")
    _ratchet(push - release, TIMERS_RELEASE_MISSES, "采纳上线那条路比 push.sh 少启用的定时任务",
             "两条部署路径启用的 timer 要一样。")
    assert on_disk == install_timers, (
        f"deploy/install.sh 启用的定时任务和 deploy/ 下对不上：漏掉 {sorted(on_disk - install_timers)}，"
        f"多余 {sorted(install_timers - on_disk)}。新装环境也必须同步启用全部 timer。")
    for t in sorted(on_disk):   # 这一轮跑出了问题靠退出码和 OnFailure 提醒；少了这一行，失败了没人知道
        unit = (DEPLOY / f"hakoniwa-{t}.service").read_text(encoding="utf-8")
        assert "OnFailure=hakoniwa-alert@%n.service" in unit, f"deploy/hakoniwa-{t}.service 没有 OnFailure=hakoniwa-alert@%n.service"


def _heartbeats_written() -> set[str]:
    """源码里写的心跳名：Python 里的 heartbeat(conn, "名字")，和 deploy/ 下脚本里的 hakoniwa heartbeat 名字。"""
    in_python = {m for src in _py_sources().values() for m in re.findall(r"""\bheartbeat\(\s*\w+\s*,\s*["']([a-z_-]+)["']""", src)}
    in_shell = {m for p in [*DEPLOY.glob("*.sh"), *DEPLOY.glob("hakoniwa*.service")]
                for m in re.findall(r"hakoniwa heartbeat ([a-z_-]+)", p.read_text(encoding="utf-8"))}
    return in_python | in_shell


def test_every_heartbeat_is_registered_and_judged():
    written, registered = _heartbeats_written(), set(jobs_registry.HEARTBEATS)
    assert not written - registered, (
        f"写了心跳但没登记的任务：{sorted(written - registered)}。在 hakoniwa/jobs_registry.py 的 JOBS 里登记它，不然它停了没人知道。见 {DOC}。")
    assert not registered - written, (
        f"登记了心跳但没有任何地方写的任务：{sorted(registered - written)}。任务跑完用 db.heartbeat(conn, 名字) 记一下"
        f"（shell 脚本调 hakoniwa heartbeat 名字），不然 /health/deep 会一直报它停了。见 {DOC}。")
    for j in JOBS:
        assert j.heartbeat or j.seen_in.startswith("quota_runs:"), f"{j.name} 既不写心跳、也没说最近一次跑完记在哪"
        assert j.stale_after > 0 and j.why, f"{j.name} 没有「多久没心跳算停了」或没写依据"
        if j.every:   # 按固定间隔跑的：至少容三个周期，免得慢一轮就报
            assert j.stale_after >= 3 * j.every, f"{j.name} 的阈值 {j.stale_after} 秒不到三个周期（周期 {j.every} 秒）"
    _ratchet({j.name for j in JOBS if not j.deep}, JOBS_NOT_IN_HEALTH_DEEP, "登记了但不进 /health/deep 判定的任务",
             "登记的任务默认都进 /health/deep；确实不该进的，在提交说明里写清理由。")
    # /health/deep 要求哪些、多久算停了都从登记表来，server.py 里不另写一份
    src = (PKG / "server.py").read_text(encoding="utf-8")
    body = re.search(r"async def health_deep\(.*?\n(?=\n\n)", src, re.S)
    assert body and "jobs_registry.health(" in body.group(0), "server.py 的 health_deep 没有调 jobs_registry.health()"
    assert "HEALTH_STALE" not in src, f"server.py 里又写了一份阈值（HEALTH_STALE）。阈值只记在 hakoniwa/jobs_registry.py。见 {DOC}。"


def test_in_process_loops_are_registered():
    src = (PKG / "server.py").read_text(encoding="utf-8")
    started = set(re.findall(r"tg\.start_soon\(\s*[\w.]*?\b(run_\w+)", src))
    registered = {j.by for j in JOBS if j.trigger == jobs_registry.LOOP} | {j.alt_loop for j in JOBS if j.alt_loop}
    assert started == registered, (
        f"服务进程里常驻的循环和登记表对不上：只在 server.py 里的 {sorted(started - registered)}，只在登记表里的 {sorted(registered - started)}。"
        f"新的周期任务先在 hakoniwa/jobs_registry.py 登记，能用 systemd timer 的不放进服务进程。见 {DOC}。")


def test_doc_table_matches_the_registry():
    doc = (ROOT / DOC).read_text(encoding="utf-8")
    block = re.search(r"<!-- jobs_registry:begin -->\n(.*?)\n<!-- jobs_registry:end -->", doc, re.S)
    assert block, f"{DOC} 规范 3 里找不到登记表（<!-- jobs_registry:begin --> 到 <!-- jobs_registry:end -->）"
    assert block.group(1) == jobs_registry.render_table(), (
        f"{DOC} 规范 3 里的表和 hakoniwa/jobs_registry.py 对不上。跑 python -m hakoniwa.jobs_registry，把打印出来的表贴回那两行标记之间。")


# ---------- 规范 2：交付状态的迁移只走 t3_dispatch.transition() ----------

DELIVERABLE_UPDATES = {
    "hakoniwa/t3_dispatch.py": 1,
}


def test_deliverable_state_changes_go_through_transition():
    sources = _py_sources()
    _ratchet(_counts(r"UPDATE\s+dev_deliverables\b", sources), DELIVERABLE_UPDATES,
             "直接 UPDATE dev_deliverables 的地方",
             "改交付状态统一经 t3_dispatch.transition() 执行。")
    body = re.search(r"\nasync def transition\(.*?\n(?=\nasync def |\ndef )", sources["hakoniwa/t3_dispatch.py"], re.S)
    assert body and "UPDATE dev_deliverables" in body.group(0), "t3_dispatch.py 里那一处 UPDATE dev_deliverables 应该在 transition() 里"


# ---------- 规范 9：在服务器上换代码只有 deploy/apply.sh 一份 ----------

# 「采纳上线」脚本里内联的箱庭部署步骤。阶段 3（2026-11-15）改成调用 deploy/apply.sh 后清零，以后只许是空的。
RELEASE_INLINE_DEPLOY: dict[str, int] = {}
INLINE_DEPLOY_STEPS = {
    "同步并删除线上多余文件": r"rsync\b[^\n]*--delete[^\n]*\$\{?(?:APP|app)\b",   # 往线上目录同步（push.sh 传到暂存目录的那几行不算）
    "重启箱庭服务": r"systemctl --user restart hakoniwa\.service",
    "跑迁移": r"hakoniwa migrate\b",
}


def test_release_flow_does_not_grow_its_own_deploy():
    """在服务器上换代码只写在 deploy/apply.sh 里；push.sh（Mac 入口）和「采纳上线」都调它，不各写一份。"""
    def inline_steps(script: Path) -> dict[str, int]:
        src = script.read_text(encoding="utf-8")
        return {k: n for k, pat in INLINE_DEPLOY_STEPS.items() if (n := len(re.findall(pat, src)))}

    release = DEPLOY / "hands" / "t3-release.sh"
    _ratchet(inline_steps(release), RELEASE_INLINE_DEPLOY, "采纳上线脚本里内联的部署步骤",
             "部署步骤只写在 deploy/apply.sh 里，别处调用它。")
    assert not inline_steps(DEPLOY / "push.sh"), f"deploy/push.sh 里又写了在服务器上换代码的步骤，改到 deploy/apply.sh 里。见 {DOC}。"
    assert "/deploy/apply.sh $rev" in (DEPLOY / "push.sh").read_text(encoding="utf-8"), "push.sh 要经 ssh 跑 deploy/apply.sh"
    assert '"$RELEASE_DIR/deploy/apply.sh"' in release.read_text(encoding="utf-8"), "采纳上线在 cloud_server 上要跑发布仓里的 deploy/apply.sh"
    applied = inline_steps(DEPLOY / "apply.sh")
    assert set(applied) == set(INLINE_DEPLOY_STEPS), f"deploy/apply.sh 里找不到这些部署步骤：{set(INLINE_DEPLOY_STEPS) - set(applied)}"


# ---------- 规范 1：页面不把失败显示成成功 ----------

# 新空间里接口失败时回落成「成功」、写死的安心话、或拿别的接口拼一份看起来像真数的回落。
# 要找的写法列在这里；白名单 2026-11-15 清空了（阶段 2），以后只许是空的。
FAKE_FALLBACK_PATTERNS = (
    r"ok:\s*true\s*,\s*local_only:\s*true",   # 卡带更新失败也返回成功
    r"已从箱庭封存底册实时调取",                  # 底册接口失败时写死的副标题
    r"在封存库中完好保存",                        # 同上，写死的摘要
    r"buildFallback\w*FromExistingApis",        # 台面、观测台读不到时拿 /api/today、/api/resources 拼的回落（字段名还读错了）
    r"主力编码助手就绪",                          # 把「第三方 Sonnet 消耗：N%」整句换成安心话的清洗规则
)
FAKE_FALLBACKS: dict[str, int] = {}


def test_pages_do_not_fake_success_or_freshness():
    text = "\n".join(p.read_text(encoding="utf-8") for p in sorted(SPACE.glob("*.js")))
    found = {pat: n for pat in FAKE_FALLBACK_PATTERNS if (n := len(re.findall(pat, text)))}
    _ratchet(found, FAKE_FALLBACKS, "接口失败时回落成成功或写死安心话的地方",
             "读不到就显示读不到，不返回 ok: true，也不写死「完好」这类话。")


# ---------- 已退役的两块不再长新文件（2026-11-15 用户决定） ----------

OLD_BRAIN_MODULES = {
    "__init__.py", "actions.py", "intents.py", "items.py", "jobs.py", "llm.py", "plain.py", "runner.py",
    "schedule.py", "stream.py", "tools.py",
}
OLD_DESKTOP_SCRIPTS = {
    "butler.js", "chat-core.js", "curtain-words.js", "login.js", "mail.js", "mailbox.js",
    "music-auto.js", "music-engine.js", "music-lyrics.js", "music-session.js", "nijika-offer.js",
    "os-app-mail.js", "os-app-shared.js", "os-audio.js", "os-brain.js", "os-motion.js",
    "os-music-widget.js", "os-music.js", "os-preview-win.js", "os-skin.js",
    "quotas.js", "reviews.js", "say-card.js", "settings.js",
}


def test_retired_areas_get_no_new_files():
    """旧大脑和旧桌面退役了：不往里加新文件。删文件不用改这里。"""
    new_brain = {p.name for p in (PKG / "brain").glob("*.py")} - OLD_BRAIN_MODULES
    assert not new_brain, (
        f"hakoniwa/brain/ 里多了 {sorted(new_brain)}。旧大脑已退役（{DOC}）：新能力做成助手能调的工具，不在这里加模块。")
    new_views = {p.name for p in (PKG / "static" / "views").glob("*.js")} - OLD_DESKTOP_SCRIPTS
    assert not new_views, (
        f"hakoniwa/static/views/ 里多了 {sorted(new_views)}。旧桌面已退役（{DOC}）：新界面做在 hakoniwa/static/space/。")


# ---------- 迁移编号唯一性守门（2026-11-19：历史 14 组重号冻结为只减不增白名单，严禁新增撞号迁移） ----------

HISTORICAL_DUPLICATE_MIGRATIONS = {
    "031": 2, "034": 2, "075": 2, "077": 2, "092": 2, "093": 2, "096": 2,
    "098": 2, "102": 3, "106": 2, "119": 2, "120": 2, "122": 2, "123": 2,
}


def test_migration_numbers_do_not_grow_duplicates():
    from collections import Counter
    migs = sorted(p.name for p in (PKG / "migrations").glob("*.sql"))
    cnt = Counter(m.split("_", 1)[0] for m in migs)
    dups = {k: v for k, v in cnt.items() if v > 1}
    _ratchet(
        dups,
        HISTORICAL_DUPLICATE_MIGRATIONS,
        "数据库迁移编号出现新增撞号",
        "新增迁移必须先查看 hakoniwa/migrations/ 最大编号再 +1，禁止复用已有编号。",
    )


# ---------- 循环依赖守门（2026-11-19 Batch 3A：提取 http_core.py 后严禁新增反向 import server） ----------

REVERSE_SERVER_IMPORTS_ALLOWED = {
    "hakoniwa/mcp_tools.py": 2,
    "hakoniwa/media_routines.py": 2,
    "hakoniwa/music_artist.py": 1,
    "hakoniwa/music_online.py": 1,
    "hakoniwa/nijika_mcp.py": 2,
    "hakoniwa/plain_chat.py": 1,
}


def test_reverse_server_imports_only_shrink():
    from hakoniwa import http_core, server
    assert http_core.state is server.state
    assert http_core.api is server.api
    assert http_core.audit is server.audit
    assert http_core.register_error is server.register_error
    sources = {k: v for k, v in _py_sources().items() if k != "hakoniwa/server.py"}
    found = _counts(r"(?m)^\s*from\s+\.+\s*import\s+[^\n]*\bserver\b|^\s*from\s+\.+server\s+import\b", sources)
    _ratchet(
        found,
        REVERSE_SERVER_IMPORTS_ALLOWED,
        "反向导入 server.py 的位置",
        "共享 HTTP 原语（state / api / audit / register_error / _json / _body / server_stopping）统一从 hakoniwa.http_core 导入，禁止新增反向 import server。",
    )


# ---------- Navidrome 只读 SQLite 单一入口与 MCP 别名表驱动守门（2026-11-19 Batch 3B） ----------

SQLITE_CONNECT_ALLOWED = {
    "hakoniwa/music.py": 1,     # open_navidrome_ro 唯一入口
    "hakoniwa/qqtalk.py": 1,    # QQ 本地库（非 Navidrome）
    "hakoniwa/hands.py": 1,     # 远端 Mac 巡检内联脚本字符串
}


def test_navidrome_sqlite_only_opens_through_open_navidrome_ro():
    _ratchet(
        _counts(r"\bsqlite3\.connect\(", _py_sources()),
        SQLITE_CONNECT_ALLOWED,
        "直接调用 sqlite3.connect 的位置",
        "读取 Navidrome 本地库统一使用 hakoniwa.music.open_navidrome_ro(db_path)，确保只读与退出关闭防 FD 泄漏。",
    )


def test_no_legacy_alife_mcp_tool_aliases():
    from hakoniwa import mcp_tools
    src = (PKG / "mcp_tools.py").read_text(encoding="utf-8")
    tree = ast.parse(src)
    handwritten = [n.name for n in tree.body if isinstance(n, (ast.AsyncFunctionDef, ast.FunctionDef)) and n.name.startswith("alife_")]
    assert not handwritten, f"历史 alife_* MCP 工具别名已于 2026-11-23 Wave G 退役，不再新增：{handwritten}"
    tools = mcp_tools.mcp._tool_manager._tools
    leftover = sorted(name for name in tools if name.startswith("alife_"))
    assert not leftover, f"已退役的 alife_* 工具不应继续注册：{leftover}"


# 巨型单文件只减不增硬上限（2026-11-19 立规）：迫使后续功能外拆模块，禁止继续往上帝文件里堆代码。
LARGE_FILE_MAX_LINES = {
    "hakoniwa/review_hub.py": 3670,
    "hakoniwa/static/space/space.css": 6621,
    "hakoniwa/server.py": 920,
    "hakoniwa/static/space/space-api.js": 4228,
    "hakoniwa/static/space/review-view.js": 3360,
    "hakoniwa/static/space/space-shell.js": 3005,
    "hakoniwa/living_desk.py": 3138,
    "deploy/agent_host_15/nijika_hermes_daemon.py": 3084,
    "hakoniwa/static/space/wallpaper-picker.js": 2905,
}


def test_large_files_only_shrink():
    over = []
    for rel, cap in LARGE_FILE_MAX_LINES.items():
        p = ROOT / rel
        if not p.exists():
            continue
        lines = p.read_text(encoding="utf-8").count("\n")
        if lines > cap:
            over.append(f"{rel}: {lines} > {cap} (+{lines - cap})")
    assert not over, (
        "超长单文件不允许继续膨胀（请外拆独立模块，再把上限改小）：\n" + "\n".join(over)
    )


# ---------- 规范 10：分层（只减不增：函数内晚引入与底层向上引用，2026-11-22 阶段 5.1 立门） ----------

BASE_LAYER_MODULES = {
    "config", "clock", "seal", "db", "auth", "words", "status", "jobs_registry",
    "ops_health", "viewer", "views", "domains", "nenrin", "fx", "place_names",
    "privacy_scan", "blobstore",
}

# 底层模块不许引入（顶上或函数里都算）非底层模块；2026-11-22 阶段 5.3 已清空白名单。
BASE_LAYER_UPWARD: set[str] = set()

# 各文件里「函数/块内引入自家模块」的语句数（不算 cli.py），只减不增。
LAZY_INTERNAL_IMPORTS = {
    "hakoniwa/app_insights.py": 1,
    "hakoniwa/atelier.py": 8,
    "hakoniwa/attention.py": 2,
    "hakoniwa/auth.py": 1,
    "hakoniwa/backfill.py": 1,
    "hakoniwa/brain/llm.py": 1,
    "hakoniwa/brain/schedule.py": 7,
    "hakoniwa/calendar_hub.py": 2,
    "hakoniwa/cellar.py": 2,
    "hakoniwa/cinema.py": 2,
    "hakoniwa/clock.py": 1,
    "hakoniwa/compute_outputs.py": 2,
    "hakoniwa/connectors.py": 2,
    "hakoniwa/context_builder.py": 5,
    "hakoniwa/data_sources.py": 4,
    "hakoniwa/day_page.py": 6,
    "hakoniwa/daylog.py": 1,
    "hakoniwa/daytalk.py": 3,
    "hakoniwa/db.py": 1,
    "hakoniwa/desk_pack.py": 3,
    "hakoniwa/event_coalescer.py": 2,
    "hakoniwa/events.py": 7,
    "hakoniwa/feedback.py": 1,
    "hakoniwa/fx.py": 2,
    "hakoniwa/gallery_sources.py": 1,
    "hakoniwa/gcal.py": 2,
    "hakoniwa/hands.py": 4,
    "hakoniwa/http_core.py": 2,
    "hakoniwa/intent_loop.py": 3,
    "hakoniwa/inventory.py": 1,
    "hakoniwa/life_recall.py": 1,
    "hakoniwa/live.py": 1,
    "hakoniwa/living_desk.py": 5,
    "hakoniwa/loop.py": 2,
    "hakoniwa/mail.py": 5,
    "hakoniwa/mailbox.py": 1,
    "hakoniwa/mcp_tools.py": 2,
    "hakoniwa/media_routines.py": 2,
    "hakoniwa/music_artist.py": 1,
    "hakoniwa/music_control.py": 5,
    "hakoniwa/music_history.py": 1,
    "hakoniwa/music_lore.py": 2,
    "hakoniwa/music_lyrics_check.py": 1,
    "hakoniwa/music_media.py": 2,
    "hakoniwa/music_online.py": 1,
    "hakoniwa/music_title_clean.py": 1,
    "hakoniwa/nijika_bridge.py": 18,
    "hakoniwa/nijika_drawings.py": 2,
    "hakoniwa/nijika_inner.py": 1,
    "hakoniwa/nijika_mcp.py": 9,
    "hakoniwa/nijika_screen.py": 2,
    "hakoniwa/notify.py": 1,
    "hakoniwa/observatory.py": 1,
    "hakoniwa/offers.py": 1,
    "hakoniwa/overview.py": 1,
    "hakoniwa/plain_chat.py": 9,
    "hakoniwa/pm.py": 6,
    "hakoniwa/portrait.py": 1,
    "hakoniwa/presence.py": 1,
    "hakoniwa/probe.py": 1,
    "hakoniwa/sanctuary.py": 4,
    "hakoniwa/say.py": 1,
    "hakoniwa/sense_distill.py": 3,
    "hakoniwa/space_control.py": 3,
    "hakoniwa/space_wallpaper.py": 3,
    "hakoniwa/streams.py": 1,
    "hakoniwa/together.py": 2,
    "hakoniwa/wechat_archive.py": 2,
}


def _scan_layer_imports() -> tuple[dict[str, int], set[str]]:
    sources = _py_sources()
    mods: dict[str, str] = {}
    for rel in sources:
        if "/static/" in rel:
            continue
        mod = rel[:-3].replace("/", ".")
        if mod.endswith(".__init__"):
            mod = mod[:-9]
        mods[mod] = rel

    lazy: dict[str, int] = {}
    upward: set[str] = set()
    for name, rel in mods.items():
        tree = ast.parse(sources[rel])
        top = {id(n) for n in tree.body}
        pkg = name if rel.endswith("__init__.py") else name.rsplit(".", 1)[0]
        short = name.removeprefix("hakoniwa.")
        for node in ast.walk(tree):
            targets: list[str] = []
            if isinstance(node, ast.ImportFrom):
                base = pkg.split(".")
                if node.level:
                    base = base[: len(base) - (node.level - 1)]
                    b = ".".join(base + ([node.module] if node.module else []))
                else:
                    b = node.module or ""
                targets += [f"{b}.{a.name}" for a in node.names if f"{b}.{a.name}" in mods]
                if b in mods and not mods[b].endswith("__init__.py"):
                    targets.append(b)
            elif isinstance(node, ast.Import):
                targets += [a.name for a in node.names if a.name in mods]
            targets = [t for t in targets if t != name]
            if targets and id(node) not in top and short != "cli":
                lazy[rel] = lazy.get(rel, 0) + 1
            for t in targets:
                ts = t.removeprefix("hakoniwa.")
                if short in BASE_LAYER_MODULES and ts not in BASE_LAYER_MODULES:
                    upward.add(f"{short}->{ts}")
    return lazy, upward


def test_layer_dependencies_and_lazy_imports():
    lazy, upward = _scan_layer_imports()
    _ratchet(
        upward,
        BASE_LAYER_UPWARD,
        "底层模块向上引用非底层模块",
        "要用的东西在更底层就直接在顶上引入；在更上层就说明方向反了，把那段逻辑挪到上层，或者让上层注册回调。",
    )
    _ratchet(
        lazy,
        LAZY_INTERNAL_IMPORTS,
        "函数内临时引入自家模块（不含 cli.py）",
        "要用的东西在更底层就直接在顶上引入；在更上层就说明方向反了，把那段逻辑挪到上层，或者让上层注册回调。",
    )


def _find_undefined_names(path: Path) -> list[tuple[int, str]]:
    """纯 AST 作用域静态检查：专门在上线前拦住删掉变量/正则/import 却漏删调用点导致的线上 NameError。"""
    import builtins

    builtin_names = set(dir(builtins)) | {
        "__file__", "__name__", "__doc__", "__package__", "__spec__", "__annotations__",
    }
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    has_future_ann = any(
        isinstance(n, ast.ImportFrom) and n.module == "__future__" and any(a.name == "annotations" for a in n.names)
        for n in tree.body
    )
    errors: list[tuple[int, str]] = []

    def target_names(t: ast.AST) -> set[str]:
        if isinstance(t, ast.Name):
            return {t.id}
        if isinstance(t, (ast.Tuple, ast.List)):
            out: set[str] = set()
            for e in t.elts:
                out.update(target_names(e))
            return out
        if isinstance(t, ast.Starred):
            return target_names(t.value)
        return set()

    def pattern_names(p: ast.AST) -> set[str]:
        out: set[str] = set()
        for n in ast.walk(p):
            if isinstance(n, (ast.MatchAs, ast.MatchStar)) and n.name:
                out.add(n.name)
            elif isinstance(n, ast.MatchMapping) and n.rest:
                out.add(n.rest)
        return out

    def arg_names(args: ast.arguments) -> set[str]:
        out = {a.arg for a in (*args.posonlyargs, *args.args, *args.kwonlyargs)}
        if args.vararg:
            out.add(args.vararg.arg)
        if args.kwarg:
            out.add(args.kwarg.arg)
        return out

    def collect_assigned(stmts: list[ast.stmt], *, recurse_blocks: bool = True) -> set[str]:
        names: set[str] = set()
        for node in stmts:
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                names.add(node.name)
            elif isinstance(node, ast.Import):
                for a in node.names:
                    names.add(a.asname or a.name.split(".")[0])
            elif isinstance(node, ast.ImportFrom):
                for a in node.names:
                    names.add("*" if a.name == "*" else (a.asname or a.name))
            elif isinstance(node, (ast.Global, ast.Nonlocal)):
                names.update(node.names)
            elif isinstance(node, ast.Assign):
                for t in node.targets:
                    names.update(target_names(t))
            elif isinstance(node, (ast.AnnAssign, ast.AugAssign)):
                if node.target:
                    names.update(target_names(node.target))
            elif isinstance(node, (ast.For, ast.AsyncFor)):
                names.update(target_names(node.target))
                if recurse_blocks:
                    names.update(collect_assigned(node.body))
                    names.update(collect_assigned(node.orelse))
            elif isinstance(node, (ast.With, ast.AsyncWith)):
                for item in node.items:
                    if item.optional_vars:
                        names.update(target_names(item.optional_vars))
                if recurse_blocks:
                    names.update(collect_assigned(node.body))
            elif isinstance(node, (ast.If, ast.While)) and recurse_blocks:
                names.update(collect_assigned(node.body))
                names.update(collect_assigned(node.orelse))
            elif isinstance(node, ast.Try) and recurse_blocks:
                names.update(collect_assigned(node.body))
                for h in node.handlers:
                    if h.name:
                        names.add(h.name)
                    names.update(collect_assigned(h.body))
                names.update(collect_assigned(node.orelse))
                names.update(collect_assigned(node.finalbody))
            elif isinstance(node, ast.Match) and recurse_blocks:
                for c in node.cases:
                    names.update(pattern_names(c.pattern))
                    names.update(collect_assigned(c.body))
            if recurse_blocks and not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Lambda)):
                for child in ast.walk(node):
                    if isinstance(child, ast.NamedExpr):
                        names.add(child.target.id)
        return names

    def visit_expr(node: ast.AST | None, scopes: list[set[str]]) -> None:
        if node is None:
            return
        if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Load):
            if node.id not in builtin_names and not any(node.id in s or "*" in s for s in scopes):
                errors.append((node.lineno, node.id))
            return
        if isinstance(node, ast.Lambda):
            for d in (*node.args.defaults, *node.args.kw_defaults):
                visit_expr(d, scopes)
            visit_expr(node.body, scopes + [arg_names(node.args)])
            return
        if isinstance(node, (ast.ListComp, ast.SetComp, ast.GeneratorExp, ast.DictComp)):
            cur = list(scopes)
            for g in node.generators:
                visit_expr(g.iter, cur)
                cur = cur + [target_names(g.target)]
                for cond in g.ifs:
                    visit_expr(cond, cur)
            if isinstance(node, ast.DictComp):
                visit_expr(node.key, cur)
                visit_expr(node.value, cur)
            else:
                visit_expr(node.elt, cur)
            return
        if isinstance(node, ast.NamedExpr):
            visit_expr(node.value, scopes)
            return
        for child in ast.iter_child_nodes(node):
            visit_expr(child, scopes)

    def visit_stmts(stmts: list[ast.stmt], scopes: list[set[str]]) -> None:
        for n in stmts:
            if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)):
                for d in n.decorator_list:
                    visit_expr(d, scopes)
                for d in (*n.args.defaults, *n.args.kw_defaults):
                    visit_expr(d, scopes)
                if not has_future_ann:
                    for a in (*n.args.posonlyargs, *n.args.args, *n.args.kwonlyargs):
                        visit_expr(a.annotation, scopes)
                    if n.args.vararg:
                        visit_expr(n.args.vararg.annotation, scopes)
                    if n.args.kwarg:
                        visit_expr(n.args.kwarg.annotation, scopes)
                    visit_expr(n.returns, scopes)
                visit_stmts(n.body, scopes + [arg_names(n.args) | collect_assigned(n.body)])
            elif isinstance(n, ast.ClassDef):
                for d in (*n.decorator_list, *n.bases):
                    visit_expr(d, scopes)
                for kw in n.keywords:
                    visit_expr(kw.value, scopes)
                cls_scope = collect_assigned(n.body, recurse_blocks=False)
                for cn in n.body:
                    if isinstance(cn, (ast.FunctionDef, ast.AsyncFunctionDef)):
                        visit_stmts([cn], scopes)
                    else:
                        visit_stmts([cn], scopes + [cls_scope])
            elif isinstance(n, ast.AnnAssign):
                if not has_future_ann:
                    visit_expr(n.annotation, scopes)
                visit_expr(n.value, scopes)
                if isinstance(n.target, (ast.Attribute, ast.Subscript)):
                    visit_expr(n.target, scopes)
            elif isinstance(n, (ast.For, ast.AsyncFor)):
                visit_expr(n.iter, scopes)
                visit_stmts(n.body, scopes)
                visit_stmts(n.orelse, scopes)
            elif isinstance(n, (ast.With, ast.AsyncWith)):
                for item in n.items:
                    visit_expr(item.context_expr, scopes)
                visit_stmts(n.body, scopes)
            elif isinstance(n, (ast.If, ast.While)):
                visit_expr(n.test, scopes)
                visit_stmts(n.body, scopes)
                visit_stmts(n.orelse, scopes)
            elif isinstance(n, ast.Try):
                visit_stmts(n.body, scopes)
                for h in n.handlers:
                    visit_expr(h.type, scopes)
                    visit_stmts(h.body, scopes)
                visit_stmts(n.orelse, scopes)
                visit_stmts(n.finalbody, scopes)
            elif isinstance(n, ast.Match):
                visit_expr(n.subject, scopes)
                for c in n.cases:
                    visit_expr(c.guard, scopes)
                    visit_stmts(c.body, scopes)
            elif isinstance(n, (ast.Import, ast.ImportFrom, ast.Global, ast.Nonlocal, ast.Pass, ast.Break, ast.Continue)):
                pass
            else:
                visit_expr(n, scopes)

    visit_stmts(tree.body, [collect_assigned(tree.body)])
    return errors


def test_no_undefined_names_in_python_sources():
    """上线硬门禁：全仓 hakoniwa/ 与 deploy/agent_host_15/ 绝不允许存在未定义变量（防删正则/漏 import 引发线上 NameError）。"""
    bad: list[str] = []
    for base in (ROOT / "hakoniwa", ROOT / "deploy" / "agent_host_15"):
        for p in sorted(base.rglob("*.py")):
            rel = p.relative_to(ROOT).as_posix()
            for ln, sym in _find_undefined_names(p):
                bad.append(f"{rel}:{ln} 未定义符号 {sym}")
    assert not bad, "发现未定义 Python 符号（线上必抛 NameError）：\n" + "\n".join(bad)
