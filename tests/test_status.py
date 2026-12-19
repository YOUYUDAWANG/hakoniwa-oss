"""给用户看的状态带采样时间和是否过期（docs/backend-standard.md 规范 1，hakoniwa/status.py）。

2026-11-15 审查：机器绿灯只表示上一次清单采集成功，不看那是多久以前；MacBook 合盖后四台的负载都停更，
页面还显示最后一个样本的数、不带时间。这里只测判断本身，不连库。"""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta

from hakoniwa import status

NOW = datetime(2026, 11, 15, 12, 0, tzinfo=UTC)


def test_stale_threshold_is_three_missed_sampling_rounds():
    """过期阈值跟着采样周期走：MacBook 每 5 分钟采一轮，漏三轮（15 分钟）算过期。"""
    assert status.MACHINE_SAMPLE_EVERY == timedelta(minutes=5)
    assert status.MACHINE_SAMPLE_STALE == timedelta(minutes=15)


def test_fresh_sample_lights_the_dot_and_carries_its_time():
    at = NOW - timedelta(minutes=14)
    st = status.machine_state(at, NOW)
    assert st["online"] is True and st["stale"] is False
    assert st["sampled_at"] == at.isoformat()
    assert st["status_label"] == "在线" and st["reading_note"] == "" and st["age_label"] == ""


def test_old_sample_does_not_light_the_dot_and_says_how_old():
    """只有旧样本：不亮绿灯，状态写是多久以前的读数。"""
    st = status.machine_state(NOW - timedelta(minutes=16), NOW)
    assert st["online"] is False and st["stale"] is True
    assert st["status_label"] == "16 分钟前的读数" and st["reading_note"] == "16 分钟前"
    st = status.machine_state(NOW - timedelta(hours=2, minutes=5), NOW)
    assert st["online"] is False and st["status_label"] == "2 小时前的读数" and st["age_label"] == "2 小时前"
    assert st["sampled_at"] == (NOW - timedelta(hours=2, minutes=5)).isoformat()


def test_no_sample_reads_as_unreadable_not_as_online_or_standby():
    st = status.machine_state(None, NOW)
    assert st == {"online": False, "stale": True, "sampled_at": None, "age_label": "", "status_label": "读不到", "reading_note": ""}
    # 曲线里没有点、但库里更早有过样本：说上次是什么时候
    st = status.machine_state(None, NOW, last_ever=NOW - timedelta(days=3))
    assert st["online"] is False and st["status_label"] == "读不到 · 上次是 3 天前"


def test_source_saying_the_machine_is_gone_overrides_a_recent_timestamp():
    """Beszel 说这台机器不是 up：时间戳再新也不算在线。"""
    st = status.machine_state(NOW - timedelta(seconds=30), NOW, stale_after=status.BESZEL_READING_STALE, source_alive=False)
    assert st["online"] is False and st["stale"] is True
    st = status.machine_state(NOW - timedelta(seconds=30), NOW, stale_after=status.BESZEL_READING_STALE)
    assert st["online"] is True
    st = status.machine_state(NOW - timedelta(seconds=200), NOW, stale_after=status.BESZEL_READING_STALE)
    assert st["online"] is False and st["status_label"] == "3 分钟前的读数"


def test_nijika_is_online_only_when_the_bridge_is():
    """虹夏书房：Windows 主机开着但桥不在线，写「电脑开着 · 她不在线」，不凑成在线。"""
    host_on = status.machine_state(NOW - timedelta(minutes=2), NOW)
    host_old = status.machine_state(NOW - timedelta(hours=3), NOW)
    host_none = status.machine_state(None, NOW)

    st = status.nijika_state(bridge_online=False, busy=False, host=host_on)
    assert st["online"] is False and st["status_label"] == "电脑开着 · 她不在线" and st["reading_note"] == "电脑开着 · 她不在线"
    st = status.nijika_state(bridge_online=False, busy=False, host=host_old)
    assert st["online"] is False and st["status_label"] == "她不在线 · 电脑读数是 3 小时前的" and st["reading_note"] == "她不在线 · 3 小时前"
    st = status.nijika_state(bridge_online=False, busy=False, host=host_none)
    assert st["online"] is False and st["status_label"] == "她不在线 · 电脑读不到"

    st = status.nijika_state(bridge_online=True, busy=False, host=host_on)
    assert st == {"online": True, "status_label": "在线", "reading_note": ""}
    st = status.nijika_state(bridge_online=True, busy=True, host=host_on)
    assert st["online"] is True and st["status_label"] == "思考中" and st["reading_note"] == "思考中"
    # 她在线、主机读数是旧的：灯照亮，读数前写明多久以前
    st = status.nijika_state(bridge_online=True, busy=False, host=host_old)
    assert st["online"] is True and st["reading_note"] == "3 小时前"


def test_day_label_names_the_day_instead_of_calling_everything_today():
    today = date(2026, 11, 15)
    assert status.day_label(today, today) == "今天"
    assert status.day_label(date(2026, 11, 14), today) == "昨天"
    assert status.day_label(date(2026, 11, 13), today) == "前天"
    assert status.day_label(date(2026, 11, 9), today) == "11月9日"
    assert status.day_label(date(2025, 12, 31), today) == "2025年12月31日"


def test_ago_words():
    assert status.ago(timedelta(seconds=20)) == "刚刚"
    assert status.ago(timedelta(minutes=59)) == "59 分钟前"
    assert status.ago(timedelta(hours=47)) == "47 小时前"
    assert status.ago(timedelta(days=3)) == "3 天前"
