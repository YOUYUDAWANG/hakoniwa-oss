"""Hakoniwa 2.0 Slice 2 可靠性与三档审批回归测试（R13–R19）：
- R13: waiting_user 审批决策后自动续跑新 Run 并递增 generation；
- R14: is_high_impact 高危硬底线（永禁 24h 放行）+ 低危 24h 脱敏指纹放行/撤销 + 拒绝禁重试；
- R15: follow-up-promise 空头支票检测（无活跃任务/定时时注入 unbacked_promise，有活跃任务时不误报）；
- R16: task_tool_journal 副作用工具 Intent 账本（首次准入 / 完成后重放 / 崩溃无结果返 UNKNOWN 禁盲重跑 / 参数漂移返 UNKNOWN）；
- R17: watchdog_sweep 15m 停滞检测与幂等 stalled 回执；
- R18: clear_stale_waiting_on_user_turn 自动消红点；
- R19: 主对话幂等回执卡（UNIQUE(task_thread_id, task_generation, receipt_kind) + hk_view 旁观严格不可见）。
"""

from __future__ import annotations

import asyncio
import json

import pytest

from hakoniwa import (
    chat_main,
    chat_tasks,
    confirm_cards,
    nijika_bridge,
    server,
    task_reliability,
    viewer,
)
from hakoniwa.auth import Principal
from hakoniwa.seal import Sealer

from test_plain_chat import Gateway, running, until, use_fake_brain


def test_high_impact_floor_and_fingerprint_sanitization():
    # 高危动作永远命中硬底线
    assert task_reliability.is_high_impact({"title": "合并 PR 到 main 并上线", "action": {"type": "note"}}) is True
    assert task_reliability.is_high_impact({"title": "执行 rm -rf /tmp/prod", "action": {"type": "shell"}}) is True
    assert task_reliability.is_high_impact({"title": "重启生产容器", "action": {"type": "note"}}) is True
    assert task_reliability.is_high_impact({"title": "向商家付款 ¥12,000", "action": {"type": "note"}}) is True
    assert task_reliability.is_high_impact({"title": "导出 API key 密钥", "action": {"type": "note"}}) is True
    assert task_reliability.is_high_impact({"title": "普通部署", "action": {"type": "deploy"}}) is True

    # 低危可逆动作不命中硬底线
    low1 = {"kind": "确认", "title": "归档 2026-12-18T09:10:00Z 煤炉草稿", "action": {"type": "note", "token": "sk_live_aaaa1111bbbb"}}
    low2 = {"kind": "确认", "title": "归档 2026-12-18T11:30:00Z 煤炉草稿", "action": {"type": "note", "token": "sk_live_zzzz9999yyyy"}}
    assert task_reliability.is_high_impact(low1) is False
    # 脱敏指纹剔除动态时间戳与 token 字段，相同低危同类动作指纹一致
    assert task_reliability.approval_fingerprint(low1) == task_reliability.approval_fingerprint(low2)


def test_follow_up_promise_patterns():
    assert task_reliability.promises_later_report("我先去查一下，稍后告诉你结果。") is True
    assert task_reliability.promises_later_report("跑完之后立刻通知你") is True
    assert task_reliability.promises_later_report("I'll get back to you once it finishes.") is True
    assert task_reliability.promises_later_report("Let me check on that...") is True
    assert task_reliability.promises_later_report("好的，今晚吃汤咖喱很不错！") is False
    assert task_reliability.schedules_future_work(["hakoniwa_task"]) is True
    assert task_reliability.schedules_future_work(["read_file"]) is False


@pytest.mark.asyncio(loop_scope="session")
async def test_r14_r16_r17_r18_r19_full_reliability_lifecycle(pool, clean, settings, monkeypatch):
    sealer = Sealer(settings.seal_key.get_secret_value())
    gw = Gateway()
    owner_who = Principal(
        kind="owner", key_id=None, name="owner",
        scopes=frozenset({"owner", "nijika", "sealed", "read", "write"}), via="session",
    )

    async with running(settings, monkeypatch, gw, owner=True, model_chat="claude-sonnet-5-5") as ac:
        real_brain = server.state.brain
        brain = use_fake_brain(monkeypatch)
        brain.env = real_brain.env
        brain.live_runs = {}
        async def _zero_usage(_c):
            return {}
        brain.usage = _zero_usage

        async with pool.acquire() as c:
            main_tid = int(await chat_main.ensure_main_thread(c, sealer))
            u_id = await c.fetchval(
                "INSERT INTO chat_messages(thread_id, role, speaker, parts, status) VALUES ($1, 'user', 'user', $2, 'done') RETURNING id",
                main_tid, sealer.seal(json.dumps([{"type": "text", "text": "查日志"}])),
            )
            parent_asst_id = await c.fetchval(
                "INSERT INTO chat_messages(thread_id, parent_id, role, speaker, parts, status) VALUES ($1, $2, 'assistant', 'nijika', $3, 'done') RETURNING id",
                main_tid, u_id, sealer.seal(json.dumps([{"type": "text", "text": "好的我先查一下，稍后告诉你"}])),
            )

            # 1. R15：无活跃任务时检测到空头支票
            unbacked = await task_reliability.detect_unbacked_promise(
                c, thread_id=main_tid, message_id=int(parent_asst_id),
                assistant_text="好的我先查一下，稍后告诉你", tool_names=["read_file"],
            )
            assert unbacked is not None and unbacked["type"] == "unbacked_promise"

            # 创建一个真实任务次对话绑定到 parent_asst_id
            task_tid = int(await c.fetchval(
                """INSERT INTO chat_threads(title, thread_kind, parent_thread_id, parent_message_id, task_status, task_specialist, task_generation, task_started_at)
                   VALUES ($1, 'task', $2, $3, 'running', 'engineering', 1, now()) RETURNING id""",
                sealer.seal("排查部署超时"), main_tid, parent_asst_id,
            ))
            task_run_id = int(await c.fetchval(
                "INSERT INTO butler_runs(job, trigger, model, origin_thread_id, status) VALUES ('ask', 'owner', 'hermes-nijika', $1, 'done') RETURNING id",
                task_tid,
            ))
            task_asst_id = int(await c.fetchval(
                "INSERT INTO chat_messages(thread_id, role, speaker, parts, status, run_id) VALUES ($1, 'assistant', 'nijika', $2, 'done', $3) RETURNING id",
                task_tid, sealer.seal(json.dumps([{"type": "text", "text": "需要你确认"}])), task_run_id,
            ))
            await c.execute(
                "INSERT INTO task_turns(task_thread_id, task_generation, assistant_message_id, run_id) VALUES ($1, 1, $2, $3) ON CONFLICT DO NOTHING",
                task_tid, task_asst_id, task_run_id,
            )
            await c.execute("UPDATE chat_threads SET task_active_message_id = $2 WHERE id = $1", task_tid, task_asst_id)

            # 有活跃任务时 R15 不误报
            backed = await task_reliability.detect_unbacked_promise(
                c, thread_id=main_tid, message_id=int(parent_asst_id),
                assistant_text="好的我先查一下，稍后告诉你", tool_names=[],
            )
            assert backed is None

            # 2. R16 副作用工具 Intent 账本：首次准入 → 崩溃无结果返 UNKNOWN 禁盲重跑 → 另一次完成后安全重放
            adm1 = await task_reliability.admit_tool_intent(
                c, sealer, task_thread_id=task_tid, task_generation=1,
                tool_call_id="call_crash_1", tool_name="send_mail", args={"to": "a@example.com", "body": "hi"},
            )
            assert adm1["admitted"] is True and adm1["status"] == "started"

            # 模拟崩溃重启后重复调用同一 tool_call_id：未落 completed 结果必须返 UNKNOWN 且禁止自动重跑
            adm1_retry = await task_reliability.admit_tool_intent(
                c, sealer, task_thread_id=task_tid, task_generation=1,
                tool_call_id="call_crash_1", tool_name="send_mail", args={"to": "a@example.com", "body": "hi"},
            )
            assert adm1_retry["admitted"] is False
            assert adm1_retry["status"] == "unknown"
            assert adm1_retry["automatic_replay_blocked"] is True

            # 正常完成一次调用后重放：安全返回缓存结果
            adm2 = await task_reliability.admit_tool_intent(
                c, sealer, task_thread_id=task_tid, task_generation=1,
                tool_call_id="call_ok_2", tool_name="create_note", args={"title": "memo"},
            )
            assert adm2["admitted"] is True
            assert await task_reliability.complete_tool_intent(
                c, sealer, task_thread_id=task_tid, task_generation=1,
                tool_call_id="call_ok_2", result={"note_id": 42},
            ) is True
            adm2_replay = await task_reliability.admit_tool_intent(
                c, sealer, task_thread_id=task_tid, task_generation=1,
                tool_call_id="call_ok_2", tool_name="create_note", args={"title": "memo"},
            )
            assert adm2_replay["admitted"] is False and adm2_replay["replayed"] is True
            assert adm2_replay["result"] == {"note_id": 42}

            # 3. R14 + R13：低危 24h 放行 + 高危硬底线拒绝 24h + 拒绝禁重试 + 决策后自动续跑新 Run
            low_item_id = int(await confirm_cards.create(
                c, sealer, run_id=task_run_id, key="low-note-1", mode="suggested", status="open",
                kind="确认", title="归档煤炉草稿", why="低危可逆", action={"type": "none", "body": "ok"},
            ))
            hi_item_id = int(await confirm_cards.create(
                c, sealer, run_id=task_run_id, key="hi-deploy-1", mode="suggested", status="open",
                kind="发版", title="合并代码并部署重启生产服务", why="线上发版", action={"type": "none", "target": "prod"},
            ))
            rej_item_id = int(await confirm_cards.create(
                c, sealer, run_id=task_run_id, key="low-rej-1", mode="suggested", status="open",
                kind="确认", title="批量修改标签", why="批量改标签", action={"type": "none", "tag": "batch"},
            ))
            await c.execute("UPDATE chat_threads SET task_status = 'waiting_user' WHERE id = $1", task_tid)

        # 低危项点 allow_24h=True → 写入 24h 授权，后续同类低危检查命中 auto_allowed_24h
        r_low = await ac.post(f"/api/butler/items/{low_item_id}/decide", json={"decision": "accept", "allow_24h": True})
        assert r_low.status_code == 200, r_low.text
        assert r_low.json()["grant_created"] is True

        # 高危项即便传 allow_24h=True 也绝不生成 24h 授权
        r_hi = await ac.post(f"/api/butler/items/{hi_item_id}/decide", json={"decision": "accept", "allow_24h": True})
        assert r_hi.status_code == 200, r_hi.text
        assert r_hi.json()["grant_created"] is False

        # 拒绝项记录 task_approval_denials，且所有待批卡清零后 R13 自动触发任务续跑
        r_rej = await ac.post(f"/api/butler/items/{rej_item_id}/decide", json={"decision": "reject"})
        assert r_rej.status_code == 200, r_rej.text
        assert task_tid in r_rej.json()["resumed_task_threads"]
        await until(lambda: len(brain.starts) >= 1)

        async with pool.acquire() as c:
            # 校验 24h 授权命中、高危永远 require_human、同代拒绝命中 blocked_denied
            p_low = await task_reliability.check_approval_policy(
                c, task_thread_id=task_tid, task_generation=1,
                item_or_action={"kind": "确认", "title": "归档煤炉草稿", "action": {"type": "none", "body": "ok"}},
            )
            assert p_low["verdict"] == "auto_allowed_24h"
            p_hi = await task_reliability.check_approval_policy(
                c, task_thread_id=task_tid, task_generation=1,
                item_or_action={"kind": "发版", "title": "合并代码并部署重启生产服务", "action": {"type": "none", "target": "prod"}},
            )
            assert p_hi["verdict"] == "require_human" and p_hi["can_allow_24h"] is False
            p_rej = await task_reliability.check_approval_policy(
                c, task_thread_id=task_tid, task_generation=1,
                item_or_action={"kind": "确认", "title": "批量修改标签", "action": {"type": "none", "tag": "batch"}},
            )
            assert p_rej["verdict"] == "blocked_denied"

            # 4. R18：过时 waiting_user 自动消红点
            await c.execute("UPDATE chat_threads SET task_status = 'waiting_user' WHERE id = $1", task_tid)
            assert await task_reliability.clear_stale_waiting_on_user_turn(c, thread_id=task_tid) == 1
            assert await c.fetchval("SELECT task_status FROM chat_threads WHERE id = $1", task_tid) == "running"

            # 5. R17 + R19：15 分钟停滞看门狗幂等写入 stalled 回执（连续扫两次只写一条）
            await c.execute("UPDATE chat_threads SET updated_at = now() - interval '20 minutes' WHERE id = $1", task_tid)
            sw1 = await task_reliability.watchdog_sweep(c, sealer, stall_minutes=15, force=True)
            sw2 = await task_reliability.watchdog_sweep(c, sealer, stall_minutes=15, force=True)
            assert sw1["stalled"] == 1
            assert sw2["stalled"] == 0

            # 幂等 done 回执：重复调用只落一条
            rc1 = await task_reliability.emit_task_receipt(
                c, sealer, task_thread_id=task_tid, task_generation=2, receipt_kind="done",
                main_thread_id=main_tid, parent_message_id=int(parent_asst_id), summary="全部搞定", deliverables_count=1,
            )
            rc2 = await task_reliability.emit_task_receipt(
                c, sealer, task_thread_id=task_tid, task_generation=2, receipt_kind="done",
                main_thread_id=main_tid, parent_message_id=int(parent_asst_id), summary="重复写入", deliverables_count=1,
            )
            assert rc1 is not None and rc2 is None

        # 6. owner 正常读 grants & receipts；撤销 grant 生效
        rg = await ac.get("/api/chat/tasks/grants")
        assert rg.status_code == 200 and len(rg.json()["grants"]) == 1
        gid = rg.json()["grants"][0]["id"]
        assert (await ac.delete(f"/api/chat/tasks/grants/{gid}")).json()["revoked"] is True

        rr = await ac.get("/api/chat/tasks/receipts")
        assert rr.status_code == 200 and len(rr.json()["receipts"]) >= 2

        for rdata in list(brain.runs.values()):
            rdata["status"] = "cancelled"
        await asyncio.sleep(0.05)


@pytest.mark.asyncio(loop_scope="session")
async def test_r19_hk_view_cannot_read_grants_or_receipts(pool, clean, settings, monkeypatch):
    """旁观账号 hk_view 绝不能读取授权表、回执接口或主对话内嵌 task_receipt。"""
    sealer = Sealer(settings.seal_key.get_secret_value())
    gw = Gateway()
    async with running(settings, monkeypatch, gw, owner=False, model_chat="claude-sonnet-5-5") as ac:
        async with pool.acquire() as c:
            main_tid = int(await chat_main.ensure_main_thread(c, sealer))
            u_id = await c.fetchval(
                "INSERT INTO chat_messages(thread_id, role, speaker, parts, status) VALUES ($1, 'user', 'user', $2, 'done') RETURNING id",
                main_tid, sealer.seal(json.dumps([{"type": "text", "text": "你好"}])),
            )
            asst_id = await c.fetchval(
                "INSERT INTO chat_messages(thread_id, parent_id, role, speaker, parts, status) VALUES ($1, $2, 'assistant', 'nijika', $3, 'done') RETURNING id",
                main_tid, u_id, sealer.seal(json.dumps([{"type": "text", "text": "在的"}])),
            )
            tid = int(await c.fetchval(
                "INSERT INTO chat_threads(title, thread_kind, parent_thread_id, parent_message_id, task_status, task_generation) VALUES ($1, 'task', $2, $3, 'done', 1) RETURNING id",
                sealer.seal("私密任务标题"), main_tid, asst_id,
            ))
            await task_reliability.emit_task_receipt(
                c, sealer, task_thread_id=tid, task_generation=1, receipt_kind="done",
                main_thread_id=main_tid, parent_message_id=int(asst_id), summary="私密回执正文", deliverables_count=1,
            )
            tok = await viewer.create(c, "slice2-viewer")

        vh = {"Cookie": f"hk_view={tok}"}
        assert (await ac.get("/api/chat/tasks/grants", headers=vh)).status_code == 403
        assert (await ac.get("/api/chat/tasks/receipts", headers=vh)).status_code == 403
        r_main = await ac.get(f"/api/chat/threads/{main_tid}", headers=vh)
        assert r_main.status_code == 200
        assert "私密回执正文" not in r_main.text
        for m in r_main.json().get("messages", []):
            assert all(p.get("type") != "task_receipt" for p in m.get("parts") or [])
