"""v2.1 Step 1 回归验证：并发记忆写回竞态保护 + 隐私边界守恒 + 纯系统运维噪音物理分流。"""

from __future__ import annotations

import asyncio
import json
from datetime import date, datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from hakoniwa import event_coalescer, growth, nijika_bridge, nijika_inner, nijika_mcp, note_sync
from hakoniwa.nenrin import NenrinError
from hakoniwa.seal import Sealer

from test_butler import FakeLLM, make_brain


class _StaggeredNenrin:
    """可控交错回执的假年轮客户端：复现会话 A 旧回执晚于会话 B 或重建到达的竞态。"""

    def __init__(self) -> None:
        self.calls: list[dict] = []
        self.a_started = asyncio.Event()
        self.release_a = asyncio.Event()
        self._conflict_err: str | None = None

    async def write_fact(self, **kwargs):
        self.calls.append(dict(kwargs))
        if self._conflict_err:
            raise NenrinError(self._conflict_err)
        text = str(kwargs.get("text") or "")
        if "正文A" in text:
            self.a_started.set()
            await self.release_a.wait()
            return {"fact": {"id": 1001, "version": 1}}
        return {"fact": {"id": 1002, "version": 2}}


def _fake_state(pool, sealer: Sealer, nenrin) -> SimpleNamespace:
    env = SimpleNamespace(today=date(2026, 12, 16), nenrin=nenrin)
    brain = SimpleNamespace(env=lambda: env)
    return SimpleNamespace(pool=pool, sealer=sealer, brain=brain)


@pytest.mark.asyncio(loop_scope="session")
async def test_concurrent_note_write_ignores_stale_nenrin_receipt(pool, clean, settings):
    """复现并根除 GPT-6.3 Astra 抓出的竞态：A 迟到回执绝不能把已更新为 B 的笔记关联回事实 A。"""
    sealer = Sealer(settings.seal_key.get_secret_value())
    nenrin = _StaggeredNenrin()
    st = _fake_state(pool, sealer, nenrin)

    task_a = asyncio.create_task(nijika_mcp._mcp_note_write(st, "pref:reply_style", "正文A", share=True))
    await asyncio.wait_for(nenrin.a_started.wait(), timeout=3.0)

    res_b = await nijika_mcp._mcp_note_write(st, "pref:reply_style", "正文B", share=True)
    assert res_b["ok"] is True
    assert res_b["nenrin"]["fact"] == 1002

    nenrin.release_a.set()
    res_a = await asyncio.wait_for(task_a, timeout=3.0)
    assert res_a["ok"] is True
    assert res_a["nenrin"].get("stale_receipt_ignored") is True

    async with pool.acquire() as conn:
        row = await conn.fetchrow("SELECT body, revision, nenrin_fact, nenrin_version FROM butler_notes WHERE key='pref:reply_style'")
    assert sealer.open(row["body"]) == "正文B"
    assert int(row["revision"]) == 2
    assert int(row["nenrin_fact"]) == 1002
    assert int(row["nenrin_version"]) == 2


@pytest.mark.asyncio(loop_scope="session")
async def test_note_delete_and_recreate_same_revision_blocks_stale_receipt_by_write_token(pool, clean, settings):
    """删除后同名重建（revision 同为 1 但 write_token 不同），旧回执绝不得命中新行。"""
    sealer = Sealer(settings.seal_key.get_secret_value())
    nenrin = _StaggeredNenrin()
    st = _fake_state(pool, sealer, nenrin)

    task_a = asyncio.create_task(nijika_mcp._mcp_note_write(st, "pref:recreate_race", "正文A", share=True))
    await asyncio.wait_for(nenrin.a_started.wait(), timeout=3.0)

    async with pool.acquire() as conn:
        old_row = await conn.fetchrow("SELECT revision, write_token FROM butler_notes WHERE key='pref:recreate_race'")
    assert int(old_row["revision"]) == 1
    old_token = str(old_row["write_token"])

    # 在旧回执返回前删除并重建同名笔记：新行 revision 同样是 1，但 write_token 是全新的 UUID
    del_res = await nijika_mcp._mcp_note_write(st, "pref:recreate_race", "", share=False)
    assert del_res["ok"] is True and del_res["deleted"] is True

    recreate_res = await nijika_mcp._mcp_note_write(st, "pref:recreate_race", "重建后的全新正文", share=False)
    assert recreate_res["ok"] is True and recreate_res["revision"] == 1

    async with pool.acquire() as conn:
        new_row_before = await conn.fetchrow("SELECT revision, write_token FROM butler_notes WHERE key='pref:recreate_race'")
    assert int(new_row_before["revision"]) == 1
    assert str(new_row_before["write_token"]) != old_token

    nenrin.release_a.set()
    res_a = await asyncio.wait_for(task_a, timeout=3.0)
    assert res_a["ok"] is True
    assert res_a["nenrin"].get("stale_receipt_ignored") is True

    async with pool.acquire() as conn:
        final_row = await conn.fetchrow(
            "SELECT body, revision, write_token, nenrin_fact, nenrin_version FROM butler_notes WHERE key='pref:recreate_race'"
        )
    assert sealer.open(final_row["body"]) == "重建后的全新正文"
    assert int(final_row["revision"]) == 1
    assert str(final_row["write_token"]) == str(new_row_before["write_token"])
    assert final_row["nenrin_fact"] is None
    assert final_row["nenrin_version"] is None

    # 非删除场景缺少 expected_revision 或 expected_write_token 时必须报错，不存在无条件更新路径
    with pytest.raises(ValueError):
        await note_sync.share_note_to_nenrin(st, "pref:recreate_race", "不应更新", None, expected_revision=1)
    with pytest.raises(ValueError):
        await note_sync.share_note_to_nenrin(st, "pref:recreate_race", "不应更新", None, expected_write_token=old_token)


@pytest.mark.asyncio(loop_scope="session")
async def test_note_concurrent_first_write_refuses_to_overwrite_by_user_note(pool, clean, settings):
    """首次写入 SELECT FOR UPDATE 未命中期间，若用户并发创建同名 by_user=true 笔记，UPSERT 必须拒绝覆盖且不发年轮请求。"""
    sealer = Sealer(settings.seal_key.get_secret_value())
    nenrin = _StaggeredNenrin()

    class _RaceConnProxy:
        def __init__(self, inner_conn, outer_pool):
            self._inner = inner_conn
            self._outer_pool = outer_pool
            self._injected = False

        async def fetchrow(self, query, *args, **kwargs):
            res = await self._inner.fetchrow(query, *args, **kwargs)
            if not self._injected and "FOR UPDATE" in query and res is None:
                self._injected = True
                # 模拟并发事务在 SELECT FOR UPDATE 未命中后、UPSERT 执行前提交了用户本人笔记
                async with self._outer_pool.acquire() as owner_conn:
                    await owner_conn.execute(
                        "INSERT INTO butler_notes(key, body, by_user) VALUES ($1, $2, true)",
                        "pref:owner_race",
                        sealer.seal("用户亲手写的偏好"),
                    )
            return res

        def __getattr__(self, name):
            return getattr(self._inner, name)

    class _RacePoolProxy:
        def __init__(self, inner_pool):
            self._inner_pool = inner_pool

        def acquire(self):
            outer_pool = self._inner_pool

            class _AcquireCM:
                def __init__(self):
                    self._cm = outer_pool.acquire()

                async def __aenter__(self):
                    conn = await self._cm.__aenter__()
                    return _RaceConnProxy(conn, outer_pool)

                async def __aexit__(self, exc_type, exc, tb):
                    return await self._cm.__aexit__(exc_type, exc, tb)

            return _AcquireCM()

    st = _fake_state(_RacePoolProxy(pool), sealer, nenrin)
    res = await nijika_mcp._mcp_note_write(st, "pref:owner_race", "管家并发企图覆盖的正文", share=True)
    assert res == {"ok": False, "error": "这条笔记是用户亲自写或改过的，以用户的为准，不能改也不能删"}
    assert nenrin.calls == []

    async with pool.acquire() as conn:
        row = await conn.fetchrow("SELECT body, by_user, revision, nenrin_fact FROM butler_notes WHERE key='pref:owner_race'")
    assert row is not None
    assert row["by_user"] is True
    assert sealer.open(row["body"]) == "用户亲手写的偏好"
    assert int(row["revision"]) == 1
    assert row["nenrin_fact"] is None


@pytest.mark.asyncio(loop_scope="session")
async def test_note_share_privacy_boundary_matches_original_policy(pool, clean, settings):
    """核验 SHARE_PROJECT 与 SHARE_PREFIXES 保持原隐私边界（person:/place:/rule: 严禁共享），且与 nijika_mcp 单一出处一致。"""
    assert note_sync.SHARE_PROJECT == "用户画像与偏好"
    assert note_sync.SHARE_PREFIXES == ("pref:", "habit:", "style:")
    assert nijika_mcp._SHARE_PROJECT == note_sync.SHARE_PROJECT
    assert nijika_mcp._SHARE_PREFIXES == note_sync.SHARE_PREFIXES
    assert nijika_mcp._BLOCKED_NOTE_PREFIXES == note_sync.BLOCKED_NOTE_PREFIXES

    sealer = Sealer(settings.seal_key.get_secret_value())
    nenrin = _StaggeredNenrin()
    st = _fake_state(pool, sealer, nenrin)

    for forbidden_key in ("person:alice", "place:home", "rule:internal"):
        denied = await nijika_mcp._mcp_note_write(st, forbidden_key, "隐私备忘不应外推", share=True)
        assert denied["ok"] is False
        assert "pref:、habit:、style:" in denied["error"]
    assert nenrin.calls == []

    ok_habit = await nijika_mcp._mcp_note_write(st, "habit:sleep", "尽量一点前睡", share=True)
    ok_style = await nijika_mcp._mcp_note_write(st, "style:reply", "先给结论再展开", share=True)
    assert ok_habit["ok"] is True and ok_style["ok"] is True
    assert len(nenrin.calls) == 2
    assert all(c["project"] == "用户画像与偏好" for c in nenrin.calls)


@pytest.mark.asyncio(loop_scope="session")
async def test_note_nenrin_version_conflict_does_not_create_duplicate_fact(pool, clean, settings):
    """年轮返回版本冲突时，严禁无条件降级为不带 supersedes 的裸新建。"""
    sealer = Sealer(settings.seal_key.get_secret_value())
    nenrin = _StaggeredNenrin()
    st = _fake_state(pool, sealer, nenrin)

    async with pool.acquire() as conn:
        await conn.execute(
            "INSERT INTO butler_notes(key, body, revision, nenrin_fact, nenrin_version) VALUES ($1, $2, 1, 500, 3)",
            "pref:tone",
            sealer.seal("旧正文"),
        )

    nenrin._conflict_err = "409 expected_version mismatch"
    res = await nijika_mcp._mcp_note_write(st, "pref:tone", "新正文", share=True)
    assert res["ok"] is True
    assert res["nenrin"]["ok"] is False
    assert res["nenrin"].get("conflict") is True
    assert len(nenrin.calls) == 1
    assert nenrin.calls[0].get("supersedes") == 500


@pytest.mark.asyncio(loop_scope="session")
async def test_nijika_inner_concurrent_feel_and_view_preserve_single_active(pool, clean, settings):
    """多连接并发写 feel 和同主题 view 时，事务锁与部分唯一索引共同确保无报错且仅留 1 条 active。"""
    sealer = Sealer(settings.seal_key.get_secret_value())

    async def write_feel(i: int):
        async with pool.acquire() as conn:
            return await nijika_inner.write(conn, sealer, "feel", f"心情更新 #{i}")

    async def write_view(i: int):
        async with pool.acquire() as conn:
            return await nijika_inner.write(conn, sealer, "view", f"对排版的新看法 #{i}", about="极繁排版")

    feel_results = await asyncio.gather(*(write_feel(i) for i in range(6)))
    view_results = await asyncio.gather(*(write_view(i) for i in range(6)))
    assert all(r["ok"] for r in feel_results)
    assert all(r["ok"] for r in view_results)

    async with pool.acquire() as conn:
        active_feels = await conn.fetchval("SELECT count(*) FROM nijika_inner WHERE kind='feel' AND active")
        active_views = await conn.fetchval("SELECT count(*) FROM nijika_inner WHERE kind='view' AND about='极繁排版' AND active")
    assert active_feels == 1
    assert active_views == 1


@pytest.mark.asyncio(loop_scope="session")
async def test_event_coalescer_splits_ops_silent_from_life_events(pool, clean, settings):
    """纯系统运维事件与生活事件必须拆批，纯运维强制 tell=False / persist_history=False；受保护委托/待拍板绝不被误判。"""
    sealer = Sealer(settings.seal_key.get_secret_value())
    past = datetime.now(timezone.utc) - timedelta(hours=1)
    async with pool.acquire() as conn:
        await conn.execute("DELETE FROM shield_events")
        await conn.execute("DELETE FROM nijika_inbox")
        # 队列批处理：混合插入纯运维 + 生活事件 + 带委托/待拍板标识的运维源事件
        await conn.execute(
            """INSERT INTO shield_events
               (source, kind, dedupe_key, tier, disposition, title_sealed, summary_sealed, payload_sealed, occurred_at, window_until)
               VALUES
               ('watch', 'down', 'ops:watch:1', 'normal', 'queued', $1, $2, '{}', $7, $7),
               ('calendar', 'reminder', 'life:cal:1', 'normal', 'queued', $3, $4, '{}', $7, $7),
               ('watch', 'down', 'ops:watch:owner:1', 'normal', 'queued', $5, $6, $8, $7, $7)""",
            sealer.seal("节点心跳抖动"),
            sealer.seal("10 秒超时"),
            sealer.seal("下午三点牙医预约"),
            sealer.seal("提前 15 分钟出发"),
            sealer.seal("自定义盯梢告警"),
            sealer.seal("连续失败 3 次"),
            past,
            sealer.seal(json.dumps({"owner_commission": True}, ensure_ascii=False)),
        )
        res = await event_coalescer.flush_coalesced_queue(conn, sealer, force=True)
        assert res["flushed_count"] == 3
        tasks = await conn.fetch("SELECT priority, persist_history, payload FROM nijika_inbox ORDER BY id")
        assert len(tasks) == 2
        by_signal = {t["payload"]["context"]["signal_kind"]: t for t in tasks}
        assert set(by_signal.keys()) == {"ops_silent", "coalesced_batch"}
        assert by_signal["ops_silent"]["payload"]["context"]["tell"] is False
        assert by_signal["ops_silent"]["persist_history"] is False
        assert len(by_signal["ops_silent"]["payload"]["context"]["items"]) == 1
        assert by_signal["coalesced_batch"]["payload"]["context"]["tell"] is True
        assert by_signal["coalesced_batch"]["persist_history"] is True
        assert by_signal["coalesced_batch"]["payload"]["context"].get("user_origin") is True
        assert len(by_signal["coalesced_batch"]["payload"]["context"]["items"]) == 2


@pytest.mark.asyncio(loop_scope="session")
async def test_ops_split_end_to_end_entry_to_complete_task(pool, clean, settings):
    """端到端回归（event_coalescer → nijika_bridge.complete_task → chat_messages）：
    1) 纯 ops 源事件（urgent 与队列批处理）不进 chat_messages；
    2) 同类 watch 源带 user_origin=True 或 needs_decision/待用户 标识时，照常完整送达 chat_messages。
    """
    brain, _ = await make_brain(pool, settings, FakeLLM(["ok"]))
    sealer = brain.sealer

    async with pool.acquire() as conn:
        await conn.execute("DELETE FROM shield_events")
        await conn.execute("DELETE FROM nijika_inbox")
        await conn.execute("DELETE FROM chat_messages")
        await conn.execute("DELETE FROM her_reach_log")
        await nijika_bridge.ensure_state_row(conn)
        await conn.execute("UPDATE nijika_bridge_state SET host='wsl-nijika', last_seen_at=now() WHERE id=1")

    async def assistant_messages() -> list[str]:
        async with pool.acquire() as conn:
            rows = await conn.fetch("SELECT parts FROM chat_messages WHERE role='assistant' ORDER BY id")
        out: list[str] = []
        for r in rows:
            parts = json.loads(sealer.open(r["parts"]))
            out.append(" ".join(str(p.get("text") or "") for p in parts if isinstance(p, dict) and p.get("type") == "text"))
        return out

    async def claim_and_complete(reply: str) -> dict:
        polled = await nijika_bridge.poll_and_claim(pool, sealer, host="wsl-nijika", wait_sec=0, lane="bg")
        task = polled["task"]
        assert task is not None
        await nijika_bridge.complete_task(
            pool,
            sealer,
            brain,
            {"task_id": task["task_id"], "status": "done", "reply": reply},
        )
        return task

    # 1) 纯 ops 紧急事件：入口即标记 ops_urgent + tell=False，完成后不进 chat_messages
    async with pool.acquire() as conn:
        await event_coalescer.ingest_event(
            conn,
            sealer,
            source="watch",
            kind="down",
            title="节点心跳抖动",
            summary="10 秒超时",
            urgency="urgent",
            dedupe_key="e2e:ops:urgent:1",
            allow_override=True,
        )
    t_ops_u = await claim_and_complete("后台已记下节点抖动，不打扰。")
    assert t_ops_u["context"]["signal_kind"] == "ops_urgent"
    assert t_ops_u["context"]["tell"] is False
    assert await assistant_messages() == []

    # 2) 纯 ops 普通队列事件：flush 后为 ops_silent + tell=False，完成后同样不进 chat_messages
    async with pool.acquire() as conn:
        await event_coalescer.ingest_event(
            conn,
            sealer,
            source="ops",
            kind="unit-failed",
            title="定时巡检单次重试",
            summary="已自动恢复",
            urgency="normal",
            dedupe_key="e2e:ops:batch:1",
            allow_override=True,
        )
        await event_coalescer.flush_coalesced_queue(conn, sealer, force=True)
    t_ops_b = await claim_and_complete("定时巡检已恢复，留档即可。")
    assert t_ops_b["context"]["signal_kind"] == "ops_silent"
    assert t_ops_b["context"]["tell"] is False
    assert await assistant_messages() == []

    # 3) 同类 watch/down 源但带 user_origin=True（经队列 flush）：绝不判纯 ops，完整送达 chat_messages
    async with pool.acquire() as conn:
        await event_coalescer.ingest_event(
            conn,
            sealer,
            source="watch",
            kind="down",
            title="你盯的接口报 502",
            summary="连续三次超时",
            urgency="normal",
            payload={"user_origin": True},
            dedupe_key="e2e:watch:user_origin:1",
            allow_override=True,
        )
        await event_coalescer.flush_coalesced_queue(conn, sealer, force=True)
    t_user = await claim_and_complete("你刚才让我盯的接口刚报了 502，我先把日志保存好了。")
    assert t_user["context"]["signal_kind"] == "coalesced_batch"
    assert t_user["context"]["tell"] is True
    assert t_user["context"].get("user_origin") is True
    msgs = await assistant_messages()
    assert len(msgs) == 1 and "你刚才让我盯的接口刚报了 502" in msgs[0]

    # 4) 同类 watch/down 源但带 needs_decision=True + 「待用户」（经 urgent 路径）：绝不提前 tell=False，完整送达 chat_messages
    async with pool.acquire() as conn:
        await event_coalescer.ingest_event(
            conn,
            sealer,
            source="watch",
            kind="down",
            title="待用户：是否切换备用线路",
            summary="主节点故障且需要你拍板切流",
            urgency="urgent",
            payload={"needs_decision": True},
            dedupe_key="e2e:watch:decision:1",
            allow_override=True,
        )
    t_dec = await claim_and_complete("主节点故障了，要切到备用线路吗？等你拍板。")
    assert t_dec["context"]["signal_kind"] == "urgent_event"
    assert t_dec["context"]["tell"] is True
    assert t_dec["context"].get("needs_decision") is True
    msgs = await assistant_messages()
    assert len(msgs) == 2 and "要切到备用线路吗" in msgs[1]
