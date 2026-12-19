"""Batch 2 跨领域事项中枢（/api/space/matter）真实关联、财务分轨与权限隔离测试。"""

from __future__ import annotations

from datetime import date, datetime, timezone

import pytest
from starlette.testclient import TestClient

from hakoniwa import matter_hub, server, viewer
from hakoniwa.auth import create_key
from hakoniwa.seal import Sealer


@pytest.mark.asyncio(loop_scope="session")
async def test_matter_hub_distinguishes_verified_links_from_keyword_mentions(pool, clean, settings):
    """验证真实外键/精确实体关联严格落入 verified_links，纯同词巧合落入 text_mentions 绝不混入事实关联。"""
    sealer = Sealer(settings.seal_key.get_secret_value())
    async with pool.acquire() as conn:
        # 1. 创建目标 + 目标打卡（真实外键）+ 目标截止日日程
        gid = await conn.fetchval(
            "INSERT INTO goals(title, area, status, progress, target_date, created_by, source) "
            "VALUES ('早稻田论文投稿', '学业', '进行中', 60, '2026-12-20', 'owner', 'test') RETURNING id"
        )
        await conn.execute(
            "INSERT INTO goal_logs(goal_id, on_date, amount, unit, note, created_by, source) "
            "VALUES ($1, '2026-12-06', 1, '章', $2, 'owner', 'test')",
            gid,
            sealer.seal("完成实验消融表"),
        )
        await conn.execute(
            "INSERT INTO calendar_events(id, account, calendar_id, event_id, status, summary, start_at, end_at, all_day) "
            "VALUES ('ev-deadline', 'local', 'primary', 'ev-deadline', 'confirmed', $1, '2026-12-20T05:00:00+00:00', '2026-12-20T06:00:00+00:00', false)",
            sealer.seal("论文截止前最终复核"),
        )
        # 2. 创建一条仅标题同词提及「早稻田论文投稿」但无外键关联的日程（应仅出现在 text_mentions）
        await conn.execute(
            "INSERT INTO calendar_events(id, account, calendar_id, event_id, status, summary, start_at, end_at, all_day) "
            "VALUES ('ev-keyword-only', 'local', 'primary', 'ev-keyword-only', 'confirmed', $1, '2026-12-10T03:00:00+00:00', '2026-12-10T04:00:00+00:00', false)",
            sealer.seal("顺口提到早稻田论文投稿"),
        )
        out = await matter_hub.resolve_matter(conn, sealer, kind="goal", ident=str(gid))

    assert out["anchor"]["kind"] == "goal"
    assert out["anchor"]["id"] == str(gid)
    verified_ids = {(x["kind"], x["id"]) for x in out["verified_links"]}
    mention_ids = {(x["kind"], x["id"]) for x in out["text_mentions"]}
    assert ("calendar_event", "ev-deadline") in verified_ids
    assert any(x["kind"] == "goal_log" and x["basis_code"] == "goal_fk" for x in out["verified_links"])
    # 纯关键词巧合绝不能进入 verified_links
    assert ("calendar_event", "ev-keyword-only") not in verified_ids
    assert ("calendar_event", "ev-keyword-only") in mention_ids
    assert all(x["relation_tier"] == "verified" for x in out["verified_links"])
    assert all(x["relation_tier"] == "keyword_mention" for x in out["text_mentions"])


@pytest.mark.asyncio(loop_scope="session")
async def test_matter_hub_person_email_mail_charge_and_finance_track_isolation(pool, clean, settings):
    """验证人脉↔邮箱↔账单真实链路，并严守个人收支 / 代购 / 公司账物理分轨过滤与防跨轨钻取。"""
    sealer = Sealer(settings.seal_key.get_secret_value())
    async with pool.acquire() as conn:
        pid = await conn.fetchval(
            "INSERT INTO people(name, relation, contact, created_by, source) VALUES ('及川教授', '导师', $1, 'owner', 'test') RETURNING id",
            sealer.seal("oikawa@waseda.example.jp"),
        )
        await conn.execute(
            "INSERT INTO mail_accounts(email, refresh_token, scope, connected_by, kind) "
            "VALUES ('gmail', $1, 'readonly', 'owner', 'gmail')",
            sealer.seal("dummy-rt"),
        )
        await conn.execute(
            "INSERT INTO mail_messages(id, account, received_at, sender, subject, status, thread_id) "
            "VALUES ('m-oikawa-1', 'gmail', '2026-12-06T08:00:00+00:00', $1, $2, 'done', 'th-oikawa')",
            sealer.seal("Oikawa <oikawa@waseda.example.jp>"),
            sealer.seal("学会注册费发票"),
        )
        cid = await conn.fetchval(
            "INSERT INTO charges(message_id, account, merchant, kind, amount, currency, charged_on, order_ref) "
            "VALUES ('m-oikawa-1', 'gmail', '学会注册', 'one_time', 12000, 'JPY', '2026-12-06', 'ORD-991') RETURNING id"
        )
        tx_personal = await conn.fetchval(
            "INSERT INTO transactions(on_date, direction, amount, currency, category, merchant, owner, book, source, ext_id, person_id, created_by) "
            "VALUES ('2026-12-06', '支出', 12000, 'JPY', '学业科研', '学会注册', '个人', '个人收支', 'mail', $1, $2, 'owner') RETURNING id",
            f"charge:{cid}",
            pid,
        )
        tx_company = await conn.fetchval(
            "INSERT INTO transactions(on_date, direction, amount, currency, category, merchant, owner, book, source, person_id, created_by) "
            "VALUES ('2026-12-06', '支出', 58000, 'JPY', '公司经营', '卡牌进货', '公司', '合伙卡牌', 'web', $1, 'owner') RETURNING id",
            pid,
        )

        # 仅 personal 轨查询该人脉：必须看到个人账单，绝不混入公司账单
        out_personal = await matter_hub.resolve_matter(conn, sealer, kind="person", ident=str(pid), finance_track="personal")
        tx_links = [x for x in out_personal["verified_links"] if x["kind"] in ("personal_finance", "company_finance", "daigou")]
        assert [x["id"] for x in tx_links] == [str(tx_personal)]
        assert tx_links[0]["finance_track"] == "个人收支"
        assert any(x["kind"] == "mail" and x["id"] == "m-oikawa-1" and x["basis_code"] == "exact_email" for x in out_personal["verified_links"])

        # 无 mail scope 时不得返回邮件并写明 omitted_scopes
        out_nomail = await matter_hub.resolve_matter(conn, sealer, kind="person", ident=str(pid), can_mail=False)
        assert not any(x["kind"] == "mail" for x in out_nomail["verified_links"])
        assert "mail" in out_nomail["omitted_scopes"]

        # 跨轨按 ID 钻取（用 personal_finance 去查公司账 ID）必须返回 anchor=None
        cross_probe = await matter_hub.resolve_matter(conn, sealer, kind="personal_finance", ident=str(tx_company))
        assert cross_probe["anchor"] is None

        # 正轨账单反查原邮件凭证与人脉
        out_tx = await matter_hub.resolve_matter(conn, sealer, kind="personal_finance", ident=str(tx_personal))
        assert any(x["kind"] == "mail" and x["id"] == "m-oikawa-1" and x["basis_code"] == "mail_charge" for x in out_tx["verified_links"])
        assert any(x["kind"] == "person" and x["id"] == str(pid) for x in out_tx["verified_links"])


@pytest.mark.asyncio(loop_scope="session")
async def test_matter_hub_concern_butler_chat_deliverable_chain(pool, clean, settings):
    """验证虹夏挂念 ↔ 提案/待定 ↔ 原对话 ↔ 工坊交付四端直连。"""
    sealer = Sealer(settings.seal_key.get_secret_value())
    async with pool.acquire() as conn:
        tid = await conn.fetchval(
            "INSERT INTO chat_threads(title, model, created_by) VALUES ($1, 'gemini', 'owner') RETURNING id",
            sealer.seal("讨论服务器备份策略"),
        )
        cid = await conn.fetchval(
            "INSERT INTO concerns(key, origin, title, status, tell_thread) VALUES ('backup-check', 'user', $1, 'open', $2) RETURNING id",
            sealer.seal("确认异地备份是否成功"),
            tid,
        )
        bid = await conn.fetchval(
            "INSERT INTO butler_items(key, mode, kind, title, status, concern_key) VALUES ('bi-bak-1', 'suggested', '提案', $1, 'open', 'backup-check') RETURNING id",
            sealer.seal("补跑一次恢复演练"),
        )
        did = await conn.fetchval(
            "INSERT INTO dev_deliverables(event_id, item_id, project, title, state) VALUES ('ev-deliv-1', $1, 'hakoniwa', '加固恢复演练脚本', 'ready') RETURNING id",
            bid,
        )
        out = await matter_hub.resolve_matter(conn, sealer, kind="concern", ident=str(cid))

    got = {(x["kind"], x["id"], x["basis_code"]) for x in out["verified_links"]}
    assert ("chat_thread", str(tid), "tell_thread") in got
    assert ("butler_item", str(bid), "concern_key") in got
    assert ("deliverable", str(did), "deliverable_item") in got


@pytest.mark.asyncio(loop_scope="session")
async def test_matter_hub_http_auth_viewer_isolation_and_no_store(pool, clean, settings):
    """验证 /api/space/matter 对未登录/访客/无 sealed 权限严格拒绝（401/403），且本人响应带 no-store。"""
    async with pool.acquire() as conn:
        read_key = await create_key(conn, "matter-reader-only", ["read"])
        sealed_no_mail_key = await create_key(conn, "matter-sealed-nomail", ["read", "sealed"])
        viewer_token = await viewer.create(conn, "matter-viewer-test", days=1)

    with TestClient(server.build_app(settings.model_copy(update={"dev_owner": False})), client=("127.0.0.1", 5000)) as tc:
        assert tc.get("/api/space/matter?q=test").status_code == 401
        assert tc.get("/api/space/matter?q=test", headers={"Authorization": f"Bearer {read_key}"}).status_code == 403
        tc.cookies.set(viewer.COOKIE, viewer_token)
        # 旁观席位在箱庭内具备只读浏览权限（但不可写入）；验证其可读且无法 POST 写入
        assert tc.get("/api/space/matter?q=test").status_code == 200
        assert tc.post("/api/space/matter?q=test").status_code == 403
        tc.cookies.clear()
        r_nomail = tc.get("/api/space/matter?q=test", headers={"Authorization": f"Bearer {sealed_no_mail_key}"})
        assert r_nomail.status_code == 200
        assert "mail" in r_nomail.json()["omitted_scopes"]

    with TestClient(server.build_app(settings.model_copy(update={"dev_owner": True})), client=("127.0.0.1", 5000)) as tc:
        r_owner = tc.get("/api/space/matter?q=test")
        assert r_owner.status_code == 200
        assert "no-store" in r_owner.headers.get("cache-control", "")
        body = r_owner.json()
        assert body["ok"] is True
        assert body["omitted_scopes"] == []
        assert isinstance(body["verified_links"], list) and isinstance(body["text_mentions"], list)


def test_open_if_sealed_shared_helper_semantics():
    """Slice 3C 统一封存解密辅助函数：明文原样、密文正常解、无密钥或损坏密文安全回退 default。"""
    from hakoniwa.seal import Sealer, new_key, open_if_sealed

    sealer = Sealer(new_key())
    empty_sealer = Sealer("")
    cipher = sealer.seal("  机密备忘  ")
    assert open_if_sealed(sealer, None) == ""
    assert open_if_sealed(sealer, "") == ""
    assert open_if_sealed(sealer, "  普通文本  ") == "  普通文本  "
    assert open_if_sealed(sealer, "  普通文本  ", strip=True) == "普通文本"
    assert open_if_sealed(sealer, cipher) == "  机密备忘  "
    assert open_if_sealed(sealer, cipher, strip=True) == "机密备忘"
    assert open_if_sealed(empty_sealer, cipher) == ""
    assert open_if_sealed(None, cipher, default="fallback") == "fallback"
    assert open_if_sealed(sealer, "enc:v1:corrupted!!!", default="bad") == "bad"
