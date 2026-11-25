"""手机屏幕使用（Mac 上的采集器从系统同步过来的记录里读）：
1. 只收手机和平板同步来的，本机和别的 Mac 的不算；按整点小时汇总每个 App 的秒数，跨小时的一段按小时切开；
2. 事件里只有设备、小时、时长、各 App 时长，不带别的；
3. 同一个小时再跑一遍不重复送；后到的记录让合计变了才再送一条（编号不同）；
4. 读不了库、库的样子不对、没有手机的记录，都不抛错，照实给一句说明；
5. 探测只出统计数字和设备型号，不出用了哪些 App；
6. 服务端收下时把多余的键丢掉，静默归档不进收件箱；
7. 新系统把手机的前台 App 记在 Biome 的分段文件里：到前台和离开配成一段，没等到离开就换了 App 的算到换的那一刻；
   坏掉的、删掉的条目不读；两处都有手机的记录时只用 Biome 的，不算两遍。
"""
from __future__ import annotations

import asyncio
import importlib.util
import sqlite3
import struct
import zlib
from datetime import datetime, timezone
from pathlib import Path

DEPLOY_MAC = Path(__file__).resolve().parent.parent / "deploy" / "mac"
APPLE_EPOCH = 978307200
NOW = datetime(2026, 11, 12, 13, 20, tzinfo=timezone.utc)   # 当前这个小时（13 点）还没过完，不算
NO_SYNC = "/nonexistent/biome-sync.db"                      # 测试里不去碰这台机器真实的系统库


def _load():
    spec = importlib.util.spec_from_file_location("alife_collector_st", str(DEPLOY_MAC / "alife-collector.py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _ts(hour: int, minute: int = 0, second: int = 0) -> float:
    return datetime(2026, 11, 12, hour, minute, second, tzinfo=timezone.utc).timestamp() - APPLE_EPOCH


def _make_db(path: Path, rows, peers=(("PHONE-1", "iPhone18,1"), ("MAC-2", "MacBookPro18,3"))) -> str:
    """造一个和系统记录库同样几张表的小库。rows: (流名, 包名, 开始, 结束, 设备编号或 None)。"""
    conn = sqlite3.connect(str(path))
    conn.executescript(
        """CREATE TABLE ZOBJECT (Z_PK INTEGER PRIMARY KEY, ZSTREAMNAME TEXT, ZVALUESTRING TEXT, ZSTARTDATE REAL, ZENDDATE REAL, ZSOURCE INTEGER);
           CREATE TABLE ZSOURCE (Z_PK INTEGER PRIMARY KEY, ZDEVICEID TEXT);
           CREATE TABLE ZSYNCPEER (Z_PK INTEGER PRIMARY KEY, ZDEVICEID TEXT, ZMODEL TEXT);""")
    sources: dict = {}
    for stream, bundle, start, end, dev in rows:
        if dev not in sources:
            cur = conn.execute("INSERT INTO ZSOURCE (ZDEVICEID) VALUES (?)", (dev,))
            sources[dev] = cur.lastrowid
        conn.execute("INSERT INTO ZOBJECT (ZSTREAMNAME, ZVALUESTRING, ZSTARTDATE, ZENDDATE, ZSOURCE) VALUES (?,?,?,?,?)",
                     (stream, bundle, start, end, sources[dev]))
    for dev, model in peers:
        conn.execute("INSERT INTO ZSYNCPEER (ZDEVICEID, ZMODEL) VALUES (?,?)", (dev, model))
    conn.commit()
    conn.close()
    return str(path)


def _focus(hour, minute, bundle, starting) -> bytes:
    """一条前台记录：字段 3 = 到前台还是离开，4 = 时间，6 = 包名。"""
    b = bundle.encode()
    return b"\x18" + bytes([1 if starting else 0]) + b"\x21" + struct.pack("<d", _ts(hour, minute)) + b"\x32" + bytes([len(b)]) + b


def _segb(path: Path, entries) -> None:
    """造一个新版式的分段文件。entries: (内容, 状态)；状态 1 是写好的，3 是删掉的。"""
    body, trailer = b"", []
    for data, state in entries:
        body += struct.pack("<Ii", zlib.crc32(data), 0) + data
        trailer.append(struct.pack("<iid", len(body), state, _ts(12)))
        body += b"\0" * (-len(body) % 4)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"SEGB" + struct.pack("<id", len(entries), 0.0) + b"\0" * 16 + body + b"\0" * 64 + b"".join(reversed(trailer)))


def _make_biome(root: Path) -> str:
    phone = [(_focus(10, 5, "com.tencent.xin", True), 1), (_focus(10, 25, "com.tencent.xin", False), 1),
             (_focus(10, 30, "com.apple.springboard", True), 1), (_focus(10, 31, "com.apple.springboard", False), 1),
             (_focus(10, 50, "com.example.SomeGame", True), 1),            # 没等到离开，11:10 换成了主屏幕
             (_focus(11, 10, "com.apple.springboard", True), 1), (_focus(11, 11, "com.apple.springboard", False), 1),
             (_focus(9, 0, "com.example.Deleted", True), 3),               # 删掉的条目
             (_focus(13, 1, "com.tencent.xin", True), 1)]                  # 还没结束的一段不算
    _segb(root / "App.InFocus" / "remote" / "PHONE-1" / "784000000000001", phone)
    bad = root / "App.InFocus" / "remote" / "PHONE-1" / "784000000000002"
    _segb(bad, [(_focus(10, 40, "com.example.Broken", True), 1), (_focus(10, 45, "com.example.Broken", False), 1)])
    raw = bytearray(bad.read_bytes())
    raw[32] ^= 0xFF                                                         # 第一条的校验值弄坏
    bad.write_bytes(bytes(raw))
    _segb(root / "App.InFocus" / "remote" / "MAC-2" / "784000000000001",
          [(_focus(10, 0, "com.apple.dt.Xcode", True), 1), (_focus(10, 30, "com.apple.dt.Xcode", False), 1)])
    return str(root)


ROWS = [
    ("/app/usage", "com.tencent.xin", _ts(10, 5), _ts(10, 25), "PHONE-1"),            # 微信 20 分钟
    ("/app/usage", "com.example.SomeGame", _ts(10, 50), _ts(11, 10), "PHONE-1"),      # 跨 10 点和 11 点，各 10 分钟
    ("/app/usage", "com.apple.springboard", _ts(10, 30), _ts(10, 31), "PHONE-1"),     # 主屏幕不算
    ("/app/usage", "com.apple.Safari", _ts(10, 0), _ts(10, 40), None),                # 本机的不算
    ("/app/usage", "com.apple.dt.Xcode", _ts(10, 0), _ts(10, 30), "MAC-2"),           # 别的 Mac 的不算
    ("/app/inFocus", "com.tencent.xin", _ts(10, 0), _ts(10, 59), "PHONE-1"),          # 别的类型不算
    ("/app/usage", "com.tencent.xin", _ts(13, 1), _ts(13, 15), "PHONE-1"),            # 当前这个小时还没过完，不算
]


def test_only_phone_usage_is_summed_by_hour(tmp_path):
    c = _load()
    db = _make_db(tmp_path / "k.db", ROWS)
    events, state, note = c.collect_screentime({}, via="macbook", now=NOW, db_path=db, biome_dir=str(tmp_path / "no-biome"), sync_db=NO_SYNC)
    by_hour = {e["payload"]["window_start"][11:13]: e for e in events}
    assert sorted(by_hour) == ["10", "11"], note
    ten, eleven = by_hour["10"]["payload"], by_hour["11"]["payload"]
    assert ten["host"] == "iphone" and ten["model"] == "iPhone18,1" and ten["via"] == "macbook"
    assert ten["apps"] == [{"app": "微信", "bundle": "com.tencent.xin", "seconds": 1200},
                           {"app": "SomeGame", "bundle": "com.example.SomeGame", "seconds": 600}]
    assert ten["active_seconds"] == 1800
    assert eleven["apps"] == [{"app": "SomeGame", "bundle": "com.example.SomeGame", "seconds": 600}]
    for e in events:
        assert e["source"] == "mac-collector" and e["kind"] == "screentime" and e["urgency"] == "quiet"
        assert set(e["payload"]) == {"host", "device", "model", "via", "window_start", "window_end", "active_seconds", "apps"}
        assert "PHONE-1" not in str(e)   # 设备的原始编号不出这台电脑
    assert "iphone" in note


def test_second_run_sends_nothing_and_late_records_send_a_new_version(tmp_path):
    c = _load()
    db = _make_db(tmp_path / "k.db", ROWS)
    nb = str(tmp_path / "no-biome")
    first, state, _ = c.collect_screentime({}, now=NOW, db_path=db, biome_dir=nb, sync_db=NO_SYNC)
    again, state2, _ = c.collect_screentime(state, now=NOW, db_path=db, biome_dir=nb, sync_db=NO_SYNC)
    assert len(first) == 2 and again == [] and state2["sent"] == state["sent"]

    conn = sqlite3.connect(db)   # 手机后来才同步过来的一段：10 点多了 5 分钟
    src = conn.execute("SELECT Z_PK FROM ZSOURCE WHERE ZDEVICEID='PHONE-1'").fetchone()[0]
    conn.execute("INSERT INTO ZOBJECT (ZSTREAMNAME, ZVALUESTRING, ZSTARTDATE, ZENDDATE, ZSOURCE) VALUES ('/app/usage','jp.naver.line',?,?,?)",
                 (_ts(10, 40), _ts(10, 45), src))
    conn.commit()
    conn.close()
    late, _, _ = c.collect_screentime(state2, now=NOW, db_path=db, biome_dir=nb, sync_db=NO_SYNC)
    assert len(late) == 1 and late[0]["payload"]["active_seconds"] == 2100
    old_ten = [e for e in first if e["payload"]["window_start"][11:13] == "10"][0]
    assert late[0]["external_id"] != old_ten["external_id"]   # 服务端同编号不更新，所以新的合计要换编号


def test_unreadable_or_unexpected_db_is_reported_not_raised(tmp_path):
    c = _load()
    nb = str(tmp_path / "no-biome")
    events, state, note = c.collect_screentime({"sent": {"x|y": 1}}, now=NOW, db_path=str(tmp_path / "nope" / "k.db"), biome_dir=nb, sync_db=NO_SYNC)
    assert events == [] and state == {"sent": {"x|y": 1}} and "完全磁盘访问权限" in note

    odd = tmp_path / "odd.db"
    conn = sqlite3.connect(str(odd))
    conn.execute("CREATE TABLE ZOBJECT (Z_PK INTEGER PRIMARY KEY, ZSOMETHING TEXT)")
    conn.commit()
    conn.close()
    events, _, note = c.collect_screentime({}, now=NOW, db_path=str(odd), biome_dir=nb, sync_db=NO_SYNC)
    assert events == [] and "不一样" in note

    only_local = _make_db(tmp_path / "local.db", [r for r in ROWS if r[4] is None])
    events, _, note = c.collect_screentime({}, now=NOW, db_path=only_local, biome_dir=nb, sync_db=NO_SYNC)
    assert events == [] and "在设备间共享" in note


def test_probe_reports_counts_and_models_without_app_names(tmp_path):
    c = _load()
    db = _make_db(tmp_path / "k.db", ROWS)
    text = "\n".join(c.screentime_probe(db_path=db, biome_dir=str(tmp_path / "no-biome"), sync_db=NO_SYNC))
    assert "iPhone18,1" in text and "本机" in text and "/app/usage" in text
    for leaked in ("com.tencent.xin", "微信", "SomeGame", "PHONE-1"):
        assert leaked not in text
    assert "读不了 Biome" in text

    biome = _make_biome(tmp_path / "biome")
    text = "\n".join(c.screentime_probe(db_path=db, biome_dir=biome, sync_db=NO_SYNC, now=NOW))
    assert "iPhone18,1" in text and "新版式" in text and "com.apple.dt.Xcode=30" in text   # 系统自带的 App 可以报，用来认设备
    assert "com.apple.springboard" not in text and "那些一共 2 分钟" in text                # 主屏幕不算进每天合计
    for leaked in ("com.tencent.xin", "微信", "SomeGame", "Broken", "PHONE-1", "MAC-2"):
        assert leaked not in text


def test_biome_focus_records_become_hourly_usage(tmp_path):
    c = _load()
    only_local = _make_db(tmp_path / "local.db", [r for r in ROWS if r[4] is None])
    biome = _make_biome(tmp_path / "biome")
    events, _, note = c.collect_screentime({}, via="macbook", now=NOW, db_path=only_local, biome_dir=biome, sync_db=NO_SYNC)
    by_hour = {e["payload"]["window_start"][11:13]: e["payload"] for e in events}
    assert sorted(by_hour) == ["10", "11"], note
    assert by_hour["10"]["host"] == "iphone" and by_hour["10"]["model"] == "iPhone18,1"
    assert by_hour["10"]["apps"] == [{"app": "微信", "bundle": "com.tencent.xin", "seconds": 1200},
                                     {"app": "SomeGame", "bundle": "com.example.SomeGame", "seconds": 600}]
    assert by_hour["11"]["apps"] == [{"app": "SomeGame", "bundle": "com.example.SomeGame", "seconds": 600}]
    assert "Xcode" not in str(events) and "Broken" not in str(events) and "Deleted" not in str(events)

    both = _make_db(tmp_path / "both.db", ROWS)   # 旧记录库里也有同一台手机的同一段：只用 Biome 的，不算两遍
    events2, _, _ = c.collect_screentime({}, now=NOW, db_path=both, biome_dir=biome, sync_db=NO_SYNC)
    assert {e["payload"]["window_start"][11:13]: e["payload"]["active_seconds"] for e in events2} == {"10": 1800, "11": 600}


def test_biome_device_is_named_by_sync_db_or_by_iphone_only_apps(tmp_path):
    """Biome 里的设备编号和记录库里的型号表对不上时：先到 Biome 的同步库里对；再不行看它用没用过只有 iPhone 才有的系统 App。"""
    c = _load()
    no_peers = _make_db(tmp_path / "k.db", [r for r in ROWS if r[4] is None], peers=())
    biome = _make_biome(tmp_path / "biome")
    events, _, note = c.collect_screentime({}, now=NOW, db_path=no_peers, biome_dir=biome, sync_db=NO_SYNC)
    assert events == [] and "认不出哪台是手机" in note

    sync = tmp_path / "sync.db"
    conn = sqlite3.connect(str(sync))
    conn.execute("CREATE TABLE DevicePeer (id INTEGER PRIMARY KEY, device_identifier TEXT, model TEXT, name TEXT)")
    conn.execute("INSERT INTO DevicePeer (device_identifier, model, name) VALUES ('phone-1', 'iPhone18,1', '某人的手机')")
    conn.commit()
    conn.close()
    events, _, _ = c.collect_screentime({}, now=NOW, db_path=no_peers, biome_dir=biome, sync_db=str(sync))
    assert {e["payload"]["model"] for e in events} == {"iPhone18,1"} and "某人的手机" not in str(events)

    _segb(tmp_path / "biome" / "App.InFocus" / "remote" / "PHONE-1" / "784000000000003",
          [(_focus(9, 0, "com.apple.Passbook", True), 1), (_focus(9, 1, "com.apple.Passbook", False), 1)])
    events, _, _ = c.collect_screentime({}, now=NOW, db_path=no_peers, biome_dir=biome, sync_db=NO_SYNC)
    assert {e["payload"]["host"] for e in events} == {"iphone"} and len(events) == 3


def test_home_screen_states_are_not_counted_and_unknown_apps_keep_a_readable_word():
    c = _load()
    assert c.screentime_skipped("com.apple.springboard.home-screen-open-folder") and c.screentime_skipped("com.apple.control-center")
    assert not c.screentime_skipped("com.apple.mobilesafari")
    assert c.screentime_app_name("com.zhihu.ios") == "知乎" and c.screentime_app_name("com.example.coolgame.ios") == "coolgame"
    assert c.screentime_app_name("com.example.SomeGame") == "SomeGame"


def test_phone_app_names_are_sent_once_and_again_only_when_they_change():
    """直接问手机装了哪些 App：只要包名和名字；名字没变不重送；问不到不算错；模拟器和没配对的设备不问。"""
    c = _load()
    apps = [{"bundleIdentifier": "com.tencent.xin", "name": "微信", "version": "8.0"}, {"bundleIdentifier": "x.y", "name": ""}]
    asked = []

    def run(args, timeout=45):
        asked.append(args[:3])
        if args[:2] == ["list", "devices"]:
            return {"result": {"devices": [
                {"identifier": "SIM", "hardwareProperties": {"reality": "simulated", "deviceType": "iPhone"}, "connectionProperties": {"pairingState": "paired"}},
                {"identifier": "PHONE", "hardwareProperties": {"reality": "physical", "deviceType": "iPhone"}, "connectionProperties": {"pairingState": "paired"},
                 "deviceProperties": {"name": "某人的 iPhone"}}]}}
        assert args[:5] == ["device", "info", "apps", "--device", "PHONE"] and "--include-all-apps" in args
        return {"result": {"apps": apps}}

    t0 = datetime(2026, 11, 12, 14, 0, tzinfo=timezone.utc)
    events, state = c.collect_phone_apps({}, now=t0, run=run)
    assert len(events) == 1 and events[0]["kind"] == "phone_apps" and events[0]["payload"] == {"apps": {"com.tencent.xin": "微信"}}
    assert "某人" not in str(events) and "8.0" not in str(events)
    again, state2 = c.collect_phone_apps(state, now=t0.replace(hour=15), run=run)
    assert again == [] and len(asked) == 2                          # 间隔没到：连问都不问
    same, state3 = c.collect_phone_apps(state2, now=t0.replace(hour=21), run=run)
    assert same == []                                               # 问了，名字没变，不重送
    apps.append({"bundleIdentifier": "jp.naver.line", "name": "LINE"})
    changed, _ = c.collect_phone_apps(dict(state3, asked_at=0), now=t0.replace(hour=22), run=run)
    assert len(changed) == 1 and changed[0]["external_id"] != events[0]["external_id"]
    none, _ = c.collect_phone_apps({}, now=t0, run=lambda args, timeout=45: None)   # 手机不在附近
    assert none == []


def test_segb_old_layout_is_read_too(tmp_path):
    c = _load()
    data = _focus(10, 5, "com.tencent.xin", True)
    rec = struct.pack("<2i2dIi", len(data), 1, _ts(12), _ts(12), zlib.crc32(data), 0) + data
    rec += b"\0" * (-(56 + len(rec)) % 8)
    f = tmp_path / "old"
    f.write_bytes(struct.pack("<I", 56 + len(rec)) + b"\0" * 48 + b"SEGB" + rec + b"\0" * 128)
    got = c.segb_entries(str(f))
    assert len(got) == 1 and c.focus_event(got[0][1])[1:] == ("com.tencent.xin", True)
    assert c.segb_entries(str(tmp_path / "missing")) == [] and c.pb_fields(b"\xff\xff") is None


def test_server_keeps_only_device_hour_and_app_seconds():
    from hakoniwa import events

    dirty = {"host": "iphone", "device": "abc123", "model": "iPhone18,1", "via": "macbook",
             "window_start": "2026-11-12T10:00:00+00:00", "window_end": "2026-11-12T11:00:00+00:00", "active_seconds": 1800,
             "title": "聊天内容不该在这", "url": "https://example.com/x",
             "apps": [{"app": "微信", "bundle": "com.tencent.xin", "seconds": 1200, "title": "和某人的对话"},
                      {"app": "空的", "seconds": 0}, "不是对象"]}
    clean = events._sanitize_screentime(dirty)
    assert set(clean) == {"host", "device", "model", "via", "window_start", "window_end", "active_seconds", "apps"}
    assert clean["apps"] == [{"app": "微信", "bundle": "com.tencent.xin", "seconds": 1200}]

    out = asyncio.run(events._mac_collector_screentime(None, None, {"payload": dirty}))
    assert (out.status, out.routed_to, out.urgency) == ("routed", "screentime", "quiet")
