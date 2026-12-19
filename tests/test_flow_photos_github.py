"""2026-11-08 信息流第四步：Mac 采集器的照片库元数据（mac/photos）、GitHub webhook（签名验证、压成要点、按规则进收件箱或只记流水）。"""

from __future__ import annotations

import importlib.util
import json
import sqlite3
from datetime import date, datetime, timezone

import pytest
from starlette.testclient import TestClient

from hakoniwa import daylog, events, github_hook, photos, server
from hakoniwa.seal import Sealer

APPLE = 978307200
NOW = datetime(2026, 11, 8, 9, 0, tzinfo=timezone.utc)


def _collector(name: str):
    spec = importlib.util.spec_from_file_location(name, "deploy/mac/alife-collector.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _env(pool, settings) -> events.Env:
    return events.Env(pool, Sealer(settings.seal_key.get_secret_value()), settings, None, None, None, lambda: NOW.date())


def _fake_library(path, rows):
    """照一个真照片库的表结构（macOS 14 的 Photos.sqlite，只取用到的列）造一个假库。rows：(pk, uuid, created, added, modified, lat, lon, kind, subtype, fav, trashed, hidden, moment, origname)。"""
    db_dir = path / "database"
    db_dir.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(db_dir / "Photos.sqlite"))
    conn.executescript("""
        CREATE TABLE IF NOT EXISTS ZASSET (Z_PK INTEGER PRIMARY KEY, ZUUID VARCHAR, ZDATECREATED TIMESTAMP, ZADDEDDATE TIMESTAMP, ZMODIFICATIONDATE TIMESTAMP,
            ZLATITUDE FLOAT, ZLONGITUDE FLOAT, ZKIND INTEGER, ZKINDSUBTYPE INTEGER, ZFAVORITE INTEGER, ZTRASHEDSTATE INTEGER, ZHIDDEN INTEGER,
            ZDURATION FLOAT, ZWIDTH INTEGER, ZHEIGHT INTEGER, ZUNIFORMTYPEIDENTIFIER VARCHAR, ZSAVEDASSETTYPE INTEGER, ZMOMENT INTEGER);
        CREATE TABLE IF NOT EXISTS ZMOMENT (Z_PK INTEGER PRIMARY KEY, ZTITLE VARCHAR, ZSUBTITLE VARCHAR);
        CREATE TABLE IF NOT EXISTS ZADDITIONALASSETATTRIBUTES (Z_PK INTEGER PRIMARY KEY, ZASSET INTEGER, ZTIMEZONENAME VARCHAR, ZTIMEZONEOFFSET INTEGER,
            ZORIGINALFILENAME VARCHAR, ZCAMERACAPTUREDEVICE INTEGER, ZIMPORTEDBY INTEGER);
        INSERT OR IGNORE INTO ZMOMENT VALUES (1, '墨田区', ''), (2, 'よみうりランド', '稲城市');
    """)
    conn.execute("DELETE FROM ZASSET"); conn.execute("DELETE FROM ZADDITIONALASSETATTRIBUTES")
    for (pk, uuid, created, added, modified, lat, lon, kind, subtype, fav, trashed, hidden, moment, origname) in rows:
        conn.execute("INSERT INTO ZASSET VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                     (pk, uuid, created - APPLE, added - APPLE, modified - APPLE, lat, lon, kind, subtype, fav, trashed, hidden, 14.5 if kind == 1 else 0.0, 4032, 3024,
                      "com.apple.quicktime-movie" if kind == 1 else "public.heic", 12, moment))
        conn.execute("INSERT INTO ZADDITIONALASSETATTRIBUTES VALUES (?,?,?,?,?,?,?)", (pk, pk, "GMT+0900", 32400, origname, 0, 12))
    conn.commit(); conn.close()


def _ts(s: str) -> float:
    return datetime.fromisoformat(s).timestamp()


def test_collector_photo_items_watermark_updates_and_hidden(tmp_path):
    col = _collector("collector_photos")
    lib = tmp_path / "lib.photoslibrary"
    base = [
        (1, "A-1", _ts("2026-11-08T10:00:00+09:00"), _ts("2026-11-08T10:00:05+09:00"), _ts("2026-11-08T10:00:05+09:00"), 35.71, 139.81, 0, 2, 0, 0, 0, 1, "IMG_0001.heic"),
        (2, "A-2", _ts("2026-11-08T11:00:00+09:00"), _ts("2026-11-08T11:00:05+09:00"), _ts("2026-11-08T11:00:05+09:00"), -180.0, -180.0, 1, 0, 0, 0, 0, 1, "IMG_0002.mov"),
        (3, "A-3", _ts("2026-11-08T12:00:00+09:00"), _ts("2026-11-08T12:00:05+09:00"), _ts("2026-11-08T12:00:05+09:00"), 35.0, 139.0, 0, 0, 0, 0, 1, 2, "IMG_0003.heic"),   # 隐藏照作为 trashed=True 脱敏墓碑上送，撤下已入库副本
    ]
    _fake_library(lib, base)
    items, st = col.photo_items(str(lib), {})
    assert [x["uuid"] for x in items] == ["A-1", "A-2", "A-3"] and st["pk"] == 3
    a1, a2, a3 = items
    assert a1["live"] and a1["place"] == "墨田区" and a1["lat"] == 35.71 and a1["tz_offset"] == 32400 and a1["taken_at"].startswith("2026-11-08T01:00:00")
    assert a2["kind"] == "video" and a2["lat"] is None and a2["lon"] is None and a2["duration"] == 14.5
    assert a3["trashed"] is True and a3["place"] == "" and a3["lat"] is None and a3["filename"] == ""
    assert col.photo_items(str(lib), st) == ([], st)                       # 数据库没动：连库都不开
    # 新进一张 + 老的一张改成收藏（ZMODIFICATIONDATE 往后走）
    _fake_library(lib, base + [(4, "A-4", _ts("2026-11-08T13:00:00+09:00"), _ts("2026-11-08T13:00:05+09:00"), _ts("2026-11-08T13:00:05+09:00"), 35.7, 139.8, 0, 0, 1, 0, 0, 2, "IMG_0004.heic")])
    conn = sqlite3.connect(str(lib / "database" / "Photos.sqlite"))
    conn.execute("UPDATE ZASSET SET ZFAVORITE=1, ZMODIFICATIONDATE=? WHERE Z_PK=1", (_ts("2026-11-08T14:00:00+09:00") - APPLE,)); conn.commit(); conn.close()
    items2, st2 = col.photo_items(str(lib), st)
    assert sorted(x["uuid"] for x in items2) == ["A-1", "A-4"] and st2["pk"] == 4 and st2["mod"] > st["mod"]
    assert next(x for x in items2 if x["uuid"] == "A-1")["favorite"] is True
    # 灌历史：按拍摄日期全给，已有水位不动
    hist, st3 = col.photo_items(str(lib), st2, since=date(2026, 11, 8))
    assert len(hist) == 4 and st3["pk"] == st2["pk"]
    evs = col.photo_events("mb", items2, "run1")
    assert len(evs) == 1 and evs[0]["kind"] == "photos" and evs[0]["urgency"] == "quiet" and "よみうりランド" in evs[0]["title"] and len(evs[0]["payload"]["items"]) == 2


def test_collector_main_photos_first_run_then_sends(tmp_path, monkeypatch):
    col = _collector("collector_photos_main")
    monkeypatch.setattr(col, "STATE_DIR", str(tmp_path / "state"))
    monkeypatch.setattr(col, "LOG", str(tmp_path / "log"))
    monkeypatch.setattr(col, "keychain", lambda *a, **k: "hk_test")
    sent: list[list[dict]] = []
    monkeypatch.setattr(col, "post", lambda server, key, evs: sent.append(evs) or {"events": [{"created": True} for _ in evs]})
    lib = tmp_path / "lib.photoslibrary"
    _fake_library(lib, [(1, "P-1", _ts("2026-11-08T10:00:00+09:00"), _ts("2026-11-08T10:00:05+09:00"), _ts("2026-11-08T10:00:05+09:00"), 35.7, 139.8, 0, 0, 0, 0, 0, 1, "a.heic")])
    monkeypatch.setattr("sys.argv", ["c", "--photos", str(lib), "--name", "t"])
    assert col.main() == 0
    state = json.load(open(tmp_path / "state" / "collector-t.json"))
    assert state["photos"]["pk"] == 1 and state["files"] == {}
    assert sent == []                                                     # 第一次什么都不送
    _fake_library(lib, [(1, "P-1", _ts("2026-11-08T10:00:00+09:00"), _ts("2026-11-08T10:00:05+09:00"), _ts("2026-11-08T10:00:05+09:00"), 35.7, 139.8, 0, 0, 0, 0, 0, 1, "a.heic"),
                        (2, "P-2", _ts("2026-11-08T10:30:00+09:00"), _ts("2026-11-08T10:30:05+09:00"), _ts("2026-11-08T10:30:05+09:00"), 35.7, 139.8, 0, 0, 0, 0, 0, 1, "b.heic")])
    assert col.main() == 0
    assert [e["kind"] for e in sent[0]] == ["photos", "heartbeat"] and [x["uuid"] for x in sent[0][0]["payload"]["items"]] == ["P-2"]
    assert json.load(open(tmp_path / "state" / "collector-t.json"))["photos"]["pk"] == 2
    # 照片库读不了（没权限 / 不存在）：记日志、退出 1、水位不动
    monkeypatch.setattr("sys.argv", ["c", "--photos", str(tmp_path / "nope.photoslibrary"), "--name", "t"])
    assert col.main() == 1 and json.load(open(tmp_path / "state" / "collector-t.json"))["photos"]["pk"] == 2
    assert "读不了照片库" in (tmp_path / "log").read_text(encoding="utf-8")


def test_collector_watchdog_fires_and_logs(tmp_path, monkeypatch):
    """一轮跑太久（iCloud 目录 opendir 卡死）：看门狗记日志、强制退出，launchd 下一分钟重来。"""
    import threading as _threading
    col = _collector("collector_watchdog")
    monkeypatch.setattr(col, "LOG", str(tmp_path / "log"))
    fired: list[int] = []
    done = _threading.Event()
    col.start_watchdog(0.05, exit_fn=lambda code: (fired.append(code), done.set()))
    assert done.wait(2) and fired == [3] and "看门狗" in (tmp_path / "log").read_text(encoding="utf-8")
    t = col.start_watchdog(60, exit_fn=lambda code: fired.append(code))
    t.cancel()


def test_collector_main_does_not_arm_watchdog(tmp_path, monkeypatch):
    """看门狗只在脚本入口装，main() 本身不装（2026-11-09：导入采集器的测试调 main()，120 秒后整个 pytest 被 os._exit(3) 杀掉）。"""
    import threading as _threading
    col = _collector("collector_no_watchdog")
    monkeypatch.setattr(col, "STATE_DIR", str(tmp_path / "state"))
    monkeypatch.setattr(col, "LOG", str(tmp_path / "log"))
    vault = tmp_path / "vault"; vault.mkdir(); (vault / "a.md").write_text("一篇", encoding="utf-8")
    monkeypatch.setattr("sys.argv", ["c", "--vault", str(vault), "--name", "t"])
    before = {t for t in _threading.enumerate() if isinstance(t, _threading.Timer)}
    col.main()
    assert {t for t in _threading.enumerate() if isinstance(t, _threading.Timer)} - before == set()


@pytest.mark.asyncio(loop_scope="session")
async def test_mac_photos_rule_lands_and_day_summary(pool, clean, settings):
    env = _env(pool, settings)
    items = [
        {"uuid": "U-1", "taken_at": "2026-11-08T01:00:00+00:00", "tz_offset": 32400, "lat": 35.71, "lon": 139.81, "place": "墨田区", "kind": "photo", "live": True, "favorite": False, "trashed": False, "filename": "IMG_1.heic", "camera": "back"},
        {"uuid": "U-2", "taken_at": "2026-11-08T03:00:00+00:00", "tz_offset": 32400, "place": "墨田区", "kind": "video", "duration": 14.5, "favorite": True},
        {"uuid": "U-3", "taken_at": "2026-11-08T16:30:00+00:00", "tz_offset": 32400, "place": "台东区", "kind": "photo"},            # 东京时间已经是 11-09
        {"uuid": "U-4", "taken_at": "2026-11-08T05:00:00+00:00", "tz_offset": 32400, "kind": "photo", "trashed": True},             # 废纸篓里的不算
        {"uuid": "", "taken_at": "2026-11-08T05:00:00+00:00"},                                                                        # 没 uuid 跳过
    ]
    async with pool.acquire() as c:
        await events.ingest(c, env.sealer, source="mac", kind="photos", payload={"library": "macbook", "items": items}, actor="key:mac", external_id="p1")
        await events.ingest(c, env.sealer, source="mac", kind="photos", payload={"library": "macbook"}, actor="key:mac", external_id="p-bad")
    stats = await events.route_pending(env)
    assert stats["routed"] == 1 and stats["failed"] == 1
    async with pool.acquire() as c:
        rows = {r["uuid"]: r for r in await c.fetch("SELECT * FROM photo_assets ORDER BY uuid")}
        assert set(rows) == {"U-1", "U-2", "U-3", "U-4"}
        assert rows["U-1"]["on_date"].isoformat() == "2026-11-08" and rows["U-3"]["on_date"].isoformat() == "2026-11-09"
        assert env.sealer.open(rows["U-1"]["place"]) == "墨田区" and env.sealer.open(rows["U-1"]["latitude"]) == "35.71000" and rows["U-1"]["live"] is True
        assert rows["U-2"]["kind"] == "video" and rows["U-2"]["favorite"] is True and rows["U-2"]["latitude"] == ""
        s = await photos.summary(c, env.sealer, date(2026, 11, 8))
        assert s["count"] == 2 and s["videos"] == 1 and s["favorites"] == 1 and s["video_seconds"] == 14 and s["places"] == [{"name": "墨田区", "count": 2}]
        assert s["first_at"].startswith("2026-11-08T01:00") and s["last_at"].startswith("2026-11-08T03:00")
        d = await daylog.day(c, env.sealer, date(2026, 11, 8))
        assert d["photos"]["count"] == 2
        # 再送一遍同一张：收藏变了就更新，地名空的不覆盖
        await events.ingest(c, env.sealer, source="mac", kind="photos", actor="key:mac", external_id="p2",
                            payload={"library": "macmini", "items": [{"uuid": "U-1", "taken_at": "2026-11-08T01:00:00+00:00", "tz_offset": 32400, "favorite": True, "place": ""}]})
    await events.route_pending(env)
    async with pool.acquire() as c:
        r = await c.fetchrow("SELECT favorite, place, library FROM photo_assets WHERE uuid='U-1'")
        assert r["favorite"] is True and env.sealer.open(r["place"]) == "墨田区" and r["library"] == "macbook"
        note = json.loads(await c.fetchval("SELECT note FROM events WHERE external_id='p2'"))
        assert note == {"added": 0, "updated": 1, "skipped": 0}
        ds = await photos.days(c, env.sealer, date(2026, 11, 1), date(2026, 11, 30))
        assert [x["on_date"] for x in ds] == ["2026-11-08", "2026-11-09"]
        assert (await photos.status(c))["count"] == 3

        # 回归（#12-一.3 + #15-P1）：
        # 1) 已入库照片 U-1 在系统照片修改拍摄日期至 2026-11-05 -> 重归档更新 taken_at/tz_offset/on_date，并同时标脏新旧两日 life_dirty；
        # 2) 已入库照片 U-2 在系统照片设为隐藏（采集器作 trashed=True 上送） -> 同步从箱庭撤下。
        await c.execute("DELETE FROM life_dirty")
        col = _collector("collector_photos_rearchive")
        lib = settings.blob_dir if hasattr(settings, "blob_dir") else None
        del lib
        import tempfile
        from pathlib import Path
        with tempfile.TemporaryDirectory() as td:
            plib = Path(td) / "re.photoslibrary"
            _fake_library(plib, [
                (1, "U-1", _ts("2026-11-08T10:00:00+09:00"), _ts("2026-11-08T10:00:05+09:00"), _ts("2026-11-08T10:00:05+09:00"), 35.71, 139.81, 0, 0, 1, 0, 0, 1, "IMG_1.heic"),
                (2, "U-2", _ts("2026-11-08T12:00:00+09:00"), _ts("2026-11-08T12:00:05+09:00"), _ts("2026-11-08T12:00:05+09:00"), 35.71, 139.81, 1, 0, 1, 0, 0, 1, "IMG_2.mov"),
            ])
            _, st0 = col.photo_items(str(plib), {})
            sq = sqlite3.connect(str(plib / "database" / "Photos.sqlite"))
            sq.execute(
                "UPDATE ZASSET SET ZDATECREATED=?, ZMODIFICATIONDATE=? WHERE Z_PK=1",
                (_ts("2026-11-05T15:30:00+09:00") - APPLE, _ts("2026-11-09T09:00:00+09:00") - APPLE),
            )
            sq.execute("UPDATE ZADDITIONALASSETATTRIBUTES SET ZTIMEZONEOFFSET=0 WHERE ZASSET=1")
            sq.execute(
                "UPDATE ZASSET SET ZHIDDEN=1, ZMODIFICATIONDATE=? WHERE Z_PK=2",
                (_ts("2026-11-09T09:05:00+09:00") - APPLE,),
            )
            sq.commit()
            sq.close()
            inc_items, _ = col.photo_items(str(plib), st0)
            evs_inc = col.photo_events("macbook", inc_items, "run2")
        for ev in evs_inc:
            await events.ingest(c, env.sealer, source=ev["source"], kind=ev["kind"], payload=ev["payload"], actor="key:mac", external_id=ev["external_id"])
    await events.route_pending(env)
    async with pool.acquire() as c:
        u1 = await c.fetchrow("SELECT taken_at, tz_offset, on_date, trashed FROM photo_assets WHERE uuid='U-1'")
        u2 = await c.fetchrow("SELECT on_date, trashed FROM photo_assets WHERE uuid='U-2'")
        dirty_set = {r["local_day"].isoformat() for r in await c.fetch("SELECT local_day FROM life_dirty")}
        s_old = await photos.summary(c, env.sealer, date(2026, 11, 8))
        s_new = await photos.summary(c, env.sealer, date(2026, 11, 5))
    assert u1["on_date"] == date(2026, 11, 5) and u1["tz_offset"] == 0 and u1["trashed"] is False
    assert u2["trashed"] is True
    assert {"2026-11-05", "2026-11-08"} <= dirty_set
    assert s_old["count"] == 0 and s_new["count"] == 1


def _gh(event: str, body: dict, secret: str = "s3cret", delivery: str = "d-1", sign: bool = True) -> tuple[dict, bytes]:
    raw = json.dumps(body).encode()
    h = {"X-GitHub-Event": event, "X-GitHub-Delivery": delivery, "Content-Type": "application/json"}
    if sign:
        h["X-Hub-Signature-256"] = github_hook.sign(secret, raw)
    return h, raw


REPO = {"full_name": "example-owner/alife", "stargazers_count": 3}


def test_github_summarize_cases():
    me = "example-owner"
    s = github_hook.summarize("push", {"repository": REPO, "sender": {"login": me}, "ref": "refs/heads/main", "pusher": {"name": me},
                                       "commits": [{"id": "abcdef1234567", "message": "修采集器\n\n细节", "author": {"name": "demo_user"}, "timestamp": "2026-11-08T10:00:00+09:00"}] * 3}, me)
    assert s["kind"] == "push" and s["payload"]["self"] and s["payload"]["branch"] == "main" and s["payload"]["commit_count"] == 3 and s["payload"]["commits"][0] == {"sha": "abcdef1", "message": "修采集器", "author": "demo_user"}
    assert s["title"].startswith("example-owner/alife · main · 3 次提交：修采集器") and s["occurred_at"] == "2026-11-08T10:00:00+09:00"
    bad = github_hook.summarize("workflow_run", {"action": "completed", "repository": REPO, "sender": {"login": me},
                                                 "workflow_run": {"name": "tests", "status": "completed", "conclusion": "failure", "head_branch": "main", "html_url": "https://x", "run_number": 7, "updated_at": "2026-11-08T01:00:00Z"}}, me)
    assert bad["kind"] == "workflow_run.failure" and bad["urgency"] == "quiet" and bad["payload"]["bad"] and bad["title"].startswith("CI 红了")
    osv = github_hook.summarize("workflow_run", {"action": "completed", "repository": {"full_name": "example-owner/mano-hermes"}, "sender": {"login": "github-actions[bot]"},
                                                 "workflow_run": {"name": "OSV-Scanner", "status": "completed", "conclusion": "failure", "head_branch": "main", "html_url": "https://x/osv", "run_number": 12, "updated_at": "2026-12-01T00:05:00Z"}}, me)
    assert osv["kind"] == "workflow_run.failure" and osv["urgency"] == "quiet" and osv["payload"]["bad"] and "OSV-Scanner" in osv["title"]
    assert github_hook.summarize("workflow_run", {"action": "requested", "repository": REPO, "sender": {"login": me}, "workflow_run": {"name": "t"}}, me) is None
    assert github_hook.summarize("check_run", {"repository": REPO}, me) is None
    pr = github_hook.summarize("pull_request", {"action": "review_requested", "repository": REPO, "sender": {"login": "someone"},
                                                "pull_request": {"number": 12, "title": "加日历", "html_url": "https://x/12", "user": {"login": "someone"}, "base": {"ref": "main"}, "head": {"ref": "f"}}}, me)
    assert pr["kind"] == "pull_request.review_requested" and pr["urgency"] == "normal" and "请你 review" in pr["title"] and not pr["payload"]["self"]
    merged = github_hook.summarize("pull_request", {"action": "closed", "repository": REPO, "sender": {"login": me}, "pull_request": {"number": 12, "title": "加日历", "merged": True}}, me)
    assert merged["kind"] == "pull_request.merged" and "合并了" in merged["title"]
    assert github_hook.summarize("pull_request", {"action": "synchronize", "repository": REPO, "sender": {"login": me}, "pull_request": {"number": 12}}, me) is None
    issue = github_hook.summarize("issues", {"action": "opened", "repository": REPO, "sender": {"login": "other"}, "issue": {"number": 3, "title": "崩了", "body": "x" * 1000, "html_url": "https://x/3", "user": {"login": "other"}}}, me)
    assert issue["urgency"] == "normal" and len(issue["payload"]["body"]) == 400
    sec = github_hook.summarize("dependabot_alert", {"action": "created", "repository": REPO, "sender": {"login": "github"},
                                                      "alert": {"state": "open", "security_advisory": {"severity": "high", "summary": "RCE in foo"}, "html_url": "https://x"}}, me)
    assert sec["urgency"] == "urgent" and "安全告警" in sec["title"]
    star = github_hook.summarize("star", {"action": "created", "repository": REPO, "sender": {"login": "fan"}}, me)
    assert star["title"] == "fan star 了 example-owner/alife" and star["urgency"] == "quiet"
    assert github_hook.summarize("star", {"action": "deleted", "repository": REPO, "sender": {"login": "fan"}}, me) is None
    ping = github_hook.summarize("ping", {"zen": "Keep it logically awesome.", "repository": REPO, "sender": {"login": me}}, me)
    assert ping["title"].startswith("GitHub webhook 已连接")
    assert github_hook.verify("k", b"body", github_hook.sign("k", b"body")) and not github_hook.verify("k", b"body", "sha256=00") and not github_hook.verify("", b"body", None)


@pytest.mark.asyncio(loop_scope="session")
async def test_github_webhook_endpoint_and_rules(pool, clean, settings):
    me = "example-owner"
    s = settings.model_copy(update={"github_webhook_secret": type(settings.seal_key)("s3cret"), "github_login": me})
    env = _env(pool, s)
    with TestClient(server.build_app(s), client=("127.0.0.1", 5000)) as tc:
        h, raw = _gh("ping", {"zen": "x", "repository": REPO, "sender": {"login": me}}, sign=False)
        assert tc.post("/api/connectors/github", content=raw, headers=h).status_code == 401
        h, raw = _gh("ping", {"zen": "x", "repository": REPO, "sender": {"login": me}}, secret="wrong")
        assert tc.post("/api/connectors/github", content=raw, headers=h).status_code == 401
        h, raw = _gh("ping", {"zen": "x", "repository": REPO, "sender": {"login": me}}, delivery="d-ping")
        r = tc.post("/api/connectors/github", content=raw, headers=h)
        assert r.status_code == 200 and r.json()["created"] is True
        assert tc.post("/api/connectors/github", content=raw, headers=h).json()["created"] is False          # 同一个 delivery 再送：不重复
        h, raw = _gh("check_run", {"repository": REPO}, delivery="d-noise")
        assert tc.post("/api/connectors/github", content=raw, headers=h).json() == {"ignored": True, "event": "check_run"}
        h, raw = _gh("push", {"repository": REPO, "sender": {"login": me}, "ref": "refs/heads/main", "pusher": {"name": me},
                              "commits": [{"id": "1234567abc", "message": "x", "timestamp": "2026-11-08T18:00:00+09:00"}] * 2}, delivery="d-push")
        assert tc.post("/api/connectors/github", content=raw, headers=h).status_code == 200
        h, raw = _gh("workflow_run", {"action": "completed", "repository": REPO, "sender": {"login": me},
                                      "workflow_run": {"name": "tests", "status": "completed", "conclusion": "failure", "head_branch": "main", "html_url": "https://x", "updated_at": "2026-11-08T09:30:00Z"}}, delivery="d-ci")
        assert tc.post("/api/connectors/github", content=raw, headers=h).status_code == 200
        h, raw = _gh("workflow_run", {"action": "completed", "repository": {"full_name": "example-owner/mano-hermes"}, "sender": {"login": "github-actions[bot]"},
                                      "workflow_run": {"name": "OSV-Scanner", "status": "completed", "conclusion": "failure", "head_branch": "main", "html_url": "https://x/osv", "updated_at": "2026-11-08T09:35:00Z"}}, delivery="d-osv")
        assert tc.post("/api/connectors/github", content=raw, headers=h).status_code == 200
        h, raw = _gh("dependabot_alert", {"action": "created", "repository": REPO, "sender": {"login": "github"},
                                          "alert": {"state": "open", "security_advisory": {"severity": "high", "summary": "RCE in foo"}, "html_url": "https://x/sec"}}, delivery="d-sec")
        assert tc.post("/api/connectors/github", content=raw, headers=h).status_code == 200
        h, raw = _gh("issues", {"action": "opened", "repository": REPO, "sender": {"login": "other"}, "issue": {"number": 3, "title": "崩了", "html_url": "https://x/3", "user": {"login": "other"}, "updated_at": "2026-11-08T09:40:00Z"}}, delivery="d-issue")
        assert tc.post("/api/connectors/github", content=raw, headers=h).status_code == 200
        h, raw = _gh("issue_comment", {"action": "created", "repository": REPO, "sender": {"login": me}, "issue": {"number": 3, "title": "崩了"}, "comment": {"body": "看看", "created_at": "2026-11-08T09:50:00Z"}}, delivery="d-mycomment")
        assert tc.post("/api/connectors/github", content=raw, headers=h).status_code == 200
        h, raw = _gh("push", {"repository": REPO}, delivery="d-notjson")
        assert tc.post("/api/connectors/github", content=b"{bad", headers={**h, "X-Hub-Signature-256": github_hook.sign("s3cret", b"{bad")}).status_code == 400
    await events.route_pending(env)
    async with pool.acquire() as c:
        rows = {r["external_id"]: r for r in await c.fetch("SELECT external_id, status, urgency, routed_to, kind FROM events WHERE source='github'")}
        assert rows["d-ping"]["status"] == "routed" and rows["d-ping"]["routed_to"] == "github"
        assert rows["d-push"]["status"] == "routed" and rows["d-push"]["urgency"] == "quiet"
        assert rows["d-ci"]["status"] == "routed" and rows["d-ci"]["routed_to"] == "github" and rows["d-ci"]["urgency"] == "quiet" and rows["d-ci"]["kind"] == "workflow_run.failure"
        assert rows["d-osv"]["status"] == "routed" and rows["d-osv"]["routed_to"] == "github" and rows["d-osv"]["urgency"] == "quiet" and rows["d-osv"]["kind"] == "workflow_run.failure"
        assert rows["d-sec"]["status"] == "inbox" and rows["d-sec"]["urgency"] == "urgent"
        assert rows["d-issue"]["status"] == "inbox" and rows["d-issue"]["urgency"] == "normal"
        assert rows["d-mycomment"]["status"] == "routed" and rows["d-mycomment"]["urgency"] == "quiet"
        inbox = await events.inbox(c, env.sealer)
        assert {x["title"][:4] for x in inbox} == {"安全告警", "Issu"}
        # 常规 workflow_run 失败不会进 shield_events / 紧急唤醒，安全告警照常紧急直推虹夏
        shield_kinds = [r["kind"] for r in await c.fetch("SELECT kind FROM shield_events WHERE source='github'")]
        assert "workflow_run.failure" not in shield_kinds
        assert "dependabot_alert.created" in shield_kinds
        today = await events.github_today(c, env.sealer, date(2026, 11, 8), "Asia/Tokyo")
        # ping 和 dependabot_alert 没有时间戳，按收到的时刻算：只有在东京 11-08 当天跑测试它们才落在这一天（2026-11-09 修掉对日期的依赖）
        from zoneinfo import ZoneInfo
        ping_today = datetime.now(ZoneInfo("Asia/Tokyo")).date() == date(2026, 11, 8)
        by_repo = {r["repo"]: r for r in today["repos"]}
        assert by_repo["example-owner/alife"] == {"repo": "example-owner/alife", "commits": 2, "pushes": 1, "ci_failed": 1, "ci_passed": 0, "items": 2 + (2 if ping_today else 0)}
        assert by_repo["example-owner/mano-hermes"] == {"repo": "example-owner/mano-hermes", "commits": 0, "pushes": 0, "ci_failed": 1, "ci_passed": 0, "items": 0}
        assert today["waiting"] == 1 + (1 if ping_today else 0)
    # 没配密钥：503，什么都不收
    with TestClient(server.build_app(settings), client=("127.0.0.1", 5000)) as tc:
        h, raw = _gh("ping", {"zen": "x"}, delivery="d-nocfg")
        assert tc.post("/api/connectors/github", content=raw, headers=h).status_code == 503


# ---------- 年轮变更流的 keepalive 心跳（2026-11-11 ACT-402） ----------
# 回归：年轮每 15~30 秒发一行 ": keepalive"，流上安静时 run_nenrin_feed 既收不到 change 也不读超时，
# 以前只有 change 才记 nenrin_feed 心跳，年轮静默 5 分钟 /health/deep 就把活着的它判成假死、返回 503。

class _Lines:
    """一根假的流：每产出一行，假时钟走 step 秒。"""

    def __init__(self, lines, clock, step=1.0):
        self.lines, self.clock, self.step = list(lines), clock, step

    def __aiter__(self):
        return self._gen()

    async def _gen(self):
        for line in self.lines:
            self.clock.t += self.step
            yield line


class _Clock:
    t = 1000.0

    def __call__(self):
        return self.t


@pytest.mark.asyncio(loop_scope="session")
async def test_keepalive_refreshes_the_heartbeat_but_is_throttled(pool, clean, settings, monkeypatch):
    env = _env(pool, settings)
    beats, pulls = [], []
    real = events.heartbeat

    async def counting(conn, name, note=""):
        beats.append((name, note))
        await real(conn, name, note)

    async def fake_pull(e, max_pages=50):
        pulls.append(1)
        return {}
    monkeypatch.setattr(events, "heartbeat", counting)
    monkeypatch.setattr(events, "pull_nenrin", fake_pull)
    clock = _Clock()
    # 年轮静默 10 分钟：每秒一行 keepalive（600 行），不是每帧写库，约每 30 秒一次
    await events.consume_nenrin_stream(env, _Lines([": keepalive"] * 600, clock), clock=clock)
    feed = [b for b in beats if b[0] == "nenrin_feed"]
    assert pulls == [] and 18 <= len(feed) <= 20, len(feed)
    assert all(b == ("nenrin_feed", "keepalive") for b in feed)
    # 年轮待办跟进并进了同一个循环（2026-11-15）：它的杂事和 follow 心跳也按同样的节奏跑，不是每帧跑
    follow = [b for b in beats if b[0] == "follow"]
    assert 18 <= len(follow) <= 20 and all(b == ("follow", "chores") for b in follow), follow
    assert {b[0] for b in beats} == {"nenrin_feed", "follow"}
    async with pool.acquire() as c:
        from hakoniwa import db as _db
        ages = await _db.heartbeats(c)
    assert ages["nenrin_feed"] < 5 and ages["follow"] < 5, "静默 10 分钟后两个心跳仍是新的，/health/deep 的阈值是 300 秒"


@pytest.mark.asyncio(loop_scope="session")
async def test_stream_only_acts_on_change_events_and_comments(pool, clean, settings, monkeypatch):
    env = _env(pool, settings)
    pulls, beats = [], []

    async def fake_pull(e, max_pages=50):
        pulls.append(1)
        return {}

    async def fake_beat(conn, name, note=""):
        beats.append(name)
    monkeypatch.setattr(events, "pull_nenrin", fake_pull)
    monkeypatch.setattr(events, "heartbeat", fake_beat)
    clock = _Clock()
    lines = ["event: change", 'data: {"seq": 1}', "", "event: ping", "data: x", "id: 7", ": keepalive"]
    await events.consume_nenrin_stream(env, _Lines(lines, clock, step=0.1), clock=clock)
    assert pulls == [1], "只有 change 事件触发拉取；data/id/空行/别的事件不动"
    assert beats == [], "距上次拉取不到 30 秒，keepalive 不写库"
    clock.t += 31
    await events.consume_nenrin_stream(env, _Lines([": keepalive", ": keepalive"], clock, step=0.1), clock=clock)
    assert beats == [], beats   # 每根新流都从「刚拉完一遍」起算 30 秒，不会一连上就写库
    clock2 = _Clock()
    await events.consume_nenrin_stream(env, _Lines([": keepalive"], clock2, step=45), clock=clock2)
    assert beats == ["nenrin_feed", "follow"]


def test_run_nenrin_feed_uses_the_keepalive_consumer():
    import inspect
    src = inspect.getsource(events.run_nenrin_feed)
    assert "consume_nenrin_stream" in src and "keepalive" in inspect.getsource(events)
