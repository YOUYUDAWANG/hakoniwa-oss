"""MCP 工具：要 hk_ key，封存工具要 sealed，log_interaction 找不到人就新建，log_goal 按标题找目标。"""

from __future__ import annotations

import json

import httpx
import pytest
from starlette.testclient import TestClient

from hakoniwa import nenrin, server
from hakoniwa.auth import create_key

from fakes import FakeNenrin


def call(tc, key, tool, args):
    body = {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": tool, "arguments": args}}
    h = {"Accept": "application/json, text/event-stream", "Content-Type": "application/json"}
    if key:
        h["Authorization"] = f"Bearer {key}"
    r = tc.post("/mcp", json=body, headers=h)
    if r.status_code != 200:
        return r.status_code, None
    res = r.json().get("result", {})
    text = "".join(c.get("text", "") for c in res.get("content", []))
    return ("error", text) if res.get("isError") else ("ok", res.get("structuredContent") or json.loads(text))


@pytest.mark.asyncio(loop_scope="session")
async def test_mcp_tools(pool, clean, settings, monkeypatch):
    fake = FakeNenrin()
    real = nenrin.NenrinClient
    monkeypatch.setattr(server, "NenrinClient", lambda s: real(s, transport=httpx.MockTransport(fake.handler)))
    async with pool.acquire() as c:
        reader = await create_key(c, "reader", ["read"])
        aris = await create_key(c, "aris", ["read", "write", "sealed"])
    with TestClient(server.build_app(settings)) as tc:
        assert call(tc, None, "hakoniwa_schema", {})[0] == 401
        st, out = call(tc, reader, "hakoniwa_schema", {})
        assert st == "ok" and {c["name"] for c in out["collections"]} == {"goals", "goal_logs", "life_events", "quotas", "excerpts"}
        st, err = call(tc, reader, "log_interaction", {"person": "肥", "summary": "一起打麻将"})
        assert st == "error" and "sealed" in err
        st, out = call(tc, aris, "log_interaction", {"person": "肥", "summary": "一起打麻将", "kind": "见面"})
        assert st == "ok" and out["new_person"] is True
        st, out2 = call(tc, aris, "log_interaction", {"person": "肥", "summary": "又打了一次"})
        assert out2["new_person"] is False and out2["person_id"] == out["person_id"]
        st, err = call(tc, aris, "log_goal", {"goal": "日语", "note": "背了 50 个词"})
        assert st == "error" and "没找到" in err
        call(tc, aris, "hakoniwa_add", {"collection": "goals", "data": {"title": "日语 N1"}})
        st, out = call(tc, aris, "log_goal", {"goal": "日语", "note": "背了 50 个词", "amount": 30, "unit": "分钟"})
        assert st == "ok" and out["item"]["amount"] == 30
        st, out = call(tc, aris, "hakoniwa_digest", {"kind": "people"})
        assert st == "ok" and out["people"][0]["name"] == "肥"
        st, out = call(tc, aris, "hakoniwa_list", {"collection": "interactions", "limit": 10})
        assert [i["summary"] for i in out["items"]] == ["又打了一次", "一起打麻将"]
        # 2026-11-23 Wave G：旧 alife_* 工具别名已退役，只保留主工具名 hakoniwa_*
        st_a, out_a = call(tc, reader, "alife_schema", {})
        assert st_a == "error" and "Unknown tool" in str(out_a)
        st_ht, out_ht = call(tc, aris, "hakoniwa_trajectory", {})
        assert st_ht == "ok" and out_ht["summary"]["active_goals"] == 1 and out_ht["summary"]["interactions"] == 2
    async with pool.acquire() as c:
        assert await c.fetchval("SELECT count(*) FROM audit_log WHERE actor='key:aris' AND action LIKE 'mcp:%'") >= 5


@pytest.mark.asyncio(loop_scope="session")
async def test_hakoniwa_and_alife_seven_new_tools_parity(pool, clean, settings, monkeypatch):
    """核验补齐的 7 个 hakoniwa_* 工具与保留的 12 个 alife_* 兼容别名 schema 一致且行为一致。"""
    from datetime import datetime, timedelta, timezone

    from hakoniwa import inventory as inv, mcp_tools

    assert mcp_tools.mcp.name == "hakoniwa"
    assert "个人系统「箱庭」（Hakoniwa）" in mcp_tools.INSTRUCTIONS
    assert "hakoniwa_add / hakoniwa_list / hakoniwa_update" in mcp_tools.INSTRUCTIONS

    tools = await mcp_tools.mcp.list_tools()
    by_name = {t.name: t for t in tools}
    expected_suffixes = {
        "recall", "source", "send", "letters",  # 私人助手专用，普通钥匙不可见
        "schema", "add", "list", "update", "digest",
        "secrets", "pulse", "trajectory", "goal_steps",
        "person_dossier", "nijika_inbox", "nijika_making",
        "nijika_context", "nijika_note", "nijika_concern", "nijika_portrait",
        "nijika_action", "nijika_dispatch", "nijika_brief", "nijika_music",
        "nijika_cinema",
        "nijika_space",  # 2026-11-16 看图/放映厅操纵（对齐 music 会话）
        "nijika_drive",  # 2026-11-23 多账号谷歌云盘远程 OAuth 授权与跨账号只读转存
        "nijika_books",  # 2026-11-29 电子书 Z-Library 搜索下载与微信读书推送
        "nijika_insight", "note_to_nijika",
        "nijika_desk", "nijika_wish", "nijika_stage", "nijika_sanctuary",
        "nijika_alice",   # 2026-11-22 虹夏找爱丽丝说话
        "nijika_collab_letter",   # 2026-12-06 虹夏给点名协作者留短话（默认关闭）
        "nijika_inner",   # 2026-11-22 她自己的心情、日记和对他的看法
        "nijika_growth",  # 2026-11-22 成长回路：经验用没用上、规矩、二选一
        "nijika_recall",
        "chat_interact",  # 2026-11-24 对话内互动卡（选择框 / 零知识密钥 / 快捷回复 / 拍板弹窗）
        "atelier",   # 2026-11-16 画桌（别的 agent 起草、看作品）
        "nijika_t3",  # 2026-11-26 工坊（T3 编码工作台）同看接手与双向协同
        "subconscious",  # 2026-11-26 Talker → Reasoner 潜意识异步查办
        "tool_artifact",  # 2026-12-05 Wave 4 MCP 超长输出加密外置按需复读
        "relayed_consent",  # 2026-12-11 具名转达授权链（核验/留痕/主对话一键确认）
        "task",  # 2026-12-18 Hakoniwa 2.0 Slice 1 主对话 + 独立任务次对话
        "resources",  # 2026-12-19 个人统一资源目录（L0/L1 真源 + 自动发现 + 本机镜像）
    }
    assert not {n for n in by_name if n.startswith("alife_")}
    assert {n.removeprefix("hakoniwa_") for n in by_name if n.startswith("hakoniwa_")} == expected_suffixes

    fake = FakeNenrin()
    real = nenrin.NenrinClient
    monkeypatch.setattr(server, "NenrinClient", lambda s: real(s, transport=httpx.MockTransport(fake.handler)))

    async with pool.acquire() as c:
        trusted = await create_key(c, "parity-trusted", ["read", "write", "sealed"])
        niji_ro = await create_key(c, "nijika-home-ro", ["read", "sealed"])
        niji_out = await create_key(c, "nijika-home-out", ["write", "nijika"])
        await inv.ingest(c, {
            "source": "oci",
            "via": "本机",
            "collected_at": (datetime.now(timezone.utc) - timedelta(minutes=5)).isoformat(),
            "partitions": {p: {"ok": True} for p in inv.PARTS["linux"]},
            "items": inv.parse_secrets(["~/services/hakoniwa/.env|600|1794172677|HAKONIWA_DATABASE_URL"]),
        })

    with TestClient(server.build_app(settings)) as tc:
        # 1) hakoniwa_secrets
        st1, sec_hk = call(tc, trusted, "hakoniwa_secrets", {"owner": "hakoniwa"})
        assert st1 == "ok" and sec_hk["total"] == 1

        # 2) hakoniwa_goal_steps
        call(tc, trusted, "hakoniwa_add", {"collection": "goals", "data": {"title": "完成箱庭正名"}})
        st_add, gs_add = call(tc, trusted, "hakoniwa_goal_steps", {
            "goal": "箱庭正名",
            "action": "add",
            "steps": [{"title": "补齐 MCP 工具"}, {"title": "更新展示文案"}],
        })
        assert st_add == "ok" and len(gs_add["created"]) == 2
        st_l1, gs_hk = call(tc, trusted, "hakoniwa_goal_steps", {"goal": "箱庭正名", "action": "list"})
        assert st_l1 == "ok" and len(gs_hk["steps"]) == 2

        # 3) hakoniwa_person_dossier
        call(tc, trusted, "log_interaction", {"person": "山田凉", "summary": "排练贝斯", "kind": "见面"})
        st_d1, dos_hk = call(tc, trusted, "hakoniwa_person_dossier", {"person": "山田凉"})
        assert st_d1 == "ok" and dos_hk["person"]["name"] == "山田凉"

        # 4) hakoniwa_pulse & 5) hakoniwa_trajectory
        st_p1, pls_hk = call(tc, trusted, "hakoniwa_pulse", {})
        assert st_p1 == "ok" and "today" in pls_hk
        st_t1, trj_hk = call(tc, trusted, "hakoniwa_trajectory", {})
        assert st_t1 == "ok" and "summary" in trj_hk

        # 6) hakoniwa_nijika_inbox
        st_i1, inb_hk = call(tc, niji_ro, "hakoniwa_nijika_inbox", {"action": "poll"})
        assert st_i1 == "ok" and inb_hk["items"] == []

        # 7) hakoniwa_nijika_making（同一 slug 幂等更新同一行）
        mk_args = {
            "slug": "making:hakoniwa-parity-20261111",
            "title": "箱庭工具对齐小记",
            "body": "## 小记\n\n- 已核对 7 个新增 MCP 工具。",
            "on_date": "2026-11-11",
            "kind": "自由时间制物",
        }
        st_m1, mk_hk = call(tc, niji_out, "hakoniwa_nijika_making", mk_args)
        st_m2, mk_hk2 = call(tc, niji_out, "hakoniwa_nijika_making", mk_args)
        assert st_m1 == "ok" and st_m2 == "ok"
        assert mk_hk["created"] is True and mk_hk2["created"] is False and mk_hk["id"] == mk_hk2["id"]


@pytest.mark.asyncio(loop_scope="session")
async def test_alife_secrets_needs_sealed_and_gives_locations_only(pool, clean, settings):
    """密钥清单只给有 sealed 作用域的 key；给的是位置，按服务名能筛。"""
    from datetime import datetime, timedelta, timezone

    from hakoniwa import inventory as inv
    from hakoniwa.auth import create_key
    async with pool.acquire() as c:
        reader = await create_key(c, "sec-reader", ["read"])
        trusted = await create_key(c, "sec-trusted", ["read", "sealed"])
        await inv.ingest(c, {"source": "oci", "via": "本机", "collected_at": (datetime.now(timezone.utc) - timedelta(minutes=5)).isoformat(),
                             "partitions": {p: {"ok": True} for p in inv.PARTS["linux"]},
                             "items": inv.parse_secrets(["~/services/nenrin/.env|600|1794172677|NENRIN_API_KEY", "~/services/app/.env|644|1794172677|"])})
    with TestClient(server.build_app(settings)) as tc:
        st, out = call(tc, reader, "hakoniwa_secrets", {})
        assert st == "error" and "sealed" in str(out)
        st, out = call(tc, trusted, "hakoniwa_secrets", {"owner": "nenrin"})
        assert st == "ok" and out["total"] == 1 and out["items"][0] == {"machine": "oci", "name": "nenrin/.env", "at": "~/services/nenrin/.env", "owner": "nenrin",
                                                                        "type": "env", "mode": "600", "modified": "2026-11-08", "vars": ["NENRIN_API_KEY"]}
        st, out = call(tc, trusted, "hakoniwa_secrets", {"machine": "nowhere"})
        assert st == "error"
        st, out = call(tc, trusted, "hakoniwa_secrets", {})
        assert st == "ok" and out["loose"] == [{"machine": "oci", "at": "~/services/app/.env", "mode": "644"}]
