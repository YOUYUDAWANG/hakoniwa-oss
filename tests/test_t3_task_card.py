"""聊天旁的工坊任务卡：第几轮只认设备给的执行标识；续派不冒充已跑；旧一轮的回执不盖新一轮；
普通查办跑完就收、要本人验收的留到明确收尾。数据库是真的，设备那一侧用投影表的行代替。"""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone

import pytest

from hakoniwa import t3_chat_bridge, workshop_state

ENV = "env-card-0001"
NOW = datetime.now(timezone.utc)
REVIEW = {"version": 1, "mode": "risk_tiered", "tier": "", "rounds": []}


def _run(tid: str, n: int) -> str:
    return f"run:thread:{tid}:ordinal:{n}"


class _St:
    sealer = None

    def __init__(self, pool):
        self.pool = pool


async def _device(conn, tid, *, status, run_n, updated=None, settled=False, dispatch=False, message=""):
    """设备快照落进投影表的样子（只写这条测试用到的列）。"""
    updated = updated or datetime.now(timezone.utc)
    await conn.execute(
        """INSERT INTO t3_threads(environment_id, thread_id, environment_label, project, project_title, title_sealed, status,
                                  settled, is_dispatch, latest_message_sealed, updated_at, last_run_completed_at, latest_run_id, active_run_id)
           VALUES ($1,$2,'测试机','箱庭','箱庭',$3,$4,$5,$6,$7,$8,$9,$10,$11)
           ON CONFLICT (environment_id, thread_id) DO UPDATE SET status=EXCLUDED.status, settled=EXCLUDED.settled,
               latest_message_sealed=EXCLUDED.latest_message_sealed, updated_at=EXCLUDED.updated_at,
               last_run_completed_at=EXCLUDED.last_run_completed_at, latest_run_id=EXCLUDED.latest_run_id, active_run_id=EXCLUDED.active_run_id""",
        ENV, tid, "任务 " + tid, status, settled, dispatch, message, updated,
        updated if status == "completed" else None, _run(tid, run_n), _run(tid, run_n) if status == "running" else "")


async def _watch(st, conn, tid, **kw):
    await workshop_state.register_nijika_watch(st, env_id=ENV, env_label="测试机", thread_id=tid, project="箱庭", title="任务 " + tid,
                                              tell_thread=7, conn=conn, **kw)


async def _card(conn, tid, chat=7):
    cards = await t3_chat_bridge.collect_watched_t3_tasks(conn, None, chat, datetime.now(timezone.utc))
    return next((c for c in cards if c["t3_thread_id"] == tid), None)


async def _patch_watch(conn, tid, **fields):
    async with conn.transaction():
        ws = await workshop_state._load_nijika_watches(conn)  # noqa: SLF001
        ws[f"{ENV}:{tid}"].update(fields)
        await workshop_state._save_nijika_watches(conn, ws)  # noqa: SLF001


@pytest.mark.asyncio(loop_scope="session")
async def test_card_run_number_comes_from_device_and_follow_up_is_not_faked(pool, clean):
    st = _St(pool)
    async with pool.acquire() as c:
        # 第 3 轮跑完，走风险分级审查的开发单：待验收，轮次是设备的
        await _device(c, "dev", status="completed", run_n=3, message="第三轮做完了")
        await _watch(st, c, "dev", review_policy=REVIEW)
        await _patch_watch(c, "dev", last_summary="第三轮做完了", last_run_id=_run("dev", 3))
        card = await _card(c, "dev")
        assert card["status_text"] == "第 3 轮已完工 · 待验收" and card["run_no"] == 3 and "round" not in card

        # 续派一句：设备快照还停在第 3 轮，如实显示「已发出」，不是已完工，也不是已在跑；前端按在办轮询
        await _watch(st, c, "dev", sent="started")
        card = await _card(c, "dev")
        assert card["status_text"] == "已发出，等设备确认" and card["phase"] == "queued"

        # 设备开了第 4 轮：显示第 4 轮在推进，第 3 轮的回执不盖上来
        await _device(c, "dev", status="running", run_n=4)
        card = await _card(c, "dev")
        assert card["status_text"] == "第 4 轮 · 正在推进" and "第三轮" not in card["detail"]

        # 第 4 轮跑完但回执还没落账：说明取设备最新一条，不是第 3 轮的旧回执
        await _device(c, "dev", status="completed", run_n=4, message="第四轮做完了")
        card = await _card(c, "dev")
        assert card["status_text"] == "第 4 轮已完工 · 待验收" and "第四轮" in card["detail"] and "第三轮" not in card["detail"]

        # 给虹夏看的总览同一个口径：设备已是新一轮，上一轮回执不当说明
        await _device(c, "dev", status="running", run_n=5)
        digest = await workshop_state.build_context_digest(st)
        item = next(m for m in digest["watched_matters"] if m["thread_id"] == "dev")
        assert item["run_no"] == 5 and item["last_summary"] == "" and "round" not in item
        await _device(c, "dev", status="completed", run_n=4, message="第四轮做完了")

        # 发出去很久设备也没开新一轮：不再替它撑着，回到设备真实状态
        await _watch(st, c, "dev", sent="started")
        await _patch_watch(c, "dev", sent_at=(datetime.now(timezone.utc) - timedelta(minutes=5)).isoformat())
        assert (await _card(c, "dev"))["status_text"] == "第 4 轮已完工 · 待验收"


@pytest.mark.asyncio(loop_scope="session")
async def test_card_shows_queued_and_steered_sends_truthfully(pool, clean):
    st = _St(pool)
    async with pool.acquire() as c:
        await _device(c, "busy", status="running", run_n=2)
        await _watch(st, c, "busy", sent="queued")
        assert (await _card(c, "busy"))["status_text"] == "已排队，等第 2 轮跑完"
        await _watch(st, c, "busy", sent="steered")
        card = await _card(c, "busy")
        assert card["status_text"] == "已插话，第 2 轮仍在推进" and card["phase"] == "running"
        # 设备换了新一轮，就是普通的在推进
        await _device(c, "busy", status="running", run_n=3)
        assert (await _card(c, "busy"))["status_text"] == "第 3 轮 · 正在推进"


@pytest.mark.asyncio(loop_scope="session")
async def test_ordinary_lookup_ends_quietly_but_review_item_stays_until_settled(pool, clean):
    st = _St(pool)
    old = datetime.now(timezone.utc) - timedelta(hours=30)
    async with pool.acquire() as c:
        # 普通查办（没走审查）跑完：结果她已经在对话里交了，任务卡里不留待验收
        await _device(c, "look", status="completed", run_n=1, message="查完了")
        await _watch(st, c, "look")
        assert await _card(c, "look") is None
        # 本人要验收的开发单：30 小时、账本记录 5 天前也还在，直到明确收尾
        await _device(c, "ship", status="completed", run_n=2, updated=old, message="待发版")
        await _watch(st, c, "ship", review_policy=REVIEW)
        await _patch_watch(c, "ship", updated_at=(datetime.now(timezone.utc) - timedelta(days=5)).isoformat())
        assert (await _card(c, "ship"))["status_text"] == "第 2 轮已完工 · 待验收"
        await _device(c, "ship", status="completed", run_n=2, updated=old, settled=True)
        assert await _card(c, "ship") is None
        # 别的单不受影响
        await _device(c, "other", status="running", run_n=1)
        await _watch(st, c, "other")
        assert (await _card(c, "other"))["status_text"] == "第 1 轮 · 正在推进"
