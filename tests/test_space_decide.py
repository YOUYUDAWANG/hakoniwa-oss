"""2026-11-15 新空间顶栏「等你定」：/api/space/decide 一次取齐旧桌面「今天」里要你点头的几样。
设计约定：「老版的桌面里面的今天 那种卡片式的提案 请求确认之类的做的还挺好的 … 重写一下放进新版界面」。
每一样和老接口同名字段是同一个函数、同样的筛法：提案 = /api/butler 的 pending；提问 = 还开着的 ask 卡；
约定 = 我答应的、三天内到期的；草稿 = 等你点发送的；来信 = 要你办的那几组。定、回、发仍走原来的接口。"""

from __future__ import annotations

import subprocess
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest
from starlette.testclient import TestClient

from hakoniwa import domains, server
from hakoniwa import confirm_cards as items
from hakoniwa.seal import Sealer


@pytest.mark.asyncio(loop_scope="session")
async def test_space_decide_collects_what_old_today_asked_you(pool, clean, settings):
    sealer = Sealer(settings.seal_key.get_secret_value())
    d = datetime.now(ZoneInfo(settings.timezone)).date()   # 和服务端 today() 同一个时区
    P = domains.COLLECTIONS
    async with pool.acquire() as c:
        proposal = await items.create(
            c, sealer, run_id=None, key="diary:dup", mode="suggested", kind="整理", title="两篇重复的日记，建议留完整那篇", why="",
            action={"type": "none"}, status="open", did="比对过了", due=d + timedelta(days=1),
            choices=[{"label": "留完整那篇", "does": "accept"}, {"label": "两篇都留", "does": "reject"}], recommend=1)
        decided = await items.create(
            c, sealer, run_id=None, key="diary:old", mode="suggested", kind="整理", title="已经定过的一张", why="",
            action={"type": "none"}, status="accepted", did="比对过了",
            choices=[{"label": "留着", "does": "accept"}], recommend=1)
        for cid, kind, state in ((501, "ask", "open"), (502, "notice", "open"), (503, "ask", "done")):
            await c.execute(
                "INSERT INTO loop_cards(id, version, kind, state, title, body, options, recommend) VALUES ($1, 1, $2, $3, $4, '说明', $5::jsonb, 0)",
                cid, kind, state, f"卡片 {cid}", ["继续", "先不做"])   # 库连接自带 jsonb 编码
        hw = await domains.create(c, P["people"], {"name": "华维"}, sealer, "t", "web")
        soon = await domains.create(c, P["promises"], {"person_id": hw["id"], "what": "把照片发过去", "direction": "我答应的",
                                                       "due": (d + timedelta(days=1)).isoformat()}, sealer, "t", "web")
        await domains.create(c, P["promises"], {"person_id": hw["id"], "what": "下个月请他吃饭", "direction": "我答应的",
                                                "due": (d + timedelta(days=10)).isoformat()}, sealer, "t", "web")
        await domains.create(c, P["promises"], {"person_id": hw["id"], "what": "他答应还书", "direction": "对方答应的",
                                                "due": (d + timedelta(days=1)).isoformat()}, sealer, "t", "web")
        draft_id = await c.fetchval(
            """INSERT INTO mail_outbox(account, to_addrs, subject, body, why, status, created_by)
               VALUES ('me@example.com', $1, $2, $3, '老师问过面谈时间', 'pending', 'butler:ask') RETURNING id""",
            ["sensei@example.com"], sealer.seal("周四面谈"), sealer.seal("木曜日の15時からはいかがでしょうか。"))
        await c.execute(
            """INSERT INTO mail_outbox(account, to_addrs, subject, body, why, status, created_by)
               VALUES ('me@example.com', $1, $2, $3, '', 'sent', 'owner:web')""",
            ["a@example.com"], sealer.seal("已经发了的"), sealer.seal("x"))
        # 她对你的理解：提出来、还没确认的才算等你；确认过的不算（计划阶段 2.1，以前只在旧桌面看得到）
        proposed_u = await c.fetchval(
            """INSERT INTO portrait_items(facet, text, quotes, status, basis, seen_at, created_on) VALUES ('drive', $1, $2, 'proposed', 'recent', now(), CURRENT_DATE) RETURNING id""",
            sealer.seal("晚上效率比白天高"), sealer.seal('[{"quote": "我晚上脑子比较清楚", "kind": "said", "date": "2026-11-15"}]'))
        await c.execute(
            """INSERT INTO portrait_items(facet, text, quotes, status, basis, seen_at, created_on) VALUES ('drive', $1, $2, 'confirmed', 'recent', now(), CURRENT_DATE)""",
            sealer.seal("喜欢先吃早饭再干活"), sealer.seal('[{"quote": "不吃早饭干不动", "kind": "said", "date": "2026-11-15"}]'))

    h = {"Origin": settings.origin}
    with TestClient(server.build_app(settings.model_copy(update={"dev_owner": True})), client=("127.0.0.1", 5000)) as tc:
        r = tc.get("/api/space/decide", headers=h)
        assert r.status_code == 200, r.text
        out = r.json()
        butler_pending = tc.get("/api/butler", headers=h).json()["pending"]

    assert {"pending", "cards", "promises", "drafts", "mail_todo", "portrait", "sampled_at"} <= set(out)
    assert out["sampled_at"] and "T" in out["sampled_at"]   # 件数带来样时间（backend-standard 规范 1）
    assert [u["id"] for u in out["portrait"]] == [proposed_u] and out["portrait"][0]["text"] == "晚上效率比白天高"
    assert out["portrait"][0]["quotes"][0]["quote"] == "我晚上脑子比较清楚"
    # 提案：和 /api/butler 的 pending 一模一样（同一个函数，带着 changed）
    assert out["pending"] == butler_pending
    assert [i["id"] for i in out["pending"]] == [proposal] and decided not in [i["id"] for i in out["pending"]]
    card = out["pending"][0]
    assert card["did"] == "比对过了" and card["options"][0] == {"label": "留完整那篇", "does": "accept", "recommended": True}
    # 提问：只要还开着的 ask 卡，通知和已经回过的不要
    assert [c["id"] for c in out["cards"]] == [501] and out["cards"][0]["options"] == ["继续", "先不做"]
    # 约定：我答应的、三天内到期的
    assert [p["id"] for p in out["promises"]] == [soon["id"]]
    assert out["promises"][0]["what"] == "把照片发过去" and out["promises"][0]["in_days"] == 1 and out["promises"][0]["person"] == "华维"
    # 等你点发送的信：只要 pending，主题和正文解封
    assert [x["id"] for x in out["drafts"]] == [draft_id]
    assert out["drafts"][0]["subject"] == "周四面谈" and out["drafts"][0]["why"] == "老师问过面谈时间"
    assert out["mail_todo"] == []

    # 没登录拿不到（这些都是封存的）
    with TestClient(server.build_app(settings)) as tc:
        assert tc.get("/api/space/decide").status_code == 401


def test_decide_chrome_uses_arrival_not_sample_time():
    """来信 6 小时前到、sampled_at 是刚才：顶栏和浮层不写「刚刚」，按来信时间写「小时前」或「今早」。"""
    r = subprocess.run(
        ["node", str(Path(__file__).parent / "decide_arrival_time.mjs")],
        capture_output=True, text=True, timeout=30,
    )
    assert r.returncode == 0, (r.stdout + r.stderr)[-4000:]


def test_decide_bill_age_on_desk_desktop_and_phone():
    """1280×800 与 390×844 的台面：建行账单顶栏和浮层不再写「刚刚」，正文仍是 18 天后截止。"""
    r = subprocess.run(
        ["node", str(Path(__file__).parent / "decide_arrival_browser.mjs")],
        capture_output=True, text=True, timeout=90,
    )
    assert r.returncode == 0, (r.stdout + r.stderr)[-4000:]


def test_decide_dedupe_unit_helpers():
    """等你定事项稳定身份键、被动/交互自动弹出分类与双存储合并去重。"""
    r = subprocess.run(
        ["node", str(Path(__file__).parent / "test_decide_dedupe.mjs")],
        capture_output=True, text=True, timeout=30,
    )
    assert r.returncode == 0, (r.stdout + r.stderr)[-4000:]


def test_decide_dedupe_no_repeat_popup_browser():
    """真浏览器回归：同一事项重投、启动失败恢复、SSE 重连/回前台、关窗后再取、跨标签页均不复弹，关闭只收层不标处理，真实新项仍正常提示。"""
    r = subprocess.run(
        ["node", str(Path(__file__).parent / "space_decide_dedupe_browser.mjs")],
        capture_output=True, text=True, timeout=90,
    )
    assert r.returncode == 0, (r.stdout + r.stderr)[-4000:]


@pytest.mark.asyncio
async def test_mail_info_done_enqueues_decide_badge_sync(monkeypatch):
    """回归（任务 5.1）：网页端 api_mail_info_done 销账邮件待办后，立即触发 apns.enqueue_decide_sync 同步清零手机角标。"""
    from unittest.mock import AsyncMock
    from hakoniwa import apns, confirm_cards, http_core, mail, mail_http, mail_threads, streams
    from hakoniwa.auth import Principal

    class _FakeConn:
        def transaction(self):
            from contextlib import nullcontext
            return nullcontext()

        async def fetch(self, sql, ids):
            return [{"message_id": mid, "done_at": None} for mid in ids]

        async def fetchval(self, sql, *args):
            return 0

    class _FakePool:
        def acquire(self):
            class _Ctx:
                async def __aenter__(self_inner):
                    return _FakeConn()

                async def __aexit__(self_inner, *a):
                    return False

            return _Ctx()

    sync_calls: list[tuple[int, str]] = []

    async def _fake_sync(_conn, pending_count: int, *, tag: str = "") -> int:
        sync_calls.append((pending_count, tag))
        return 1

    class _DummyReq:
        path_params = {"msg_id": "m-todo-99"}
        headers = {}
        cookies = {}
        client = None
        method = "POST"
        url = type("_U", (), {"path": "/api/mail/info/m-todo-99/done"})()

    owner = Principal(kind="owner", name="kumo", scopes=frozenset({"read", "write", "sealed", "mail"}), via="passkey")

    class _FakeAuth:
        async def principal(self, *_a, **_kw):
            return owner

    monkeypatch.setattr(http_core.state, "pool", _FakePool(), raising=False)
    monkeypatch.setattr(http_core.state, "auth", _FakeAuth(), raising=False)
    monkeypatch.setattr(http_core, "audit", AsyncMock(return_value=None))
    monkeypatch.setattr(mail, "info_done", AsyncMock(return_value=1))
    monkeypatch.setattr(mail_threads, "sync_threads", AsyncMock(return_value=0))
    monkeypatch.setattr(confirm_cards, "decision_open_count", AsyncMock(return_value=0))
    monkeypatch.setattr(apns, "enqueue_decide_sync", _fake_sync)
    monkeypatch.setattr(mail_http, "audit", AsyncMock(return_value=None))
    monkeypatch.setattr(streams, "publish_space_event", lambda *_a, **_kw: None)

    resp = await mail_http.api_mail_info_done(_DummyReq())
    assert resp.status_code == 200
    assert len(sync_calls) == 1
    assert sync_calls[0][0] == 0 and "m-todo-99" in sync_calls[0][1]

    # 虹夏 MCP 侧 mail_info_done 销账同样触发手机角标同步
    from hakoniwa import mcp_tools
    monkeypatch.setattr(mcp_tools, "_who_write_scoped", AsyncMock(return_value=owner))
    monkeypatch.setattr(mcp_tools, "_state", http_core.state, raising=False)
    monkeypatch.setattr(mcp_tools, "_audit", AsyncMock(return_value=None))
    res_mcp = await mcp_tools.mail_info_done(None, id="m-todo-100")
    assert res_mcp["ok"] is True and res_mcp["marked"] == 1
    assert len(sync_calls) == 2
    assert sync_calls[1][0] == 0 and "m-todo-100" in sync_calls[1][1]


@pytest.mark.asyncio
async def test_readonly_portrait_and_mailbox_never_write_db():
    """回归（任务 5.2）：GET /api/space/decide 依赖的 portrait.listing 与 mailbox.today/outbox 绝不执行写库，只在读结果中过滤/映射。"""
    from datetime import date, timezone
    from hakoniwa import mailbox, portrait
    from hakoniwa.seal import Sealer, new_key

    sealer = Sealer(new_key())
    today_d = date(2026, 12, 1)
    now_utc = datetime.now(timezone.utc)
    writes: list[str] = []

    class _ReadOnlyPortraitConn:
        async def execute(self, sql, *args):
            writes.append(sql)
            raise AssertionError(f"只读查询不应写库: {sql}")

        async def fetch(self, sql, *args):
            if "UPDATE" in sql.upper() or "INSERT" in sql.upper() or "DELETE" in sql.upper():
                writes.append(sql)
                raise AssertionError(f"只读查询不应写库: {sql}")
            return [
                {
                    "id": 1, "facet": "focus", "basis": "recent",
                    "text": sealer.seal("还在关注的新鲜理解"), "prior_text": None,
                    "quotes": sealer.seal("[]"), "status": "proposed", "share": False,
                    "nenrin_fact": None, "correction": None,
                    "seen_at": date(2026, 11, 28), "created_at": now_utc,
                },
                {
                    "id": 2, "facet": "focus", "basis": "recent",
                    "text": sealer.seal("超过14天已过期的理解"), "prior_text": None,
                    "quotes": sealer.seal("[]"), "status": "proposed", "share": False,
                    "nenrin_fact": None, "correction": None,
                    "seen_at": date(2026, 11, 10), "created_at": now_utc,
                },
                {
                    "id": 3, "facet": "drive", "basis": "recent",
                    "text": sealer.seal("超过30天未确认的旧提议"), "prior_text": None,
                    "quotes": sealer.seal("[]"), "status": "proposed", "share": False,
                    "nenrin_fact": None, "correction": None,
                    "seen_at": date(2026, 10, 20), "created_at": now_utc,
                },
            ]

    items_out = await portrait.listing(_ReadOnlyPortraitConn(), sealer, today_d, ("proposed",))
    assert [x["id"] for x in items_out] == [1]
    assert writes == []

    stale_row = {
        "id": 10, "account": "me@example.com", "to_addrs": ["a@example.com"], "cc_addrs": [],
        "subject": sealer.seal("卡住的邮件"), "body": sealer.seal("正文"),
        "reply_to": "", "thread_id": "", "why": "测试", "status": "sending",
        "created_by": "owner:web", "created_at": now_utc - timedelta(hours=2),
        "decided_by": "owner:web", "decided_at": now_utc - timedelta(minutes=30),
        "sent_at": None, "error": "",
    }

    class _ReadOnlyMailboxConn:
        async def execute(self, sql, *args):
            writes.append(sql)
            raise AssertionError(f"只读查询不应写库: {sql}")

        async def fetch(self, sql, *args):
            if "UPDATE" in sql.upper():
                writes.append(sql)
                raise AssertionError(f"只读查询不应写库: {sql}")
            if "status='pending'" in sql:
                return []
            if "FROM mail_accounts" in sql:
                return []
            return [stale_row]

    td = await mailbox.today(_ReadOnlyMailboxConn(), sealer)
    assert td["pending"] == []
    assert len(td["unsure"]) == 1 and td["unsure"][0]["status"] == "unknown"
    ob = await mailbox.outbox(_ReadOnlyMailboxConn(), sealer)
    assert len(ob["recent"]) == 1 and ob["recent"][0]["status"] == "unknown"
    assert writes == []
