"""2026-11-08 信息流第一步：统一事件进料口（去重、按规则落地、收件箱）、年轮变更流订阅、实时事件流、Web Push 订阅、Gmail historyId 增量。"""

from __future__ import annotations

import json
import threading
import time
from datetime import date, datetime, timedelta, timezone

import httpx
import pytest
from starlette.testclient import TestClient

from hakoniwa import events, gcal, mail, notify, server
from hakoniwa.auth import create_key
from hakoniwa.seal import Sealer

from fakes import FakeNenrin
from test_mail import FakeGoogle, gmail_msg

NOW = datetime(2026, 11, 8, 9, 0, tzinfo=timezone.utc)


def _env(pool, settings, fake: FakeNenrin | None = None) -> events.Env:
    sealer = Sealer(settings.seal_key.get_secret_value())
    nen = server.NenrinClient(settings, transport=httpx.MockTransport(fake.handler)) if fake else None
    return events.Env(pool, sealer, settings, nen, None, None, lambda: NOW.date())


def _change(fid: int, category: str, project: str, text: str, kind: str = "created", by: str = "claude-code-mac") -> dict:
    return {"kind": kind, "at": f"2026-11-08T0{fid % 10}:00:00+00:00", "superseded_by": None, "closure_kind": None,
            "fact": {"id": fid, "version": 1, "project": project, "category": category, "text": text, "evidence_date": "2026-11-08",
                     "source_kind": "agent_report", "created_by": by, "created_at": "2026-11-08T00:00:00+00:00", "expires_at": None, "durability": "default"}}


@pytest.mark.asyncio(loop_scope="session")
async def test_ingest_dedupes_and_wallet_lands_as_transaction(pool, clean, settings):
    env = _env(pool, settings)
    tx = {"amount": "1,280", "currency": "JPY", "merchant": "セブンイレブン", "card": "Visa", "at": "2026-11-08T12:30:00+09:00"}
    async with pool.acquire() as c:
        a = await events.ingest(c, env.sealer, source="wallet", kind="transaction", payload=tx, actor="key:phone", external_id="apay-1")
        b = await events.ingest(c, env.sealer, source="wallet", kind="transaction", payload=tx, actor="key:phone", external_id="apay-1")
        n1 = await events.ingest(c, env.sealer, source="github", kind="push", payload={"repo": "x", "n": 1}, actor="key:gh")   # 没编号：按内容去重
        n2 = await events.ingest(c, env.sealer, source="github", kind="push", payload={"repo": "x", "n": 1}, actor="key:gh")
        with pytest.raises(Exception, match="source 和 kind"):
            await events.ingest(c, env.sealer, source="Bad Name", kind="x", payload={}, actor="k")
        assert (await c.fetchval("SELECT payload FROM events WHERE id=$1", a["id"])).startswith("enc:v1:")   # 正文封存
    assert a["created"] and not b["created"] and a["id"] == b["id"] and n1["created"] and not n2["created"]
    stats = await events.route_pending(env)
    assert stats["routed"] == 1 and stats["inbox"] == 1
    async with pool.acquire() as c:
        t = await c.fetchrow("SELECT amount, currency, merchant, direction, source, on_date FROM transactions")
        assert float(t["amount"]) == 1280 and t["currency"] == "JPY" and t["merchant"] == "セブンイレブン" and t["direction"] == "支出" and t["source"] == "connector:apple-pay"
        assert t["on_date"].isoformat() == "2026-11-08"
        ev = await c.fetchrow("SELECT status, routed_to, urgency FROM events WHERE id=$1", a["id"])
        assert ev["status"] == "routed" and ev["routed_to"].startswith("transactions:") and ev["urgency"] == "quiet"
        inbox = await events.inbox(c, env.sealer)
        assert [x["source"] for x in inbox] == ["github"] and inbox[0]["payload"] == {"repo": "x", "n": 1}
        assert await events.mark_done(c, inbox[0]["id"]) and not await events.mark_done(c, inbox[0]["id"])
        src = {s["source"]: s for s in await events.sources(c)}
        assert src["wallet"]["day"] == 1 and src["wallet"]["pending"] == 0 and src["github"]["stale"] is False
        await c.execute("INSERT INTO settings(key, value, updated_by) VALUES ('source.expect.health', '60', 'test')")
        src = {s["source"]: s for s in await events.sources(c)}
        assert src["health"]["stale"] is True and src["health"]["last_at"] is None   # 配了期望却从没来过：显出来


@pytest.mark.asyncio(loop_scope="session")
async def test_nenrin_feed_bootstraps_then_routes_by_rule(pool, clean, settings):
    fake = FakeNenrin()
    fake.changes = [_change(1, "verified", "年轮", "老的：第一次跑不该灌进来")]
    env = _env(pool, settings, fake)
    first = await events.pull_nenrin(env)
    async with pool.acquire() as c:
        assert await c.fetchval("SELECT count(*) FROM events") == 0 and first["ingested"] == 0
        assert await c.fetchval("SELECT value FROM settings WHERE key=$1", events.CURSOR_KEY) == "1"
    fake.changes += [
        _change(2, "next", "人生", "待用户：在手机上装快捷指令"),                       # 提到用户：紧急，进收件箱
        _change(3, "background", "用户画像与偏好", "用户偏好先看结论再看过程", by="cursor"),   # 别的 agent 的画像观察：进管家笔记
        _change(4, "verified", "人生", "人生自己写的", by="hakoniwa"),                 # 自己写的：跳过
        _change(5, "decision", "年轮", "年轮加变更推送", ),                              # 决定：只记不显（2026-11-16 起不进收件箱）
        _change(2, "next", "人生", "待用户：在手机上装快捷指令", kind="closed"),           # 关闭：不打扰
    ]
    second = await events.pull_nenrin(env)
    assert second["ingested"] == 5
    assert (await events.pull_nenrin(env))["ingested"] == 0   # 游标推进了，再拉没有新的
    stats = await events.route_pending(env)
    assert stats == {"routed": 0, "inbox": 1, "ignored": 4, "failed": 0, "notified": 0}   # 没配 VAPID、没接中台：只落库不推
    async with pool.acquire() as c:
        rows = {r["external_id"]: r for r in await c.fetch("SELECT external_id, status, urgency, routed_to, note FROM events")}
        # 2026-11-26：同批里 fact #2 已经闭环（closed），follow.take_changes 同步结案事件或降级为 normal 缓冲（不再 0 秒标 urgent 广播）
        assert rows["created:2:2026-11-08T02:00:00+00:00"]["status"] == "inbox" and rows["created:2:2026-11-08T02:00:00+00:00"]["urgency"] == "normal"
        # 2026-11-26 记忆架构治本（阶段 1）：年轮画像不再反向抄镜像进 butler_notes
        assert rows["created:3:2026-11-08T03:00:00+00:00"]["status"] == "ignored" and "身份层" in rows["created:3:2026-11-08T03:00:00+00:00"]["note"]
        assert rows["created:4:2026-11-08T04:00:00+00:00"]["status"] == "ignored" and "自己" in rows["created:4:2026-11-08T04:00:00+00:00"]["note"]
        assert rows["created:5:2026-11-08T05:00:00+00:00"]["urgency"] == "quiet"
        assert rows["created:5:2026-11-08T05:00:00+00:00"]["status"] == "ignored" and "只记不显" in rows["created:5:2026-11-08T05:00:00+00:00"]["note"]
        assert rows["closed:2:2026-11-08T02:00:00+00:00"]["status"] == "ignored"
        assert await c.fetchval("SELECT body FROM butler_notes WHERE key='nenrin:3'") is None
        inbox = await events.inbox(c, env.sealer)
        assert [x["urgency"] for x in inbox] == ["normal"] and inbox[0]["title"] == "年轮待办 · 人生"
    await env.nenrin.aclose()


@pytest.mark.asyncio(loop_scope="session")
async def test_ingest_api_stream_and_push_endpoints(pool, clean, settings, monkeypatch):
    fake = FakeNenrin()
    real_n = server.NenrinClient
    monkeypatch.setattr(server, "NenrinClient", lambda s: real_n(s, transport=httpx.MockTransport(fake.handler)))
    monkeypatch.setattr(server, "STREAM_PING", 3.0)
    s = settings.model_copy(update={"dev_owner": True, "vapid_public_key": "BPUB", "vapid_private_key": type(settings.vapid_private_key)("priv"),
                                    "vapid_subject": "mailto:owner@example.com"})
    async with pool.acquire() as c:
        key = await create_key(c, "shortcut-k", ["write"])
        ro = await create_key(c, "reader-k", ["read"])
    with TestClient(server.build_app(s), client=("127.0.0.1", 5000)) as tc:
        assert tc.post("/api/ingest", json={"source": "shortcut", "kind": "visit", "payload": {"place": "家", "event": "arrive"}}, headers={"Authorization": f"Bearer {ro}"}).status_code == 403
        rejected = tc.post("/api/ingest", headers={"Authorization": f"Bearer {key}"}, json={"events": [
            {"source": "atomic-audit", "kind": "valid"}, {"source": "atomic-audit", "kind": "bad kind"}]})
        assert rejected.status_code == 400
        assert tc.get("/api/events?source=atomic-audit").json()["events"] == []
        r = tc.post("/api/ingest", json={"events": [
            {"source": "shortcut", "kind": "visit", "external_id": "v1", "payload": {"place": "家", "event": "arrive", "at": "2026-11-08T19:00:00+09:00"}},
            {"source": "shortcut", "kind": "visit", "external_id": "v1", "payload": {"place": "家", "event": "arrive", "at": "2026-11-08T19:00:00+09:00"}},
            {"source": "mac", "kind": "clipboard", "path": "diary/2026-11-08.md"},   # 没包 payload：剩下的字段就是 payload；没规则的进收件箱
        ]}, headers={"Authorization": f"Bearer {key}"})
        assert r.status_code == 200 and [e["created"] for e in r.json()["events"]] == [True, False, True]
        assert tc.post("/api/ingest", json={"source": "x", "kind": "y", "payload": [], "urgency": "loud"}, headers={"Authorization": f"Bearer {key}"}).status_code == 400
        # 实时流：先等上面两条事件的后台路由落地，再用 once=1 接新投进来的 photo.added，避免撞上上一批路由完成通知
        for _ in range(50):
            if all(e["status"] != "new" for e in tc.get("/api/events").json()["events"]):
                break
            time.sleep(0.05)
        t = threading.Timer(0.3, lambda: tc.post("/api/ingest", json={"source": "mac", "kind": "photo.added", "payload": {"n": 1}}, headers={"Authorization": f"Bearer {key}"}))
        t.start()
        st = tc.get("/api/events/stream?once=1")
        t.join()
        lines = st.text.split("\n")
        assert lines[0] == "event: ready"
        seen = [json.loads(ln[6:]) for ln in lines if ln.startswith("data: ") and ln != "data: {}"]
        assert seen and seen[0]["source"] == "mac" and seen[0]["kind"] == "photo.added" and seen[0]["status"] == "new"
        for _ in range(50):   # 调度器是后台任务：给它一点时间把这两条 mac 事件落进收件箱
            if all(e["status"] == "inbox" for e in tc.get("/api/events?source=mac").json()["events"]):
                break
            time.sleep(0.1)
        assert tc.post("/api/events/route").json()["routed"] == 0
        ev = tc.get("/api/events?source=mac").json()
        assert [e["payload"] for e in ev["events"]] == [{"n": 1}, {"path": "diary/2026-11-08.md"}] and ev["push"] is True
        assert {x["source"] for x in ev["sources"]} == {"shortcut", "mac"}
        today = tc.get("/api/today").json()
        assert [e["source"] for e in today["events"]] == ["mac", "mac"]
        assert tc.post(f"/api/events/{today['events'][0]['id']}/done").json()["ok"] is True
        assert tc.get("/api/events?source=mac", headers={"Authorization": f"Bearer {ro}"}).json()["events"][0].get("payload") is None   # 没 sealed 看不到正文
        # 推送订阅
        assert tc.get("/api/push/vapid").json() == {"public_key": "BPUB", "ready": True}
        bad = tc.post("/api/push/subscribe", json={"subscription": {"endpoint": "http://x"}})
        assert bad.status_code == 400
        sub = {"endpoint": "https://push.example/abc", "keys": {"p256dh": "p", "auth": "a"}}
        assert tc.post("/api/push/subscribe", json={"subscription": sub, "device": "iPhone 主屏"}).json()["created"] is True
        assert tc.post("/api/push/subscribe", json={"subscription": sub, "device": "iPhone 主屏"}).json()["created"] is False
        # 发成功、订阅还在：返回的订阅列表要能放进 JSON（问题 #115：以前订阅的时间是 datetime，这里会 500）
        monkeypatch.setattr(notify, "_send", lambda st, row, body: 201)
        r = tc.post("/api/push/test")
        assert r.status_code == 200 and r.json()["sent"] == 1
        subs = r.json()["subscriptions"]
        assert [x["device"] for x in subs] == ["iPhone 主屏"] and isinstance(subs[0]["created_at"], str) and subs[0]["last_ok_at"]
        sent = []
        monkeypatch.setattr(notify, "_send", lambda st, row, body: sent.append(json.loads(body)) or 410)   # 设备取消了：410 就删订阅
        out = tc.post("/api/push/test").json()
        assert out["removed"] == 1 and sent[0]["title"] == "箱庭" and out["subscriptions"] == []
    async with pool.acquire() as c:
        assert await c.fetchval("SELECT count(*) FROM place_visits") == 1


def test_vapid_keys_generate_and_urgency_floor():
    k = notify.generate_vapid()
    assert set(k) == {"private", "public"} and k["public"].startswith("B") and "=" not in k["private"]


class HistoryGoogle(FakeGoogle):
    """带 history 接口的假 Gmail：profile 给当前 historyId，startHistoryId 太旧回 404。"""

    def __init__(self, msgs, added=(), history_id="500", expired=("1",)):
        super().__init__(msgs=msgs)
        self.added, self.history_id, self.expired = list(added), history_id, set(expired)

    def handler(self, req):
        if req.url.path.endswith("/profile"):
            return httpx.Response(200, json={"emailAddress": "me@example.com", "historyId": self.history_id})
        if req.url.path.endswith("/history"):
            self.calls.append((req.method, req.url.path, dict(req.url.params)))
            if req.url.params.get("startHistoryId") in self.expired:
                return httpx.Response(404, json={"error": {"code": 404}})
            recs = [{"id": "h1", "messagesAdded": [{"message": {"id": i, "labelIds": labels}} for i, labels in self.added]}]
            return httpx.Response(200, json={"history": recs, "historyId": "600"})
        return super().handler(req)


@pytest.mark.asyncio(loop_scope="session")
async def test_gmail_history_incremental_with_fallback(pool, clean, settings):
    sealer = Sealer(settings.seal_key.get_secret_value())
    m1 = gmail_msg("m1", "Receipt", "¥100", NOW)
    m9 = gmail_msg("m9", "New one", "hello", NOW)
    spam = gmail_msg("s1", "Spam", "buy", NOW)
    g = HistoryGoogle(msgs=[m1, m9, spam], added=[("m9", ["INBOX"]), ("s1", ["TRASH"])])
    async with pool.acquire() as c:
        await mail.save_client(c, sealer, "123-abc.apps.googleusercontent.com", "s", "owner:test")
        await c.execute("INSERT INTO mail_accounts(email, refresh_token, scope, connected_by) VALUES ('me@example.com', $1, $2, 'owner:test')", sealer.seal("rt"), mail.SCOPE)
    async with httpx.AsyncClient(transport=httpx.MockTransport(g.handler)) as http:
        assert await mail.sync(pool, sealer, http) == {"me@example.com": 3}   # 第一次：按时间搜（假 Gmail 把三封都列出来），顺便记下 historyId
        async with pool.acquire() as c:
            assert await c.fetchval("SELECT history_id FROM mail_accounts") == "500"
            await c.execute("DELETE FROM mail_messages WHERE id IN ('m9', 's1')")
        g.calls.clear()
        assert await mail.sync(pool, sealer, http) == {"me@example.com": 1}   # 第二次：走 history，只拿 m9，垃圾邮件 s1 不要
        paths = [p for _, p, _ in g.calls]
        assert any(p.endswith("/history") for p in paths) and not any(p.endswith("/messages") for p in paths)
        async with pool.acquire() as c:
            assert await c.fetchval("SELECT history_id FROM mail_accounts") == "600"
            assert await c.fetchval("SELECT count(*) FROM mail_messages WHERE id='s1'") == 0
            await c.execute("UPDATE mail_accounts SET history_id='1'")
            await c.execute("DELETE FROM mail_messages")
        g.calls.clear()
        assert await mail.sync(pool, sealer, http) == {"me@example.com": 3}   # historyId 过期：退回按时间搜，再记下新的
        assert any(p.endswith("/messages") for _, p, _ in g.calls)
        async with pool.acquire() as c:
            assert await c.fetchval("SELECT history_id FROM mail_accounts") == "500"


@pytest.mark.asyncio(loop_scope="session")
async def test_mac_collector_obsidian_changes_land_in_journal(pool, clean, settings):
    env = _env(pool, settings)
    diary = "---\ndate: 2026-11-08\n---\n今天把事件进料口做出来了，年轮写一条待办一秒内就到了收件箱。"
    async with pool.acquire() as c:
        for kind, payload in (("obsidian.changed", {"path": "5-日记与规划/2026-11-08.md", "content": diary, "born": "2026-11-08T10:00:00+09:00"}),
                              ("obsidian.changed", {"path": "1-计算机与技术/笔记.md", "content": "x" * 30}),            # note：只暂存
                              ("obsidian.changed", {"path": ".obsidian/workspace.md", "content": "y" * 30}),           # 跳过的目录
                              ("obsidian.changed", {"path": "5-日记与规划/短.md", "content": "短"}),                   # 太短
                              ("heartbeat", {"name": "macbook", "files": 3})):
            await events.ingest(c, env.sealer, source="mac", kind=kind, payload=payload, actor="key:mac", external_id=f"{kind}:{payload.get('path', 'hb')}")
    stats = await events.route_pending(env)
    assert stats == {"routed": 2, "inbox": 0, "ignored": 3, "failed": 0, "notified": 0}
    async with pool.acquire() as c:
        j = await c.fetchrow("SELECT on_date, body, origin FROM journal")
        assert j["on_date"].isoformat() == "2026-11-08" and "进料口" in env.sealer.open(j["body"]) and j["origin"] == "obsidian:5-日记与规划/2026-11-08.md"
        assert await c.fetchval("SELECT count(*) FROM backfill_docs") == 2
        # 改了正文：journal 那条跟着更新；删了文件：暂存和 journal 一起删
        await events.ingest(c, env.sealer, source="mac", kind="obsidian.changed", actor="key:mac", external_id="v2",
                            payload={"path": "5-日记与规划/2026-11-08.md", "content": diary + "\n晚上补一句。"})
    await events.route_pending(env)
    async with pool.acquire() as c:
        assert "晚上补一句" in env.sealer.open(await c.fetchval("SELECT body FROM journal")) and await c.fetchval("SELECT count(*) FROM journal") == 1
        await events.ingest(c, env.sealer, source="mac", kind="obsidian.deleted", actor="key:mac", external_id="d1", payload={"path": "5-日记与规划/2026-11-08.md"})
    assert (await events.route_pending(env))["inbox"] == 1
    async with pool.acquire() as c:   # 删除信号只标记不删：日记和暂存都还在（2026-11-08 事故后的规矩）
        assert await c.fetchval("SELECT count(*) FROM journal") == 1 and await c.fetchval("SELECT count(*) FROM backfill_docs") == 2
        assert (await c.fetchval("SELECT meta->>'missing_since' FROM backfill_docs WHERE ref='5-日记与规划/2026-11-08.md'")) is not None


def test_collector_script_detects_changes(tmp_path):
    """采集器的变化检测是纯函数：新建、改了、删了、只 touch 不算。"""
    import importlib.util
    spec = importlib.util.spec_from_file_location("collector", "deploy/mac/alife-collector.py")
    col = importlib.util.module_from_spec(spec); spec.loader.exec_module(col)
    vault = tmp_path
    (vault / "diary").mkdir(); (vault / ".obsidian").mkdir()
    (vault / "diary" / "a.md").write_text("第一篇", encoding="utf-8")
    (vault / ".obsidian" / "x.md").write_text("插件", encoding="utf-8")
    changed, deleted, state = col.changes(str(vault), {})
    assert [c[0] for c in changed] == ["diary/a.md"] and deleted == [] and ".obsidian/x.md" not in state
    state["diary/a.md"]["sha"] = "s1"
    (vault / "diary" / "b.md").write_text("第二篇", encoding="utf-8")
    changed, deleted, state2 = col.changes(str(vault), state)
    assert [c[0] for c in changed] == ["diary/b.md"] and state2["diary/a.md"]["sha"] == "s1"
    (vault / "diary" / "a.md").unlink()
    changed, deleted, _ = col.changes(str(vault), state2)
    assert deleted == ["diary/a.md"]


def test_collector_refuses_empty_vault_and_mass_deletes(tmp_path, monkeypatch):
    """读到 0 个文件（没权限）或一次消失太多：不发、不改状态、退出 1。"""
    import importlib.util, json as _json
    spec = importlib.util.spec_from_file_location("collector2", "deploy/mac/alife-collector.py")
    col = importlib.util.module_from_spec(spec); spec.loader.exec_module(col)
    monkeypatch.setattr(col, "STATE_DIR", str(tmp_path / "state"))
    monkeypatch.setattr(col, "LOG", str(tmp_path / "log"))
    monkeypatch.setattr(col, "post", lambda *a, **k: (_ for _ in ()).throw(AssertionError("不该发送")))
    vault = tmp_path / "vault"; vault.mkdir()
    for i in range(20):
        (vault / f"{i}.md").write_text(f"第 {i} 篇", encoding="utf-8")
    monkeypatch.setattr("sys.argv", ["c", "--vault", str(vault), "--name", "t"])
    assert col.main() == 0   # 第一次：记状态
    state_file = tmp_path / "state" / "collector-t.json"
    assert len(_json.load(open(state_file))["files"]) == 20
    for p in vault.glob("*.md"):
        p.unlink()
    assert col.main() == 1 and len(_json.load(open(state_file))["files"]) == 20   # 一个都看不到：当作读不到库
    (vault / "new.md").write_text("只剩一篇", encoding="utf-8")
    assert col.main() == 1 and len(_json.load(open(state_file))["files"]) == 20   # 19 个消失：超过阈值，拒发
    assert "阈值" in (tmp_path / "log").read_text(encoding="utf-8")


class CalendarGoogle(FakeGoogle):
    """假的 Google 日历：一本日历；第一次全量给两条，带 syncToken 再来给一条别人的邀请；token 过期回 410 一次。"""

    def __init__(self):
        super().__init__(scope=f"{mail.SCOPE} {mail.SEND_SCOPE} {mail.CAL_SCOPE} {gcal.SCOPE}")
        self.round = 0
        self.expire_once = False

    def handler(self, req):
        path = req.url.path
        self.calls.append((req.method, path, dict(req.url.params)))
        if path.endswith("/users/me/calendarList"):
            return httpx.Response(200, json={"items": [{"id": "primary", "summary": "我的日历", "selected": True}, {"id": "hidden", "summary": "隐藏", "selected": False}]})
        if path.endswith("/calendars/primary/events"):
            tok = req.url.params.get("syncToken")
            if tok and self.expire_once:
                self.expire_once = False
                return httpx.Response(410, json={"error": {"code": 410}})
            if not tok:
                items = [{"id": "e1", "status": "confirmed", "summary": "组会", "start": {"dateTime": "2026-11-09T10:00:00+09:00"}, "end": {"dateTime": "2026-11-09T11:00:00+09:00"},
                          "organizer": {"self": True}, "updated": "2026-11-01T00:00:00Z", "htmlLink": "https://cal/e1"},
                         {"id": "e2", "status": "confirmed", "summary": "休日", "start": {"date": "2026-11-09"}, "end": {"date": "2026-11-10"}, "organizer": {"self": True}}]
                return httpx.Response(200, json={"items": items, "nextSyncToken": "tok-1"})
            items = [{"id": "e3", "status": "confirmed", "summary": "和华维吃饭", "location": "新宿", "start": {"dateTime": "2099-01-01T19:00:00+09:00"}, "end": {"dateTime": "2099-01-01T21:00:00+09:00"},
                      "organizer": {"self": False, "email": "huawei@example.com"}, "attendees": [{"email": "me@example.com", "responseStatus": "needsAction"}], "updated": "2026-11-08T01:00:00Z"}]
            return httpx.Response(200, json={"items": items, "nextSyncToken": "tok-2"})
        return super().handler(req)


def test_parse_calendar_event_timed_and_all_day():
    t = gcal.parse_event({"id": "a", "summary": "x", "start": {"dateTime": "2026-11-09T10:00:00+09:00"}, "end": {"dateTime": "2026-11-09T11:00:00+09:00"}, "organizer": {"self": True}})
    d = gcal.parse_event({"id": "b", "start": {"date": "2026-11-09"}, "end": {"date": "2026-11-10"}})
    assert not t["all_day"] and t["start_at"].isoformat() == "2026-11-09T10:00:00+09:00" and t["organizer_self"]
    assert d["all_day"] and d["start_at"].date().isoformat() == "2026-11-09" and d["status"] == "confirmed"


@pytest.mark.asyncio(loop_scope="session")
async def test_calendar_sync_invites_reminders_and_agenda(pool, clean, settings):
    sealer = Sealer(settings.seal_key.get_secret_value())
    g = CalendarGoogle()
    env = _env(pool, settings)
    async with pool.acquire() as c:
        await mail.save_client(c, sealer, "123-abc.apps.googleusercontent.com", "s", "owner:test")
        await c.execute("INSERT INTO mail_accounts(email, refresh_token, scope, connected_by) VALUES ('me@example.com', $1, $2, 'owner:test')", sealer.seal("rt"), g.scope)
        await c.execute("INSERT INTO mail_accounts(email, refresh_token, scope, connected_by) VALUES ('old@example.com', $1, $2, 'owner:test')", sealer.seal("rt"), mail.SCOPE)   # 老授权：没有日历
    async with httpx.AsyncClient(transport=httpx.MockTransport(g.handler)) as http:
        out = await gcal.sync(pool, sealer, http)
        assert out["me@example.com"] == {"calendars": 1, "new": 2, "updated": 0, "invites": 0, "pushed": 0, "deleted": 0} and "没有日历权限" in out["old@example.com"]   # 第一次：只建档，不发邀请事件
        assert not any(p.endswith("/calendars/hidden/events") for _, p, _ in g.calls)
        g.expire_once = True
        out = await gcal.sync(pool, sealer, http)   # token 过期 → 全量重来：两条都是 updated，没有新邀请
        assert out["me@example.com"] == {"calendars": 1, "new": 0, "updated": 2, "invites": 0, "pushed": 0, "deleted": 0}
        out = await gcal.sync(pool, sealer, http)   # 再增量：拿到别人发来的邀请
        assert out["me@example.com"]["invites"] == 1 and out["me@example.com"]["new"] == 1
    async with pool.acquire() as c:
        assert await c.fetchval("SELECT sync_token FROM calendar_sync WHERE calendar_id='primary'") == "tok-2"
        assert (await c.fetchval("SELECT summary FROM calendar_events WHERE event_id='e3'")).startswith("enc:v1:")
        ag = await gcal.agenda(c, sealer, date(2026, 11, 9), 1)
        assert [a["summary"] for a in ag] == ["休日", "组会"] and ag[1]["start_at"] == "2026-11-09T10:00:00+09:00"
        cov = await gcal.coverage(c)
        assert cov["connected"] and cov["accounts_with_calendar"] == 1 and not cov["stale"]
        await c.execute("UPDATE calendar_sync SET last_sync = now() - interval '1 day'")
        assert (await gcal.coverage(c))["stale"]
        st = await gcal.status(c, sealer)
        assert st["accounts"][0]["calendar"] is True and st["accounts"][1]["calendar"] is False and st["calendars"][0]["summary"] == "我的日历"
        # 开始前 30 分钟提醒：把 e3 挪到 20 分钟后
        soon = datetime.now(timezone.utc) + timedelta(minutes=20)
        await c.execute("UPDATE calendar_events SET start_at=$1::timestamptz, end_at=$1::timestamptz + interval '1 hour' WHERE event_id='e3'", soon)
        assert await gcal.remind(c, sealer) == 1 and await gcal.remind(c, sealer) == 0
    stats = await events.route_pending(env)
    assert stats["inbox"] == 2
    async with pool.acquire() as c:
        rows = {r["kind"]: r for r in await c.fetch("SELECT kind, urgency, status FROM events WHERE source='gcal'")}
        assert rows["invite"]["urgency"] == "normal" and rows["starting"]["urgency"] == "urgent"
        inbox = await events.inbox(c, sealer)
        assert inbox[0]["kind"] == "starting" and "和华维吃饭" in inbox[0]["title"]


@pytest.mark.asyncio(loop_scope="session")
async def test_event_rule_writes_and_status_commit_together(pool, clean, settings, monkeypatch):
    """回归（2026-11-09 审查 ref）：规则改的业务数据先提交、事件状态另写；状态回写失败时事件还是 new，
    下一轮又跑一遍规则，一个事件记两笔。现在两者同一个事务：规则出错全部回滚；两个调度同时跑同一条，只处理一次。"""
    import asyncio as _aio
    env = _env(pool, settings)
    calls = {"n": 0}

    async def flaky(env_, conn, ev):
        calls["n"] += 1
        await conn.execute("INSERT INTO accounts(name, kind, created_by) VALUES ($1, '现金', 't')", f"测试账户{calls['n']}")
        if calls["n"] == 1:
            raise RuntimeError("规则半路出错")
        await _aio.sleep(0.2)
        return events.Outcome("routed", routed_to="test")

    monkeypatch.setattr(events, "find_rule", lambda s, k: flaky)
    async with pool.acquire() as c:
        await events.ingest(c, env.sealer, source="test", kind="x", payload={"a": 1}, actor="t", external_id="e1")
    first = await events.route_pending(env)
    assert first["failed"] == 1
    async with pool.acquire() as c:
        assert await c.fetchval("SELECT count(*) FROM accounts WHERE name LIKE '测试账户%'") == 0   # 出错那次的写入随事务回滚
        await c.execute("UPDATE events SET status='new' WHERE external_id='e1'")
    a, b = await _aio.gather(events.route_pending(env), events.route_pending(env))
    assert a["routed"] + b["routed"] == 1
    async with pool.acquire() as c:
        assert await c.fetchval("SELECT count(*) FROM accounts WHERE name LIKE '测试账户%'") == 1
        assert await c.fetchval("SELECT status FROM events WHERE external_id='e1'") == "routed"


def test_search_snippet_is_readable_text_not_field_dump():
    """回归（2026-11-09）：搜索结果的说明行把编号、金额、日期原样拼起来（「2 2026-11-04 支出 2400 JPY…」），读不通。
    现在只取文字字段、不重复标题，优先显示含搜索词的那段。"""
    from hakoniwa import domains
    c = domains.COLLECTIONS["transactions"]
    row = {"id": 9, "account_id": 2, "on_date": "2026-11-04", "amount": 2400, "currency": "JPY", "category": "餐饮", "merchant": "和华维吃饭",
           "note": "聊了新店选品，下次去他店里看看"}
    snip = server.search_snippet(c, row, "新店", str(row.get(c.title)))
    assert "2400" not in snip and "2026-11-04" not in snip and "新店" in snip
    p = domains.COLLECTIONS["people"]
    long = {"id": 14, "name": "华维", "note": "一" * 120 + "煤炉" + "二" * 50}
    s2 = server.search_snippet(p, long, "煤炉", "华维")
    assert s2.startswith("…") and "煤炉" in s2 and len(s2) <= 92


@pytest.mark.asyncio(loop_scope="session")
async def test_data_sources_report_missing_stale_and_ok(pool, clean, settings):
    """回归（2026-11-09）：设置「信息流」只列送过事件的来源；Apple Health、照片、日々 Hibi、日历没接或断了都看不出来。
    data_sources 给每个直接写库的来源报最近时间和 正常 / 过期 / 没接上。"""
    sealer = Sealer(settings.seal_key.get_secret_value())
    async with pool.acquire() as c:
        await c.execute("INSERT INTO inventory_runs(source, collected_at, ok, error, via) VALUES ('oci', now(), true, '', 'x')")
        await c.execute("INSERT INTO quota_runs(source, collected_at, ok, error) VALUES ('cpa', now() - interval '5 hours', true, '')")
        got = {x["key"]: x for x in await events.data_sources(c)}
    assert got["inventory"]["state"] == "ok" and got["inventory"]["last"]
    assert got["quotas"]["state"] == "stale"
    assert got["recordings"]["state"] == "missing" and got["recordings"]["how"]
    assert got["calendar"]["state"] == "missing" and "日历" in got["calendar"]["how"]
    keys = list(got)
    assert "mail" in got and "calendar" in got and keys.index("mail") < keys.index("calendar")


@pytest.mark.asyncio(loop_scope="session")
async def test_nenrin_next_notification_carries_the_content(pool, clean, settings, monkeypatch):
    """回归（2026-11-10）：年轮待办的推送只有标题、没有内容，正文还把标题重复一遍；只是提到「用户」的待办也被当成紧急推到 QQ。"""
    fake = FakeNenrin()
    fake.changes = [_change(1, "verified", "年轮", "第一次跑不灌")]
    env = _env(pool, settings, fake)
    await events.pull_nenrin(env)
    long_tail = "，后面还有很多细节" * 40
    fake.changes += [
        _change(2, "next", "抽卡工坊", "2026-11-10 抽卡工坊待办。已做：卡池配置。\n待用户：确认保底次数是 80 还是 90" + long_tail),
        _change(3, "next", "年轮", "设计约定收件箱之后的待办：蒸馏器没做，Cursor 没接"),      # 提到用户，但没有要用户做的事
        _change(4, "decision", "年轮", "年轮加变更推送"),
    ]
    await events.pull_nenrin(env)
    sent = []

    async def fake_notify(pool_, settings_, loop_, *, key, title, body, urgency, url="/#/today"):
        sent.append((title, body, urgency))
        return {"urgency": urgency}

    monkeypatch.setattr(events.notify, "notify", fake_notify)
    await events.route_pending(env)
    # 2026-11-26：带「待用户」的年轮待办改为 normal（走 30 分钟静默缓冲，不 0 秒 urgent 广播 QQ/手机），正文仍从「待用户」起截断
    assert [(t, u) for t, _, u in sent] == [("年轮待办 · 抽卡工坊", "normal")]
    normal_body = sent[0][1]
    assert normal_body.startswith("待用户：确认保底次数是 80 还是 90") and len(normal_body) <= 160 and "\n" not in normal_body
    async with pool.acquire() as c:
        inbox = await events.inbox(c, env.sealer)
    assert sorted((x["title"], x["urgency"]) for x in inbox if x["title"].startswith("年轮待办")) == [("年轮待办 · 年轮", "quiet"), ("年轮待办 · 抽卡工坊", "normal")]
    await env.nenrin.aclose()


@pytest.mark.asyncio(loop_scope="session")
async def test_tell_text_does_not_repeat_the_title(pool, clean, settings):
    from hakoniwa import notify

    class Loop:
        def __init__(self):
            self.texts = []

        async def tell(self, key, text):
            self.texts.append(text)
            return {"card": 1}

    loop = Loop()
    await notify.notify(pool, settings, loop, key="k1", title="年轮待办 · 抽卡工坊", body="待用户：确认保底次数", urgency="urgent")
    await notify.notify(pool, settings, loop, key="k2", title="Obsidian 文件消失 · a.md", body="", urgency="urgent")
    assert loop.texts == ["年轮待办 · 抽卡工坊：待用户：确认保底次数", "Obsidian 文件消失 · a.md"]
