"""台面上的「做完了」不是批准提案，也不是原对话收到了成果。"""

from datetime import datetime
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pytest

from hakoniwa import bg_control_tool, confirm_cards, living_desk, nijika_bridge, nijika_mcp, space_bootstrap
from hakoniwa.seal import Sealer
from test_bg_control import HER
from test_context_builder import _daemon
from test_dispatch_recall import _turn


@pytest.mark.asyncio(loop_scope="session")
@pytest.mark.parametrize("hide_first", [False, True])
async def test_desk_action_is_not_a_decision_or_delivery(pool, clean, settings, monkeypatch, hide_first):
    now = datetime.now(ZoneInfo("Asia/Tokyo"))
    sealer = Sealer(settings.seal_key.get_secret_value())
    brain = SimpleNamespace(now_fn=lambda: now, today_fn=lambda: now.date(), sealer=sealer)
    st = SimpleNamespace(pool=pool, brain=brain, sealer=sealer, settings=settings)
    monkeypatch.setattr(space_bootstrap, "state", st)
    monkeypatch.setattr(living_desk.streams, "publish_space_event", lambda *_: None)
    monkeypatch.setattr(living_desk, "_renewal_cache", {"day": None, "at": 0.0, "items": []})
    async with pool.acquire() as conn:
        tid = await conn.fetchval("INSERT INTO chat_threads DEFAULT VALUES RETURNING id")
        _, rid = await _turn(conn, sealer, tid, "想听听两种草图方案")
        ids = [await confirm_cards.create(
            conn, sealer, run_id=rid, key=f"ask:{label}", mode="suggested", kind="叩问",
            title=label, why="等本人核对", did="已比对两版，待本人选择" if label == "乙选图" else "",
            action={"type": "inquire", "options": ["先保留"]}, status="open",
        ) for label in ("甲校对", "乙选图")]

        async def point(item_id, title):
            await living_desk.upsert_dossier(
                conn, sealer, slug="review", title=title, due_date=now.date(),
                action_payload={"kind": "butler_item", "item_id": item_id},
                evidence_refs=[{"kind": "butler_item", "id": str(item_id)}],
            )
            view = await living_desk.get_desk_snapshot(conn, sealer, today_d=now.date())
            lead = view["manifest"]["lead_compass"]
            assert lead and lead["id"] == "dossier:review" and lead["title"] == title
            return dict(card_id=lead["id"], today_d=now.date(), expected=(view["version"], view["updated_at"]),
                        expected_mark_token=lead["mark_token"])

        old = await point(ids[0], "校对草图")
        if hide_first:
            await living_desk.mark_card(conn, sealer, verdict="hide", **old)
        current = await point(ids[1], "挑选封面")
        if not hide_first:
            with pytest.raises(ValueError):
                await living_desk.mark_card(conn, sealer, verdict="done", **old)
        assert "主位卡「挑选封面」" in await nijika_bridge._build_pulse_header(conn, brain)
        await living_desk.mark_card(conn, sealer, verdict="done", **current)
        pack = await nijika_mcp.nijika_desk_op(st, HER, op="pack")
        expected = [("挑选封面", "做完了")] + ([("校对草图", "收起了")] if hide_first else [])
        assert [(m["title"], m["he"]) for m in pack["he_marked"]] == expected
        assert {(w["id"], w["did"]) for w in pack["waiting"]} == {(ids[0], ""), (ids[1], "已比对两版，待本人选择")}
        assert "did 只说明已做的部分" in pack["note"] and "不是批准或交付凭据" in pack["note"]
        assert await conn.fetchval("SELECT count(*) FROM butler_items WHERE status='open' AND decided_at IS NULL") == 2

        prompt = "上次那件事后来呢？"
        mid, run = await _turn(conn, sealer, tid, prompt)
        await conn.execute("UPDATE butler_runs SET status='running' WHERE id=$1", run)
        front = await nijika_bridge.enqueue_chat(
            conn, sealer, prompt=prompt, run_id=run, context={"chat_thread_id": tid, "origin_message_id": mid},
        )
        task = (await nijika_bridge.poll_and_claim(pool, sealer, host="wsl-nijika", wait_sec=0, lane="chat", env=brain))["task"]
        assert task["task_id"] == front
        text = _daemon().format_turn_prompt(kind="user_chat", job="ask", prompt=prompt, context=task["context"])
        assert "待拍板 2 项" in text and current["expected_mark_token"] not in text
        monkeypatch.setattr(nijika_bridge, "current_mcp_turn_meta", lambda: {"run_id": run, "task_id": front, "lane": "chat"})
        # 有当面提问和卡片标记，但没有真正的派工、回执或原件。
        answer = await bg_control_tool.control_op(st, HER, op="status", task_id=0)
        assert answer["match"] == "not_found" and not answer.get("artifacts")
        assert await conn.fetchval("SELECT count(*) FROM nijika_inbox") == 1
