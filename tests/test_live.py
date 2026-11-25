"""机器实时占用：照 Beszel 的表结构造一个库，读出来拼成每台机器一份；数据停住的标 stale，离线的标 down；不带 IP；20 秒缓存；可以只看指定的几台。"""

from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timedelta, timezone

import pytest

from hakoniwa import live


def ts(dt: datetime) -> str:
    return dt.strftime("%Y-%m-%d %H:%M:%S.") + f"{dt.microsecond // 1000:03d}Z"


def make_db(path, now):
    c = sqlite3.connect(path)
    c.executescript("""
      CREATE TABLE systems (created TEXT, host TEXT, id TEXT PRIMARY KEY, info JSON, name TEXT, port TEXT, status TEXT, updated TEXT, users JSON);
      CREATE TABLE system_details (arch TEXT, cores NUMERIC, cpu TEXT, hostname TEXT, id TEXT PRIMARY KEY, kernel TEXT, memory NUMERIC, os NUMERIC, os_name TEXT, podman NUMERIC, system TEXT, threads NUMERIC, updated TEXT);
      CREATE TABLE system_stats (created TEXT, id TEXT PRIMARY KEY, stats JSON, system TEXT, type TEXT, updated TEXT);
      CREATE TABLE container_stats (created TEXT, id TEXT PRIMARY KEY, stats JSON, system TEXT, type TEXT, updated TEXT);
    """)
    sysrows = [("cloud_server", "cloud_server Tokyo A1", "up", now - timedelta(seconds=20), "10.0.0.5"), ("host_12", "MacBook Air", "up", now - timedelta(minutes=9), "240b:10::1"),
               ("host_14", "host_14 workstation_3", "down", now - timedelta(days=9), "203.0.113.10")]
    for sid, name, st, upd, host in sysrows:
        c.execute("INSERT INTO systems VALUES (?, ?, ?, ?, ?, '45876', ?, ?, '[]')", (ts(now), host, sid, json.dumps({"cpu": 7.1, "mp": 40.5, "dp": 72.2, "u": 6742486, "la": [1, 1, 1], "dt": 51.85,
                                                                                                                    **({"bat": [100, 3]} if sid == "host_12" else {})}), name, st, ts(upd)))
    c.execute("INSERT INTO system_details VALUES ('aarch64', 4, 'Neoverse-N1', 'cloud_server-host', 'd1', '', 24060182528, 0, '', 0, 'cloud_server', 4, '')")
    for i in range(30):
        t = now - timedelta(minutes=30 - i)
        c.execute("INSERT INTO system_stats VALUES (?, ?, ?, 'cloud_server', '1m', '')", (ts(t), f"s{i}", json.dumps({
            "cpu": 5 + i, "m": 22.41, "mu": 9.07, "mp": 40.48, "d": 182.84, "du": 132.03, "dp": 72.21, "b": [126797, 181131], "la": [1.63, 1.44, 1.47],
            "cpus": [8, 9, 9, 7], "cpub": [2.8, 3.7, 0.1, 0.15, 93], "t": {"PMU tcal": 51.85, "cpu": 47.5}, "ni": {"enp0s6": [1, 2, 3, 4]}})))
    c.execute("INSERT INTO system_stats VALUES (?, 'old', ?, 'cloud_server', '1m', '')", (ts(now - timedelta(hours=3)), json.dumps({"cpu": 99})))
    c.execute("INSERT INTO system_stats VALUES (?, 'd1', ?, 'cloud_server', '10m', '')", (ts(now - timedelta(hours=5)), json.dumps({"cpu": 80, "mp": 60})))
    c.execute("INSERT INTO container_stats VALUES (?, 'c1', ?, 'cloud_server', '1m', '')", (ts(now), json.dumps([{"n": "small", "c": 0.1, "m": 15}, {"n": "nenrin-pg", "c": 2.5, "m": 261.5}])))
    c.commit()
    c.close()


@pytest.mark.asyncio
async def test_live_reads_beszel_and_shapes_it(tmp_path, settings):
    now = datetime.now(timezone.utc)
    db = tmp_path / "data.db"
    make_db(db, now)
    lv = live.Live(settings.model_copy(update={"beszel_db": str(db), "beszel_sudo": False}))
    snap = await lv.snapshot()
    assert snap["error"] == ""
    by = {s["name"]: s for s in snap["systems"]}
    cloud_server = by["cloud_server Tokyo A1"]
    assert cloud_server["status"] == "up" and cloud_server["cpu"] == 34 and cloud_server["mem_used"] == 9.07 and cloud_server["mem_total"] == 22.41 and cloud_server["disk_pct"] == 72.21
    assert cloud_server["net_up"] == 126797 and cloud_server["cores_pct"] == [8, 9, 9, 7] and cloud_server["cpu_split"]["user"] == 2.8 and cloud_server["cpu_model"] == "Neoverse-N1"
    assert cloud_server["temp"] == 47.5  # 校准值（tcal）不算温度
    assert len(cloud_server["hour"]) == 30 and len(cloud_server["day"]) == 1  # 3 小时前的分钟点不在近 1 小时里
    assert [c["name"] for c in cloud_server["containers"]] == ["nenrin-pg", "small"]  # 按内存排
    assert by["MacBook Air"]["status"] == "stale" and by["MacBook Air"]["battery"] == [100, 3]  # 显示在线但 9 分钟没新数据
    assert by["host_14 workstation_3"]["status"] == "down" and [s["name"] for s in snap["systems"]][-1] in ("host_14 workstation_3", "MacBook Air")
    assert "106.72" not in json.dumps(snap) and "240b:" not in json.dumps(snap) and "10.0.0.5" not in json.dumps(snap)  # 不带 IP
    db.unlink()
    assert (await lv.snapshot())["systems"]  # 20 秒内用缓存
    gone = await lv.snapshot(force=True)
    assert gone["error"].startswith("现在读不到机器的实时占用：") and "读不了" in gone["raw"]   # 页面显示人话，原文留在 raw
    b = live.brief(snap["systems"])
    assert {x["name"] for x in b} == {"cloud_server Tokyo A1", "MacBook Air", "host_14 workstation_3"} and next(x for x in b if x["name"] == "cloud_server Tokyo A1")["cpu_24h_max"] == 80



@pytest.mark.asyncio
async def test_live_only_listed_systems(tmp_path, settings):
    db = tmp_path / "data.db"
    make_db(db, datetime.now(timezone.utc))
    lv = live.Live(settings.model_copy(update={"beszel_db": str(db), "beszel_sudo": False, "beszel_systems": " cloud_server Tokyo A1 , workstation_3 ,"}))
    snap = await lv.snapshot()
    assert snap["error"] == "" and [s["name"] for s in snap["systems"]] == ["cloud_server Tokyo A1"]  # 不在名单上的 MacBook、host_14 不显示；名单上没有数据的也不凭空出现

@pytest.mark.asyncio(loop_scope="session")
async def test_live_endpoint(pool, clean, settings, monkeypatch, tmp_path):
    import httpx
    from starlette.testclient import TestClient
    from hakoniwa import nenrin, server
    from fakes import FakeNenrin
    fake = FakeNenrin()
    real = nenrin.NenrinClient
    monkeypatch.setattr(server, "NenrinClient", lambda s: real(s, transport=httpx.MockTransport(fake.handler)))
    make_db(tmp_path / "data.db", datetime.now(timezone.utc))
    s = settings.model_copy(update={"dev_owner": True, "beszel_db": str(tmp_path / "data.db"), "beszel_sudo": False})
    with TestClient(server.build_app(s), client=("127.0.0.1", 5000)) as tc:
        j = tc.get("/api/live").json()
        assert j["error"] == "" and len(j["systems"]) == 3
    with TestClient(server.build_app(settings), client=("203.0.113.10", 5000)) as tc:
        assert tc.get("/api/live").status_code == 401
