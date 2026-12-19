"""虹夏能读到已经采集的一整天：录音、饭耳整理、地点、足迹、手机、电脑、32 项健康。

设计约定：「现在我的这些录音稿 你好像都完全没有用到」「我的一整天的gps 睡眠 还有手机用什么app 电脑在用来干什么你都可以看到呢」。
默认给最近 48 小时的摘录；day='YYYY-MM-DD' 给那天的转写原文和足迹时间线。
"""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from types import SimpleNamespace

import pytest

from hakoniwa.auth import Principal
from hakoniwa import desk_pack, fanear_dav, footprint, life_sense, living_desk, nijika_mcp
from hakoniwa.seal import Sealer

NOW = datetime(2026, 11, 12, 9, 20, tzinfo=UTC)   # 东京 18:20
TODAY = date(2026, 11, 12)
KINDS = (
    "体重", "睡眠", "卧床时间", "步数", "运动", "静息心率", "心率", "血压收缩", "血压舒张",
    "心率变异性", "呼吸频率", "血氧", "睡眠手腕温度", "呼吸紊乱", "步行平均心率", "最大摄氧量",
    "血糖", "体温", "步行跑步距离", "爬楼层数", "活动能量", "日光下时间", "环境音量", "耳机音量",
    "体能训练", "心情", "心率过高提醒", "心率过低提醒", "心律不齐提醒", "睡眠呼吸暂停提醒",
    "心肺适能偏低提醒", "环境噪音过大提醒", "耳机音量过大提醒", "站立时间", "站立小时", "静息能量",
    "洗手时长", "刷牙时长", "正念时长", "骑行距离", "步行速度", "步行步长", "双脚支撑时间",
    "步行不对称性", "上楼速度", "下楼速度", "六分钟步行距离", "跑步功率", "跑步速度", "体脂率",
    "去脂体重", "身体质量指数", "腰围", "饮水量", "咖啡因", "膳食能量",
)
LONG = "我：" + ("啊" * 500) + "\n华哥：那就这么定"
OLD = "三个月前的闲聊不该出现在这两天"


def test_health_catalogue_is_the_thirty_two_apple_kinds():
    assert [k for k, _ in life_sense.HEALTH_KINDS] == list(KINDS)
    assert life_sense.anomaly_shift(140, [60, 61, 62, 60]) == (True, "高于近况")
    assert life_sense.anomaly_shift(61, [60, 61, 62, 60]) == (False, None)
    assert life_sense.anomaly_shift(70, [70, 70, 70]) == (False, None)          # 近况没波动，差一点点不算
    assert life_sense.anomaly_shift(100, [70, 70, 70]) == (True, "高于近况")
    assert life_sense.anomaly_shift(40, []) == (False, None)                    # 没有对照就不判异常
    assert life_sense.parse_day("") is None and life_sense.parse_day("  ") is None
    assert life_sense.parse_day("2026-11-12") == TODAY
    with pytest.raises(ValueError):
        life_sense.parse_day("昨天")
    with pytest.raises(ValueError):
        life_sense.parse_day("2026-02-31")


def _pts(path: str, body: bytes):
    parsed = footprint.parse(path, body, UTC)
    return footprint.points(parsed) if parsed else None


def test_footprints_parse_json_gpx_geojson_and_leave_summaries_alone():
    pts = _pts("足迹/2026/11/12/track.json", """
        {"points": [
            {"time": "2026-11-12T09:00:00+09:00", "lat": 35.709, "lon": 139.719, "place_name": "高田马场"},
            {"time": "2026-11-12T09:30:00+09:00", "latitude": 35.70626, "longitude": 139.72049, "name": "早稻田大学"}
        ]}
    """.encode())
    assert [p["place_name"] for p in pts] == ["高田马场", "早稻田大学"]
    assert pts[1]["lat"] == 35.70626 and pts[1]["lon"] == 139.72049

    gpx = "<gpx><trk><trkseg><trkpt lat=\"35.71\" lon=\"139.70\"><time>2026-11-11T09:10:00+09:00</time><name>高田马场站</name></trkpt></trkseg></trk></gpx>".encode()
    got = _pts("足迹/2026/11/11/track.gpx", gpx)
    assert got[0]["place_name"] == "高田马场站" and got[0]["lat"] == 35.71

    geo = '{"type":"FeatureCollection","features":[{"type":"Feature","geometry":{"type":"Point","coordinates":[139.72,35.70]},"properties":{"time":"2026-11-12T09:00:00+09:00","name":"早稻田"}}]}'.encode()
    geo_pts = _pts("2026-11-12.json", geo)
    assert geo_pts[0]["place_name"] == "早稻田" and geo_pts[0]["lon"] == 139.72 and geo_pts[0]["lat"] == 35.7

    md = "09:10 高田马场站\n18:40 家\n".encode()
    stops = _pts("足迹/2026/11/11/route.md", md)
    assert [s["place_name"] for s in stops] == ["高田马场站", "家"]
    assert stops[0]["at"] == datetime(2026, 11, 11, 9, 10, tzinfo=UTC)      # 没写时区的按传进来的时区

    assert _pts("记录/2026/11/12/总结.md", '{"title":"买牛奶"}'.encode()) is None
    speakers = life_sense.speakers_of("华哥：下周把合同发你\n我：好\n华哥：嗯")
    assert speakers == ["华哥", "我"]
    excerpt = life_sense._clip(LONG, life_sense.EXCERPT_CHARS)
    assert excerpt.endswith("…") and len(excerpt) < len(LONG) and "华哥" not in excerpt


async def _insert_event(conn, sealer, *, occurred_at, payload, kind="activitywatch", source="mac-collector"):
    base = {"source": source, "kind": kind, "title": sealer.seal("屏幕记录"), "payload": sealer.seal(payload), "occurred_at": occurred_at}
    for r in await conn.fetch(
        """SELECT column_name FROM information_schema.columns
           WHERE table_name='events' AND is_nullable='NO' AND column_default IS NULL AND data_type IN ('text', 'character varying')"""):
        base.setdefault(r["column_name"], f"t-sense-{kind}-{occurred_at.hour}")
    names = list(base)
    await conn.execute(
        f"INSERT INTO events({', '.join(names)}) VALUES ({', '.join(f'${i + 1}' for i in range(len(names)))})",
        *[base[k] for k in names])


def _state(pool, sealer):
    return SimpleNamespace(
        pool=pool, sealer=sealer,
        brain=SimpleNamespace(today_fn=lambda: TODAY, now_fn=lambda: NOW, settings=SimpleNamespace(timezone="Asia/Tokyo")),
    )


@pytest.mark.asyncio(loop_scope="session")
async def test_context_and_pack_carry_recordings_places_phone_screen_and_health(pool, clean, settings):
    sealer = Sealer(settings.seal_key.get_secret_value())
    recent = datetime(2026, 11, 12, 1, 0, tzinfo=UTC)     # 东京 10:00，在 48 小时里
    stale = datetime(2026, 11, 10, 0, 0, tzinfo=UTC)      # 东京 11 月 10 日 09:00，早于 48 小时
    async with pool.acquire() as conn:
        await conn.execute(
            """INSERT INTO day_recordings(client_id, device, started_at, ended_at, on_date, lang, transcript, flagged, created_by)
               VALUES ('rec-now', '饭耳', $1, $2, $3, 'zh', $4, true, 'test'),
                      ('rec-long', '手机', $5, $6, $3, 'zh', $7, false, 'test'),
                      ('rec-old', '手表', $8, $9, $10, 'zh', $11, false, 'test')""",
            recent, recent + timedelta(minutes=5), TODAY, sealer.seal("华哥：下周把合同发你\n我：好"),
            recent + timedelta(hours=1), recent + timedelta(hours=1, minutes=5), sealer.seal(LONG),
            stale, stale + timedelta(minutes=5), date(2026, 11, 10), sealer.seal(OLD))
        await conn.execute(
            """INSERT INTO fanear_notes(note_key, kind, title, on_date, body) VALUES
               ('summary:am', 'summary', '上午整理', $1, $2),
               ('todo:milk', 'todo', '待办', $1, $3)""",
            TODAY, sealer.seal("上午把合同对了一遍，实验章也改完了。"), sealer.seal("把幻灯片发到研究室"))
        await conn.execute(
            """INSERT INTO place_visits(client_id, arrived_at, departed_at, on_date, name, area, created_by) VALUES
               ('p-today', $1, $2, $3, $4, $5, 'test'),
               ('p-yday', $6, $7, $8, $9, $10, 'test')""",
            datetime(2026, 11, 12, 1, 0, tzinfo=UTC), datetime(2026, 11, 12, 3, 0, tzinfo=UTC), TODAY,
            sealer.seal("早稻田大学"), sealer.seal("新宿区"),
            datetime(2026, 11, 11, 2, 0, tzinfo=UTC), datetime(2026, 11, 11, 4, 0, tzinfo=UTC), TODAY - timedelta(days=1),
            sealer.seal("高田马场"), sealer.seal("新宿区"))
        track = '{"points":[{"time":"2026-11-12T09:00:00+09:00","lat":35.709,"lon":139.719,"place_name":"高田马场"},{"time":"2026-11-12T09:30:00+09:00","lat":35.706,"lon":139.72,"place_name":"早稻田大学"}]}'.encode()
        await fanear_dav.put(conn, sealer, "足迹/2026/11/12/track.json", track)
        await fanear_dav.put(conn, sealer, "足迹/2026/11/11/track.gpx",
                             '<gpx><trkpt lat="35.71" lon="139.70"><time>2026-11-11T09:10:00+09:00</time><name>高田马场站</name></trkpt></gpx>'.encode())
        await fanear_dav.put(conn, sealer, "记录/2026/11/12/总结.md", "上午在学校把实验章改完了。".encode())
        for i, (kind, unit) in enumerate(life_sense.HEALTH_KINDS):
            value = {"心率": 140, "睡眠": 6.5}.get(kind, float(i + 1))
            await conn.execute(
                "INSERT INTO health_metrics(on_date, kind, value, unit, created_by, source) VALUES ($1,$2,$3,$4,'test','web')",
                TODAY, kind, value, unit)
        for n, value in enumerate((60, 61, 62, 60), start=4):
            await conn.execute(
                "INSERT INTO health_metrics(on_date, kind, value, unit, created_by, source) VALUES ($1,'心率',$2,'bpm','test','web')",
                TODAY - timedelta(days=n), value)
        await _insert_event(conn, sealer, occurred_at=datetime(2026, 11, 11, 18, 0, tzinfo=UTC), payload='{"active_seconds":2400,"apps":[]}')
        await _insert_event(conn, sealer, occurred_at=datetime(2026, 11, 12, 5, 0, tzinfo=UTC), payload='{"active_seconds":3000,"apps":[{"app":"Cursor","active_seconds":2700}]}')
        await _insert_event(conn, sealer, kind="screentime", occurred_at=datetime(2026, 11, 11, 21, 0, tzinfo=UTC),
                            payload='{"host":"iphone","device":"a1","window_start":"2026-11-12T05:00:00+09:00","active_seconds":1500,"apps":[{"app":"\u5fae\u4fe1","seconds":900},{"app":"YouTube","seconds":600}]}')

    who = Principal("key", "nijika-home", frozenset({"read", "write", "sealed", "mail", "nijika"}))   # 上下文按 auth.RESOURCES 判权限，要真的调用方
    st = _state(pool, sealer)
    ctx = await nijika_mcp.nijika_context_op(st, who)
    pack = await desk_pack.build(pool, sealer, now_dt=NOW, today_d=TODAY)
    desk = await living_desk.nijika_desk_op(st, who, op="pack")

    for blob in (ctx, pack, desk):
        assert "day_full" not in blob
        text = str(blob)
        assert "enc:" not in text and OLD not in text
        assert "下周把合同发你" in text and "上午把合同对了一遍" in text and "把幻灯片发到研究室" in text
        assert "实验章改完了" in text
        recs = {r["id"]: r for r in blob["recordings"]["items"]}
        assert recs["rec-now"]["device"] == "饭耳" and recs["rec-now"]["speakers"] == ["华哥", "我"]
        assert recs["rec-now"]["flagged"] is True and "excerpt" in recs["rec-now"] and "transcript" not in recs["rec-now"]
        assert recs["rec-long"]["excerpt"].endswith("…") and len(recs["rec-long"]["excerpt"]) < len(LONG)
        kinds = {n["kind"] for n in blob["recordings"]["fanear"]}
        assert {"summary", "todo"} <= kinds
        places = blob["rhythm"]["places"]
        assert places["today"][0]["place_name"] == "早稻田大学" and places["today"][0]["area"] == "新宿区"
        assert datetime.fromisoformat(places["today"][0]["arrived_at"]) == datetime(2026, 11, 12, 1, 0, tzinfo=UTC)
        assert datetime.fromisoformat(places["today"][0]["departed_at"]) == datetime(2026, 11, 12, 3, 0, tzinfo=UTC)
        assert places["yesterday"][0]["place_name"] == "高田马场"
        feet = blob["rhythm"]["footprints"]
        assert [p["place_name"] for p in feet["today"]] == ["高田马场", "早稻田大学"]
        assert feet["today"][0]["lat"] == 35.709 and any(p["place_name"] == "高田马场站" for p in feet["yesterday"])
        assert any(r["from_place"] == "高田马场" and r["to_place"] == "早稻田大学" for r in feet["routes"])
        phone = blob["rhythm"]["phone"]
        assert phone["synced_until"] == "今天 06:00"
        assert phone["today"]["top_apps"] == [{"app": "微信", "minutes": 15}, {"app": "YouTube", "minutes": 10}]
        screen = blob["rhythm"]["screen_today"]
        assert screen["hours"] == 1.5 and {"hour": 14, "minutes": 50, "app": "Cursor"} in screen["active_hours"]
        assert {"app": "Cursor", "minutes": 45} in screen["apps"]
        health = blob["rhythm"]["health"]
        assert health["count"] == len(KINDS) and [m["kind"] for m in health["metrics"]] == list(KINDS)
        by = {m["kind"]: m for m in health["metrics"]}
        assert by["睡眠"]["value"] == 6.5 and by["睡眠"]["partial"] is False and by["睡眠"]["anomaly"] is False
        assert by["心率"]["value"] == 140 and by["心率"]["anomaly"] is True and by["心率"]["shift"] == "高于近况"
        assert by["活动能量"]["value"] == KINDS.index("活动能量") + 1
        assert by["静息心率"]["unit"] == "bpm" and by["步数"]["value"] == KINDS.index("步数") + 1
        assert any(a["kind"] == "心率" for a in health["anomalies"])
        assert health["sleep"]["latest"]["value"] == 6.5

    assert ctx["rhythm"]["phone"] == pack["rhythm"]["phone"] == desk["rhythm"]["phone"]
    assert "只含他勾选的那几个 App" in pack["note"] and "recordings" in pack["note"]


@pytest.mark.asyncio(loop_scope="session")
async def test_day_query_returns_full_transcript_and_footprint_timeline(pool, clean, settings):
    sealer = Sealer(settings.seal_key.get_secret_value())
    recent = datetime(2026, 11, 12, 1, 0, tzinfo=UTC)
    stale = datetime(2026, 11, 10, 0, 0, tzinfo=UTC)
    async with pool.acquire() as conn:
        await conn.execute(
            """INSERT INTO day_recordings(client_id, device, started_at, ended_at, on_date, lang, transcript, flagged, created_by)
               VALUES ('rec-long', '手机', $1, $2, $3, 'zh', $4, false, 'test'),
                      ('rec-old', '手表', $5, $6, $7, 'zh', $8, false, 'test')""",
            recent, recent + timedelta(minutes=5), TODAY, sealer.seal(LONG),
            stale, stale + timedelta(minutes=5), date(2026, 11, 10), sealer.seal(OLD))
        await conn.execute(
            """INSERT INTO place_visits(client_id, arrived_at, departed_at, on_date, name, area, created_by)
               VALUES ('p-today', $1, $2, $3, $4, '', 'test')""",
            datetime(2026, 11, 12, 1, 0, tzinfo=UTC), None, TODAY, sealer.seal("早稻田大学"))
        track = '{"points":[{"time":"2026-11-12T09:00:00+09:00","lat":35.709,"lon":139.719,"place_name":"高田马场"},{"time":"2026-11-12T09:30:00+09:00","lat":35.706,"lon":139.72,"place_name":"早稻田大学"}]}'.encode()
        await fanear_dav.put(conn, sealer, "足迹/2026/11/12/track.json", track)
        await conn.execute(
            "INSERT INTO fanear_notes(note_key, kind, title, on_date, body) VALUES ('summary:am', 'summary', '上午整理', $1, $2)",
            TODAY, sealer.seal("上午把合同对了一遍"))

    who = Principal("key", "nijika-home", frozenset({"read", "write", "sealed", "mail", "nijika"}))   # 上下文按 auth.RESOURCES 判权限，要真的调用方
    st = _state(pool, sealer)
    ctx = await nijika_mcp.nijika_context_op(st, who, day="2026-11-12")
    desk = await living_desk.nijika_desk_op(st, who, op="pack", day="2026-11-12")
    for blob in (ctx, desk):
        full = blob["day_full"]
        assert full["day"] == "2026-11-12"
        assert full["recordings"][0]["transcript"] == LONG and full["recordings"][0]["truncated"] is False
        assert [e["kind"] + ":" + e["place_name"] for e in full["timeline"]] == [
            "footprint:高田马场", "footprint:早稻田大学", "place:早稻田大学"]
        assert full["timeline"][0]["lat"] == 35.709
        assert full["notes"][0]["body"] == "上午把合同对了一遍"
        assert OLD not in str(full)
        assert "transcript" not in blob["recordings"]["items"][0]
    old = await nijika_mcp.nijika_context_op(st, who, day="2026-11-10")
    assert old["day_full"]["recordings"][0]["transcript"] == OLD
    assert old["day_full"]["timeline"] == []
    with pytest.raises(ValueError):
        await nijika_mcp.nijika_context_op(st, who, day="2026/11/12")
    with pytest.raises(ValueError):
        await living_desk.nijika_desk_op(st, who, op="pack", day="20261112")


@pytest.mark.asyncio(loop_scope="session")
async def test_partial_sleep_is_flagged_and_not_called_a_swing(pool, clean, settings):
    sealer = Sealer(settings.seal_key.get_secret_value())
    async with pool.acquire() as conn:
        await conn.execute(
            "INSERT INTO health_metrics(on_date, kind, value, unit, created_by, source) VALUES ($1, '睡眠', 2.2, '小时', 'test', 'apple_health')",
            TODAY)
        block = await life_sense.health_block(conn, TODAY)
    sleep = next(m for m in block["metrics"] if m["kind"] == "睡眠")
    assert sleep["partial"] is True and sleep["anomaly"] is False and sleep["shift"] == "残片，不当整晚"
    assert block["anomalies"] == [] and block["count"] == len(KINDS)
    assert "enc:" not in str(block)
