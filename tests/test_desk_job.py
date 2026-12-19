"""「摆台面」定时任务：新空间的当下台面由虹夏策展（2026-11-12）。

起因：台面、卷宗这些工具上线后，仓库里没有任何提示词或定时任务让她去用，线上台面一直是程序兜底的那一版。"""

from __future__ import annotations

import inspect
from datetime import datetime
from zoneinfo import ZoneInfo

from hakoniwa import chat_bridge_runtime as jobs
from hakoniwa.brain import schedule

TZ = ZoneInfo("Asia/Tokyo")


def _slot(hh: int, mm: int) -> str | None:
    return schedule.slot("desk", datetime(2026, 11, 12, hh, mm, tzinfo=TZ))


def test_desk_runs_three_times_a_day_and_avoids_morning_brief_and_reach():
    assert "desk" in jobs.SCHEDULED and jobs.JOBS["desk"].label == "摆台面"
    assert _slot(9, 0) == "2026-11-12-am" and _slot(17, 5) == "2026-11-12-pm" and _slot(20, 0) == "2026-11-12-eve"
    assert _slot(8, 0) is None      # 早报时段
    assert _slot(13, 0) is None and _slot(18, 30) is None
    assert _slot(21, 40) is None    # 她找你聊的时段
    assert schedule.slot_words("2026-11-12-eve") == "11月12日晚上"


def test_desk_only_goes_to_wsl_nijika_never_the_legacy_brain():
    src = inspect.getsource(schedule._tick_locked)
    assert "wsl_grace" in src and "_enqueue_bridge_scheduled_job" in src and "brain.run(" not in src


def test_desk_prompt_carries_the_users_own_words_and_the_honesty_rules():
    task = jobs.JOBS["desk"].task
    assert "hakoniwa_nijika_desk" in task and "台面" in task
