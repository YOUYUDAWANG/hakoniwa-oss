"""周期任务登记表（docs/backend-standard.md 规范 3）。

2026-11-15 后端审查：「管线活没活」有五套互不相通的机制——有的任务写了心跳没人判，有的有阈值没人写，
有的两样都没有。这里是唯一的一张表：每个周期任务一条，写明谁触发、多久一次、心跳叫什么、多久没心跳算停了。
`/health/deep` 的 expected 和阈值都从这张表生成（health()），不在别处再写一份。

加一个周期任务：
1. 在 JOBS 里加一条；
2. 任务跑完用 `db.heartbeat(conn, "<心跳名>")` 记一下（shell 脚本在末尾调 `hakoniwa heartbeat <心跳名>`）；
3. 跑 `python -m hakoniwa.jobs_registry` 把打印出来的表贴回 docs/backend-standard.md 规范 3。
守门测试（tests/test_backend_standard.py）对着这张表核对：deploy/ 下的 timer、server.py 里启动的循环、
源码里写的心跳名、文档里的表，少一样就红。

阈值怎么定：
- 按固定间隔跑的：周期的三倍，加上一轮最长能跑多久（systemd 的 TimeoutStartSec 或循环自己的退避上限）。
- 按钟点跑的（一天几次、一天一次、一月一次）：按它实际的最长间隔加余量，不套三倍。

从没写过心跳的任务（新登记的、刚启用的）：第一次被健康检查看到时记下「从这时起等它」
（settings 里 `jobs.expected_since.<名字>`），等满它自己的阈值还没有心跳才算停了。
这样新任务一上线不会马上红，但也不会永远没人管。
"""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import timedelta
from typing import Any

import asyncpg

from . import status

log = logging.getLogger("hakoniwa.jobs_registry")

MailHealthProbeFn = Callable[[asyncpg.Connection, float], Awaitable[dict[str, Any]]]
_MAIL_HEALTH_PROBE: MailHealthProbeFn | None = None


def register_mail_health_probe(fn: MailHealthProbeFn | None) -> None:
    """由上层 mail_projection 注册邮箱健康探针，保持 jobs_registry 基础层零向上导入与零 mail_* 裸 SQL。"""
    global _MAIL_HEALTH_PROBE
    _MAIL_HEALTH_PROBE = fn


def get_mail_health_probe() -> MailHealthProbeFn | None:
    return _MAIL_HEALTH_PROBE

MINUTE, HOUR, DAY = 60, 3600, 86400

TIMER, LOOP, PUSH = "timer", "loop", "push"


@dataclass(frozen=True)
class Job:
    name: str            # 登记名；/health/deep 的 expected、stale 里用的就是它
    label: str           # 给人看的叫法
    trigger: str         # TIMER：systemd timer；LOOP：服务进程里的常驻循环；PUSH：别的机器推来
    by: str              # timer 文件名 / 循环函数名 / 推送方的说明
    schedule: str        # 给人看的周期
    every: int | None    # 固定间隔的秒数；按钟点跑的是 None
    stale_after: int     # 多久没心跳算停了（秒）
    why: str             # 这个阈值是怎么来的
    heartbeat: str = ""  # settings 里 heartbeat.<这个>；空的表示不写 settings 心跳，看 seen_in
    seen_in: str = "settings"   # 最近一次跑完记在哪：settings（心跳）或 quota_runs:<来源>
    when: str = ""       # 什么情况下才要求它：空 = 总是；mail / watch / loop / nenrin / hg 见 health()
    alt_loop: str = ""   # 设了 HAKONIWA_BACKGROUND_LOOPS 时改在服务进程里跑的那个循环
    deep: bool = True    # 进不进 /health/deep 的判定


JOBS: tuple[Job, ...] = (
    Job("mail", "收信", TIMER, "hakoniwa-mail.timer", "每 1 分钟", 1 * MINUTE, 3 * MINUTE + 600,
        "三个周期，加一轮最长 600 秒（TimeoutStartSec）", heartbeat="mail", when="mail", alt_loop="run_mail"),
    Job("calendar", "日历同步和日程提醒", TIMER, "hakoniwa-mail.timer", "每 1 分钟（和收信同一条命令）", 1 * MINUTE, 3 * MINUTE + 600,
        "和收信一样", heartbeat="calendar", when="mail"),
    Job("watch", "盯梢与清扫", TIMER, "hakoniwa-watch.timer", "每 10 分钟", 10 * MINUTE, 3 * 10 * MINUTE + 300,
        "三个周期，加一轮最长 300 秒", heartbeat="watch", when="watch", alt_loop="run_watch"),
    Job("inventory", "机器与额度清单", TIMER, "hakoniwa-inventory.timer", "每 30 分钟", 30 * MINUTE, 3 * 30 * MINUTE + 300,
        "三个周期，加一轮最长 300 秒", heartbeat="inventory"),
    Job("insight", "理解同步", TIMER, "hakoniwa-insight.timer", "每 30 分钟", 30 * MINUTE, 3 * 30 * MINUTE + 600,
        "三个周期，加一轮最长 600 秒", heartbeat="insight"),
    Job("review-auto", "复盘自动整理与剖析", TIMER, "hakoniwa-review.timer", "每 5 分钟", 5 * MINUTE, 3 * 5 * MINUTE + 1200,
        "三个周期，加一轮最长 1200 秒（TimeoutStartSec）", heartbeat="review-auto"),
    Job("voice", "声纹与异步转写", TIMER, "hakoniwa-voice.timer", "每 2 分钟", 2 * MINUTE, 3 * 2 * MINUTE + 600,
        "三个周期，加一轮最长 600 秒（TimeoutStartSec）", heartbeat="voice"),
    Job("backup", "每夜备份", TIMER, "hakoniwa-backup.timer", "每天 04:50", None, 26 * HOUR,
        "一天一次，加 2 小时余量（随机延迟 5 分钟、导出和上传）", heartbeat="backup"),
    Job("backup-light", "每小时轻备份", TIMER, "hakoniwa-backup-light.timer", "每小时第 35 分", HOUR, 3 * HOUR + 10 * MINUTE,
        "三个周期，加 10 分钟余量", heartbeat="backup-light"),
    Job("restore-drill", "恢复演练", TIMER, "hakoniwa-restore-drill.timer", "每月 3 日 05:30", None, 32 * DAY,
        "最长的月 31 天，加 1 天余量", heartbeat="restore-drill"),
    Job("schedule", "定时任务调度", LOOP, "run_schedule", "每 60 秒", 60, 3 * 60 + 60,
        "三个周期加 60 秒", heartbeat="schedule"),
    # 和定时任务调度同一个循环：到了该扫的一期（切日后十分钟、中午）才干活，扫成了才写心跳
    Job("day_page", "日页定稿", LOOP, "run_schedule", "每天 00:10、12:10（和定时任务调度同一个循环）", None, 14 * HOUR,
        "最长的间隔是 12:10 到次日 00:10（12 小时），加 2 小时余量", heartbeat="day-page"),
    Job("router", "事件路由", LOOP, "run_router", "有事件就醒，最长 30 秒扫一次", 30, 3 * 30 + 60,
        "三个周期加 60 秒", heartbeat="router"),
    Job("mail_realtime", "实时收信（IMAP IDLE / Gmail 增量脉搏）", LOOP, "run_mail_realtime",
        "常驻；IMAP IDLE 推送 + 客户端在线每 12 秒查 Gmail 增量，离线每 55 秒", 55, 3 * 55 + 120,
        "三个周期加 120 秒", heartbeat="mail_realtime", when="mail"),
    Job("nenrin_feed", "年轮变更流", LOOP, "run_nenrin_feed", "常驻；流上安静时每 30 秒记一次，流断了每 60 秒拉一次", 60, 3 * 60 + 120,
        "三个周期加 120 秒", heartbeat="nenrin_feed", when="nenrin"),
    # 2026-11-15 并进年轮变更流那个循环（规范 4：变更流只由一个消费者拉）：每拉完一轮写，流上安静时最多每 30 秒跑一次跟进的杂事再写，
    # 所以阈值和 nenrin_feed 一样。以后两个心跳可以并成一个：把这一条删掉、events.py 里写 follow 心跳的两处删掉，同一次上线。
    Job("follow", "年轮待办跟进", LOOP, "run_nenrin_feed", "和年轮变更流同一个循环；每拉完一轮写，流上安静时每 30 秒跑一次跟进再写", 60, 3 * 60 + 120,
        "和年轮变更流一样：三个周期加 120 秒", heartbeat="follow", when="nenrin"),
    Job("sense_sync", "关注同步", LOOP, "run_sense_sync", "每 10 分钟", 10 * MINUTE, 3 * 10 * MINUTE + 120,
        "三个周期加 120 秒", heartbeat="sense_sync"),
    Job("workshop_sync", "工坊多机同步与治理", LOOP, "run_workshop_sync", "每 25 秒", 25, 3 * 25 + 90,
        "三个周期加 90 秒（含多机网络超时余量）", heartbeat="workshop_sync"),
    Job("channel", "中台卡片通道", LOOP, "run_channel", "常驻；一次长轮询最长 50 秒", 50, 3 * 50 + 300,
        "三个周期，加中台连不上时最长 300 秒的退避", heartbeat="channel", when="loop"),
    Job("hg_quota", "HG 额度同步", PUSH, "Mac mini 的 launchd com.hakoniwa.hg-quota（deploy/mac/hg-quota-push.py）", "每 5 分钟推一次", 5 * MINUTE,
        3 * 5 * MINUTE + 5 * MINUTE, "三个周期加 5 分钟；观测台额度条用的是同一个数（quotas.HG_SYNC_STALE）",
        seen_in="quota_runs:hg", when="hg", deep=False),   # Mac mini 关机不等于箱庭坏了：同步停了在观测台额度条上照实显示，不让 /health/deep 变红
    Job("music_webm", "Safari 和音栖的音乐版本转换", PUSH, "Mac mini 的 launchd com.hakoniwa.music-webm（deploy/mac/music-webm-sync.py）",
        "每 5 分钟来问一次", 5 * MINUTE, 3 * 5 * MINUTE + 4 * MINUTE, "三个周期，加一轮最长 4 分钟",
        heartbeat="music_webm", deep=False),   # 同上：Mac mini 停了只是新歌暂时没换好（照旧给直链），不让 /health/deep 变红
    Job("music_lyrics_align", "本地曲库歌词音频人声自动偏移校准", PUSH, "Mac mini 的 launchd com.hakoniwa.music-lyrics-align（deploy/mac/music-lyrics-align.py）",
        "每 5 分钟来问一次", 5 * MINUTE, 3 * 5 * MINUTE + 6 * MINUTE, "三个周期，加一轮音频推理最长 6 分钟",
        heartbeat="music_lyrics_align", deep=False),   # Mac mini 停了只是新歌暂未自动校准，不影响箱庭运行
    Job("hermes-backup", "虹夏会话库备份", PUSH, "Studio 的 launchd org.hakoniwa.xiaoxia.backup（deploy/runtime/hermes-backup.py）",
        "每天 04:40", None, 26 * HOUR, "一天一次，加 2 小时余量",
        heartbeat="hermes-backup", when="bridge"),
)

BY_NAME: dict[str, Job] = {j.name: j for j in JOBS}
HEARTBEATS: frozenset[str] = frozenset(j.heartbeat for j in JOBS if j.heartbeat)
SINCE_PREFIX = "jobs.expected_since."
WHEN_LABELS = {"": "总是", "mail": "连了邮箱", "watch": "配了中台来源 key", "loop": "配了中台通道", "nenrin": "配了年轮",
               "hg": "HG 推过至少一次", "bridge": "桥连过"}


def stale_after(name: str) -> int:
    return BY_NAME[name].stale_after


def _span(seconds: int) -> str:
    if seconds % DAY == 0:
        return f"{seconds // DAY} 天"
    parts = [(seconds // HOUR, "小时"), (seconds % HOUR // MINUTE, "分钟"), (seconds % MINUTE, "秒")]
    return " ".join(f"{n} {word}" for n, word in parts if n)


def render_table() -> str:
    """登记表的 Markdown 版，贴在 docs/backend-standard.md 规范 3 里（守门测试核对两边一字不差）。"""
    head = ["| 任务 | 触发 | 周期 | 心跳 | 多久没心跳算停了 | 什么时候要求它 |", "|---|---|---|---|---|---|"]
    rows = []
    for j in JOBS:
        by = f"`{j.by}`" if j.trigger != PUSH else j.by
        by = {TIMER: by, LOOP: f"进程内 {by}", PUSH: f"外部推送：{by}"}[j.trigger]
        if j.alt_loop:
            by += f"（或进程内 `{j.alt_loop}`）"
        beat = f"`{j.heartbeat}`" if j.heartbeat else f"不写；看 `{j.seen_in.replace(':', '` 的 `')}` 那一行的时间"
        rows.append(f"| {j.label} | {by} | {j.schedule} | {beat} | {_span(j.stale_after)}（{j.why}） | {WHEN_LABELS[j.when]} |")
    return "\n".join(head + rows)


async def health(conn: asyncpg.Connection, on: dict[str, bool]) -> dict[str, Any]:
    """按登记表判谁停了。on 是调用方知道的开关（watch / loop / nenrin）；mail 和 hg 这里自己从库里看。

    返回 /health/deep 的正文：ok、stale（停了的）、failed（推来或采集明确报失败的）、ages（每个心跳多少秒前）、
    expected（要求有心跳的）、waiting（从没写过心跳、还在等第一次的）、jobs（每个登记任务一行，含 state / age_label / error）。"""
    rows = await conn.fetch(
        """SELECT key, extract(epoch FROM now() - updated_at) AS age FROM settings
           WHERE key LIKE 'heartbeat.%' OR key LIKE $1""", SINCE_PREFIX + "%")
    ages = {r["key"][len("heartbeat."):]: float(r["age"]) for r in rows if r["key"].startswith("heartbeat.")}
    since = {r["key"][len(SINCE_PREFIX):]: float(r["age"]) for r in rows if r["key"].startswith(SINCE_PREFIX)}
    mail_stale_after = float(BY_NAME["mail"].stale_after)
    # 收信：按是否连了邮箱决定是否要求（不按 mail_age 非空），全部账号掉授权时立即标红而非静默关掉；
    # 单个账号偶发一次超时但仍在 stale_after（16 分钟）内刚同步过，由 ops_health（连败阈值）与设置页 last_error 反映，
    # 不把整条收信任务瞬时打红成 503；仅从未成功同步过或距上次成功同步已超过 stale_after 的报错账号才标 failed。
    mail_stats = (
        await _MAIL_HEALTH_PROBE(conn, mail_stale_after)
        if _MAIL_HEALTH_PROBE is not None
        else {"total": 0, "ok_cnt": 0, "stale_errors": 0, "mail_age": None}
    )
    mail_total = int(mail_stats.get("total") or 0)
    mail_ok_cnt = int(mail_stats.get("ok_cnt") or 0)
    mail_stale_errors = int(mail_stats.get("stale_errors") or 0)
    mail_reauth = max(0, mail_total - mail_ok_cnt)
    all_mail_reauth = mail_total > 0 and mail_ok_cnt == 0
    mail_age = mail_stats.get("mail_age")
    if mail_total:
        ages.pop("mail", None)  # 调度器启动不能代替账号成功收信
        if mail_age is not None:
            ages["mail"] = float(mail_age)
    seen = dict(ages)
    run_status: dict[str, tuple[bool, str]] = {}
    for r in await conn.fetch("SELECT source, extract(epoch FROM now() - collected_at) AS age, ok, error FROM quota_runs"):
        key = f"quota_runs:{r['source']}"
        seen[key] = float(r["age"])
        run_status[key] = (bool(r["ok"]), str(r["error"] or "").strip())
    bridge_seen = await conn.fetchval(
        "SELECT (host <> '' AND last_seen_at > 'epoch'::timestamptz) FROM nijika_bridge_state WHERE id = 1"
    )
    on = dict(on) | {"mail": mail_total > 0, "hg": "quota_runs:hg" in seen, "bridge": bool(bridge_seen)}

    expected, stale, failed, waiting, jobs, unmarked = [], [], [], [], [], []
    for j in JOBS:
        active = not j.when or bool(on.get(j.when))
        age = seen.get(j.heartbeat if j.heartbeat else j.seen_in)
        run_ok, run_err = run_status.get(j.seen_in, (True, ""))
        if not active:
            state = "off"
        elif j.name == "mail" and all_mail_reauth:
            state = "stale"
        elif j.name == "mail" and mail_stale_errors:
            state = "failed"
            run_err = f"{mail_stale_errors} 个邮箱持续同步未完成"
        elif age is None:
            if j.name not in since:
                unmarked.append(j.name)
            state = "stale" if since.get(j.name, 0.0) > j.stale_after else "waiting"
        elif not run_ok:
            state = "failed"
        else:
            state = "stale" if age > j.stale_after else "ok"
        if state == "failed":
            failed.append(j.name)
        if active and j.deep:
            expected.append(j.name)
            if state in ("stale", "failed"):
                stale.append(j.name)
            elif state == "waiting":
                waiting.append(j.name)
        age_label = status.ago(timedelta(seconds=max(0.0, age))) if age is not None else ""
        err = run_err[:200] if state == "failed" else ""
        jobs.append({"name": j.name, "label": j.label, "trigger": j.trigger, "schedule": j.schedule, "state": state,
                     "age": None if age is None else round(age), "age_label": age_label, "stale_after": j.stale_after,
                     "deep": j.deep, "error": err})
    if unmarked:   # 第一次看到这个任务没有心跳：从现在起等它，等满阈值还没有才算停了
        try:
            await conn.executemany(
                "INSERT INTO settings(key, value, updated_by) VALUES ($1, '', 'jobs_registry') ON CONFLICT (key) DO NOTHING",
                [(SINCE_PREFIX + n,) for n in unmarked])
        except asyncpg.PostgresError:   # 记不上不影响这一次的判定；下一次再记
            log.warning("记不上「从这时起等它」：%s", unmarked, exc_info=True)
    shown = {k: round(v) for k, v in ages.items()}
    if "quota_runs:hg" in seen:
        shown["hg_quota"] = round(seen["quota_runs:hg"])
    return {
        "ok": not stale,
        "stale": stale,
        "failed": failed,
        "ages": shown,
        "expected": expected,
        "waiting": waiting,
        "jobs": jobs,
        "mail_reauth": mail_reauth,
    }


if __name__ == "__main__":
    print(render_table())
