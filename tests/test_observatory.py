"""全景视界 · 身心节律：只用采集器真实上报的字段，不编数字，不把封存的密文当成应用名。

2026-11-12 线上：采集器上报 {active_seconds, afk_seconds, apps: []}，旧代码不认 active_seconds，
apps 为空时拿事件标题（密文 enc:v1:…）当应用名、时长写死 15 分钟，页面上每个小时都是「enc:v1:… 15分钟」，
还没到的小时也画了柱子；睡眠 2.4 小时旁边写「节律平稳」。"""

from __future__ import annotations

import asyncio
import json
import os
import time

from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import httpx
import pytest

from hakoniwa import fx, observatory, presence
from hakoniwa.observatory import spectrum_from_windows


def test_spectrum_uses_active_seconds_and_never_invents_minutes():
    windows = [
        (9, {"host": "mac", "active_seconds": 1800, "afk_seconds": 1800, "apps": []}),
        (10, {"host": "mac", "active_seconds": 0, "afk_seconds": 3600, "apps": []}),
        (11, {"host": "mac", "apps": []}),                      # 什么时长都没有：就是 0，不是 15
        (20, {"host": "mac", "active_seconds": 600, "apps": []}),  # 现在才 16 点：20 点的窗口不该出现
    ]
    spectrum, deep, totals = spectrum_from_windows(windows, now_hour=16)
    by_hour = {x["hour"]: x for x in spectrum}
    assert len(spectrum) == 24
    assert by_hour[9]["minutes"] == 30.0 and by_hour[9]["label"] == "屏幕活跃 30 分钟" and by_hour[9]["kind"] == "general"
    assert by_hour[10]["minutes"] == 0.0 and by_hour[10]["label"] == "没有屏幕活动"
    assert by_hour[11]["minutes"] == 0.0
    assert by_hour[20]["future"] is True and by_hour[20]["minutes"] == 0.0 and by_hour[20]["label"] == "还没到"
    assert all(not x["future"] for x in spectrum if x["hour"] <= 16)
    assert deep == 0.0 and totals == {}
    assert all("enc:" not in x["label"] and "enc:" not in x["top_app"] for x in spectrum)


def test_spectrum_reads_app_breakdown_when_collector_sends_it():
    windows = [(14, {"active_seconds": 3000, "apps": [{"app": "Cursor", "active_seconds": 2400}, {"app": "Safari", "active_seconds": 600}]})]
    spectrum, deep, totals = spectrum_from_windows(windows, now_hour=15)
    h14 = spectrum[14]
    assert h14["minutes"] == 50.0 and h14["top_app"] == "Cursor" and h14["kind"] == "deep_code"
    assert h14["label"] == "Cursor 等 50 分钟"
    # 深度只算写代码这类应用实际用的分钟：Safari 那 10 分钟不算（2026-11-15 前整小时按用得最多的应用归类，算 50）
    assert deep == 40.0 and totals == {"Cursor": 40.0, "Safari": 10.0}


def test_spectrum_hides_sealed_app_names_in_all_collector_shapes():
    windows = [
        (9, {"active_seconds": 600, "apps": [{"app": "enc:v1:opaque", "minutes": 10}]}),
        (10, {"apps": {"enc:v1:opaque": 12}}),
        (11, {"app": "enc:v1:opaque", "minutes": 5}),
    ]
    spectrum, _, totals = spectrum_from_windows(windows, now_hour=12)
    assert "enc:v1:" not in str(spectrum)
    assert totals == {}
    assert spectrum[9]["label"] == "屏幕活跃 10 分钟"


@pytest.mark.asyncio
async def test_rhythm_builder_opens_payload_and_hides_sealed_app(monkeypatch):
    async def health_digest(_conn, _date):
        return {"sleep": {}, "latest": []}

    class Conn:
        async def fetch(self, *_args):
            return [{"payload": "sealed-payload", "occurred_at": datetime(2026, 11, 12, 5, tzinfo=UTC)}]

        async def fetchval(self, *_args):
            return None   # 手机的屏幕使用从没同步到

        async def fetchrow(self, *_args):
            return None   # 手机上的 App 名字也没读到过

    class Sealer:
        def open(self, value):
            assert value == "sealed-payload"
            return '{"active_seconds": 600, "apps": [{"app": "enc:v1:opaque", "minutes": 10}]}'

    monkeypatch.setattr(observatory.domains, "health_digest", health_digest)
    now = datetime(2026, 11, 12, 7, 30, tzinfo=UTC)
    out = await observatory._build_rhythm_telemetry(Conn(), Sealer(), now.date(), now)
    assert out["hourly_spectrum"][14]["label"] == "屏幕活跃 10 分钟"
    assert "enc:v1:" not in str(out)


@pytest.mark.asyncio(loop_scope="session")
async def test_rhythm_telemetry_is_honest_end_to_end(pool, clean, settings):
    """真库：封存的标题不外露；睡得少照实标 low；没有任何数据时不给分数。"""
    from hakoniwa.seal import Sealer

    sealer = Sealer(settings.seal_key.get_secret_value())
    now = datetime(2026, 11, 12, 7, 30, tzinfo=UTC)   # 东京 16:30
    async with pool.acquire() as conn:
        empty = await observatory._build_rhythm_telemetry(conn, sealer, now.astimezone(observatory.JST).date(), now)
        assert empty["score_pct"] is None
        assert all(x["minutes"] == 0 for x in empty["hourly_spectrum"])
        base = {"source": "mac-collector", "kind": "activitywatch", "title": sealer.seal("ActivityWatch 14:00-15:00 汇总"),
                "payload": sealer.seal('{"host":"mac","active_seconds":2700,"afk_seconds":900,"apps":[]}'),
                "occurred_at": datetime(2026, 11, 12, 5, 0, tzinfo=UTC)}
        # events 表其余必填的文本列（去重键、哈希、来源方等）填占位值，表结构变了这条测试也不用跟着改
        required = await conn.fetch(
            """SELECT column_name FROM information_schema.columns
               WHERE table_name='events' AND is_nullable='NO' AND column_default IS NULL AND data_type IN ('text', 'character varying')""")
        for r in required:
            base.setdefault(r["column_name"], "t-aw-1")
        names = list(base)
        await conn.execute(
            f"INSERT INTO events({', '.join(names)}) VALUES ({', '.join(f'${i + 1}' for i in range(len(names)))})",
            *[base[k] for k in names],
        )
        out = await observatory._build_rhythm_telemetry(conn, sealer, now.astimezone(observatory.JST).date(), now)
    h14 = out["hourly_spectrum"][14]
    assert h14["minutes"] == 45.0 and h14["label"] == "屏幕活跃 45 分钟"
    assert "enc:" not in str(out)
    assert out["rings"]["focus"]["name"] == "屏幕活跃"
    assert all(x["future"] for x in out["hourly_spectrum"] if x["hour"] > 16)


def test_phone_usage_takes_the_latest_total_per_hour_and_only_today():
    """手机每小时的使用：同一小时后到的那条（合计更大）算数；昨天的不算；没有记录是 None 不是 0。"""
    from hakoniwa import screen_time

    jst = observatory.JST
    day_start = datetime(2026, 11, 12, 0, 0, tzinfo=jst)
    day_end = day_start + timedelta(days=1)

    def phone_usage(wins, lo, hi):   # 手机怎么算在 screen_time（后端规范 4）；这里只读同步那一路
        st = screen_time.ScreenTime(start=lo, end=hi)
        _, st.phone = screen_time.combine([], [(w, lo) for w in wins], [], start=lo, end=hi, tz=jst, synced_until=None)
        return st.phone_day(lo, hi)

    assert phone_usage([], day_start, day_end) is None

    def win(hour, sec, apps, day=12, device="a1"):
        return {"host": "iphone", "device": device, "window_start": datetime(2026, 11, day, hour, 0, tzinfo=jst).isoformat(),
                "active_seconds": sec, "apps": apps}

    wins = [
        win(3, 600, [{"app": "微信", "seconds": 600}]),
        win(14, 900, [{"app": "微信", "seconds": 900}]),
        win(14, 1500, [{"app": "微信", "seconds": 900}, {"app": "YouTube", "seconds": 600}]),   # 同一小时后到的记录补上来了
        win(23, 1800, [{"app": "YouTube", "seconds": 1800}], day=11),                              # 昨天的
    ]
    wins.append(win(9, 20, [{"app": "fanear", "bundle": "dev.fandao.fanear", "seconds": 20}]))        # 不到一分钟的零碎
    wins.append(win(10, 300, [{"app": "fanear", "bundle": "dev.fandao.fanear", "seconds": 300}]))      # 采集器没认出名字，按包名再对一次
    out = phone_usage(wins, day_start, day_end)
    assert [h["hour"] for h in out["hours"]] == [3, 10, 14] and out["hours"][1]["top_app"] == "饭耳"
    assert {"app": "饭耳", "minutes": 5.3} in out["top_apps"] and all(a["minutes"] >= 1 for a in out["top_apps"])
    out = phone_usage(wins[:4], day_start, day_end)
    yesterday = phone_usage(wins, day_start - timedelta(days=1), day_start)
    assert yesterday["minutes"] == 30 and [h["hour"] for h in yesterday["hours"]] == [23]
    assert out["minutes"] == 35 and out["before_dawn"] == [3] and out["devices"] == ["iphone"]
    assert out["hours"] == [{"hour": 3, "minutes": 10.0, "top_app": "微信"}, {"hour": 14, "minutes": 25.0, "top_app": "微信"}]
    assert out["top_apps"] == [{"app": "微信", "minutes": 25.0}, {"app": "YouTube", "minutes": 10.0}]


@pytest.mark.asyncio(loop_scope="session")
async def test_hour_comes_from_window_start_not_from_event_time(pool, clean, settings):
    """回归：采集器把事件时间记成窗口的结束，14–15 点那一格原来被画在 15 点，昨天 23–24 点那一格被算进今天 0 点。"""
    from hakoniwa.seal import Sealer

    sealer = Sealer(settings.seal_key.get_secret_value())
    jst = observatory.JST
    now = datetime(2026, 11, 12, 7, 30, tzinfo=UTC)   # 东京 16:30

    async def put(conn, kind, tag, start_local, payload):
        payload = dict(payload, window_start=start_local.isoformat(), window_end=(start_local + timedelta(hours=1)).isoformat())
        base = {"source": "mac-collector", "kind": kind, "title": sealer.seal("小时摘要"), "payload": sealer.seal(json.dumps(payload, ensure_ascii=False)),
                "occurred_at": start_local + timedelta(hours=1)}
        for r in await conn.fetch(
                """SELECT column_name FROM information_schema.columns
                   WHERE table_name='events' AND is_nullable='NO' AND column_default IS NULL AND data_type IN ('text', 'character varying')"""):
            base.setdefault(r["column_name"], tag)
        names = list(base)
        await conn.execute(f"INSERT INTO events({', '.join(names)}) VALUES ({', '.join(f'${i + 1}' for i in range(len(names)))})", *[base[k] for k in names])

    async with pool.acquire() as conn:
        await put(conn, "activitywatch", "t-w-14", datetime(2026, 11, 12, 14, 0, tzinfo=jst), {"active_seconds": 1800, "apps": []})
        await put(conn, "activitywatch", "t-w-23", datetime(2026, 11, 11, 23, 0, tzinfo=jst), {"active_seconds": 3000, "apps": []})
        before = await observatory._build_rhythm_telemetry(conn, sealer, now.astimezone(jst).date(), now)
        assert before["phone"] is None                                  # 手机的记录从没同步到：整栏没有，不是 0
        await put(conn, "screentime", "t-p-22", datetime(2026, 11, 11, 22, 0, tzinfo=jst),
                  {"host": "iphone", "device": "a1", "active_seconds": 2400, "apps": [{"app": "YouTube", "bundle": "com.google.ios.youtube", "seconds": 2400}]})
        await put(conn, "screentime", "t-p-05", datetime(2026, 11, 12, 5, 0, tzinfo=jst),
                  {"host": "iphone", "device": "a1", "active_seconds": 1200, "apps": [{"app": "微信", "bundle": "com.tencent.xin", "seconds": 1200}]})
        out = await observatory._build_rhythm_telemetry(conn, sealer, now.astimezone(jst).date(), now)
    spec = {x["hour"]: x["minutes"] for x in out["hourly_spectrum"]}
    assert spec[14] == 30.0 and spec[15] == 0 and spec[0] == 0
    phone = out["phone"]
    assert phone["today"]["hours"] == [{"hour": 5, "minutes": 20.0, "top_app": "微信"}] and phone["today"]["minutes"] == 20
    assert phone["yesterday"]["hours"] == [{"hour": 22, "minutes": 40.0, "top_app": "YouTube"}]
    assert phone["synced_until"] == "2026-11-12T06:00:00+09:00"         # 同步到几点：最新一个小时摘要的结束
    assert phone["live"] is None                                        # 手机没有实时报过

    # 手机自己实时报的那一路：接在电脑那份同步到的时刻（06:00）后面；之前的小时不用它，免得算两遍
    async def switch(conn, tag, app, event, at_local):
        base = {"source": "iphone", "kind": "app_switch", "title": sealer.seal("App 切换"), "occurred_at": at_local,
                "payload": sealer.seal(json.dumps({"app": app, "event": event, "at": at_local.isoformat()}, ensure_ascii=False))}
        for r in await conn.fetch(
                """SELECT column_name FROM information_schema.columns
                   WHERE table_name='events' AND is_nullable='NO' AND column_default IS NULL AND data_type IN ('text', 'character varying')"""):
            base.setdefault(r["column_name"], tag)
        names = list(base)
        await conn.execute(f"INSERT INTO events({', '.join(names)}) VALUES ({', '.join(f'${i + 1}' for i in range(len(names)))})", *[base[k] for k in names])

    async with pool.acquire() as conn:
        await switch(conn, "t-s-1", "微信", "opened", datetime(2026, 11, 12, 5, 30, tzinfo=jst))            # 电脑那份已经有 5 点了：这段不算
        await switch(conn, "t-s-2", "微信", "closed", datetime(2026, 11, 12, 5, 50, tzinfo=jst))
        await switch(conn, "t-s-3", "com.tencent.xin", "opened", datetime(2026, 11, 12, 10, 10, tzinfo=jst))   # 传进来的是包名
        await switch(conn, "t-s-4", "com.tencent.xin", "closed", datetime(2026, 11, 12, 10, 40, tzinfo=jst))
        await switch(conn, "t-s-5", "哔哩哔哩", "opened", datetime(2026, 11, 12, 16, 0, tzinfo=jst))          # 现在（16:30）还开着
        base = {"source": "mac-collector", "kind": "phone_apps", "title": sealer.seal("手机上的 App 名字"), "occurred_at": now,
                "payload": sealer.seal(json.dumps({"apps": {"com.tencent.xin": "微信"}}, ensure_ascii=False))}
        for r in await conn.fetch(
                """SELECT column_name FROM information_schema.columns
                   WHERE table_name='events' AND is_nullable='NO' AND column_default IS NULL AND data_type IN ('text', 'character varying')"""):
            base.setdefault(r["column_name"], "t-names")
        names = list(base)
        await conn.execute(f"INSERT INTO events({', '.join(names)}) VALUES ({', '.join(f'${i + 1}' for i in range(len(names)))})", *[base[k] for k in names])
        out = await observatory._build_rhythm_telemetry(conn, sealer, now.astimezone(jst).date(), now)
    phone = out["phone"]
    assert phone["today"]["hours"] == [{"hour": 5, "minutes": 20.0, "top_app": "微信"},
                                       {"hour": 10, "minutes": 30.0, "top_app": "微信", "live": True},
                                       {"hour": 16, "minutes": 30.0, "top_app": "哔哩哔哩", "live": True}]
    assert phone["today"]["minutes"] == 80
    assert phone["live"]["since"] == "2026-11-12T06:00:00+09:00" and phone["live"]["now"] == {"app": "哔哩哔哩", "since": "2026-11-12T16:00:00+09:00"}


@pytest.mark.asyncio(loop_scope="session")
async def test_presence_line_for_nijika_uses_names_the_user_sees(pool, clean):
    """虹夏拿到的「用户在看哪」：听歌页要认得；只用界面上的名字，不带 sunlit、overview 这类代号。"""
    from hakoniwa import music_control
    async with pool.acquire() as conn:
        # 在不在放以播放器心跳为准：播放器正报着这首歌
        await music_control.heartbeat(conn, "0a0a0a0a-0000-4000-8000-00000000aaaa", "owner:test",
                                      {"revision": 1, "status": "playing", "song": {"id": "1", "title": "フラッシュバッカー", "artist": "結束バンド"}}, False)
        snap = await presence.update_presence(conn, {"posture": "music", "cartridge": "midnight",
                                                     "song": {"id": "1", "title": "フラッシュバッカー", "artist": "結束バンド"}})
        assert snap["posture"] == "music" and snap["posture_label"] == "听歌"
        line, _ = await presence.build_chat_presence_block(conn)
        assert "「听歌」" in line and "フラッシュバッカー" in line
        # 界面只留一套主题以后，布景不再说给她听
        for jargon in ("sunlit", "midnight", "overview", "活态书桌", "观测透镜", "视觉氛围", "雨夜暗房", "布景", "#"):
            assert jargon not in line, (jargon, line)
        await presence.update_presence(conn, {"posture": "observatory", "lens": "rhythm"})
        line2, _ = await presence.build_chat_presence_block(conn)
        assert "全景视界" in line2 and "身心节律" in line2 and "rhythm" not in line2
        # 2026-11-13 顶部导航拆开后，页面直接报五块的名字：虹夏听到的就是用户在图标上看到的名字
        for posture, label in (("economy", "经济"), ("mercari", "经济"), ("ledger", "经济"), ("rhythm", "身心节律"),
                               ("projects", "项目"), ("fleet", "机器")):
            snap = await presence.update_presence(conn, {"posture": posture, "finance_track": "personal"})
            assert snap["posture"] == posture and snap["posture_label"] == label
            line3, _ = await presence.build_chat_presence_block(conn)
            assert f"用户正在看「{label}」" in line3 and "全景视界" not in line3
            if posture in ("economy", "mercari", "ledger"):
                assert "经济 · 个人生活" in line3
            else:
                assert posture not in line3
        # 2026-11-16 顶栏新页：看图 / 放映厅 / 画桌 要原样进脉搏，不能掉成台面；画桌标签跟顶栏一致
        for posture, label in (("gallery", "看图"), ("cinema", "放映厅"), ("atelier", "画桌"), ("review", "复盘"), ("mail", "邮箱")):
            snap = await presence.update_presence(conn, {"posture": posture})
            assert snap["posture"] == posture and snap["posture_label"] == label
            line_new, _ = await presence.build_chat_presence_block(conn)
            assert f"用户正在看「{label}」" in line_new
            assert "「台面」" not in line_new and "工坊" not in line_new
        # 未登记的姿态不能冒充成功（仍回落到 desk）
        bad = await presence.update_presence(conn, {"posture": "not-a-real-page"})
        assert bad["posture"] == "desk"
        snap_co = await presence.update_presence(conn, {"posture": "economy", "finance_track": "company"})
        assert snap_co["finance_track"] == "company"
        line_co, _ = await presence.build_chat_presence_block(conn)
        assert "经济 · 公司财务" in line_co


@pytest.mark.asyncio(loop_scope="session")
async def test_presence_expires_and_listening_follows_the_player_heartbeat(pool, clean):
    """回归（2026-11-15 后端审查）：注释写「仅 30 分钟内活跃才返回」，条件却是三个「不」用 and 连着，
    页面只要报过一次歌名，虹夏的上下文里就一直是「用户正在看…；正在听：《…》」，关了播放器、过了一夜也一样。
    另一条路（music_talk）按播放器 30 秒心跳判断在不在放，两套口径同时进她的上下文。
    现在：正在看 30 分钟过期；正在听只认播放器心跳。"""
    from hakoniwa import music_control
    song = {"id": "s1", "title": "星座になれたら", "artist": "結束バンド"}
    async with pool.acquire() as conn:
        # 页面报过歌名，但播放器没在报告：不算正在听（原来只要存过歌名就一直说在听）
        snap = await presence.update_presence(conn, {"posture": "music", "song": song, "focus_card": {"kind": "song", "id": "s1", "title": "星座になれたら"}})
        assert snap["song"]["title"] == "" and snap["stale"] is False
        line, got = await presence.build_chat_presence_block(conn)
        assert "用户正在看「听歌」" in line and "眼前这张卡：「星座になれたら」" in line and "正在听" not in line
        assert got["focus_card"]["id"] == "s1"

        # 播放器在放：正在听跟着心跳走
        await music_control.heartbeat(conn, "0b0b0b0b-0000-4000-8000-00000000bbbb", "owner:test", {"revision": 1, "status": "playing", "song": song}, False)
        line, got = await presence.build_chat_presence_block(conn)
        assert "正在听：《星座になれたら》 - 結束バンド" in line and got["song"]["title"] == "星座になれたら"

        # 页面 31 分钟没有新的上报：不再说正在看、眼前这张卡；播放器还在放，只剩正在听
        await conn.execute("UPDATE space_presence SET updated_at = now() - interval '31 minutes' WHERE id = 1")
        line, got = await presence.build_chat_presence_block(conn)
        assert line == "用户正在听：《星座になれたら》 - 結束バンド。", line
        assert got["stale"] is True and got["focus_card"] == {"kind": "", "id": "", "title": ""}

        # 暂停了：不算正在听
        await music_control.heartbeat(conn, "0b0b0b0b-0000-4000-8000-00000000bbbb", "owner:test", {"revision": 2, "status": "paused", "song": song}, False)
        line, got = await presence.build_chat_presence_block(conn)
        assert line == "" and got["stale"] is True and got["song"]["title"] == "" and got["focus_card"]["title"] == ""

        # 又放起来，然后播放器不再报告（关了页面）：40 秒后就不算在放，歌名存着也没用
        await music_control.heartbeat(conn, "0b0b0b0b-0000-4000-8000-00000000bbbb", "owner:test", {"revision": 3, "status": "playing", "song": song}, False)
        assert "正在听" in (await presence.build_chat_presence_block(conn))[0]
        await conn.execute("UPDATE music_sessions SET updated_at = now() - interval '40 seconds'")
        assert (await presence.build_chat_presence_block(conn))[0] == ""
        api_view = await presence.get_presence(conn)
        assert api_view["stale"] is True and api_view["song"]["title"] == "" and api_view["updated_at"]

        # 重新打开页面：又是正在看
        await presence.update_presence(conn, {"posture": "desk"})
        line, got = await presence.build_chat_presence_block(conn)
        assert line == "用户正在看「台面」。" and got["stale"] is False


def test_machine_metrics_parsers_extract_real_linux_macos_and_windows_5070ti_vitals():
    from hakoniwa import machine_metrics

    lin = machine_metrics.parse_linux_metrics(
        "stat1=1000 800\nstat2=1200 970\nmem_total_kb=23488102\nmem_avail_kb=14092861\nload_1m=0.28\ndisk_total=100000\ndisk_used=42000\n@@end\n"
    )
    assert lin["cpu_pct"] == 15.0
    assert lin["mem_pct"] == 40.0
    assert lin["disk_pct"] == 42.0
    assert lin["load_1m"] == 0.28

    mac = machine_metrics.parse_macos_metrics(
        "cpu_line=CPU usage: 11.25% user, 6.75% sys, 82.00% idle\nmem_bytes=34359738368\nload_1m=2.15\npage_size=16384\npages_active=600000\npages_wired=300000\npages_comp=148576\npages_purge=0\ndisk_total=1000\ndisk_used=550\n@@end\n"
    )
    assert mac["cpu_pct"] == 18.0
    assert mac["mem_total_gb"] == 32.0 and mac["mem_pct"] == 50.0
    assert mac["disk_pct"] == 55.0

    win = machine_metrics.parse_windows_metrics(
        '{"cpu_pct":9.4,"mem_total_gb":31.1,"mem_used_gb":17.1,"mem_pct":55.0,"disk_pct":61.2,"gpu_pct":4.0,"vram_used_gb":11.35,"vram_total_gb":15.92,"vram_pct":71.3,"gpu_temp_c":31.0}'
    )
    assert win["cpu_pct"] == 9.4 and win["vram_pct"] == 71.3 and win["gpu_temp_c"] == 31.0


@pytest.mark.asyncio
async def test_project_cards_summarize_nenrin_without_showing_original_records(monkeypatch):
    from unittest.mock import AsyncMock
    from hakoniwa import project_pulse, t3_dispatch

    now = datetime(2026, 11, 28, 8, tzinfo=UTC)
    conn = AsyncMock()
    conn.fetch.side_effect = [
        [{"project": "箱庭", "stage_summary": "正在核对日常操作", "status": "active", "updated_at": now}],
        [], [], [], [],
    ]
    monkeypatch.setattr(t3_dispatch, "awaiting_by_project", AsyncMock(return_value={}))
    original = "年轮原始记录：一手证据和内部路径"
    monkeypatch.setattr(project_pulse, "fetch", AsyncMock(return_value={"projects": [
        {"project": "箱庭", "open_failures": [{"text": original}]},
        {"project": "年轮", "open_next": [{"text": original}]},
    ]}))

    rows = await observatory._build_projects_momentum(conn, None, now.date())
    by_name = {row["name"]: row for row in rows}
    assert by_name["箱庭"]["milestone"] == "正在核对日常操作"
    assert by_name["箱庭"]["open_failures_count"] == 1
    assert by_name["年轮"]["open_next_count"] == 1
    assert by_name["年轮"]["milestone"] == ""
    assert all(original not in row["milestone"] for row in rows)
    assert by_name["箱庭"]["failures_preview"] == [original]


@pytest.mark.asyncio(loop_scope="session")
async def test_projects_momentum_merges_aliases_excludes_stale_goals_and_links_deliverables(pool, clean, settings):
    """主线与项目脉络：剔除弃置旧 goals，合并『人生/箱庭/hakoniwa』别名，不编假进度与假活跃条，点开可取真实工坊改动。"""
    from hakoniwa import cellar, t3_dispatch
    from hakoniwa.seal import Sealer

    sealer = Sealer(settings.seal_key.get_secret_value())
    now = datetime(2026, 11, 12, 8, 0, tzinfo=UTC)
    today_d = now.astimezone(observatory.JST).date()

    async with pool.acquire() as conn:
        await conn.execute(
            "INSERT INTO goals (title, area, status, progress, why, created_by) VALUES ('日语口语冲刺', '语言', '进行中', 35, $1, 'owner')",
            sealer.seal("旧目标"),
        )
        await conn.execute(
            """INSERT INTO project_digests (project, status, stage_summary, updated_at)
               VALUES ('人生', 'active', '旧名阶段摘要', $1),
                      ('箱庭', 'active', '新空间无边界界面与全景视界联调', $2),
                      ('年轮', 'active', '长期共同记忆服务稳定运行', $2)""",
            now - timedelta(days=2),
            now,
        )
        await conn.execute(
            """INSERT INTO project_repos (project, repo_path, updated_at)
               VALUES ('hakoniwa', '/srv/test/hakoniwa', $1),
                      ('mercari', '/srv/test/mercari', $1)""",
            now,
        )
        deliv = await t3_dispatch.handle_dev_report_payload(
            conn,
            {
                "kind": "dev_deliverable",
                "event_id": "evt-obs-proj-1",
                "project": "hakoniwa",
                "title": "主线与算力彻底去假数",
                "summary": "消除假百分比与假折线",
                "branch": "wt/obs-proj-1",
                "head_sha": "1" * 40,
                "base_sha": "2" * 40,
                "coder_hand": "agy",
                "touches_ui": True,
                "test_passed": 18,
                "test_failed": 0,
                "test_skipped": 0,
                "files_changed": ["hakoniwa/observatory.py"],
            },
            sealer=sealer,
            loop_client=None,
        )
        await conn.execute(
            "UPDATE dev_deliverables SET created_at = $1, updated_at = $1 WHERE id = $2",
            now,
            deliv["id"],
        )

        rows = await observatory._build_projects_momentum(conn, sealer, today_d)
        names = [r["name"] for r in rows]
        assert "日语口语冲刺" not in names
        assert names.count("箱庭") == 1 and "人生" not in names and "hakoniwa" not in names
        assert "Mercari补货与经营系统" in names and "年轮" in names

        by_name = {r["name"]: r for r in rows}
        hk = by_name["箱庭"]
        assert hk["progress_pct"] is None
        assert hk["awaiting_count"] == 1 and hk["deliverables_7d"] == 1
        assert hk["status_label"] == "1 份等你点头"
        assert hk["series"][-1] == 1 and sum(hk["series"]) == 1

        nr = by_name["年轮"]
        assert nr["progress_pct"] is None
        assert nr["series"] == [0, 0, 0, 0, 0, 0, 0]   # 没有交付就是全 0，绝不因为 updated_at 塞一个假 1

        sheet = await cellar.get_cellar_sheet(conn, sealer, kind="project", ident="箱庭")
        assert sheet is not None and sheet["title"] == "箱庭"
        assert len(sheet["deliverables"]) == 1
        assert sheet["deliverables"][0]["deliverable_id"] == deliv["id"]


@pytest.mark.asyncio(loop_scope="session")
async def test_fleet_telemetry_attaches_real_machine_series_and_honest_quotas(pool, clean, settings):
    """算力舰队与额度水位：空库不编编码手假条；额度条只有 HG 管理台显示的条目；机器序列直连波动图与底册；Beszel 额外机器并入舰队。"""
    from hakoniwa import cellar, machine_metrics
    from hakoniwa.seal import Sealer

    sealer = Sealer(settings.seal_key.get_secret_value())
    now = datetime(2026, 11, 12, 9, 0, tzinfo=UTC)
    today_d = now.astimezone(observatory.JST).date()

    async with pool.acquire() as conn:
        empty_fleet = await observatory._build_fleet_telemetry(conn, today_d, now)
        assert empty_fleet["hands"] == []
        assert all(n["latency_ms"] is None for n in empty_fleet["nodes"])

        res = await machine_metrics.ingest_samples(
            conn,
            [
                {
                    "node_id": "home",
                    "sampled_at": (now - timedelta(minutes=10)).isoformat(),
                    "ok": True,
                    "cpu_pct": 11.5,
                    "mem_pct": 54.0,
                    "mem_used_gb": 16.8,
                    "mem_total_gb": 31.1,
                    "gpu_pct": 3.0,
                    "vram_pct": 71.2,
                    "vram_used_gb": 11.34,
                    "vram_total_gb": 15.92,
                    "gpu_temp_c": 31.0,
                },
                {
                    "node_id": "home",
                    "sampled_at": (now - timedelta(minutes=5)).isoformat(),
                    "ok": True,
                    "cpu_pct": 16.2,
                    "mem_pct": 55.4,
                    "mem_used_gb": 17.2,
                    "mem_total_gb": 31.1,
                    "gpu_pct": 8.0,
                    "vram_pct": 71.3,
                    "vram_used_gb": 11.35,
                    "vram_total_gb": 15.92,
                    "gpu_temp_c": 32.0,
                },
                {
                    "node_id": "oci",
                    "sampled_at": (now - timedelta(minutes=2)).isoformat(),
                    "ok": True,
                    "cpu_pct": 6.4,
                    "mem_pct": 38.5,
                    "mem_used_gb": 8.6,
                    "mem_total_gb": 22.4,
                    "load_1m": 0.22,
                },
            ],
        )
        assert res["inserted"] == 3

        await conn.execute(
            """INSERT INTO inventory (source, kind, key, name, detail, last_seen)
               VALUES ('home', 'machine', 'host', 'DESKTOP-TSVFQQ9', $1::jsonb, $2),
                      ('home', 'service', 'svc:hermes', 'hermes-agent', '{}'::jsonb, $2)""",
            {"hostname": "DESKTOP-TSVFQQ9", "chip": "AMD Ryzen 7 7700X", "cpus": 16, "mem_gb": 31.1, "gpus": ["NVIDIA GeForce RTX 5070 Ti"]},
            now,
        )
        await conn.execute(
            "INSERT INTO inventory_runs (source, collected_at, ok) VALUES ('home', $1, true)",
            now,
        )
        await conn.execute(
            """INSERT INTO quotas (service, name, unit, remaining, total, reset_kind, checked_at, created_by, source, auto_key, sort_order)
               VALUES ('Colab', '计算单元 (账号A)', 'CU', 84.2, NULL, '不重置', $1, 'collector', 'auto:colab', 'colab:a', NULL),
                      ('Antigravity', 'ni…@example.com · 模型额度', '%', 2.2, 100.0, '不重置', $1, 'collector', 'auto:hg', 'hg:antigravity:a1:model', 0)""",
            now,
        )
        await conn.execute("INSERT INTO quota_runs (source, collected_at, ok, items, via) VALUES ('hg', $1, true, 1, 'Mac mini 每 5 分钟推送')", now)

        fleet = await observatory._build_fleet_telemetry(conn, today_d, now)
        nodes_by_id = {n["id"]: n for n in fleet["nodes"]}
        assert len(nodes_by_id["wsl-nijika"]["samples"]) == 2
        assert nodes_by_id["wsl-nijika"]["latest"]["vram_pct"] == 71.3
        assert "RTX 5070 Ti" in nodes_by_id["wsl-nijika"]["spec_summary"]
        assert len(nodes_by_id["oci"]["samples"]) == 1

        class _FakeLive:
            async def snapshot(self, force: bool = False):
                del force
                return {
                    "systems": [
                        {
                            "name": "tx",
                            "status": "up",
                            "age_s": 20,
                            "cpu": 1.2,
                            "mem_pct": 40.0,
                            "mem_used": 1.5,
                            "mem_total": 4.0,
                            "cpu_model": "Intel Xeon",
                            "cores": 4,
                            "os": "Ubuntu 26.04",
                            "day": [
                                ["2026-11-12 08:00:00.000Z", 0.8, 38.0, 0, 0],
                                ["2026-11-12 08:10:00.000Z", 1.1, 39.5, 0, 0],
                            ],
                        },
                        {
                            "name": "S10",
                            "status": "down",
                            "age_s": 7200,
                            "cpu": 1.5,
                            "mem_pct": 48.0,
                            "cpu_model": "Snapdragon",
                            "cores": 8,
                            "day": [],
                        },
                        {
                            "name": "OCI Tokyo A1",
                            "status": "up",
                            "age_s": 30,
                            "cpu": 7.0,
                            "mem_pct": 40.0,
                            "day": [["2026-11-12 08:50:00.000Z", 7.0, 40.0, 0, 0]],
                        },
                    ],
                }

        fleet_live = await observatory._build_fleet_telemetry(conn, today_d, now, live_reader=_FakeLive())
        by_live = {n["id"]: n for n in fleet_live["nodes"]}
        assert {"wsl-nijika", "oci", "macbook", "macmini", "tx", "s10"} <= set(by_live)
        assert by_live["tx"]["online"] is True and len(by_live["tx"]["samples"]) >= 2
        # Beszel 说掉线的机器：不亮灯，状态写最后那个读数是多久以前的（原来写「监控离线」，不带时间）
        assert by_live["s10"]["online"] is False and by_live["s10"]["status_label"] == "2 小时前的读数"
        assert by_live["s10"]["stale"] is True and by_live["s10"]["reading_note"] == "2 小时前"
        assert len(fleet_live["nodes"]) >= 6  # 原四台 + tx + s10；OCI 不重复
        # 本机采样仍优先：书房显存点不被 Beszel 盖掉
        assert by_live["wsl-nijika"]["latest"]["vram_pct"] == 71.3

        msheet = await cellar.get_cellar_sheet(conn, sealer, kind="machine", ident="wsl-nijika")
        assert msheet is not None and msheet["id"] == "home"
        assert any("RTX 5070 Ti" in f["value"] for f in msheet["fields"])
        assert len(msheet["items"]) == 2

        hands = fleet["hands"]
        # 额度条只照抄 HG 管理台显示的条目（2026-11-15），带真实比例；Colab 这类别的来源的额度照旧在表里，不进这一排
        assert len(hands) == 1
        assert "Antigravity" in hands[0]["name"] and hands[0]["has_ratio"] is True
        assert hands[0]["tone"] == "danger" and hands[0]["usage_pct"] == 98
        assert fleet["quota_sync"]["ok"] is True

        m_sheet = await cellar.get_cellar_sheet(conn, sealer, kind="machine", ident="wsl-nijika")
        assert m_sheet is not None and len(m_sheet["items"]) == 2
        assert "显存 71%" in m_sheet["items"][0]["subtitle"]


async def _seed_machine_samples(conn, now, ages_min: dict[str, list[int]]):
    """每台机器在 now 之前若干分钟各放一个样本。"""
    from hakoniwa import machine_metrics

    batches = [
        {"node_id": node, "sampled_at": (now - timedelta(minutes=m)).isoformat(), "ok": True,
         "cpu_pct": 4.0 + i, "mem_pct": 59.0, "mem_used_gb": 9.4, "mem_total_gb": 16.0}
        for node, mins in ages_min.items() for i, m in enumerate(mins)
    ]
    res = await machine_metrics.ingest_samples(conn, batches)
    assert res["inserted"] == len(batches)


@pytest.mark.asyncio(loop_scope="session")
async def test_machine_dot_follows_the_sample_time_not_the_last_inventory_run(pool, clean):
    """机器在线灯看读数的采样时间（2026-11-15 审查）。

    原来：绿灯只表示上一次清单采集成功，不管那是多久以前；MacBook 合盖后四台的负载样本都停更，
    页面照样显示最后一个样本的数、不带时间；OCI 写死在线；24 小时内有 2 个以上旧样本就不看 Beszel 的实时数。"""
    now = datetime(2026, 11, 12, 9, 0, tzinfo=UTC)
    today_d = now.astimezone(observatory.JST).date()
    async with pool.acquire() as conn:
        # 清单采集都成功过（原来这就够亮绿灯了）
        for src in ("oci", "macbook", "macmini", "home"):
            await conn.execute("INSERT INTO inventory_runs (source, collected_at, ok) VALUES ($1, $2, true)", src, now - timedelta(hours=3))
        # MacBook 三小时前合盖：oci / macbook 的样本停在三小时前；macmini 14 分钟前还有（没过期）；home 一个样本都没有
        await _seed_machine_samples(conn, now, {"oci": [190, 185, 180], "macbook": [190, 185, 180], "macmini": [19, 14]})

        fleet = await observatory._build_fleet_telemetry(conn, today_d, now)
        by_id = {n["id"]: n for n in fleet["nodes"]}

        mac = by_id["macbook"]
        assert mac["online"] is False and mac["stale"] is True
        assert mac["status_label"] == "3 小时前的读数" and mac["reading_note"] == "3 小时前"
        assert mac["sampled_at"] == mac["latest"]["at"]            # 页面上那组数是什么时候采的
        assert mac["latest"]["cpu_pct"] == 6.0                     # 旧读数照给，页面带着时间淡显示

        # OCI 不写死在线：和别的机器一样看读数
        assert by_id["oci"]["online"] is False and by_id["oci"]["status_label"] == "3 小时前的读数"

        mini = by_id["macmini"]
        assert mini["online"] is True and mini["stale"] is False and mini["status_label"] == "在线" and mini["reading_note"] == ""

        # 一个样本都没有：读不到，不是「按需待机」「采集正常」
        home = by_id["wsl-nijika"]
        assert home["latest"] is None and home["stale"] is True and home["online"] is False
        assert home["status_label"] == "她不在线 · 电脑读不到"

        # 样本刚好卡在阈值两边：15 分钟内算新鲜，过了就不算
        assert observatory.MACHINE_SAMPLE_STALE == timedelta(minutes=15)
        edge = await observatory._build_fleet_telemetry(conn, today_d, now + timedelta(minutes=2))
        assert {n["id"]: n for n in edge["nodes"]}["macmini"]["online"] is False

        # Beszel 那边有新鲜读数：自己采的样本过期了就用 Beszel 的，不再因为「24 小时内有 2 个以上旧样本」挡掉
        class _Live:
            async def snapshot(self, force: bool = False):
                del force
                return {"systems": [
                    {"name": "OCI Tokyo A1", "status": "up", "age_s": 40, "cpu": 7.0, "mem_pct": 40.0,
                     "day": [["2026-11-12 08:40:00.000Z", 6.0, 39.0, 0, 0], ["2026-11-12 08:50:00.000Z", 7.5, 40.0, 0, 0]]},
                    # Beszel 自己都说这台掉线了：读数也是旧的，不拿来顶替
                    {"name": "MacBook Air", "status": "down", "age_s": 10900, "cpu": 3.0, "mem_pct": 50.0, "day": []},
                ]}

        live = await observatory._build_fleet_telemetry(conn, today_d, now, live_reader=_Live())
        by_live = {n["id"]: n for n in live["nodes"]}
        assert by_live["oci"]["online"] is True and by_live["oci"]["stale"] is False
        assert by_live["oci"]["latest"]["cpu_pct"] == 7.0
        assert by_live["oci"]["sampled_at"] == (now - timedelta(seconds=40)).isoformat()
        assert by_live["macbook"]["online"] is False and by_live["macbook"]["status_label"] == "3 小时前的读数"

        # 曲线（近 24 小时）里没有点、但库里更早有过样本：说上次是什么时候
        await conn.execute("DELETE FROM machine_samples WHERE node_id = 'macbook'")
        await _seed_machine_samples(conn, now, {"macbook": [3 * 1440 + 5]})
        later = await observatory._build_fleet_telemetry(conn, today_d, now)
        gone = {n["id"]: n for n in later["nodes"]}["macbook"]
        assert gone["latest"] is None and gone["online"] is False and gone["status_label"] == "读不到 · 上次是 3 天前"


@pytest.mark.asyncio(loop_scope="session")
async def test_nijika_room_is_online_only_by_the_bridge_heartbeat(pool, clean):
    """「虹夏书房」在不在线用桥的口径（对话路由同一个函数：25 秒内有心跳），不拿「Windows 开着」凑。

    原来：桥在线 / 有长轮询 / Windows 主机 25 分钟内有样本 / Beszel 里 home 是 up，任一成立就显示在线；
    「思考中」只看 busy_run_id 非空，一轮对话超时后那个标记可能一直留着。"""
    from hakoniwa import nijika_bridge

    now = datetime.now(UTC)    # 桥的心跳按数据库的 now() 判，这里用真实时间
    today_d = now.astimezone(observatory.JST).date()

    async def room(conn, live_reader=None):
        fleet = await observatory._build_fleet_telemetry(conn, today_d, now, live_reader=live_reader)
        return next(n for n in fleet["nodes"] if n["id"] == "wsl-nijika")

    class _HomeUp:
        async def snapshot(self, force: bool = False):
            del force
            return {"systems": [{"name": "home", "status": "up", "age_s": 15, "cpu": 9.0, "mem_pct": 50.0, "day": []}]}

    async with pool.acquire() as conn:
        # Windows 主机开着（样本新鲜、Beszel 里也是 up）、还有长轮询挂着，但桥没有心跳
        await _seed_machine_samples(conn, now, {"home": [8, 3]})
        waiter = (object(), object())
        nijika_bridge._wake_waiters.add(waiter)
        try:
            off = await room(conn, live_reader=_HomeUp())
        finally:
            nijika_bridge._wake_waiters.discard(waiter)
        assert off["online"] is False
        assert off["status_label"] == "电脑开着 · 她不在线" and off["reading_note"] == "电脑开着 · 她不在线"
        assert off["stale"] is False and off["latest"]["cpu_pct"] == 5.0     # 主机的读数是新鲜的，照给
        assert off["online"] == await nijika_bridge.bridge_is_online(conn)   # 和对话路由判的一样

        # 桥 40 秒前有过心跳、标记还留着一轮没清掉的对话：不在线，也不是「思考中」
        await conn.execute("UPDATE nijika_bridge_state SET last_seen_at = now() - interval '40 seconds', busy_run_id = 77 WHERE id = 1")
        stale_busy = await room(conn)
        assert stale_busy["online"] is False and "思考中" not in stale_busy["status_label"]

        # 标记留着、桥是 20 分钟前的：nijika_bridge.get_busy_run_id 的 15 分钟时限也认为这个标记不作数
        await conn.execute("UPDATE nijika_bridge_state SET last_seen_at = now() - interval '20 minutes' WHERE id = 1")
        assert await nijika_bridge.get_busy_run_id(conn) is None
        assert "思考中" not in (await room(conn))["status_label"]

        # 桥有心跳：在线
        await conn.execute("UPDATE nijika_bridge_state SET last_seen_at = now(), busy_run_id = NULL WHERE id = 1")
        on = await room(conn)
        assert on["online"] is True and on["status_label"] == "在线" and on["reading_note"] == ""

        # 桥有心跳、正在跑一轮：思考中
        rid = await conn.fetchval("INSERT INTO butler_runs(job,trigger,status) VALUES('ask','owner','running') RETURNING id")
        await conn.execute("UPDATE nijika_bridge_state SET last_seen_at = now(), busy_run_id = $1 WHERE id = 1", rid)
        busy = await room(conn)
        assert busy["online"] is True and busy["status_label"] == "思考中" and busy["reading_note"] == "思考中"


@pytest.mark.asyncio
async def test_rings_say_which_day_the_steps_and_sleep_are_from(monkeypatch):
    """三环里的步数、睡眠不是今天的数时照实标是哪天的（2026-11-15 审查）。

    原来：步数取最近一次有记录的那天、睡眠缺 7 天均值时取「最近一晚」，都不看日期，标成今天。"""
    today_d = date(2026, 11, 15)
    now = datetime(2026, 11, 15, 3, 0, tzinfo=UTC)

    class Conn:
        async def fetch(self, *_args):
            return []

        async def fetchval(self, *_args):
            return None

        async def fetchrow(self, *_args):
            return None

    class Sealer:
        def open(self, value):
            return value

    async def build(latest, sleep=None):
        async def health_digest(_conn, _date):
            return {"sleep": sleep or {}, "latest": latest}

        monkeypatch.setattr(observatory.domains, "health_digest", health_digest)
        return (await observatory._build_rhythm_telemetry(Conn(), Sealer(), today_d, now))["rings"]

    # 步数是前天的、睡眠只有 11 月 11 日那一晚
    rings = await build([
        {"kind": "步数", "value": 5200.0, "unit": "步", "on_date": "2026-11-13"},
        {"kind": "睡眠", "value": 6.5, "unit": "小时", "on_date": "2026-11-11"},
    ])
    walk = rings["walk"]
    assert walk["current"] == 5200 and walk["on_date"] == "2026-11-13"
    assert walk["is_today"] is False and walk["day_label"] == "前天"
    sleep = rings["sleep"]
    assert sleep["on_date"] == "2026-11-11" and sleep["is_today"] is False and sleep["day_label"] == "11月11日"
    assert sleep["detail"] == "最近一晚（11月11日记的）"

    # 今天的数：照常，标今天
    rings = await build([
        {"kind": "步数", "value": 800.0, "unit": "步", "on_date": "2026-11-15"},
        {"kind": "睡眠", "value": 7.0, "unit": "小时", "on_date": "2026-11-15"},
    ])
    assert rings["walk"]["is_today"] is True and rings["walk"]["day_label"] == "今天"
    assert rings["sleep"]["is_today"] is True and rings["sleep"]["detail"] == "最近一晚"

    # 7 晚平均不是某一天的数：不给日期，也不标今天
    rings = await build([{"kind": "睡眠", "value": 6.5, "unit": "小时", "on_date": "2026-11-11"}], sleep={"avg_7d": 7.2})
    assert rings["sleep"]["detail"] == "近 7 晚平均" and rings["sleep"]["on_date"] is None and rings["sleep"]["is_today"] is None

    # 没有数：日期是空的，不编
    rings = await build([])
    assert rings["walk"]["label"] == "待同步" and rings["walk"]["on_date"] is None and rings["walk"]["day_label"] == ""


def test_money_phrase_keeps_each_currency_on_its_own_terms():
    """不同币种不能加成一个数，也不能套成日元。只有日元时仍是一个 ¥ 数。"""
    assert observatory.format_money_phrase({"JPY": 69844}) == "¥69,844"
    assert observatory.format_money_phrase({"CNY": 298}) == "298 人民币"
    assert observatory.format_money_phrase({"JPY": 69844, "CNY": 298}) == "69,844 日元 + 298 人民币"
    assert observatory.format_money_phrase({"TRY": 1989.99, "JPY": 1345.67}) == "1,345.67 日元 + 1,989.99 里拉"
    assert "¥" not in observatory.format_money_phrase({"CNY": 298, "TRY": 10})
    assert observatory._single_currency_total({"JPY": 1280}) == 1280
    assert observatory._single_currency_total({"JPY": 69844, "CNY": 298}) is None
    assert observatory._single_currency_total({}) == 0.0


def test_personal_ledger_currency_lines_render_in_node():
    """页面上：两种币分行；一笔 298 标成人民币；只有日元时仍是一个日元数。不跳过。"""
    import subprocess

    script = Path(__file__).parent / "test_space_ledger_currencies.mjs"
    r = subprocess.run(["node", "--test", str(script)], capture_output=True, text=True, timeout=60)
    assert r.returncode == 0, r.stdout[-2000:] + r.stderr[-2000:]


def _walk_numbers(obj):
    if isinstance(obj, bool) or obj is None:
        return
    if isinstance(obj, (int, float)):
        yield float(obj)
    elif isinstance(obj, dict):
        for v in obj.values():
            yield from _walk_numbers(v)
    elif isinstance(obj, list):
        for v in obj:
            yield from _walk_numbers(v)


_FX_NOW = datetime(2026, 11, 14, 3, 20, tzinfo=ZoneInfo("Asia/Tokyo"))
_CNY_TO_JPY = 21.5  # 298 人民币按这张牌价是 6,407 日元


def _cny_quote() -> fx.FxQuote:
    return fx.FxQuote(
        rates_to_jpy={"JPY": 1.0, "CNY": _CNY_TO_JPY, "EUR": 176.0},
        fetched_at=_FX_NOW,
        rate_date="2026-11-14",
        source_label="欧洲央行",
    )


def test_align_budget_uses_the_same_yen_total_as_the_spend():
    """69,844 日元 + 298 人民币 × 21.5 = 76,251。预算 100,000 时余量是 23,749，不是 30,156。"""
    quote = _cny_quote()
    spent = {"JPY": 69844.0, "CNY": 298.0}
    budget = {"JPY": 100000.0}
    total, shown, rem, rem_shown = observatory._align_budget(
        budget, spent, folded=True, month_jpy=76251.0, quote=quote,
    )
    assert total == 100000.0
    assert shown == {"JPY": 100000.0}
    assert rem == 23749.0
    assert rem_shown == {"JPY": 23749.0}
    assert 76251.0 + rem == total

    mixed = {"JPY": 80000.0, "CNY": 1000.0}
    total, shown, rem, _rem_shown = observatory._align_budget(
        mixed, spent, folded=True, month_jpy=76251.0, quote=quote,
    )
    assert total == 101500.0
    assert shown == {"JPY": 101500.0}
    assert rem == 25249.0
    assert 76251.0 + rem == total

    no_try = fx.FxQuote(
        rates_to_jpy={"JPY": 1.0, "CNY": _CNY_TO_JPY},
        fetched_at=_FX_NOW,
        rate_date="2026-11-14",
    )
    total, shown, rem, rem_shown = observatory._align_budget(
        {"JPY": 100000.0, "TRY": 50.0}, spent, folded=True, month_jpy=76251.0, quote=no_try,
    )
    assert total is None and rem is None
    assert shown == {"JPY": 100000.0, "TRY": 50.0}
    assert rem_shown == {"JPY": 30156.0, "TRY": 50.0}
    assert 23749.0 not in rem_shown.values()
    # 里拉没有牌价：余量按币种分开，同排支出也不能继续用 76,251。
    assert observatory._row_uses_yen(True, {"JPY": 100000.0, "TRY": 50.0}, shown) is False
    assert observatory._row_uses_yen(True, {"JPY": 100000.0}, {"JPY": 100000.0}) is True
    assert observatory._row_uses_yen(True, {}, {}) is True
    assert observatory._row_uses_yen(False, {"JPY": 100000.0}, {"JPY": 100000.0}) is False

    total, _shown, rem, rem_shown = observatory._align_budget(
        budget, spent, folded=False, month_jpy=None, quote=None,
    )
    assert total == 100000.0
    assert rem == 30156.0
    assert rem_shown == {"JPY": 30156.0}
    assert rem != 100000 - (69844 + 298)
    assert rem != 23749.0

    # 支出没有外币，不能因此跳过预算折算：1000 日元对 1000 人民币 × 21.5。
    total, shown, rem, rem_shown = observatory._align_budget(
        {"CNY": 1000.0}, {"JPY": 1000.0}, folded=False, month_jpy=None, quote=quote,
    )
    assert total == 21500.0
    assert shown == {"JPY": 21500.0}
    assert rem == 20500.0
    assert rem_shown == {"JPY": 20500.0}
    assert 1000.0 + rem == total
    # 外币支出还没折成时，不能拿日元去扣人民币预算，也不能把人民币支出当成日元。
    total, shown, rem, rem_shown = observatory._align_budget(
        {"CNY": 1000.0}, {"CNY": 298.0}, folded=False, month_jpy=None, quote=quote,
    )
    assert total == 1000.0
    assert shown == {"CNY": 1000.0}
    assert rem == 702.0
    assert rem_shown == {"CNY": 702.0}
    total, shown, rem, rem_shown = observatory._align_budget(
        {"CNY": 1000.0}, {"JPY": 1000.0}, folded=False, month_jpy=None, quote=None,
    )
    assert shown == {"CNY": 1000.0}
    assert rem == 1000.0
    assert rem_shown == {"CNY": 1000.0}


@pytest.mark.asyncio(loop_scope="session")
async def test_acceptance_ledger_rows_fold_cny_into_the_remaining(pool, clean, settings):
    """一笔 69,844 日元、一笔 298 人民币、预算 100,000 日元，写在同一个事务里。

    牌价 1 人民币 = 21.5 日元也在这个事务里。读到牌价时余量是 23,749；
    指定不使用牌价时余量是 30,156。公司账不收这两笔。
    """
    from hakoniwa.seal import Sealer
    from ledger_acceptance import (
        CNY_TO_JPY,
        FOLDED_REMAINING,
        FOLDED_SPEND,
        UNFOLDED_REMAINING,
        write_acceptance_ledger,
    )

    now = datetime.now(UTC)
    today = now.astimezone(ZoneInfo("Asia/Tokyo")).date()
    sealer = Sealer(settings.seal_key.get_secret_value())
    async with pool.acquire() as conn:
        await write_acceptance_ledger(conn, on_date=today, fetched_at=now)
        fx.bind_pool(pool)
        try:
            fx.invalidate_cache()
            quoted = await observatory._build_personal_finance(conn, sealer, today, now=now)
            fx.invalidate_cache()
            plain = await observatory._build_personal_finance(conn, sealer, today, quote=None, now=now)
            company = await observatory._build_personal_finance(
                conn, sealer, today, owner="公司", quote=None, now=now,
            )
        finally:
            fx.invalidate_cache()
            fx.bind_pool(None)
    assert quoted["owner"] == "个人"
    assert quoted["currency"] == "JPY"
    assert quoted["month_spent"] == float(FOLDED_SPEND)
    assert quoted["month_spent_folded"] is True
    assert quoted["month_spent_in_jpy"] is True
    assert quoted["budget_total"] == 100000.0
    assert quoted["budget_by_currency"] == {"JPY": 100000.0}
    assert quoted["budget_remaining"] == float(FOLDED_REMAINING)
    assert quoted["budget_remaining_by_currency"] == {"JPY": float(FOLDED_REMAINING)}
    assert quoted["month_spent_by_currency"] == {"JPY": 69844.0, "CNY": 298.0}
    assert quoted["month_spent"] + quoted["budget_remaining"] == quoted["budget_total"]
    assert quoted["month_spent"] - 69844.0 == 298 * CNY_TO_JPY
    assert plain["month_spent"] is None
    assert plain["month_spent_folded"] is False
    assert plain["budget_remaining"] == float(UNFOLDED_REMAINING)
    assert plain["budget_remaining"] != float(FOLDED_REMAINING)
    assert 23749.0 not in set(_walk_numbers(plain))
    assert company["owner"] == "公司"
    assert company["month_spent"] == 0.0
    assert company["month_spent"] != quoted["month_spent"]


@pytest.mark.asyncio(loop_scope="session")
async def test_personal_finance_folds_cny_into_the_yen_total(pool, clean, settings, monkeypatch):
    """298 人民币按牌价折进本月支出、分类和近 30 日。没有牌价或币种缺牌价时，这三处退回按币种分开。

    固定订阅：牌价覆盖所用币种时折成日元合计；覆盖不全时仍按原币分行。公司流水不进个人账。
    煤炉经营台仍只报日元实收。原件明细仍标原币种。
    """
    from hakoniwa import cellar, domains
    from hakoniwa.seal import Sealer

    sealer = Sealer(settings.seal_key.get_secret_value())
    today = date.today()
    monthly_jpy = 1345.67  # 16148.04 日元 / 年，折成每月，不换算币种

    async with pool.acquire() as conn:
        await conn.execute(
            """INSERT INTO budgets (category, owner, currency, monthly_limit, created_by)
               VALUES ('餐饮', '个人', 'JPY', 100000, 'test')"""
        )
        await conn.execute(
            """INSERT INTO transactions (on_date, direction, amount, currency, category, merchant, owner, created_by) VALUES
               ($1, '支出', 56000, 'JPY', '数码', '数码店', '个人', 'test'),
               ($1, '支出', 13244, 'JPY', '通讯订阅', '通讯', '个人', 'test'),
               ($1, '支出', 600, 'JPY', '餐饮', '食堂', '个人', 'test')""",
            today,
        )
        await conn.execute(
            """INSERT INTO manual_subscriptions (service, plan, amount, currency, period, next_renewal, owner, active)
               VALUES ('Apple Music', '学生月付', 580, 'JPY', 'month', $1, '个人', true)""",
            today,
        )
        yen_only = await observatory._build_personal_finance(conn, sealer, today, now=_FX_NOW)
        assert yen_only["month_spent"] == 69844.0
        assert yen_only["month_spent_folded"] is False
        assert yen_only["currency"] == "JPY"
        assert yen_only["fx"]["needed"] is False
        assert yen_only["fx"]["note"] == ""
        assert yen_only["month_spent_by_currency"] == {"JPY": 69844.0}
        assert yen_only["budget_remaining"] == 30156.0
        assert yen_only["upcoming_subscriptions_total"] == 580.0
        assert all(c["currency"] == "JPY" for c in yen_only["categories"])
        yen_day = next(d for d in yen_only["daily_series"] if d["date"] == today.isoformat())
        assert yen_day["amount"] == 69844.0
        assert "¥69,844" in yen_day["label"]
        assert "人民币" not in yen_day["label"]

        anchor = await conn.fetchval(
            "SELECT id FROM transactions WHERE owner = '个人' AND category = '餐饮' ORDER BY id DESC LIMIT 1"
        )
        await conn.execute(
            """INSERT INTO transactions (on_date, direction, amount, currency, category, merchant, owner, created_by, dup_of)
               VALUES ($1, '支出', 99999, 'JPY', '餐饮', '重复收据', '个人', 'test', $2)""",
            today,
            anchor,
        )
        await conn.execute(
            """INSERT INTO transactions (on_date, direction, amount, currency, category, merchant, owner, created_by) VALUES
               ($1, '支出', 298, 'CNY', '其他', '企业微信认证', '个人', 'test'),
               ($1, '收入', 8000, 'CNY', '收入', '退款', '个人', 'test'),
               ($1, '收入', 50000, 'JPY', '收入', 'メルカリ売上', '公司', 'test'),
               ($1, '支出', 32000, 'JPY', '公司经营', '仕入', '公司', 'test')""",
            today,
        )
        await conn.execute("DELETE FROM manual_subscriptions")
        await conn.execute(
            """INSERT INTO manual_subscriptions (service, plan, amount, currency, period, next_renewal, owner, active) VALUES
               ('ChatGPT', 'Plus', 1989.99, 'TRY', 'month', $1, '个人', true),
               ('iCloud', '年付', 16148.04, 'JPY', 'year', $1, '个人', true),
               ('Extra', '月付', 10, 'USD', 'month', $1, '个人', true)""",
            today,
        )

        pf = await observatory._build_personal_finance(conn, sealer, today, quote=_cny_quote(), now=_FX_NOW)
        # 69,844 日元 + 298 人民币 × 21.5 = 76,251。不是把 298 直接加成 70,142。
        assert pf["month_spent"] == 76251.0
        assert pf["month_spent_folded"] is True
        assert pf["currency"] == "JPY"
        assert pf["month_spent_by_currency"] == {"JPY": 69844.0, "CNY": 298.0}
        assert pf["month_spent"] - 69844.0 == 6407.0
        # 100,000 − 76,251 = 23,749。不能只扣纯日元支出后剩 30,156。
        assert pf["budget_total"] == 100000.0
        assert pf["budget_by_currency"] == {"JPY": 100000.0}
        assert pf["budget_remaining"] == 23749.0
        assert pf["budget_remaining_by_currency"] == {"JPY": 23749.0}
        assert pf["month_spent"] + pf["budget_remaining"] == pf["budget_total"]
        # 牌价只有 CNY，订阅里的 TRY/USD 折不了，仍按原币分行；支出照常折人民币
        assert pf["upcoming_subscriptions_total"] is None
        assert pf["upcoming_subscriptions_by_currency"] == {"JPY": monthly_jpy, "TRY": 1989.99, "USD": 10.0}
        assert monthly_jpy == 1345.67
        by_service = {s["service"]: s for s in pf["subscriptions"]}
        assert by_service["ChatGPT"]["monthly_jpy"] is None
        assert by_service["ChatGPT"]["monthly"] == 1989.99
        assert by_service["Extra"]["monthly"] == 10.0
        assert by_service["iCloud"]["monthly_jpy"] == monthly_jpy
        assert pf["fx"]["ok"] is True
        assert pf["fx"]["note"] == "人民币按今天的公开中间价折成日元"
        full = fx.FxQuote(
            rates_to_jpy={"JPY": 1.0, "CNY": _CNY_TO_JPY, "TRY": 5.0, "USD": 150.0, "EUR": 176.0},
            fetched_at=_FX_NOW,
            rate_date="2026-11-14",
            source_label="欧洲央行",
        )
        with_subs = await observatory._build_personal_finance(conn, sealer, today, quote=full, now=_FX_NOW)
        # 1989.99×5 + 1345.67 + 10×150 = 9949.95 + 1345.67 + 1500 = 12795.62
        assert with_subs["upcoming_subscriptions_total"] == 12795.62
        assert with_subs["upcoming_subscriptions_by_currency"] == {"JPY": 12795.62}
        assert with_subs["budget_remaining"] == 23749.0
        assert with_subs["month_spent"] + with_subs["budget_remaining"] == with_subs["budget_total"]
        assert with_subs["subscriptions"][0]["service"]  # still present
        by_full = {s["service"]: s for s in with_subs["subscriptions"]}
        assert by_full["ChatGPT"]["monthly_jpy"] == 9949.95
        assert by_full["Extra"]["monthly_jpy"] == 1500.0
        assert "里拉" in with_subs["fx"]["note"] and "美元" in with_subs["fx"]["note"]
        assert pf["fx"]["source_label"] == "欧洲央行"
        assert pf["fx"]["fetched_label"] == "今天 03:20"
        assert pf["fx"]["fetched_at"]
        fx_blob = json.dumps(pf["fx"], ensure_ascii=False).lower()
        assert "http" not in fx_blob and "frankfurter" not in fx_blob

        other = next(c for c in pf["categories"] if c["name"] == "其他")
        assert other["currency"] == "JPY" and other["amount"] == 6407.0
        assert other["ratio"] == round(6407.0 / 76251.0, 4)
        assert [c["name"] for c in pf["categories"]] == ["数码", "通讯订阅", "其他", "餐饮"]
        digital = next(c for c in pf["categories"] if c["name"] == "数码")
        assert digital["currency"] == "JPY" and digital["amount"] == 56000.0
        assert digital["ratio"] == round(56000.0 / 76251.0, 4)

        day = next(d for d in pf["daily_series"] if d["date"] == today.isoformat())
        assert day["amount"] == 76251.0
        assert day["amounts"] == {"JPY": 76251.0}
        assert "¥76,251" in day["label"]
        assert "298 人民币" not in day["label"] and "70,142" not in day["label"]

        leaked = {70142.0, 70042.0, 29858.0, 3335.66, 1520.0, 4855.66, 99999.0, 8000.0, 50000.0, 32000.0}
        assert not (leaked & set(_walk_numbers(pf))), sorted(leaked & set(_walk_numbers(pf)))

        failed = await observatory._build_personal_finance(conn, sealer, today, quote=None, now=_FX_NOW)
        assert failed["month_spent"] is None
        assert failed["month_spent_folded"] is False
        assert failed["currency"] is None
        assert failed["month_spent_by_currency"] == {"JPY": 69844.0, "CNY": 298.0}
        assert failed["fx"]["ok"] is False
        assert failed["fx"]["loading"] is False
        assert failed["fx"]["note"] == "汇率暂时取不到，按币种分开"
        # 没折算时余量只扣日元支出，不把 298 人民币按 1:1 或按 21.5 扣进去。
        assert failed["budget_remaining"] == 30156.0
        assert failed["budget_remaining_by_currency"] == {"JPY": 30156.0}
        assert 23749.0 not in set(_walk_numbers(failed))
        assert 29858.0 not in set(_walk_numbers(failed))
        assert failed["fx"]["source_label"] == ""
        assert failed["fx"]["fetched_at"] is None
        failed_other = next(c for c in failed["categories"] if c["name"] == "其他")
        assert failed_other["currency"] == "CNY" and failed_other["amount"] == 298.0 and failed_other["ratio"] == 1.0
        assert [c["name"] for c in failed["categories"]] == ["数码", "通讯订阅", "餐饮", "其他"]
        failed_day = next(d for d in failed["daily_series"] if d["date"] == today.isoformat())
        assert failed_day["amount"] == 69844.0
        assert failed_day["amounts"] == {"JPY": 69844.0, "CNY": 298.0}
        assert "69,844 日元" in failed_day["label"] and "298 人民币" in failed_day["label"]
        assert "70,142" not in failed_day["label"] and "76,251" not in failed_day["label"]
        assert not (leaked & set(_walk_numbers(failed))), sorted(leaked & set(_walk_numbers(failed)))

        missing_cny = fx.FxQuote(
            rates_to_jpy={"JPY": 1.0, "EUR": 176.0},
            fetched_at=_FX_NOW,
            rate_date="2026-11-14",
            source_label="欧洲央行",
        )
        uncovered = await observatory._build_personal_finance(conn, sealer, today, quote=missing_cny, now=_FX_NOW)
        assert uncovered["month_spent"] is None
        assert uncovered["month_spent_folded"] is False
        assert uncovered["fx"]["ok"] is False
        assert uncovered["budget_remaining"] == 30156.0
        assert next(c for c in uncovered["categories"] if c["name"] == "其他")["currency"] == "CNY"

        await conn.execute(
            """INSERT INTO budgets (category, owner, currency, monthly_limit, created_by)
               VALUES ('日用', '个人', 'CNY', 1000, 'test')"""
        )
        with_cny_budget = await observatory._build_personal_finance(conn, sealer, today, quote=_cny_quote(), now=_FX_NOW)
        # 原预算 100,000 日元，再加 1,000 人民币 × 21.5 = 121,500。余量 121,500 − 76,251 = 45,249。
        assert with_cny_budget["month_spent"] == 76251.0
        assert with_cny_budget["month_spent_folded"] is True
        assert with_cny_budget["budget_total"] == 121500.0
        assert with_cny_budget["budget_by_currency"] == {"JPY": 121500.0}
        assert with_cny_budget["budget_remaining"] == 45249.0
        assert with_cny_budget["month_spent"] + with_cny_budget["budget_remaining"] == with_cny_budget["budget_total"]
        await conn.execute("DELETE FROM budgets WHERE owner = '个人' AND currency = 'CNY'")

        await conn.execute(
            """INSERT INTO budgets (category, owner, currency, monthly_limit, created_by)
               VALUES ('娱乐', '个人', 'USD', 50, 'test')"""
        )
        uncovered_budget = await observatory._build_personal_finance(conn, sealer, today, quote=_cny_quote(), now=_FX_NOW)
        # 美元预算没有牌价：同排支出、预算、余量都退回原币，不再报 ¥76,251 旁边挂着 30,156 日元 + 50 美元。
        assert uncovered_budget["month_spent"] is None
        assert uncovered_budget["month_spent_folded"] is False
        assert uncovered_budget["currency"] is None
        assert uncovered_budget["month_spent_by_currency"] == {"JPY": 69844.0, "CNY": 298.0}
        assert uncovered_budget["budget_total"] is None
        assert uncovered_budget["budget_by_currency"] == {"JPY": 100000.0, "USD": 50.0}
        assert uncovered_budget["budget_remaining"] is None
        assert uncovered_budget["budget_remaining_by_currency"] == {"JPY": 30156.0, "USD": 50.0}
        assert 23749.0 not in uncovered_budget["budget_remaining_by_currency"].values()
        # 支出币种仍有牌价：分类和近 30 日继续折成日元，不因预算缺牌价整页退回。
        uncovered_other = next(c for c in uncovered_budget["categories"] if c["name"] == "其他")
        assert uncovered_other["currency"] == "JPY" and uncovered_other["amount"] == 6407.0
        uncovered_day = next(d for d in uncovered_budget["daily_series"] if d["date"] == today.isoformat())
        assert uncovered_day["amount"] == 76251.0
        assert uncovered_budget["fx"]["ok"] is True
        await conn.execute("DELETE FROM budgets WHERE owner = '个人' AND currency = 'USD'")

        def feed(_request: httpx.Request) -> httpx.Response:
            return httpx.Response(200, json={
                "amount": 1.0,
                "base": "EUR",
                "date": "2026-11-14",
                "rates": {"JPY": "215", "CNY": "10"},
            })

        await fx.latest_quote(now=_FX_NOW, transport=httpx.MockTransport(feed))
        fetches = {"n": 0}

        async def boom(_now, _transport):
            fetches["n"] += 1
            raise fx.FxUnavailable("汇率暂时取不到")

        monkeypatch.setattr(fx, "_fetch", boom)
        cached = await observatory._build_personal_finance(conn, sealer, today, now=_FX_NOW)
        assert fetches["n"] == 0
        assert cached["month_spent"] == 76251.0
        assert cached["budget_remaining"] == 23749.0
        assert cached["month_spent"] + cached["budget_remaining"] == cached["budget_total"]
        assert cached["fx"]["source_label"] == "欧洲央行"

        sheet = await cellar._sheet_personal_finance(conn, sealer, "category:其他")
        assert sheet is not None
        total_field = next(f["value"] for f in sheet["fields"] if f["label"] == "支出合计")
        assert total_field == "298 人民币"
        assert "¥" not in total_field and "¥" not in sheet["summary"]
        assert sheet["items"][0]["currency"] == "CNY"
        assert sheet["items"][0]["amount"] == -298.0

        day_sheet = await cellar._sheet_personal_finance(conn, sealer, today.isoformat())
        day_total = next(f["value"] for f in day_sheet["fields"] if f["label"] == "支出合计")
        assert day_total == "69,844 日元 + 298 人民币"
        assert "70,142" not in day_sheet["summary"]
        assert {it["currency"] for it in day_sheet["items"]} == {"JPY", "CNY"}

        mercari = await observatory._build_mercari_studio(conn, today)
        assert mercari["currency"] == "JPY"
        assert mercari["received_30d"] == 50000.0
        assert 298.0 not in set(_walk_numbers(mercari["daily_series"]))
        assert "net_profit_30d" not in mercari

        # 流水本身的币种和归属不动
        cny = await domains.get(conn, domains.COLLECTIONS["transactions"], int(sheet["items"][0]["id"]), sealer)
        assert cny["currency"] == "CNY" and cny["owner"] == "个人" and float(cny["amount"]) == 298.0


@pytest.mark.asyncio(loop_scope="session")
async def test_pure_jpy_spend_converts_with_the_cny_budget(pool, clean, settings, monkeypatch):
    """本月只有 1000 日元支出、预算 1000 人民币。人民币牌价要算进需求。

    有牌价时预算折成 21,500 日元，再扣掉 1,000，余量是 20,500。
    不能因为支出没有外币，就留下 1,000 人民币的全额预算。
    页面不传牌价、缓存里已经有人民币时也要折。还没有牌价时按币种分开，并去要人民币，不等外部取数。
    """
    from hakoniwa.seal import Sealer

    sealer = Sealer(settings.seal_key.get_secret_value())
    today = date.today()

    def feed(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={
            "amount": 1.0,
            "base": "EUR",
            "date": "2026-11-14",
            "rates": {"JPY": "215", "CNY": "10"},
        })

    async def slow(_now, _transport):
        await asyncio.sleep(5)
        raise fx.FxUnavailable("汇率暂时取不到")

    async with pool.acquire() as conn:
        await conn.execute(
            """INSERT INTO budgets (category, owner, currency, monthly_limit, created_by)
               VALUES ('日用', '个人', 'CNY', 1000, 'test')"""
        )
        await conn.execute(
            """INSERT INTO transactions (on_date, direction, amount, currency, category, merchant, owner, created_by)
               VALUES ($1, '支出', 1000, 'JPY', '餐饮', '食堂', '个人', 'test')""",
            today,
        )
        quoted = await observatory._build_personal_finance(conn, sealer, today, quote=_cny_quote(), now=_FX_NOW)
        assert quoted["month_spent"] == 1000.0
        assert quoted["month_spent_in_jpy"] is True
        assert quoted["month_spent_folded"] is True
        assert quoted["currency"] == "JPY"
        assert quoted["month_spent_by_currency"] == {"JPY": 1000.0}
        assert quoted["budget_total"] == 21500.0
        assert quoted["budget_by_currency"] == {"JPY": 21500.0}
        assert quoted["budget_remaining"] == 20500.0
        assert quoted["budget_remaining_by_currency"] == {"JPY": 20500.0}
        assert quoted["month_spent"] + quoted["budget_remaining"] == quoted["budget_total"]
        assert quoted["fx"]["ok"] is True
        assert quoted["fx"]["needed"] is True
        assert quoted["fx"]["currencies"] == ["CNY"]
        assert quoted["fx"]["note"] == "人民币按今天的公开中间价折成日元"
        food = next(c for c in quoted["categories"] if c["name"] == "餐饮")
        assert food["currency"] == "JPY" and food["amount"] == 1000.0
        day = next(d for d in quoted["daily_series"] if d["date"] == today.isoformat())
        assert day["amount"] == 1000.0 and day["amounts"] == {"JPY": 1000.0}
        assert 1000.0 not in quoted["budget_remaining_by_currency"].values()

        fx.invalidate_cache()
        await fx.latest_quote(now=_FX_NOW, transport=httpx.MockTransport(feed))
        fetches = {"n": 0}
        real_fetch = fx._fetch

        async def counting(now, transport):
            fetches["n"] += 1
            return await real_fetch(now, transport)

        monkeypatch.setattr(fx, "_fetch", counting)
        cached = await observatory._build_personal_finance(conn, sealer, today, now=_FX_NOW)
        assert fetches["n"] == 0
        assert cached["month_spent"] == 1000.0
        assert cached["budget_total"] == 21500.0
        assert cached["budget_remaining"] == 20500.0
        assert cached["month_spent"] + cached["budget_remaining"] == cached["budget_total"]
        assert cached["budget_by_currency"] == {"JPY": 21500.0}
        assert cached["fx"]["needed"] is True
        assert cached["fx"]["currencies"] == ["CNY"]
        assert "人民币" in cached["fx"]["note"]

        fx.invalidate_cache()
        monkeypatch.setattr(fx, "_fetch", slow)
        started = time.monotonic()
        try:
            waiting = await observatory._build_personal_finance(conn, sealer, today, now=_FX_NOW)
            assert fx.refresh_in_flight()
        finally:
            await fx.settle_refresh()
        assert time.monotonic() - started < 1
        assert waiting["month_spent"] == 1000.0
        assert waiting["month_spent_folded"] is False
        assert waiting["budget_by_currency"] == {"CNY": 1000.0}
        assert waiting["budget_remaining"] == 1000.0
        assert waiting["budget_remaining_by_currency"] == {"CNY": 1000.0}
        assert waiting["fx"]["needed"] is True
        assert waiting["fx"]["loading"] is True
        assert waiting["fx"]["currencies"] == ["CNY"]
        assert waiting["fx"]["note"] == "正在获取最新汇率，暂按币种分开显示"
        assert 21500.0 not in set(_walk_numbers(waiting))
        assert 20500.0 not in set(_walk_numbers(waiting))


@pytest.mark.asyncio(loop_scope="session")
async def test_subscription_rate_does_not_fold_uncovered_spend(pool, clean, settings):
    """美元订阅折成了，人民币支出没有牌价：支出不能当成 298 日元去扣预算。

    合计和余量留空，页面按「尚未折算」写。分币种袋子里仍是 298 人民币、预算 100,000 日元。
    不是 99,702，也不是 6,407。
    """
    from hakoniwa.seal import Sealer

    sealer = Sealer(settings.seal_key.get_secret_value())
    today = date.today()
    usd_only = fx.FxQuote(
        rates_to_jpy={"JPY": 1.0, "USD": 150.0, "EUR": 176.0},
        fetched_at=_FX_NOW,
        rate_date="2026-11-14",
        source_label="欧洲央行",
    )
    async with pool.acquire() as conn:
        await conn.execute(
            """INSERT INTO budgets (category, owner, currency, monthly_limit, created_by)
               VALUES ('餐饮', '个人', 'JPY', 100000, 'test')"""
        )
        await conn.execute(
            """INSERT INTO transactions (on_date, direction, amount, currency, category, merchant, owner, created_by)
               VALUES ($1, '支出', 298, 'CNY', '其他', '企业微信认证', '个人', 'test')""",
            today,
        )
        await conn.execute(
            """INSERT INTO manual_subscriptions (service, plan, amount, currency, period, next_renewal, owner, active)
               VALUES ('Extra', '月付', 10, 'USD', 'month', $1, '个人', true)""",
            today,
        )
        pf = await observatory._build_personal_finance(conn, sealer, today, quote=usd_only, now=_FX_NOW)
    assert pf["month_spent_folded"] is False
    assert pf["month_spent_in_jpy"] is False
    assert pf["month_spent"] is None
    assert pf["currency"] == "CNY"
    assert pf["month_spent_by_currency"] == {"CNY": 298.0}
    assert pf["budget_total"] == 100000.0
    assert pf["budget_by_currency"] == {"JPY": 100000.0}
    assert pf["budget_remaining"] is None
    assert pf["budget_remaining_by_currency"] == {"JPY": 100000.0}
    assert pf["expense_note"] == "人民币支出尚未折算，没有算进日元预算"
    assert pf["upcoming_subscriptions_total"] == 1500.0
    assert pf["upcoming_subscriptions_by_currency"] == {"JPY": 1500.0}
    assert pf["fx"]["ok"] is True
    assert pf["fx"]["needed"] is True
    assert "美元" in pf["fx"]["note"]
    assert "人民币" not in pf["fx"]["note"]
    assert 99702.0 not in set(_walk_numbers(pf))
    assert 6407.0 not in set(_walk_numbers(pf))
    day = next(d for d in pf["daily_series"] if d["date"] == today.isoformat())
    assert day["amount"] == 298.0
    assert day["amounts"] == {"CNY": 298.0}
    other = next(c for c in pf["categories"] if c["name"] == "其他")
    assert other["currency"] == "CNY" and other["amount"] == 298.0


@pytest.mark.asyncio(loop_scope="session")
async def test_personal_finance_does_not_wait_on_the_rate_feed(pool, clean, settings, monkeypatch):
    """取汇率最长约 4 秒。个人生活账这一次不等它，先按币种分开。"""
    from hakoniwa.seal import Sealer

    sealer = Sealer(settings.seal_key.get_secret_value())
    today = date.today()

    async def slow(_now, _transport):
        await asyncio.sleep(5)
        raise fx.FxUnavailable("汇率暂时取不到")

    monkeypatch.setattr(fx, "_fetch", slow)
    async with pool.acquire() as conn:
        await conn.execute(
            """INSERT INTO transactions (on_date, direction, amount, currency, category, merchant, owner, created_by) VALUES
               ($1, '支出', 1000, 'JPY', '餐饮', '食堂', '个人', 'test'),
               ($1, '支出', 298, 'CNY', '其他', '企业微信认证', '个人', 'test')""",
            today,
        )
        started = time.monotonic()
        try:
            pf = await observatory._build_personal_finance(conn, sealer, today, now=_FX_NOW)
        finally:
            await fx.settle_refresh()
    assert time.monotonic() - started < 1
    assert pf["month_spent"] is None
    assert pf["month_spent_by_currency"] == {"JPY": 1000.0, "CNY": 298.0}
    assert pf["fx"]["ok"] is False
    assert pf["fx"]["loading"] is True
    assert pf["fx"]["state"] == "loading"
    assert pf["fx"]["note"] == "正在获取最新汇率，暂按币种分开显示"
    assert "取不到" not in pf["fx"]["note"]
    assert "按币种分开" in pf["fx"]["note"]


def _usd_quote_without_cny() -> fx.FxQuote:
    return fx.FxQuote(
        rates_to_jpy={"JPY": 1.0, "USD": 150.0, "EUR": 176.0},
        fetched_at=_FX_NOW,
        rate_date="2026-11-14",
        source_label="欧洲央行",
    )


@pytest.mark.asyncio(loop_scope="session")
async def test_ledger_keeps_the_last_rate_while_refreshing(pool, clean, settings, monkeypatch):
    """缓存过期或进程刚起来时，有上一份牌价就继续折，并写明取值时间。

    一份都没有且正在取：说正在获取。真正失败进入冷却、又没有牌价：才说取不到。
    两种情况下预算余量都跟支出用同一口径。作废的取数不能把旧牌价写回缓存。
    """
    from hakoniwa.seal import Sealer

    sealer = Sealer(settings.seal_key.get_secret_value())
    today = date.today()
    real_fetch = fx._fetch

    def feed(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={
            "amount": 1.0,
            "base": "EUR",
            "date": "2026-11-13",
            "rates": {"JPY": "215", "CNY": "10"},
        })

    async def slow(_now, _transport):
        await asyncio.sleep(5)
        raise fx.FxUnavailable("汇率暂时取不到")

    async def boom(_now, _transport):
        raise fx.FxUnavailable("汇率暂时取不到")

    fx.bind_pool(pool)
    try:
        async with pool.acquire() as conn:
            await conn.execute(
                """INSERT INTO budgets (category, owner, currency, monthly_limit, created_by)
                   VALUES ('餐饮', '个人', 'JPY', 100000, 'test')"""
            )
            await conn.execute(
                """INSERT INTO transactions (on_date, direction, amount, currency, category, merchant, owner, created_by) VALUES
                   ($1, '支出', 69844, 'JPY', '数码', '数码店', '个人', 'test'),
                   ($1, '支出', 298, 'CNY', '其他', '企业微信认证', '个人', 'test')""",
                today,
            )

            monkeypatch.setattr(fx, "_fetch", boom)
            with pytest.raises(fx.FxUnavailable):
                await fx.latest_quote(now=_FX_NOW, allow_stale=False, force=True)
            cooled = await observatory._build_personal_finance(conn, sealer, today, now=_FX_NOW)
            assert cooled["month_spent"] is None
            assert cooled["fx"]["loading"] is False
            assert cooled["fx"]["note"] == "汇率暂时取不到，按币种分开"
            assert cooled["budget_remaining"] == 30156.0
            assert cooled["budget_remaining"] != 29858.0
            await fx.settle_refresh()

            monkeypatch.setattr(fx, "_fetch", real_fetch)
            await fx.latest_quote(now=_FX_NOW, transport=httpx.MockTransport(feed))
            stored = await conn.fetchval("SELECT value FROM settings WHERE key='fx.last_quote'")
            assert stored and "CNY" in stored

            monkeypatch.setattr(fx, "_fetch", slow)
            later = _FX_NOW + timedelta(hours=6, seconds=1)
            started = time.monotonic()
            try:
                held = await observatory._build_personal_finance(conn, sealer, today, now=later)
                assert fx.refresh_in_flight()
            finally:
                await fx.settle_refresh()
            assert time.monotonic() - started < 1
            assert held["month_spent"] == 76251.0
            assert held["budget_remaining"] == 23749.0
            assert held["month_spent"] + held["budget_remaining"] == held["budget_total"]
            assert held["fx"]["ok"] is True
            assert held["fx"]["loading"] is False
            assert "取不到" not in held["fx"]["note"]
            assert held["fx"]["fetched_label"] == "今天 03:20"
            assert held["fx"]["rate_date"] == "2026-11-13"

            monkeypatch.setattr(fx, "_fetch", real_fetch)
            await fx.latest_quote(now=_FX_NOW, transport=httpx.MockTransport(feed))
            monkeypatch.setattr(fx, "_fetch", boom)
            await fx.latest_quote(now=later, allow_stale=True)
            failed_refresh = await observatory._build_personal_finance(conn, sealer, today, now=later)
            assert failed_refresh["month_spent"] == 76251.0
            assert failed_refresh["budget_remaining"] == 23749.0
            assert failed_refresh["fx"]["stale"] is True
            assert failed_refresh["fx"]["loading"] is False
            assert "最近一次" in failed_refresh["fx"]["note"]
            assert failed_refresh["fx"]["fetched_label"] == "今天 03:20"

            await fx.settle_refresh()
            monkeypatch.setattr(fx, "_fetch", slow)
            cold_now = _FX_NOW + timedelta(hours=7)
            try:
                cold = await observatory._build_personal_finance(conn, sealer, today, now=cold_now)
                assert fx.refresh_in_flight()
            finally:
                await fx.settle_refresh()
            assert cold["month_spent"] == 76251.0
            assert cold["budget_remaining"] == 23749.0
            assert cold["month_spent"] + cold["budget_remaining"] == cold["budget_total"]
            assert cold["fx"]["ok"] is True
            assert "取不到" not in cold["fx"]["note"]
            assert cold["fx"]["fetched_label"] == "今天 03:20"

            # 取数还没返回时缓存被清掉：这份结果不能再装回去。
            monkeypatch.setattr(fx, "_fetch", real_fetch)
            await fx.latest_quote(now=_FX_NOW, transport=httpx.MockTransport(feed))
            gate = {"go": False}

            async def late(_now, _transport):
                while not gate["go"]:
                    await asyncio.sleep(0)
                return await real_fetch(_now, httpx.MockTransport(feed))

            monkeypatch.setattr(fx, "_fetch", late)
            pending = asyncio.create_task(fx.latest_quote(now=cold_now, force=True, allow_stale=False))
            await asyncio.sleep(0)
            fx.invalidate_cache()
            gate["go"] = True
            with pytest.raises(fx.FxUnavailable):
                await pending
            assert fx.cached_quote(cold_now) is None
    finally:
        fx.bind_pool(None)
        await fx.settle_refresh()


@pytest.mark.asyncio(loop_scope="session")
async def test_cny_spend_is_not_yen_when_only_the_subscription_converts(pool, clean, settings, tmp_path):
    """本月只有 298 人民币、预算 10 万日元、人民币没牌价，但 10 美元订阅按 150 折成了日元。

    全局 fx.ok 只说明订阅折成了日元。支出不能是 298 日元，余量也不能是 100000-298。
    同一份后端结果交给个人生活账页面：支出标人民币，余量写尚未折算，占比不出现。
    流水原币种、煤炉经营台保持不动。
    """
    import subprocess

    from hakoniwa.seal import Sealer

    sealer = Sealer(settings.seal_key.get_secret_value())
    today = date.today()
    async with pool.acquire() as conn:
        await conn.execute(
            """INSERT INTO budgets (category, owner, currency, monthly_limit, created_by)
               VALUES ('餐饮', '个人', 'JPY', 100000, 'test')"""
        )
        await conn.execute(
            """INSERT INTO transactions (on_date, direction, amount, currency, category, merchant, owner, created_by) VALUES
               ($1, '支出', 298, 'CNY', '其他', '企业微信认证', '个人', 'test'),
               ($1, '收入', 50000, 'JPY', '收入', 'メルカリ売上', '公司', 'test')""",
            today,
        )
        await conn.execute(
            """INSERT INTO manual_subscriptions (service, plan, amount, currency, period, next_renewal, owner, active)
               VALUES ('Extra', '月付', 10, 'USD', 'month', $1, '个人', true)""",
            today,
        )
        pf = await observatory._build_personal_finance(
            conn, sealer, today, quote=_usd_quote_without_cny(), now=_FX_NOW,
        )
        stored = await conn.fetchrow(
            """SELECT amount, currency, owner FROM transactions
               WHERE owner = '个人' AND direction = '支出'"""
        )
        mercari = await observatory._build_mercari_studio(conn, today)

    assert pf["month_spent_in_jpy"] is False
    assert pf["month_spent_folded"] is False
    assert pf["month_spent"] is None
    assert pf["currency"] == "CNY"
    assert pf["month_spent_by_currency"] == {"CNY": 298.0}
    assert pf["budget_by_currency"] == {"JPY": 100000.0}
    assert pf["budget_remaining"] is None
    assert pf["budget_remaining_by_currency"] == {"JPY": 100000.0}
    assert pf["expense_note"] == "人民币支出尚未折算，没有算进日元预算"
    assert pf["fx"]["ok"] is True
    assert pf["fx"]["note"] == "美元按今天的公开中间价折成日元"
    assert "人民币" not in pf["fx"]["note"]
    assert pf["upcoming_subscriptions_total"] == 1500.0
    assert pf["upcoming_subscriptions_by_currency"] == {"JPY": 1500.0}
    sub = pf["subscriptions"][0]
    assert sub["currency"] == "USD" and sub["monthly"] == 10.0 and sub["monthly_jpy"] == 1500.0
    other = pf["categories"][0]
    assert other["name"] == "其他" and other["currency"] == "CNY" and other["amount"] == 298.0
    day = next(d for d in pf["daily_series"] if d["date"] == today.isoformat())
    assert day["amounts"] == {"CNY": 298.0}
    assert "298 人民币" in day["label"] and "¥298" not in day["label"] and "日元" not in day["label"]
    assert 99702.0 not in set(_walk_numbers(pf))
    assert stored["currency"] == "CNY" and float(stored["amount"]) == 298.0 and stored["owner"] == "个人"
    assert mercari["currency"] == "JPY"
    assert mercari["received_30d"] == 50000.0
    assert 298.0 not in set(_walk_numbers(mercari["daily_series"]))

    payload = tmp_path / "personal-finance.json"
    payload.write_text(json.dumps(pf, ensure_ascii=False, default=str), encoding="utf-8")
    env = os.environ.copy()
    env["LEDGER_BACKEND_PAYLOAD"] = str(payload)
    script = Path(__file__).parent / "test_space_ledger_currencies.mjs"
    rendered = subprocess.run(
        ["node", "--test", str(script)],
        capture_output=True, text=True, timeout=60, env=env,
    )
    assert rendered.returncode == 0, rendered.stdout[-2000:] + rendered.stderr[-2000:]


@pytest.mark.asyncio(loop_scope="session")
async def test_undated_subscriptions_stay_out_of_scheduled_total(pool, clean, settings):
    """在订但没写下次扣款日的，不进那笔看起来已经排好期的日元总额。

    有日期的三笔合计 ¥79,045。So-net ¥8,470 和 420 人民币即使有牌价也不折进去。
    响应另列这两笔的原币金额。已停的不进在订合计，也不算「没写下次扣款」。
    """
    from hakoniwa import cellar
    from hakoniwa.seal import Sealer

    sealer = Sealer(settings.seal_key.get_secret_value())
    today = date(2026, 11, 24)
    quote = fx.FxQuote(
        rates_to_jpy={"JPY": 1.0, "CNY": _CNY_TO_JPY},
        fetched_at=_FX_NOW,
        rate_date="2026-11-14",
        source_label="欧洲央行",
    )
    async with pool.acquire() as conn:
        await conn.execute(
            """INSERT INTO manual_subscriptions (service, plan, amount, currency, period, next_renewal, owner, active) VALUES
               ('房租', '', 73440, 'JPY', 'month', $1, '个人', true),
               ('Paidy', '甲', 4994, 'JPY', 'month', $1, '个人', true),
               ('Paidy', '乙', 611, 'JPY', 'month', $1, '个人', true),
               ('So-net', '网费', 8470, 'JPY', 'month', NULL, '个人', true),
               ('谷歌 20X Ultra', '', 420, 'CNY', 'month', NULL, '个人', true),
               ('Google One', '', 250, 'JPY', 'month', NULL, '个人', false)""",
            date(2026, 11, 27),
        )
        pf = await observatory._build_personal_finance(conn, sealer, today, quote=quote, now=_FX_NOW)
        sheet = await cellar.get_cellar_sheet(conn, sealer, kind="personal_finance", ident="subscriptions")

    assert pf["upcoming_subscriptions_total"] == 79045.0
    assert pf["upcoming_subscriptions_by_currency"] == {"JPY": 79045.0}
    assert pf["upcoming_subscriptions_total"] != 79045.0 + 8470.0
    assert pf["upcoming_subscriptions_total"] != 79045.0 + 8470.0 + 420 * _CNY_TO_JPY
    undated = {(u["service"], u["currency"], u["amount"], u["monthly"]) for u in pf["undated_subscriptions"]}
    assert undated == {("So-net", "JPY", 8470.0, 8470.0), ("谷歌 20X Ultra", "CNY", 420.0, 420.0)}
    assert all(u["service"] != "Google One" for u in pf["undated_subscriptions"])
    by_service = {s["service"]: s for s in pf["subscriptions"]}
    assert by_service["房租"]["next_renewal"] == "2026-11-27"
    assert by_service["谷歌 20X Ultra"]["next_renewal"] is None
    assert by_service["谷歌 20X Ultra"]["monthly_jpy"] is None
    assert by_service["谷歌 20X Ultra"]["currency"] == "CNY"
    assert "Google One" not in by_service
    by_title = {}
    for it in sheet["items"]:
        by_title.setdefault(it["title"], []).append(it["subtitle"])
    assert any("没写下次扣款" in s for s in by_title["So-net"])
    assert any("没写下次扣款" in s for s in by_title["谷歌 20X Ultra"])
    assert all("下次 11/27" in s and "没写下次扣款" not in s for s in by_title["房租"] + by_title["Paidy"])
    assert any("已停" in s and "没写下次扣款" not in s for s in by_title["Google One"])


def test_browser_hours_are_not_deep_work() -> None:
    """11-14 总亮屏 446 分钟里 444 分钟算成「深度创作」：浏览器算阅读、阅读算深度，而且整小时按用得最多的应用归类。"""
    windows = [(10, {"active_seconds": 3600, "apps": [{"app": "Google Chrome", "active_seconds": 3000}, {"app": "Cursor", "active_seconds": 600}]}),
               (11, {"active_seconds": 1800, "apps": [{"app": "Obsidian", "active_seconds": 1800}]})]
    spectrum, deep, _ = spectrum_from_windows(windows, now_hour=23)
    assert next(b for b in spectrum if b["hour"] == 10)["kind"] == "general"
    assert deep == 40.0                      # Cursor 10 分钟 + Obsidian 30 分钟；Chrome 50 分钟不算


@pytest.mark.asyncio(loop_scope="session")
async def test_economy_cellar_calendar_subscriptions_single_source_of_truth(pool, clean, settings, monkeypatch):
    """经济页汇总、经济页固定订阅明细抽屉与日历页统一走全站单一真源 mail.subscriptions()。

    覆盖：手记订阅（已排期、没写下次扣款、replaces_key 覆盖、已停订、公司归属）+
    邮箱自动识别订阅（已排期日元/外币 TRY & USD、没写下次扣款、被覆盖、被静音、lapsed 已停订）；
    验证 GET /api/observatory/snapshot、GET /api/cellar/sheet?kind=personal_finance&id=subscriptions 与
    GET /api/calendar 三处口径完全一致，并验证转手记覆盖与静音后即时刷新且缓存作废。
    """
    from starlette.testclient import TestClient

    from hakoniwa import clock, http_core, mail, server

    today_d = date(2026, 11, 25)
    now_dt = datetime(2026, 11, 25, 2, 0, tzinfo=UTC)
    rates = {"JPY": 1.0, "CNY": 21.5, "TRY": 4.5, "USD": 150.0}
    quote = fx.FxQuote(
        rates_to_jpy=rates,
        fetched_at=now_dt,
        rate_date="2026-11-25",
        source_label="欧洲央行",
    )

    async def _noop_hydrate() -> None:
        return None

    monkeypatch.setattr(clock, "today", lambda: today_d)
    monkeypatch.setattr(clock, "now", lambda: now_dt)
    monkeypatch.setattr(http_core, "today", lambda: today_d)
    monkeypatch.setattr(server, "today", lambda: today_d)
    monkeypatch.setattr(server, "now", lambda: now_dt)
    monkeypatch.setattr(fx, "cached_quote", lambda *a, **kw: quote)
    monkeypatch.setattr(fx, "hydrate_persisted", _noop_hydrate)

    async with pool.acquire() as conn:
        # 1. 邮箱自动识别订阅（写入 charges）
        await conn.execute(
            """INSERT INTO charges (account, merchant, product, kind, amount, currency, period, charged_on, next_renewal) VALUES
               ('me@example.com', 'povo', '月付流量', 'subscription', 264, 'JPY', 'month', $1, $2),
               ('me@example.com', 'Apple', 'Google 30TB', 'subscription', 2949.99, 'TRY', 'month', $1, $3),
               ('me@example.com', 'xAI', 'SuperGrok Heavy', 'subscription', 891.05, 'USD', 'year', $4, $5),
               ('me@example.com', 'Google Cloud', 'Billing', 'subscription', 300, 'USD', 'none', $6, NULL),
               ('me@example.com', 'OPENAI', 'API Usage', 'subscription', 21490, 'JPY', 'none', $6, NULL),
               ('me@example.com', 'Spotify', 'Individual', 'subscription', 980, 'JPY', 'month', $1, $7),
               ('me@example.com', 'MutedNews', 'Pro', 'subscription', 500, 'JPY', 'month', $1, $8),
               ('me@example.com', 'OldCloud', 'Legacy', 'subscription', 1200, 'JPY', 'month', $9, $10)""",
            date(2026, 11, 5),    # $1
            date(2026, 12, 5),    # $2 povo next_renewal
            date(2026, 12, 10),   # $3 Apple 30TB next_renewal
            date(2025, 12, 15),   # $4 xAI charged_on
            date(2026, 12, 15),   # $5 xAI next_renewal
            date(2026, 11, 20),   # $6 undated charged_on (within 45d)
            date(2026, 12, 1),    # $7 Spotify next_renewal (will be replaced)
            date(2026, 12, 3),    # $8 MutedNews next_renewal (will be muted)
            date(2026, 9, 1),     # $9 OldCloud charged_on (lapsed)
            date(2026, 10, 1),    # $10 OldCloud next_renewal (>10d before today -> lapsed)
        )
        raw_pack = await mail.subscriptions(conn, today_d)
        by_m = {s["merchant"]: s for s in raw_pack["subscriptions"]}
        spotify_key = by_m["Spotify"]["sub_key"]
        muted_key = by_m["MutedNews"]["sub_key"]

        # 2. 静音 MutedNews
        await mail.mute_subscription(conn, {"sub_key": muted_key, "label": "MutedNews", "reason": "误识别"})

        # 3. 手记订阅：含已排期、没写下次扣款、replaces_key 覆盖 Spotify、已停订、公司归属
        await conn.execute(
            """INSERT INTO manual_subscriptions (service, plan, amount, currency, period, next_renewal, owner, replaces_key, active) VALUES
               ('房租', '', 73440, 'JPY', 'month', $1, '个人', '', true),
               ('Paidy', '甲', 4994, 'JPY', 'month', $1, '个人', '', true),
               ('So-net', '网费', 8470, 'JPY', 'month', NULL, '个人', '', true),
               ('谷歌 20X Ultra', '', 420, 'CNY', 'month', NULL, '个人', '', true),
               ('Spotify Family', '家庭组', 1680, 'JPY', 'month', $2, '个人', $3, true),
               ('Google One', '', 250, 'JPY', 'month', NULL, '个人', '', false),
               ('AWS', '公司服务器', 50, 'USD', 'month', $4, '公司', '', true)""",
            date(2026, 11, 27),
            date(2026, 12, 1),
            spotify_key,
            date(2026, 12, 2),
        )

    s = settings.model_copy(update={"dev_owner": True})
    app = server.build_app(s)
    owner_hdrs = {"Cf-Access-Authenticated-User-Email": "owner@example.com"}
    origin_hdrs = {**owner_hdrs, "Origin": s.origin}

    with TestClient(app, client=("127.0.0.1", 5000)) as tc:
        r_obs = tc.get("/api/observatory/snapshot?force=1", headers=owner_hdrs)
        assert r_obs.status_code == 200
        obs = r_obs.json()
        pf = obs["personal_finance"]
        cf = obs["company_finance"]

        r_sheet = tc.get("/api/cellar/sheet?kind=personal_finance&id=subscriptions", headers=owner_hdrs)
        assert r_sheet.status_code == 200
        sheet = r_sheet.json()

        r_cal_nov = tc.get("/api/space/calendar?month=2026-11", headers=owner_hdrs)
        r_cal_dec = tc.get("/api/space/calendar?month=2026-12", headers=owner_hdrs)
        assert r_cal_nov.status_code == 200 and r_cal_dec.status_code == 200
        cal_nov = r_cal_nov.json()
        cal_dec = r_cal_dec.json()

        # 预期活跃个人订阅（10 笔）：
        # 已排期 6 笔：房租(73440 JPY)、Paidy(4994 JPY)、Spotify Family(1680 JPY, 覆盖 Spotify)、
        #             povo(264 JPY)、Apple(2949.99 TRY/月)、xAI(891.05 USD/年 -> 74.25 USD/月)
        # 没写下次扣款 4 笔：So-net(8470 JPY)、谷歌 20X Ultra(420 CNY)、Google Cloud(300 USD)、OPENAI(21490 JPY)
        expected_active_services = {
            "房租", "Paidy", "Spotify Family", "povo", "Apple", "xAI",
            "So-net", "谷歌 20X Ultra", "Google Cloud", "OPENAI",
        }
        expected_undated_services = {"So-net", "谷歌 20X Ultra", "Google Cloud", "OPENAI"}

        pf_services = {it["service"] for it in pf["subscriptions"]}
        pf_undated = {it["service"] for it in pf["undated_subscriptions"]}
        assert pf_services == expected_active_services
        assert pf_undated == expected_undated_services

        # 被覆盖的 Spotify、被静音的 MutedNews、已停订的 OldCloud/Google One、公司的 AWS 都不能混入个人订阅
        for forbidden in ("Spotify", "MutedNews", "OldCloud", "Google One", "AWS"):
            assert forbidden not in pf_services
            assert forbidden not in pf_undated

        # 验证已排期月度日元合计精确包含外币邮箱识别项，不包含任何 undated 项
        # 73440 + 4994 + 1680 + 264 = 80378 JPY
        # 2949.99 * 4.5 = 13274.955 JPY
        # round(891.05 / 12, 2) = 74.25 USD * 150.0 = 11137.5 JPY
        expected_jpy = round(80378.0 + 2949.99 * 4.5 + 74.25 * 150.0, 2)
        assert pf["upcoming_subscriptions_total"] == expected_jpy
        assert pf["subscriptions_jpy"] == expected_jpy
        assert pf["upcoming_subscriptions_by_currency"] == {"JPY": expected_jpy}

        # 公司归属独立保持在 company_finance
        assert {it["service"] for it in cf["subscriptions"]} == {"AWS"}
        assert cf["subscriptions_jpy"] == 7500.0

        # 抽屉活跃项与经济页完全一致，并带来源标识、override_draft 与已停订项
        sheet_active = [it for it in sheet["items"] if it["active"]]
        sheet_stopped = [it for it in sheet["items"] if not it["active"]]
        assert {it["title"] for it in sheet_active} == expected_active_services
        assert sheet["active_count"] == len(expected_active_services)
        assert sheet["undated_count"] == len(expected_undated_services)
        assert {it["title"] for it in sheet_stopped} == {"Google One"}

        sheet_by_title = {it["title"]: it for it in sheet_active}
        assert sheet_by_title["房租"]["source"] == "manual" and sheet_by_title["房租"]["source_label"] == "手记"
        assert sheet_by_title["povo"]["source"] == "mail" and sheet_by_title["povo"]["source_label"] == "邮箱识别"
        assert sheet_by_title["povo"]["override_draft"]["replaces_key"] == sheet_by_title["povo"]["sub_key"]
        assert sheet_by_title["OPENAI"]["source"] == "mail" and "没写下次扣款" in sheet_by_title["OPENAI"]["subtitle"]

        # 日历页与经济页的未写下次扣款完全一致，且 12 月格子包含邮箱识别续费、不含静音/覆盖/已停项
        cal_undated = {u["service"] for u in cal_nov["undated_subscriptions"]}
        assert cal_undated == expected_undated_services == pf_undated
        dec_sub_titles = [
            m["title"]
            for cell in cal_dec["cells"]
            for m in cell["markers"]
            if m["kind"] == "subscription"
        ]
        assert any("povo" in t for t in dec_sub_titles)
        assert any("Apple" in t for t in dec_sub_titles)
        assert any("xAI" in t for t in dec_sub_titles)
        assert any("Spotify Family" in t for t in dec_sub_titles)
        assert not any("MutedNews" in t or "OldCloud" in t for t in dec_sub_titles)

        # 4. 交互闭环 A：用抽屉的 override_draft 一键转手记覆盖 povo（改金额 264 -> 300）
        draft = {**sheet_by_title["povo"]["override_draft"], "amount": 300, "next_renewal": "2026-12-06"}
        draft.pop("collection", None)
        r_override = tc.post("/api/c/manual_subscriptions", json=draft, headers=origin_hdrs)
        assert r_override.status_code == 200, r_override.text

        # 不传 force=1 也应立即看到最新结果（缓存已自动失效），且 povo 转为手记不重复、总计 +36 日元
        pf_after_override = tc.get("/api/observatory/snapshot", headers=owner_hdrs).json()["personal_finance"]
        povo_items = [it for it in pf_after_override["subscriptions"] if it["service"] == "povo"]
        assert len(povo_items) == 1 and povo_items[0]["source"] == "manual" and povo_items[0]["amount"] == 300.0
        assert pf_after_override["subscriptions_jpy"] == round(expected_jpy + 36.0, 2)

        # 5. 交互闭环 B：对邮箱识别项 OPENAI 调用 /api/subscriptions/mute 静音
        r_mute = tc.post(
            "/api/subscriptions/mute",
            json={"sub_key": sheet_by_title["OPENAI"]["sub_key"], "label": "OPENAI"},
            headers=origin_hdrs,
        )
        assert r_mute.status_code == 200, r_mute.text

        pf_after_mute = tc.get("/api/observatory/snapshot", headers=owner_hdrs).json()["personal_finance"]
        sheet_after_mute = tc.get("/api/cellar/sheet?kind=personal_finance&id=subscriptions", headers=owner_hdrs).json()
        cal_after_mute = tc.get("/api/space/calendar?month=2026-11", headers=owner_hdrs).json()
        remaining_undated = {"So-net", "谷歌 20X Ultra", "Google Cloud"}
        assert {u["service"] for u in pf_after_mute["undated_subscriptions"]} == remaining_undated
        assert {u["service"] for u in cal_after_mute["undated_subscriptions"]} == remaining_undated
        assert sheet_after_mute["undated_count"] == 3
        assert all(it["title"] != "OPENAI" for it in sheet_after_mute["items"])


def test_space_economy_subscriptions_browser_behavior():
    import subprocess
    script = Path(__file__).parent / "space_economy_subscriptions_behavior.mjs"
    r = subprocess.run(["node", str(script)], capture_output=True, text=True, timeout=90)
    assert r.returncode == 0, (r.stdout + r.stderr)[-4000:]


@pytest.mark.asyncio(loop_scope="session")
async def test_business_book_cellar_drilldown_matches_shop_orders_and_income_summary(pool, clean, settings):
    """合伙卡牌 / 自营生意钻取核验单必须与经济页每日实收图共用 shop_orders 口径，且纯收入流水不再假报「支出合计 ¥0」。"""
    from hakoniwa import cellar, shop
    from hakoniwa.seal import Sealer

    sealer = Sealer(settings.seal_key.get_secret_value())
    today = date(2026, 12, 1)
    async with pool.acquire() as conn:
        await conn.execute(
            """INSERT INTO shop_orders(source, ext_id, marketplace, item_id, title, sold_on, gross_jpy, net_jpy, cost_fen, membership)
               VALUES
                 ('yahoo_mail_ledger', 'y:1201', 'Yahoo!フリマ', 'z1201', '自营当日完结单', $1, 9500, 8866, NULL, 'own'),
                 ('mercari_system', 'm:1126', 'メルカリ', 'm1126', '自营1126实收单', $2, 3500, 2950, 5000, 'own'),
                 ('mercari_system', 'm:1130a', 'メルカリ', 'm1130a', '合伙卡牌已结算', $3, 2999, 2550, 7500, 'shared'),
                 ('mercari_system', 'm:1130b', 'Yahoo!フリマ', 'z1130b', '合伙卡牌待结算', $3, 4500, NULL, NULL, 'shared')""",
            date(2026, 12, 1),
            date(2026, 11, 26),
            date(2026, 11, 30),
        )
        # 11/26 流水表里有错位的收入（9500）与一笔真实支出（500）；12/01 在流水表里没有记录
        await conn.execute(
            """INSERT INTO transactions(on_date, direction, amount, currency, category, merchant, owner, book, book_by, source, ext_id, note, created_by)
               VALUES
                 ($1, '收入', 9500, 'JPY', '收入', 'Yahoo!フリマ：错位流水', '公司', '自营生意', 'rule', 'mercari_system', 'mrm:z9999', '', 'test'),
                 ($1, '支出', 500, 'JPY', '公司经营', '便利店寄件', '公司', '自营生意', 'manual', 'manual', '', '', 'test'),
                 ($2, '收入', 2550, 'JPY', '收入', 'メルカリ：合伙卡牌已结算', '公司', '合伙卡牌', 'rule', 'mercari_system', 'm:1130a', '', 'test')""",
            date(2026, 11, 26),
            date(2026, 11, 30),
        )

        summary = await shop.digest(conn, today - timedelta(days=29), today, sealer=sealer)
        own_book = await observatory._build_business_book(conn, today, "自营生意", summary, sealer=sealer)
        partner_book = await observatory._build_business_book(conn, today, "合伙卡牌", summary, sealer=sealer)

        pt_1201 = next(p for p in own_book["series"] if p["date"] == "2026-12-01")
        assert pt_1201["revenue"] == 8866.0 and pt_1201["count"] == 1

        # 1. 按日钻取 12/01：必须返回 shop_orders 里那笔 ¥8,866，不再是 0 笔 / 支出合计 ¥0
        sheet_1201 = await cellar.get_cellar_sheet(conn, sealer, kind="book_own", ident="2026-12-01", today_d=today)
        assert sheet_1201 is not None
        assert len(sheet_1201["items"]) == 1
        assert sheet_1201["items"][0]["amount"] == 8866.0 and sheet_1201["items"][0]["signed"] is True
        fields_1201 = {f["label"]: f["value"] for f in sheet_1201["fields"]}
        assert fields_1201["成交单数"] == "1 单"
        assert fields_1201["实收合计"] == "¥8,866"
        assert "支出合计" not in fields_1201

        # 2. 按日钻取 11/26：实收按 shop_orders 计 ¥2,950（不混入流水表错位收入 9500），并附上当日支出 ¥500
        sheet_1126 = await cellar.get_cellar_sheet(conn, sealer, kind="book_own", ident="2026-11-26", today_d=today)
        assert sheet_1126 is not None
        fields_1126 = {f["label"]: f["value"] for f in sheet_1126["fields"]}
        assert fields_1126["成交单数"] == "1 单"
        assert fields_1126["实收合计"] == "¥2,950"
        assert fields_1126["当日支出"] == "¥500"
        assert len(sheet_1126["items"]) == 2
        assert sheet_1126["items"][0]["amount"] == 2950.0
        assert sheet_1126["items"][1]["amount"] == -500.0 and sheet_1126["items"][1]["record"]["merchant"] == "便利店寄件"

        # 3. 近 30 日实收钻取：按账本物理隔离，总额与经济页 KPI 完全一致
        own_30d = await cellar.get_cellar_sheet(conn, sealer, kind="book_own", ident="orders-30d", today_d=today)
        partner_30d = await cellar.get_cellar_sheet(conn, sealer, kind="book_partner", ident="orders-30d", today_d=today)
        assert own_30d is not None and partner_30d is not None
        assert own_book["received_30d"] == 11816.0 and own_book["orders_30d"] == 2
        assert {f["label"]: f["value"] for f in own_30d["fields"]}["实收合计"] == "¥11,816"
        assert {f["label"]: f["value"] for f in own_30d["fields"]}["成交单数"] == "2 单"
        assert partner_book["received_30d"] == 7050.0 and partner_book["orders_30d"] == 2
        assert {f["label"]: f["value"] for f in partner_30d["fields"]}["实收合计"] == "¥7,050"
        assert {f["label"]: f["value"] for f in partner_30d["fields"]}["成交单数"] == "2 单"

        # 4. 近期流水（transactions）含收入时如实显示收入合计，不再对纯收入列表显示「支出合计 ¥0」
        partner_recent = await cellar.get_cellar_sheet(conn, sealer, kind="book_partner", ident="recent", today_d=today)
        assert partner_recent is not None
        p_fields = {f["label"]: f["value"] for f in partner_recent["fields"]}
        assert p_fields["收入合计"] == "¥2,550"
        assert "支出合计" not in p_fields
        assert "收入合计 ¥2,550" in partner_recent["summary"]

        own_recent = await cellar.get_cellar_sheet(conn, sealer, kind="book_own", ident="recent", today_d=today)
        assert own_recent is not None
        o_fields = {f["label"]: f["value"] for f in own_recent["fields"]}
        assert o_fields["收入合计"] == "¥9,500"
        assert o_fields["支出合计"] == "¥500"


@pytest.mark.asyncio(loop_scope="session")
async def test_business_drilldown_totals_include_rows_outside_display_limits(pool, clean, settings):
    from hakoniwa import cellar
    from hakoniwa.seal import Sealer

    sealer = Sealer(settings.seal_key.get_secret_value())
    today = date(2026, 12, 1)
    async with pool.acquire() as conn:
        await conn.execute(
            """INSERT INTO shop_orders(source, ext_id, title, sold_on, gross_jpy, net_jpy, membership)
               SELECT 'test', 'order-' || i, '成交单', $1, 300, CASE WHEN i > 1 THEN 200 END, 'own'
               FROM generate_series(1, 101) AS g(i) ORDER BY i""", today)
        await conn.execute(
            """INSERT INTO transactions(on_date, direction, amount, currency, owner, book, merchant, void_reason, created_by)
               SELECT $1, '支出', i, 'JPY', '公司', '自营生意', '进货', CASE WHEN i = 51 THEN '退货' ELSE '' END, 'test'
               FROM generate_series(1, 51) AS g(i) ORDER BY i""", today)
        chart = await observatory._build_business_book(conn, today, "自营生意", {})
        point = chart["series"][-1]
        sheet = await cellar.get_cellar_sheet(conn, sealer, kind=point["ref"]["kind"], ident=point["ref"]["id"], today_d=today)

    assert (point["count"], point["revenue"], chart["spent_30d"]) == (101, 20300, 1275)
    fields = {field["label"]: field["value"] for field in sheet["fields"]}
    assert fields["成交单数"] == "101 单" and fields["实收合计"] == "¥20,300" and fields["当日支出"] == "¥1,275"
    assert len(sheet["items"]) == 150
    assert "100" in sheet["subtitle"] and "50" in sheet["subtitle"] and "51" in sheet["subtitle"]


@pytest.mark.asyncio(loop_scope="session")
async def test_batch1_cellar_search_empty_tabs_daigou_butler_and_expense30d(pool, clean, settings):
    """回归：空关键词筛选对话/日程/生活有结果；代购账本可钻取不 404；butler_item 可钻取；expense30d 按全量统计不截断。"""
    from hakoniwa import cellar, plain_chat
    from hakoniwa.seal import Sealer

    sealer = Sealer(settings.seal_key.get_secret_value())
    today = date(2026, 12, 1)
    async with pool.acquire() as conn:
        tid = await plain_chat.her_thread(conn, sealer)
        await plain_chat.post_from_her(conn, sealer, text="今天想把箱庭的假开关清干净", thread_id=tid)
        await conn.execute(
            """INSERT INTO calendar_events(id, account, calendar_id, event_id, status, summary, start_at, end_at, all_day, source_kind)
               VALUES ('local/ev-empty-q', 'local', 'local', 'ev-empty-q', 'confirmed', $1, $2, $3, false, 'local')""",
            sealer.seal("下北泽排练"),
            datetime(2026, 12, 1, 14, 0, tzinfo=observatory.JST),
            datetime(2026, 12, 1, 15, 0, tzinfo=observatory.JST),
        )
        b_id = await conn.fetchval(
            """INSERT INTO butler_items(key, mode, kind, title, why, status)
               VALUES ('todo:ship-stand', 'suggested', '待办', $1, $2, 'open') RETURNING id""",
            sealer.seal("寄出亚克力立牌"),
            sealer.seal("买家下午刚下单，明天中午寄出刚好"),
        )
        dg_id = await conn.fetchval(
            """INSERT INTO transactions(on_date, direction, amount, currency, category, merchant, owner, book, book_by, source, created_by)
               VALUES ($1, '支出', 3200, 'JPY', '其他', 'Animate代购', '个人', '代购', 'manual', 'manual', 'test') RETURNING id""",
            today,
        )
        await conn.execute(
            """INSERT INTO manual_subscriptions(service, plan, amount, currency, period, next_renewal, owner, active)
               VALUES ('公司测试订阅', 'Pro', 5000, 'JPY', 'month', $1, '公司', true),
                      ('个人测试订阅', 'Plus', 1000, 'JPY', 'month', $1, '个人', true)""",
            today,
        )
        # 插入 125 笔近 30 日自营支出，验证 expense30d 真实总额超过 LIMIT 120
        await conn.execute(
            """INSERT INTO transactions(on_date, direction, amount, currency, category, merchant, owner, book, book_by, source, created_by)
               SELECT $1, '支出', 100, 'JPY', '公司经营', '批发商' || i, '公司', '自营生意', 'manual', 'manual', 'test'
               FROM generate_series(1, 125) AS g(i)""",
            today,
        )
        await conn.execute(
            """INSERT INTO transactions(on_date, direction, amount, currency, category, merchant, owner, book, book_by, source, created_by)
               VALUES ($1, '支出', 50, 'USD', '公司经营', '海外进货', '公司', '自营生意', 'manual', 'manual', 'test'),
                      ($1, '收入', 500, 'JPY', '收入', 'メルカリ退款', '公司', '自营生意', 'rule', 'mail', 'test')""",
            today,
        )

        chat_res = await cellar.search_cellar(conn, sealer, query="", kind="chat")
        assert len(chat_res["items"]) >= 1
        cal_res = await cellar.search_cellar(conn, sealer, query="", kind="calendar")
        assert len(cal_res["items"]) >= 1

        dg_res = await cellar.search_cellar(conn, sealer, query="Animate代购")
        dg_hit = next(it for it in dg_res["items"] if it["id"] == str(dg_id))
        assert dg_hit["kind"] == "daigou"
        dg_sheet = await cellar.get_cellar_sheet(conn, sealer, kind=dg_hit["kind"], ident=dg_hit["id"], today_d=today)
        assert dg_sheet is not None and dg_sheet["title"]

        b_sheet = await cellar.get_cellar_sheet(conn, sealer, kind="butler_item", ident=str(b_id), today_d=today)
        assert b_sheet is not None and "寄出亚克力立牌" in b_sheet["title"]

        pf_sub_res = await cellar.search_cellar(conn, sealer, query="测试订阅", kind="personal_finance")
        titles = [it["title"] for it in pf_sub_res["items"]]
        assert any("个人测试订阅" in t for t in titles)
        assert not any("公司测试订阅" in t for t in titles)

        exp_sheet = await cellar.get_cellar_sheet(conn, sealer, kind="book_own", ident="expense30d", today_d=today)
        assert exp_sheet is not None
        assert len(exp_sheet["items"]) == 100
        assert "126 笔" in exp_sheet["subtitle"] and "下示最近 100 笔" in exp_sheet["subtitle"]
        exp_fields = {f["label"]: f["value"] for f in exp_sheet["fields"]}
        assert "12,500" in exp_fields["支出合计"] and "50 美元" in exp_fields["支出合计"]

        own_book = await observatory._build_business_book(conn, today, "自营生意", {})
        assert own_book["spent_30d"] == 12000.0  # 12500 - 500 退款
        assert any("非日元支出" in g for g in own_book["gaps"])


@pytest.mark.asyncio(loop_scope="session")
async def test_projects_momentum_alias_awaiting_and_honest_idle_label(pool, clean, settings):
    """回归：工坊别名「煤炉管家」的待点头数归到同一项目卡；无动态项目不再编「在护航」。"""
    from hakoniwa import t3_dispatch
    from hakoniwa.seal import Sealer

    sealer = Sealer(settings.seal_key.get_secret_value())
    today = date(2026, 12, 1)
    async with pool.acquire() as conn:
        await t3_dispatch.handle_dev_report_payload(
            conn,
            {"kind": "dev_deliverable", "event_id": "evt-alias-mercari-1", "project": "煤炉管家", "title": "修对账",
             "summary": "改好了", "branch": "wt/alias-1", "head_sha": "a" * 40, "base_sha": "b" * 40,
             "coder_hand": "agy", "touches_ui": False, "test_passed": 3, "test_failed": 0, "test_skipped": 0,
             "files_changed": ["a.py"]},
            sealer=sealer, loop_client=None,
        )
        await conn.execute("UPDATE dev_deliverables SET state='ready' WHERE event_id='evt-alias-mercari-1'")
        board = await observatory._build_projects_momentum(conn, sealer, today)
        by_name = {r["name"]: r for r in board}
        mercari_row = by_name.get("Mercari补货与经营系统") or by_name.get("煤炉管家")
        assert mercari_row is not None and mercari_row["awaiting_count"] == 1
        assert all(r["status_label"] != "在护航" for r in board)


@pytest.mark.asyncio
async def test_projects_momentum_no_fake_8_no_fake_today_no_contradiction_and_merges_t3(monkeypatch):
    """回归（任务 3）：年轮截断 8 改 8+、不吃 project_digests 假今天更新、消除近期在推进与无新进展矛盾、并入活跃 T3 手动会话。"""
    from unittest.mock import AsyncMock
    from hakoniwa import project_pulse, t3_dispatch

    today_d = date(2026, 12, 1)
    now_utc = datetime(2026, 12, 1, 7, 0, tzinfo=UTC)  # JST 16:00
    old_12d = datetime(2026, 11, 19, 3, 0, tzinfo=UTC)

    conn = AsyncMock()
    conn.fetchval.return_value = True  # public.t3_threads 存在
    conn.fetch.side_effect = [
        # 1. project_digests（全部今天被定时任务批量回写 updated_at）
        [
            {"project": "中国代行网站", "status": "active", "stage_summary": "最近没有新进展，仍停在规划阶段", "updated_at": now_utc},
            {"project": "Buyna", "status": "active", "stage_summary": "官网架构稳定", "updated_at": now_utc},
            {"project": "年轮", "status": "active", "stage_summary": "共同记忆正常运行", "updated_at": now_utc},
        ],
        # 2. project_repos
        [{"project": "Buyna", "repo_path": "/srv/buyna", "updated_at": now_utc}],
        # 3. dev_daily_rows
        [],
        # 4. dev_meta_rows
        [],
        # 5. goal_rows
        [],
        # 6. t3_threads（音栖有一条开在随手对话里的活跃手动会话）
        [
            {
                "project": "随手对话",
                "title_sealed": "音栖 网易云歌词同步与缓存优化",
                "branch": "feat/lyric",
                "worktree_path": "/path/to/user/.t3/scratch/2026-12-01-a",
                "status": "running",
                "updated_at": now_utc,
            },
        ],
    ]
    monkeypatch.setattr(t3_dispatch, "awaiting_by_project", AsyncMock(return_value={}))
    monkeypatch.setattr(project_pulse, "fetch", AsyncMock(return_value={
        "ok": True,
        "sampled_at": now_utc.isoformat(),
        "projects": [
            {
                "project": "年轮",
                "status": "active",
                "last_activity_at": now_utc.isoformat(),
                "open_next": [{"id": i, "text": f"待办 {i}"} for i in range(8)],
                "recent_arcs": [{"id": i, "at": "2026-11-30T10:00:00+09:00", "user_said": f"轮次 {i}"} for i in range(8)],
                "recent_verified": [],
                "open_failures": [],
            },
            {
                "project": "中国代行网站",
                "status": "active",
                "last_activity_at": old_12d.isoformat(),
                "open_next": [],
                "recent_arcs": [{"id": 1, "at": old_12d.isoformat(), "user_said": "旧规划讨论"}],
                "recent_verified": [],
                "open_failures": [],
            },
        ],
    }))

    rows = await observatory._build_projects_momentum(conn, None, today_d)
    by_name = {r["name"]: r for r in rows}

    # 1) 年轮命中截断上限 8 -> 显示 8+ 项待推进 / 近期 8+ 轮对话
    nr = by_name["年轮"]
    assert nr["status_label"] == "8+ 项待推进"
    assert nr["activity_label"] == "近期 8+ 轮对话"
    assert nr["open_next_capped"] is True and nr["recent_arcs_capped"] is True

    # 2) 中国代行网站 7 天无真实进展且摘要写「没有新进展 / 停在规划」-> 降为静置中，时间按 12 天前旧 arc 算，绝不显示「今天更新」或「近期在推进」
    cn = by_name["中国代行网站"]
    assert cn["status_label"] in ("静置中", "待恢复")
    assert cn["status_label"] != "近期在推进"
    assert cn["activity_label"] == "12 天前更新"

    # 3) Buyna 只有 project_digests / project_repos 的今天回写时间 -> 不冒充「今天更新」
    bn = by_name["Buyna"]
    assert bn["updated_at"] is None
    assert bn["activity_label"] == "暂无近期记录"

    # 4) 音栖通过 T3 手动会话反推自动浮现，带真实 7 日脉搏与工坊进行中展示
    yq = by_name["音栖"]
    assert yq["t3_active_count"] == 1
    assert yq["t3_sessions_7d"] == 1
    assert yq["series"][-1] == 1
    assert "工坊" in yq["status_label"] and "进行中" in yq["status_label"]
