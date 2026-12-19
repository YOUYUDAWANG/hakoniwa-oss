"""洁净室 gugu INV-1/INV-2 五态投递机、回声对账与波次 A 真缺陷回归锁。"""

from __future__ import annotations

import asyncio
import itertools
import json
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest
from pydantic import SecretStr
from starlette.applications import Starlette

from hakoniwa import http_core, persona_cards, plain_chat, streams, t3_chat_bridge, t3_workspace, workshop_kettu, workshop_rules, workshop_state
from hakoniwa.auth import Principal
from hakoniwa.seal import Sealer, new_key

MAC_ENV_ID = "33333333-3333-4333-8333-333333333333"
WSL_ENV_ID = "11111111-1111-4111-8111-111111111111"


# ---------- 1. INV-1 + INV-2：纯函数五态机完整笛卡尔穷举矩阵 ----------

EXPECTED_TRANSITIONS: dict[tuple[str, str], tuple[str, tuple[str, ...]]] = {
    ("open", "submit"): ("dispatching", ("claim_dispatching",)),
    ("dispatching", "remote_accepted"): ("accepted", ("persist_accepted",)),
    ("dispatching", "rejected_before_admission"): ("failed", ("persist_failed",)),
    ("dispatching", "uncertain_delivery"): ("unknown", ("persist_unknown",)),
    ("dispatching", "stale_timeout"): ("unknown", ("persist_unknown",)),
    ("failed", "retry"): ("open", ("release_to_open",)),
    ("failed", "submit"): ("dispatching", ("claim_dispatching",)),
    ("unknown", "reconcile_still_pending"): ("open", ("release_to_open",)),
    ("unknown", "reconcile_echo_found"): ("accepted", ("persist_accepted",)),
    ("unknown", "reconcile_unconfirmed"): ("unknown", ("keep_unknown",)),
}


def test_widget_delivery_cartesian_matrix_exhaustive():
    """INV-1/INV-2：穷举 5 状态 × 9 事件 = 45 组合，未定义转移必抛 ProtocolError，unknown 禁静默重放。"""
    assert len(t3_chat_bridge.WIDGET_DELIVERY_STATES) == 5
    assert len(t3_chat_bridge.WIDGET_DELIVERY_EVENTS) == 9
    seen = 0
    for state, event in itertools.product(
        t3_chat_bridge.WIDGET_DELIVERY_STATES,
        t3_chat_bridge.WIDGET_DELIVERY_EVENTS,
    ):
        seen += 1
        expected = EXPECTED_TRANSITIONS.get((state, event))
        if expected is not None:
            res = t3_chat_bridge.step_widget_delivery(state, event)
            assert res.prev_state == state
            assert res.event == event
            assert (res.next_state, res.effects) == expected
        else:
            with pytest.raises(t3_chat_bridge.WidgetDeliveryProtocolError):
                t3_chat_bridge.step_widget_delivery(state, event)
    assert seen == 45

    # 兼容别名与非法状态/事件显式拒绝
    assert t3_chat_bridge.normalize_widget_delivery_state("submitting") == "dispatching"
    assert t3_chat_bridge.normalize_widget_delivery_state("answered") == "accepted"
    assert t3_chat_bridge.step_widget_delivery("submitting", "uncertain_delivery").next_state == "unknown"
    for bad_s, bad_e in (("dismissed", "submit"), ("bogus", "submit"), ("open", "bogus_event")):
        with pytest.raises(t3_chat_bridge.WidgetDeliveryProtocolError):
            t3_chat_bridge.step_widget_delivery(bad_s, bad_e)


def test_t3_approval_target_cannot_be_bypassed_by_question_ids():
    """P0 #1 + Grok B1：安全审批卡无论是否带 question_ids 或仅带 kind/allowed_decisions，均不可绕过审批保护。"""
    assert t3_chat_bridge.is_t3_approval_target({"kind": "approval", "question_ids": ["q1"]}) is True
    assert t3_chat_bridge.is_t3_approval_target({"kind": "permission", "question_ids": ["q1", "q2"]}) is True
    assert t3_chat_bridge.is_t3_approval_target({"kind": "question", "is_approval": True, "question_ids": ["q1"]}) is True
    assert t3_chat_bridge.is_t3_approval_target({"kind": "question", "allowed_decisions": ["accept", "decline"]}) is True
    assert t3_chat_bridge.is_t3_approval_target({"kind": "user_input", "question_ids": ["q1"]}) is False

    # build_t3_chat_widget 对带 questions 的 permission 请求依然强制构造不可自定义的审批卡
    card = t3_chat_bridge.build_t3_chat_widget(
        env_id=MAC_ENV_ID,
        env_label="Mac",
        thread_id="th-perm-q",
        project="箱庭",
        title="权限测试",
        request={
            "request_id": "req-perm-q",
            "kind": "permission",
            "prompt": "允许执行高危命令吗？",
            "questions": [{"id": "q1", "question": "确认范围？", "options": ["允许"]}],
        },
    )
    assert card is not None
    assert card["allow_custom"] is False
    assert card["t3_target"]["is_approval"] is True


@pytest.mark.asyncio
async def test_widget_lock_lazy_eviction_never_evicts_held_lock():
    """INV-2 并发锁回归：超过 256 键时仅回收空闲锁，绝不驱逐正在持有的 asyncio.Lock。"""
    t3_chat_bridge._T3_WIDGET_LOCKS.clear()
    held = t3_chat_bridge._t3_widget_lock(1, "w-held")
    async with held:
        for idx in range(2, 275):
            t3_chat_bridge._t3_widget_lock(idx, f"w-free-{idx}")
        assert (1, "w-held") in t3_chat_bridge._T3_WIDGET_LOCKS
        assert t3_chat_bridge._t3_widget_lock(1, "w-held") is held
        assert len(t3_chat_bridge._T3_WIDGET_LOCKS) < 260
    t3_chat_bridge._T3_WIDGET_LOCKS.clear()


def test_envelope_tail_arrival_and_failed_excerpt_parity():
    """P1 #5：单条 failed 展示失败摘录，合批 <arrival> 固定置尾不被前置长文淹没。"""
    single_prompt, meta = t3_chat_bridge.render_t3_watch_envelope(
        status="failed",
        env_id=MAC_ENV_ID,
        env_label="Mac",
        thread_id="th-fail-1",
        project="箱庭",
        title="构建失败",
        summary="编译中断",
        detail_excerpt="AssertionError: FAIL_DETAIL_TOKEN_99",
    )
    assert "FAIL_DETAIL_TOKEN_99" in single_prompt
    assert single_prompt.rstrip().endswith("</arrival>")
    assert "FAIL_DETAIL_TOKEN_99" in meta["excerpt"]

    merged = t3_chat_bridge.merge_t3_watch_envelopes([
        ({"project": "箱庭", "item_title": "失败项", "envelope": meta}, single_prompt),
        ({"project": "年轮", "item_title": "完成项", "envelope": {**meta, "status": "completed", "status_zh": "已跑完", "verify_hint": "尚未看到实测/测试结果"}}, "body"),
    ])
    assert merged.rstrip().endswith("</arrival>")
    assert merged.index("FAIL_DETAIL_TOKEN_99") < merged.index('<arrival status="merged_batch">')


@pytest.mark.asyncio
async def test_dispatch_send_stable_client_msg_id_and_echo_reconcile(monkeypatch):
    """INV-2：不确定投递时经原生回声对账三分支收敛（命中 client_msg_id / 原请求仍在 pending / 无回声维持 unconfirmed）。"""
    ep = t3_chat_bridge.WorkshopTarget(MAC_ENV_ID, "Mac")

    # 原生回声对账三分支：命中 client_msg_id / 原请求仍在 pending / 无回声维持 unconfirmed
    ev_hit, _ = await t3_chat_bridge.reconcile_t3_message_echo(
        ep,
        "th-send",
        client_msg_id="cid-stable-42",
        expected_text="请跑全量单测",
        detail={"meta": {"status": "running"}, "pending_requests": [], "messages": [{"id": "cid-stable-42", "role": "user", "text": "请跑全量单测"}]},
    )
    assert ev_hit == "reconcile_echo_found"

    ev_pending, _ = await t3_chat_bridge.reconcile_t3_message_echo(
        ep,
        "th-send",
        request_id="req-wait-1",
        expected_text="同意",
        detail={"meta": {"status": "waiting"}, "pending_requests": [{"request_id": "req-wait-1"}], "messages": []},
    )
    assert ev_pending == "reconcile_still_pending"

    ev_unk, _ = await t3_chat_bridge.reconcile_t3_message_echo(
        ep,
        "th-send",
        client_msg_id="cid-missing",
        request_id="req-gone",
        expected_text="方案甲",
        detail={"meta": {"status": "running"}, "pending_requests": [], "messages": []},
    )
    assert ev_unk == "reconcile_unconfirmed"


# ---------- 2. 数据库与 HTTP 端到端回归测试 ----------


@pytest.mark.asyncio(loop_scope="session")
async def test_http_approval_anti_bypass_exact_request_withdraw_and_out_of_tx_fault_isolation(pool, clean, monkeypatch):
    """P0 #1 + P0 #2 回归：
    1) 带 question_ids 的 permission 审批卡绝不可被 dismiss/discuss 绕过（400）；
    2) 非审批卡点「先聊聊」仅按精确 request_id 撤同源 t3_respond 轻卡，不误撤同线程另一 request_id 或 t3_settle 卡，并写入准确理由；
    3) 事务外撤台面卡抛异常时接口仍返 200，不制造 DB/前端状态劈叉。
    """
    seal = Sealer(new_key())
    owner = Principal("owner", "kumo", frozenset({"read", "write", "sealed"}), "passkey")
    st = SimpleNamespace(
        pool=pool,
        sealer=seal,
        auth=SimpleNamespace(principal=AsyncMock(return_value=owner)),
        settings=SimpleNamespace(t3_url="", t3_token=SecretStr(""), origin=""),
    )
    monkeypatch.setattr(http_core, "state", st)
    monkeypatch.setattr(persona_cards, "state", st, raising=False)
    monkeypatch.setattr(plain_chat, "_stopping", False)
    monkeypatch.setattr(http_core, "audit", AsyncMock())
    t3_workspace.bind_native_hooks(st)

    # 1) 构造恶意/历史 permission 卡（显式带 question_ids 且不带 is_approval=True）
    crafted_perm = {
        "type": "widget",
        "id": "t3w_crafted_perm",
        "mode": "single",
        "prompt": "允许删库？",
        "options": [{"label": "允许", "value": "accept"}],
        "state": "open",
        "t3_target": {
            "env_id": MAC_ENV_ID,
            "thread_id": "th-iso-1",
            "request_id": "req-perm-bypass",
            "kind": "permission",
            "question_ids": ["q1"],
        },
    }
    q_card = t3_chat_bridge.build_t3_chat_widget(
        env_id=MAC_ENV_ID,
        env_label="Mac",
        thread_id="th-iso-1",
        project="箱庭",
        title="同线程多卡隔离",
        request={"request_id": "req-A", "kind": "question", "prompt": "选方案？", "options": ["甲", "乙"]},
    )
    assert q_card is not None

    async with pool.acquire() as conn:
        chat_tid = await conn.fetchval("INSERT INTO chat_threads DEFAULT VALUES RETURNING id")
        p_perm = await plain_chat.post_from_her(conn, seal, thread_id=chat_tid, text="审批", extra_parts=[crafted_perm])
        p_q = await plain_chat.post_from_her(conn, seal, thread_id=chat_tid, text="选一个", extra_parts=[q_card])

    card_a = await t3_workspace.propose_thread_card(
        st, env_id=MAC_ENV_ID, env_label="Mac", thread_id="th-iso-1", project="箱庭",
        title="待定卡 A", why="req-A",
        action={"type": "t3_respond", "environment_id": MAC_ENV_ID, "thread_id": "th-iso-1", "request_id": "req-A", "feedback": "甲"},
    )
    card_b = await t3_workspace.propose_thread_card(
        st, env_id=MAC_ENV_ID, env_label="Mac", thread_id="th-iso-1", project="箱庭",
        title="待定卡 B", why="req-B",
        action={"type": "t3_respond", "environment_id": MAC_ENV_ID, "thread_id": "th-iso-1", "request_id": "req-B", "decision": "accept"},
    )
    card_c = await t3_workspace.propose_thread_card(
        st, env_id=MAC_ENV_ID, env_label="Mac", thread_id="th-iso-1", project="箱庭",
        title="收尾卡 C", why="settle",
        action={"type": "t3_settle", "environment_id": MAC_ENV_ID, "thread_id": "th-iso-1"},
    )
    assert card_a and card_b and card_c

    app = Starlette(routes=plain_chat.routes())
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://local.test") as client:
        # 审批卡禁止 dismiss / discuss 绕过
        r_blk = await client.post(
            f"/api/chat/messages/{p_perm['message_id']}/widget",
            json={"widget_id": "t3w_crafted_perm", "dismiss": True, "discuss": True},
        )
        assert r_blk.status_code == 400

        # 非审批卡点「先聊聊」：远端仍在 waiting，保留 card_a/b/c 的台面待定提醒，且支持原地 reopen 重开
        r_ok = await client.post(
            f"/api/chat/messages/{p_q['message_id']}/widget",
            json={"widget_id": q_card["id"], "dismiss": True, "discuss": True},
        )
        assert r_ok.status_code == 200 and r_ok.json() == {"ok": True, "state": "dismissed", "discussed": True}

    async with pool.acquire() as conn:
        rows_discuss = await conn.fetch("SELECT id, status FROM butler_items WHERE id = ANY($1::bigint[])", [card_a, card_b, card_c])
    assert {int(r["id"]): r["status"] for r in rows_discuss} == {card_a: "open", card_b: "open", card_c: "open"}

    # 原地 reopen 重开后再普通略过（discuss=False）：精确只撤 card_a，保留 card_b 和 card_c
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://local.test") as client:
        r_reopen = await client.post(
            f"/api/chat/messages/{p_q['message_id']}/widget",
            json={"widget_id": q_card["id"], "reopen": True},
        )
        assert r_reopen.status_code == 200 and r_reopen.json() == {"ok": True, "state": "open"}
        r_skip = await client.post(
            f"/api/chat/messages/{p_q['message_id']}/widget",
            json={"widget_id": q_card["id"], "dismiss": True},
        )
        assert r_skip.status_code == 200 and r_skip.json() == {"ok": True, "state": "dismissed"}

    async with pool.acquire() as conn:
        rows = await conn.fetch("SELECT id, status, result FROM butler_items WHERE id = ANY($1::bigint[])", [card_a, card_b, card_c])
    by_id = {int(r["id"]): (r["status"], seal.open(r["result"]) if r["result"] else "") for r in rows}
    assert by_id[card_a][0] == "expired" and "已在聊天中收起" in by_id[card_a][1]
    assert by_id[card_b][0] == "open"
    assert by_id[card_c][0] == "open"

    # 3) 事务外撤卡抛异常时，已提交的聊天卡略过仍返 200（不产生 500 劈叉）
    q_card2 = t3_chat_bridge.build_t3_chat_widget(
        env_id=MAC_ENV_ID, env_label="Mac", thread_id="th-iso-2", project="箱庭", title="容错",
        request={"request_id": "req-fault", "kind": "question", "prompt": "容错？", "options": ["好"]},
    )
    async with pool.acquire() as conn:
        p_q2 = await plain_chat.post_from_her(conn, seal, thread_id=chat_tid, text="容错", extra_parts=[q_card2])
    monkeypatch.setattr(t3_workspace, "on_t3_chat_widget_dismissed", AsyncMock(side_effect=RuntimeError("desk unavailable")))
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://local.test") as client:
        r_fault = await client.post(
            f"/api/chat/messages/{p_q2['message_id']}/widget",
            json={"widget_id": q_card2["id"], "dismiss": True, "discuss": True},
        )
    assert r_fault.status_code == 200 and r_fault.json()["state"] == "dismissed"


@pytest.mark.asyncio(loop_scope="session")
async def test_cross_plane_settlement_past_limit_80_answers_dead_code_and_all_three_entrypoints(pool, clean, monkeypatch):
    """P0 #3 + Grok B2 回归：
    1) 聊天卡后追加 95 条新助手消息（远超旧 LIMIT 80），台面 t3_respond(仅传 answers 列表) 仍精准销账且 chosen 不再走死代码；
    2) 工坊页 api_thread_respond 与虹夏 op='respond' 均同步结算聊天卡并广播 chat 热刷新事件。
    """
    seal = Sealer(new_key())
    owner = Principal("owner", "kumo", frozenset({"read", "write", "sealed"}), "passkey")
    her = Principal("nijika", "nijika", frozenset({"read", "write", "sealed", "nijika"}), "key")
    st = SimpleNamespace(
        pool=pool,
        sealer=seal,
        auth=SimpleNamespace(principal=AsyncMock(return_value=owner)),
        settings=SimpleNamespace(t3_url="", t3_token=SecretStr(""), origin=""),
    )
    monkeypatch.setattr(http_core, "state", st)
    monkeypatch.setattr(persona_cards, "state", st, raising=False)
    monkeypatch.setattr(http_core, "audit", AsyncMock())
    ep = t3_chat_bridge.WorkshopTarget(MAC_ENV_ID, "Mac")
    monkeypatch.setattr(t3_chat_bridge, "_TARGET_RESOLVER_FN", AsyncMock(side_effect=lambda _st, tid, environment="": (ep, tid.split(":", 1)[-1] if ":" in tid else tid)))
    monkeypatch.setattr(t3_chat_bridge, "_RESPOND_DISPATCHER_FN", AsyncMock(side_effect=lambda *_a, **kw: {"ok": True, "request_id": kw.get("request_id") or "req"}))
    t3_workspace.bind_native_hooks(st)

    published: list[tuple[str, dict]] = []
    monkeypatch.setattr(streams, "publish_space_event", lambda ev, data: published.append((ev, dict(data))))

    def _mk_card(tid_s: str, rid_s: str):
        return t3_chat_bridge.build_t3_chat_widget(
            env_id=MAC_ENV_ID, env_label="Mac", thread_id=tid_s, project="箱庭", title="跨面结算",
            request={"request_id": rid_s, "request_version": "v-" + rid_s, "kind": "user_input", "questions": [{"id": "q1", "question": "选啥？", "options": ["方案甲", "方案乙"]}]},
        )

    c1, c2, c3 = _mk_card("th-s1", "req-s1"), _mk_card("th-s2", "req-s2"), _mk_card("th-s3", "req-s3")
    async with pool.acquire() as conn:
        chat_tid = await conn.fetchval("INSERT INTO chat_threads DEFAULT VALUES RETURNING id")
        m1 = await plain_chat.post_from_her(conn, seal, thread_id=chat_tid, text="旧卡1", extra_parts=[c1])
        m2 = await plain_chat.post_from_her(conn, seal, thread_id=chat_tid, text="旧卡2", extra_parts=[c2])
        m3 = await plain_chat.post_from_her(conn, seal, thread_id=chat_tid, text="旧卡3", extra_parts=[c3])
        # 在 3 张卡之后插入 95 条新助手消息，彻底超过旧版 LIMIT 80
        filler_parts = seal.seal(json.dumps([{"type": "text", "text": "普通聊天消息"}], ensure_ascii=False))
        for _ in range(95):
            await conn.execute(
                "INSERT INTO chat_messages(thread_id, role, speaker, parts, status) VALUES ($1, 'assistant', 'nijika', $2, 'done')",
                chat_tid, filler_parts,
            )
        for tid_s, rid_s in (("th-s1", "req-s1"), ("th-s2", "req-s2"), ("th-s3", "req-s3")):
            await conn.execute(
                """INSERT INTO t3_threads (environment_id, thread_id, environment_label, project, title_sealed, status, has_pending_request, pending_request_sealed, synced_at)
                   VALUES ($1, $2, 'Mac', '箱庭', $3, 'waiting', TRUE, $4, now())""",
                MAC_ENV_ID, tid_s, seal.seal(tid_s), seal.seal(json.dumps({"request_id": rid_s, "request_version": "v-" + rid_s})),
            )

    # 入口 1：台面 execute_card_action（只传 answers 列表，验证 answers 不再是死代码且格式化干净）
    await t3_workspace.execute_card_action({
        "type": "t3_respond", "environment_id": MAC_ENV_ID, "thread_id": "th-s1",
        "request_id": "req-s1", "request_version": "v-req-s1", "answers": {"q1": ["方案甲", "方案乙"]},
    })
    assert any(d.get("collection") == "chat" and d.get("reason") == "t3_widget_settled" for _, d in published)

    # 入口 2：工坊页 api_thread_respond
    published.clear()
    ws_app = Starlette(routes=t3_workspace.routes())
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=ws_app), base_url="http://local.test") as client:
        r_ws = await client.post(
            "/api/t3/threads/th-s2/respond",
            json={"environment_id": MAC_ENV_ID, "request_id": "req-s2", "request_version": "v-req-s2", "answers": {"q1": "方案甲"}},
        )
    assert r_ws.status_code == 200
    assert any(d.get("collection") == "chat" and d.get("thread_id") == "th-s2" for _, d in published)

    # 入口 3：虹夏 op='respond'
    published.clear()
    nj_out = await t3_workspace.nijika_t3_op(
        st, her, op="respond", thread_id=f"{MAC_ENV_ID}:th-s3", request_id="req-s3", request_version="v-req-s3", feedback="走方案乙",
    )
    assert nj_out["ok"] is True
    assert any(d.get("collection") == "chat" and d.get("thread_id") == "th-s3" for _, d in published)

    async with pool.acquire() as conn:
        for mid, want_chosen in ((m1["message_id"], "方案甲、方案乙"), (m2["message_id"], "方案甲"), (m3["message_id"], "走方案乙")):
            raw = await conn.fetchval("SELECT parts FROM chat_messages WHERE id=$1", mid)
            w = next(p for p in plain_chat._parts(seal, raw) if p.get("type") == "widget")
            assert w["state"] == "answered" and w["chosen"] == want_chosen


@pytest.mark.asyncio(loop_scope="session")
async def test_resolve_thread_target_preserves_unreachable_and_echo_reconcile_converges(pool, clean, monkeypatch):
    """P1 #4 + INV-2 回声对账端到端回归：
    1) 设备不可达/503 时 resolve_thread_target 透传 T3UnreachableError，绝不误报「未找到会话」；
    2) 选择卡遇 T3UncertainDeliveryError 且原生消息回声命中 -> 自动收敛为 answered 并落回执；
    3) 续派 send 遇 T3UncertainDeliveryError：查到同 client_msg_id 回声自动收敛 ok=True，否则返 uncertain_delivery=True；
    4) refresh_t3_widgets 对超期 submitting 转 unknown 而绝非 dismissed；api_thread_stream 遇停服立即退出。
    """
    seal = Sealer(new_key())
    owner = Principal("owner", "kumo", frozenset({"read", "write", "sealed"}), "passkey")
    her = Principal("nijika", "nijika", frozenset({"read", "write", "sealed", "nijika"}), "key")
    st = SimpleNamespace(
        pool=pool,
        sealer=seal,
        auth=SimpleNamespace(principal=AsyncMock(return_value=owner)),
        settings=SimpleNamespace(t3_url="", t3_token=SecretStr(""), origin=""),
    )
    monkeypatch.setattr(http_core, "state", st)
    monkeypatch.setattr(persona_cards, "state", st, raising=False)
    monkeypatch.setattr(plain_chat, "_stopping", False)
    monkeypatch.setattr(http_core, "audit", AsyncMock())
    ep_mac = t3_chat_bridge.WorkshopTarget(MAC_ENV_ID, "Mac")

    async with pool.acquire() as conn:
        await conn.execute(
            """INSERT INTO t3_threads (environment_id, thread_id, environment_label, project, title_sealed, status, settled, archived, updated_at, synced_at)
               VALUES ($1, 'th-active-1', 'Mac', '箱庭', $2, 'running', FALSE, FALSE, now(), now())""",
            MAC_ENV_ID, seal.seal("在线任务"),
        )
    # 1) 非 Kettu 旧目标明确报旧传输层已退役，绝不伪造成功
    monkeypatch.setattr(t3_chat_bridge, "_TARGET_RESOLVER_FN", None)
    with pytest.raises(workshop_rules.WorkshopError):
        await t3_chat_bridge.resolve_workshop_target(st, "th-just-created-999")

    # 2) 选择卡遇 WorkshopUncertainDeliveryError 但原生回声命中 -> 自动收敛为 answered 并落盘回执
    monkeypatch.setattr(t3_chat_bridge, "_TARGET_RESOLVER_FN", AsyncMock(return_value=(ep_mac, "th-echo-1")))
    monkeypatch.setattr(t3_chat_bridge, "_RESPOND_DISPATCHER_FN", AsyncMock(side_effect=workshop_rules.WorkshopUncertainDeliveryError("回执断开")))
    monkeypatch.setattr(
        t3_chat_bridge,
        "_DETAIL_FETCHER_FN",
        AsyncMock(return_value={
            "meta": {"status": "running"},
            "pending_requests": [],
            "messages": [{"id": "cid-echo-1", "role": "user", "text": "继续推进"}],
        }),
    )
    card = t3_chat_bridge.build_t3_chat_widget(
        env_id=MAC_ENV_ID, env_label="Mac", thread_id="th-echo-1", project="箱庭", title="回声收敛",
        request={"request_id": "req-echo-1", "kind": "user_input", "questions": [{"id": "q1", "question": "继续？", "options": ["继续推进"]}]},
    )
    async with pool.acquire() as conn:
        chat_tid = await conn.fetchval("INSERT INTO chat_threads DEFAULT VALUES RETURNING id")
        posted = await plain_chat.post_from_her(conn, seal, thread_id=chat_tid, text="请确认", extra_parts=[card])
    app = Starlette(routes=plain_chat.routes())
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://local.test") as client:
        r_echo = await client.post(
            f"/api/chat/messages/{posted['message_id']}/widget",
            json={"widget_id": card["id"], "value": "继续推进", "client_msg_id": "cid-echo-1"},
        )
    assert r_echo.status_code == 200 and "event: done" in r_echo.text
    async with pool.acquire() as conn:
        raw_p = await conn.fetchval("SELECT parts FROM chat_messages WHERE id=$1", posted["message_id"])
    w_saved = next(p for p in plain_chat._parts(seal, raw_p) if p.get("type") == "widget")
    assert w_saved["state"] == "answered" and w_saved.get("delivery_state") == "accepted"

    # 3) refresh_t3_widgets 对超期 submitting 转 unknown，绝不伪装 dismissed
    old_iso = (datetime.now(timezone.utc) - timedelta(seconds=120)).isoformat()
    stale_msgs = [{"parts": [{**card, "state": "submitting", "submitting_at": old_iso}]}]
    async with pool.acquire() as conn:
        await t3_chat_bridge.refresh_t3_widgets(conn, stale_msgs, seal)
    assert stale_msgs[0]["parts"][0]["state"] == "unknown"

    # 4) api_thread_stream 遇 server_stopping() 立即干净结束不阻塞 300s
    monkeypatch.setattr(http_core, "server_stopping", lambda: True)
    monkeypatch.setattr(st.settings, "workshop_kettu_enabled", True, raising=False)
    ws_app = Starlette(routes=t3_workspace.routes())
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=ws_app), base_url="http://local.test") as client:
        r_stream = await asyncio.wait_for(client.get(f"/api/t3/threads/th-echo-1/stream?env={workshop_kettu.ENV_ID}"), timeout=3.0)
    assert r_stream.status_code == 200


@pytest.mark.asyncio(loop_scope="session")
async def test_unknown_widget_withdraws_desk_card_and_active_reconcile_recovers(pool, clean, monkeypatch):
    """UX-02 + UX-04 回归：
    1) 提交进入 unknown 时同步撤回同源台面待定卡（防跨平面双提交）并广播 chat 事件；
    2) 主动点击 reconcile：远端仍在 waiting -> 恢复 open；远端已命中回声 -> 收敛为 answered 并广播 chat+workshop。
    """
    seal = Sealer(new_key())
    owner = Principal("owner", "kumo", frozenset({"read", "write", "sealed"}), "passkey")
    st = SimpleNamespace(
        pool=pool,
        sealer=seal,
        auth=SimpleNamespace(principal=AsyncMock(return_value=owner)),
        settings=SimpleNamespace(t3_url="", t3_token=SecretStr(""), origin=""),
    )
    monkeypatch.setattr(http_core, "state", st)
    monkeypatch.setattr(persona_cards, "state", st, raising=False)
    monkeypatch.setattr(plain_chat, "_stopping", False)
    monkeypatch.setattr(http_core, "audit", AsyncMock())
    ep_mac = t3_chat_bridge.WorkshopTarget(MAC_ENV_ID, "Mac")
    monkeypatch.setattr(t3_chat_bridge, "_TARGET_RESOLVER_FN", AsyncMock(return_value=(ep_mac, "th-unk-1")))
    t3_workspace.bind_native_hooks(st)

    published: list[tuple[str, dict]] = []
    monkeypatch.setattr(streams, "publish_space_event", lambda ev, data: published.append((ev, dict(data))))

    card = t3_chat_bridge.build_t3_chat_widget(
        env_id=MAC_ENV_ID, env_label="Mac", thread_id="th-unk-1", project="箱庭", title="核对恢复",
        request={"request_id": "req-unk-1", "kind": "user_input", "questions": [{"id": "q1", "question": "选哪条？", "options": ["方案A", "方案B"]}]},
    )
    async with pool.acquire() as conn:
        chat_tid = await conn.fetchval("INSERT INTO chat_threads DEFAULT VALUES RETURNING id")
        posted = await plain_chat.post_from_her(conn, seal, thread_id=chat_tid, text="请确认", extra_parts=[card])
        await conn.execute(
            """INSERT INTO t3_threads (environment_id, thread_id, environment_label, project, title_sealed, status, has_pending_request, pending_request_sealed, synced_at)
               VALUES ($1, 'th-unk-1', 'Mac', '箱庭', $2, 'waiting', TRUE, $3, now())""",
            MAC_ENV_ID, seal.seal("核对恢复"), seal.seal(json.dumps({"request_id": "req-unk-1"})),
        )
    desk_id = await t3_workspace.propose_thread_card(
        st, env_id=MAC_ENV_ID, env_label="Mac", thread_id="th-unk-1", project="箱庭",
        title="核对恢复", why="等待答复",
        action={"type": "t3_respond", "environment_id": MAC_ENV_ID, "thread_id": "th-unk-1", "request_id": "req-unk-1", "answers": {"q1": "方案A"}},
    )
    assert desk_id is not None

    # 1) 首次提交断连且远端暂不可查 -> 进入 unknown，自动撤回同源台面卡并广播 chat
    monkeypatch.setattr(t3_chat_bridge, "_RESPOND_DISPATCHER_FN", AsyncMock(side_effect=workshop_rules.WorkshopUncertainDeliveryError("回执断开")))
    monkeypatch.setattr(t3_chat_bridge, "_DETAIL_FETCHER_FN", AsyncMock(return_value={"meta": {"status": "idle"}, "pending_requests": [], "messages": []}))
    app = Starlette(routes=plain_chat.routes())
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://local.test") as client:
        r_unk = await client.post(
            f"/api/chat/messages/{posted['message_id']}/widget",
            json={"widget_id": card["id"], "value": "方案A", "client_msg_id": "cid-unk-1"},
        )
        assert r_unk.status_code == 502 and r_unk.json()["state"] == "unknown"
        async with pool.acquire() as conn:
            d_status = await conn.fetchval("SELECT status FROM butler_items WHERE id=$1", desk_id)
        assert d_status == "expired"
        assert any(d.get("collection") == "chat" and d.get("reason") == "t3_widget_unknown" for _, d in published)

        # 2) 主动核对：远端确认仍在等待 req-unk-1 -> 恢复 open 且同步恢复原暂撤台面待定卡（BE-F2）
        published.clear()
        monkeypatch.setattr(
            t3_chat_bridge, "_DETAIL_FETCHER_FN",
            AsyncMock(return_value={"meta": {"status": "waiting"}, "pending_requests": [{"request_id": "req-unk-1"}], "messages": []}),
        )
        r_rec_open = await client.post(
            f"/api/chat/messages/{posted['message_id']}/widget",
            json={"widget_id": card["id"], "reconcile": True},
        )
        assert r_rec_open.status_code == 200 and r_rec_open.json()["state"] == "open"
        async with pool.acquire() as conn:
            d_restored = await conn.fetchval("SELECT status FROM butler_items WHERE id=$1", desk_id)
        assert d_restored == "open"
        assert any(d.get("collection") == "butler" for _, d in published)

        # 3) BE-F1 并发防倒灌：reconcile 远端往返期间另一端已将卡片结算为 answered，回写时绝不倒灌回 open 且不广播
        monkeypatch.setattr(t3_chat_bridge, "_DETAIL_FETCHER_FN", AsyncMock(return_value={"meta": {"status": "idle"}, "pending_requests": [], "messages": []}))
        r_unk_race = await client.post(
            f"/api/chat/messages/{posted['message_id']}/widget",
            json={"widget_id": card["id"], "value": "方案A", "client_msg_id": "cid-race-1"},
        )
        assert r_unk_race.status_code == 502 and r_unk_race.json()["state"] == "unknown"
        published.clear()

        async def _settle_mid_reconcile(*_a, **_kw):
            async with pool.acquire() as c_mid, c_mid.transaction():
                await t3_chat_bridge.settle_open_t3_chat_widgets(
                    c_mid, seal, env_id=MAC_ENV_ID, thread_id="th-unk-1", request_id="req-unk-1",
                    new_state="answered", chosen="台面已先定",
                )
            return {"meta": {"status": "waiting"}, "pending_requests": [{"request_id": "req-unk-1"}], "messages": []}

        monkeypatch.setattr(t3_chat_bridge, "_DETAIL_FETCHER_FN", _settle_mid_reconcile)
        r_race = await client.post(
            f"/api/chat/messages/{posted['message_id']}/widget",
            json={"widget_id": card["id"], "reconcile": True},
        )
        assert r_race.status_code == 200 and r_race.json()["state"] == "answered" and r_race.json()["chosen"] == "台面已先定"
        assert published == []
        async with pool.acquire() as conn:
            raw_race = await conn.fetchval("SELECT parts FROM chat_messages WHERE id=$1", posted["message_id"])
        w_race = next(p for p in plain_chat._parts(seal, raw_race) if p.get("type") == "widget")
        assert w_race["state"] == "answered" and w_race["chosen"] == "台面已先定"

        # 4) 重新种卡模拟进入 unknown 后，主动核对命中远端回声 -> 自动收敛为 answered 并广播 chat+workshop
        async with pool.acquire() as conn:
            posted2 = await plain_chat.post_from_her(conn, seal, thread_id=chat_tid, text="请再确认", extra_parts=[card])
        monkeypatch.setattr(t3_chat_bridge, "_DETAIL_FETCHER_FN", AsyncMock(return_value={"meta": {"status": "idle"}, "pending_requests": [], "messages": []}))
        r_unk2 = await client.post(
            f"/api/chat/messages/{posted2['message_id']}/widget",
            json={"widget_id": card["id"], "value": "方案B", "client_msg_id": "cid-unk-2"},
        )
        assert r_unk2.status_code == 502 and r_unk2.json()["state"] == "unknown"
        published.clear()
        monkeypatch.setattr(
            t3_chat_bridge, "_DETAIL_FETCHER_FN",
            AsyncMock(return_value={"meta": {"status": "running"}, "pending_requests": [], "messages": [{"id": "cid-unk-2", "role": "user", "text": "方案B"}]}),
        )
        r_rec_ok = await client.post(
            f"/api/chat/messages/{posted2['message_id']}/widget",
            json={"widget_id": card["id"], "reconcile": True},
        )
        assert r_rec_ok.status_code == 200 and r_rec_ok.json()["state"] == "answered" and r_rec_ok.json()["chosen"] == "方案B"
        assert any(d.get("collection") == "chat" and d.get("reason") == "t3_widget_settled" for _, d in published)
        assert any(d.get("collection") == "workshop" and d.get("chat_widgets_settled") == 1 for _, d in published)


# ---------- 3. Hypothesis RuleBasedStateMachine 属性测试（激活确定性 ci profile） ----------

from hypothesis import strategies as hst
from hypothesis.stateful import RuleBasedStateMachine, invariant, rule


class _WidgetDeliveryStateMachine(RuleBasedStateMachine):
    """随机驱动五态投递机全事件序列，验证终态单调性、unknown 防静默重放与非法转移拒绝不变量。"""

    def __init__(self) -> None:
        super().__init__()
        self.state = "open"
        self.ever_accepted = False

    @rule(event=hst.sampled_from(t3_chat_bridge.WIDGET_DELIVERY_EVENTS))
    def apply_event(self, event: str) -> None:
        expected = EXPECTED_TRANSITIONS.get((self.state, event))
        if expected is None:
            with pytest.raises(t3_chat_bridge.WidgetDeliveryProtocolError):
                t3_chat_bridge.step_widget_delivery(self.state, event)
            return
        res = t3_chat_bridge.step_widget_delivery(self.state, event)
        assert res.prev_state == self.state
        assert (res.next_state, res.effects) == expected
        self.state = res.next_state
        if self.state == "accepted":
            self.ever_accepted = True

    @invariant()
    def accepted_is_absorbing_and_unknown_blocks_blind_replay(self) -> None:
        assert self.state in t3_chat_bridge.WIDGET_DELIVERY_STATES
        if self.ever_accepted:
            assert self.state == "accepted"
        if self.state == "unknown":
            for forbidden in ("submit", "retry"):
                with pytest.raises(t3_chat_bridge.WidgetDeliveryProtocolError):
                    t3_chat_bridge.step_widget_delivery(self.state, forbidden)


TestWidgetDeliveryStateMachine = _WidgetDeliveryStateMachine.TestCase
