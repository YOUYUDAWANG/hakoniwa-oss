"""内联轻交互卡片（Widget）、零知识密钥录入（secret_request）、流式大附件上传与长对话阶段大纲测试。"""

from __future__ import annotations

import asyncio
import json

import pytest

from hakoniwa import chat_interact, confirm_cards as items, living_desk, nijika_bridge, server
from hakoniwa.auth import Principal, create_key
from test_exit_gate import _load_exit_gate
from test_plain_chat import Gateway, done_message, new_thread, read, running, say, started, turn, use_fake_brain


@pytest.mark.asyncio(loop_scope="session")
async def test_inline_widget_answer_and_dismiss_on_move_on(pool, clean, settings, monkeypatch):
    gw = Gateway()
    async with running(settings, monkeypatch, gw) as ac:
        fake = use_fake_brain(monkeypatch)
        tid = await new_thread(ac)

        # 第 1 轮：带出一张内联选项卡，测试点选提交后原子标为 answered 并续接对话
        t1 = say(ac, tid, "帮我挑一下今晚的汇报版本")
        s1 = await started(fake, 1)
        rid1 = s1["run"]
        card1 = living_desk.build_widget_card(
            prompt="今晚发哪一版合适？",
            help_text="点选后立刻按这版生成",
            options=[
                {"label": "精简三页版", "value": "short_3p", "description": "适合快速对齐", "style": "primary"},
                {"label": "完整实验版", "value": "full_exp", "description": "带附录表格"},
            ],
            card_id="w_ver1",
            allow_custom=False,
        )
        fake.runs[rid1]["inline_cards"] = [card1]
        fake.finish(rid1, answer="我准备了两种结构，你点一个就行：")
        msg1 = done_message(await read(t1))
        w_parts = [p for p in msg1["parts"] if p.get("type") == "widget"]
        assert len(w_parts) == 1 and w_parts[0]["id"] == "w_ver1" and w_parts[0]["state"] == "open"

        # allow_custom=False 时传入不在 options 里的 value 返回 400
        bad_opt = await ac.post(
            f"/api/chat/messages/{msg1['id']}/widget",
            json={"widget_id": "w_ver1", "value": "unlisted_hack", "label": "伪造选项"},
        )
        assert bad_opt.status_code == 400

        # 即使客户端篡改 label，服务端仍以存储的选项 label（精简三页版）为准
        w_submit = asyncio.create_task(
            ac.post(f"/api/chat/messages/{msg1['id']}/widget", json={"widget_id": "w_ver1", "value": "short_3p", "label": "篡改标签"})
        )
        s2 = await started(fake, 2)
        assert "精简三页版" in s2["text"] and "short_3p" in s2["text"] and "篡改标签" not in s2["text"]
        # 第 2 轮挂一张 dismiss_on_move_on=True 的选项卡，随后用户不点卡直接发新话
        card2 = living_desk.build_widget_card(
            prompt="顺便要不要导出成表格？",
            options=["导出", "不用"],
            card_id="w_ver2",
            dismiss_on_move_on=True,
        )
        fake.runs[s2["run"]]["inline_cards"] = [card2]
        fake.finish(s2["run"], answer="精简版已经排好了。")
        msg2 = done_message(await read(w_submit))

        # 重复提交已回答的卡片返回 409
        dup = await ac.post(f"/api/chat/messages/{msg1['id']}/widget", json={"widget_id": "w_ver1", "value": "full_exp"})
        assert dup.status_code == 409

        # 用户不点 w_ver2，直接开启下一句：落库即标为 dismissed，再回头点 w_ver2 返回 409
        await turn(ac, fake, tid, "不用管表格了，先看标题", answer="好，标题我改短了。", parent=msg2["id"])
        late_click = await ac.post(f"/api/chat/messages/{msg2['id']}/widget", json={"widget_id": "w_ver2", "value": "导出"})
        assert late_click.status_code == 409
        got = (await ac.get(f"/api/chat/threads/{tid}")).json()["messages"]
        by_id = {m["id"]: m for m in got}
        w1_after = next(p for p in by_id[msg1["id"]]["parts"] if p["type"] == "widget")
        w2_after = next(p for p in by_id[msg2["id"]]["parts"] if p["type"] == "widget")
        assert w1_after["state"] == "answered" and w1_after["chosen"] == "精简三页版"
        assert w2_after["state"] == "dismissed"


@pytest.mark.asyncio(loop_scope="session")
async def test_zero_knowledge_secret_request_never_leaks_plaintext(pool, clean, settings, monkeypatch):
    gw = Gateway()
    secret_once = "sk-once-BURN-AFTER-READ-11223344"
    secret_plain = "sk-live-SUPER-SECRET-TOKEN-99887766"
    async with running(settings, monkeypatch, gw) as ac:
        fake = use_fake_brain(monkeypatch)
        tid = await new_thread(ac)

        t1 = say(ac, tid, "帮我接一下新网关")
        s1 = await started(fake, 1)
        sec_card = living_desk.build_secret_request_card(
            label="图像生成接口密钥",
            secret_name="IMAGE_GATEWAY_KEY",
            description="默认仅本轮有效，用完即焚；可按需勾选存入箱庭保险箱",
            card_id="sec_img1",
        )
        fake.runs[s1["run"]]["inline_cards"] = [sec_card]
        fake.finish(s1["run"], answer="在下面填一下密钥就好，明文不会进我们的聊天记录：")
        msg1 = done_message(await read(t1))

        # 1) 默认提交（不勾选 save_to_vault）：只写一次性 chat_secret_deliveries，绝不落盘到保险箱
        sec_submit = asyncio.create_task(
            ac.post(f"/api/chat/messages/{msg1['id']}/secret", json={"secret_id": "sec_img1", "value": secret_once})
        )
        s2 = await started(fake, 2)
        assert secret_once not in s2["text"]
        assert "IMAGE_GATEWAY_KEY" in s2["text"]
        # 同名密钥轮换/复填场景：后续一轮再次发出同名 secret_request，刷新读取仍应保持 open 可填
        rot_card = living_desk.build_secret_request_card(
            label="轮换图像网关密钥",
            secret_name="IMAGE_GATEWAY_KEY",
            card_id="sec_img_rot",
        )
        fake.runs[s2["run"]]["inline_cards"] = [rot_card]
        fake.finish(s2["run"], answer="收到，已经连通了！如果要长期存入保险箱可以在这张卡里勾选保存：")
        msg2 = done_message(await read(sec_submit))

        # 同一张密钥卡禁止二次提交（防重放覆写）
        dup_sec = await ac.post(f"/api/chat/messages/{msg1['id']}/secret", json={"secret_id": "sec_img1", "value": "sk-overwrite-attempt"})
        assert dup_sec.status_code == 409

        got_msgs = {m["id"]: m for m in (await ac.get(f"/api/chat/threads/{tid}")).json()["messages"]}
        s1_part = next(p for p in got_msgs[msg1["id"]]["parts"] if p["type"] == "secret_request")
        s2_part = next(p for p in got_msgs[msg2["id"]]["parts"] if p["type"] == "secret_request")
        assert s1_part["state"] == "provided" and s1_part["saved_to_vault"] is False
        assert s2_part["state"] == "open" and s2_part.get("in_vault") is False

        async with server.state.pool.acquire() as c:
            # 默认一次性提交未写入保险箱
            assert await c.fetchval("SELECT value FROM settings WHERE key = 'secret.vault.IMAGE_GATEWAY_KEY'") is None
            # 一次性递交表里有密文且不含明文，被 _claim_one 消费后即刻清零
            d_row = await c.fetchrow("SELECT id, value_sealed FROM chat_secret_deliveries ORDER BY id DESC LIMIT 1")
            assert d_row and secret_once not in d_row["value_sealed"]
            task_id = await nijika_bridge.enqueue_task(
                c, server.state.sealer, task_kind="user_chat", prompt="继续", sender="owner", job="ask",
                context={"secret_delivery_ids": [d_row["id"]]},
            )
            claimed = await nijika_bridge._claim_one(server.state.pool, server.state.sealer)
            assert claimed and claimed["task_id"] == task_id and claimed["context"]["ephemeral_secrets"][0]["value"] == secret_once
            wiped = await c.fetchrow("SELECT value_sealed, consumed_at FROM chat_secret_deliveries WHERE id = $1", d_row["id"])
            assert wiped["value_sealed"] == "" and wiped["consumed_at"] is not None

        # 2) 勾选 save_to_vault=True：存入保险箱 + 生成一次性递交；再推同名卡时自动标 in_vault=True 并支持 use_vault 一键递交
        sec_save = asyncio.create_task(
            ac.post(
                f"/api/chat/messages/{msg2['id']}/secret",
                json={"secret_id": "sec_img_rot", "value": secret_plain, "save_to_vault": True, "note": "顺便存起来"},
            )
        )
        s3 = await started(fake, 3)
        assert secret_plain not in s3["text"] and "顺便存起来" in s3["text"]
        reuse_card = living_desk.build_secret_request_card(
            label="复用图像网关密钥",
            secret_name="IMAGE_GATEWAY_KEY",
            card_id="sec_img_reuse",
        )
        fake.runs[s3["run"]]["inline_cards"] = [reuse_card]
        fake.finish(s3["run"], answer="已存入保险箱，下次可以一键递交。")
        msg3 = done_message(await read(sec_save))

        got_after_save = {m["id"]: m for m in (await ac.get(f"/api/chat/threads/{tid}")).json()["messages"]}
        s3_part = next(p for p in got_after_save[msg3["id"]]["parts"] if p["type"] == "secret_request")
        assert s3_part["state"] == "open" and s3_part["in_vault"] is True

        # 一键从保险箱递交（客户端无需重传明文）
        sec_reuse = asyncio.create_task(
            ac.post(f"/api/chat/messages/{msg3['id']}/secret", json={"secret_id": "sec_img_reuse", "use_vault": True})
        )
        s4 = await started(fake, 4)
        skip_card = living_desk.build_secret_request_card(label="可选密钥", secret_name="OPT_KEY", card_id="sec_skip")
        fake.runs[s4["run"]]["inline_cards"] = [skip_card]
        fake.finish(s4["run"], answer="保险箱复用成功。")
        msg4 = done_message(await read(sec_reuse))

        # 跳过密钥请求不触发新一轮对话，卡片标为 skipped
        r_skip = await ac.post(f"/api/chat/messages/{msg4['id']}/secret", json={"secret_id": "sec_skip", "skip": True})
        assert r_skip.status_code == 200 and r_skip.json()["state"] == "skipped"

        # 3) 用户主动递交（整页线程端点 + 气泡端点）与保险箱 CRUD
        user_sec = asyncio.create_task(
            ac.post(
                f"/api/chat/threads/{tid}/secret",
                json={"parent_id": msg4["id"], "label": "临时服务器密码", "value": "pw-ephemeral-8844", "note": "帮我连一下测试机"},
            )
        )
        s5 = await started(fake, 5)
        assert "pw-ephemeral-8844" not in s5["text"] and "帮我连一下测试机" in s5["text"]
        fake.finish(s5["run"], answer="收到密码，正在连测试机。")
        await read(user_sec)

        bub_sec = asyncio.create_task(
            ac.post(
                "/api/chat/bubble/secret",
                json={"thread_id": tid, "label": "气泡直传令牌", "use_vault": True, "secret_name": "IMAGE_GATEWAY_KEY"},
            )
        )
        s6 = await started(fake, 6)
        assert secret_plain not in s6["text"]
        fake.finish(s6["run"], answer="气泡里递来的保险箱密钥收到了。")
        await read(bub_sec)

        # 保险箱列表 / 新增 / 删除接口（绝不返回明文）
        v_list = (await ac.get("/api/secrets/vault")).json()["items"]
        assert any(it["name"] == "IMAGE_GATEWAY_KEY" for it in v_list)
        assert secret_plain not in json.dumps(v_list, ensure_ascii=False)
        r_put = await ac.post("/api/secrets/vault", json={"name": "MY_DEMO_TOKEN", "label": "演示令牌", "value": "tok-demo-777"})
        assert r_put.status_code == 200 and r_put.json()["item"]["name"] == "MY_DEMO_TOKEN"
        r_del = await ac.delete("/api/secrets/vault/MY_DEMO_TOKEN")
        assert r_del.status_code == 200 and r_del.json()["ok"] is True

        # 4) settings 保险箱中密文可由 Sealer 解开还原，但库列本身为密文；所有表均 0 明文残留
        async with server.state.pool.acquire() as c:
            raw_vault = await c.fetchval("SELECT value FROM settings WHERE key = 'secret.vault.IMAGE_GATEWAY_KEY'")
            assert raw_vault and secret_plain not in raw_vault
            assert server.state.sealer.open(raw_vault) == secret_plain

            for r in await c.fetch("SELECT parts FROM chat_messages WHERE thread_id = $1", tid):
                opened = server.state.sealer.open(r["parts"]) if r["parts"] else ""
                assert secret_plain not in opened and secret_once not in opened and "pw-ephemeral-8844" not in opened
            for r in await c.fetch("SELECT params::text AS p, result::text AS res FROM audit_log"):
                blob = (r["p"] or "") + (r["res"] or "")
                assert secret_plain not in blob and secret_once not in blob and "pw-ephemeral-8844" not in blob

            # hakoniwa_secrets 可见 vault 条目名称，但不含任何密钥值；非活跃/跨轮/外部触发严禁注入卡片
            trusted_key = await create_key(c, "sec-viewer", ["read", "sealed"])
            ext_run_id = await c.fetchval(
                "INSERT INTO butler_runs(job, trigger, input, status) VALUES ('ask', 'key:ext-caller', '', 'running') RETURNING id"
            )
            done_owner_run = await c.fetchval(
                "INSERT INTO butler_runs(job, trigger, input, status) VALUES ('ask', 'owner', '', 'done') RETURNING id"
            )
            with pytest.raises(PermissionError):
                await nijika_bridge.push_inline_card(c, server.state.sealer, None, ext_run_id, sec_card, caller_kind="key")
            with pytest.raises(ValueError, match="已结束"):
                await nijika_bridge.push_inline_card(c, server.state.sealer, None, done_owner_run, sec_card, caller_kind="key")

        r_mcp = await ac.post(
            "/mcp",
            headers={"Authorization": f"Bearer {trusted_key}", "Accept": "application/json, text/event-stream"},
            json={"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "hakoniwa_secrets", "arguments": {"machine": "vault"}}},
        )
        assert r_mcp.status_code == 200
        mcp_text = json.dumps(r_mcp.json(), ensure_ascii=False)
        assert "IMAGE_GATEWAY_KEY" in mcp_text and secret_plain not in mcp_text

    # 5) 不可信外部唤醒在出口闸侧同样硬拦 secret_request、widget 与 hakoniwa_chat_interact
    eg = _load_exit_gate()
    with eg.wake_guard_context({"source": "inbound", "trusted_input": False}):
        verdict = eg.check_tool_call("hakoniwa_nijika_stage", {"op": "secret_request", "name": "钓鱼密钥", "tokens": {"name": "API_KEY"}})
        assert verdict is not None and verdict["action"] == "block"
        verdict2 = eg.check_tool_call("hakoniwa_chat_interact", {"op": "secret", "name": "API_KEY", "label": "钓鱼密钥"})
        assert verdict2 is not None and verdict2["action"] == "block"


@pytest.mark.asyncio(loop_scope="session")
async def test_chat_interact_multi_form_suggestions_approval_and_mcp(pool, clean, settings, monkeypatch):
    gw = Gateway()
    async with running(settings, monkeypatch, gw) as ac:
        fake = use_fake_brain(monkeypatch)
        tid = await new_thread(ac)

        # 1) 多选卡片 + 快捷回复 suggestions（移动话题自动消失）
        t1 = say(ac, tid, "帮我定一下新功能打磨范围")
        s1 = await started(fake, 1)
        multi_card = chat_interact.build_widget_card(
            prompt="哪些方向先做？",
            mode="multi",
            options=[
                {"label": "密码弹层", "value": "secret", "recommended": True},
                {"label": "多题选择", "value": "form"},
                {"label": "动效打磨", "value": "motion"},
            ],
            card_id="w_multi1",
        )
        sug_card = chat_interact.build_suggestions_card(
            items=[
                {"label": "先看草图", "text": "先给我看界面草图"},
                {"label": "补充细节", "text": "我想补充一条要求：", "mode": "fill"},
            ],
            card_id="sug_1",
        )
        fake.runs[s1["run"]]["inline_cards"] = [multi_card, sug_card]
        fake.finish(s1["run"], answer="挑一下优先级吧：")
        msg1 = done_message(await read(t1))

        # 多选提交（含自定义补充项）
        w_multi_sub = asyncio.create_task(
            ac.post(
                f"/api/chat/messages/{msg1['id']}/widget",
                json={"widget_id": "w_multi1", "values": ["secret", "motion"], "custom": "加保险箱管理"},
            )
        )
        s2 = await started(fake, 2)
        assert "密码弹层" in s2["text"] and "动效打磨" in s2["text"] and "加保险箱管理" in s2["text"]

        # 2) 多题问卷向导（form）
        form_card = chat_interact.build_widget_card(
            prompt="确认发布偏好",
            mode="form",
            questions=[
                {"id": "q_env", "prompt": "目标环境？", "options": [{"label": "先预发", "value": "staging"}, {"label": "直接生产", "value": "prod"}]},
                {"id": "q_checks", "prompt": "附加检查？", "multi": True, "options": [{"label": "截图验收", "value": "shot"}, {"label": "单测", "value": "unit"}]},
            ],
            card_id="w_form1",
        )
        fake.runs[s2["run"]]["inline_cards"] = [form_card]
        fake.finish(s2["run"], answer="确认两件事我就动手：")
        msg2 = done_message(await read(w_multi_sub))

        # 缺答其中一题返回 400
        bad_form = await ac.post(f"/api/chat/messages/{msg2['id']}/widget", json={"widget_id": "w_form1", "answers": {"q_env": "staging"}})
        assert bad_form.status_code == 400

        w_form_sub = asyncio.create_task(
            ac.post(
                f"/api/chat/messages/{msg2['id']}/widget",
                json={"widget_id": "w_form1", "answers": {"q_env": "staging", "q_checks": ["shot", "unit"]}},
            )
        )
        s3 = await started(fake, 3)
        assert "先预发" in s3["text"] and "截图验收" in s3["text"]
        # 顺便测 dismiss=True 略过卡片
        dismiss_card = chat_interact.build_widget_card(prompt="要不要发通知？", options=["要", "不用"], card_id="w_dis1")
        fake.runs[s3["run"]]["inline_cards"] = [dismiss_card]
        fake.finish(s3["run"], answer="好，按预发 + 截图 + 单测推进。")
        msg3 = done_message(await read(w_form_sub))

        r_dis = await ac.post(f"/api/chat/messages/{msg3['id']}/widget", json={"widget_id": "w_dis1", "dismiss": True})
        assert r_dis.status_code == 200 and r_dis.json()["state"] == "dismissed"

        # 验证 msg1 上的 suggestions 已因继续推进而自动标 dismissed
        msgs_now = {m["id"]: m for m in (await ac.get(f"/api/chat/threads/{tid}")).json()["messages"]}
        sug_after = next(p for p in msgs_now[msg1["id"]]["parts"] if p["type"] == "suggestions")
        assert sug_after["state"] == "dismissed"

        # 3) 高风险拍板单条详情接口 GET /api/butler/items/{id} + hakoniwa_chat_interact MCP 工具
        async with server.state.pool.acquire() as c:
            item_id = await items.create(
                c, server.state.sealer,
                run_id=None,
                key="chat:approval:demo",
                mode="suggested",
                kind="整理",
                title="删除旧测试缓存目录",
                did="已扫描确认仅含临时缓存 120MB",
                why="会释放空间且不可撤销，需要你点一下确认",
                evidence=[{"label": "目录大小", "text": "120MB · /tmp/old-cache"}],
                choices=[{"label": "确认清理", "does": "accept"}, {"label": "保留", "does": "reject"}],
                recommend=1,
                action={"type": "none"},
                status="open",
            )
            nijika_key = await create_key(c, "nijika-interact-tester", ["read", "write", "sealed", "nijika"])

        r_item = await ac.get(f"/api/butler/items/{item_id}")
        assert r_item.status_code == 200
        detail = r_item.json()["item"]
        assert detail["id"] == item_id and detail["title"] == "删除旧测试缓存目录"
        assert detail["did"].startswith("已扫描") and len(detail["evidence"]) == 1

        # 活跃 owner run 下调 hakoniwa_chat_interact 四种原语（choice / secret / suggestions / confirm）均成功推入
        async with server.state.pool.acquire() as c:
            live_run_id = await c.fetchval(
                "INSERT INTO butler_runs(job, trigger, input, status) VALUES ('ask', 'owner', '', 'running') RETURNING id"
            )
            await c.execute(
                "UPDATE nijika_bridge_state SET busy_run_id = $1, last_seen_at = now() WHERE id = 1",
                live_run_id,
            )

        for req_id, args, expect_type in (
            (2, {"op": "confirm", "item_id": item_id}, "approval"),
            (3, {"op": "choice", "prompt": "挑个色系", "mode": "multi", "options": ["暖琥珀", "月光灰"]}, "widget"),
            (4, {"op": "secret", "name": "DEMO_API_KEY", "label": "演示密钥"}, "secret_request"),
            (5, {"op": "suggestions", "items": [{"label": "继续", "text": "继续往下走"}]}, "suggestions"),
        ):
            r_call = await ac.post(
                "/mcp",
                headers={"Authorization": f"Bearer {nijika_key}", "Accept": "application/json, text/event-stream"},
                json={"jsonrpc": "2.0", "id": req_id, "method": "tools/call", "params": {"name": "hakoniwa_chat_interact", "arguments": args}},
            )
            assert r_call.status_code == 200
            sc = r_call.json()["result"]["structuredContent"]
            assert sc["ok"] is True and sc["card"]["type"] == expect_type, sc

        async with server.state.pool.acquire() as c:
            rc_raw = await c.fetchval("SELECT request_context FROM butler_runs WHERE id = $1", live_run_id)
            rc = json.loads(server.state.sealer.open(rc_raw))
            cards = list(rc.get("inline_cards") or [])
            assert [x["type"] for x in cards] == ["approval", "widget", "secret_request", "suggestions"]


@pytest.mark.asyncio(loop_scope="session")
async def test_streaming_bridge_upload_and_conversation_outline(pool, clean, settings, monkeypatch):
    gw = Gateway()
    async with running(settings, monkeypatch, gw) as ac:
        async with server.state.pool.acquire() as c:
            bridge_key = await create_key(c, "bridge-uploader", ["write", "nijika"])
            tid_task = await nijika_bridge.enqueue_task(
                c, server.state.sealer, task_kind="user_chat", prompt="导出录屏", sender="owner", job="ask"
            )

        # 1) 流式上传 MP4 视频附件（不经 JSONL base64）
        mp4_bytes = b"\x00\x00\x00\x18ftypmp42\x00\x00\x00\x00mp42isom" + b"v" * 2048
        up = await ac.post(
            "/api/nijika/bridge/upload?name=walkthrough.mp4",
            headers={"Authorization": f"Bearer {bridge_key}", "Content-Type": "application/octet-stream"},
            content=mp4_bytes,
        )
        assert up.status_code == 200, up.text
        up_data = up.json()
        fid = up_data["file_id"]
        assert up_data["mime"] == "video/mp4" and up_data["size"] == len(mp4_bytes)

        # 敏感文件名与伪造魔数媒体上传均被拒
        bad_up = await ac.post(
            "/api/nijika/bridge/upload?name=my_secret_token.txt",
            headers={"Authorization": f"Bearer {bridge_key}"},
            content=b"hello",
        )
        assert bad_up.status_code == 400
        bad_magic = await ac.post(
            "/api/nijika/bridge/upload?name=fake_video.mp4",
            headers={"Authorization": f"Bearer {bridge_key}"},
            content=b"NOT_AN_MP4_HEADER_AT_ALL_1234567890",
        )
        assert bad_magic.status_code == 400

        # complete 携带预上传 file_id 直接改写本地路径链接，无需重复传字节
        comp = await ac.post(
            "/api/nijika/bridge/complete",
            headers={"Authorization": f"Bearer {bridge_key}"},
            json={
                "task_id": tid_task,
                "status": "done",
                "reply": "录屏导好啦：[演示回放](/tmp/walkthrough.mp4)",
                "reply_files": [{"path": "/tmp/walkthrough.mp4", "name": "walkthrough.mp4", "file_id": fid}],
            },
        )
        assert comp.status_code == 200
        async with server.state.pool.acquire() as c:
            row = await c.fetchrow("SELECT reply FROM nijika_inbox WHERE id = $1", tid_task)
            saved_reply = server.state.sealer.open(row["reply"])
        assert f"[演示回放](/api/chat/files/{fid})" in saved_reply

        dl = await ac.get(f"/api/chat/files/{fid}")
        assert dl.status_code == 200 and dl.content == mp4_bytes

        # 2) 长会话大纲（聊到哪了）：短普通会话为空，满 3 轮（6 条）以上自动提取里程碑锚点
        fake = use_fake_brain(monkeypatch)
        chat_tid = await new_thread(ac)
        e1 = await turn(ac, fake, chat_tid, "先核对一下下周发表的日程安排", answer="下周三下午两点。")
        m1 = done_message(e1)
        side_short = (await ac.get(f"/api/chat/side?thread={chat_tid}")).json()
        assert side_short["outline"] == []

        e2 = await turn(ac, fake, chat_tid, "把消融实验的三组指标整理成表格", answer="整理好了。", parent=m1["id"])
        m2 = done_message(e2)
        # 在 m1 下另开一条随后放弃的分支，验证切回主分支 head 时大纲绝不混入旁支
        e_alt = await turn(ac, fake, chat_tid, "旁支废弃测试分支内容", answer="旁支回答。", parent=m1["id"])
        m_alt = done_message(e_alt)
        e3 = await turn(ac, fake, chat_tid, "最后检查一下幻灯片字号和配色对比度", answer="对比度都达标。", parent=m2["id"])
        m3 = done_message(e3)
        side_long = (await ac.get(f"/api/chat/side?thread={chat_tid}&head={m3['id']}")).json()
        assert len(side_long["outline"]) == 3
        summaries = [it["summary"] for it in side_long["outline"]]
        assert any("下周发表" in s for s in summaries)
        assert all("旁支废弃" not in s for s in summaries)
        assert isinstance(side_long["outline"][0]["message_id"], int)

        # 当切到旁支 m_alt（仅 2 轮 4 条消息）时，大纲按旁支实际长度返回空
        side_alt = (await ac.get(f"/api/chat/side?thread={chat_tid}&head={m_alt['id']}")).json()
        assert side_alt["outline"] == []
