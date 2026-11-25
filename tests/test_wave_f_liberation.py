"""Wave F 紧急止血主干道与 100% 必败契约回归测试（2026-11-23）。"""

from __future__ import annotations

import argparse
import base64
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

from hakoniwa import cli, confirm_cards, connectors, domains, finance, fx, gcal, http_core, jobs_registry, mail, ops_health, release_watch, t3_dispatch
from hakoniwa.seal import Sealer

ROOT = Path(__file__).resolve().parents[1]


def test_t3_scripts_no_fake_pass_and_apply_takes_two_args():
    run_src = (ROOT / "deploy/hands/t3-run.sh").read_text(encoding="utf-8")
    rel_src = (ROOT / "deploy/hands/t3-release.sh").read_text(encoding="utf-8")
    pool_src = (ROOT / "deploy/hands/t3_pool.py").read_text(encoding="utf-8")
    assert '"review_verdict": "approved"' not in run_src
    assert '"test_passed": 1 if files else 0' not in run_src
    assert 't3_pool.py' in run_src
    assert 'antigravity_hifumi' in pool_src
    assert 'gemini-4-neon' in pool_src
    assert 'thought_level=high' in pool_src
    assert '"diff": diff_text' in run_src
    assert 'bash "$RELEASE_DIR/deploy/apply.sh" "$short_sha" "$RELEASE_DIR"' in rel_src
    assert '_pending_github_main' in rel_src
    assert 'pending-reports' in run_src and 'pending-reports' in rel_src


def test_ios_verdicts_and_secret_id_contract():
    view_src = (ROOT / "clients/ios/iOS/Views/SpaceChatView.swift").read_text(encoding="utf-8")
    act_src = (ROOT / "clients/ios/iOS/Life/HakoniwaModel+Actions.swift").read_text(encoding="utf-8")
    for bad in ('verdict: "good"', 'verdict: "bad"', 'verdict: "mute"'):
        assert bad not in view_src
    for good in ('"got"', '"missed"', '"dont"'):
        assert good in view_src
    assert '"secret_id": sid' in act_src
    assert '"key": key' not in act_src


def test_detect_sensitivity_scans_real_diff_body_for_drop_table():
    assert t3_dispatch.detect_sensitivity(
        "箱庭", ["hakoniwa/music.py"], diff_stat="1 file changed", diff="+DROP TABLE users;",
    )[0] is True


@pytest.mark.asyncio(loop_scope="session")
async def test_t3_dispatch_terminal_guards_and_connector_write_scope(pool, clean, settings):
    sealer = Sealer(settings.seal_key.get_secret_value())
    # /api/connectors/dev-deliverable 必须允许 write API key，不再要求 owner_only
    rs = {r.path: r for r in t3_dispatch.routes(http_core)}
    assert "/api/connectors/dev-deliverable" in rs

    async with pool.acquire() as c:
        d = await t3_dispatch.handle_dev_report_payload(
            c,
            {
                "kind": "dev_deliverable",
                "event_id": "wave-f-term-1",
                "project": "箱庭",
                "title": "终态保护测试",
                "branch": "nijika/wave-f-term",
                "files_changed": ["hakoniwa/music.py"],
                "diff": "+DROP TABLE secrets;",
                "test_passed": 3,
                "test_skipped": 0,
                "test_failed": 0,
            },
            actor="key:ci",
            sealer=sealer,
        )
        assert d["is_sensitive"] is True and d["state"] == "ready"
        dep = await t3_dispatch.handle_dev_report_payload(
            c, {"kind": "release_result", "deliverable_id": d["id"], "outcome": "deployed", "deployed_sha": "deadbeef12"},
            actor="key:ci",
        )
        assert dep["state"] == "deployed"
        # 迟到的 failed 回执不能覆盖已 deployed 终态
        with pytest.raises(t3_dispatch.DeliverableConflictError):
            await t3_dispatch.handle_dev_report_payload(
                c, {"kind": "release_result", "deliverable_id": d["id"], "outcome": "failed", "summary": "迟到失败"},
                actor="key:ci",
            )
        # 重复提交同 event_id 不能把已 deployed 重置回 ready
        replay = await t3_dispatch.handle_dev_report_payload(
            c,
            {
                "kind": "dev_deliverable",
                "event_id": "wave-f-term-1",
                "project": "箱庭",
                "title": "重放",
                "branch": "nijika/wave-f-term",
                "files_changed": ["hakoniwa/music.py"],
                "test_passed": 3,
            },
            actor="key:ci",
        )
        assert replay["state"] == "deployed"

        # _has_live_t3 不再因同项目存在其他自动派活就跳过停滞清扫
        d2 = await t3_dispatch.handle_dev_report_payload(
            c,
            {
                "kind": "dev_deliverable",
                "event_id": "wave-f-stall-2",
                "project": "箱庭",
                "title": "另一条卡住的单",
                "branch": "nijika/stuck-branch",
                "files_changed": ["hakoniwa/music.py"],
                "test_passed": 0,
            },
            actor="key:ci",
        )
        await t3_dispatch.transition(c, d2["id"], "running")
        await c.execute("UPDATE dev_deliverables SET updated_at = now() - interval '90 minutes' WHERE id=$1", d2["id"])
        await t3_dispatch.save_t3_active_threads(
            c,
            host="agent_host_15",
            threads=[{"thread_id": "other-thr", "title": "助手派活 · 别的单", "project": "箱庭", "branch": "nijika/other-branch", "is_dispatch": True}],
            actor="probe",
        )
        res = await t3_dispatch.sweep_stalled_dispatches(c)
        assert res["failed"] == 1
        assert await c.fetchval("SELECT state FROM dev_deliverables WHERE id=$1", d2["id"]) == "failed"


@pytest.mark.asyncio(loop_scope="session")
async def test_jobs_registry_turns_red_when_all_mail_accounts_need_reauth(pool, clean):
    async with pool.acquire() as c:
        await c.execute("TRUNCATE quota_runs")
        await c.execute(
            """INSERT INTO mail_accounts(email, refresh_token, scope, connected_by, needs_reauth)
               VALUES ('dead@example.com', 'tok', 's', 'owner', true)"""
        )
        h = await jobs_registry.health(c, {"loop": True, "watch": True, "nenrin": True})
        assert h["ok"] is False
        assert "mail" in h["stale"]
        assert h["mail_reauth"] == 1


@pytest.mark.asyncio(loop_scope="session")
async def test_cli_mail_sync_and_watch_once_surface_sub_errors(pool, clean, settings, monkeypatch):
    monkeypatch.setattr(cli, "get_settings", lambda: settings)

    async def ok_mail(*_a, **_k):
        return {}

    async def boom_cal(*_a, **_k):
        raise RuntimeError("gcal network broken")

    monkeypatch.setattr(mail, "sync_and_extract", ok_mail)
    monkeypatch.setattr(gcal, "sync", boom_cal)
    with pytest.raises(RuntimeError, match="gcal network broken"):
        await cli.mail_sync(argparse.Namespace())
    async with pool.acquire() as c:
        rec = await ops_health.get(c, "calendar")
        assert rec is not None and rec["ok"] is False and "gcal network broken" in rec["last_error"]


@pytest.mark.asyncio(loop_scope="session")
async def test_dispatch_receipt_handles_newer_deployed_revision_without_deadlock(pool, clean, tmp_path, monkeypatch):
    rev_file = tmp_path / ".deployed-revision"
    rev_file.write_text("2222222222\n", encoding="utf-8")
    monkeypatch.setattr(release_watch, "APP_DIR", tmp_path)
    async with pool.acquire() as c:
        receipt = await confirm_cards._dispatch_receipt(
            c,
            {"type": "dispatch", "project": "箱庭"},
            {"deliverable_state": "deployed", "deployed_sha": "1111111111"},
        )
        assert receipt is not None and "2222222222" in receipt and "1111111111" in receipt


def test_currencies_base_five_and_iso_detection():
    assert domains.CURRENCIES == ("JPY", "CNY", "USD", "EUR", "HKD")
    assert "TRY" in domains.SUB_CURRENCIES
    assert domains.normalize_currency("TRY", "JPY") == "TRY"
    assert domains.normalize_currency("GBP", "USD") == "GBP"
    assert connectors._detect_currency("TRY", "₺399") == "TRY"
    assert connectors._detect_currency("", "£24.50") == "GBP"
    src, rows = finance.parse_csv("日期,金额,币种,商家\n2026-11-20,399,TRY,Google One\n")
    assert len(rows) == 1 and rows[0]["currency"] == "TRY"


@pytest.mark.asyncio(loop_scope="session")
async def test_ledger_converts_foreign_currencies_to_jpy_except_cny_ledger(pool, clean, settings):
    sealer = Sealer(settings.seal_key.get_secret_value())
    quote = fx.FxQuote(
        rates_to_jpy={"JPY": 1.0, "USD": 158.5, "TRY": 3.14, "CNY": 23.75, "GBP": 208.0},
        fetched_at=datetime(2026, 11, 23, 12, 0, tzinfo=ZoneInfo("Asia/Tokyo")),
        rate_date="2026-11-23",
    )
    fx.invalidate_cache()
    try:
        async with pool.acquire() as c:
            await c.execute(
                "INSERT INTO settings(key, value, updated_by) VALUES ($1, $2, 'test') ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value",
                fx._LAST_QUOTE_KEY,
                fx._quote_blob(quote),
            )
            await c.execute("INSERT INTO settings(key, value, updated_by) VALUES ('finance.mail_since', '2026-11-01', 'test') ON CONFLICT DO NOTHING")
            await c.execute("INSERT INTO mail_accounts(email, refresh_token, scope, connected_by) VALUES ('fx@example.com', 'tok', 's', 'owner') ON CONFLICT DO NOTHING")
            await c.execute("INSERT INTO mail_messages(id, account, received_at, sender_domain, subject, body, status) VALUES ('m-fx', 'fx@example.com', now(), 'x.com', '', '', 'done') ON CONFLICT DO NOTHING")
            # 邮件里美元、里拉、人民币消费同步进个人收支账本时，一律按公开汇率折算成日元入账，并保留原币备注
            await c.execute(
                """INSERT INTO charges(message_id, account, merchant, product, kind, amount, currency, period, charged_on, next_renewal, note)
                   VALUES ('m-fx', 'fx@example.com', 'OpenAI', 'Plus', 'subscription', 20, 'USD', 'month', '2026-11-20', NULL, ''),
                          ('m-fx', 'fx@example.com', 'Google One', '30TB', 'subscription', 399, 'TRY', 'month', '2026-11-20', NULL, ''),
                          ('m-fx', 'fx@example.com', '京东', '书', 'one_time', 100, 'CNY', 'none', '2026-11-20', NULL, '')"""
            )
            sync_out = await finance.sync_charges(c, sealer, "mail")
            assert sync_out["imported"] == 3
            mail_rows = await c.fetch("SELECT merchant, amount, currency, note FROM transactions WHERE source = 'mail' ORDER BY id")
            by_m = {r["merchant"]: (Decimal(str(r["amount"])), r["currency"], sealer.open(r["note"])) for r in mail_rows}
            assert by_m["OpenAI"][:2] == (Decimal("3170"), "JPY") and "原 20 USD" in by_m["OpenAI"][2]
            assert by_m["Google One"][:2] == (Decimal("1253"), "JPY") and "原 399 TRY" in by_m["Google One"][2]
            assert by_m["京东"][:2] == (Decimal("2375"), "JPY") and "原 100 CNY" in by_m["京东"][2]

            # 手记 / 助手写入普通账本（含里拉/美元/人民币）自动转日元
            t_try = await domains.create(
                c, domains.COLLECTIONS["transactions"],
                {"on_date": "2026-11-21", "direction": "支出", "amount": 399, "currency": "TRY", "category": "通讯订阅", "merchant": "Google One", "note": "月付"},
                sealer, "owner:me", "web",
            )
            assert t_try["currency"] == "JPY" and t_try["amount"] == 1253 and "原 399 TRY" in t_try["note"]

            t_cny = await domains.create(
                c, domains.COLLECTIONS["transactions"],
                {"on_date": "2026-11-21", "direction": "支出", "amount": 100, "currency": "CNY", "category": "餐饮", "merchant": "美团"},
                sealer, "owner:me", "web",
            )
            assert t_cny["currency"] == "JPY" and t_cny["amount"] == 2375 and "原 100 CNY" in t_cny["note"]

            # 人民币账户 / 人民币账本保留 CNY，不转成日元
            cny_acct = await domains.create(
                c, domains.COLLECTIONS["accounts"],
                {"name": "支付宝人民币账本", "kind": "电子钱包", "owner": "个人", "currency": "CNY"},
                sealer, "owner:me", "web",
            )
            t_cny_acct = await domains.create(
                c, domains.COLLECTIONS["transactions"],
                {"account_id": cny_acct["id"], "on_date": "2026-11-21", "direction": "支出", "amount": 88, "currency": "CNY", "category": "餐饮", "merchant": "瑞幸"},
                sealer, "owner:me", "web",
            )
            assert t_cny_acct["currency"] == "CNY" and t_cny_acct["amount"] == 88

            # 支付宝 CSV 导入（人民币账本）保持 CNY；通用 CSV 里拉导入折算成 JPY
            alipay_csv = "交易时间,交易分类,交易对方,商品说明,收/支,金额,交易状态,交易订单号\n2026-11-21 12:00:00,餐饮美食,美团,午饭,支出,40,交易成功,ALI_FX_1\n"
            await finance.import_csv(c, sealer, alipay_csv, "owner:me")
            ali_row = await c.fetchrow("SELECT amount, currency FROM transactions WHERE ext_id = 'ALI_FX_1'")
            assert ali_row["currency"] == "CNY" and Decimal(str(ali_row["amount"])) == Decimal("40")

            await finance.import_csv(c, sealer, "日期,金额,币种,商家,单号\n2026-11-21,10,GBP,London Cafe,CSV_GBP_1\n", "owner:me")
            gbp_row = await c.fetchrow("SELECT amount, currency, note FROM transactions WHERE ext_id = 'CSV_GBP_1'")
            assert gbp_row["currency"] == "JPY" and Decimal(str(gbp_row["amount"])) == Decimal("2080") and "原 10 GBP" in sealer.open(gbp_row["note"])
    finally:
        fx.invalidate_cache()


@pytest.mark.asyncio
async def test_commuter_pass_zero_yen_taps_estimate_tokyo_rail_fare():
    """用户明确要求（2026-11-19 & 2026-11-24）：所有交通卡（含 PASMO定期券）进出站 ¥0 刷卡照常配对估算车费入账。"""
    from test_overland_and_apple_pay import _FakeConn

    conn = _FakeConn()
    sealer = Sealer(base64.b64encode(b"0" * 32).decode())
    now_local = datetime(2026, 11, 20, 18, 10, tzinfo=ZoneInfo("Asia/Tokyo"))
    await connectors.ingest_overland(
        conn,
        sealer,
        {
            "locations": [
                {"type": "Feature", "geometry": {"type": "Point", "coordinates": [139.673997, 35.692123]}, "properties": {"timestamp": "2026-11-20T15:15:03+09:00", "horizontal_accuracy": 14.0}},
                {"type": "Feature", "geometry": {"type": "Point", "coordinates": [139.678572, 35.743803]}, "properties": {"timestamp": "2026-11-20T15:50:20+09:00", "horizontal_accuracy": 20.0}},
            ]
        },
    )
    r1 = await connectors.ingest_apple_pay(
        conn, sealer, {"events": [{"ext_id": "ap:pass-in", "occurred_at": "2026-11-20T15:15:04+09:00", "card": "PASMO定期券", "merchant": "", "amount": ""}]}, "key:hibi", now_local,
    )
    r2 = await connectors.ingest_apple_pay(
        conn, sealer, {"events": [{"ext_id": "ap:pass-out", "occurred_at": "2026-11-20T15:50:27+09:00", "card": "PASMO定期券", "merchant": "", "amount": ""}]}, "key:hibi", now_local,
    )
    assert r1 == {"imported": 0, "skipped": 0, "taps": 1}
    assert r2 == {"imported": 1, "skipped": 0, "taps": 1}
    assert len(conn.tx_rows) == 1
    assert conn.tx_rows[0][1] == Decimal("252")
    assert conn.tx_rows[0][2] == "JPY"
    assert conn.tx_rows[0][4] == "中野新橋 → 小竹向原（估算）"
