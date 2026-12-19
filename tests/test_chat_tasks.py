"""Slice 1 独立任务次对话回归测试（R04–R12）：
1. Migration 246 结构与主对话 backfill；
2. 独立 lane='task' 与 lane='chat' 认领隔离，确保任务次对话绝不阻塞主对话；
3. hakoniwa_task(spawn/update/complete/list) 经由 start_turn 创建真实任务线程与 system:task_handoff；
4. P0-4 真值状态机（update/complete 绝不虚标 done；on_turn_settled 凭 active_message_id 推进终态，拒绝旧消息覆盖）；
5. P0-6 严苛权限边界（拒绝 viewer / work / agent_chat / relayed_consent / 非主对话 / 缺失回合元数据）；
6. 主会话列表、搜索、current_thread 与 daytalk 隔离 task 线程与 handoff；
7. 诚实 Stop（200 / 202 / 已结束幂等）、主对话内嵌 TaskCard 重载水合、内容无关 SSE tasks_changed 通知。
"""

from __future__ import annotations

import asyncio
import json
from typing import Any

import pytest

from hakoniwa import (
    bridge_lease,
    chat_main,
    chat_tasks,
    daytalk,
    nijika_bridge,
    plain_chat,
    server,
    streams,
    viewer,
)
from hakoniwa.auth import Principal, create_key
from hakoniwa.seal import Sealer

from test_plain_chat import Gateway, running, until, use_fake_brain


async def _seed_running_turn(
    pool,
    sealer: Sealer,
    *,
    thread_id: int | None = None,
    context_override: dict[str, Any] | None = None,
    trigger: str = "owner",
):
    """在 DB 中构造正在执行的桥接轮次（含 nijika_inbox claimed 任务行与 running butler_runs）。"""
    async with pool.acquire() as c:
        if thread_id is None:
            thread_id = int(await chat_main.ensure_main_thread(c, sealer))
        ctx = {
            "source": "chat",
            "chat_thread_id": thread_id,
            "main_thread": True,
            "scope": "private",
            **(context_override or {}),
        }
        rid = await c.fetchval(
            "INSERT INTO butler_runs(job, trigger, model, thread_id, origin_thread_id, status, request_context) "
            "VALUES ('ask', $1, 'hermes-nijika', $2, $2, 'running', $3) RETURNING id",
            trigger,
            thread_id,
            sealer.seal(json.dumps(ctx, ensure_ascii=False)),
        )
        u_id = await c.fetchval(
            "INSERT INTO chat_messages(thread_id, role, speaker, parts, status) "
            "VALUES ($1, 'user', 'user', $2, 'done') RETURNING id",
            thread_id,
            sealer.seal(json.dumps([{"type": "text", "text": "帮我并行查一下部署日志和依赖升级"}])),
        )
        a_id = await c.fetchval(
            "INSERT INTO chat_messages(thread_id, parent_id, role, speaker, parts, status, run_id) "
            "VALUES ($1, $2, 'assistant', 'nijika', $3, 'streaming', $4) RETURNING id",
            thread_id,
            u_id,
            sealer.seal(json.dumps([{"type": "text", "text": "好，我分个任务线程并行帮你查"}])),
            rid,
        )
        inbox_id = await nijika_bridge.enqueue_task(
            c,
            sealer,
            task_kind="user_chat",
            prompt="帮我并行查一下部署日志和依赖升级",
            sender="owner",
            job="ask",
            run_id=rid,
            context=ctx,
        )
        await c.execute("UPDATE nijika_inbox SET bridge_status='claimed' WHERE id=$1", inbox_id)
    return {"thread_id": thread_id, "run_id": rid, "user_msg_id": u_id, "asst_msg_id": a_id, "task_id": inbox_id}


def test_humanize_and_stop_helpers():
    assert chat_tasks.humanize_activity_label("read_file: server.py") == "查看文件：server.py"
    assert chat_tasks.humanize_activity_label("search_web: FastAPI 0.120") == "检索网页：FastAPI 0.120"
    assert chat_tasks.humanize_activity_label("run_command: pytest -q") == "运行测试与构建验证"
    assert chat_tasks.humanize_activity_label("run_command: ls -la") == "执行命令：ls -la"
    assert chat_tasks.humanize_activity_label("hakoniwa_task") == ""
    assert chat_tasks.is_bookkeeping_tool("hakoniwa_task") is True
    assert chat_tasks.is_bookkeeping_tool("read_file") is False
    assert chat_tasks.is_stop_task_prompt("别跑了") is True
    assert chat_tasks.is_stop_task_prompt("停止任务") is True
    assert chat_tasks.is_stop_task_prompt("stop running") is True
    # 红队 P1-4 否定句与非停止指令绝不误杀
    assert chat_tasks.is_stop_task_prompt("不要停止，继续检查") is False
    assert chat_tasks.is_stop_task_prompt("把停止按钮改小") is False
    assert chat_tasks.is_stop_task_prompt("先停掉进程再重启") is False
    assert chat_tasks.is_stop_task_prompt("请把结果按时间排序输出") is False


@pytest.mark.asyncio(loop_scope="session")
async def test_migration_246_and_task_lane_isolation(pool, clean, settings):
    """R04 + R05：主对话标记 thread_kind='main'，task lane 与 chat lane 严格互不阻塞。"""
    sealer = Sealer(settings.seal_key.get_secret_value())
    async with pool.acquire() as c:
        main_tid = int(await chat_main.ensure_main_thread(c, sealer))
        kind = await c.fetchval("SELECT thread_kind FROM chat_threads WHERE id=$1", main_tid)
        assert kind == "main"

        # 入队 2 个任务次对话任务 + 1 个主对话 chat 任务
        t_task_1 = await nijika_bridge.enqueue_task(
            c, sealer, task_kind="user_chat", prompt="后台代码分析 1", sender="owner", job="ask",
            context={"source": "chat", "chat_thread_id": 9001, "task_thread": True, "main_thread": False},
        )
        t_task_2 = await nijika_bridge.enqueue_task(
            c, sealer, task_kind="user_chat", prompt="后台代码分析 2", sender="owner", job="ask",
            context={"source": "chat", "chat_thread_id": 9002, "task_thread": True, "main_thread": False},
        )
        t_main = await nijika_bridge.enqueue_task(
            c, sealer, task_kind="user_chat", prompt="小夏今天天气不错", sender="owner", job="ask",
            context={"source": "chat", "chat_thread_id": main_tid, "main_thread": True},
        )

    # chat lane 绝不认领 task_thread=True，第一时间认领主对话 t_main
    claimed_chat = await nijika_bridge._claim_one(pool, sealer, lane="chat")
    assert claimed_chat is not None and claimed_chat["task_id"] == t_main

    # 再次认领 chat lane 应为空（2 个任务仍在 task lane 里）
    assert await nijika_bridge._claim_one(pool, sealer, lane="chat") is None

    # task lane 依次认领 2 个任务次对话，且绝不覆盖主对话的 busy_run_id（红队 P1-1）
    async with pool.acquire() as c:
        await c.execute("UPDATE nijika_bridge_state SET busy_task_id=$1, busy_run_id=777 WHERE id=1", t_main)
    c1 = await nijika_bridge._claim_one(pool, sealer, lane="task")
    c2 = await nijika_bridge._claim_one(pool, sealer, lane="task")
    assert {c1["task_id"], c2["task_id"]} == {t_task_1, t_task_2}
    assert await nijika_bridge._claim_one(pool, sealer, lane="task") is None
    async with pool.acquire() as c:
        st_row = await c.fetchrow("SELECT busy_task_id, busy_run_id FROM nijika_bridge_state WHERE id=1")
        assert int(st_row["busy_task_id"]) == t_main
        assert int(st_row["busy_run_id"]) == 777
        # lane='task' 缺失显式 task_id/run_id 时绝不回退主对话 busy_run_id
        inv = await nijika_bridge.active_turn_context(c, sealer, lane="task", who=None)
        assert inv.get("_invalid_turn") is True


@pytest.mark.asyncio(loop_scope="session")
async def test_spawn_update_complete_state_machine_and_isolation(pool, clean, settings, monkeypatch):
    """R06 + R07 + R08 + R09 + R11：完整验证 spawn/去重/上限/真值状态机/隔离/SSE/TaskCard 水合。"""
    sealer = Sealer(settings.seal_key.get_secret_value())
    gw = Gateway()
    events: list[tuple[str, dict[str, Any]]] = []
    real_pub = streams.publish_space_event

    def _capture_pub(ev_type: str, payload: dict[str, Any] | None = None):
        events.append((ev_type, dict(payload or {})))
        return real_pub(ev_type, payload)

    monkeypatch.setattr(streams, "publish_space_event", _capture_pub)
    owner_who = Principal(
        kind="owner", key_id=None, name="owner",
        scopes=frozenset({"owner", "nijika", "sealed", "read", "write"}), via="session",
    )

    async with running(settings, monkeypatch, gw, owner=True, model_chat="claude-sonnet-5-5") as ac:
        brain = use_fake_brain(monkeypatch)
        brain.live_runs = {}
        async def _zero_usage(_c):
            return {}
        brain.usage = _zero_usage
        monkeypatch.setattr(plain_chat, "STOP_WAIT", 0.05)
        monkeypatch.setattr(plain_chat, "NIJIKA_STOP_GRACE", 0.05)
        seed = await _seed_running_turn(pool, sealer)
        monkeypatch.setattr(
            nijika_bridge,
            "current_mcp_turn_meta",
            lambda: {"task_id": seed["task_id"], "run_id": seed["run_id"], "lane": "chat"},
        )

        # 1. spawn 经由 start_turn 创建真实任务线程与 system:task_handoff
        res = await chat_tasks.hakoniwa_task_op(
            server.state,
            owner_who,
            op="spawn",
            title="排查部署日志报错",
            goal="检查最近 3 次部署日志，定位超时根因并给出修复建议",
            specialist="engineering",
        )
        assert res["ok"] is True, res
        assert res.get("deduplicated") is not True
        task_tid = res["task_thread_id"]
        assert task_tid > 0 and task_tid != seed["thread_id"]
        assert res["status"] == "running"
        assert res["specialist"] == "engineering"
        assert res["specialist_label"] == "开发工坊"
        await until(lambda: len(brain.starts) == 1)
        st_call = brain.starts[0]
        assert st_call["context"]["chat_thread_id"] == task_tid
        assert st_call["context"]["task_thread"] is True
        assert st_call["context"]["main_thread"] is False
        assert st_call["context"]["task_specialist"] == "engineering"
        assert st_call["context"]["task_generation"] == 1
        assert st_call["context"].get("no_observe") is not True  # 红队 P1-2：保留个人写工具权限

        # 红队 P1-4：butler_runs.steps 为正整数时 GET /api/chat/tasks 绝不报 500
        async with pool.acquire() as c:
            await c.execute("UPDATE butler_runs SET steps = 7 WHERE id = $1", st_call["run"])
        r_tasks_steps = await ac.get("/api/chat/tasks")
        assert r_tasks_steps.status_code == 200, r_tasks_steps.text

        # 检查 SSE tasks_changed 绝不泄漏私有标题/摘要
        task_events = [p for ev, p in events if ev == "tasks_changed"]
        assert task_events and all(p.get("type") == "tasks_changed" and set(p) <= {"type", "version"} for p in task_events)

        # 检查 DB：真实 task 线程 + system:task_handoff 用户消息 + streaming 助手消息
        async with pool.acquire() as c:
            t_row = await c.fetchrow(
                "SELECT thread_kind, parent_thread_id, parent_message_id, task_status, task_generation, task_active_message_id "
                "FROM chat_threads WHERE id=$1",
                task_tid,
            )
            assert t_row["thread_kind"] == "task"
            assert t_row["parent_thread_id"] == seed["thread_id"]
            assert t_row["parent_message_id"] == seed["asst_msg_id"]
            assert t_row["task_status"] == "running"
            assert t_row["task_generation"] == 1
            active_mid = int(t_row["task_active_message_id"])
            assert active_mid > 0

            handoff_author = await c.fetchval(
                "SELECT author FROM chat_messages WHERE thread_id=$1 AND role='user' ORDER BY id ASC LIMIT 1",
                task_tid,
            )
            assert handoff_author == "system:task_handoff"

            # 2. current_thread 必须排除 task 线程与 system:task_handoff
            cur = await plain_chat.current_thread(c, sealer)
            assert cur is not None and cur["id"] == seed["thread_id"]
            assert daytalk._is_no_observe_ctx(sealer, sealer.seal(json.dumps({"task_handoff": True}))) is True

        # 3. 同轮同标题同目标去重
        dup = await chat_tasks.hakoniwa_task_op(
            server.state,
            owner_who,
            op="spawn",
            title="排查部署日志报错",
            goal="检查最近 3 次部署日志，定位超时根因并给出修复建议",
            specialist="engineering",
        )
        assert dup["ok"] is True
        assert dup["deduplicated"] is True
        assert dup["task_thread_id"] == task_tid
        assert len(brain.starts) == 1

        # 4. P0-4 真值状态机：在任务次对话的真实回合中调用 update / complete 绝不虚标 done
        async with pool.acquire() as c:
            task_run_id = await c.fetchval("SELECT run_id FROM chat_messages WHERE id=$1", active_mid)
            task_inbox_id = await nijika_bridge.enqueue_task(
                c,
                sealer,
                task_kind="user_chat",
                prompt="执行排查",
                sender="owner",
                job="ask",
                run_id=task_run_id,
                context={"source": "chat", "chat_thread_id": task_tid, "task_thread": True, "main_thread": False},
            )
            await c.execute("UPDATE nijika_inbox SET bridge_status='claimed' WHERE id=$1", task_inbox_id)

        monkeypatch.setattr(
            nijika_bridge,
            "current_mcp_turn_meta",
            lambda: {"task_id": task_inbox_id, "run_id": task_run_id, "lane": "task"},
        )
        upd = await chat_tasks.hakoniwa_task_op(
            server.state,
            owner_who,
            op="update",
            progress="read_file: deploy.log",
            deliverables=[{"kind": "file", "title": "deploy_audit.md", "detail": "超时定位报告"}],
        )
        assert upd["ok"] is True, upd

        comp = await chat_tasks.hakoniwa_task_op(
            server.state,
            owner_who,
            op="complete",
            summary="已定位 Nginx 60s 超时并给出配置补丁",
            deliverables=[{"kind": "doc", "title": "修复补丁说明", "url": "/docs/fix"}],
        )
        assert comp["ok"] is True, comp
        async with pool.acquire() as c:
            assert await c.fetchval("SELECT task_status FROM chat_threads WHERE id=$1", task_tid) == "running"

        # 5. 切回主对话回合：并发上限最多 3 个活跃任务，第 4 个拒绝
        monkeypatch.setattr(
            nijika_bridge,
            "current_mcp_turn_meta",
            lambda: {"task_id": seed["task_id"], "run_id": seed["run_id"], "lane": "chat"},
        )
        r2 = await chat_tasks.hakoniwa_task_op(server.state, owner_who, op="spawn", title="任务二", goal="目标二")
        r3 = await chat_tasks.hakoniwa_task_op(server.state, owner_who, op="spawn", title="任务三", goal="目标三")
        r4 = await chat_tasks.hakoniwa_task_op(server.state, owner_who, op="spawn", title="任务四", goal="目标四")
        assert r2["ok"] is True and r3["ok"] is True
        assert r4["ok"] is False and ("上限" in r4["error"] or "3" in r4["error"])

        # 6. on_turn_settled 严格凭 active_message_id 推进终态，非当前消息 ID 绝不能覆盖
        async with pool.acquire() as c:
            await chat_tasks.on_turn_settled(
                c,
                sealer,
                thread_id=task_tid,
                message_id=active_mid + 99999,
                final_status="done",
                parts=[{"type": "text", "text": "旧消息"}],
            )
            assert await c.fetchval("SELECT task_status FROM chat_threads WHERE id=$1", task_tid) == "running"

            await chat_tasks.on_turn_settled(
                c,
                sealer,
                thread_id=task_tid,
                message_id=active_mid,
                final_status="done",
                parts=[{"type": "text", "text": "已完成排查"}],
            )
            done_row = await c.fetchrow(
                "SELECT task_status, task_finished_at FROM chat_threads WHERE id=$1",
                task_tid,
            )
            assert done_row["task_status"] == "done"
            assert done_row["task_finished_at"] is not None

            # 7. TaskCard 水合进主对话父回复（刷新不丢卡）
            parent_msg = {"id": seed["asst_msg_id"], "role": "assistant", "parts": [{"type": "text", "text": "已经分出并行任务了"}]}
            await chat_tasks.attach_task_cards(c, sealer, [parent_msg])
            cards = [p for p in parent_msg["parts"] if p.get("type") == "task_card"]
            assert len(cards) == 3
            first_card = next(cd for cd in cards if cd["task_thread_id"] == task_tid)
            assert first_card["status"] == "done"
            # 模型候选计入 candidates_count / total_artifacts_count，正式 deliverables_count 仅计已核验交付物（R5 P1-09）
            assert first_card["total_artifacts_count"] == 1
            assert first_card["candidates_count"] == 1
            assert first_card["deliverables_count"] == 0
            assert "Nginx" in first_card["summary"]

        # 8. HTTP 接口测试（owner 正常读取 + 主列表隔离 + 诚实 Stop + 非本人 key 一律 403）
        async with pool.acquire() as c:
            ext_key = await create_key(c, "ext-read-test", ["read"])
        h_owner: dict[str, str] = {}
        h_viewer = {"Authorization": f"Bearer {ext_key}"}

        # viewer 访问任务清单和任务线程一律 403
        assert (await ac.get("/api/chat/tasks", headers=h_viewer)).status_code == 403
        assert (await ac.post(f"/api/chat/tasks/{task_tid}/stop", headers=h_viewer)).status_code == 403
        assert (await ac.post(f"/api/chat/tasks/{task_tid}/steer", headers=h_viewer, json={"text": "改一下"})).status_code == 403
        assert (await ac.get(f"/api/chat/threads/{task_tid}", headers=h_viewer)).status_code == 403

        # owner GET /api/chat/tasks 返回分组计数
        rt = await ac.get("/api/chat/tasks", headers=h_owner)
        assert rt.status_code == 200, rt.text
        body = rt.json()
        assert body["counts"]["done"] == 1
        assert body["counts"]["running"] == 2
        assert body["counts"]["total_active"] == 2

        # 普通侧栏列表 & 搜索绝不混入 task 线程
        r_list = await ac.get("/api/chat/threads", headers=h_owner)
        assert r_list.status_code == 200
        listed_ids = {t["id"] for t in r_list.json().get("threads", [])}
        assert task_tid not in listed_ids
        assert r2["task_thread_id"] not in listed_ids
        r_search = await ac.get("/api/chat/threads", params={"q": "部署日志"}, headers=h_owner)
        assert r_search.status_code == 200
        assert all(t["id"] != task_tid for t in r_search.json().get("threads", []))

        # owner 可直接读取任务次对话详情
        r_detail = await ac.get(f"/api/chat/threads/{task_tid}", headers=h_owner)
        assert r_detail.status_code == 200, r_detail.text
        t_info = r_detail.json()["thread"]
        assert t_info["thread_kind"] == "task"
        assert t_info["task_specialist"] == "engineering"
        assert t_info["task_status"] == "done"

        # 诚实 Stop：已结束任务返回 200 stopped=False；运行中任务 cancel_ends=True 返回 200；cancel_ends=False 返回 202
        await until(lambda: len(brain.starts) == 3)
        r_stop_done = await ac.post(f"/api/chat/tasks/{task_tid}/stop", headers=h_owner)
        assert r_stop_done.status_code == 200
        assert r_stop_done.json()["stopped"] is False

        brain.cancel_ends = True
        # 红队 P1-4：携带过期 message_id 的停止请求被 409 拒绝
        r_stop_stale = await ac.post(
            f"/api/chat/tasks/{r2['task_thread_id']}/stop",
            headers=h_owner,
            json={"message_id": 999999},
        )
        assert r_stop_stale.status_code == 409
        assert r_stop_stale.json()["error"] == "generation_changed"

        r_stop_2 = await ac.post(f"/api/chat/tasks/{r2['task_thread_id']}/stop", headers=h_owner)
        assert r_stop_2.status_code == 200, r_stop_2.text
        assert r_stop_2.json().get("ok") is True

        # 红队 P1-2：任务次对话禁止覆盖重答
        r_regen = await ac.post(
            f"/api/chat/messages/{active_mid}/regenerate",
            headers=h_owner,
            json={"model": "claude-sonnet-5-5"},
        )
        assert r_regen.status_code == 400

        # 红队 P0-5：开放内联审批卡必须结算为 waiting_user（绝不虚标 done）；新代清空旧摘要，失败不沿用旧成功摘要
        async with pool.acquire() as c:
            gen2_mid = await c.fetchval(
                "INSERT INTO chat_messages(thread_id, role, speaker, parts, status) VALUES ($1, 'assistant', 'nijika', '', 'streaming') RETURNING id",
                task_tid,
            )
            await c.execute("SELECT id FROM chat_threads WHERE id=$1 FOR UPDATE", task_tid)
            gen2 = await chat_tasks.on_turn_started(c, task_tid, int(gen2_mid))
            assert gen2 == 2
            assert await c.fetchval("SELECT task_summary FROM chat_threads WHERE id=$1", task_tid) == ""
            await chat_tasks.on_turn_settled(
                c, sealer, thread_id=task_tid, message_id=int(gen2_mid), final_status="done",
                parts=[{"type": "approval", "id": "ap-1", "item_id": 1, "state": "open"}],
            )
            assert await c.fetchval("SELECT task_status FROM chat_threads WHERE id=$1", task_tid) == "waiting_user"

            gen3_mid = await c.fetchval(
                "INSERT INTO chat_messages(thread_id, role, speaker, parts, status) VALUES ($1, 'assistant', 'nijika', '', 'streaming') RETURNING id",
                task_tid,
            )
            await chat_tasks.on_turn_started(c, task_tid, int(gen3_mid))
            await chat_tasks.on_turn_settled(
                c, sealer, thread_id=task_tid, message_id=int(gen3_mid), final_status="failed",
                error_text="上游网关超时", parts=[],
            )
            r_fail = await c.fetchrow("SELECT task_status, task_summary FROM chat_threads WHERE id=$1", task_tid)
            assert r_fail["task_status"] == "failed"
            assert "超时" in sealer.open(r_fail["task_summary"])
            assert "Nginx" not in sealer.open(r_fail["task_summary"])

            # 红队 P1-1：reconcile_stale_tasks 自动回收脱离观察已停掉但任务仍 running 的残留（新开 gen4 遵守同代终态不可逆契约）
            gen4_mid = await c.fetchval(
                "INSERT INTO chat_messages(thread_id, role, speaker, parts, status) VALUES ($1, 'assistant', 'nijika', '', 'streaming') RETURNING id",
                task_tid,
            )
            await chat_tasks.on_turn_started(c, task_tid, int(gen4_mid))
            await c.execute("UPDATE chat_messages SET status='stopped' WHERE id=$1", int(gen4_mid))
            fixed_cnt = await chat_tasks.reconcile_stale_tasks(c, sealer)
            assert fixed_cnt >= 1
            assert await c.fetchval("SELECT task_status FROM chat_threads WHERE id=$1", task_tid) == "stopped"

            # 红队 P0-3：enqueue_steer_followup 绝不为 task_thread 创建脱离消息树的自动续排
            fu = await bridge_lease.enqueue_steer_followup(
                c, sealer, parent_task_id=task_inbox_id, parent_run_id=task_run_id,
                parent_ctx={"task_thread": True, "chat_thread_id": task_tid}, raw_steer_text="补一句",
            )
            assert fu is None

        brain.cancel_ends = False
        r_stop_3 = await ac.post(f"/api/chat/tasks/{r3['task_thread_id']}/stop", headers=h_owner)
        assert r_stop_3.status_code == 202, r_stop_3.text
        assert r_stop_3.json().get("status") == "stopping"
        assert r_stop_3.json().get("stopped") is False

        # 清理挂起轮次避免退出等待
        for rdata in list(brain.runs.values()):
            rdata["status"] = "cancelled"
        await asyncio.sleep(0.05)


@pytest.mark.asyncio(loop_scope="session")
async def test_mcp_task_op_rejects_unauthorized_or_non_main_callers(pool, clean, settings, monkeypatch):
    """P0-6：严禁 viewer / work / agent_chat / relayed_consent / 非主对话 / 缺失元数据调用 spawn。"""
    sealer = Sealer(settings.seal_key.get_secret_value())
    gw = Gateway()
    owner_who = Principal(
        kind="owner", key_id=None, name="owner",
        scopes=frozenset({"owner", "nijika", "sealed", "read", "write"}), via="session",
    )
    viewer_who = Principal(kind="viewer", key_id=None, name="viewer", scopes=frozenset({"read"}), via="viewer")

    async with running(settings, monkeypatch, gw, owner=False, model_chat="claude-sonnet-5-5"):
        brain = use_fake_brain(monkeypatch)
        brain.live_runs = {}
        async def _zero_usage(_c):
            return {}
        brain.usage = _zero_usage

        # 1. viewer 直接拒绝
        r_viewer = await chat_tasks.hakoniwa_task_op(server.state, viewer_who, op="spawn", title="越权", goal="测试")
        assert r_viewer["ok"] is False

        # 2. 缺失 task_id / run_id
        monkeypatch.setattr(nijika_bridge, "current_mcp_turn_meta", lambda: {})
        r_missing = await chat_tasks.hakoniwa_task_op(server.state, owner_who, op="spawn", title="越权", goal="测试")
        assert r_missing["ok"] is False

        # 3. work scope 拒绝
        s_work = await _seed_running_turn(pool, sealer, context_override={"scope": "work"})
        monkeypatch.setattr(nijika_bridge, "current_mcp_turn_meta", lambda: {"task_id": s_work["task_id"], "run_id": s_work["run_id"]})
        r_work = await chat_tasks.hakoniwa_task_op(server.state, owner_who, op="spawn", title="work越权", goal="测试")
        assert r_work["ok"] is False

        # 4. relayed_consent / agent_chat 拒绝
        s_relay = await _seed_running_turn(pool, sealer, context_override={"relayed_consent_id": 77, "relayed_consent_verified": True})
        monkeypatch.setattr(nijika_bridge, "current_mcp_turn_meta", lambda: {"task_id": s_relay["task_id"], "run_id": s_relay["run_id"]})
        r_relay = await chat_tasks.hakoniwa_task_op(server.state, owner_who, op="spawn", title="转发越权", goal="测试")
        assert r_relay["ok"] is False

        s_agent = await _seed_running_turn(pool, sealer, context_override={"agent_chat": True, "trusted_input": False})
        monkeypatch.setattr(nijika_bridge, "current_mcp_turn_meta", lambda: {"task_id": s_agent["task_id"], "run_id": s_agent["run_id"]})
        r_agent = await chat_tasks.hakoniwa_task_op(server.state, owner_who, op="spawn", title="代理越权", goal="测试")
        assert r_agent["ok"] is False

        # 5. 非主对话普通线程拒绝 spawn
        async with pool.acquire() as c:
            plain_tid = await c.fetchval("INSERT INTO chat_threads(title) VALUES ($1) RETURNING id", sealer.seal("普通闲聊"))
        s_plain = await _seed_running_turn(pool, sealer, thread_id=plain_tid, context_override={"main_thread": False})
        monkeypatch.setattr(nijika_bridge, "current_mcp_turn_meta", lambda: {"task_id": s_plain["task_id"], "run_id": s_plain["run_id"]})
        r_plain = await chat_tasks.hakoniwa_task_op(server.state, owner_who, op="spawn", title="普通对话越权", goal="测试")
        assert r_plain["ok"] is False
        assert len(brain.starts) == 0


@pytest.mark.asyncio(loop_scope="session")
async def test_real_hk_view_cookie_cannot_leak_tasks_or_butler_runs(pool, clean, settings, monkeypatch):
    """红队 P0-1 / P0-2：真实 hk_view 旁观 cookie 绝不能经主对话 TaskCard、任务详情或旧版 /api/butler* 读到任务内容。"""
    sealer = Sealer(settings.seal_key.get_secret_value())
    gw = Gateway()
    owner_who = Principal(
        kind="owner", key_id=None, name="owner",
        scopes=frozenset({"owner", "nijika", "sealed", "read", "write"}), via="session",
    )

    async with running(settings, monkeypatch, gw, owner=False, model_chat="claude-sonnet-5-5") as ac:
        brain = use_fake_brain(monkeypatch)
        brain.live_runs = {}
        async def _zero_usage(_c):
            return {}
        brain.usage = _zero_usage
        seed = await _seed_running_turn(pool, sealer)
        monkeypatch.setattr(
            nijika_bridge,
            "current_mcp_turn_meta",
            lambda: {"task_id": seed["task_id"], "run_id": seed["run_id"], "lane": "chat"},
        )
        res = await chat_tasks.hakoniwa_task_op(
            server.state, owner_who, op="spawn",
            title="绝密财务核账任务", goal="统计私密账户明细", specialist="finance",
        )
        assert res["ok"] is True, res
        task_tid = int(res["task_thread_id"])
        await until(lambda: len(brain.starts) == 1)
        task_run_id = int(brain.starts[0]["run"])

        # 让主对话消息变为 done，以便测试历史接口与 /events 回放
        async with pool.acquire() as c:
            await c.execute("UPDATE chat_messages SET status='done' WHERE id=$1", seed["asst_msg_id"])
            await c.execute("UPDATE butler_runs SET origin_thread_id=$2 WHERE id=$1", task_run_id, task_tid)
            view_tok = await viewer.create(c, "redteam-viewer")

        vh = {"Cookie": f"hk_view={view_tok}"}

        # 1. 任务清单与任务详情拒绝
        assert (await ac.get("/api/chat/tasks", headers=vh)).status_code == 403
        assert (await ac.get(f"/api/chat/threads/{task_tid}", headers=vh)).status_code == 404

        # 2. 主对话历史可读，但绝不能包含任何 task_card 或任务标题
        r_main = await ac.get(f"/api/chat/threads/{seed['thread_id']}", headers=vh)
        assert r_main.status_code == 200, r_main.text
        assert "绝密财务核账任务" not in r_main.text
        for m in r_main.json().get("messages", []):
            assert all(p.get("type") != "task_card" for p in m.get("parts") or [])

        # 3. 主对话单条消息 /events 回放绝不泄露 task_card
        r_ev = await ac.get(f"/api/chat/messages/{seed['asst_msg_id']}/events", headers=vh)
        assert r_ev.status_code == 200
        assert "绝密财务核账任务" not in r_ev.text
        assert '"task_card"' not in r_ev.text

        # 4. 旧版 /api/butler、/api/butler/ops、/api/butler/runs/{id} 绝不泄露任务 run
        assert (await ac.get(f"/api/butler/runs/{task_run_id}", headers=vh)).status_code == 404
        r_butler = await ac.get("/api/butler", headers=vh)
        assert r_butler.status_code == 200, r_butler.text
        assert all(int(r["id"]) != task_run_id for r in r_butler.json().get("runs", []))
        assert "绝密财务核账任务" not in r_butler.text
        r_ops = await ac.get("/api/butler/ops", headers=vh)
        assert r_ops.status_code == 200, r_ops.text
        assert all(int(r["id"]) != task_run_id for r in r_ops.json().get("runs", []))

        for rdata in list(brain.runs.values()):
            rdata["status"] = "cancelled"
        await asyncio.sleep(0.05)
