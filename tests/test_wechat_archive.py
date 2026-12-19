"""微信历史聊天封存归档与按需检索测试（全合成样本，不含真实隐私）。"""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest
from starlette.testclient import TestClient

from hakoniwa import data_sources, nijika_mcp, sense_distill, server, wechat_archive
from hakoniwa.auth import Principal, create_key
from hakoniwa.seal import Sealer


def _make_sample_chats() -> list[dict]:
    t0 = datetime(2025, 6, 15, 1, 0, tzinfo=timezone.utc)  # JST 10:00
    return [
        {
            "talker_id": "wxid_synth_advisor",
            "chat_type": "dm",
            "display_name": "小林教授",
            "remark": "毕业论文指导老师",
            "messages": [
                {"server_id": "1", "create_time": int(t0.timestamp()), "is_send": False, "sender_name": "小林教授", "msg_type": 1, "content": "合成消息：下周三开题报告的实验误差表记得补齐。"},
                {"server_id": "2", "create_time": int((t0 + timedelta(minutes=5)).timestamp()), "is_send": True, "sender_name": "我", "msg_type": 1, "content": "收到，我周二晚上把折线图发您核对。"},
                # 间隔 45 分钟，应切成第 2 段
                {"server_id": "3", "create_time": int((t0 + timedelta(minutes=50)).timestamp()), "is_send": False, "sender_name": "小林教授", "msg_type": 1, "content": "合成消息：另外下个月去京都参加学术会议的差旅表也一起带过来。"},
                # 间隔 40 分钟，仅图片占位符的段落应过滤
                {"server_id": "4", "create_time": int((t0 + timedelta(minutes=95)).timestamp()), "is_send": False, "sender_name": "小林教授", "msg_type": 3, "content": "[图片]"},
            ],
        },
        {
            "talker_id": "10086@chatroom",
            "chat_type": "group",
            "display_name": "合成课题群",
            "remark": "",
            "messages": [
                {"server_id": "10", "create_time": int((t0 + timedelta(days=5)).timestamp()), "is_send": False, "sender_name": "佐藤", "msg_type": 1, "content": "合成消息：周五组会改到三号楼204。"},
                {"server_id": "11", "create_time": int((t0 + timedelta(days=5, minutes=2)).timestamp()), "is_send": True, "sender_name": "我", "msg_type": 1, "content": "好的，收到。"},
            ],
        },
    ]


def test_chunk_messages_splits_gap_chars_and_filters_noise():
    base = datetime(2025, 5, 1, 0, 0, tzinfo=timezone.utc)
    msgs = [
        {"server_id": "1", "create_time": int(base.timestamp()), "is_send": False, "sender_name": "甲", "msg_type": 1, "content": "第一句：" + ("甲" * 80)},
        {"server_id": "2", "create_time": int((base + timedelta(minutes=3)).timestamp()), "is_send": True, "sender_name": "我", "msg_type": 1, "content": "第二句：" + ("乙" * 80)},
        # 超 30 分钟间隔切分
        {"server_id": "3", "create_time": int((base + timedelta(minutes=45)).timestamp()), "is_send": False, "sender_name": "甲", "msg_type": 1, "content": "隔了四十五分钟的新话题"},
        # 纯噪声和系统消息过滤
        {"server_id": "4", "create_time": int((base + timedelta(minutes=90)).timestamp()), "is_send": False, "sender_name": "系统", "msg_type": 10000, "content": "撤回了一条消息"},
        {"server_id": "5", "create_time": int((base + timedelta(minutes=91)).timestamp()), "is_send": False, "sender_name": "甲", "msg_type": 47, "content": "[表情]"},
    ]
    blocks = wechat_archive.chunk_messages("wxid_u1", msgs, max_chars=120)
    assert len(blocks) == 3
    assert blocks[0]["my_msg_count"] == 0 and "甲：" in blocks[0]["transcript"]
    assert blocks[1]["my_msg_count"] == 1 and "我：" in blocks[1]["transcript"]
    assert "新话题" in blocks[2]["transcript"]
    # 确定性 session_key
    blocks2 = wechat_archive.chunk_messages("wxid_u1", msgs, max_chars=120)
    assert [b["session_key"] for b in blocks] == [b["session_key"] for b in blocks2]


def test_parse_export_path_three_formats(tmp_path: Path):
    # 1) export_for_hakoniwa 标准格式
    f1 = tmp_path / "std.json"
    f1.write_text(json.dumps({
        "talker_id": "wxid_std", "chat_type": "dm", "display_name": "标准友人", "remark": "好友备注",
        "messages": [{"create_time": 1750000000, "is_send": True, "sender_name": "我", "msg_type": 1, "content": "你好"}],
    }, ensure_ascii=False), encoding="utf-8")
    # 2) wechat-export-macos 原始 chat.json
    sub = tmp_path / "原始导出友人"
    sub.mkdir()
    (sub / "chat.json").write_text(json.dumps([
        {"timestamp": 1750000100, "sender": "原始友人", "type": 1, "content": "周末见"},
        {"timestamp": 1750000200, "sender": "我", "type": 1, "content": "没问题"},
    ], ensure_ascii=False), encoding="utf-8")
    # 3) WeFlow / ChatLab 格式
    (tmp_path / "weflow.json").write_text(json.dumps({
        "session": {"wxid": "wxid_wf", "nickname": "WeFlow群", "type": "group"},
        "messages": [{"createTime": 1750000300, "accountName": "群友A", "isSend": 0, "content": "讨论一下"}],
    }, ensure_ascii=False), encoding="utf-8")
    # 应忽略 all_keys.json
    (tmp_path / "all_keys.json").write_text('{"contact/contact.db": {"enc_key": "00"}}', encoding="utf-8")

    parsed = wechat_archive.parse_export_path(tmp_path)
    by_name = {c["display_name"]: c for c in parsed}
    assert set(by_name) == {"标准友人", "原始导出友人", "WeFlow群"}
    assert by_name["WeFlow群"]["chat_type"] == "group"


def test_search_matching_and_window_helpers():
    tokens, req_all = wechat_archive._query_parts("毕业论文 京都")
    assert req_all is True and tokens == ["毕业论文", "京都"]
    assert wechat_archive._match_blob("导师\n下周去京都", "毕业论文 京都", tokens, req_all) is False
    assert wechat_archive._match_blob("毕业论文\n下周去京都", "毕业论文 京都", tokens, req_all) is True
    tokens_or, req_or = wechat_archive._query_parts("京都|大阪")
    assert req_or is False and wechat_archive._match_blob("今天去大阪", "京都|大阪", tokens_or, req_or) is True
    long_text = ("开场寒暄。" * 60) + "关键实验结论在这里" + ("后续讨论。" * 60)
    s, e = wechat_archive._locate_window(long_text, "实验结论", ["实验结论"])
    assert s > 0 and "实验结论" in long_text[s:e]


def test_wechat_wiring_domains_sources_and_mcp_schema():
    from hakoniwa import mcp_tools

    assert "wechat" in sense_distill.ALL_DOMAINS
    assert "wechat" in data_sources.BY_KEY
    tools = {t.name: t for t in mcp_tools.mcp._tool_manager._tools.values()}
    assert "wechat_session_id" in tools["hakoniwa_nijika_recall"].parameters["properties"]
    assert "alife_nijika_recall" not in tools


@pytest.mark.asyncio(loop_scope="session")
async def test_import_idempotent_encrypted_and_undo(pool, clean, settings):
    sealer = Sealer(settings.seal_key.get_secret_value())
    chats = _make_sample_chats()
    async with pool.acquire() as c:
        dry = await wechat_archive.import_chats(c, sealer, chats, batch="batch-a", dry_run=True)
        # Wave H：保留 [图片] 作为真实事件上下文，因此 4 段 / 6 条消息
        assert dry["dry_run"] is True and dry["sessions_added"] == 4
        assert await c.fetchval("SELECT count(*) FROM wechat_sessions") == 0

        res1 = await wechat_archive.import_chats(c, sealer, chats, batch="batch-a")
        assert res1["chats"] == 2 and res1["sessions_added"] == 4 and res1["messages"] == 6

        res2 = await wechat_archive.import_chats(c, sealer, chats, batch="batch-a")
        assert res2["sessions_added"] == 0 and res2["sessions_updated"] == 0 and res2["sessions_skipped"] == 4

        # 验证数据库内全部密文存储，无明文泄漏
        raw_rows = await c.fetch("SELECT display_name, remark FROM wechat_chats")
        assert all("小林" not in r["display_name"] and "毕业论文" not in r["remark"] for r in raw_rows)
        raw_texts = await c.fetch("SELECT speakers, transcript FROM wechat_sessions")
        assert all("开题报告" not in r["transcript"] and "佐藤" not in r["speakers"] for r in raw_texts)

        listed = await wechat_archive.list_chats(c, sealer)
        assert len(listed) == 2

        u1 = await wechat_archive.undo(c, talker_id="10086@chatroom")
        assert u1["deleted_chats"] == 1 and u1["deleted_sessions"] == 1
        u2 = await wechat_archive.undo(c, batch="batch-a")
        assert u2["deleted_chats"] == 1 and u2["deleted_sessions"] == 3
        assert await c.fetchval("SELECT count(*) FROM wechat_chats") == 0


@pytest.mark.asyncio(loop_scope="session")
async def test_recall_wechat_keyword_contact_date_and_cap(pool, clean, settings):
    sealer = Sealer(settings.seal_key.get_secret_value())
    async with pool.acquire() as c:
        await wechat_archive.import_chats(c, sealer, _make_sample_chats(), batch="b1")
        # 1) 备注名 + 关键词组合检索（正文没写「毕业论文」，靠备注命中 + 正文命中「京都」）
        out_kw = await sense_distill.recall(
            c, sealer, query="毕业论文 京都", domains=["wechat"], use_semantic=False, limit=5,
        )
        assert out_kw["hit_count"] == 1
        h = out_kw["hits"][0]
        assert h["domain"] == "wechat" and h["trust"] == "source_extracted"
        assert "小林教授" in h["excerpt"] and "京都" in h["excerpt"]
        assert h["verify"]["via"] == "wechat_sessions" and h["verify"]["session_id"] > 0

        # 2) 日期窗口过滤
        out_date = await sense_distill.recall(
            c, sealer, query="合成消息", domains=["wechat"],
            from_day="2025-06-19", to_day="2025-06-21", use_semantic=False, limit=5,
        )
        assert out_date["hit_count"] == 1 and "合成课题群" in out_date["hits"][0]["excerpt"]

        # 3) 显式 wechat 域才支持概览口令 "*"；全局 recall 时受每域 3 条上限
        ov = await sense_distill.recall(c, sealer, query="*", domains=["wechat"], use_semantic=False, limit=5)
        assert ov["hit_count"] == 2 and ov["hits"][0]["kind"] == "chat_overview"


@pytest.mark.asyncio(loop_scope="session")
async def test_nijika_recall_op_segment_scope_and_audit(pool, clean, settings):
    sealer = Sealer(settings.seal_key.get_secret_value())
    async with pool.acquire() as c:
        await wechat_archive.import_chats(c, sealer, _make_sample_chats(), batch="b1")
        sid = int(await c.fetchval("SELECT id FROM wechat_sessions WHERE talker_id='wxid_synth_advisor' ORDER BY started_at LIMIT 1"))
        her_key = await create_key(c, "nijika-wx-test", ["read", "sealed", "nijika"])
        no_sealed_key = await create_key(c, "plain-read", ["read"])

    st = SimpleNamespace(
        pool=pool, sealer=sealer, settings=settings,
        brain=SimpleNamespace(settings=settings),
    )
    with pytest.raises(PermissionError):
        await nijika_mcp.nijika_recall_op(
            st, Principal(kind="key", name="plain", scopes=frozenset({"read"}), via="test"),
            query="", wechat_session_id=sid,
        )

    seg = await nijika_mcp.nijika_recall_op(
        st, Principal(kind="key", name="her", scopes=frozenset({"read", "sealed", "nijika"}), via="test"),
        query="", wechat_session_id=sid, seg_start=0, seg_end=200,
    )
    assert seg["ok"] is True and seg["chat_name"] == "小林教授" and "开题报告" in seg["text"]

    # 经 HTTP /mcp 验证权限与审计无正文
    with TestClient(server.build_app(settings)) as tc:
        r_deny = tc.post(
            "/mcp",
            headers={"Authorization": f"Bearer {no_sealed_key}", "Accept": "application/json, text/event-stream"},
            json={"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "hakoniwa_nijika_recall", "arguments": {"query": "京都", "domains": ["wechat"]}}},
        )
        assert r_deny.status_code == 200 and r_deny.json()["result"].get("isError") is True
        r_ok = tc.post(
            "/mcp",
            headers={"Authorization": f"Bearer {her_key}", "Accept": "application/json, text/event-stream"},
            json={"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {"name": "hakoniwa_nijika_recall", "arguments": {"query": "", "wechat_session_id": sid}}},
        )
        assert r_ok.status_code == 200 and not r_ok.json()["result"].get("isError")

    async with pool.acquire() as c:
        audits = await c.fetch("SELECT params::text AS params, result::text AS result FROM audit_log WHERE action='mcp:nijika_recall' ORDER BY id DESC LIMIT 2")
        assert audits and all("开题报告" not in ((a["params"] or "") + (a["result"] or "")) and "小林" not in ((a["params"] or "") + (a["result"] or "")) for a in audits)


def test_chunk_messages_stable_key_on_append():
    t0 = datetime(2025, 8, 1, 2, 0, tzinfo=timezone.utc)
    m1 = {"server_id": "1", "create_time": int(t0.timestamp()), "is_send": False, "sender_name": "小林", "msg_type": 1, "content": "第一句"}
    m2 = {"server_id": "2", "create_time": int((t0 + timedelta(minutes=8)).timestamp()), "is_send": True, "sender_name": "我", "msg_type": 1, "content": "第二句续聊"}
    b1 = wechat_archive.chunk_messages("wxid_u1", [m1])
    b2 = wechat_archive.chunk_messages("wxid_u1", [m1, m2])
    assert len(b1) == 1 and len(b2) == 1
    assert b1[0]["session_key"] == b2[0]["session_key"]
    assert b1[0]["content_sha256"] != b2[0]["content_sha256"]


@pytest.mark.asyncio(loop_scope="session")
async def test_incremental_append_prefilter_and_http_import_routes(pool, clean, settings):
    sealer = Sealer(settings.seal_key.get_secret_value())
    t0 = datetime(2025, 7, 1, 3, 0, tzinfo=timezone.utc)
    base_chat = {
        "talker_id": "wxid_inc",
        "chat_type": "dm",
        "display_name": "合成增量化名",
        "remark": "合成备注阿珍",
        "messages": [
            {"server_id": "1", "create_time": int(t0.timestamp()), "is_send": False, "sender_name": "合成增量化名", "msg_type": 1, "content": "早上好，发你一份方案。"},
        ],
    }
    extended_chat = {
        **base_chat,
        "messages": [
            *base_chat["messages"],
            {"server_id": "2", "create_time": int((t0 + timedelta(minutes=10)).timestamp()), "is_send": True, "sender_name": "我", "msg_type": 1, "content": "收到了，我看完回复你。"},
        ],
    }

    async with pool.acquire() as c:
        write_only_key = await create_key(c, "wx-write-only", ["read", "write"])
        read_sealed_key = await create_key(c, "wx-read-sealed", ["read", "sealed"])
        sync_key = await create_key(c, "wx-sync-full", ["read", "write", "sealed"])

    with TestClient(server.build_app(settings)) as tc:
        # 1) 权限门禁：缺 sealed 拒 403；缺 write 拒 403
        r_no_seal = tc.post(
            "/api/wechat/import",
            headers={"Authorization": f"Bearer {write_only_key}"},
            json={"chats": [base_chat]},
        )
        assert r_no_seal.status_code == 403
        r_no_write = tc.post(
            "/api/wechat/import",
            headers={"Authorization": f"Bearer {read_sealed_key}"},
            json={"chats": [base_chat]},
        )
        assert r_no_write.status_code == 403
        r_status_deny = tc.get("/api/wechat/status", headers={"Authorization": f"Bearer {write_only_key}"})
        assert r_status_deny.status_code == 403

        # 2) 首次导入 + 30 分钟窗内续聊二次推送：原地更新不产生重复行
        r_imp1 = tc.post(
            "/api/wechat/import",
            headers={"Authorization": f"Bearer {sync_key}"},
            json={"chats": [base_chat], "batch": "daily", "sync_meta": {"mode": "daily", "missing_key_dbs": []}},
        )
        assert r_imp1.status_code == 200 and r_imp1.json()["sessions_added"] == 1

        r_imp2 = tc.post(
            "/api/wechat/import",
            headers={"Authorization": f"Bearer {sync_key}"},
            json={"chats": [extended_chat], "batch": "daily", "sync_meta": {"mode": "daily", "missing_key_dbs": []}},
        )
        d2 = r_imp2.json()
        assert r_imp2.status_code == 200 and d2["sessions_added"] == 0 and d2["sessions_updated"] == 1

        r_st = tc.get("/api/wechat/status", headers={"Authorization": f"Bearer {read_sealed_key}"})
        assert r_st.status_code == 200
        st_data = r_st.json()
        assert st_data["chats"] == 1 and st_data["sessions"] == 1 and st_data["messages"] == 2
        assert st_data["last_sync"]["mode"] == "daily"

    async with pool.acquire() as c:
        # 3) 两段式人名预筛验证（只查人名 + 人名与正文组合词）
        hit_name = await wechat_archive.search_sessions(c, sealer, "阿珍", limit=5)
        assert len(hit_name["hits"]) == 1 and "看完回复你" in hit_name["hits"][0]["excerpt"]
        hit_combo = await wechat_archive.search_sessions(c, sealer, "阿珍 方案", limit=5)
        assert len(hit_combo["hits"]) == 1
        # 4) settings 与 audit_log 不含聊天正文或联系人名
        last_run = await c.fetchval("SELECT value FROM settings WHERE key=$1", wechat_archive.SYNC_LAST_KEY)
        assert last_run and "方案" not in last_run and "阿珍" not in last_run
        audits = await c.fetch("SELECT params::text AS params, result::text AS result FROM audit_log WHERE action='wechat_import'")
        assert audits and all("方案" not in ((a["params"] or "") + (a["result"] or "")) and "阿珍" not in ((a["params"] or "") + (a["result"] or "")) for a in audits)


@pytest.mark.asyncio(loop_scope="session")
async def test_link_chat_to_person_feeds_digest_and_dossier(pool, clean, settings):
    """微信会话挂到人物上以后，人物汇总的「最近联系」和人物档案都能看到微信；群聊和单方面的消息不算联系。"""
    from datetime import date

    from hakoniwa import domains

    sealer = Sealer(settings.seal_key.get_secret_value())
    t0 = datetime(2025, 6, 15, 1, 0, tzinfo=timezone.utc)
    one_sided = {
        "talker_id": "wxid_synth_ads", "chat_type": "dm", "display_name": "合成推销号", "remark": "",
        "messages": [{"server_id": "90", "create_time": int((t0 + timedelta(days=30)).timestamp()), "is_send": False, "sender_name": "合成推销号", "msg_type": 1, "content": "合成消息：限时优惠今天截止，点链接申请。"}],
    }
    # 他早上说了一句，对方两个多小时后才回：切成两个对话块，但这天算有来有往（回归：曾按对话块算，漏掉这种日子）
    slow_reply = {
        "talker_id": "wxid_synth_slow", "chat_type": "dm", "display_name": "合成慢回同学", "remark": "",
        "messages": [
            {"server_id": "70", "create_time": int((t0 + timedelta(days=40)).timestamp()), "is_send": True, "sender_name": "我", "msg_type": 1, "content": "合成消息：等哪天一起吃个饭聊聊吧。"},
            {"server_id": "71", "create_time": int((t0 + timedelta(days=40, hours=2, minutes=30)).timestamp()), "is_send": False, "sender_name": "合成慢回同学", "msg_type": 1, "content": "合成消息：可以可以，你定时间。"},
        ],
    }
    async with pool.acquire() as c:
        await wechat_archive.import_chats(c, sealer, [*_make_sample_chats(), one_sided, slow_reply], batch="b-link")
        slow = await domains.create(c, domains.COLLECTIONS["people"], {"name": "合成慢回"}, sealer, "test", "api")
        prof = await domains.create(c, domains.COLLECTIONS["people"], {"name": "合成小林", "relation": "老师"}, sealer, "test", "api")
        ads = await domains.create(c, domains.COLLECTIONS["people"], {"name": "合成推销", "relation": "其他"}, sealer, "test", "api")
        key = await create_key(c, "wx-link", ["read", "write", "sealed"])
        weak = await create_key(c, "wx-link-weak", ["read", "write"])
        before = {p["id"]: p for p in (await domains.people_digest(c, sealer, date(2025, 8, 1)))["people"]}
        assert before[prof["id"]]["last"] is None

    with TestClient(server.build_app(settings)) as tc:
        body = {"links": {"wxid_synth_advisor": prof["id"], "10086@chatroom": prof["id"], "wxid_synth_ads": ads["id"], "wxid_synth_slow": slow["id"], "wxid_nobody": prof["id"]}}
        assert tc.post("/api/wechat/link", headers={"Authorization": f"Bearer {weak}"}, json=body).status_code == 403
        r = tc.post("/api/wechat/link", headers={"Authorization": f"Bearer {key}"}, json=body)
        assert r.status_code == 200 and r.json()["linked"] == 4 and r.json()["missing"] == ["wxid_nobody"]

    async with pool.acquire() as c:
        after = {p["id"]: p for p in (await domains.people_digest(c, sealer, date(2025, 8, 1)))["people"]}
        # 私聊里双方都说过话的那天算联系；同一个人名下的群聊（06-20）不算
        assert after[prof["id"]]["last"] == "2025-06-15" and after[prof["id"]]["days_quiet"] == 47
        assert after[slow["id"]]["last"] == "2025-07-25"
        assert (await domains.person_dossier(c, None, sealer, slow["id"]))["wechat"]["last_two_way"] == "2025-07-25"
        # 只有对方单方面发来的不算联系
        assert after[ads["id"]]["last"] is None
        dossier = await domains.person_dossier(c, None, sealer, prof["id"])
        wx = dossier["wechat"]
        assert wx["chats"] == 2 and wx["last_two_way"] == "2025-06-15" and wx["recent_sessions"]
        assert "transcript" not in json.dumps(wx)
        assert (await domains.person_dossier(c, None, sealer, (await domains.create(c, domains.COLLECTIONS["people"], {"name": "合成路人"}, sealer, "test", "api"))["id"]))["wechat"] is None
        out = await wechat_archive.link_people(c, {"wxid_synth_advisor": None})
        assert out["unlinked"] == 1


@pytest.mark.asyncio(loop_scope="session")
async def test_wechat_blind_index_search_incremental_and_trigger(pool, clean, settings):
    """微信封存对话块接入零明文 GIN 盲索引：重建、AND/OR/空命中/单字回退、增量导入与撤回、链接人物不误清、旁路 SQL 清水位。"""
    from hakoniwa import domains, search_index

    sealer = Sealer(settings.seal_key.get_secret_value())
    t0 = datetime(2025, 6, 15, 1, 0, tzinfo=timezone.utc)
    chats = _make_sample_chats()

    async with pool.acquire() as c:
        await wechat_archive.import_chats(c, sealer, chats, batch="b-idx")
        assert await search_index.is_kind_ready(c, wechat_archive.SEARCH_ENTITY_KIND, "wechat_sessions") is False
        st0 = await wechat_archive.get_status(c)
        assert st0["search_indexed"] is False

        # HTTP /api/wechat/reindex 权限闸门与重建
        weak_key = await create_key(c, "wx-reindex-weak", ["read", "write"])
        full_key = await create_key(c, "wx-reindex-full", ["read", "write", "sealed"])

    with TestClient(server.build_app(settings)) as tc:
        assert tc.post("/api/wechat/reindex", headers={"Authorization": f"Bearer {weak_key}"}, json={}).status_code == 403
        r_re = tc.post("/api/wechat/reindex", headers={"Authorization": f"Bearer {full_key}"}, json={"batch": 100})
        assert r_re.status_code == 200
        re_data = r_re.json()
        assert re_data["ok"] is True and re_data["indexed"] == 4

        r_st = tc.get("/api/wechat/status", headers={"Authorization": f"Bearer {full_key}"})
        assert r_st.status_code == 200 and r_st.json()["search_indexed"] is True

    async with pool.acquire() as c:
        # 1) 库内零明文且仅写 is_sealed=TRUE
        idx_rows = await c.fetch(
            "SELECT entity_id, is_sealed, tokens FROM search_tokens_index WHERE entity_kind=$1",
            wechat_archive.SEARCH_ENTITY_KIND,
        )
        assert len(idx_rows) == 4
        assert all(r["is_sealed"] is True for r in idx_rows)
        all_toks = " ".join(t for r in idx_rows for t in r["tokens"])
        assert "京都" not in all_toks and "小林" not in all_toks and "实验误差" not in all_toks

        # 2) AND 检索走盲索引，仅扫命中行
        hit_and = await wechat_archive.search_sessions(c, sealer, "京都 差旅表", limit=5)
        assert hit_and["search_indexed"] is True and hit_and["scanned"] == 1 and len(hit_and["hits"]) == 1
        assert "差旅表" in hit_and["hits"][0]["excerpt"]

        # 3) OR 检索走盲索引，合并多分支
        hit_or = await wechat_archive.search_sessions(c, sealer, "差旅表|三号楼", limit=5)
        assert hit_or["search_indexed"] is True and len(hit_or["hits"]) == 2

        # 4) 未命中时 empty_corpus=False（语料库非空）
        miss = await wechat_archive.search_sessions(c, sealer, "火星殖民计划", limit=5)
        assert miss["search_indexed"] is True and miss["scanned"] == 0 and miss["hits"] == [] and miss["empty_corpus"] is False

        # 5) 单字检索安全回退全表扫描（零漏召回）
        hit_one = await wechat_archive.search_sessions(c, sealer, "表", limit=5)
        assert hit_one["search_indexed"] is False and len(hit_one["hits"]) >= 1

        # 6) 增量导入新会话与改群名同步维护盲索引，不破坏水位
        extra = {
            "talker_id": "wxid_synth_new",
            "chat_type": "dm",
            "display_name": "新同事山田",
            "remark": "",
            "messages": [{"server_id": "99", "create_time": int((t0 + timedelta(days=10)).timestamp()), "is_send": False, "sender_name": "新同事山田", "msg_type": 1, "content": "合成消息：周五下午一起核对报销凭证。"}],
        }
        await wechat_archive.import_chats(c, sealer, [extra], batch="b-idx-2")
        assert await search_index.is_kind_ready(c, wechat_archive.SEARCH_ENTITY_KIND, "wechat_sessions") is True
        hit_new = await wechat_archive.search_sessions(c, sealer, "报销凭证", limit=5)
        assert hit_new["search_indexed"] is True and len(hit_new["hits"]) == 1

        # 7) 绑定人物（只改 person_id）不误清盲索引水位
        prof = await domains.create(c, domains.COLLECTIONS["people"], {"name": "合成小林"}, sealer, "test", "api")
        await wechat_archive.link_people(c, {"wxid_synth_advisor": prof["id"]})
        assert await search_index.is_kind_ready(c, wechat_archive.SEARCH_ENTITY_KIND, "wechat_sessions") is True

        # 8) undo 同步清理盲索引且不破坏水位
        await wechat_archive.undo(c, talker_id="wxid_synth_new")
        assert await search_index.is_kind_ready(c, wechat_archive.SEARCH_ENTITY_KIND, "wechat_sessions") is True
        miss_after_undo = await wechat_archive.search_sessions(c, sealer, "报销凭证", limit=5)
        assert miss_after_undo["search_indexed"] is True and miss_after_undo["hits"] == []

        # 9) 旁路直接 SQL 修改 wechat_sessions 触发器自动失效水位并安全回退扫描
        await c.execute("UPDATE wechat_sessions SET updated_at = now() WHERE talker_id = '10086@chatroom'")
        assert await search_index.is_kind_ready(c, wechat_archive.SEARCH_ENTITY_KIND, "wechat_sessions") is False
        hit_fb = await wechat_archive.search_sessions(c, sealer, "三号楼", limit=5)
        assert hit_fb["search_indexed"] is False and len(hit_fb["hits"]) == 1


