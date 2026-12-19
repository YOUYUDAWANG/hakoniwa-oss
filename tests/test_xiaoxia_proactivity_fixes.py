"""小夏主动性与闭环根因修复回归测试。

覆盖：
1. exit_gate event_prepare 允许 mail_read / hakoniwa_schema，拦截 mail_search 与写工具；
2. chat_tasks.on_turn_started：系统自动交接（system:task_handoff）保持 event_prepare，
   已认证 owner 本人亲自回复时自动将 event_prepare 升级为 owner_task；
3. attention.evaluate_mail / evaluate_event：煤炉/Yahoo!フリマ 卖家常规发货期限与
   eBay 成交/发货/买家出价硬静音，同时绝不误伤安全验证、买家取消/退款/纠纷、非 HiFi 买家询问与个人买入。
"""

from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest

from hakoniwa import attention, chat_tasks

ROOT = Path(__file__).resolve().parents[1]


def _load_exit_gate():
    spec = importlib.util.spec_from_file_location(
        "test_exit_gate_runtime", ROOT / "deploy" / "runtime" / "exit_gate" / "__init__.py"
    )
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_exit_gate_event_prepare_allows_mail_read_and_blocks_writes():
    eg = _load_exit_gate()
    with eg.wake_guard_context(
        None,
        lane="task",
        task_id="ep-1",
        session_id="sess-ep-1",
        execution_identity="event_prepare",
    ):
        assert eg.check_tool_call("mcp__alife__mail_read", {"id": "1a288d05"}, task_id="ep-1", session_id="sess-ep-1") is None
        assert eg.check_tool_call("mcp__alife__hakoniwa_schema", {}, task_id="ep-1", session_id="sess-ep-1") is None
        assert eg.check_tool_call("mcp__alife__hakoniwa_task", {"op": "complete", "summary": "ok"}, task_id="ep-1", session_id="sess-ep-1") is None

        blocked_note = eg.check_tool_call("mcp__alife__hakoniwa_nijika_note", {"op": "set", "key": "k", "body": "v"}, task_id="ep-1", session_id="sess-ep-1")
        assert isinstance(blocked_note, dict) and blocked_note.get("action") == "block"

        blocked_desc = eg.check_tool_call("tool_describe", {"names": ["mcp__alife__hakoniwa_nijika_note"]}, task_id="ep-1", session_id="sess-ep-1")
        assert isinstance(blocked_desc, dict) and blocked_desc.get("action") == "block"


@pytest.mark.asyncio
async def test_on_turn_started_promotes_event_prepare_only_on_owner_direct_reply():
    class _FakeConn:
        def __init__(self, parent_row):
            self.parent_row = parent_row
            self.update_args = None

        async def fetchrow(self, sql, *args):
            if "FROM chat_messages a" in sql:
                return self.parent_row
            if "UPDATE chat_threads" in sql:
                self.update_args = args
                return {"task_generation": 2}
            return None

        async def execute(self, sql, *args):
            return "OK"

        async def fetch(self, sql, *args):
            return []

    # 1. Automated handoff (system:task_handoff) must NOT promote
    conn_auto = _FakeConn({"uid": 10, "urole": "user", "uauthor": chat_tasks.TASK_HANDOFF_AUTHOR})
    await chat_tasks.on_turn_started(conn_auto, 100, 11)
    assert conn_auto.update_args is not None
    assert conn_auto.update_args[2] is True   # is_automated
    assert conn_auto.update_args[3] is False  # is_owner_direct_msg

    # 2. No parent user message must NOT promote
    conn_orphan = _FakeConn(None)
    await chat_tasks.on_turn_started(conn_orphan, 100, 12)
    assert conn_orphan.update_args is not None
    assert conn_orphan.update_args[2] is False
    assert conn_orphan.update_args[3] is False

    # 3. Direct authenticated owner reply (role='user', author='') MUST promote event_prepare -> owner_task
    conn_owner = _FakeConn({"uid": 20, "urole": "user", "uauthor": ""})
    await chat_tasks.on_turn_started(conn_owner, 100, 21)
    assert conn_owner.update_args is not None
    assert conn_owner.update_args[2] is False
    assert conn_owner.update_args[3] is True


def test_attention_mutes_seller_shipping_and_ebay_offers_but_preserves_disputes_and_security():
    # 1. eBay buyer offer -> MUTE even when kind='deadline'
    v, hit = attention.evaluate_mail(
        [],
        sender="eBay <ebay@example.com>",
        domain="ebay.com",
        list_id="",
        subject="Offer pending reminder: $29.00 for League of Legends Riftbound Fiora",
        summary="eBay买家对Riftbound Fiora卡出价29美元，12月19日02:01到期，需回应。",
        kind="deadline",
        due=None,
    )
    assert v == "mute" and hit and hit["rule_key"] == attention.SELLER_SHIPPING_MUTE_RULE_KEY

    # 2. eBay sold / shipping deadline -> MUTE
    v_ship, _ = attention.evaluate_mail(
        [],
        sender="eBay <ebay@example.com>",
        domain="ebay.com",
        list_id="",
        subject="You sold: Riftbound Diana UNL-234 — ship by Dec 25",
        summary="最晚 12/25 要发出，带追踪号寄出",
        kind="deadline",
        due=None,
    )
    assert v_ship == "mute"

    # 3. eBay buyer cancellation / refund / dispute -> MUST NOT MUTE
    v_cancel, _ = attention.evaluate_mail(
        [],
        sender="eBay <ebay@example.com>",
        domain="ebay.com",
        list_id="",
        subject="A buyer wants to cancel an order",
        summary="订单 24-15556-01501 买家要求取消并退款",
        kind="deadline",
        due=None,
    )
    assert v_cancel == "allow"

    # 4. Mercari routine seller shipping deadline -> MUTE even if kind='deadline'
    v_mer, _ = attention.evaluate_mail(
        [],
        sender="メルカリ <user@example.com>",
        domain="mercari.jp",
        list_id="",
        subject="【メルカリ】商品の発送をお願いします",
        summary="「鬼神童鵄 タマヨリ」3枚的发货期限是今天 12 月 18 日",
        kind="deadline",
        due=None,
    )
    assert v_mer == "mute"

    # 5. Mercari lost-package / compensation / security -> MUST NOT MUTE
    v_lost, _ = attention.evaluate_mail(
        [],
        sender="メルカリ事務局 <user@example.com>",
        domain="mercari.jp",
        list_id="",
        subject="【メルカリ事務局】未着・補償に関するご案内",
        summary="煤炉官方补偿联系窗口明天截止，请继续按未着处理",
        kind="deadline",
        due=None,
    )
    assert v_lost == "allow"

    # 6. Non-HiFi Mercari Shops buyer inquiry (non-shipping) -> MUST NOT MUTE
    v_inq, _ = attention.evaluate_mail(
        [],
        sender='"メルカリShops" <user@example.com>',
        domain="mercari-shops.com",
        list_id="",
        subject="【メルカリShops】「ポケモンカード ナンジャモ SAR」の購入者から新規の問い合わせを受け付けました",
        summary="买家询问卡牌包装方式",
        kind="notice",
        due=None,
    )
    assert v_inq == "normal"

    # 7. Event stream mute for eBay offer / Mercari shipping deadline
    ve, _ = attention.evaluate_event(
        [],
        source="mail",
        kind="deadline",
        title="Offer pending reminder: $29.00 on eBay",
        urgency="urgent",
        summary="eBay买家出价29美元",
    )
    assert ve == "mute"


def test_standing_notes_map_slims_long_and_archive_notes_while_preserving_owner_basics():
    spec = importlib.util.spec_from_file_location(
        "test_turn_blocks_runtime", ROOT / "deploy" / "runtime" / "nijika_turn_blocks.py"
    )
    assert spec and spec.loader
    tb = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(tb)

    owner_body = "姓名：刘超逸\n电话：070-8569-0642\n" + ("重要基础资料" * 60)
    long_pref = "规则说明：" + ("这是一段很长的历史纠偏复盘与补充说明。" * 30)
    archive_body = "2026-12-14 20:36 独立复核 ref：ec7965b1 / deployed-20261214-2031。" + ("详情" * 100)

    out = tb.standing_notes_map([
        {"key": "profile:owner-basics", "body": owner_body, "by_user": True},
        {"key": "pref:some-long-rule", "body": long_pref, "by_user": False},
        {"key": "pref:工坊委托首页1214", "body": archive_body, "by_user": False},
    ])
    assert owner_body in out["profile:owner-basics"]
    assert "他亲笔写的" in out["profile:owner-basics"]
    assert len(out["pref:some-long-rule"]) < 340
    assert "hakoniwa_nijika_note" in out["pref:some-long-rule"]
    assert "历史核验归档" in out["pref:工坊委托首页1214"]
    assert len(out["pref:工坊委托首页1214"]) < 180


def test_exit_gate_main_chat_blocks_heavy_multi_file_project_coding_but_allows_scripts_and_task_lane():
    eg = _load_exit_gate()
    # conftest.py 将 deploy/runtime 中的 @HOME@ 渲染为 /path/to/user
    home = "/path/to/user"
    # Main chat: scripts in ~/bin are whitelisted; direct writes into project repo dirs (~/Developer)
    # are immediately blocked; non-repo code writes allow up to 2 distinct files and block the 3rd.
    with eg.wake_guard_context(None, lane="chat", task_id="chat-heavy-1", session_id="sess-heavy-1"):
        for idx in range(4):
            assert eg.check_tool_call(
                "write_file",
                {"path": f"{home}/bin/tool_{idx}.py"},
                task_id="chat-heavy-1",
                session_id="sess-heavy-1",
            ) is None
        repo_blocked = eg.check_tool_call("write_file", {"path": f"{home}/Developer/app/a.py"}, task_id="chat-heavy-1", session_id="sess-heavy-1")
        assert isinstance(repo_blocked, dict) and repo_blocked.get("action") == "block"
        assert "箱庭定位边界" in str(repo_blocked.get("message") or "")
        assert "hakoniwa_nijika_t3" in str(repo_blocked.get("message") or "")

        assert eg.check_tool_call("write_file", {"path": f"{home}/scratch_lab/a.py"}, task_id="chat-heavy-1", session_id="sess-heavy-1") is None
        assert eg.check_tool_call("write_file", {"path": f"{home}/scratch_lab/b.py"}, task_id="chat-heavy-1", session_id="sess-heavy-1") is None
        # Rewriting same file does not count as a 3rd distinct file
        assert eg.check_tool_call("write_file", {"path": f"{home}/scratch_lab/a.py"}, task_id="chat-heavy-1", session_id="sess-heavy-1") is None
        # 3rd distinct code file in main chat MUST be blocked with delegation guidance
        blocked = eg.check_tool_call("write_file", {"path": f"{home}/scratch_lab/c.js"}, task_id="chat-heavy-1", session_id="sess-heavy-1")
        assert isinstance(blocked, dict) and blocked.get("action") == "block"
        assert "箱庭定位边界" in str(blocked.get("message") or "")
        assert "hakoniwa_nijika_t3" in str(blocked.get("message") or "")

    # Task lane enforces the same repo-write boundary while still allowing ~/bin and /tmp QA scripts
    with eg.wake_guard_context(None, lane="task", task_id="task-heavy-1", session_id="sess-task-1", execution_identity="owner_task"):
        for idx in range(4):
            assert eg.check_tool_call(
                "write_file",
                {"path": f"{home}/bin/qa_tool_{idx}.py"},
                task_id="task-heavy-1",
                session_id="sess-task-1",
            ) is None
        task_repo_blocked = eg.check_tool_call(
            "write_file",
            {"path": f"{home}/Developer/app/a.py"},
            task_id="task-heavy-1",
            session_id="sess-task-1",
        )
        assert isinstance(task_repo_blocked, dict) and task_repo_blocked.get("action") == "block"
        assert "hakoniwa_nijika_t3" in str(task_repo_blocked.get("message") or "")


def test_promises_later_report_catches_background_follow_up_phrases():
    from hakoniwa import task_reliability

    assert task_reliability.promises_later_report("你 10 点有事，这些我在后台接着弄，不用你管。") is True
    assert task_reliability.promises_later_report("接下来我先去 Credentials 页把 key 限制成只能调 Routes API。") is True
    assert task_reliability.promises_later_report("下一步我继续查配额灰掉的原因。") is True
    assert task_reliability.promises_later_report("改完了，验证全部通过。") is False


def test_active_suggestion_sql_hides_closed_and_dropped_concerns():
    from hakoniwa import confirm_cards

    assert "c.status IN ('paused', 'closed', 'dropped')" in confirm_cards.ACTIVE_SUGGESTION_SQL


@pytest.mark.asyncio
async def test_withdraw_for_concern_expires_normal_cards_and_keeps_protected_cards(monkeypatch):
    from datetime import date
    from hakoniwa import confirm_cards

    class _DummySealer:
        def open(self, v):
            return v

    executed: list[tuple[str, tuple]] = []
    synced: list[str] = []

    class _FakeConn:
        async def fetch(self, sql, *args):
            return [
                {"id": 101, "action": '{"type": "none"}', "status": "open", "mode": "suggested", "concern_key": "ops:wsl"},
                {"id": 102, "action": '{"type": "dev_merge"}', "status": "open", "mode": "suggested", "concern_key": "ops:wsl"},
                {"id": 103, "action": '{"type": "t3_respond", "decision": "approve"}', "status": "open", "mode": "suggested", "concern_key": "ops:wsl"},
                {"id": 104, "action": '{"type": "inquire"}', "status": "later", "mode": "suggested", "concern_key": "ops:wsl"},
            ]

        async def execute(self, sql, *args):
            executed.append((sql, args))

    async def _fake_sync(conn, today, *, tag=""):
        synced.append(tag)

    monkeypatch.setattr(confirm_cards, "_enqueue_decide_sync_safe", _fake_sync)
    monkeypatch.setattr(confirm_cards.domains, "_snapshot", lambda r: "{}")

    withdrawn = await confirm_cards.withdraw_for_concern(
        _FakeConn(), _DummySealer(), "ops:wsl", "WSL 已退役", date(2026, 12, 19)
    )
    assert withdrawn == [101, 104]
    assert synced == ["concern-close-101"]
    updates = [args for sql, args in executed if "UPDATE butler_items" in sql]
    assert [u[0] for u in updates] == [101, 104]


@pytest.mark.asyncio
async def test_close_todo_group_cards_also_closes_mail_todo_concerns():
    from hakoniwa import finance_mail_ingest

    executed: list[tuple[str, tuple]] = []

    class _FakeConn:
        async def execute(self, sql, *args):
            executed.append((sql, args))

    await finance_mail_ingest.close_todo_group_cards(_FakeConn(), ["mail-todo:alerts-payoneer-com-security"])
    assert len(executed) == 2
    assert "UPDATE butler_items" in executed[0][0]
    assert executed[0][1] == (["mail-todo:alerts-payoneer-com-security"],)
    assert "UPDATE concerns" in executed[1][0]
    assert executed[1][1] == (["mail:todo:mail-todo:alerts-payoneer-com-security"],)


@pytest.mark.asyncio
async def test_current_waiting_items_pack_formats_open_decision_cards(monkeypatch):
    from hakoniwa import confirm_cards, context_builder

    async def _fake_pending(conn, sealer, today, limit=8):
        return [
            {"id": 843, "key": "suggest:71b355867f", "kind": "其他", "title": "体检「WSL 工坊」高危告警", "created_at": "2026-12-18T21:36:07+09:00", "action": {"type": "inquire"}},
            {"id": 846, "key": "charge-big:1124", "kind": "提醒", "title": "顺丰速运大额扣费", "created_at": "2026-12-19T03:08:55+09:00", "action": {"type": "none"}},
        ]

    monkeypatch.setattr(confirm_cards, "pending", _fake_pending)
    pack = await context_builder._current_waiting_items_pack(object(), object())
    assert pack is not None
    assert pack["ref"] == "waiting:open"
    assert pack["domain"] == "waiting"
    assert "#843 体检「WSL 工坊」高危告警（2026-12-18）" in pack["excerpt"]
    assert "withdraw_item" in pack["excerpt"]
    assert "#846" not in pack["excerpt"]

    async def _fake_empty(conn, sealer, today, limit=8):
        return []

    monkeypatch.setattr(confirm_cards, "pending", _fake_empty)
    assert await context_builder._current_waiting_items_pack(object(), object()) is None
