"""给用户看的状态：一个出处，带采样时间和是否过期（docs/backend-standard.md 规范 1）。

2026-11-15 后端审查里「显示的和实际的不一样」那几条，根子是同一个：页面拿到一个数就当它是现在的。
- 机器在线灯只看「上一次清单采集成功没有」，不看那是多久以前；负载样本只有 MacBook 在采，合盖后四台都停更，
  页面照样显示最后一个样本的「CPU 12% · 内存 45%」，不带时间。
- 「助手书房」只要 Windows 主机开着就算在线，agent_host_15 里的桥挂了也一样；对话路由用的口径是桥 25 秒内有心跳。

这里的函数只做判断，不连库：调用方把「这个数是什么时候采的」交进来，拿回在线与否、是否过期和页面上要写的那几个字。
页面直接显示，不自己再算一遍；读不到就写读不到。
"""

from __future__ import annotations

from datetime import date, datetime, timedelta
from typing import Any

# 机器负载样本：MacBook 上的 launchd 每 5 分钟采一轮（deploy/mac/com.hakoniwa.metrics.plist 的 StartInterval=300）。
# 连着漏三轮算过期：少于三轮的空档可能只是某一轮 SSH 慢了。
MACHINE_SAMPLE_EVERY = timedelta(minutes=5)
MACHINE_SAMPLE_STALE = MACHINE_SAMPLE_EVERY * 3
# Beszel 每分钟一个读数；live.py 把超过 180 秒没更新的机器标成 stale，这里和它同一个数。
BESZEL_READING_STALE = timedelta(seconds=180)
# 「思考中」的标记（nijika_bridge_state.busy_run_id）在一轮对话超时后可能留着；读它的时限以
# nijika_bridge.get_busy_run_id 为准（15 分钟内有心跳），这里不另定一个数。


def ago(delta: timedelta) -> str:
    """「多久以前」的说法，全仓库一种：刚刚 / N 分钟前 / N 小时前 / N 天前。"""
    m = max(0, int(delta.total_seconds() // 60))
    return "刚刚" if m < 1 else f"{m} 分钟前" if m < 60 else f"{m // 60} 小时前" if m < 2880 else f"{m // 1440} 天前"


def day_label(d: date, today: date) -> str:
    """一个日期相对今天怎么说：今天 / 昨天 / 前天 / 11月12日。"""
    gap = (today - d).days
    if 0 <= gap <= 2:
        return ("今天", "昨天", "前天")[gap]
    return f"{d.month}月{d.day}日" if d.year == today.year else f"{d.year}年{d.month}月{d.day}日"


def machine_state(
    sampled_at: datetime | None,
    now: datetime,
    *,
    stale_after: timedelta = MACHINE_SAMPLE_STALE,
    source_alive: bool = True,
    last_ever: datetime | None = None,
) -> dict[str, Any]:
    """一台机器的读数现在作不作数。

    sampled_at：页面上那组数（CPU、内存）是什么时候采的；一个点都没有就是 None。
    source_alive：读数的来源自己说这台机器还连着没有（Beszel 的 status 不是 up 时传 False，再新的时间戳也不算数）。
    last_ever：近 24 小时曲线里没有点时，库里最后一次样本的时刻，用来说「上次是什么时候」。

    返回 online（亮不亮绿灯）、stale（读数过期或没有）、sampled_at、age_label（过期时写「2 小时前」，没过期是空）、
    status_label（整句状态）、reading_note（写在读数前面的那几个字，没过期是空）。
    绿灯只表示「有新鲜读数」：只有旧样本的不亮，一个样本都没有写读不到。
    """
    if sampled_at is None:
        if last_ever is not None:
            return {"online": False, "stale": True, "sampled_at": None, "age_label": "",
                    "status_label": f"读不到 · 上次是 {ago(now - last_ever)}", "reading_note": ""}
        return {"online": False, "stale": True, "sampled_at": None, "age_label": "", "status_label": "读不到", "reading_note": ""}
    age = now - sampled_at
    if source_alive and age <= stale_after:
        return {"online": True, "stale": False, "sampled_at": sampled_at.isoformat(), "age_label": "",
                "status_label": "在线", "reading_note": ""}
    words = ago(age)
    return {"online": False, "stale": True, "sampled_at": sampled_at.isoformat(), "age_label": words,
            "status_label": f"{words}的读数", "reading_note": words}


def nijika_state(*, bridge_online: bool, busy: bool, host: dict[str, Any]) -> dict[str, Any]:
    """「助手书房」这一格：她在不在线只看桥（和对话路由同一个口径），Windows 主机开没开是另一件事，分开说。

    host 是 machine_state 对 Windows 主机那组读数的判断。主机开着但桥不在线时照实写「电脑开着 · 她不在线」，
    不拿主机的读数凑成在线。busy 由调用方按 nijika_bridge.get_busy_run_id 的时限给。
    """
    if bridge_online:
        words = "思考中" if busy else "在线"
        # 她在线但主机读数是旧的：灯照亮（在线看的是桥），读数前面写明是多久以前的
        note = " · ".join(x for x in ("思考中" if busy else "", host["reading_note"]) if x)
        return {"online": True, "status_label": words, "reading_note": note}
    if host["online"]:
        words = "电脑开着 · 她不在线"
        return {"online": False, "status_label": words, "reading_note": words}
    if host["sampled_at"]:
        return {"online": False, "status_label": f"她不在线 · 电脑读数是 {host['age_label']}的",
                "reading_note": f"她不在线 · {host['age_label']}"}
    return {"online": False, "status_label": "她不在线 · 电脑读不到", "reading_note": ""}
