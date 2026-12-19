"""摆台面的材料包（2026-11-12）。

虹夏前三版台面摆的全是邮件推来的事：她一次能拿到的只有待定事项、笔记、心事和项目摘要。
用户要的是「一个比我厉害的人 去指导我怎么去工作学习生活」——日程、截止、作息、目标、他说过的话得先摆到她眼前。
材料包只给事实，不下结论；一块取不到只标那一块，不拖累其余。"""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from types import SimpleNamespace

import pytest

from hakoniwa import desk_pack, gcal, living_desk
from hakoniwa import words
from hakoniwa.seal import Sealer

NOW = datetime(2026, 11, 12, 9, 20, tzinfo=UTC)   # 东京 18:20，周四
TODAY = date(2026, 11, 12)
SECTIONS = ("calendar", "goals", "deadlines", "rhythm", "said", "understanding", "waiting", "projects", "mail_recent", "concerns", "desk_now")


async def _insert_event(conn, sealer, *, occurred_at, payload, kind="activitywatch", source="mac-collector"):
    base = {"source": source, "kind": kind, "title": sealer.seal("屏幕记录"), "payload": sealer.seal(payload), "occurred_at": occurred_at}
    for r in await conn.fetch(
        """SELECT column_name FROM information_schema.columns
           WHERE table_name='events' AND is_nullable='NO' AND column_default IS NULL AND data_type IN ('text', 'character varying')"""):
        base.setdefault(r["column_name"], f"t-pack-{kind}-{occurred_at.hour}")
    names = list(base)
    await conn.execute(f"INSERT INTO events({', '.join(names)}) VALUES ({', '.join(f'${i + 1}' for i in range(len(names)))})", *[base[k] for k in names])


@pytest.mark.asyncio(loop_scope="session")
async def test_pack_gives_her_schedule_deadlines_rhythm_goals_and_his_words(pool, clean, settings):
    sealer = Sealer(settings.seal_key.get_secret_value())
    empty = await desk_pack.build(pool, sealer, now_dt=NOW, today_d=TODAY)
    assert empty["ok"] and empty["now"] == {"date": "2026-11-12", "weekday": "周四", "time": "18:20"}
    assert all(k in empty for k in SECTIONS) and not any(isinstance(empty[k], dict) and "unavailable" in empty[k] for k in SECTIONS)
    assert empty["goals"] == [] and empty["deadlines"] == [] and empty["said"]["today"] == []
    assert "不代表他没有安排" in empty["calendar"]["note"]          # 日历没接时不能读成「今天没事」
    assert empty["rhythm"]["sleep"]["hours"] is None and empty["rhythm"]["before_dawn"] == []
    assert empty["rhythm"]["phone"] is None                           # 手机的记录没同步到：是「不知道」，不是「没用手机」
    assert empty["desk_now"]["curated_by"] == "system"

    async with pool.acquire() as conn:
        gid = await conn.fetchval("INSERT INTO goals(title, why, status, target_date, progress, created_by) VALUES ('修士论文中期发表', '毕业要用', '进行中', $1, 30, 'test') RETURNING id", TODAY + timedelta(days=5))
        await conn.execute("INSERT INTO goal_logs(goal_id, on_date, note, created_by) VALUES ($1, $2, '把实验章改了一遍', 'test')", gid, TODAY - timedelta(days=2))
        await conn.execute("INSERT INTO goals(title, status, target_date, progress, created_by) VALUES ('日语进阶', '进行中', $1, 10, 'test')", TODAY + timedelta(days=90))
        await living_desk.upsert_dossier(conn, sealer, slug="lab-talk", title="研究室发表幻灯片", narrative="周二要讲。", half_step="", due_date=TODAY + timedelta(days=4))
        # 东京今天凌晨 3 点和下午 2 点各有一段屏幕活动
        await _insert_event(conn, sealer, occurred_at=datetime(2026, 11, 11, 18, 0, tzinfo=UTC), payload='{"active_seconds":2400,"apps":[]}')
        await _insert_event(conn, sealer, occurred_at=datetime(2026, 11, 12, 5, 0, tzinfo=UTC), payload='{"active_seconds":3000,"apps":[{"app":"Cursor","active_seconds":2700}]}')
        # 手机：东京昨天下午 3 点 30 分钟、昨晚 11 点 40 分钟，今天清晨 5 点 25 分钟；记录同步到今天 6 点
        for start, end_utc, sec, apps in (
                ("2026-11-11T15:00:00+09:00", datetime(2026, 11, 11, 7, 0, tzinfo=UTC), 1800, '[{"app":"Safari","seconds":1800}]'),
                ("2026-11-11T23:00:00+09:00", datetime(2026, 11, 11, 15, 0, tzinfo=UTC), 2400, '[{"app":"YouTube","seconds":2400}]'),
                ("2026-11-12T05:00:00+09:00", datetime(2026, 11, 11, 21, 0, tzinfo=UTC), 1500, '[{"app":"微信","seconds":900},{"app":"YouTube","seconds":600}]')):
            await _insert_event(conn, sealer, kind="screentime", occurred_at=end_utc,
                                payload='{"host":"iphone","device":"a1","window_start":"%s","active_seconds":%d,"apps":%s}' % (start, sec, apps))

    pack = await desk_pack.build(pool, sealer, now_dt=NOW, today_d=TODAY)
    assert [g["title"] for g in pack["goals"]] == ["修士论文中期发表", "日语进阶"]
    assert pack["goals"][0]["days_left"] == 5
    assert pack["goals"][0]["why"] == "毕业要用" and pack["goals"][0]["recent_logs"] == [{"on": "2026-11-10", "note": "把实验章改了一遍"}]
    assert pack["goals"][1]["why"] is None and pack["goals"][1]["recent_logs"] == []
    due = {(d["source"], d["days_left"]) for d in pack["deadlines"]}
    assert ("目标", 5) in due and ("卷宗", 4) in due and all(d["days_left"] <= 10 for d in pack["deadlines"])   # 九十天后的目标不算近的截止
    assert pack["deadlines"] == sorted(pack["deadlines"], key=lambda d: d["due"])
    assert pack["rhythm"]["before_dawn"] == [3]                                                  # 凌晨 3 点还在屏幕前
    hours = {h["hour"]: h for h in pack["rhythm"]["screen_today"]["active_hours"]}
    assert hours[3]["minutes"] == 40 and hours[14] == {"hour": 14, "minutes": 50, "app": "Cursor"}
    assert pack["rhythm"]["screen_today"]["hours"] == 1.5
    phone = pack["rhythm"]["phone"]
    assert phone["synced_until"] == "今天 06:00"                                                  # 之后的还没同步到
    assert phone["yesterday"] == {"hours": 1.2, "top_apps": [{"app": "YouTube", "minutes": 40}, {"app": "Safari", "minutes": 30}],
                                  "active_hours": [{"hour": 23, "minutes": 40, "app": "YouTube"}]}       # 昨天只列晚上 9 点以后的小时
    assert phone["today"] == {"hours": 0.4, "top_apps": [{"app": "微信", "minutes": 15}, {"app": "YouTube", "minutes": 10}],
                              "active_hours": [{"hour": 5, "minutes": 25, "app": "微信"}], "before_dawn": []}
    assert "live" not in phone                                                                  # 手机没有实时报过：不提这一路

    # 手机自己实时报的：今天 17:50 打开了哔哩哔哩，现在（18:20）还开着
    async with pool.acquire() as conn:
        await _insert_event(conn, sealer, kind="app_switch", source="iphone", occurred_at=datetime(2026, 11, 12, 8, 50, tzinfo=UTC),
                            payload='{"app":"哔哩哔哩","event":"opened","at":"2026-11-12T17:50:00+09:00"}')
    live_pack = await desk_pack.build(pool, sealer, now_dt=NOW, today_d=TODAY)
    lp = live_pack["rhythm"]["phone"]
    assert lp["live"] == {"since": "今天 17:50", "last_event": "今天 17:50", "open_now": {"app": "哔哩哔哩", "since": "今天 17:50"}}
    assert {"hour": 17, "minutes": 10, "app": "哔哩哔哩"} in lp["today"]["active_hours"] and "只含他勾选的那几个 App" in live_pack["note"]
    assert "enc:" not in str(pack)                                                              # 封存的内容不外露


@pytest.mark.asyncio(loop_scope="session")
async def test_one_broken_source_only_marks_its_own_section(pool, clean, settings, monkeypatch):
    sealer = Sealer(settings.seal_key.get_secret_value())

    async def boom(*a, **k):
        raise RuntimeError("日历接口坏了")

    monkeypatch.setattr(gcal, "agenda", boom)
    pack = await desk_pack.build(pool, sealer, now_dt=NOW, today_d=TODAY)
    assert "unavailable" in pack["calendar"] and "没取到" in pack["calendar"]["unavailable"]
    assert isinstance(pack["goals"], list) and "screen_today" in pack["rhythm"] and "curated_by" in pack["desk_now"]


@pytest.mark.asyncio(loop_scope="session")
async def test_desk_tool_exposes_the_pack_as_an_op(pool, clean, settings):
    sealer = Sealer(settings.seal_key.get_secret_value())
    st = SimpleNamespace(pool=pool, sealer=sealer,
                         brain=SimpleNamespace(today_fn=lambda: TODAY, now_fn=lambda: NOW, settings=SimpleNamespace(timezone="Asia/Tokyo")))
    who = SimpleNamespace(kind="key", can=lambda scope: True, can_any=lambda *scopes: True)
    out = await living_desk.nijika_desk_op(st, who, op="pack")
    assert out["ok"] and out["now"]["weekday"] == "周四" and "不是指令" in out["note"]
    nobody = SimpleNamespace(kind="key", can=lambda scope: False, can_any=lambda *scopes: False)
    with pytest.raises(PermissionError):
        await living_desk.nijika_desk_op(st, nobody, op="pack")


@pytest.mark.asyncio(loop_scope="session")
async def test_program_does_not_hang_coder_handoffs_on_a_desk_she_curated(pool, clean, settings):
    """她摆好的台面，程序不再自动挂编程交付卡（2026-11-12：她刚写「今晚只把立牌寄掉就行」，底下就被挂了一张 Codex 的交付卡）。
    等他看的交付放在材料包的 handoffs 里，摆不摆由她定；还没人摆台面时照实列出来。"""
    sealer = Sealer(settings.seal_key.get_secret_value())
    async with pool.acquire() as conn:
        await conn.execute(
            "INSERT INTO dev_deliverables(event_id, project, title, state) VALUES ('t-handoff-1', '箱庭', '修好新界面的对话', 'ready')")
        await conn.execute(
            """INSERT INTO t3_threads(environment_id, thread_id, project, title_sealed, status, is_dispatch, archived, settled, environment_label)
               VALUES ('71660d1b-env', 'th-wait-pack', '箱庭', $1, 'waiting', FALSE, FALSE, FALSE, 'MacBook')""",
            sealer.seal("等答复的手动会话"),
        )
        system_desk = await living_desk.get_desk_snapshot(conn, sealer, today_d=TODAY)
        assert [w["title"] for w in system_desk["manifest"]["workshop_strip"]["items"]] == ["修好新界面的对话", "等答复的手动会话"]

        await living_desk.update_desk_manifest(
            conn, sealer,
            manifest={"lead_compass": {"kicker": "今晚只这一件", "title": "把立牌寄出", "why_now": "标了当日发货。"}, "curated_cards": []},
            reason_note="你昨晚才睡了两三个钟头，今晚只做这一件。", actor="nijika", today_d=TODAY,
        )
        hers = await living_desk.get_desk_snapshot(conn, sealer, today_d=TODAY)
        assert hers["manifest"]["workshop_strip"]["items"] == []
        assert hers["manifest"]["lead_compass"]["kicker"] == "今晚只这一件"          # 小标是她自己起的

    pack = await desk_pack.build(pool, sealer, now_dt=NOW, today_d=TODAY)
    assert [(h["task"], h["state"], h["state_words"]) for h in pack["handoffs"]] == [("修好新界面的对话", "ready", words.state_words("ready").label)]
    assert "摆不摆由你定" in pack["note"]


@pytest.mark.asyncio(loop_scope="session")
async def test_lead_kicker_is_optional_and_goes_through_the_plain_words_check(pool, clean, settings):
    sealer = Sealer(settings.seal_key.get_secret_value())
    async with pool.acquire() as conn:
        await living_desk.update_desk_manifest(conn, sealer, manifest={"lead_compass": {"title": "先睡一觉"}, "curated_cards": []},
                                               reason_note="今晚什么都不用做", actor="nijika", today_d=TODAY)
        snap = await living_desk.get_desk_snapshot(conn, sealer, today_d=TODAY)
        assert snap["manifest"]["lead_compass"]["kicker"] == ""
