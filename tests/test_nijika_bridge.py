"""虹夏唯一主脑合一测试（Phase 1A 受控 MCP 手脚 / 1B 常驻反向流式桥与多手聚齐回叫 / 1C 后台心智单轨化 / Phase 3 感知 ingest）。"""

from __future__ import annotations

import asyncio
import json
import time as _time
from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

import httpx
import pytest
from pydantic import SecretStr
from starlette.testclient import TestClient

from hakoniwa import domains, events, hands, insight, loop, nenrin, nijika_bridge, portrait, server
from hakoniwa.auth import SCOPES, create_key
from hakoniwa import confirm_cards as butler_items
from hakoniwa.brain import schedule
from hakoniwa.brain.llm import save_config
from hakoniwa.chat_bridge_runtime import TOOL_LABELS

from fakes import FakeHub, FakeNenrin
from test_butler import FakeLLM, OWNER, TODAY, TZ, make_brain


def mcp_call(tc: TestClient, key: str | None, tool: str, args: dict) -> tuple[int | str, dict | str | None]:
    body = {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": tool, "arguments": args}}
    headers = {"Accept": "application/json, text/event-stream", "Content-Type": "application/json"}
    if key:
        headers["Authorization"] = f"Bearer {key}"
    resp = tc.post("/mcp", json=body, headers=headers)
    if resp.status_code != 200:
        return resp.status_code, None
    res = resp.json().get("result", {})
    text = "".join(c.get("text", "") for c in res.get("content", []))
    return ("error", text) if res.get("isError") else ("ok", res.get("structuredContent") or json.loads(text))


# ---------- 1. "nijika" 作用域与全部 9 个受控手脚 + note_to_nijika ----------

@pytest.mark.asyncio(loop_scope="session")
async def test_nijika_scope_and_all_ten_mcp_tools(pool, clean, settings, monkeypatch):
    assert "nijika" in SCOPES
    fake = FakeNenrin()
    hub = FakeHub()
    real_nenrin = nenrin.NenrinClient
    real_loop = loop.LoopClient
    real_insight_client = insight.client
    monkeypatch.setattr(server, "NenrinClient", lambda s: real_nenrin(s, transport=httpx.MockTransport(fake.handler)))
    monkeypatch.setattr(loop, "LoopClient", lambda s: real_loop(s, transport=httpx.MockTransport(hub.handler)))

    def _fake_insight_handler(req: httpx.Request) -> httpx.Response:
        if req.url.path.endswith("/mental-models"):
            return httpx.Response(
                200,
                json={"items": [{"id": "mainline", "name": "人生主线", "source_query": "主线", "last_refreshed_at": "2026-11-10T00:00:00Z", "is_stale": False}]},
            )
        if req.url.path.endswith("/memories/recall"):
            return httpx.Response(
                200,
                json={"results": [{"type": "observation", "text": "习惯先画状态机草图", "occurred_start": "2026-10-20", "document_id": "journal:1"}]},
            )
        return httpx.Response(200, json={"content": ""})

    monkeypatch.setattr(
        insight,
        "client",
        lambda st_cfg, transport=None, timeout=60.0: real_insight_client(
            st_cfg, transport=httpx.MockTransport(_fake_insight_handler), timeout=timeout
        ),
    )

    s = settings.model_copy(
        update={
            "dev_owner": True,
            "nenrin_url": "http://nenrin.test",
            "nenrin_key": SecretStr("nr_test"),
            "insight_url": "http://insight.test",
            "loop_url": "http://hub.test",
            "loop_source_key": SecretStr("src-test"),
            "loop_channel_key": SecretStr("ch-test"),
        }
    )

    async with pool.acquire() as c:
        reader_key = await create_key(c, "ro-only", ["read"])
        nijika_key = await create_key(c, "wsl-nijika", ["nijika"])
        writer_key = await create_key(c, "ext-agent", ["write"])

    with TestClient(server.build_app(s), client=("127.0.0.1", 5000)) as tc:
        # 1) 鉴权门禁：read-only 被拒（403 / MCP error），nijika 与 write 放行
        assert tc.get("/api/nijika/bridge/status", headers={"Authorization": f"Bearer {reader_key}"}).status_code == 403
        assert tc.post("/api/nijika/bridge/poll", json={"wait_sec": 0}, headers={"Authorization": f"Bearer {reader_key}"}).status_code == 403
        st_ro, err_ro = mcp_call(tc, reader_key, "hakoniwa_nijika_context", {})
        assert st_ro == "error" and "nijika" in str(err_ro)
        st_ro2, _ = mcp_call(tc, reader_key, "hakoniwa_note_to_nijika", {"sender": "ro", "content": "hi"})
        assert st_ro2 == "error"

        r_st = tc.get("/api/nijika/bridge/status", headers={"Authorization": f"Bearer {nijika_key}"})
        assert r_st.status_code == 200 and r_st.json()["online"] is False

        # 2) 模拟一个正在由 WSL 虹夏处理的对话轮次（busy_run_id 自动绑定测试）
        def _seed_busy_chat_run() -> int:
            async def _inner() -> int:
                today_iso = server.today().isoformat()
                quote_line = "我早上习惯先喝一杯黑咖啡再看论文，晚上十一点后不再看工作群，周末一定会去练鼓，阴天喜欢听后摇。"
                async with server.state.pool.acquire() as conn:
                    rid = await conn.fetchval(
                        """INSERT INTO butler_runs(job, trigger, model, status, input, request_context)
                           VALUES ('ask', 'owner', 'hermes-nijika', 'running', $1, $2) RETURNING id""",
                        server.state.sealer.seal(quote_line),
                        server.state.sealer.seal(json.dumps({"session_id": "sess-1"}, ensure_ascii=False)),
                    )
                    tid = await nijika_bridge.enqueue_task(
                        conn,
                        server.state.sealer,
                        task_kind="user_chat",
                        prompt=quote_line,
                        run_id=rid,
                        job="ask",
                    )
                claimed = await nijika_bridge.poll_and_claim(
                    server.state.pool, server.state.sealer, host="wsl-nijika", session_id="sess-1", wait_sec=0
                )
                assert claimed["task"]["task_id"] == tid and claimed["task"]["run_id"] == rid
                # 同时留一条群友原话（用于核验把别人的话安到用户头上会被拒绝）与两篇相隔 >30 天的旧日记（用于 insight propose）
                async with server.state.pool.acquire() as conn:
                    await events.ingest(
                        conn,
                        server.state.sealer,
                        source="qq",
                        kind="heard",
                        payload={"who": "群友甲", "text": "我每天早上只喝冰美式从不喝手冲"},
                        actor="qq",
                        occurred_at=datetime.now(TZ),
                    )
                    d_old1 = server.today() - timedelta(days=65)
                    d_old2 = server.today() - timedelta(days=20)
                    await domains.create(
                        conn,
                        domains.COLLECTIONS["journal"],
                        {"on_date": d_old1.isoformat(), "body": "每次改大架构前我都会先画一张状态机草图，把异常分支列全。"},
                        server.state.sealer,
                        "owner",
                        "web",
                    )
                    await domains.create(
                        conn,
                        domains.COLLECTIONS["journal"],
                        {"on_date": d_old2.isoformat(), "body": "今天又验证了一次：画完状态机草图再动手写代码最稳。"},
                        server.state.sealer,
                        "owner",
                        "web",
                    )
                return int(rid)
            return tc.portal.call(_inner)

        busy_rid = _seed_busy_chat_run()

        # 3) hakoniwa_nijika_note：set / list / delete
        st_n1, out_n1 = mcp_call(tc, nijika_key, "hakoniwa_nijika_note", {"op": "set", "key": "coffee-habit", "body": "早上先喝黑咖啡"})
        assert st_n1 == "ok" and out_n1["ok"] is True
        st_n2, out_n2 = mcp_call(tc, nijika_key, "hakoniwa_nijika_note", {"op": "list"})
        assert st_n2 == "ok" and any(n["key"] == "coffee-habit" and "黑咖啡" in n["body"] for n in out_n2["notes"])
        st_n3, out_n3 = mcp_call(tc, nijika_key, "hakoniwa_nijika_note", {"op": "delete", "key": "coffee-habit"})
        assert st_n3 == "ok" and out_n3["ok"] is True
        # 再存一条供 context 读取校验
        mcp_call(tc, nijika_key, "hakoniwa_nijika_note", {"op": "set", "key": "drum-weekend", "body": "周末固定去练鼓"})

        # 4) hakoniwa_nijika_concern：upsert / list / resolve
        st_c1, out_c1 = mcp_call(
            tc,
            nijika_key,
            "hakoniwa_nijika_concern",
            {
                "op": "upsert",
                "key": "wsl:paper-deadline",
                "title": "下周组会论文初稿进度",
                "why": "这周提到还在补实验对比图",
                "view": "周四前问一句图画完没",
                "confidence": "mid",
            },
        )
        assert st_c1 == "ok" and out_c1["ok"] is True
        cid = out_c1["concern"]["id"]
        st_c2, out_c2 = mcp_call(tc, nijika_key, "hakoniwa_nijika_concern", {"op": "list"})
        assert st_c2 == "ok" and any(c["id"] == cid for c in out_c2["concerns"])
        st_c3, out_c3 = mcp_call(tc, nijika_key, "hakoniwa_nijika_concern", {"op": "resolve", "concern_id": cid, "note": "实验图已补完"})
        assert st_c3 == "ok" and out_c3["concern"]["status"] == "closed"
        # 再留一条活跃挂念供 context 汇总核验
        mcp_call(tc, nijika_key, "hakoniwa_nijika_concern", {"op": "upsert", "key": "wsl:sleep", "title": "留意十一点后别打扰休息"})

        # 5) hakoniwa_nijika_portrait：解除 evening 锁 + 保留群友原话防冒用与空依据门禁 + 每日 PER_DAY=3 上限
        st_bad_q, out_bad_q = mcp_call(
            tc,
            nijika_key,
            "hakoniwa_nijika_portrait",
            {"op": "propose", "facet": "focus", "text": "早上喝冰美式", "quotes": ["我每天早上只喝冰美式从不喝手冲"]},
        )
        assert st_bad_q == "ok" and out_bad_q["ok"] is False  # 群友说的话仍被服务端门禁拦截

        quotes_3 = [
            ("focus", "早晨习惯先喝黑咖啡再进入论文阅读状态", ["早上习惯先喝一杯黑咖啡再看论文"]),
            ("state", "晚上十一点后不希望被工作群消息打扰", ["晚上十一点后不再看工作群"]),
            ("want", "阴天偏爱听后摇器乐", ["阴天喜欢听后摇"]),
        ]
        created_pids: list[int] = []
        for facet, txt, qs in quotes_3:
            st_p, out_p = mcp_call(tc, nijika_key, "hakoniwa_nijika_portrait", {"op": "propose", "facet": facet, "text": txt, "quotes": qs})
            assert st_p == "ok" and out_p["ok"] is True, out_p
            created_pids.append(int(out_p["item"]))

        # 2026-11-23 解放波次已取消画像每日条数硬上限，第 4 条同样可以写入
        st_p4, out_p4 = mcp_call(
            tc,
            nijika_key,
            "hakoniwa_nijika_portrait",
            {"op": "propose", "facet": "drive", "text": "周末一定会去练鼓放松", "quotes": ["周末一定会去练鼓"]},
        )
        assert st_p4 == "ok" and out_p4["ok"] is True

        # seen 与 read 正常执行
        st_ps, out_ps = mcp_call(
            tc, nijika_key, "hakoniwa_nijika_portrait", {"op": "seen", "item_id": created_pids[0], "quotes": ["周末一定会去练鼓"]}
        )
        assert st_ps == "ok" and out_ps["ok"] is True
        st_pr, out_pr = mcp_call(tc, nijika_key, "hakoniwa_nijika_portrait", {"op": "read"})
        assert st_pr == "ok" and len(out_pr["items"]) == 4

        # 6) hakoniwa_nijika_action：Wave B 仅守物理底线（invite 仍禁 record 直写），可逆本地目标允许直记 + 自动挂接 busy_run_id + resolve_item + keep_day
        st_inv_deny, out_inv_deny = mcp_call(
            tc,
            nijika_key,
            "hakoniwa_nijika_action",
            {
                "op": "record",
                "key": "act:invite-deny",
                "kind": "邀请",
                "title": "生成朋友邀请码",
                "action": {"type": "invite"},
                "why": "测试不可逆物理红线门禁",
            },
        )
        assert st_inv_deny == "ok" and out_inv_deny["ok"] is False  # 邀请码必须走 suggest 网页确认，不可 record 直写

        st_rec, out_rec = mcp_call(
            tc,
            nijika_key,
            "hakoniwa_nijika_action",
            {
                "op": "record",
                "key": "act:life-paper",
                "kind": "记录",
                "title": "记录组会实验对比图初稿完成",
                "action": {
                    "type": "add",
                    "collection": "life_events",
                    "data": {"on_date": server.today().isoformat(), "title": "完成组会实验对比图初稿", "kind": "学业"},
                },
                "why": "对话中提到的今日进展",
            },
        )
        assert st_rec == "ok" and out_rec["ok"] is True and out_rec["run_id"] == busy_rid, out_rec

        # 核验前端气泡查询该 busy_run_id 时能原样拿到 items 与 can_undo 撤销回执！
        run_snap = tc.get(f"/api/butler/runs/{busy_rid}").json()
        assert any(it["id"] == out_rec["item"] and it["can_undo"] is True for it in run_snap["items"])

        # 连续提 3 张待拍板卡（2 suggest + 1 inquire），第 4 张被 ref 三件事上限拦截。
        # 纯告知的 kind=提醒 不占名额，这三张用待办才计入上限。
        for idx, card_title in ((1, "提醒准备在留卡续签材料"), (2, "核对云服务器下月续费账单")):
            st_sg, out_sg = mcp_call(
                tc,
                nijika_key,
                "hakoniwa_nijika_action",
                {
                    "op": "suggest",
                    "key": f"sug:card-{idx}",
                    "kind": "待办",
                    "title": card_title,
                    "action": {"type": "none"},
                    "why": "测试三件事上限",
                    "did": "已整理好上下文",
                },
            )
            assert st_sg == "ok" and out_sg["ok"] is True, out_sg
        st_iq, out_iq = mcp_call(
            tc,
            nijika_key,
            "hakoniwa_nijika_action",
            {
                "op": "inquire",
                "key": "inq:card-3",
                "title": "周四组会前要先看哪一版图表？",
                "why": "有两个候选脚本",
                # 2026-11-15 起两个以上回答要写 then（选了以后她接着做什么），不写会先退回一次
                "options": [{"label": "先看延迟分布图", "then": "我把延迟分布图放进组会讲稿第一页"},
                            {"label": "先看吞吐量对比图", "then": "我把吞吐量对比图放进组会讲稿第一页"}],
                "did": "已对比两份实验输出",
            },
        )
        assert st_iq == "ok" and out_iq["ok"] is True, out_iq
        inq_item_id = int(out_iq["item"])

        # 2026-11-23 Wave G 解绑：软上限放宽到 20 张，第 4 张正常建卡不报错
        st_cap, out_cap = mcp_call(
            tc,
            nijika_key,
            "hakoniwa_nijika_action",
            {
                "op": "suggest",
                "key": "sug:card-overflow",
                "kind": "待办",
                "title": "超出三件事软参考线的第四张卡",
                "action": {"type": "none"},
                "why": "允许建卡",
            },
        )
        assert st_cap == "ok" and out_cap["ok"] is True and out_cap.get("item")

        # resolve_item 消化掉一张卡后恢复额度
        st_res, out_res = mcp_call(
            tc,
            nijika_key,
            "hakoniwa_nijika_action",
            {
                "op": "resolve_item",
                "item_id": inq_item_id,
                "decision": "answer",
                "quote": "早上习惯先喝一杯黑咖啡",
            },
        )
        assert st_res == "ok" and out_res["ok"] is True

        # 管家在后台无本轮原话时，可用 decision='skip'/'withdraw' 收起过时或空泛建议卡（本人可一键放回），但严禁收起编程交付卡
        st_stale, out_stale = mcp_call(
            tc,
            nijika_key,
            "hakoniwa_nijika_action",
            {
                "op": "suggest",
                "run_id": 0,
                "key": "sug:card-stale",
                "kind": "提醒",
                "title": "要先把页面感受记下来吗",
                "action": {"type": "none"},
                "why": "空泛确认卡",
            },
        )
        assert st_stale == "ok" and out_stale["ok"] is True
        stale_id = int(out_stale["item"])
        st_wd, out_wd = mcp_call(
            tc,
            nijika_key,
            "hakoniwa_nijika_action",
            {
                "op": "resolve_item",
                "run_id": 0,
                "item_id": stale_id,
                "decision": "skip",
                "reason": "记不记是管家的事，不再拿空泛问题打扰他",
            },
        )
        assert st_wd == "ok" and out_wd["ok"] is True
        assert out_wd["item"]["status"] == "expired" and out_wd["item"]["can_reopen"] is True

        # keep_day 在非 evening 轮次（WSL 任意时段整理日记）也能正常写入且校验原话
        st_kd, out_kd = mcp_call(
            tc,
            nijika_key,
            "hakoniwa_nijika_action",
            {
                "op": "keep_day",
                "body": "今天早上喝完黑咖啡看了论文，定下十一点后不看工作群、周末去练鼓的节奏。",
                "quotes": ["早上习惯先喝一杯黑咖啡再看论文", "周末一定会去练鼓"],
                "mood": 4,
            },
        )
        assert st_kd == "ok" and out_kd["ok"] is True

        # 7) hakoniwa_nijika_dispatch：hands_status / dispatch（含 parent_item_id）/ hand_report / verify_dispatch
        st_hs, out_hs = mcp_call(tc, nijika_key, "hakoniwa_nijika_dispatch", {"op": "hands_status"})
        assert st_hs == "ok" and out_hs["ok"] is True and any(h["id"] == "grok-build" for h in out_hs["hands"])

        st_dp, out_dp = mcp_call(
            tc,
            nijika_key,
            "hakoniwa_nijika_dispatch",
            {
                "op": "dispatch",
                "parent_item_id": out_rec["item"],
                "project": "人生",
                "task": "检索后摇鼓点编配参考资料",
                "to": "colab",
                "mode": "check",
                "done_when": "列出三首代表曲目与节拍型",
            },
        )
        assert st_dp == "ok" and out_dp["ok"] is True and out_dp["parent_item_id"] == out_rec["item"]
        child_dispatch_id = int(out_dp["item"])
        hub_ev_id = hub.posts("/v1/events")[-1]["id"]

        def _deliver_hand_report() -> None:
            async def _inner() -> None:
                async with server.state.pool.acquire() as conn:
                    await hands.save_report(conn, server.state.sealer, hub_ev_id, "## 调研结果\n三首后摇代表曲目已整理。", "colab", "check")
            tc.portal.call(_inner)

        _deliver_hand_report()
        st_hr, out_hr = mcp_call(tc, nijika_key, "hakoniwa_nijika_dispatch", {"op": "hand_report", "item_id": child_dispatch_id})
        assert st_hr == "ok" and out_hr["ok"] is True and "三首后摇" in out_hr["reports"][0]["text"]

        st_pc, out_pc = mcp_call(tc, nijika_key, "hakoniwa_nijika_dispatch", {
            "op": "precheck_report", "item_id": child_dispatch_id, "outcome": "done", "evidence": "已读三首曲目报告"})
        assert st_pc == "ok" and out_pc["ok"] is True
        st_hist, out_hist = mcp_call(tc, nijika_key, "hakoniwa_nijika_dispatch", {"op": "history"})
        assert st_hist == "ok" and any(x["id"] == child_dispatch_id for x in out_hist["recent"])
        _, scoped_hist = mcp_call(tc, nijika_key, "hakoniwa_nijika_dispatch", {"op": "history", "project": "箱庭"})
        child_index = next(x for x in scoped_hist["recent"] if x["id"] == child_dispatch_id)
        assert child_index["report_available"] is True  # 人生旧名仍可检索
        assert all(x["action"]["project"] == "人生" for x in scoped_hist["recent"])
        _, missing_hist = mcp_call(tc, nijika_key, "hakoniwa_nijika_dispatch", {"op": "history", "project": "不存在的项目"})
        assert missing_hist["recent"] == [] and missing_hist["waiting_for_user"] == []
        _, detail_hist = mcp_call(tc, nijika_key, "hakoniwa_nijika_dispatch", {"op": "history", "item_id": child_dispatch_id})
        assert len(detail_hist["recent"]) == 1
        assert detail_hist["recent"][0]["action"]["done_when"] == "列出三首代表曲目与节拍型"
        _, no_report = mcp_call(tc, nijika_key, "hakoniwa_nijika_dispatch", {"op": "history", "item_id": out_rec["item"]})
        assert no_report["recent"][0]["report_available"] is False
        _, missing_id = mcp_call(tc, nijika_key, "hakoniwa_nijika_dispatch", {"op": "history", "item_id": 999999})
        assert missing_id["recent"] == []
        _, empty_lesson = mcp_call(tc, nijika_key, "hakoniwa_nijika_dispatch", {
            "op": "learn", "key": "lesson:empty"})
        assert empty_lesson["ok"] is False
        _, free_lesson = mcp_call(tc, nijika_key, "hakoniwa_nijika_dispatch", {
            "op": "learn", "key": "lesson:report", "summary": "可以自由记下简短经验"})
        assert free_lesson["ok"] is True
        _, learned = mcp_call(tc, nijika_key, "hakoniwa_nijika_dispatch", {
            "op": "learn", "key": "lesson:report", "summary": "先验收曲目表", "evidence": f"派活 {child_dispatch_id} 的报告",
            "detail": "适用调研；未验证其他任务；下次逐项核对三首节拍型，以缺项数验证"})
        assert learned["ok"] is True
        _, learned_context = mcp_call(tc, nijika_key, "hakoniwa_nijika_context", {})
        assert "lesson:report" in json.dumps(learned_context, ensure_ascii=False)
        _, work_context = mcp_call(tc, nijika_key, "hakoniwa_nijika_context", {"scope": "work"})
        assert work_context["scope"] == "work"
        assert any(n["key"] == "lesson:report" for n in work_context["learning"]["lessons"])
        assert all(n["key"].startswith("lesson:") for n in work_context["learning"]["lessons"])
        assert not ({"rhythm", "recordings", "portrait", "heart_concerns"} & work_context.keys())
        assert mcp_call(tc, reader_key, "hakoniwa_nijika_context", {"scope": "work"})[0] == "error"
        assert mcp_call(tc, nijika_key, "hakoniwa_nijika_context", {"scope": "invalid"})[0] == "error"

        st_vd, out_vd = mcp_call(
            tc,
            nijika_key,
            "hakoniwa_nijika_dispatch",
            {
                "op": "verify_dispatch",
                "item_id": child_dispatch_id,
                "outcome": "done",
                "summary": "三首曲目与节拍型均已核实齐全",
                "evidence": "报告包含完整曲目表",
            },
        )
        assert st_vd == "ok" and out_vd["ok"] is True and out_vd["state"] == "done"

        # 8) 常驻主脑必须拿得到项目总管提示词要求的材料包，而不是自己全量搜索拼装。
        st_pack, out_pack = mcp_call(tc, nijika_key, "hakoniwa_nijika_brief", {"op": "pm_pack", "run_id": 0})
        assert st_pack == "ok" and out_pack["ok"] is True
        assert "projects" in out_pack and "services" in out_pack and "dev_dispatch" in out_pack

        # deliver_making 幂等 + morning write_brief 合并单份晨间卡 + write_project_digest
        today_str = server.today().isoformat()
        # 先模拟一封旧的「晨间带回」，再调 write_brief(kind='morning')，验证吸收合并为当日唯一一份「早报」
        st_mk0, out_mk0 = mcp_call(
            tc,
            nijika_key,
            "hakoniwa_nijika_brief",
            {
                "op": "deliver_making",
                "slug": "making:morning-bring-test",
                "title": "清晨书房随想：关于鼓点的留白",
                "body": "晨间带回的一小段鼓点笔记。",
                "on_date": today_str,
                "making_kind": "晨间带回",
            },
        )
        assert st_mk0 == "ok" and out_mk0["ok"] is True and out_mk0["created"] is True

        st_br1, out_br1 = mcp_call(
            tc,
            nijika_key,
            "hakoniwa_nijika_brief",
            {
                "op": "write_brief",
                "kind": "morning",
                "title": "周四前先把对比图收尾，晚上留给练鼓",
                "body": "早安！今天重点只有组会对比图一件正事。",
                "on_date": today_str,
            },
        )
        assert st_br1 == "ok" and out_br1["ok"] is True and out_br1["merged"] is True

        st_br2, out_br2 = mcp_call(
            tc,
            nijika_key,
            "hakoniwa_nijika_brief",
            {
                "op": "write_brief",
                "kind": "morning",
                "title": "周四前先把对比图收尾，晚上留给练鼓",
                "body": "顺手附上今天东京晴转多云的提醒。",
                "on_date": today_str,
            },
        )
        assert st_br2 == "ok" and out_br2["ok"] is True and out_br2["brief"] == out_br1["brief"]

        briefs_today = [b for b in tc.get("/api/briefs").json()["briefs"] if b["on_date"] == today_str]
        assert len(briefs_today) == 1  # 晨间带回与两次 write_brief 合并成唯一一份早报，彻底消灭双早报！
        assert "晨间带回的一小段鼓点笔记" in briefs_today[0]["body"]
        assert "今天重点只有组会对比图" in briefs_today[0]["body"]
        assert "晴转多云" in briefs_today[0]["body"]

        # 自由时间制物幂等防重
        for expected_created in (True, False):
            st_mk, out_mk = mcp_call(
                tc,
                nijika_key,
                "hakoniwa_nijika_brief",
                {
                    "op": "deliver_making",
                    "slug": "making:wsl-essay-01",
                    "title": "深夜书房制物：小考察",
                    "body": "## 考察正文\n\n一段独立制物记录。",
                    "on_date": today_str,
                    "making_kind": "自由时间制物",
                },
            )
            assert st_mk == "ok" and out_mk["ok"] is True and out_mk["created"] is expected_created

        st_pd, out_pd = mcp_call(
            tc,
            nijika_key,
            "hakoniwa_nijika_brief",
            {
                "op": "write_project_digest",
                "project": "年轮",
                "stage_summary": "唯一虹夏主脑桥接已完成服务端联调",
                "recent_progress": ["受控手脚已收归虹夏专属权限域"],
                "pending_decisions": [],
                "evidence": [{"label": "联调记录", "text": "桥接接口与十项工具核验通过"}],
            },
        )
        assert st_pd == "ok" and out_pd["ok"] is True, out_pd

        # 9) hakoniwa_nijika_music 与 hakoniwa_nijika_insight
        st_mu1, out_mu1 = mcp_call(tc, nijika_key, "hakoniwa_nijika_music", {"op": "recent"})
        assert st_mu1 == "ok" and out_mu1["ok"] is True and isinstance(out_mu1["plays"], list)
        st_mu2, out_mu2 = mcp_call(tc, nijika_key, "hakoniwa_nijika_music", {"op": "taste"})
        assert st_mu2 == "ok" and out_mu2["ok"] is True
        st_mu3, out_mu3 = mcp_call(tc, nijika_key, "hakoniwa_nijika_music", {"op": "bring"})
        assert st_mu3 == "ok" and out_mu3["ok"] is True and "left_today" in out_mu3

        st_in1, out_in1 = mcp_call(tc, nijika_key, "hakoniwa_nijika_insight", {"op": "read"})
        assert st_in1 == "ok" and out_in1["ok"] is True and out_in1["models"][0]["id"] == "mainline"
        st_in_q, out_in_q = mcp_call(tc, nijika_key, "hakoniwa_nijika_insight", {"op": "read", "query": "状态机"})
        assert st_in_q == "ok" and out_in_q["ok"] is True and "状态机草图" in out_in_q["results"][0]["text"]
        d_old1_iso = (server.today() - timedelta(days=65)).isoformat()
        d_old2_iso = (server.today() - timedelta(days=20)).isoformat()
        st_in2, out_in2 = mcp_call(
            tc,
            nijika_key,
            "hakoniwa_nijika_insight",
            {
                "op": "propose",
                "facet": "puzzle",
                "text": "在大规模改造前习惯先画状态机草图理清边界",
                "quotes": [
                    {"date": d_old1_iso, "quote": "每次改大架构前我都会先画一张状态机草图"},
                    {"date": d_old2_iso, "quote": "画完状态机草图再动手写代码最稳"},
                ],
            },
        )
        assert st_in2 == "ok" and out_in2["ok"] is True, out_in2

        # 10) hakoniwa_nijika_context 一次性汇总核验 + hakoniwa_note_to_nijika (ref)
        st_ctx, out_ctx = mcp_call(tc, nijika_key, "hakoniwa_nijika_context", {})
        assert st_ctx == "ok" and out_ctx["ok"] is True
        assert out_ctx["busy_run_id"] == busy_rid
        assert len(out_ctx["waiting_today"]) == 3
        assert any(n["key"] == "drum-weekend" for n in out_ctx["butler_notes"])
        assert all(not n["key"].startswith("lesson:") for n in out_ctx["butler_notes"])
        assert any(n["key"] == "lesson:report" for n in out_ctx["learning"]["lessons"])
        assert any(c["key"] == "wsl:sleep" for c in out_ctx["heart_concerns"])
        assert len(out_ctx["portrait"]["items"]) >= 3
        assert any(p["project"] == "年轮" for p in out_ctx["projects"])

        st_nt1, out_nt1 = mcp_call(
            tc,
            writer_key,
            "hakoniwa_note_to_nijika",
            {"sender": "codex-worker", "project": "箱庭", "content": "后端单测已全部跑通，请查收", "priority": "high"},
        )
        assert st_nt1 == "ok" and out_nt1["ok"] is True and out_nt1["bridge_online"] is True
        st_nt2, out_nt2 = mcp_call(
            tc,
            nijika_key,
            "hakoniwa_note_to_nijika",
            {"sender": "sense-mac", "project": "箱庭", "content": "Mac 采集器签名正常", "priority": "normal"},
        )
        assert st_nt2 == "ok" and out_nt2["ok"] is True and out_nt2["task_id"] > out_nt1["task_id"]


# ---------- 2. Bridge poll 优先级 / 长轮询唤醒 / progress SSE 流与中文步骤标签 / cancel 传递 / complete ----------

@pytest.mark.asyncio(loop_scope="session")
async def test_bridge_poll_priority_sse_progress_cancel_and_complete(pool, clean, settings, monkeypatch):
    from hakoniwa import event_coalescer

    async def _no_transitions(*_a, **_k):
        return {"dispatched": 0}

    fake = FakeNenrin()
    real_nenrin = nenrin.NenrinClient
    monkeypatch.setattr(server, "NenrinClient", lambda s: real_nenrin(s, transport=httpx.MockTransport(fake.handler)))
    monkeypatch.setattr(event_coalescer, "dispatch_life_transitions", _no_transitions)
    s = settings.model_copy(update={"dev_owner": True})
    app = server.build_app(s)

    async with pool.acquire() as c:
        nijika_key = await create_key(c, "bridge-worker", ["nijika"])
        # 插入一条旧版 legacy 消息，确保新流式桥绝不误抢旧版 nijika_inbox_op('send') 消息
        legacy_id = await c.fetchval(
            "INSERT INTO nijika_inbox(sender, priority, content) VALUES ('aris', 'urgent', '旧版收件箱消息') RETURNING id"
        )
        assert await c.fetchval("SELECT task_kind FROM nijika_inbox WHERE id=$1", legacy_id) == "legacy"

    bh = {"Authorization": f"Bearer {nijika_key}"}

    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app, client=("127.0.0.1", 5000))
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as ac:
            # A) 乱序入队 5 种非 legacy 任务，验证认领严格遵循 user_chat > hand_callback > agent_note > scheduled_job > offline_sync
            async with server.state.pool.acquire() as conn:
                await nijika_bridge.enqueue_task(conn, server.state.sealer, task_kind="offline_sync", prompt="p-offline")
                await nijika_bridge.enqueue_task(conn, server.state.sealer, task_kind="scheduled_job", prompt="p-sched", job="pm")
                await nijika_bridge.enqueue_task(conn, server.state.sealer, task_kind="agent_note", prompt="p-note")
                await nijika_bridge.enqueue_task(conn, server.state.sealer, task_kind="hand_callback", prompt="p-hand")
                await nijika_bridge.enqueue_task(conn, server.state.sealer, task_kind="user_chat", prompt="p-chat")

            claimed_kinds: list[str] = []
            for _ in range(5):
                r = await ac.post("/api/nijika/bridge/poll", json={"host": "wsl-nijika", "session_id": "s-prio", "wait_sec": 0}, headers=bh)
                assert r.status_code == 200
                t = r.json()["task"]
                assert t is not None
                claimed_kinds.append(t["kind"])
                rc = await ac.post(
                    "/api/nijika/bridge/complete",
                    json={"task_id": t["task_id"], "session_id": "s-prio", "status": "done", "reply": "ok"},
                    headers=bh,
                )
                assert rc.status_code == 200

            assert claimed_kinds == ["user_chat", "hand_callback", "agent_note", "scheduled_job", "offline_sync"]

            # 队列已空（仅剩 legacy_id 未被碰），验证 poll(wait_sec=0) 返回 task=None 且 legacy 仍完好无损
            r_empty = await ac.post("/api/nijika/bridge/poll", json={"host": "wsl-nijika", "wait_sec": 0}, headers=bh)
            assert r_empty.json() == {"ok": True, "task": None}
            async with server.state.pool.acquire() as conn:
                assert await conn.fetchval("SELECT bridge_status FROM nijika_inbox WHERE id=$1", legacy_id) == "pending"
                assert await conn.fetchval("SELECT claimed_at FROM nijika_inbox WHERE id=$1", legacy_id) is None

            # B) 长轮询实时内存唤醒：先挂起 poll(wait_sec=10)，50ms 后入队新任务，应在 1s 内立即唤醒返回
            t0 = _time.monotonic()
            poll_future = asyncio.create_task(
                ac.post("/api/nijika/bridge/poll", json={"host": "wsl-nijika", "session_id": "s-long", "wait_sec": 10}, headers=bh)
            )
            await asyncio.sleep(0.05)
            async with server.state.pool.acquire() as conn:
                woke_tid = await nijika_bridge.enqueue_task(conn, server.state.sealer, task_kind="agent_note", prompt="立即唤醒测试")
            nijika_bridge.notify_inbox_wakeup()
            r_woke = await poll_future
            elapsed = _time.monotonic() - t0
            assert elapsed < 1.5
            assert r_woke.json()["task"]["task_id"] == woke_tid
            await ac.post("/api/nijika/bridge/complete", json={"task_id": woke_tid, "status": "done", "reply": "收到"}, headers=bh)

            # C) 全链路：网页 POST /api/butler/run -> poll -> progress（流式打字机 + mcp_alife_* 中文标签）-> SSE /events -> complete
            r_run = await ac.post("/api/butler/run", json={"job": "ask", "text": "虹夏，今天有什么安排？"})
            assert r_run.status_code == 200
            run_id = int(r_run.json()["run"])

            r_claim = await ac.post("/api/nijika/bridge/poll", json={"host": "wsl-nijika", "session_id": "s-live", "wait_sec": 1}, headers=bh)
            chat_task = r_claim.json()["task"]
            assert chat_task["run_id"] == run_id and chat_task["kind"] == "user_chat"

            st_mid = (await ac.get("/api/nijika/bridge/status", headers=bh)).json()
            assert st_mid["online"] is True and st_mid["busy_run_id"] == run_id and st_mid["busy_task_id"] == chat_task["task_id"]

            # 订阅前端 SSE 流，同时由桥端推送工具步骤与文字增量并结案
            sse_chunks: list[str] = []

            async def _drive_bridge() -> None:
                await asyncio.sleep(0.05)
                p1 = await ac.post(
                    "/api/nijika/bridge/progress",
                    json={
                        "task_id": chat_task["task_id"],
                        "run_id": run_id,
                        "session_id": "s-live",
                        "phase": "tool",
                        "tool_start": {"id": "tc_1", "tool": "mcp_alife_hakoniwa_nijika_context"},
                    },
                    headers=bh,
                )
                assert p1.json() == {"ok": True, "cancel_requested": False}
                await asyncio.sleep(0.06)
                await ac.post(
                    "/api/nijika/bridge/progress",
                    json={
                        "task_id": chat_task["task_id"],
                        "run_id": run_id,
                        "session_id": "s-live",
                        "tool_done": {"id": "tc_1", "tool": "mcp_alife_hakoniwa_nijika_context", "ok": True, "summary": "已读今日上下文"},
                        "text_delta": "早安！我刚翻看了",
                    },
                    headers=bh,
                )
                await asyncio.sleep(0.06)
                await ac.post(
                    "/api/nijika/bridge/progress",
                    json={
                        "task_id": chat_task["task_id"],
                        "run_id": run_id,
                        "session_id": "s-live",
                        "text_delta": "今天的日程，下午两点有讨论。",
                    },
                    headers=bh,
                )
                await asyncio.sleep(0.06)
                await ac.post(
                    "/api/nijika/bridge/complete",
                    json={
                        "task_id": chat_task["task_id"],
                        "run_id": run_id,
                        "session_id": "s-live",
                        "status": "done",
                        "reply": "早安！我刚翻看了今天的日程，下午两点有讨论。",
                        "usage": {"tokens_in": 320, "tokens_out": 48},
                        "tool_calls": [{"id": "tc_1", "tool": "mcp_alife_hakoniwa_nijika_context", "ok": True, "summary": "已读今日上下文"}],
                    },
                    headers=bh,
                )

            driver = asyncio.create_task(_drive_bridge())
            async with ac.stream("GET", f"/api/butler/runs/{run_id}/events") as sse_resp:
                assert sse_resp.status_code == 200
                async for line in sse_resp.aiter_lines():
                    if line:
                        sse_chunks.append(line)
            await driver

            joined_sse = "\n".join(sse_chunks)
            assert TOOL_LABELS["hakoniwa_nijika_context"] in joined_sse  # "翻看虹夏随身上下文"
            assert "event: delta" in joined_sse
            assert "event: done" in joined_sse

            final_run = (await ac.get(f"/api/butler/runs/{run_id}")).json()
            assert final_run["status"] == "done"
            assert final_run["model"] == "hermes-nijika"
            assert final_run["answer"] == "早安！我刚翻看了今天的日程，下午两点有讨论。"
            assert final_run["tokens_in"] == 320 and final_run["tokens_out"] == 48
            assert any(TOOL_LABELS["hakoniwa_nijika_context"] in t["label"] for t in final_run["tool_log"])

            st_after = (await ac.get("/api/nijika/bridge/status", headers=bh)).json()
            assert st_after["busy_run_id"] is None and st_after["busy_task_id"] is None

            # D) cancel_requested 中断传递：前端点取消 -> 下一次 bridge/progress 收到 cancel_requested=True -> complete(cancelled)
            r_run2 = await ac.post("/api/butler/run", json={"job": "ask", "text": "写一篇很长的分析"})
            run_id2 = int(r_run2.json()["run"])
            t2 = (await ac.post("/api/nijika/bridge/poll", json={"host": "wsl-nijika", "wait_sec": 1}, headers=bh)).json()["task"]
            assert t2["run_id"] == run_id2

            c_resp = await ac.post(f"/api/butler/runs/{run_id2}/cancel")
            assert c_resp.status_code == 200 and c_resp.json()["stopped"] is True

            prog_after_cancel = await ac.post(
                "/api/nijika/bridge/progress",
                json={"task_id": t2["task_id"], "run_id": run_id2, "text_delta": "半截话"},
                headers=bh,
            )
            assert prog_after_cancel.json()["cancel_requested"] is True

            await ac.post(
                "/api/nijika/bridge/complete",
                json={"task_id": t2["task_id"], "run_id": run_id2, "status": "cancelled", "reply": ""},
                headers=bh,
            )
            assert (await ac.get(f"/api/butler/runs/{run_id2}")).json()["status"] == "cancelled"


# ---------- 3. 在线全入口单轨路由 vs >25s 断网诚实替身 + offline_sync vs >2h 定时保底接管 ----------

@pytest.mark.asyncio(loop_scope="session")
async def test_online_routing_offline_honest_fallback_and_2h_schedule_single_track(pool, clean, settings, monkeypatch):
    fake = FakeNenrin()
    llm = FakeLLM([
        "这是云端本地模型在断网时的应急回答。",
        [("write_brief", {"title": "书房断网超两小时的云端保底早报", "body": "各项正常，等书房恢复后同步。"})],
        "保底早报已写好。",
    ])
    real_nenrin = nenrin.NenrinClient
    monkeypatch.setattr(server, "NenrinClient", lambda s: real_nenrin(s, transport=httpx.MockTransport(fake.handler)))
    s = settings.model_copy(update={"dev_owner": True})
    app = server.build_app(s)

    async with pool.acquire() as c:
        nijika_key = await create_key(c, "wsl-main", ["nijika"])
        mcp_caller = await create_key(c, "aris-mcp", ["read", "write", "sealed"])
        await save_config(
            c,
            server.Sealer(s.seal_key.get_secret_value()),
            {"api_key": "sk-test-cloud", "model_deep": "m-deep", "model_fast": "m-fast", "enabled": True},
            "owner:test",
        )

    bh = {"Authorization": f"Bearer {nijika_key}"}

    async with app.router.lifespan_context(app):
        server.state.llm_transport = httpx.MockTransport(llm.handler)
        server.state.brain.transport = httpx.MockTransport(llm.handler)

        transport = httpx.ASGITransport(app=app, client=("127.0.0.1", 5000))
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as ac:
            # 先 poll 一次让 WSL 桥进入在线状态（last_seen_at = now()）
            await ac.post("/api/nijika/bridge/poll", json={"host": "wsl-nijika", "session_id": "sess-online", "wait_sec": 0}, headers=bh)

            # 准备一张 brought:* 主动带回卡、一张普通叩问卡，验证在线时它们全部统一进 nijika_inbox(user_chat)，不再走 8s 旧桥且不调本地 FakeLLM
            async with server.state.pool.acquire() as conn:
                brought_id = await butler_items.create(
                    conn,
                    server.state.sealer,
                    run_id=None,
                    key="brought:2026-11-12",
                    mode="suggested",
                    kind="叩问",
                    title="昨晚那段吉他 riff 你听了吗？",
                    why="虹夏昨晚从书房带来的分享",
                    action={"type": "inquire", "options": []},
                    status="open",
                )
                inq_id = await butler_items.create(
                    conn,
                    server.state.sealer,
                    run_id=None,
                    key="inq:online-reply",
                    mode="suggested",
                    kind="叩问",
                    title="周五晚上的排练定在几点？",
                    why="日历还没填时间",
                    action={"type": "inquire", "options": ["七点", "八点"]},
                    status="open",
                )
                goal_row = await domains.create(
                    conn,
                    domains.COLLECTIONS["goals"],
                    {"title": "完成箱庭唯一主脑改造", "area": "工作"},
                    server.state.sealer,
                    "owner",
                    "web",
                )

            # 1) 专注右栏对话路由到 WSL 桥
            r_fc = await ac.post(
                "/api/butler/run",
                json={
                    "job": "ask",
                    "text": "帮我看看这个目标下一步做什么",
                    "focus_context": {"kind": "goal", "collection": "goals", "id": goal_row["id"], "title": goal_row["title"]},
                },
            )
            rid_fc = int(r_fc.json()["run"])
            t_fc = (await ac.post("/api/nijika/bridge/poll", json={"host": "wsl-nijika", "wait_sec": 0}, headers=bh)).json()["task"]
            assert t_fc["run_id"] == rid_fc and "完成箱庭唯一主脑改造" in t_fc["prompt"]
            await ac.post("/api/nijika/bridge/complete", json={"task_id": t_fc["task_id"], "run_id": rid_fc, "status": "done", "reply": "下一步是跑通端到端测试。"}, headers=bh)

            # 2) brought:* 卡片续聊（立即返回，零 8s 阻塞，走统一 user_chat 队列！）
            t_start = _time.monotonic()
            r_br = await ac.post(f"/api/butler/items/{brought_id}/reply", json={"answer": "听了！副歌进鼓那一下特别帅"})
            assert (_time.monotonic() - t_start) < 1.0
            rid_br = int(r_br.json()["run"])
            t_br = (await ac.post("/api/nijika/bridge/poll", json={"host": "wsl-nijika", "wait_sec": 0}, headers=bh)).json()["task"]
            assert t_br["run_id"] == rid_br and "副歌进鼓" in t_br["prompt"]
            await ac.post("/api/nijika/bridge/complete", json={"task_id": t_br["task_id"], "run_id": rid_br, "status": "done", "reply": "我就知道你会喜欢那一段！"}, headers=bh)

            # 3) 普通卡片 /reply 路由到 WSL 桥
            r_rp = await ac.post(f"/api/butler/items/{inq_id}/reply", json={"answer": "定在晚上八点"})
            rid_rp = int(r_rp.json()["run"])
            t_rp = (await ac.post("/api/nijika/bridge/poll", json={"host": "wsl-nijika", "wait_sec": 0}, headers=bh)).json()["task"]
            assert t_rp["run_id"] == rid_rp and "晚上八点" in t_rp["prompt"]
            await ac.post("/api/nijika/bridge/complete", json={"task_id": t_rp["task_id"], "run_id": rid_rp, "status": "done", "reply": "好，记下周五晚八点排练。"}, headers=bh)

            # 3.5) 带附件的一句：识别出来的内容要跟着这一句一起交给她，不能只给编号
            # （2026-11-12 回归：用户在整页对话里发了一张截图，她回「只把图片的编号传给了我」）
            up = await ac.post("/api/butler/attachments?name=%E5%B0%8F%E7%A5%A8.md", content="松屋 牛丼 980 日元 2026-11-12".encode(),
                               headers={"Content-Type": "application/octet-stream"})
            assert up.status_code == 200, up.text
            r_at = await ac.post("/api/butler/run", json={"job": "ask", "text": "这张小票帮我记一下", "attachments": [up.json()["id"]]})
            rid_at = int(r_at.json()["run"])
            t_at = (await ac.post("/api/nijika/bridge/poll", json={"host": "wsl-nijika", "wait_sec": 0}, headers=bh)).json()["task"]
            assert t_at["run_id"] == rid_at and "这张小票帮我记一下" in t_at["prompt"]
            assert "松屋 牛丼 980 日元" in t_at["prompt"] and "小票.md" in t_at["prompt"]
            await ac.post("/api/nijika/bridge/complete", json={"task_id": t_at["task_id"], "run_id": rid_at, "status": "done", "reply": "记好了。"}, headers=bh)

            # 3.6) 从哪个入口说的，她就按哪种形态回（用户 2026-11-12：「用入口来区分形态」）。气泡入口带一句「短着回」，
            # 整页对话不加提示；不认识的值不带
            r_bb = await ac.post("/api/butler/run", json={"job": "ask", "text": "好听", "reply_form": "bubble"})
            t_bb = (await ac.post("/api/nijika/bridge/poll", json={"host": "wsl-nijika", "wait_sec": 0}, headers=bh)).json()["task"]
            assert t_bb["run_id"] == int(r_bb.json()["run"]) and "气泡入口" in t_bb["prompt"] and "简明自然" in t_bb["prompt"]
            await ac.post("/api/nijika/bridge/complete", json={"task_id": t_bb["task_id"], "run_id": t_bb["run_id"], "status": "done", "reply": "对吧！"}, headers=bh)
            for form in ("page", "anything-else"):
                r_pg = await ac.post("/api/butler/run", json={"job": "ask", "text": "讲讲这首歌", "reply_form": form})
                t_pg = (await ac.post("/api/nijika/bridge/poll", json={"host": "wsl-nijika", "wait_sec": 0}, headers=bh)).json()["task"]
                assert t_pg["run_id"] == int(r_pg.json()["run"]) and "入口发的" not in t_pg["prompt"]
                await ac.post("/api/nijika/bridge/complete", json={"task_id": t_pg["task_id"], "run_id": t_pg["run_id"], "status": "done", "reply": "好。"}, headers=bh)

            assert len(llm.requests) == 0  # 在线期间云端本地模型 0 次调用！

            # 4) 家里断网（last_seen_at 过期 40 秒 > 25 秒）：不再由云端旧大脑代答（2026-11-15 需求：「4 去掉 显示不在线」，ref）。
            #    话照样排进她的队列（user_chat），云端模型 0 次调用；她回来以后认领到的就是这一句
            async with server.state.pool.acquire() as conn:
                await conn.execute("UPDATE nijika_bridge_state SET last_seen_at = now() - interval '40 seconds' WHERE id = 1")
                assert await nijika_bridge.bridge_is_online(conn) is False
                assert await nijika_bridge.bridge_ever_connected(conn) is True

            offline_rid = await server.state.brain.start("ask", "owner", "书房断网时帮我记一下明早买牛奶")
            assert (await server.state.brain.result(offline_rid))["status"] == "running"
            assert len(llm.requests) == 0   # 没有云端替身

            back = await ac.post("/api/nijika/bridge/poll", json={"host": "wsl-nijika", "wait_sec": 0}, headers=bh)
            back_task = back.json()["task"]
            assert back_task is not None and back_task["kind"] == "user_chat" and back_task["run_id"] == offline_rid
            assert "明早买牛奶" in back_task["prompt"]
            await ac.post("/api/nijika/bridge/complete", json={"task_id": back_task["task_id"], "run_id": offline_rid, "status": "done",
                                                              "reply": "记好了，明早提醒你买牛奶。"}, headers=bh)
            assert (await server.state.brain.result(offline_rid))["answer"].startswith("记好了")

            # 5) Step 1C 定时心智单轨化：
            #    (a) 离线 30 分钟（< 2 小时宽限期）：schedule.tick 只入队 scheduled_job（同周期幂等防重），绝不跑云端本地模型，且废除 evening / reach
            night_brain, _ = await make_brain(pool, s, llm, fake=fake, today=TODAY, clock=time(22, 35))
            async with server.state.pool.acquire() as conn:
                await conn.execute("TRUNCATE butler_schedule")
                await conn.execute("UPDATE nijika_bridge_state SET last_seen_at = now() - interval '30 minutes' WHERE id = 1")
                assert await nijika_bridge.bridge_within_schedule_grace(conn) is True

            ran_night = await schedule.tick(night_brain, night_brain.now_fn(), retire_legacy=True)
            ran_night_jobs = [j for j, _, _ in ran_night]
            assert "evening" not in ran_night_jobs  # 22:35 也不再跑已废除的 evening！
            assert "reach" not in ran_night_jobs
            assert len(llm.requests) == 0           # 云端模型未新增调用

            morning_grace_brain, _ = await make_brain(pool, s, llm, fake=fake, today=TODAY, clock=time(8, 10))
            ran_first = await schedule.tick(morning_grace_brain, morning_grace_brain.now_fn(), retire_legacy=True)
            assert [j for j, _, _ in ran_first] == ["morning"]
            assert len(llm.requests) == 0           # 仍只入队 scheduled_job，不跑云端本地模型

            # 同一周期再次 tick 幂等不重复入队
            ran_dup = await schedule.tick(morning_grace_brain, morning_grace_brain.now_fn(), retire_legacy=True)
            assert [j for j, _, _ in ran_dup] == []

            async with server.state.pool.acquire() as conn:
                sched_rows = await conn.fetch(
                    "SELECT id, job, bridge_status FROM nijika_inbox WHERE task_kind = 'scheduled_job' AND job = 'morning'"
                )
            assert len(sched_rows) == 1 and sched_rows[0]["bridge_status"] == "pending"

            # 清理刚才未跑的挂起 scheduled_job，模拟离线超过 3 小时（> 2h）：这一期先不跑、等她回来，不再由云端本地模型保底代跑（ref）
            async with server.state.pool.acquire() as conn:
                await conn.execute("DELETE FROM nijika_inbox WHERE task_kind = 'scheduled_job'")
                await conn.execute("TRUNCATE butler_schedule")
                await conn.execute("UPDATE nijika_bridge_state SET last_seen_at = now() - interval '3 hours' WHERE id = 1")
                assert await nijika_bridge.bridge_within_schedule_grace(conn) is False

            morning_brain, _ = await make_brain(pool, s, llm, fake=fake, today=TODAY, clock=time(8, 10))
            ran_fallback = await schedule.tick(morning_brain, morning_brain.now_fn(), retire_legacy=True)
            assert ran_fallback == []
            assert len(llm.requests) == 0  # 云端本地模型一次都没跑
            # 她回来了、还在这一期的补跑窗口里：照常交给她
            async with server.state.pool.acquire() as conn:
                await conn.execute("UPDATE nijika_bridge_state SET last_seen_at = now() WHERE id = 1")
            assert [j for j, _, _ in await schedule.tick(morning_brain, morning_brain.now_fn(), retire_legacy=True)] == ["morning"]


# ---------- 4. 多手协同 parent_item_id FOR UPDATE 聚齐回叫 ----------

@pytest.mark.asyncio(loop_scope="session")
async def test_multi_hand_parent_item_for_update_fanin_callback(pool, clean, settings):
    hub = FakeHub()
    llm = FakeLLM(["ok"])
    brain, _ = await make_brain(pool, settings, llm, hub=hub)

    # A) hands.save_report 路径：两个兄弟子单挂在同一 parent_item_id 下
    async with pool.acquire() as conn:
        parent_id = await butler_items.create(
            conn,
            brain.sealer,
            run_id=None,
            key="parent:multi-research",
            mode="done",
            kind="派活",
            title="分两路调研论文相关工作与基准数据",
            why="拆给两个执行手并行查",
            action={"type": "none"},
            status="accepted",
        )
        c1 = await butler_items.create(
            conn,
            brain.sealer,
            run_id=None,
            key="child:hand-1",
            mode="done",
            kind="派活",
            title="子单 1：检索近三年论文",
            why="",
            action={"type": "dispatch", "project": "人生", "task": "检索论文", "to": "grok-build", "mode": "research"},
            status="accepted",
            exec_={"hand": "grok-build", "mode": "research", "event_id": "ev-fanin-1", "state": "sent"},
        )
        c2 = await butler_items.create(
            conn,
            brain.sealer,
            run_id=None,
            key="child:hand-2",
            mode="done",
            kind="派活",
            title="子单 2：核对公开数据集指标",
            why="",
            action={"type": "dispatch", "project": "人生", "task": "核对数据集", "to": "grok-build", "mode": "research"},
            status="accepted",
            exec_={"hand": "grok-build", "mode": "research", "event_id": "ev-fanin-2", "state": "sent"},
        )
        await conn.execute("UPDATE butler_items SET parent_item_id = $1 WHERE id = ANY($2::bigint[])", parent_id, [c1, c2])

        # 第 1 个子单交回报告：兄弟子单 c2 仍在途，严禁提前唤醒虹夏！
        assert await hands.save_report(conn, brain.sealer, "ev-fanin-1", "论文检索已完成 12 篇", "grok-build", "research") == c1
        cnt_after_first = await conn.fetchval("SELECT count(*) FROM nijika_inbox WHERE task_kind = 'hand_callback'")
        assert cnt_after_first == 0

        # 第 2 个（最后一个）兄弟子单交回报告：FOR UPDATE 锁父卡确认全员到齐，精准入队 1 条聚齐 hand_callback！
        assert await hands.save_report(conn, brain.sealer, "ev-fanin-2", "数据集指标核对完毕", "grok-build", "research") == c2
        cb_rows = await conn.fetch("SELECT * FROM nijika_inbox WHERE task_kind = 'hand_callback'")
        assert len(cb_rows) == 1
        cb_ctx = json.loads(cb_rows[0]["payload"])["context"] if isinstance(cb_rows[0]["payload"], str) else cb_rows[0]["payload"]["context"]
        assert cb_ctx["fanin"] is True
        assert cb_ctx["parent_item_id"] == parent_id
        assert cb_ctx["child_item_ids"] == [c1, c2]
        opened_prompt = brain.sealer.open(cb_rows[0]["content"])
        assert f"#{c1}" in opened_prompt and f"#{c2}" in opened_prompt

        # 幂等重入校验：重复触发结算不会插入第二条回叫
        dup = await nijika_bridge.on_hand_item_settled(conn, brain.sealer, c2, report_excerpt="重复通知")
        assert dup is None
        assert await conn.fetchval("SELECT count(*) FROM nijika_inbox WHERE task_kind = 'hand_callback'") == 1


# ---------- 5. Phase 3 端侧感知 ingest：activitywatch 隐私二次剥离与 shortcuts/reading 阅读收藏 ----------

@pytest.mark.asyncio(loop_scope="session")
async def test_phase3_ingest_activitywatch_privacy_strip_and_shortcuts_reading(pool, clean, settings, monkeypatch):
    fake = FakeNenrin()
    real_nenrin = nenrin.NenrinClient
    monkeypatch.setattr(server, "NenrinClient", lambda s: real_nenrin(s, transport=httpx.MockTransport(fake.handler)))
    s = settings.model_copy(update={"dev_owner": True})

    async with pool.acquire() as c:
        ingest_key = await create_key(c, "mac-sense", ["write"])

    ih = {"Authorization": f"Bearer {ingest_key}"}

    with TestClient(server.build_app(s), client=("127.0.0.1", 5000)) as tc:
        # 1) ActivityWatch 小时摘要：静默 routed，且服务端强制递归剥离误传的 title / url 敏感字段！
        aw_resp = tc.post(
            "/api/ingest",
            headers=ih,
            json={
                "source": "mac-collector",
                "kind": "activitywatch",
                "external_id": "aw:macbook:2026-11-12T03:00:00+09:00",
                "payload": {
                    "host": "macbook-pro",
                    "window_start": "2026-11-12T03:00:00+09:00",
                    "window_end": "2026-11-12T04:00:00+09:00",
                    "active_seconds": 2450,
                    "afk_seconds": 1150,
                    "title": "绝密网银转账页面 - 严禁落库",
                    "url": "https://secret-bank.example.com/account?token=TOPSECRET",
                    "apps": [
                        {"app": "Cursor", "seconds": 1800, "title": "secret_key.pem - Cursor"},
                        {"app": "Arc", "seconds": 650, "url": "https://private.internal/doc"},
                    ],
                },
            },
        )
        assert aw_resp.status_code == 200, aw_resp.text
        aw_out = aw_resp.json()
        assert aw_out["created"] is True
        tc.post("/api/events/route")

        def _wait_event_routed(ev_id: int) -> None:
            async def _inner() -> None:
                for _ in range(40):
                    async with server.state.pool.acquire() as conn:
                        st = await conn.fetchval("SELECT status FROM events WHERE id = $1", ev_id)
                    if st and st != "new":
                        return
                    await asyncio.sleep(0.025)
            tc.portal.call(_inner)

        _wait_event_routed(int(aw_out["id"]))

        def _check_stored_aw(ev_id: int) -> tuple[dict, str, str, str]:
            async def _inner() -> tuple[dict, str, str, str]:
                async with server.state.pool.acquire() as conn:
                    row = await conn.fetchrow("SELECT payload, status, routed_to, urgency FROM events WHERE id = $1", ev_id)
                opened = server.state.sealer.open(row["payload"])
                assert "绝密网银" not in opened
                assert "TOPSECRET" not in opened
                assert "secret_key.pem" not in opened
                assert "private.internal" not in opened
                return json.loads(opened), row["status"], row["routed_to"], row["urgency"]
            return tc.portal.call(_inner)

        saved_aw, aw_status, aw_routed_to, aw_urgency = _check_stored_aw(int(aw_out["id"]))
        assert aw_status == "routed" and aw_routed_to == "activitywatch" and aw_urgency == "quiet"
        assert "title" not in saved_aw and "url" not in saved_aw
        assert saved_aw["apps"] == [{"app": "Cursor", "seconds": 1800}, {"app": "Arc", "seconds": 650}]

        # 2) iOS 快捷指令阅读分享（shortcuts/reading 与单数 shortcut/reading，含超长 URL 截断保护）：静默归档进 excerpts 表
        rd_resp = tc.post(
            "/api/ingest",
            headers=ih,
            json={
                "source": "shortcuts",
                "kind": "reading",
                "external_id": "ios-reading-001",
                "payload": {
                    "url": "https://essays.example.com/calm-technology?" + ("q=" + "x" * 240),
                    "title": "Calm Technology 设计原则重读",
                    "excerpt": "真正好的个人系统平时在视线之外安静运转，只在关键时刻轻声开口。",
                    "note": "和箱庭的设计哲学一致",
                },
            },
        )
        assert rd_resp.status_code == 200, rd_resp.text
        rd_out = rd_resp.json()
        assert rd_out["created"] is True
        tc.post("/api/events/route")
        _wait_event_routed(int(rd_out["id"]))

        rd2_resp = tc.post(
            "/api/ingest",
            headers=ih,
            json={
                "source": "shortcut",
                "kind": "reading",
                "external_id": "ios-reading-002",
                "payload": {
                    "url": "https://essays.example.com/second-article",
                    "title": "单数 shortcut 兼容路由验证",
                    "excerpt": "第二篇阅读摘录静默入库。",
                },
            },
        )
        assert rd2_resp.status_code == 200, rd2_resp.text
        rd2_out = rd2_resp.json()
        tc.post("/api/events/route")
        _wait_event_routed(int(rd2_out["id"]))

        def _check_excerpts() -> list[dict]:
            async def _inner() -> list[dict]:
                async with server.state.pool.acquire() as conn:
                    return await domains.list_items(conn, domains.COLLECTIONS["excerpts"], server.state.sealer)
            return tc.portal.call(_inner)

        ex_list = _check_excerpts()
        assert any("安静运转" in x["text"] and "Calm Technology" in x["source_ref"] for x in ex_list)
        assert any("第二篇阅读摘录" in x["text"] and "单数 shortcut" in x["source_ref"] for x in ex_list)

@pytest.mark.asyncio(loop_scope="session")
async def test_agent_note_reply_reaches_him_only_when_asked_to_relay(pool, clean, settings):
    """留话请她去找他说句话（relay_to_user）：她的回复写进对话、标未读；「（不打扰）」不写；默认的运维留话回复不进对话。
    2026-11-22 实测：她照留话写好了开场白，可那句话只存在收件箱里，他看不到。"""
    from types import SimpleNamespace
    from hakoniwa import nijika_mcp, plain_chat
    from hakoniwa.auth import Principal
    from hakoniwa.seal import Sealer
    seal = Sealer(settings.seal_key.get_secret_value())
    st = SimpleNamespace(pool=pool, sealer=seal)
    who = Principal(kind="key", name="agent", scopes=frozenset({"write"}))
    brain = SimpleNamespace(live_runs={}, settings=None)

    async def said() -> int:
        async with pool.acquire() as c:
            return await c.fetchval("SELECT count(*) FROM chat_messages WHERE role='assistant'")

    plain = await nijika_mcp.note_to_nijika_op(st, who, sender="worker", content="测试跑完了")
    assert plain["relay_to_user"] is False
    await nijika_bridge.complete_task(pool, seal, brain, {"task_id": plain["task_id"], "status": "done", "reply": "收到。"})
    assert await said() == 0

    quiet = await nijika_mcp.note_to_nijika_op(st, who, sender="worker", content="他说想聊聊", relay_to_user=True)
    await nijika_bridge.complete_task(pool, seal, brain, {"task_id": quiet["task_id"], "status": "done", "reply": "（不打扰）"})
    assert await said() == 0

    told = await nijika_mcp.note_to_nijika_op(st, who, sender="worker", content="他说想聊聊", relay_to_user=True)
    assert told["relay_to_user"] is True
    await nijika_bridge.complete_task(pool, seal, brain, {"task_id": told["task_id"], "status": "done", "reply": "还醒着呀。那个开包，你自己现在觉得好看吗？"})
    assert await said() == 1
    async with pool.acquire() as c:
        unread = await plain_chat.her_unread(c, seal)
    assert unread is not None and unread["first"].startswith("还醒着呀")


@pytest.mark.asyncio(loop_scope="session")
async def test_bridge_blocks_flattened_thought_in_progress_final_and_history(pool, clean, settings, monkeypatch):
    """Wave A 回归：流式和落库仅剥离成对 <think> 块，不误吞正常英文开头，也不销毁带代码块的合法回复。"""
    from types import SimpleNamespace
    from hakoniwa.seal import Sealer
    seal = Sealer(settings.seal_key.get_secret_value())
    async with pool.acquire() as c:
        rid = await c.fetchval("INSERT INTO butler_runs(job,trigger,model,status,input) VALUES('ask','owner','bridge','running',$1) RETURNING id", seal.seal("测试"))
        task_id = await nijika_bridge.enqueue_task(c, seal, task_kind="user_chat", prompt="测试", run_id=rid)
    brain = SimpleNamespace(live_runs={})
    await nijika_bridge.apply_progress(pool, brain, {"task_id": task_id, "run_id": rid, "text_delta": "<think>plan"})
    assert brain.live_runs[rid]["partial_text"] == ""
    await nijika_bridge.apply_progress(pool, brain, {"task_id": task_id, "run_id": rid, "text_delta": "</think>The fix is ready"})
    assert brain.live_runs[rid]["partial_text"] == "The fix is ready"
    await nijika_bridge.complete_task(pool, seal, brain, {"task_id": task_id, "run_id": rid, "reply": "<think>draft</think>好呀，示例 `<think>` 保留", "status": "done"})
    async with pool.acquire() as c:
        assert seal.open(await c.fetchval("SELECT summary FROM butler_runs WHERE id=$1", rid)) == "好呀，示例 `<think>` 保留"
    fake = FakeNenrin()
    real = server.NenrinClient
    monkeypatch.setattr(server, "NenrinClient", lambda s: real(s, transport=httpx.MockTransport(fake.handler)))
    s = settings.model_copy(update={"dev_owner": True})
    with TestClient(server.build_app(s), client=("127.0.0.1", 5000)) as tc:
        detail = tc.get(f"/api/butler/runs/{rid}").json()
        assert detail["answer"] == "好呀，示例 `<think>` 保留"
        history = tc.get("/api/butler").json()
        assert next(t for t in history["chat_turns"] if t["id"] == rid)["answer"] == "好呀，示例 `<think>` 保留"


# ---------- 6. 双车道隔离（chat vs bg 不串锁不冲 busy_run_id）+ Carbon 动态挂挡与摘要回流 ----------

@pytest.mark.asyncio(loop_scope="session")
async def test_dual_lane_bridge_isolation_and_served_model_recording(pool, clean, settings, monkeypatch):
    fake = FakeNenrin()
    real_nenrin = nenrin.NenrinClient
    monkeypatch.setattr(server, "NenrinClient", lambda s: real_nenrin(s, transport=httpx.MockTransport(fake.handler)))
    s = settings.model_copy(update={"dev_owner": True})
    app = server.build_app(s)

    async with pool.acquire() as c:
        nijika_key = await create_key(c, "wsl-dual-lane", ["nijika"])

    bh = {"Authorization": f"Bearer {nijika_key}"}

    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app, client=("127.0.0.1", 5000))
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as ac:
            # 先上线心跳，并塞入一条高优后台验收单 hand_callback
            await ac.post("/api/nijika/bridge/poll", json={"host": "wsl-nijika", "session_id": "s-dual", "wait_sec": 0}, headers=bh)
            async with server.state.pool.acquire() as conn:
                bg_tid = await nijika_bridge.enqueue_task(
                    conn,
                    server.state.sealer,
                    task_kind="hand_callback",
                    job="dev_deliverable",
                    priority="high",
                    prompt="验收后台交付单 #42",
                )

            # 发起一条日常短问（默认保持 use_deep=True 全思考力，且不再把最近 10 轮 history 塞进 bridge context）
            r_fast = await ac.post("/api/butler/run", json={"job": "ask", "text": "晚上吃什么好？"})
            rid_fast = int(r_fast.json()["run"])

            # 校验 lane 参数非法时返回 400
            bad_lane = await ac.post("/api/nijika/bridge/poll", json={"host": "wsl-nijika", "wait_sec": 0, "lane": "invalid"}, headers=bh)
            assert bad_lane.status_code == 400

            # chat 车道只认领 user_chat，bg 车道只认领 hand_callback，互不抢单；日常提问默认不暗降 use_deep
            c_claim = (await ac.post("/api/nijika/bridge/poll", json={"host": "wsl-nijika", "session_id": "s-dual", "wait_sec": 0, "lane": "chat"}, headers=bh)).json()["task"]
            assert c_claim["kind"] == "user_chat" and c_claim["run_id"] == rid_fast
            assert c_claim["context"]["use_deep"] is True
            assert "history" not in c_claim["context"]
            assert "space_presence" in c_claim["context"]
            assert c_claim["context"]["conversation_root"] == rid_fast

            b_claim = (await ac.post("/api/nijika/bridge/poll", json={"host": "wsl-nijika", "session_id": "s-dual", "wait_sec": 0, "lane": "bg"}, headers=bh)).json()["task"]
            assert b_claim["task_id"] == bg_tid and b_claim["kind"] == "hand_callback"

            # bg 认领后绝不能冲掉前台正在进行的聊天 busy_run_id！
            st_both = (await ac.get("/api/nijika/bridge/status", headers=bh)).json()
            assert st_both["busy_run_id"] == rid_fast

            # 后台回合显式传 run_id=0 调 hakoniwa_nijika_action 时，绝不挂接到前台聊天 run_id
            mcp_body = {
                "jsonrpc": "2.0",
                "id": 9,
                "method": "tools/call",
                "params": {
                    "name": "hakoniwa_nijika_action",
                    "arguments": {
                        "op": "suggest",
                        "run_id": 0,
                        "key": "bg:scheduled-check",
                        "kind": "提醒",
                        "title": "顺手检查备份空间",
                        "why": "后台巡检发现余量充足",
                        "action": {"type": "add", "collection": "promises", "data": {"what": "核对月度备份"}},
                    },
                },
            }
            mcp_res = await ac.post("/mcp", json=mcp_body, headers={**bh, "Accept": "application/json, text/event-stream"})
            assert mcp_res.status_code == 200
            mcp_out = mcp_res.json()["result"]["structuredContent"]
            assert mcp_out["ok"] is True and mcp_out.get("run_id") is None, mcp_out
            bg_item_id = mcp_out["item"]
            async with server.state.pool.acquire() as conn:
                assert await conn.fetchval("SELECT run_id FROM butler_items WHERE id = $1", bg_item_id) is None

            # bg 任务先完成时，绝不能把前台还未聊完的 busy_run_id 清空！
            await ac.post(
                "/api/nijika/bridge/complete",
                json={"task_id": bg_tid, "status": "done", "reply": "后台交付验收通过。"},
                headers=bh,
            )
            st_after_bg = (await ac.get("/api/nijika/bridge/status", headers=bh)).json()
            assert st_after_bg["busy_run_id"] == rid_fast

            # 前台聊天完成，上报 served_model=gemini-4-carbon-low；butler_runs.model 保持 hermes-nijika，真实模型写入 request_context
            await ac.post(
                "/api/nijika/bridge/complete",
                json={
                    "task_id": c_claim["task_id"],
                    "run_id": rid_fast,
                    "session_id": "s-dual",
                    "status": "done",
                    "reply": "去下北泽吃汤咖喱吧！",
                    "served_model": "gemini-4-carbon-low",
                    "usage": {"tokens_in": 1850, "tokens_out": 42},
                },
                headers=bh,
            )
            st_after_chat = (await ac.get("/api/nijika/bridge/status", headers=bh)).json()
            assert st_after_chat["busy_run_id"] is None

            run_detail = (await ac.get(f"/api/butler/runs/{rid_fast}")).json()
            assert run_detail["model"] == "hermes-nijika"
            assert run_detail["tokens_in"] == 1850 and run_detail["tokens_out"] == 42
            async with server.state.pool.acquire() as conn:
                rc_raw = await conn.fetchval("SELECT request_context FROM butler_runs WHERE id = $1", rid_fast)
                rc_obj = json.loads(server.state.sealer.open(rc_raw))
                assert rc_obj["served_model"] == "gemini-4-carbon-low"

            # A fresh Hermes session still receives this UI conversation's prior turn.
            follow = await ac.post("/api/butler/run", json={"job": "ask", "text": "那个地方在哪？", "thread": rid_fast})
            follow_id = int(follow.json()["run"])
            ftask = (await ac.post("/api/nijika/bridge/poll", json={"host": "wsl-nijika", "session_id": "fresh-after-rollout", "wait_sec": 0, "lane": "chat"}, headers=bh)).json()["task"]
            assert ftask["context"]["conversation_root"] == rid_fast
            # 2026-11-15 起这段历史放在任务上下文里（家里只在 Hermes session 为空时垫进正文），不再每轮拼进正文发两遍
            carried = json.dumps(ftask["context"]["recent_history"], ensure_ascii=False)
            assert "晚上吃什么好" in carried and "下北泽吃汤咖喱" in carried
            assert "晚上吃什么好" not in ftask["prompt"] and "recent_history_sealed" not in ftask["context"]
            assert "验收后台交付单" not in ftask["prompt"] and "验收后台交付单" not in carried
            await ac.post("/api/nijika/bridge/complete", json={"task_id": ftask["task_id"], "run_id": follow_id, "status": "done", "reply": "下北泽。"}, headers=bh)

            # 显式深想 depth="deep" 时，bridge context 标记 use_deep=True
            r_deep = await ac.post("/api/butler/run", json={"job": "ask", "text": "帮我想想下个月的重心", "depth": "deep"})
            rid_deep = int(r_deep.json()["run"])
            deep_claim = (await ac.post("/api/nijika/bridge/poll", json={"host": "wsl-nijika", "wait_sec": 0, "lane": "chat"}, headers=bh)).json()["task"]
            assert deep_claim["run_id"] == rid_deep and deep_claim["context"]["use_deep"] is True
            await ac.post("/api/nijika/bridge/complete", json={"task_id": deep_claim["task_id"], "run_id": rid_deep, "status": "done", "reply": "好，我们分三条线梳理。", "served_model": "gemini-4-carbon-high"}, headers=bh)


@pytest.mark.asyncio(loop_scope="session")
async def test_wsl_daemon_dual_lane_nonblocking_digest_and_gearshift():
    import importlib.util
    from pathlib import Path
    import tempfile
    import time

    daemon_file = Path(__file__).resolve().parents[1] / "deploy" / "runtime" / "nijika_hermes_daemon.py"
    spec = importlib.util.spec_from_file_location("nijika_hermes_daemon_testmod", daemon_file)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)

    # 1) 校验提示词瘦身：剔除重复的 space_presence / history / music.session UUID，保留干爽正文
    lean_prompt = mod.format_turn_prompt(
        kind="user_chat",
        job="ask",
        prompt="早安虹夏\n\n【此刻空间共处现场（仅供参考，自然接话即可，不必机械复读）】\n此刻 aki 正在书桌。",
        context={
            "job": "ask",
            "thread_id": 1,
            "history": [{"role": "user", "content": "旧历史冗余副本"}],
            "space_presence": {"posture": "desk", "focus_card": {"id": "big-dup-json"}},
            "music": {"session": {"id": "uuid-should-not-leak"}, "song": {"title": "青春コンプレックス", "artist": "結束バンド"}},
        },
        bg_digests=["[05:30 派单验收·dev] 已合入双车道加速补丁"],
    )
    assert "big-dup-json" not in lean_prompt
    assert "旧历史冗余副本" not in lean_prompt
    assert "uuid-should-not-leak" not in lean_prompt
    assert "已合入双车道加速补丁" in lean_prompt
    scoped_prompt = mod.format_turn_prompt(
        kind="user_chat", job="ask", prompt="这首歌叫什么？",
        context={"chat_scope": {"area": "music", "object": "song-a"},
                 "music": {"song": {"title": "青春コンプレックス", "artist": "結束バンド"}}},
        bg_digests=["无关后台工程摘要"],
    )
    assert "无关后台工程摘要" not in scoped_prompt
    assert "青春コンプレックス" in scoped_prompt
    # 2026-11-15 查聊天慢：页面话题保留服务端时间；旧服务送来的全局脉搏也不能带到页面
    pulse = "[实时脉搏] 2026-11-15（周日）08:01 JST · 早上｜台面：morning · 待拍板 1 项｜今天日程：空｜3 天内到期：ChatGPT Team 明天续费"
    music_scoped = mod.format_turn_prompt(kind="user_chat", job="ask", prompt="这首歌叫什么？",
                                          context={"chat_scope": {"area": "music", "object": "song-a"}, "pulse_header": pulse, "page_clock": "08:01 JST"})
    assert "08:01 JST" in music_scoped and "ChatGPT Team 明天续费" not in music_scoped
    desk_scoped = mod.format_turn_prompt(kind="user_chat", job="ask", prompt="今天日程上有什么？",
                                         context={"chat_scope": {"area": "desk", "object": "当下台面"}, "pulse_header": pulse})
    assert "今天日程：空" not in desk_scoped and "ChatGPT Team 明天续费" not in desk_scoped
    assert "hakoniwa_nijika_t3" in mod.USER_CHAT_AUTONOMY_RULE and "skill_view" not in mod.USER_CHAT_AUTONOMY_RULE

    # 2) 校验真实 Unix Socket 双车道并发：慢速 hand_callback 绝不阻塞 user_chat，完成后单行摘要回流主脑且按需挂挡
    class FakeAgent:
        def __init__(self, name: str, session_id: str, delay_s: float = 0.0) -> None:
            self.name = name
            self.session_id = session_id
            self.delay_s = delay_s
            self.model = "gemini-4-carbon-low"
            self.provider = "custom"
            self.api_key = "k"
            self.base_url = "http://127.0.0.1:1/v1"
            self.api_mode = "chat_completions"
            self.stream_delta_callback = None
            self.interim_assistant_callback = None
            self.tool_start_callback = None
            self.tool_complete_callback = None
            self._persist_disabled = False
            self.seen_calls: list[tuple[str, str]] = []

        def clear_interrupt(self) -> None:
            pass

        def run_conversation(self, *, user_message: str, conversation_history: list, task_id: str, persist_user_message=None):
            used_model = self.model
            self.seen_calls.append((used_model, user_message))
            if self.delay_s > 0:
                time.sleep(self.delay_s)
            reply = f"{self.name}:{used_model} 已处理"
            if self.stream_delta_callback:
                self.stream_delta_callback(reply)
            new_msgs = list(conversation_history) + [
                {"role": "user", "content": user_message},
                {"role": "assistant", "content": reply},
            ]
            return {"final_response": reply, "messages": new_msgs, "usage": {"tokens_in": 1200, "tokens_out": 30}}

    async def _call_sock(sock_path: Path, payload: dict) -> list[dict]:
        r, w = await asyncio.open_unix_connection(str(sock_path))
        w.write((json.dumps(payload, ensure_ascii=False) + "\n").encode("utf-8"))
        await w.drain()
        events_out: list[dict] = []
        while not r.at_eof():
            line = await r.readline()
            if not line:
                break
            ev = json.loads(line.decode("utf-8"))
            events_out.append(ev)
            if ev.get("event") in ("pong", "done", "compacted", "interrupted"):
                break
        w.close()
        await w.wait_closed()
        return events_out

    with tempfile.TemporaryDirectory(dir="/tmp") as td:
        sock = Path(td) / "h.sock"
        chat_ag = FakeAgent("chat", "local-main-1", delay_s=0.01)
        bg_ag = FakeAgent("bg", "local-bg-1", delay_s=0.28)
        daemon = mod.NijikaHermesDaemon(
            agent=chat_ag,
            bg_agent=bg_ag,
            session_db=None,
            initial_session_id="local-main-1",
            initial_history=[],
            fast_model="gemini-4-carbon-low",
            deep_model="gemini-4-carbon-high",
            sock_path=sock,
            main_session_file=Path(td) / "main.json",
            socket_group=None,
        )
        await daemon.start()
        try:
            bg_fut = asyncio.create_task(
                _call_sock(sock, {"cmd": "run_turn", "task_id": 101, "kind": "hand_callback", "job": "dev", "prompt": "验收慢速交付"})
            )
            await asyncio.sleep(0.04)  # 确保 bg_ag 已进慢回合占住 _bg_lock

            t0 = _time.monotonic()
            chat1_evs = await _call_sock(
                sock,
                {"cmd": "run_turn", "task_id": 102, "run_id": 88, "kind": "user_chat", "job": "ask", "prompt": "虹夏在吗？"},
            )
            chat1_elapsed = _time.monotonic() - t0
            assert chat1_elapsed < 0.16, f"user_chat 被后台慢任务阻塞了 {chat1_elapsed:.3f}s"
            done1 = next(e for e in chat1_evs if e["event"] == "done")
            assert done1["status"] == "done" and done1["served_model"] == "gemini-4-carbon-high"

            bg_evs = await bg_fut
            bg_done = next(e for e in bg_evs if e["event"] == "done")
            assert bg_done["status"] == "done" and bg_done["served_model"] == "gemini-4-carbon-high"

            # 主会话 history 只包含第一轮 user_chat（2 条消息），绝未混入后台长报文；下一轮深想对话自动升档 carbon-high 并吸收后台单行摘要！
            assert len(daemon.history) == 2
            chat2_evs = await _call_sock(
                sock,
                {
                    "cmd": "run_turn",
                    "task_id": 103,
                    "run_id": 89,
                    "kind": "user_chat",
                    "job": "mentor",
                    "prompt": "帮我做个周回顾",
                    "context": {"use_deep": True},
                },
            )
            done2 = next(e for e in chat2_evs if e["event"] == "done")
            assert done2["status"] == "done" and done2["served_model"] == "gemini-4-carbon-high"
            second_model, second_prompt = chat_ag.seen_calls[1]
            assert second_model == "gemini-4-carbon-high"
            assert "派单验收·dev" in second_prompt and "bg:gemini-4-carbon-high 已处理" in second_prompt
        finally:
            await daemon.close()


@pytest.mark.asyncio(loop_scope="session")
async def test_wsl_daemon_isolates_hermes_history_per_conversation_root():
    """ref：不同 conversation_root 不共用 Hermes history；同一 root 续聊保留上文。"""
    import importlib.util
    from pathlib import Path
    import tempfile
    import itertools

    daemon_file = Path(__file__).resolve().parents[1] / "deploy" / "runtime" / "nijika_hermes_daemon.py"
    spec = importlib.util.spec_from_file_location("nijika_hermes_daemon_threads", daemon_file)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)

    class FakeAgent:
        def __init__(self) -> None:
            self.session_id = "local-main-1"
            self.model = "gemini-4-carbon-low"
            self.max_iterations = 60
            self.stream_delta_callback = None
            self.interim_assistant_callback = None
            self.tool_start_callback = None
            self.tool_complete_callback = None
            self._persist_disabled = False
            self.seen_history_lens: list[int] = []

        def clear_interrupt(self) -> None:
            return None

        def run_conversation(self, *, user_message: str, conversation_history: list, task_id: str, persist_user_message=None):
            self.seen_history_lens.append(len(conversation_history))
            if self.stream_delta_callback:
                self.stream_delta_callback("ok")
            new_msgs = list(conversation_history) + [
                {"role": "user", "content": user_message},
                {"role": "assistant", "content": "ok"},
            ]
            return {"final_response": "ok", "messages": new_msgs, "usage": {"tokens_in": 10, "tokens_out": 2}}

    async def _call_sock(sock_path: Path, payload: dict) -> list[dict]:
        r, w = await asyncio.open_unix_connection(str(sock_path))
        w.write((json.dumps(payload, ensure_ascii=False) + "\n").encode("utf-8"))
        await w.drain()
        events_out: list[dict] = []
        while not r.at_eof():
            line = await r.readline()
            if not line:
                break
            ev = json.loads(line.decode("utf-8"))
            events_out.append(ev)
            if ev.get("event") in ("pong", "done", "compacted", "interrupted"):
                break
        w.close()
        await w.wait_closed()
        return events_out

    seq = itertools.count(1)

    with tempfile.TemporaryDirectory(dir="/tmp") as td:
        sock = Path(td) / "h.sock"
        agent = FakeAgent()
        daemon = mod.NijikaHermesDaemon(
            agent=agent,
            bg_agent=None,
            session_db=None,
            initial_session_id="local-main-1",
            initial_history=[],
            sock_path=sock,
            main_session_file=Path(td) / "main.json",
            thread_sessions_file=Path(td) / "threads.json",
            socket_group=None,
            new_session_id_fn=lambda: f"local-t-{next(seq)}",
        )
        await daemon.start()
        try:
            await _call_sock(sock, {
                "cmd": "run_turn", "task_id": 1, "run_id": 10, "kind": "user_chat", "job": "ask",
                "prompt": "话题 A 第一句", "context": {"conversation_root": 10},
            })
            assert agent.seen_history_lens[-1] == 0
            assert len(daemon.history) == 2
            sid_a = daemon.current_sid

            await _call_sock(sock, {
                "cmd": "run_turn", "task_id": 2, "run_id": 20, "kind": "user_chat", "job": "ask",
                "prompt": "话题 B 新开", "context": {"conversation_root": 20},
            })
            assert agent.seen_history_lens[-1] == 0, "新对话不应带上 A 的 history"
            assert daemon.current_sid != sid_a
            sid_b = daemon.current_sid

            await _call_sock(sock, {
                "cmd": "run_turn", "task_id": 3, "run_id": 11, "kind": "user_chat", "job": "ask",
                "prompt": "话题 A 续聊", "context": {"conversation_root": 10, "thread_id": 10},
            })
            assert daemon.current_sid == sid_a
            assert agent.seen_history_lens[-1] == 2, "续聊 A 应看到上一轮"

            await _call_sock(sock, {
                "cmd": "run_turn", "task_id": 4, "run_id": 21, "kind": "user_chat", "job": "ask",
                "prompt": "话题 B 续聊", "context": {"conversation_root": 20, "thread_id": 20},
            })
            assert daemon.current_sid == sid_b
            assert agent.seen_history_lens[-1] == 2

            mapping = json.loads((Path(td) / "threads.json").read_text(encoding="utf-8"))
            assert mapping["10"] == sid_a and mapping["20"] == sid_b
        finally:
            await daemon.close()


@pytest.mark.asyncio(loop_scope="session")
async def test_wsl_daemon_free_time_gets_full_step_budget_and_callbacks_stay_quick():
    """回归：后台车道把所有后台回合卡在 60 步，自由时间（2026-11-13 凌晨用了 140 次工具调用）会被腰斩。
    自由时间和深档定时任务用配置的完整上限，回叫等快活仍守 60 步，跑完恢复原值。"""
    import importlib.util
    from pathlib import Path
    import tempfile

    daemon_file = Path(__file__).resolve().parents[1] / "deploy" / "runtime" / "nijika_hermes_daemon.py"
    spec = importlib.util.spec_from_file_location("nijika_hermes_daemon_budget", daemon_file)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)

    class BudgetAgent:
        def __init__(self, session_id: str, max_iterations: int) -> None:
            self.session_id = session_id
            self.max_iterations = max_iterations
            self.model = "gemini-4-carbon-low"
            self.stream_delta_callback = None
            self.interim_assistant_callback = None
            self.tool_start_callback = None
            self.tool_complete_callback = None
            self._persist_disabled = False
            self.seen: list[int] = []

        def clear_interrupt(self) -> None:
            pass

        def run_conversation(self, *, user_message: str, conversation_history: list, task_id: str, persist_user_message=None):
            self.seen.append(self.max_iterations)
            return {"final_response": "好", "messages": list(conversation_history), "usage": {}}

    async def _turn(sock: Path, payload: dict) -> dict:
        r, w = await asyncio.open_unix_connection(str(sock))
        w.write((json.dumps(payload, ensure_ascii=False) + "\n").encode("utf-8"))
        await w.drain()
        done = {}
        while not r.at_eof():
            line = await r.readline()
            if not line:
                break
            ev = json.loads(line.decode("utf-8"))
            if ev.get("event") == "done":
                done = ev
                break
        w.close()
        await w.wait_closed()
        return done

    with tempfile.TemporaryDirectory(dir="/tmp") as td:
        sock = Path(td) / "b.sock"
        bg = BudgetAgent("local-bg-1", 60)
        daemon = mod.NijikaHermesDaemon(
            agent=BudgetAgent("local-main-1", 5000), bg_agent=bg, session_db=None,
            initial_session_id="local-main-1", initial_history=[], full_iterations=5000,
            sock_path=sock, main_session_file=Path(td) / "main.json", socket_group=None,
        )
        await daemon.start()
        try:
            for i, (kind, job) in enumerate([("free_time", "free_time"), ("hand_callback", "dev"),
                                             ("scheduled_job", "weekly"), ("scheduled_job", "hands")]):
                done = await _turn(sock, {"cmd": "run_turn", "task_id": 900 + i, "kind": kind, "job": job, "prompt": "x"})
                assert done.get("status") == "done"
        finally:
            await daemon.close()
    # Wave A 回归：后台各任务不再被 60 步人为限流，统一给满完整步数上限
    assert bg.seen == [5000, 5000, 5000, 5000]
    assert bg.max_iterations == 60


@pytest.mark.asyncio(loop_scope="session")
async def test_wsl_daemon_switches_to_spare_model_while_primary_quota_is_out_and_back_after():
    """回归：2026-11-13 早上 carbon 两档额度同时用完（25 小时后重置），Hermes 每次 429 等 600 秒、等三次，
    她半小时接不了一句话。主档在冷却时这一轮改用替补，探测到恢复后换回主档；用户定的挡位不变。"""
    import importlib.util
    from pathlib import Path
    import tempfile

    daemon_file = Path(__file__).resolve().parents[1] / "deploy" / "runtime" / "nijika_hermes_daemon.py"
    spec = importlib.util.spec_from_file_location("nijika_hermes_daemon_health", daemon_file)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)

    now = [1000.0]
    out_of_quota = {"gpt-6-sol"}

    def probe(model: str) -> None:
        if model in out_of_quota:
            raise RuntimeError("Error code: 429 - {'error': {'code': 'model_cooldown', 'message': 'Individual quota reached'}}")

    health = mod.ModelHealth(probe, clock=lambda: now[0])
    assert health.check("gpt-6-sol") is False and health.check("gpt-6.2-sol") is True
    assert health.pick("gpt-6-sol") == "gpt-6.2-sol"
    # 不像额度的错误（比如网络抖一下）不记冷却
    assert mod.ModelHealth(lambda m: (_ for _ in ()).throw(ConnectionError("reset")), clock=lambda: now[0]).check("x") is True

    class Agent:
        def __init__(self) -> None:
            self.session_id, self.model, self.max_iterations = "local-main-1", "gpt-6-sol", 50
            self.stream_delta_callback = self.interim_assistant_callback = None
            self.tool_start_callback = self.tool_complete_callback = None
            self._persist_disabled = False

        def clear_interrupt(self) -> None:
            pass

        def run_conversation(self, *, user_message, conversation_history, task_id, persist_user_message=None):
            return {"final_response": "在的", "messages": list(conversation_history), "usage": {}}

    async def _turn(sock: Path, tid: int) -> dict:
        r, w = await asyncio.open_unix_connection(str(sock))
        w.write((json.dumps({"cmd": "run_turn", "task_id": tid, "kind": "user_chat", "job": "ask", "prompt": "在吗"}) + "\n").encode())
        await w.drain()
        done = {}
        while not r.at_eof():
            line = await r.readline()
            if not line:
                break
            ev = json.loads(line)
            if ev.get("event") == "done":
                done = ev
                break
        w.close()
        await w.wait_closed()
        return done

    with tempfile.TemporaryDirectory(dir="/tmp") as td:
        sock = Path(td) / "m.sock"
        daemon = mod.NijikaHermesDaemon(agent=Agent(), session_db=None, initial_session_id="local-main-1", initial_history=[],
                                        fast_model="gpt-6-sol", deep_model="gpt-6-sol",
                                        model_health=mod.ModelHealth(None, clock=lambda: now[0]),
                                        sock_path=sock, main_session_file=Path(td) / "main.json", socket_group=None)
        daemon.model_health.mark_cooling("gpt-6-sol", "quota")
        await daemon.start()
        try:
            first = await _turn(sock, 1)
            now[0] += 2000                      # 冷却过了（探测到恢复的情形）
            second = await _turn(sock, 2)
        finally:
            await daemon.close()
    assert first["served_model"] == "gpt-6.2-sol"
    assert second["served_model"] == "gpt-6-sol"

@pytest.mark.asyncio(loop_scope="session")
@pytest.mark.parametrize("cancelled", [False, True])
async def test_hand_callback_retains_original_objective_and_cancellation(pool, clean, settings, cancelled):
    brain, _ = await make_brain(pool, settings, FakeLLM(["ok"]))
    objective = "自己选一个使用问题，修复上线后实测；不得购买服务或删除生产数据。"
    async with pool.acquire() as conn:
        rid = await conn.fetchval(
            "INSERT INTO butler_runs(job,trigger,model,status,input,cancel_requested) "
            "VALUES('hands','owner','test','done',$1,$2) RETURNING id",
            brain.sealer.seal(objective), cancelled,
        )
        iid = await butler_items.create(
            conn, brain.sealer, run_id=rid, key="autonomy:probe", mode="done", kind="派活",
            title="先查现状", why="", action={"type": "dispatch", "project": "箱庭", "task": "只读查证"},
            status="accepted", exec_={"state": "needs_review", "auto_dispatched": True},
        )
        tid = await nijika_bridge.on_hand_item_settled(conn, brain.sealer, iid, report_excerpt="退出码124")
        row = await conn.fetchrow("SELECT content,job,payload,run_id FROM nijika_inbox WHERE id=$1", tid)
        prompt = brain.sealer.open(row["content"])
        ctx = nijika_bridge._json_dict(row["payload"])["context"]
        assert "退出码124" in prompt and "verify_dispatch" in prompt
        assert row["run_id"] is None
        if cancelled:
            assert row["job"] == "verify"
            assert "origin_run_id" not in ctx and objective not in prompt
        else:
            assert row["job"] == "hands"
            assert ctx["origin_run_id"] == rid
            assert objective in prompt and f"run_id={rid}" in prompt
            assert "勿重复派同一在途单" in prompt
            child = await butler_items.create(
                conn, brain.sealer, run_id=rid, key="autonomy:repair", mode="done", kind="派活",
                title="修复", why="", action={"type": "dispatch", "project": "箱庭", "task": "修复查证的问题"},
                status="accepted", exec_={"state": "needs_review", "auto_dispatched": True},
            )
            next_tid = await nijika_bridge.on_hand_item_settled(conn, brain.sealer, child)
            next_prompt = brain.sealer.open(await conn.fetchval("SELECT content FROM nijika_inbox WHERE id=$1", next_tid))
            assert objective in next_prompt
        assert await nijika_bridge.on_hand_item_settled(conn, brain.sealer, iid) is None

@pytest.mark.asyncio(loop_scope="session")
@pytest.mark.parametrize("deployed", [False, True])
async def test_retry_report_wakes_nijika_again_but_duplicate_does_not(pool, clean, settings, deployed):
    brain, _ = await make_brain(pool, settings, FakeLLM(["ok"]))
    async with pool.acquire() as conn:
        iid = await butler_items.create(
            conn, brain.sealer, run_id=None, key="retry:report", mode="done", kind="派活",
            title="查现状", why="", action={"type": "dispatch", "project": "箱庭", "task": "查证"},
            status="accepted", exec_={"state": "done" if deployed else "needs_review", "auto_dispatched": True,
                                      **({"deliverable_id": 1, "deliverable_state": "deployed", "deployed_sha": "abc123", "verified_by": "devloop"} if deployed else {})},
        )
        tids = []
        for report in ("超时124，没有证据", "第二次拿到实际结果"):
            await conn.execute("INSERT INTO hand_reports(item_id,hand,mode,body) VALUES($1,'cursor-oci','check',$2)", iid, brain.sealer.seal(report))
            tid = await nijika_bridge.on_hand_item_settled(conn, brain.sealer, iid, report_excerpt=report)
            assert tid is not None
            tids.append(tid)
            assert await nijika_bridge.on_hand_item_settled(conn, brain.sealer, iid) is None
        assert tids[0] != tids[1]


@pytest.mark.asyncio(loop_scope="session")
async def test_auto_verify_does_not_race_hand_callback_and_skips_settled_verify_and_isolates_busy_run_id(pool, clean, settings, file_receipt):
    """回归：2026-11-13 现场 #118/#119、#120/#121、#122/#123 连续出现执行手交回报告刚入队 hand_callback，
    schedule.auto_verify 又抢发重复 verify，且认领后台 scheduled_job 会把 nijika_bridge_state.busy_run_id 覆盖成后台 run_id。"""
    from datetime import datetime, timezone
    from hakoniwa.brain import schedule as bsched

    brain, _ = await make_brain(pool, settings, FakeLLM(["ok"]))
    now_iso = datetime.now(timezone.utc).isoformat()
    async with pool.acquire() as conn:
        await nijika_bridge.ensure_state_row(conn)
        await conn.execute("UPDATE nijika_bridge_state SET host='wsl-nijika', last_seen_at=now() WHERE id=1")
        iid = await butler_items.create(
            conn, brain.sealer, run_id=None, key="race:verify", mode="done", kind="派活",
            title="核查一封账单规则", why="", action={"type": "dispatch", "project": "箱庭", "task": "只读核查"},
            status="accepted", exec_={"state": "needs_review", "auto_dispatched": True, "reported_at": now_iso},
        )
        cb_tid = await nijika_bridge.on_hand_item_settled(conn, brain.sealer, iid, report_excerpt="已查清")
        assert cb_tid is not None

        # 1) hand_callback 尚在队列时，needs_verify 不得再挑出同一件去排定时 verify
        todo = await butler_items.needs_verify(conn, brain.env(), limit=5)
        assert all(x["id"] != iid for x in todo)

        # 2) 即便旧队列里已经挂了一条同单 scheduled_job(verify)，一旦 hand_callback 期间已完成验收，_claim_one 自动跳过并结案后台 run
        dup_enq = await bsched._enqueue_bridge_scheduled_job(
            brain, "verify", f"item-{iid}", butler_items.verify_text({"id": iid, "title": "核查一封账单规则", "exec": {"state": "needs_review"}}),
            extra_ctx={"item_id": iid},
        )
        assert dup_enq is not None
        dup_tid, dup_rid = dup_enq

        claimed_cb = await nijika_bridge.poll_and_claim(pool, brain.sealer, host="wsl-nijika", wait_sec=0, lane="bg")
        assert claimed_cb["task"] is not None and claimed_cb["task"]["task_id"] == cb_tid
        await butler_items.attach_verify_spec(conn, iid, file_receipt["verify_spec"])
        await butler_items.butler_verify_dispatch(conn, brain.env(), iid, "done", "已核实无误", "报告含完整命令与结果")
        await nijika_bridge.complete_task(pool, brain.sealer, brain, {"task_id": cb_tid, "status": "done", "reply": "已验收"})

        # 再放一条正常的后台定时任务验证 busy_run_id 隔离
        desk_enq = await bsched._enqueue_bridge_scheduled_job(brain, "desk", "2026-11-13-pm", "摆下午台面")
        assert desk_enq is not None
        desk_tid, desk_rid = desk_enq

    next_claim = await nijika_bridge.poll_and_claim(pool, brain.sealer, host="wsl-nijika", wait_sec=0, lane="bg")
    # dup_tid 已被自动标 cancelled，直接认领到后面的 desk_tid
    assert next_claim["task"] is not None and next_claim["task"]["task_id"] == desk_tid
    async with pool.acquire() as conn:
        dup_row = await conn.fetchrow("SELECT bridge_status, error FROM nijika_inbox WHERE id=$1", dup_tid)
        dup_run = await conn.fetchrow("SELECT status FROM butler_runs WHERE id=$1", dup_rid)
        st = await nijika_bridge.get_status_snapshot(conn)
    assert dup_row["bridge_status"] == "cancelled" and "已有最新验收结论" in (dup_row["error"] or "")
    assert dup_run["status"] == "cancelled"
    # 后台 scheduled_job 绝不覆盖全局聊天 busy_run_id
    assert st["busy_run_id"] is None and st["busy_task_id"] == desk_tid


@pytest.mark.asyncio(loop_scope="session")
async def test_wsl_daemon_splits_bg_prompt_modes_and_persists_priority_digests():
    import importlib.util
    from pathlib import Path
    import tempfile

    daemon_file = Path(__file__).resolve().parents[1] / "deploy" / "runtime" / "nijika_hermes_daemon.py"
    spec = importlib.util.spec_from_file_location("nijika_hermes_daemon_modes", daemon_file)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)

    eng = mod.format_turn_prompt(kind="hand_callback", job="hands", prompt="核验报告", context={"item_id": 1})
    assert "后台工程回合" in eng and "只读查证最多 1 轮" not in eng
    assert "origin='self'" not in eng

    care = mod.format_turn_prompt(kind="free_time", job="free_time", prompt="自己的时间", context={})
    assert "后台工程回合" not in care and "后台回合" in care

    desk_p = mod.format_turn_prompt(kind="scheduled_job", job="desk", prompt="摆台面", context={"slot": "2026-11-13-pm"})
    assert "后台回合" in desk_p

    # W1-3: 后台摘要放宽至 800+ 字不再砍死 120-240 字
    long_reply = "详细核验结论：" + ("测试与日志完整证据记录。" * 80)
    digest = mod.summarize_bg_turn(kind="hand_callback", job="hands", reply=long_reply, tool_calls=[], context={"item_id": 1})
    assert len(digest) >= 750

    class DummyAgent:
        session_id = "local-main-1"
        model = "gemini-4-carbon-low"
        max_iterations = 60
        stream_delta_callback = interim_assistant_callback = tool_start_callback = tool_complete_callback = None
        _persist_disabled = False

    with tempfile.TemporaryDirectory(dir="/tmp") as td:
        main_f = Path(td) / "main.json"
        d1 = mod.NijikaHermesDaemon(
            agent=DummyAgent(), bg_agent=DummyAgent(), session_db=None,
            initial_session_id="local-main-1", initial_history=[],
            sock_path=Path(td) / "d1.sock", main_session_file=main_f, socket_group=None,
        )
        d1._append_bg_digest("[02:10 自由时间·free_time] 整理了他的阅读台并派手修复对话页")
        for i in range(25):
            d1._append_bg_digest(f"[03:{i:02d} 派单验收·verify] 常规核验 {i}")
        assert len(d1._pending_bg_digests) == mod.MAX_PENDING_BG_DIGESTS
        # 高价值的自由时间摘要在常规验收刷屏时优先保留，且重启守护进程后可从磁盘恢复
        d2 = mod.NijikaHermesDaemon(
            agent=DummyAgent(), bg_agent=DummyAgent(), session_db=None,
            initial_session_id="local-main-1", initial_history=[],
            sock_path=Path(td) / "d2.sock", main_session_file=main_f, socket_group=None,
        )
        restored = list(d2._pending_bg_digests)
        assert len(restored) == mod.MAX_PENDING_BG_DIGESTS
        assert any("自由时间·free_time" in x for x in restored)

    # 主力与第一替补同时冷却时，切向在线替补 grok-4.7；未知/下线模型冷却时回落到默认替补链的第一个
    mh = mod.ModelHealth(probe=None)
    for m in ("gpt-6-sol", "gpt-6.2-sol"):
        mh.mark_cooling(m, "429")
    assert mh.pick("gpt-6-sol") == "grok-4.7"
    mh2 = mod.ModelHealth(probe=None)
    mh2.mark_cooling("retired-model-x", "model_not_found")
    assert mh2.pick("retired-model-x") == mod.DEFAULT_FALLBACK_MODELS[0]


@pytest.mark.asyncio(loop_scope="session")
async def test_pulse_header_concern_to_say_and_savepoint_fault_tolerance(pool, clean, settings):
    """核验 [实时脉搏] 合成（东京时间、台面模式/主位卡/待拍板数、活跃心事数与解密标题、2h 听歌）及 concerns.to_say 加密存储。"""
    from types import SimpleNamespace
    from hakoniwa import heart, nijika_mcp

    brain, _ = await make_brain(pool, settings, FakeLLM(["ok"]))
    st = SimpleNamespace(pool=pool, sealer=brain.sealer, brain=brain)
    jst = ZoneInfo("Asia/Tokyo")
    fixed_now = datetime(2026, 11, 13, 16, 5, tzinfo=jst)
    try:
        # 1) 写入虹夏自主想法 origin="self", key="thought:<slug>", 含 to_say 字段
        res_c1 = await nijika_mcp.nijika_concern_op(
            st,
            OWNER,
            op="upsert",
            origin="self",
            key="thought:card-pacing",
            title="周末签卡上架节奏可以错开晚高峰",
            view="最近周五晚上同款挂单扎堆，周六傍晚成交反而更稳",
            question="这批新到的签卡要不要留两张周六傍晚再挂",
            to_say="我先把两张高价签卡的草稿留在待发里，明晚看行情再挂",
        )
        assert res_c1["ok"] is True
        res_c2 = await nijika_mcp.nijika_concern_op(
            st,
            OWNER,
            op="upsert",
            origin="self",
            key="thought:sleep-winddown",
            title="深夜写完代码可以留十分钟听歌缓冲",
            view="连着三晚合上电脑就睡反而翻来覆去",
        )
        assert res_c2["ok"] is True

        async with pool.acquire() as conn:
            # 校验数据库内 to_say 为加密密文，读取时完整解密且无黑话/密文泄漏
            raw_to_say = await conn.fetchval("SELECT to_say FROM concerns WHERE key = 'thought:card-pacing'")
            assert raw_to_say.startswith("enc:v1:")
            opened = await heart.listing(conn, brain.sealer, ("open", "waiting"))
            by_key = {c["key"]: c for c in opened}
            assert by_key["thought:card-pacing"]["origin"] == "self"
            assert by_key["thought:card-pacing"]["to_say"] == "我先把两张高价签卡的草稿留在待发里，明晚看行情再挂"

            # 2) 构造台面快照（manifest_sealed 加密）、2 条待拍板 suggested 事项与 1 条 40 分钟前听歌记录
            manifest = {
                "mode": "deep_work",
                "lead_compass": {
                    "id": "lead-card-1",
                    "title": "拍板周末签卡分批上架",
                },
            }
            await conn.execute("UPDATE desk_state SET is_current = false WHERE is_current = true")
            await conn.execute(
                "INSERT INTO desk_state(version, is_current, mode, reason_note, actor, manifest_sealed, created_at) "
                "VALUES (99, true, 'deep_work', '下午专注时段', 'nijika', $1, $2)",
                brain.sealer.seal(json.dumps(manifest, ensure_ascii=False)),
                fixed_now - timedelta(minutes=20),
            )
            for idx in range(2):
                await butler_items.create(
                    conn,
                    brain.sealer,
                    run_id=None,
                    key=f"prop:{idx}",
                    mode="suggested",
                    kind="建议",
                    title=f"待拍板事项{idx}",
                    why="测试计数",
                    action={"type": "noop"},
                    status="open",
                )

            from hakoniwa import media_shadow_events
            await conn.execute(
                "INSERT INTO music_plays(owner, play_id, song_id, title, artist, reason, outcome, started_at, ended_at) "
                "VALUES ('owner', 'play-pulse-1', 'song-1', '光の中へ', '結束バンド', 'ended', 'finished', $1, $2)",
                fixed_now - timedelta(minutes=45),
                fixed_now - timedelta(minutes=41),
            )
            await media_shadow_events.emit_music_play(
                conn,
                play_id="play-pulse-1",
                song_id="song-1",
                title="光の中へ",
                artist="結束バンド",
                reason="ended",
                outcome="finished",
                started_at=fixed_now - timedelta(minutes=45),
                ended_at=fixed_now - timedelta(minutes=41),
                owner="owner",
                sealer=brain.sealer,
                actor="fixture",
            )

            pulse = await nijika_bridge._build_pulse_header(conn, brain.env(), now_dt=fixed_now)
            assert pulse.startswith("[实时脉搏] 2026-11-13（周五）16:05 JST · 傍晚")
            assert "台面：deep_work" in pulse
            assert "主位卡「拍板周末签卡分批上架」" in pulse
            assert "待拍板 2 项" in pulse
            assert "心事：活跃 2 条" in pulse
            assert "深夜写完代码可以留十分钟听歌缓冲" in pulse
            assert "周末签卡上架节奏可以错开晚高峰" in pulse
            assert "近2h听过：《光の中へ》 · 結束バンド" in pulse
            assert "enc:v1:" not in pulse and "gAAAAA" not in pulse

            # 超过 2 小时未听歌时不输出听歌段
            pulse_later = await nijika_bridge._build_pulse_header(
                conn, brain.env(), now_dt=fixed_now + timedelta(hours=3)
            )
            assert "2026-11-13（周五）19:05 JST · 夜晚" in pulse_later
            assert "近2h听过" not in pulse_later

            # 3) 处于外层事务中且真实 SQL 抛错（如除零错误、表缺失）时，SAVEPOINT 保护绝不污染外层事务
            class _RollbackProbe(Exception):
                pass

            try:
                async with conn.transaction():
                    assert await nijika_bridge._safe_pulse_query(conn, lambda: conn.fetchval("SELECT 1 / 0")) is None
                    await conn.execute("DROP TABLE music_plays")
                    # 切读 core events 纯事件投影后，即使移除 music_plays 脉搏仍可读到近 2h 听歌
                    after_drop_music = await nijika_bridge._build_pulse_header(conn, brain.env(), now_dt=fixed_now)
                    assert "近2h听过：《光の中へ》 · 結束バンド" in after_drop_music
                    await conn.execute("DROP TABLE events CASCADE")
                    degraded_pulse = await nijika_bridge._build_pulse_header(conn, brain.env(), now_dt=fixed_now)
                    assert "[实时脉搏] 2026-11-13（周五）16:05 JST · 傍晚" in degraded_pulse
                    assert "心事：活跃 2 条" in degraded_pulse
                    assert "近2h听过" not in degraded_pulse
                    # 验证外层事务依旧健康可用（未陷入 InFailedSQLTransactionError）
                    assert await conn.fetchval("SELECT 1") == 1
                    raise _RollbackProbe()
            except _RollbackProbe:
                pass
    finally:
        await brain.nenrin.aclose()


@pytest.mark.asyncio(loop_scope="session")
async def test_user_chat_claim_attaches_images_and_pulse_without_bloating_inbox_db(pool, clean, settings):
    """核验 user_chat 入队只存 attachment_ids（绝不把原图 base64 塞进 nijika_inbox），claim_task 时动态注入 images + pulse_header。"""
    import io
    from PIL import Image
    from hakoniwa import attachments

    model = FakeLLM([""])  # 纯无字画作视觉转录为空
    brain, _ = await make_brain(pool, settings, model)
    try:
        im = Image.new("RGB", (960, 640), (92, 168, 236))
        buf = io.BytesIO()
        im.save(buf, format="PNG")
        att = await attachments.ingest(pool, brain.sealer, brain, "owner", "纯插画无字卡面.png", buf.getvalue())
        assert att["preview"] == "[图片附件：画面无直接文字，请结合原图查看]"

        async with pool.acquire() as conn:
            await nijika_bridge.ensure_state_row(conn)
            await conn.execute("UPDATE nijika_bridge_state SET host='wsl-nijika', last_seen_at=now() WHERE id=1")
            chat_tid = await nijika_bridge.enqueue_chat(
                conn,
                brain.sealer,
                prompt="帮我看看这张插画构图怎么样",
                run_id=None,
                attachment_ids=[att["id"]],
                context={"job": "ask", "images": [{"b64": "MUST_NOT_BE_SAVED_IN_DB"}]},
            )
            bg_tid = await nijika_bridge.enqueue_task(
                conn,
                brain.sealer,
                task_kind="scheduled_job",
                job="desk",
                prompt="巡检台面",
                context={"attachments": [att["id"]]},
            )
            raw_payload = await conn.fetchval("SELECT payload FROM nijika_inbox WHERE id = $1", chat_tid)
            payload_obj = raw_payload if isinstance(raw_payload, dict) else json.loads(raw_payload)
            opened_payload = json.dumps(payload_obj, ensure_ascii=False)
            assert "MUST_NOT_BE_SAVED_IN_DB" not in opened_payload
            assert '"images"' not in opened_payload
            assert payload_obj["context"]["attachment_ids"] == [att["id"]]

        claimed_chat = await nijika_bridge.poll_and_claim(pool, brain.sealer, host="wsl-nijika", wait_sec=0, lane="chat")
        assert claimed_chat["task"] is not None
        c_ctx = claimed_chat["task"]["context"]
        assert c_ctx["attachment_ids"] == [att["id"]]
        assert c_ctx["pulse_header"].startswith("[实时脉搏]")
        assert len(c_ctx["images"]) == 1
        assert c_ctx["images"][0]["attachment_id"] == att["id"]
        assert c_ctx["images"][0]["filename"] == "纯插画无字卡面.png"
        assert c_ctx["images"][0]["mime"] == "image/jpeg"
        assert len(c_ctx["images"][0]["b64"]) > 100

        await nijika_bridge.complete_task(pool, brain.sealer, brain, {"task_id": chat_tid, "status": "done", "reply": "构图很稳"})

        # 非 user_chat 任务认领时同样带 pulse_header，但绝不附带多模态 images
        claimed_bg = await nijika_bridge.poll_and_claim(pool, brain.sealer, host="wsl-nijika", wait_sec=0, lane="bg")
        assert claimed_bg["task"] is not None and claimed_bg["task"]["task_id"] == bg_tid
        bg_ctx = claimed_bg["task"]["context"]
        assert bg_ctx["pulse_header"].startswith("[实时脉搏]")
        assert "images" not in bg_ctx
        await nijika_bridge.complete_task(pool, brain.sealer, brain, {"task_id": bg_tid, "status": "done", "reply": "已摆好"})
    finally:
        await brain.nenrin.aclose()


@pytest.mark.asyncio(loop_scope="session")
async def test_wsl_daemon_and_client_multimodal_signatures_local_image_cache_and_thought_flywheel():
    """核验 bridge_client 脱敏透传、daemon 本地存图权限/24h清理、[实时脉搏] 置顶与快慢准则、她的想法飞轮，以及 4 种 run_conversation 签名 100% 零 TypeError。"""
    import base64
    import importlib.util
    import io
    import os
    from pathlib import Path
    import stat
    import tempfile
    from PIL import Image

    root = Path(__file__).resolve().parents[1]
    daemon_spec = importlib.util.spec_from_file_location("nijika_hermes_daemon_mm", root / "deploy" / "runtime" / "nijika_hermes_daemon.py")
    client_spec = importlib.util.spec_from_file_location("nijika_bridge_client_mm", root / "deploy" / "runtime" / "nijika_bridge_client.py")
    assert daemon_spec and daemon_spec.loader and client_spec and client_spec.loader
    dmod = importlib.util.module_from_spec(daemon_spec)
    cmod = importlib.util.module_from_spec(client_spec)
    daemon_spec.loader.exec_module(dmod)
    client_spec.loader.exec_module(cmod)

    im = Image.new("RGB", (320, 240), (240, 128, 64))
    buf = io.BytesIO()
    im.save(buf, format="JPEG", quality=85)
    sample_b64 = base64.b64encode(buf.getvalue()).decode("ascii")
    raw_imgs = [{"attachment_id": "att-1", "filename": "签卡正面.jpg", "mime": "image/jpeg", "b64": sample_b64}]

    # 1) bridge_client 日志脱敏：绝不在日志结构中暴露原图 base64
    redacted = cmod.redact_context_for_log({"pulse_header": "[实时脉搏] 测试", "images": raw_imgs})
    assert sample_b64 not in json.dumps(redacted, ensure_ascii=False)
    assert "b64_len" in json.dumps(redacted, ensure_ascii=False)

    with tempfile.TemporaryDirectory(dir="/tmp") as td:
        img_dir = Path(td) / "nijika-chat-images"
        img_dir.mkdir(mode=0o755)
        stale_file = img_dir / "task-old-1.jpg"
        fresh_file = img_dir / "task-recent-1.jpg"
        stale_file.write_bytes(b"old")
        fresh_file.write_bytes(b"recent")
        now_ts = _time.time()
        os.utime(stale_file, (now_ts - 26 * 3600, now_ts - 26 * 3600))
        os.utime(fresh_file, (now_ts - 2 * 3600, now_ts - 2 * 3600))

        # 2) materialize_chat_images 强制修正目录权限 0700、新文件 0600，清理 >24h 旧图并保留近期图
        saved = dmod.materialize_chat_images(77, raw_imgs, image_dir=img_dir, now_ts=now_ts)
        assert len(saved) == 1
        out_p = Path(saved[0]["path"])
        assert out_p.name == "task-77-1.jpg" and out_p.is_file()
        assert stat.S_IMODE(img_dir.stat().st_mode) == 0o700
        assert stat.S_IMODE(out_p.stat().st_mode) == 0o600
        assert not stale_file.exists()
        assert fresh_file.exists()

        # 3) format_turn_prompt 顶部内联 [实时脉搏]、快慢自律准则、本地原图路径（绝不拼 base64），后台含「她的想法」飞轮与零黑话铁律
        chat_formatted = dmod.format_turn_prompt(
            kind="user_chat",
            job="ask",
            prompt="帮我看一眼这张卡品相",
            context={"pulse_header": "[实时脉搏] 2026-11-13（周五）16:05 JST · 傍晚｜台面：deep_work · 待拍板 0 项", "images": raw_imgs},
            saved_images=saved,
        )
        assert chat_formatted.startswith("[实时脉搏] 2026-11-13（周五）16:05 JST · 傍晚")
        assert "hakoniwa_nijika_t3" in chat_formatted and "hakoniwa_subconscious" in chat_formatted
        assert str(out_p) in chat_formatted
        assert sample_b64 not in chat_formatted

        ft_formatted = dmod.format_turn_prompt(
            kind="free_time",
            job="free_time",
            prompt="自由时间",
            context={"pulse_header": "[实时脉搏] 2026-11-13（周五）02:00 JST · 深夜"},
        )
        assert ft_formatted.startswith("[实时脉搏] 2026-11-13（周五）02:00 JST · 深夜")
        assert "后台回合" in ft_formatted

        # 4) 动态探测 4 种不同 AIAgent.run_conversation 签名，100% 不抛 TypeError
        # (a) 显式支持 images 参数的签名
        class ImagesParamAgent:
            model = "gemini-4-carbon-low"
            session_id = "s-img"
            def run_conversation(self, *, user_message: str, conversation_history: list, task_id: str, images=None):
                assert isinstance(user_message, str)
                assert images and images[0].startswith("data:image/jpeg;base64,")
                return {"final_response": "通过 images 参数看到原图", "messages": [*conversation_history, {"role": "user", "content": user_message}, {"role": "assistant", "content": "ok"}]}

        r_a = dmod.invoke_agent_conversation(
            ImagesParamAgent(), formatted_prompt=chat_formatted, turn_history=[], turn_task_id="s-img", saved_images=saved
        )
        assert r_a["final_response"] == "通过 images 参数看到原图"

        # (b) 显式支持 media 参数的签名
        class MediaParamAgent:
            model = "gemini-4-carbon-low"
            session_id = "s-med"
            def run_conversation(self, *, user_message: str, conversation_history: list, task_id: str, media=None):
                assert isinstance(user_message, str)
                assert media == [str(out_p)]
                return {"final_response": "通过 media 路径看到原图", "messages": []}

        r_b = dmod.invoke_agent_conversation(
            MediaParamAgent(), formatted_prompt=chat_formatted, turn_history=[], turn_task_id="s-med", saved_images=saved
        )
        assert r_b["final_response"] == "通过 media 路径看到原图"

        # (c) 接收 OpenAI 多模态 content parts 列表的标准 Hermes 签名（且验证 daemon.history 自动剥离大块 base64）
        class PartsCapableAgent:
            model = "gemini-4-carbon-low"
            session_id = "s-parts"
            stream_delta_callback = interim_assistant_callback = tool_start_callback = tool_complete_callback = None
            _persist_disabled = False
            seen_user_message = None
            seen_persist_msg = None
            def clear_interrupt(self) -> None:
                pass
            def run_conversation(self, *, user_message, conversation_history, task_id, persist_user_message=None):
                self.seen_user_message = user_message
                self.seen_persist_msg = persist_user_message
                assert isinstance(user_message, list)
                assert user_message[0]["type"] == "text"
                assert user_message[1]["type"] == "image_url"
                return {
                    "final_response": "直接看见了橙色卡片原图",
                    "messages": [*conversation_history, {"role": "user", "content": user_message}, {"role": "assistant", "content": "直接看见了橙色卡片原图"}],
                }

        class FakeBridgeHTTP:
            def __init__(self) -> None:
                self.calls: list[tuple[str, dict]] = []
            async def post_json(self, path: str, payload: dict, *, timeout: float = 15.0) -> dict:
                self.calls.append((path, payload))
                return {"ok": True, "cancel_requested": False}

        sock_path = Path(td) / "mm.sock"
        parts_agent = PartsCapableAgent()
        daemon = dmod.NijikaHermesDaemon(
            agent=parts_agent,
            bg_agent=None,
            session_db=None,
            initial_session_id="s-parts",
            initial_history=[],
            sock_path=sock_path,
            main_session_file=Path(td) / "main_mm.json",
            image_dir=img_dir,
            socket_group=None,
        )
        fake_http = FakeBridgeHTTP()
        bridge_cli = cmod.NijikaBridgeClient(http_client=fake_http, sock_path=sock_path, host="wsl-test")
        await daemon.start()
        try:
            sock_res = await bridge_cli.execute_task(
                {
                    "task_id": 501,
                    "run_id": 99,
                    "kind": "user_chat",
                    "job": "ask",
                    "prompt": "看看这张卡四角有没有白边",
                    "context": {"pulse_header": "[实时脉搏] 2026-11-13（周五）16:05 JST · 傍晚", "images": raw_imgs},
                }
            )
            assert sock_res["status"] == "done"
            assert sock_res["reply"] == "直接看见了橙色卡片原图"
            assert (img_dir / "task-501-1.jpg").is_file()
            assert isinstance(parts_agent.seen_persist_msg, str) and sample_b64 not in parts_agent.seen_persist_msg
            # 持久化内存历史已自动剥离 base64，只保留带本地原图路径的清爽文本
            hist_dump = json.dumps(daemon.history, ensure_ascii=False)
            assert sample_b64 not in hist_dump
            assert "task-501-1.jpg" in hist_dump
            # 回传给云端 /api/nijika/bridge/complete 的报文绝不包含原图 base64
            complete_calls = [p for path, p in fake_http.calls if path == "/api/nijika/bridge/complete"]
            assert len(complete_calls) == 1
            assert sample_b64 not in json.dumps(complete_calls[0], ensure_ascii=False)
            # Replay a tool round followed by a streaming answer through the real client.
            async def stream_probe(reader, writer):
                await reader.readline()
                for ev in [
                    {"event":"delta","text":"我去查一下"},
                    {"event":"tool_start","id":"probe","tool":"read_file"},
                    {"event":"tool_done","id":"probe","tool":"read_file","ok":True},
                    {"event":"delta","text":"已经"},
                    {"event":"delta","text":"核实。"},
                    {"event":"done","reply":"已经核实。","status":"done"},
                ]:
                    writer.write((json.dumps(ev)+"\n").encode()); await writer.drain()
                    await asyncio.sleep(0.03)
                writer.close()
            probe_path = Path(td)/"stream.sock"
            probe_server = await asyncio.start_unix_server(stream_probe, path=str(probe_path))
            probe_http = FakeBridgeHTTP()
            probe_client = cmod.NijikaBridgeClient(http_client=probe_http, sock_path=probe_path, host="test", delta_batch_sec=0.01)
            try:
                result = await probe_client.execute_task({"task_id":502,"run_id":100,"prompt":"核实"})
                updates=[p for path,p in probe_http.calls if path.endswith('/progress')]
                reset=next(i for i,p in enumerate(updates) if p.get('tool_start'))
                assert updates[reset]['partial_text']==''
                assert '我去查一下' not in ''.join(p.get('text_delta','') for p in updates[reset:])
                assert ''.join(p.get('text_delta','') for p in updates[reset:])=='已经核实。'
                assert result['reply']=='已经核实。'
            finally:
                probe_server.close(); await probe_server.wait_closed()

        finally:
            await daemon.close()

        # (d) 严格只接受纯字符串 user_message（传 list 抛 AttributeError）或极简单参数签名 -> 安全回退零 TypeError
        class StrictStringOnlyAgent:
            def run_conversation(self, *, user_message: str, conversation_history: list, task_id: str, persist_user_message=None):
                cleaned = user_message.strip()  # 若传入 list 会抛 AttributeError，验证安全回退为纯字符串
                return {"final_response": f"回退纯文本仍带路径:{'task-77-1.jpg' in cleaned}", "messages": []}

        class MinimalPositionalAgent:
            def run_conversation(self, prompt_only: str):
                return {"final_response": f"极简签名正常:{'task-77-1.jpg' in prompt_only.strip()}", "messages": []}

        r_d1 = dmod.invoke_agent_conversation(
            StrictStringOnlyAgent(), formatted_prompt=chat_formatted, turn_history=[], turn_task_id="s-str", saved_images=saved
        )
        assert r_d1["final_response"] == "回退纯文本仍带路径:True"

        r_d2 = dmod.invoke_agent_conversation(
            MinimalPositionalAgent(), formatted_prompt=chat_formatted, turn_history=[], turn_task_id="s-min", saved_images=saved
        )
        assert r_d2["final_response"] == "极简签名正常:True"



def test_tool_steps_read_as_plain_words_not_jargon_or_raw_output():
    """回归（2026-11-15 体验审查）：工具链摘要里出现「编排活态书桌与跨源卷宗」「处理记录 4 次」，
    展开明细直接露出 {"result": "{\\n \\"ok\\": true… 和 Error executing tool hakoniwa_list: …。"""
    from hakoniwa import nijika_bridge as b
    assert b.resolve_tool_label("mcp__alife__hakoniwa_nijika_desk") == "看台面"
    assert b.resolve_tool_label("mcp__alife__hakoniwa_list") == "查记录"
    assert b.resolve_tool_label("mcp__nenrin__search_facts") == "翻共同记忆"
    assert b.human_tool_summary('{"result": "{\\n  \\"ok\\": true, \\"version\\": 20') == ""
    assert b.human_tool_summary("Error executing tool hakoniwa_list: 没有 schedule 这个集合") == "没有 schedule 这个集合"
    assert b.human_tool_summary("3 条") == "3 条"


@pytest.mark.asyncio(loop_scope="session")
async def test_complete_task_keeps_10k_reply_and_technical_terms_intact(pool, clean, settings):
    """W1-5：10,000 字长回复与含路径/下划线标识符的技术回答落库原样保留，不再被 6000 字截断或 scrub_jargon 篡改。"""
    from hakoniwa.seal import Sealer
    sealer = Sealer(settings.seal_key.get_secret_value())
    async with pool.acquire() as c:
        rid = await c.fetchval(
            "INSERT INTO butler_runs(job, trigger, model, status, input) VALUES ('ask','owner','bridge','running',$1) RETURNING id",
            sealer.seal("请完整分析"),
        )
        tid = await nijika_bridge.enqueue_task(c, sealer, task_kind="user_chat", prompt="请完整分析", run_id=rid)
    long_body = "定位在 hakoniwa/nijika_bridge.py 的 complete_task 与 user_id_map，详情：" + ("完整分析段落。" * 1500)
    assert len(long_body) > 10000
    await nijika_bridge.complete_task(
        pool,
        sealer,
        None,
        {"task_id": tid, "run_id": rid, "status": "done", "reply": long_body},
    )
    async with pool.acquire() as c:
        saved_summary = sealer.open(await c.fetchval("SELECT summary FROM butler_runs WHERE id=$1", rid))
        saved_reply = sealer.open(await c.fetchval("SELECT reply FROM nijika_inbox WHERE id=$1", tid))
    assert saved_summary == long_body
    assert saved_reply == long_body
    assert "hakoniwa/nijika_bridge.py" in saved_summary and "user_id_map" in saved_summary
    assert "内部项目" not in saved_summary and "相关路径" not in saved_summary


@pytest.mark.asyncio(loop_scope="session")
async def test_live_pulse_surfaces_mail_needs_reauth(pool, clean, settings):
    """回归（2026-11-23）：主邮箱授权失效后实时脉搏必须显式透出，避免静默失明。"""
    from types import SimpleNamespace
    from hakoniwa.seal import Sealer
    sealer = Sealer(settings.seal_key.get_secret_value())
    async with pool.acquire() as c:
        await c.execute(
            "INSERT INTO mail_accounts(email, refresh_token, scope, connected_by, needs_reauth, last_error) "
            "VALUES ('broken@example.com', $1, 'gmail.readonly', 'owner', true, 'invalid_grant')",
            sealer.seal("rt"),
        )
        pulse = await nijika_bridge._build_pulse_header(c, SimpleNamespace(sealer=sealer))
    assert "数据断连：邮箱需重新授权（broken@example.com）" in pulse


@pytest.mark.asyncio(loop_scope="session")
async def test_owner_chat_detaches_invalid_parent_thread_instead_of_failing(pool, clean, settings):
    """回归（2026-11-23）：本人续聊若历史父轮次丢失或属于主动发言，自动脱钩起新链，不再连报「接着问的那一轮不存在」。"""
    from datetime import date, datetime, timezone
    from hakoniwa import chat_bridge_runtime
    from hakoniwa.nenrin import NenrinClient
    from hakoniwa.seal import Sealer
    sealer = Sealer(settings.seal_key.get_secret_value())
    async with pool.acquire() as c:
        await c.execute("UPDATE nijika_bridge_state SET last_seen_at = now() WHERE id = 1")
        bg_rid = await c.fetchval(
            "INSERT INTO butler_runs(job, trigger, model, status, input) VALUES ('routine','schedule','bridge','done',$1) RETURNING id",
            sealer.seal("主动提醒"),
        )
    brain = chat_bridge_runtime.ChatBridgeRuntime(
        pool, sealer, NenrinClient(settings), None, settings,
        today_fn=lambda: date(2026, 11, 23),
        now_fn=lambda: datetime(2026, 11, 23, 21, 0, tzinfo=timezone.utc),
    )
    # 1) 本人接着一个非对话型父轮次（或不存在的父轮次）发话：不抛错，自动脱钩成新链
    rid1 = await brain.start("ask", "owner", "这个我已经解决了", thread_id=bg_rid)
    rid2 = await brain.start("ask", "owner", "再试一次", thread_id=999999)
    async with pool.acquire() as c:
        assert await c.fetchval("SELECT thread_id FROM butler_runs WHERE id=$1", rid1) is None
        assert await c.fetchval("SELECT thread_id FROM butler_runs WHERE id=$1", rid2) is None
    # 2) 非 owner 调用方仍受严格校验保护
    with pytest.raises(ValueError, match="接着问的那一轮不存在"):
        await brain.start("ask", "key:alice", "外部通道", thread_id=999999)


@pytest.mark.asyncio(loop_scope="session")
async def test_chat_claim_skips_running_conversation_and_preserves_fifo(pool, clean, settings):
    from hakoniwa.seal import Sealer

    seal = Sealer(settings.seal_key.get_secret_value())
    async with pool.acquire() as conn:
        async def send(thread, root):
            return await nijika_bridge.enqueue_task(conn, seal, task_kind="user_chat", prompt="验收",
                sender="owner", context={"chat_thread_id": thread, "conversation_root": root})
        a1 = await send(20, 1)
        a2 = await send(20, 2)
        b1 = await send(21, 3)
    first, other = await asyncio.gather(*(nijika_bridge._claim_one(pool, seal, lane="chat") for _ in range(2)))
    assert {first["task_id"], other["task_id"]} == {a1, b1}
    assert await nijika_bridge._claim_one(pool, seal, lane="chat") is None
    await pool.execute("UPDATE nijika_inbox SET bridge_status='done' WHERE id=$1", a1)
    assert (await nijika_bridge._claim_one(pool, seal, lane="chat"))["task_id"] == a2


@pytest.mark.asyncio
@pytest.mark.parametrize("same_thread_page", [False, True])
async def test_parallel_hermes_chats_have_private_agents_and_histories(tmp_path, same_thread_page):
    import importlib.util
    import threading
    from pathlib import Path

    source = Path(__file__).resolve().parents[1] / "deploy/runtime/nijika_hermes_daemon.py"
    spec = importlib.util.spec_from_file_location("parallel_daemon", source)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    entered, resume = threading.Event(), threading.Event()
    histories = {}

    class Agent:
        model = "test"
        def __init__(self, sid):
            self.session_id = sid

        def run_conversation(self, *, user_message, conversation_history, task_id, **kwargs):
            if "long-marker" in user_message:
                entered.set()
                assert resume.wait(10)
            histories[task_id] = list(conversation_history)
            return {"final_response": "ok", "messages": list(conversation_history) + [
                {"role": "user", "content": user_message}, {"role": "assistant", "content": "ok"}]}

    class Writer:
        def __init__(self):
            self.events = []

        def write(self, data):
            self.events.append(json.loads(data))

        async def drain(self):
            pass

    daemon = mod.NijikaHermesDaemon(agent=Agent("primary"), session_db=None, initial_session_id="primary",
                                    main_session_file=tmp_path / "main.json", chat_agent_factory=Agent)
    async def ask(tid, thread, prompt, main=False):
        writer = Writer()
        await daemon._handle_run_turn(writer, {"kind": "user_chat", "task_id": tid, "run_id": tid,
            "context": {"conversation_root": thread, "chat_thread_id": 1 if same_thread_page else thread,
                        "main_thread": main or same_thread_page,
                        **({"chat_scope": {"area": "workshop"}} if same_thread_page and not main else {})},
            "prompt": prompt, "user_text_length": len(prompt)})
        done = writer.events[-1]
        assert done["status"] == "done"
        return done["session_id"]

    long = asyncio.create_task(ask(11, 1, "long-marker", main=True))
    try:
        assert await asyncio.to_thread(entered.wait, 3)
        side_sid = await asyncio.wait_for(ask(12, 2, "side-marker"), 3)
        assert not long.done()
        assert not histories[side_sid]
        assert await ask(13, 2, "followup") == side_sid
        assert "side-marker" in str(histories[side_sid])
        assert "long-marker" not in str(histories[side_sid])
    finally:
        resume.set()
        main_sid = await long
    assert main_sid != side_sid
    assert daemon.current_sid == main_sid
    assert "side-marker" not in str(daemon.history)


@pytest.mark.asyncio(loop_scope="session")
async def test_complete_task_day_close_refreezes_yesterday_at_jst_midnight(pool, clean, settings, caplog):
    """回归（2026-11-25）：东京 00:32 JST 完成昨日 day_close 时，真实 Brain 仅带 now_fn（且即使返回 UTC），仍正确重封昨日日页生成 v2。"""
    import logging
    from datetime import date, datetime, timezone
    from hakoniwa import chat_bridge_runtime, day_page, domains
    from hakoniwa.seal import Sealer

    sealer = Sealer(settings.seal_key.get_secret_value())
    yday = date(2026, 11, 24)
    utc_0010 = datetime(2026, 11, 24, 15, 10, 4, tzinfo=timezone.utc)    # 2026-11-25 00:10:04 JST
    utc_0032 = datetime(2026, 11, 24, 15, 32, 23, tzinfo=timezone.utc)   # 2026-11-25 00:32:23 JST

    # 先模拟 00:10 JST 定时扫生成 v1（尚无日记与经历）
    async with pool.acquire() as c:
        v1 = await day_page.freeze(c, sealer, settings, yday, now=utc_0010)
        assert v1 == {"date": "2026-11-24", "version": 1, "changed": True}
        # 再模拟 00:30-00:32 JST day_close 落库日记与 3 条经历
        await domains.create(
            c, domains.COLLECTIONS["journal"],
            {"on_date": yday.isoformat(), "body": "昨日聊天日记已落库", "tags": "聊天"},
            sealer, "nijika", "daytalk:2026-11-24",
        )
        for idx in range(1, 4):
            await domains.create(
                c, domains.COLLECTIONS["life_events"],
                {"on_date": yday.isoformat(), "title": f"昨日经历#{idx}", "kind": "生活"},
                sealer, "nijika", "day_close",
            )
        tid = await c.fetchval(
            """INSERT INTO nijika_inbox(sender, task_kind, job, content, payload, bridge_status)
               VALUES ('schedule', 'scheduled_job', 'day_close', $1, $2::jsonb, 'claimed') RETURNING id""",
            sealer.seal("日终收尾"),
            json.dumps({"context": {"job": "day_close", "slot": yday.isoformat()}}),
        )

    # 使用真实 ChatBridgeRuntime（只有 now_fn，没有 now），且故意返回 UTC 时刻验证双重根因
    brain = chat_bridge_runtime.ChatBridgeRuntime(
        pool, sealer, None, None, settings,
        today_fn=lambda: date(2026, 11, 25),
        now_fn=lambda: utc_0032,
    )
    assert not hasattr(brain, "now")

    with caplog.at_level(logging.WARNING, logger="hakoniwa.nijika_bridge"):
        out = await nijika_bridge.complete_task(
            pool, sealer, brain,
            {"task_id": tid, "status": "done", "reply": "昨天的聊天日记和三笔经历已经放进箱庭了"},
        )
    assert out["ok"] is True
    assert "day_page.freeze after day_close failed" not in caplog.text

    async with pool.acquire() as c:
        latest = await day_page.latest(c, sealer, yday)
        assert latest is not None
        assert latest["version"] == 2 and latest["versions"] == 2
        assert latest["counts"]["journal"] == 1
        assert latest["counts"]["events"] == 3
        assert any("昨日聊天日记已落库" in j["body"] for j in latest["page"]["journal"])


@pytest.mark.asyncio(loop_scope="session")
async def test_agent_note_trust_uses_authenticated_principal(pool, clean, settings, monkeypatch):
    from types import SimpleNamespace
    from hakoniwa import mcp_tools, nijika_mcp
    from hakoniwa.auth import Principal
    from hakoniwa.seal import Sealer

    st = SimpleNamespace(pool=pool, sealer=Sealer(settings.seal_key.get_secret_value()))

    async def read_as_active(conn, task_id):
        monkeypatch.setattr(nijika_bridge, "current_mcp_turn_meta", lambda: {"task_id": task_id})
        return await mcp_tools._active_turn_wake(conn)

    for kind, scopes, trusted in (
        ("owner", set(), True),
        ("key", {"write", "sealed"}, True),
        ("key", {"nijika"}, True),
        ("key", {"write"}, False),
    ):
        who = Principal(kind, "agent", frozenset(scopes))
        result = await nijika_mcp.note_to_nijika_op(st, who, sender="antigravity-t3", content="本地测试完成。")
        async with pool.acquire() as c:
            ctx = await c.fetchval("SELECT payload->'context' FROM nijika_inbox WHERE id=$1", result["task_id"])
            assert (await read_as_active(c, result["task_id"]))["trusted_input"] is trusted
        assert ctx["_caller_scopes"] == sorted(scopes)
        assert ctx["wake"]["trusted_input"] is trusted

    owner = Principal("owner", "test")
    for source in ("mail", "web"):
        assert nijika_bridge.build_wake_spec("agent_note", caller=owner, context={"source": source})["trusted_input"] is False
    # 来源身份由 MCP 入口传入，任务上下文自己的声明无法提供该身份。
    assert nijika_bridge.build_wake_spec(
        "agent_note", sender="external", context={"actor": "key:external", "_caller_scopes": ["write", "sealed"]},
    )["trusted_input"] is False

    async with pool.acquire() as conn:
        for source, principal in (("mail", owner), ("note", Principal("key", "external", frozenset({"write"})))):
            task_id = await nijika_bridge.enqueue_task(
                conn, st.sealer, task_kind="agent_note", sender="external", prompt="本地权限断言",
                context={"source": source, "wake": {"trusted_input": True}}, caller=principal,
            )
            wake = await conn.fetchval("SELECT payload #> '{context,wake}' FROM nijika_inbox WHERE id=$1", task_id)
            assert wake["trusted_input"] is False
            assert (await read_as_active(conn, task_id))["trusted_input"] is False
        await conn.execute("UPDATE nijika_inbox SET payload = '{}'::jsonb WHERE id=$1", task_id)
        assert (await read_as_active(conn, task_id))["trusted_input"] is False


@pytest.mark.asyncio(loop_scope="session")
async def test_claim_obtains_persona_and_shared_facts_only_from_installed_thread(pool, clean, settings):
    from hakoniwa.seal import Sealer

    sealer = Sealer(settings.seal_key.get_secret_value())
    async with pool.acquire() as conn:
        await nijika_bridge.enqueue_task(conn, sealer, task_kind="user_chat", prompt="普通消息",
            context={"persona_card": {"name": "旧客户端显示标签"}, "shared_facts": [{"text": "旧显示材料"}]})
    task = await nijika_bridge.claim_task(pool, sealer, host="accept", lane="chat")
    assert task is not None
    assert "persona_card" not in task["context"]
    assert "shared_facts" not in task["context"]


@pytest.mark.asyncio
async def test_text_role_reply_skips_host_attachment_collectors(tmp_path, monkeypatch):
    from deploy.runtime import nijika_hermes_daemon as runtime

    class Agent:
        model = "test"
        session_id = "test"

        def run_conversation(self, **kwargs):
            return {"final_response": "今天读书。", "messages": []}

    class Writer:
        def write(self, data):
            self.event = json.loads(data)

        async def drain(self):
            pass

    seen = []
    for name in ("collect_reply_images", "collect_reply_files"):
        monkeypatch.setattr(runtime, name, lambda *a, **kw: seen.append(1) or [])
    daemon = runtime.NijikaHermesDaemon(agent=Agent(), session_db=None, initial_session_id="primary",
                                       main_session_file=tmp_path / "main.json",
                                       persona_agent_factory=lambda *_, **__: Agent())
    writer = Writer()
    await daemon._handle_run_turn(writer, {"kind":"user_chat", "task_id":1, "run_id":1, "prompt":"打个招呼",
        "context":{"persona_card":{"id":"card_" + "9"*24, "name":"栞"}, "chat_thread_id":4}})
    assert writer.event["status"] == "done" and writer.event["reply"] == "今天读书。"
    assert writer.event["reply_files"] == writer.event["reply_images"] == []
    assert not seen
