"""SOTA 第 3 波（2026-11-26）：断点感知 + LinUCB 主动时机门控、双向隐含承诺静默捕获、微摩擦信号测试。

验证：
1. 3A 断点检测 + LinUCB：深度专注时普通合并批次自动顺延、不抢断；任务切换断点或满 90 分钟兜底时立即放行；紧急事件与静默年轮对账不受阻；点「懂我 / 别发这种」在线更新赌博机权重且幂等；
2. 3B 隐含承诺捕获（用户方案 A）：从环境录音（本人答应 + 具名对方答应）与待办来信静默生成 suggested 约定卡与半步草稿，零即时弹窗/外发；仅在到期前 1 天（T-1）仍未拍板时轻提一次；
3. 3C 微摩擦信号：前端上报 page_bounce / card_ignored 与对话 60 秒内打断/纠正重述（chat_reformulate）自动归入改进池，【验收】探针绝不污染。
"""

from __future__ import annotations

import json
import re
from datetime import date, datetime, timedelta, timezone

import pytest

from hakoniwa import commitment_miner, confirm_cards, event_coalescer, growth, interrupt_bandit, plain_chat, server
from test_plain_chat import Gateway, chat_clean, new_thread, running  # noqa: F401


@pytest.mark.asyncio(loop_scope="session")
async def test_linucb_bandit_defers_deep_focus_releases_on_breakpoint_and_learns_online(
    pool, chat_clean, settings, monkeypatch,
):
    async with running(settings, monkeypatch, Gateway()) as ac:
        sealer = server.state.sealer
        # 选白天非晚间休闲时段（东京 15:00 = UTC 06:00），测试深度专注顺延与断点放行
        ts = datetime(2026, 11, 26, 6, 0, tzinfo=timezone.utc)
        async with pool.acquire() as c:
            await c.execute("DELETE FROM settings WHERE key = $1", interrupt_bandit.SETTINGS_KEY)
            await c.execute("DELETE FROM shield_events")
            await c.execute("DELETE FROM adhd_sessions")
            await c.execute(
                "INSERT INTO space_presence(id, posture, updated_at) VALUES (1, 'workshop', $1) "
                "ON CONFLICT (id) DO UPDATE SET posture = 'workshop', updated_at = EXCLUDED.updated_at",
                ts - timedelta(minutes=25),
            )
            await c.execute(
                "INSERT INTO adhd_sessions(kind, title_sealed, status, started_at) VALUES ('body_doubling', $1, 'active', $2)",
                sealer.seal("写论文实验"), ts - timedelta(minutes=30),
            )

            # 1) 排入一条已满 15 分钟窗口的普通事件 + 一条静默年轮对账
            await c.execute("DELETE FROM butler_items")
            await confirm_cards.create(
                c, sealer, run_id=None, key="test:open-card", mode="suggested", kind="待办",
                title="核对快递地址", why="测试对账", action={"type": "none"}, status="open",
            )
            await event_coalescer.enqueue_nenrin_reconcile(
                c, sealer, fact_id=9901, project="箱庭", category="decision", text="地址已确认", now=ts - timedelta(minutes=5),
            )
            ing = await event_coalescer.ingest_event(
                c, sealer, source="calendar", kind="reminder", title="整理书架",
                summary="周末备忘", urgency="normal", now=ts - timedelta(minutes=20),
            )
            ev_id = ing["shield_event_id"]

            # 深度专注中：静默年轮对账照常放行，但会打扰他的普通批次被 LinUCB 顺延
            res_focus = await event_coalescer.flush_coalesced_queue(c, sealer, now=ts)
            assert res_focus.get("deferred_by_bandit") is True
            disp, new_win = await c.fetchrow("SELECT disposition, window_until FROM shield_events WHERE id = $1", ev_id)
            assert disp == "queued"
            assert new_win > ts

            # 2) 超过 90 分钟最长等待兜底：绝不饿死
            await c.execute(
                "UPDATE shield_events SET occurred_at = $2, window_until = $3 WHERE id = $1",
                ev_id, ts - timedelta(minutes=95), ts - timedelta(minutes=1),
            )
            gate_starve = await interrupt_bandit.should_deliver_now(
                c, sealer, oldest_queued_at=ts - timedelta(minutes=95), now=ts,
            )
            assert gate_starve["deliver"] is True and gate_starve["forced_max_wait"] is True

            # 3) 任务切换断点出现（专注块结束 + 刚切页面）：正常等待也当场放行
            await c.execute("UPDATE adhd_sessions SET status = 'completed', ended_at = $1", ts - timedelta(minutes=2))
            await c.execute("UPDATE space_presence SET posture = 'desk', updated_at = $1 WHERE id = 1", ts - timedelta(seconds=30))
            await c.execute(
                "UPDATE shield_events SET occurred_at = $2, window_until = $3 WHERE id = $1",
                ev_id, ts - timedelta(minutes=20), ts - timedelta(seconds=5),
            )
            res_bp = await event_coalescer.flush_coalesced_queue(c, sealer, now=ts)
            assert res_bp.get("deferred_by_bandit") is False
            assert ev_id in res_bp["event_ids"]

            # 4) 在线回报闭环：主动触达后用户点「懂我」，LinUCB 更新一次且重复点击幂等
            tid = await c.fetchval("INSERT INTO chat_threads DEFAULT VALUES RETURNING id")
            mid = await c.fetchval(
                "INSERT INTO chat_messages(thread_id, role, speaker, parts, status) VALUES ($1, 'assistant', 'nijika', $2, 'done') RETURNING id",
                tid, sealer.seal(json.dumps([{"type": "text", "text": "刚才那件快递顺手帮你盯了一眼～"}], ensure_ascii=False)),
            )
            await growth.log_reach(c, sealer, message_id=mid, held="", tell_class="event", sources=["calendar/reminder"], text="盯了一眼")

        r_mark = await ac.put(f"/api/chat/messages/{mid}/mark", json={"verdict": "got"})
        assert r_mark.status_code == 200
        r_mark_dup = await ac.put(f"/api/chat/messages/{mid}/mark", json={"verdict": "got"})
        assert r_mark_dup.status_code == 200

        r_growth = await ac.get("/api/growth")
        assert r_growth.status_code == 200
        async with pool.acquire() as c:
            bandit_info = await interrupt_bandit.summary(c)
        assert bandit_info["updates"] == 1
        assert bandit_info["pending"] == 0
        assert "task_breakpoint" in bandit_info["weights"]


@pytest.mark.asyncio(loop_scope="session")
async def test_identical_work_receipt_and_outreach_train_only_explicit_reactions(pool, chat_clean, settings, monkeypatch):
    from test_plain_chat import read, say, started, use_fake_brain

    async with running(settings, monkeypatch, Gateway()) as ac:
        fake = use_fake_brain(monkeypatch)
        sealer = server.state.sealer
        now = datetime.now(timezone.utc)
        text = "合成蓝色文件核对好了。"
        parts = sealer.seal(json.dumps([{"type": "text", "text": text}], ensure_ascii=False))
        rows = {}
        async with pool.acquire() as c:
            await c.execute("DELETE FROM settings WHERE key = $1", interrupt_bandit.SETTINGS_KEY)
            for kind, at in [("event", now - timedelta(hours=3)), ("reply_back", now - timedelta(minutes=2)), ("unknown", now - timedelta(minutes=1))]:
                tid = await c.fetchval("INSERT INTO chat_threads DEFAULT VALUES RETURNING id")
                mid = await c.fetchval(
                    "INSERT INTO chat_messages(thread_id, role, speaker, parts, status, created_at) VALUES ($1, 'assistant', 'nijika', $2, 'done', $3) RETURNING id",
                    tid, parts, at,
                )
                if kind != "unknown":
                    await growth.log_reach(c, sealer, message_id=mid, held="", tell_class=kind, sources=[], text=text)
                rows[kind] = tid, mid

        for i, kind in enumerate(("reply_back", "event"), 1):
            tid, mid = rows[kind]
            task = say(ac, tid, "现在换个话题聊合成电影。", parent=mid)
            fake.finish((await started(fake, i))["run"], answer="好，聊电影。")
            await read(task)
        async with pool.acquire() as c:
            untouched = await interrupt_bandit.summary(c)
            x, info = await interrupt_bandit.extract_context(c, sealer, now=now + timedelta(seconds=5))
        assert untouched["updates"] == 0, "另起话题不是认同受托回报或搭话"
        assert untouched["pending"] == 1 and info["accept_rate"] == 0.5
        assert 0.49 <= x[5] <= 0.51, "最近的工作回报与未知来源不缩短陪伴间隔"

        # 对工作结果点「懂我」依然是可见的反馈，但不改主动搭话偏好；来源未知也不猜。
        for kind in ("reply_back", "unknown", "event"):
            res = await ac.put(f"/api/chat/messages/{rows[kind][1]}/mark", json={"verdict": "got"})
            assert res.status_code == 200
            async with pool.acquire() as c:
                assert await c.fetchval("SELECT verdict FROM chat_message_marks WHERE message_id=$1", rows[kind][1]) == "got"
                got = await interrupt_bandit.summary(c)
            assert got["updates"] == (1 if kind == "event" else 0)
        async with pool.acquire() as c:
            assert (await interrupt_bandit.summary(c))["pending"] == 0
        assert growth.classify({"owner_scheduled": True}, job="routine")[0] == "reply_back"


def test_proactive_silence_expires_without_learning():
    state = interrupt_bandit._fresh_state()
    now = datetime.now(timezone.utc)
    state["pending"]["msg:1"] = {"x": [1.0] * interrupt_bandit.DIM, "at": (now - timedelta(days=1)).isoformat()}
    assert interrupt_bandit._settle_stale_pending(state, now)
    assert state == interrupt_bandit._fresh_state()


@pytest.mark.asyncio(loop_scope="session")
async def test_implicit_commitment_mining_stages_silently_and_nudges_only_on_t_minus_1(
    pool, chat_clean, settings, monkeypatch,
):
    import httpx

    llm_calls: list[dict] = []

    def semantic_handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/models"):
            return httpx.Response(200, json={"data": [{"id": "fast-1"}]})
        if request.url.path.endswith("/slots"):
            return httpx.Response(200, json={"data": []})
        body = json.loads(request.content)
        llm_calls.append(body)
        user_prompt = " ".join(m.get("content", "") for m in body.get("messages", []) if m.get("role") == "user")
        assert "【验收】" not in user_prompt
        assert "test-w3-mail1" in user_prompt and "test-w3-rec1" in user_prompt
        payload = {
            "items": [
                {
                    "source_ref": "rec:test-w3-rec1",
                    "direction": "我答应的",
                    "title": "明天晚前给小林发实验数据",
                    "what": "整理好实验数据发给小林",
                    "due": "2026-11-27",
                    "why": "录音里本人明确答应明晚前发实验数据。",
                    "draft_label": "中文跟进留言",
                    "draft": "小林，昨天说的实验数据我已经整理核对好了，发你查收一下。",
                },
                {
                    "source_ref": "rec:test-w3-rec1",
                    "direction": "对方答应的",
                    "title": "等小林后天下午发修改稿",
                    "what": "小林答应 11-28 下午把修改稿发过来",
                    "due": "2026-11-28",
                    "why": "录音里小林答应后天下午给修改稿。",
                    "draft_label": "到期温和询问草稿",
                    "draft": "小林你好，顺便问一句修改稿大概进展怎么样啦？不急，有需要补充的数据随时喊我。",
                },
                {
                    "source_ref": "mail:test-w3-mail1",
                    "direction": "我答应的",
                    "title": "煤炉发货（11-28前）：エレグ SP",
                    "what": "买家モ已付款 ¥9,000，需在 11 月 28 日前完成メルカリ发货",
                    "due": "2026-11-28",
                    "why": "メルカリ発送依頼来信，截止 2026-11-28。",
                    "draft_label": "メルカリ取引メッセージ草稿",
                    "draft": "ご購入ありがとうございます！丁寧に折れ・濡れ対策をして明日中に発送いたします。発送完了後に改めてご連絡いたします。",
                },
            ]
        }
        return httpx.Response(
            200,
            json={
                "choices": [{"message": {"role": "assistant", "content": json.dumps(payload, ensure_ascii=False)}, "finish_reason": "stop"}],
                "usage": {"prompt_tokens": 120, "completion_tokens": 90},
            },
        )

    gw = Gateway()
    gw.handler = semantic_handler  # type: ignore[method-assign]
    async with running(settings, monkeypatch, gw, enabled=True):
        sealer = server.state.sealer
        today_d = date(2026, 11, 26)
        now_dt = datetime(2026, 11, 26, 9, 0, tzinfo=timezone.utc)
        async with pool.acquire() as c:
            await c.execute("DELETE FROM settings WHERE key = $1", commitment_miner.STATE_KEY)
            await c.execute("DELETE FROM butler_items WHERE key LIKE 'commit:%'")
            await c.execute("DELETE FROM shield_events WHERE source = 'commitment'")
            await c.execute("DELETE FROM day_recordings WHERE client_id LIKE 'test-w3-%'")
            await c.execute("DELETE FROM mail_info WHERE message_id LIKE 'test-w3-%'")
            await c.execute("INSERT INTO mail_accounts(email, refresh_token, scope, connected_by) VALUES ('me@example.com', $1, 'read', 'owner') ON CONFLICT (email) DO NOTHING", sealer.seal("tok"))

            # 环境录音：本人承诺明天交 + 具名同学承诺后天给 + 【验收】探针（必须忽略）
            transcript = "\n".join([
                "我：我明天晚上前把实验数据整理发给你",
                "小林：行，那我后天下午给你把修改稿发过来",
                "我：【验收】我明天前把测试文件发给你",
            ])
            await c.execute(
                """INSERT INTO day_recordings(client_id, device, started_at, ended_at, on_date, lang, transcript, created_by)
                   VALUES ('test-w3-rec1', 'fanear', $1, $2, $3, 'zh', $4, 'fanear')""",
                now_dt - timedelta(hours=2), now_dt - timedelta(hours=1, minutes=50), today_d, sealer.seal(transcript),
            )

            # 待办来信：后天截止的学校确认信（尚未到 T-1）
            # 收信时间取数据库的"现在"：来信候选按 now() - 7 天筛，写死成 2026-11-26 的话这个测试过了那个日期就一直红。
            # 截止日仍然按测试里的 today_d 算（后天），断言依赖的是这个相对关系。
            await c.execute(
                """INSERT INTO mail_messages(id, account, received_at, sender_domain, sender, subject, body, status)
                   VALUES ('test-w3-mail1', 'me@example.com', now(), 'example.com', $1, $2, '', 'done')
                   ON CONFLICT (id) DO NOTHING""",
                sealer.seal("及川研究室 <lab@example.com>"),
                sealer.seal("下周发表会出席时间确认"),
            )
            await c.execute(
                """INSERT INTO mail_info(message_id, account, received_at, sender, sender_domain, kind, summary, action, due, needs_action, important)
                   VALUES ('test-w3-mail1', 'me@example.com', now(), $1, 'example.com', 'school', $2, $3, $4, true, true)""",
                sealer.seal("及川研究室 <lab@example.com>"),
                sealer.seal("下周发表会出席时间确认"),
                sealer.seal("请于11月28日前回复确认发表顺序"),
                today_d + timedelta(days=2),
            )

        # 第 1 轮扫描：静默生成 3 张 suggested 约定卡（带半步草稿），且因只有 1 条是明天（11-27）到期，只对那 1 条发 T-1 轻提醒
        res1 = await commitment_miner.mine_tick(pool, sealer, today_d, now_dt)
        assert res1["recording_staged"] == 2
        assert res1["mail_staged"] == 1
        assert res1["due_tomorrow_nudged"] == 1

        # 第 2 轮重复扫描：游标完全幂等，不再重复调大模型、不重复建卡、不重复发 T-1 提醒
        res2 = await commitment_miner.mine_tick(pool, sealer, today_d, now_dt)
        assert res2 == {"recording_staged": 0, "mail_staged": 0, "due_tomorrow_nudged": 0}
        assert len(llm_calls) == 1

        async with pool.acquire() as c:
            rows = await c.fetch(
                "SELECT key, mode, status, due, action, did, detail FROM butler_items WHERE key LIKE 'commit:%' ORDER BY id"
            )
            assert len(rows) == 3
            details = [sealer.open(r["detail"]) for r in rows]
            assert any("ご購入ありがとうございます" in d and "取引メッセージ" in d for d in details)
            for r in rows:
                assert r["mode"] == "suggested" and r["status"] == "open"
                act = json.loads(sealer.open(r["action"]))
                assert act["type"] == "add" and act["collection"] == "promises"
                assert "草稿" in sealer.open(r["did"])
                assert "半步草稿" in sealer.open(r["detail"])

        # 时间推进到次日（2026-11-27）：后天（11-28）那两条未动过的约定进入 T-1 窗口，触发轻提一嘴
        res_next_day = await commitment_miner.mine_tick(
            pool, sealer, today_d + timedelta(days=1), now_dt + timedelta(days=1),
        )
        assert res_next_day["due_tomorrow_nudged"] == 2


@pytest.mark.asyncio(loop_scope="session")
async def test_micro_friction_telemetry_and_chat_reformulation_detection(
    pool, chat_clean, settings, monkeypatch,
):
    monkeypatch.setattr(plain_chat, "NIJIKA_POLL", 0.01)
    async with running(settings, monkeypatch, Gateway()) as ac:
        sealer = server.state.sealer
        async with pool.acquire() as c:
            await c.execute("DELETE FROM space_friction_signals")

        # 1) 前端微摩擦上报（秒退 + 台面卡连晒未点），重复上报累加 hits
        r1 = await ac.post("/api/growth/friction", json={
            "kind": "page_bounce", "module": "economy", "key": "bounce:economy",
            "summary": "连续 2 次切入「经济」不到 3 秒离开",
        })
        assert r1.status_code == 200 and r1.json()["signal"]["hits"] == 1
        r2 = await ac.post("/api/growth/friction", json={
            "kind": "page_bounce", "module": "economy", "key": "bounce:economy",
            "summary": "连续 3 次切入「经济」不到 3 秒离开",
        })
        assert r2.status_code == 200 and r2.json()["signal"]["hits"] == 2

        r3 = await ac.post("/api/growth/friction", json={
            "kind": "card_ignored", "module": "desk", "key": "ignored:item:42",
            "summary": "台面卡片已连续 3 天展示未点击",
        })
        assert r3.status_code == 200 and r3.json()["ok"] is True

        # 2) 对话 60 秒内纠正重述 → 自动记入 chat_reformulate；【验收】探针不污染
        tid = await new_thread(ac)
        async with pool.acquire() as c:
            u1 = await c.fetchval(
                "INSERT INTO chat_messages(thread_id, role, speaker, parts, status, finished_at) VALUES ($1, 'user', 'user', $2, 'done', now()) RETURNING id",
                tid, sealer.seal(json.dumps([{"type": "text", "text": "帮我看下周三安排"}])),
            )
            a1 = await c.fetchval(
                "INSERT INTO chat_messages(thread_id, parent_id, role, speaker, parts, status, finished_at) VALUES ($1, $2, 'assistant', 'nijika', $3, 'done', now()) RETURNING id",
                tid, u1, sealer.seal(json.dumps([{"type": "text", "text": "今天周三没有日程哦"}])),
            )

        # 先发一条带【验收】前缀的纠正语：不得入库摩擦信号
        probe_resp = await ac.post(
            f"/api/chat/threads/{tid}/messages",
            json={"parent_id": a1, "text": "【验收】不对，不是这个意思，我说的是下周三"},
        )
        assert probe_resp.status_code == 200

        # 再发真实用户的紧跟纠正语：自动入库 chat_reformulate
        real_resp = await ac.post(
            f"/api/chat/threads/{tid}/messages",
            json={"parent_id": a1, "text": "不对，不是这个意思，我说的是下周三！"},
        )
        assert real_resp.status_code == 200

        g = (await ac.get("/api/growth")).json()
        open_sigs = {s["kind"]: s for s in g["friction_open"]}
        assert open_sigs["page_bounce"]["kind_label"] == "打开页面秒退"
        assert open_sigs["card_ignored"]["kind_label"] == "台面卡连晒多日未点"
        assert open_sigs["chat_reformulate"]["kind_label"] == "对话紧接着追问纠正"
        assert "【验收】" not in open_sigs["chat_reformulate"]["summary"]

        # 3) 迁移 169 收口旧版 page_bounce 噪音，保留其他类型 open 信号；新版 bounce:v2:* 仍可正常上报
        from pathlib import Path
        mig_sql = (Path(__file__).resolve().parent.parent / "hakoniwa" / "migrations" / "169_dismiss_noisy_page_bounce.sql").read_text(encoding="utf-8")
        async with pool.acquire() as c:
            await c.execute(mig_sql)
        g_after = (await ac.get("/api/growth")).json()
        kinds_after = {s["kind"] for s in g_after["friction_open"]}
        assert "page_bounce" not in kinds_after
        assert "card_ignored" in kinds_after and "chat_reformulate" in kinds_after

        r_v2 = await ac.post("/api/growth/friction", json={
            "kind": "page_bounce", "module": "economy", "key": "bounce:v2:economy",
            "summary": "用户今日连续 3 次切入「经济」不到 3 秒未做任何操作即离开，入口信息可能未一眼命中预期。",
        })
        assert r_v2.status_code == 200 and r_v2.json()["signal"]["status"] == "open"


@pytest.mark.asyncio(loop_scope="session")
async def test_commitment_miner_honors_mute_cites_exact_lines_links_person_and_skips_forced_draft(
    pool, chat_clean, settings, monkeypatch,
):
    import httpx
    from hakoniwa import domains

    llm_prompts: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/models"):
            return httpx.Response(200, json={"data": [{"id": "fast-1"}]})
        if request.url.path.endswith("/slots"):
            return httpx.Response(200, json={"data": []})
        body = json.loads(request.content)
        user_prompt = " ".join(m.get("content", "") for m in body.get("messages", []) if m.get("role") == "user")
        llm_prompts.append(user_prompt)
        payload = {
            "items": [
                {
                    "source_ref": "rec:test-w3-rec-lines",
                    "direction": "我答应的",
                    "person": "及川老师",
                    "title": "出席 12 月 9 日研究室例会",
                    "what": "12 月 9 日按平时时间参加及川老师的研究室例会",
                    "due": "2026-12-09",
                    "why": "录音里与及川老师当场确认了下次例会日期。",
                    "evidence_lines": [5, 6],
                    "draft_label": "",
                    "draft": "",
                }
            ]
        }
        return httpx.Response(
            200,
            json={
                "choices": [{"message": {"role": "assistant", "content": json.dumps(payload, ensure_ascii=False)}, "finish_reason": "stop"}],
                "usage": {"prompt_tokens": 110, "completion_tokens": 80},
            },
        )

    gw = Gateway()
    gw.handler = handler  # type: ignore[method-assign]
    async with running(settings, monkeypatch, gw, enabled=True):
        sealer = server.state.sealer
        today_d = date(2026, 11, 27)
        now_dt = datetime(2026, 11, 27, 9, 0, tzinfo=timezone.utc)
        async with pool.acquire() as c:
            await c.execute("DELETE FROM settings WHERE key = $1", commitment_miner.STATE_KEY)
            await c.execute("DELETE FROM butler_items WHERE key LIKE 'commit:%'")
            await c.execute("DELETE FROM shield_events WHERE source = 'commitment'")
            await c.execute("DELETE FROM day_recordings WHERE client_id = 'test-w3-rec-lines'")
            await c.execute("DELETE FROM promises WHERE created_by = 'test-commit-miner'")
            await c.execute("DELETE FROM people WHERE name = '及川测试老师'")

            person_row = await domains.create(
                c, domains.COLLECTIONS["people"],
                {"name": "及川测试老师", "aka": "及川老师", "relation": "老师"},
                sealer, actor="test-commit-miner", source="test",
            )
            pid = int(person_row["id"])
            await domains.create(
                c, domains.COLLECTIONS["promises"],
                {"person_id": pid, "direction": "我答应的", "what": "已记下的旧承诺：周三提交实验表"},
                sealer, actor="test-commit-miner", source="test",
            )
            # 模拟一条刚被用户点「这类事别再问我」静音的待办卡（复现 #665）
            mute_id = await confirm_cards.create(
                c, sealer, run_id=None, key="commit:rec:muted-sample", mode="suggested", kind="待办",
                title="旧的被静音待办卡", why="测试静音", action={"type": "none"}, status="open",
            )
            await c.execute(
                "UPDATE butler_items SET status='rejected', decided_at=now(), decided_by='owner', reject_reason=$2 WHERE id=$1",
                mute_id, confirm_cards.MUTE_REASON,
            )

            # 录音前 4 行为无关英文讨论，真正约定在第 5–6 行（复现 #660/#663 依据错位）
            transcript = "\n".join([
                "张琪悦：Yeah this part makes the largest drop in the ablation study.",
                "张琪悦：We can put the limitation into future work of the thesis.",
                "张琪悦：Let us check the chart font size before submission.",
                "张琪悦：Also remember to normalize the baseline scores.",
                "及川老师：下次例会定在 12 月 9 日，还是平时同一个时间。",
                "我：好的，12 月 9 日我按时参加。",
            ])
            await c.execute(
                """INSERT INTO day_recordings(client_id, device, started_at, ended_at, on_date, lang, transcript, created_by)
                   VALUES ('test-w3-rec-lines', 'fanear', $1, $2, $3, 'zh', $4, 'fanear')""",
                now_dt - timedelta(hours=3), now_dt - timedelta(hours=2, minutes=50), date(2026, 11, 25), sealer.seal(transcript),
            )

        # 1) 静音生效时：零模型调用、零建卡、不消耗录音游标
        res_muted = await commitment_miner.mine_tick(pool, sealer, today_d, now_dt)
        assert res_muted == {"recording_staged": 0, "mail_staged": 0, "due_tomorrow_nudged": 0}
        assert len(llm_prompts) == 0

        # 2) 解除静音（普通拒绝不再静音）：恢复运行，并把已有约定与近期已拒事项带入提示词防重复
        async with pool.acquire() as c:
            await c.execute("UPDATE butler_items SET reject_reason = '' WHERE id = $1", mute_id)

        res_live = await commitment_miner.mine_tick(pool, sealer, today_d, now_dt)
        assert res_live["recording_staged"] == 1
        assert len(llm_prompts) == 1
        assert "[L5]" in llm_prompts[0] and "[L6]" in llm_prompts[0]
        assert "已记下的旧承诺：周三提交实验表" in llm_prompts[0]
        assert "[用户已拒] 旧的被静音待办卡" in llm_prompts[0]

        async with pool.acquire() as c:
            row = await c.fetchrow(
                "SELECT id, title, action, did, detail, evidence FROM butler_items WHERE key LIKE 'commit:rec:%' AND id <> $1 ORDER BY id DESC LIMIT 1",
                mute_id,
            )
            assert row is not None
            act = json.loads(sealer.open(row["action"]))
            assert act["type"] == "add" and act["collection"] == "promises"
            assert act["data"]["person_id"] == pid
            # 无需外发邮件时不再强行伪造「半步草稿」
            assert sealer.open(row["did"]) == ""
            assert sealer.open(row["detail"]) == ""
            # 依据精确引用第 5–6 行原话，绝不是块头无关英文前 4 行
            ev = json.loads(sealer.open(row["evidence"]))
            assert len(ev) == 1
            assert "12 月 9 日" in ev[0]["text"]
            assert "ablation study" not in ev[0]["text"]

            # 清理测试构造数据
            await c.execute("DELETE FROM butler_items WHERE key LIKE 'commit:%'")
            await c.execute("DELETE FROM day_recordings WHERE client_id = 'test-w3-rec-lines'")
            await c.execute("DELETE FROM promises WHERE created_by = 'test-commit-miner'")
            await c.execute("DELETE FROM people WHERE id = $1", pid)


# ---------- Wave 7：日期不按今天裁剪、过期约定留档不催办、长录音分段读完、未拍板不写成承诺 ----------

_W7_TODAY = date(2026, 12, 5)
_W7_NOW = datetime(2026, 12, 5, 9, 0, tzinfo=timezone.utc)


def test_commitment_due_date_is_kept_whatever_it_is_relative_to_today():
    """到期日是事实的一部分。以前早于今天两天、晚于今天九十天的日期会被清成空。"""
    assert commitment_miner._parse_iso_date("2026-12-02") == date(2026, 12, 2)   # 三天前
    assert commitment_miner._parse_iso_date("2026-05-19") == date(2026, 5, 19)   # 两百天前
    assert commitment_miner._parse_iso_date("2027-04-04") == date(2027, 4, 4)   # 四个月后
    # 仍然只认合法日期
    for bad in ("null", "", "下周三", None, "2026-13-40"):
        assert commitment_miner._parse_iso_date(bad) is None


async def _w7_reset(conn, cid: str) -> None:
    await conn.execute("DELETE FROM settings WHERE key = $1", commitment_miner.STATE_KEY)
    await conn.execute("DELETE FROM butler_items WHERE key LIKE 'commit:%'")
    await conn.execute("DELETE FROM shield_events WHERE source = 'commitment'")
    await conn.execute("DELETE FROM day_recordings WHERE client_id = $1", cid)


async def _w7_put_recording(conn, sealer, cid: str, transcript: str) -> None:
    await conn.execute(
        """INSERT INTO day_recordings(client_id, device, started_at, ended_at, on_date, lang, transcript, created_by)
           VALUES ($1, 'fanear', $2, $3, $4, 'zh', $5, 'fanear')""",
        cid, _W7_NOW - timedelta(hours=2), _W7_NOW - timedelta(hours=1), _W7_TODAY, sealer.seal(transcript),
    )


async def _w7_watermark(conn, cid: str) -> list[int]:
    return sorted(int(s.split(":", 1)[1]) for s in (await commitment_miner._load_state(conn))["seen_rec"] if s.startswith(f"{cid}:"))


_W7_SUBJECTS = {2: "实验数据", 90: "会议纪要", 150: "修订稿"}   # 约定所在行 → 要交的东西（各不相同的词）


def _w7_transcript(promise_lines: list[int], total: int = 200) -> str:
    """一条长录音：大部分是闲聊，指定行各有一句本人说定的约定。"""
    rows = []
    for i in range(1, total + 1):
        if i in promise_lines:
            rows.append(f"我：我答应明天前把{_W7_SUBJECTS[i]}发给你，请查收一下。")
        else:
            rows.append(f"旁白：这是第{i}句无关的日常闲聊内容，用来把真正的约定隔开。")
    return "\n".join(rows)


def _w7_items_from_prompt(cands) -> list[dict]:
    """替身模型：从提示里认出「我答应明天前把 X 发给你」，引用那一行的行号。"""
    items = []
    for c in cands:
        for line in c["prompt_block"].splitlines():
            m = re.search(r"^\[L(\d+)\] 我（本人）：我答应明天前把(.+?)发给你", line)
            if m:
                subject = m.group(2)
                items.append({
                    "source_ref": c["ref"], "direction": "我答应的", "title": f"{subject}的材料",
                    "what": f"明天前把{subject}发过去", "due": "2026-12-06",
                    "evidence_lines": [int(m.group(1))], "draft_label": "", "draft": "",
                })
    return items


def _w7_fake_llm(monkeypatch, handler):
    """把模型抽取换成一个固定行为的替身，不碰真实网关。"""
    async def fake_extract(conn, sealer, today_d, cands):
        return handler(cands)

    monkeypatch.setattr(commitment_miner, "_extract_via_llm", fake_extract)


@pytest.mark.asyncio(loop_scope="session")
async def test_w7_expired_commitment_is_kept_as_record_and_never_nudged(pool, chat_clean, settings, monkeypatch):
    """已经到期的约定：事实和真实日期都留下，但不进待办、不配草稿、不被催办。"""
    from hakoniwa.seal import Sealer

    sealer = Sealer(settings.seal_key.get_secret_value())
    cid = "test-w7-expired"
    _w7_fake_llm(monkeypatch, lambda cands: [
        {"source_ref": f"rec:{cid}", "direction": "我答应的", "title": "前天该交的周报",
         "what": "周三前把周报发给老师", "due": "2026-12-03", "draft_label": "跟进留言", "draft": "老师，周报已经发您了。"},
        {"source_ref": f"rec:{cid}", "direction": "对方答应的", "title": "上个月说好寄来的书",
         "what": "对方答应 11 月 20 日前寄出书", "due": "2026-11-20"},
        {"source_ref": f"rec:{cid}", "direction": "我答应的", "title": "明天要交的材料",
         "what": "明天前交实验材料", "due": "2026-12-06", "draft_label": "", "draft": ""},
    ])
    async with pool.acquire() as c:
        await _w7_reset(c, cid)
        await _w7_put_recording(c, sealer, cid, "我：周三前把周报发给老师。\n对方：书我 11 月 20 号前寄给你。\n我：明天前交实验材料。")
        res = await commitment_miner.mine_tick(pool, sealer, _W7_TODAY, _W7_NOW)
        assert res["recording_staged"] == 3

        rows = await c.fetch("SELECT id, status, due, result, did FROM butler_items WHERE key LIKE 'commit:%'")
        by_due = {r["due"].isoformat(): r for r in rows}
        assert set(by_due) == {"2026-11-20", "2026-12-03", "2026-12-06"}

        # 两条过期的：真实到期日还在，落成留档卡，不配草稿
        for past in ("2026-11-20", "2026-12-03"):
            r = by_due[past]
            assert r["status"] == "expired"
            assert "已到期" in sealer.open(r["result"])
            assert sealer.open(r["did"]) == ""
        # 明天到期的那条：照常进待办
        assert by_due["2026-12-06"]["status"] == "open"

        # 「等你定」里只有明天到期的那条；过期的不占待办、不被催
        cards = [x for x in await confirm_cards.pending(c, sealer, _W7_TODAY) if str(x["key"]).startswith("commit:")]
        assert [x["due"] for x in cards] == ["2026-12-06"]

        # 到期提醒只面向"明天到期"的活跃约定
        assert res["due_tomorrow_nudged"] == 1
        payload = await c.fetch("SELECT payload_sealed FROM shield_events WHERE source = 'commitment'")
        nudged_ids = [json.loads(sealer.open(r["payload_sealed"]))["butler_item_id"] for r in payload]
        assert nudged_ids == [by_due["2026-12-06"]["id"]]

        # 再过一天：没有"明天到期"的了，过期的两条仍然一次都不提
        nxt = await commitment_miner.mine_tick(pool, sealer, _W7_TODAY + timedelta(days=1), _W7_NOW + timedelta(days=1))
        assert nxt["due_tomorrow_nudged"] == 0
        assert await c.fetchval("SELECT count(*) FROM shield_events WHERE source = 'commitment'") == 1
        await _w7_reset(c, cid)


@pytest.mark.asyncio(loop_scope="session")
async def test_w7_long_recording_is_read_in_windows_until_finished(pool, chat_clean, settings, monkeypatch):
    """长录音不再只读前 60 行：一段一段读完，行号仍是整条录音里的行号。"""
    from hakoniwa.seal import Sealer

    sealer = Sealer(settings.seal_key.get_secret_value())
    cid = "test-w7-long-rec"
    windows: list[list[tuple[int, int]]] = []       # 每一拍里，每一段的（起始行，结束行）
    found: list[str] = []
    line_of: dict[str, int] = {}                    # 要交的东西 → 模型引用的行号

    def handler(cands):
        for c in cands:
            nums = [int(m.group(1)) for m in re.finditer(r"^\[L(\d+)\]", c["prompt_block"], flags=re.M)]
            windows.append((nums[0], nums[-1]))
        items = _w7_items_from_prompt(cands)
        for it in items:
            found.append(it["what"])
            line_of[it["what"]] = it["evidence_lines"][0]
        return items

    _w7_fake_llm(monkeypatch, handler)
    async with pool.acquire() as c:
        await _w7_reset(c, cid)
        # 约定在第 2、90、150 句：只读开头 60 行、只读末尾、头尾各一半，都至少会漏掉一处
        await _w7_put_recording(c, sealer, cid, _w7_transcript(list(_W7_SUBJECTS)))
        await commitment_miner._load_state(c)

        await commitment_miner.mine_tick(pool, sealer, _W7_TODAY, _W7_NOW)
        # 第一拍只读了一段：没读完，游标记的是读到的行，而不是"整条已处理"
        mark_after_first = await _w7_watermark(c, cid)
        assert len(mark_after_first) == 1
        assert 60 <= mark_after_first[0] < 200

        for _ in range(10):
            if (await _w7_watermark(c, cid)) == [200]:
                break
            await commitment_miner.mine_tick(pool, sealer, _W7_TODAY, _W7_NOW)
        assert await _w7_watermark(c, cid) == [200]          # 读完，且同一条录音只留一个水位

        # 三处约定都读到了；各段首尾相接、不重叠、不遗漏，一路读到最后一行
        expected_lines = {f"明天前把{subj}发过去": ln for ln, subj in _W7_SUBJECTS.items()}
        assert {w: line_of[w] for w in found} == expected_lines
        assert windows[0][0] == 1 and windows[-1][1] == 200
        for (_, end), (start, _) in zip(windows, windows[1:]):
            assert start == end + 1

        # 分段之后，卡片里留下的原话仍然是模型引用的那一行的真实内容
        rows = await c.fetch("SELECT evidence FROM butler_items WHERE key LIKE 'commit:%'")
        quoted = sorted(json.loads(sealer.open(r["evidence"]))[0]["text"] for r in rows)
        assert len(quoted) == 3
        for subj in _W7_SUBJECTS.values():
            assert any(subj in q and "我答应明天前把" in q for q in quoted), (subj, quoted)
        await _w7_reset(c, cid)


@pytest.mark.asyncio(loop_scope="session")
async def test_w7_cursor_does_not_advance_when_model_fails(pool, chat_clean, settings, monkeypatch):
    """模型答不上来或输出坏 JSON / 空文本时水位不动：下一拍重读同一段，没处理的内容不会被标成已处理。"""
    from hakoniwa.seal import Sealer

    assert commitment_miner._parse_json_items("") is None
    assert commitment_miner._parse_json_items("sorry I cannot") is None
    assert commitment_miner._parse_json_items('{"items": [{"what": "cut') is None
    assert commitment_miner._parse_json_items('{"wrong": []}') is None
    assert commitment_miner._parse_json_items('{"items": []}') == []

    sealer = Sealer(settings.seal_key.get_secret_value())
    cid = "test-w7-fail-rec"
    _w7_fake_llm(monkeypatch, lambda cands: commitment_miner._parse_json_items('{"items": [{"what": "truncated'))
    async with pool.acquire() as c:
        await _w7_reset(c, cid)
        await _w7_put_recording(c, sealer, cid, _w7_transcript([], total=20))
        for _ in range(2):
            res = await commitment_miner.mine_tick(pool, sealer, _W7_TODAY, _W7_NOW)
            assert res["recording_staged"] == 0
            assert await _w7_watermark(c, cid) == []
        await _w7_reset(c, cid)


@pytest.mark.asyncio(loop_scope="session")
async def test_w7_undecided_is_not_written_as_a_promise(pool, chat_clean, settings, monkeypatch):
    """没说定的事进「等你定」让主人拿主意，但它不是任何人的承诺：不写进约定、不配草稿。"""
    from hakoniwa.seal import Sealer

    sealer = Sealer(settings.seal_key.get_secret_value())
    cid = "test-w7-undecided"
    _w7_fake_llm(monkeypatch, lambda cands: [
        {"source_ref": f"rec:{cid}", "direction": "未拍板", "title": "下周的例会开不开还没定",
         "what": "下周的例会是否改成线上，还没说定", "due": None, "draft_label": "", "draft": ""},
    ])
    async with pool.acquire() as c:
        await _w7_reset(c, cid)
        await _w7_put_recording(c, sealer, cid, "我：下周的例会要不要改成线上，我：这个还没定，到时候再说吧。")
        res = await commitment_miner.mine_tick(pool, sealer, _W7_TODAY, _W7_NOW)
        assert res["recording_staged"] == 1

        row = await c.fetchrow("SELECT status, action, choices, did FROM butler_items WHERE key LIKE 'commit:%'")
        assert row["status"] == "open"                          # 仍然进「等你定」
        assert json.loads(sealer.open(row["action"])) == {"type": "none"}   # 点「知道了」只是记下
        labels = [c_["label"] for c_ in json.loads(sealer.open(row["choices"]))]
        assert "记进约定" not in labels and "知道了" in labels
        assert sealer.open(row["did"]) == ""                    # 没说定的事没有可发的信

        # 提取提示里把四类分开写了，判别依据是说话的结构，不靠具体人名或事件
        assert all(d in commitment_miner._SYSTEM_PROMPT for d in commitment_miner.DIRECTIONS)
        assert "未拍板" in commitment_miner._SYSTEM_PROMPT and "吐槽" in commitment_miner._SYSTEM_PROMPT
        await _w7_reset(c, cid)
