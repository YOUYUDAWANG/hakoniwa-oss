"""额度：HG 推来的额度、Colab、Grok 和各家余额怎么解析、怎么写库、什么时候提醒；采不到的不编数；页面、设置、管家都读得到。"""

from __future__ import annotations

import json
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation

import httpx
import pytest
import pytest_asyncio
from starlette.testclient import TestClient

from hakoniwa import domains, nenrin, quotas, server
from hakoniwa.auth import create_key
from hakoniwa.seal import Sealer

from fakes import FakeNenrin

NOW = datetime(2026, 11, 7, 3, 0, tzinfo=timezone.utc)      # 东京 11-07 12:00
TODAY = date(2026, 11, 7)
MS = lambda dt: int(dt.timestamp() * 1000)  # noqa: E731
def hg_reading(window="weekly", window_name="每周", remaining=66.0, seen=NOW - timedelta(minutes=10), reset=NOW + timedelta(days=4), order=0, **kw):
    """deploy/mac/hg-quota-push.py 交来的一条：HG 页面上显示的一个账号的一个窗口。"""
    return {"provider": "codex", "provider_name": "Codex (GPT)", "account_id": "acct1", "account": "yi…@gmail.com", "window": window,
            "window_name": window_name, "scope": "", "remaining": remaining, "reset_at": MS(reset) if reset else None, "observed_at": MS(seen), "order": order} | kw


def hg_push(*readings, at=NOW, **kw):
    return {"collected_at": at.isoformat(), "items": list(readings), "hidden": 0} | kw


@pytest_asyncio.fixture(loop_scope="session")
async def qclean(clean, pool):
    async with pool.acquire() as c:
        await c.execute("TRUNCATE quotas, quota_runs RESTART IDENTITY")
        await c.execute("DELETE FROM settings WHERE key LIKE 'quota.%'")
    yield
    async with pool.acquire() as c:
        await c.execute("TRUNCATE quotas, quota_runs RESTART IDENTITY")
        await c.execute("DELETE FROM settings WHERE key LIKE 'quota.%'")


# ---------- 解析：只记看到的数 ----------

def test_balance_apis_parse_and_bad_answers_record_no_number():
    assert quotas.parse_openrouter({"data": {"total_credits": 100.5, "total_usage": 25.75}})[0] | {} == \
        {"key": "credits", "name": "账户余额", "unit": "USD", "remaining": Decimal("74.75"), "total": Decimal("100.5")}
    ds = quotas.parse_deepseek({"is_available": True, "balance_infos": [{"currency": "CNY", "total_balance": "110.00", "granted_balance": "10", "topped_up_balance": "100"}]})
    assert ds == [{"key": "CNY", "name": "账户余额", "unit": "CNY", "remaining": Decimal("110.00"), "total": None}]
    assert quotas.parse_moonshot({"code": 0, "data": {"available_balance": 49.5, "voucher_balance": 46, "cash_balance": 3.5}})[0]["remaining"] == Decimal("49.5")


@pytest.mark.asyncio(loop_scope="session")
async def test_fetch_provider_reports_why_instead_of_guessing():
    seen = []

    def handler(req: httpx.Request) -> httpx.Response:
        seen.append(req.headers["authorization"])
        if req.url.host == "api.deepseek.com":
            return httpx.Response(401, json={"error": "bad key"})
        if req.url.host == "api.moonshot.cn":
            return httpx.Response(200, json={"data": {"something_else": 1}})
        return httpx.Response(200, json={"data": {"total_credits": 10, "total_usage": 9.5}})
    t = httpx.MockTransport(handler)
    ok = await quotas.fetch_provider(quotas.PROVIDERS["openrouter"], "sk-or-1", t)
    assert not ok.get("error") and ok["items"][0]["remaining"] == "0.5" and ok["items"][0]["auto_key"] == "api:openrouter:credits"
    bad = await quotas.fetch_provider(quotas.PROVIDERS["deepseek"], "sk-ds", t)
    assert "不认这把 key" in bad["error"] and bad["items"] == []
    odd = await quotas.fetch_provider(quotas.PROVIDERS["moonshot"], "sk-ms", t)
    assert "格式不认识" in odd["error"] and odd["items"] == []
    assert seen == ["Bearer sk-or-1", "Bearer sk-ds", "Bearer sk-ms"]


def test_manual_services_say_why_they_are_manual():
    assert "Billing" in quotas.why_manual("OpenAI API") and "Admin API" in quotas.why_manual("Anthropic API")
    # 回归：Colab、Grok 曾被误判成采不到（OCI 上的 colab 命令行、MacBook 上的 grok 命令行都能查），现在是自动来源
    assert quotas.why_manual("Colab Pro") is None and quotas.why_manual("Grok") is None and quotas.why_manual("DeepSeek") is None
    assert {"colab", "grok"} <= set(quotas.AUTO_SOURCES)


# ---------- Colab：colab 命令行的各个账号 ----------

COLAB_OUT = "Current balance: 964.36 compute units\nUsage rate: 11.77/hr\nActive assignments: 1\n"


def test_colab_usage_parses_balance_and_odd_output_records_no_number():
    assert quotas.parse_colab_usage(COLAB_OUT) == Decimal("964.36")
    assert quotas.parse_colab_usage("Current balance: 2,399.25 compute units") == Decimal("2399.25")
    with pytest.raises(ValueError):
        quotas.parse_colab_usage("Usage rate: 0.00/hr")


def _fake_colab(tmp_path):
    """假的 colab 命令行：snzw 有余额，midori 登录过期，acct3 没 token（不算登录了）。"""
    root = tmp_path / "accounts"
    for name, email in (("snzw", "user@example.com"), ("midori", None), ("acct3", None)):
        (root / name).mkdir(parents=True)
        if name != "acct3":
            (root / name / "token.json").write_text("{}")
        if email:
            (root / name / "dfs_credentials.json").write_text(json.dumps({"email": email, "user_id": "1"}))
    exe = tmp_path / "colab"
    exe.write_text('#!/bin/sh\n[ "$1" = usage ] || exit 2\n'
                   'case "$COLAB_ACCOUNT" in snzw) printf "Current balance: 964.36 compute units\\nUsage rate: 0.00/hr\\n";;\n'
                   '*) echo "Error: refresh token expired" >&2; exit 1;; esac\n')
    exe.chmod(0o755)
    return str(exe), str(root)


@pytest.mark.asyncio(loop_scope="session")
async def test_collect_colab_reads_each_logged_in_account(tmp_path):
    exe, root = _fake_colab(tmp_path)
    b = await quotas.collect_colab(exe, root)
    assert not b.get("error") and b["source"] == "colab"
    [it] = b["items"]
    assert it["auto_key"] == "colab:snzw" and it["service"] == "Colab" and it["unit"] == "CU" and it["remaining"] == "964.36"
    assert it["name"] == "snzw · sn…@gmail.com" and "snzw.hiro" not in json.dumps(b) and it["total"] is None
    assert it["reset_kind"] == "到期作废" and it["resets_on"] is None             # 命令行不给到期日，不编
    assert b["failed"] == [{"auto_key": "colab:midori", "error": "Error: refresh token expired"}]
    assert "没有 colab 命令行" in (await quotas.collect_colab(str(tmp_path / "nope"), root))["error"]
    assert "没有登录任何账号" in (await quotas.collect_colab(exe, str(tmp_path / "empty")))["error"]
    (tmp_path / "accounts" / "snzw" / "token.json").unlink()
    assert "refresh token expired" in (await quotas.collect_colab(exe, root))["error"]   # 全都没查到才算这次失败


# ---------- Grok：grok 命令行自带的 stdio 协议 ----------

GROK_BILLING = {"config": {"creditUsagePercent": 2.0, "currentPeriod": {"type": "USAGE_PERIOD_TYPE_WEEKLY", "start": "2026-11-02T13:34:03.374266+00:00",
                                                                        "end": "2026-11-09T13:34:03.374266+00:00"},
                           "onDemandCap": {"val": 0}, "onDemandUsed": {"val": 0}, "prepaidBalance": {"val": 0}, "isUnifiedBillingUser": True},
                "subscription_tier": "SuperGrok Heavy"}


def test_grok_billing_becomes_a_weekly_percent_quota():
    [it] = quotas.parse_grok_billing(GROK_BILLING)
    assert it["auto_key"] == "grok:credits" and it["service"] == "Grok" and it["name"] == "SuperGrok Heavy · 每周额度"
    assert it["unit"] == "%" and Decimal(it["remaining"]) == 98 and it["total"] == "100" and it["reset_kind"] == "定期重置"
    assert it["resets_on"] == "2026-11-09" and it["resets_at"].startswith("2026-11-09T13:34:03")
    with pytest.raises((KeyError, ValueError)):
        quotas.parse_grok_billing({"config": {}})


def test_grok_billing_zero_and_missing_usage_contract():
    # 显式 0 / 0.0 正常得 100%
    for raw_zero in (0, 0.0, "0"):
        sample = {"config": {**GROK_BILLING["config"], "creditUsagePercent": raw_zero}, "subscription_tier": "SuperGrok Heavy"}
        [it] = quotas.parse_grok_billing(sample)
        assert Decimal(it["remaining"]) == 100 and it["resets_on"] == "2026-11-09"

    # 周重置后 proto3 省略默认 0%：周期完整有效 + 计费契约标记齐全 -> 按 0% 用量计（余额 100%）
    omitted_cfg = {k: v for k, v in GROK_BILLING["config"].items() if k != "creditUsagePercent"}
    [reset_it] = quotas.parse_grok_billing({"config": omitted_cfg, "subscription_tier": "SuperGrok Heavy"})
    assert Decimal(reset_it["remaining"]) == 100 and reset_it["resets_on"] == "2026-11-09" and reset_it["reset_kind"] == "定期重置"

    # 其余缺键、周期残缺/异常或显式 null/非法类型绝不当成 0%
    bad_payloads = [
        {"config": {}},
        {"config": {"currentPeriod": {"type": "USAGE_PERIOD_TYPE_WEEKLY", "end": "2026-12-07T13:34:03+00:00"}}, "subscription_tier": "SuperGrok Heavy"},
        {"config": {"currentPeriod": {"type": "USAGE_PERIOD_TYPE_WEEKLY", "start": "2026-11-30T13:34:03+00:00"}}, "subscription_tier": "SuperGrok Heavy"},
        {"config": {"currentPeriod": {"type": "USAGE_PERIOD_TYPE_WEEKLY", "start": "2026-12-07T13:34:03+00:00", "end": "2026-11-30T13:34:03+00:00"}}, "subscription_tier": "SuperGrok Heavy"},
        {"config": {"currentPeriod": {"type": "USAGE_PERIOD_TYPE_UNKNOWN", "start": "2026-11-30T13:34:03+00:00", "end": "2026-12-07T13:34:03+00:00"}}, "subscription_tier": "SuperGrok Heavy"},
        {"config": {"currentPeriod": {"type": "USAGE_PERIOD_TYPE_WEEKLY", "start": "2026-11-30T13:34:03+00:00", "end": "2026-12-07T13:34:03+00:00"}}},
        {"config": {**omitted_cfg, "creditUsagePercent": None}, "subscription_tier": "SuperGrok Heavy"},
        {"config": {**omitted_cfg, "creditUsagePercent": True}, "subscription_tier": "SuperGrok Heavy"},
        {"config": {**omitted_cfg, "creditUsagePercent": "not-a-number"}, "subscription_tier": "SuperGrok Heavy"},
        {"config": {**omitted_cfg, "creditUsagePercent": -1}, "subscription_tier": "SuperGrok Heavy"},
    ]
    for bad in bad_payloads:
        with pytest.raises((KeyError, ValueError, InvalidOperation)):
            quotas.parse_grok_billing(bad)


def _fake_grok(tmp_path, mode, payload=None):
    """假的 grok：只会 initialize 和 _x.ai/billing；mode=nomethod 时像旧版本一样说没这个方法。"""
    exe = tmp_path / f"grok-{mode}"
    billing_json = json.dumps(GROK_BILLING if payload is None else payload)
    exe.write_text("#!/usr/bin/env python3\n" + f"""
import json, sys
assert sys.argv[1:] == ["agent", "--no-leader", "stdio"], sys.argv
for line in sys.stdin:
    m = json.loads(line)
    if m["method"] == "initialize":
        out = {{"jsonrpc": "2.0", "id": m["id"], "result": {{"protocolVersion": 1}}}}
        print(json.dumps({{"jsonrpc": "2.0", "method": "_x.ai/mcp/servers_updated", "params": {{}}}}), flush=True)
    elif m["method"] == "_x.ai/billing" and {mode!r} != "nomethod":
        out = {{"jsonrpc": "2.0", "id": m["id"], "result": {billing_json!r}}}
        out["result"] = json.loads(out["result"])
    else:
        out = {{"jsonrpc": "2.0", "id": m["id"], "error": {{"code": -32601, "message": "Method not found"}}}}
    print(json.dumps(out), flush=True)
""")
    exe.chmod(0o755)
    return str(exe)


@pytest.mark.asyncio(loop_scope="session")
async def test_collect_grok_asks_the_cli_over_stdio(tmp_path):
    b = await quotas.collect_grok(_fake_grok(tmp_path, "ok"))
    assert not b.get("error") and b["source"] == "grok" and b["items"][0]["remaining"] == "98.0" and b["items"][0]["checked_at"]
    # 重置后省略 creditUsagePercent 且周期完整：正常采集到 100%
    reset_payload = {
        "config": {k: v for k, v in GROK_BILLING["config"].items() if k != "creditUsagePercent"},
        "subscription_tier": "SuperGrok Heavy",
    }
    reset = await quotas.collect_grok(_fake_grok(tmp_path, "reset_zero", reset_payload))
    assert not reset.get("error") and reset["items"][0]["remaining"] == "100"
    # 缺键且周期残缺：明确报错并附脱敏结构（字段存在性、周期枚举、键名），不泄原始值
    broken_payload = {
        "config": {"currentPeriod": {"type": "USAGE_PERIOD_TYPE_WEEKLY", "end": "2026-12-07T13:34:03+00:00"}},
        "subscription_tier": "secret-tier-value",
    }
    broken = await quotas.collect_grok(_fake_grok(tmp_path, "broken", broken_payload))
    assert broken["items"] == []
    assert "缺少 creditUsagePercent" in broken["error"]
    assert "usage=missing" in broken["error"]
    assert "period=USAGE_PERIOD_TYPE_WEEKLY(start=no,end=yes)" in broken["error"]
    assert "secret-tier-value" not in broken["error"]
    old = await quotas.collect_grok(_fake_grok(tmp_path, "nomethod"))
    assert "没有 _x.ai/billing" in old["error"] and old["items"] == []
    assert "没回话就退出了" in (await quotas.collect_grok("/usr/bin/true"))["error"]


# ---------- 写库 ----------

@pytest.mark.asyncio(loop_scope="session")
async def test_ingest_upserts_marks_missing_and_keeps_user_edits(pool, qclean):
    at = NOW.isoformat()
    first = quotas.hg_batch(hg_push(hg_reading(seen=NOW - timedelta(hours=2)), hg_reading(window="daily", window_name="每日", remaining=88.0, order=1)))
    items = first["items"]
    async with pool.acquire() as c:
        assert await quotas.ingest(c, first) == {"items": 2, "gone": 0}
        week = await c.fetchrow("SELECT * FROM quotas WHERE auto_key LIKE '%:weekly'")
        assert week["source"] == "auto:hg" and week["remaining"] == Decimal("66.00") and week["checked_at"] == NOW - timedelta(hours=2)
        await c.execute("UPDATE quotas SET warn_below = 30, note = '主力账号' WHERE id = $1", week["id"])
        # 第二次：每周窗口剩得更少了，每日窗口没再出现
        later = quotas.hg_batch(hg_push(hg_reading(remaining=25.0, seen=NOW)))
        assert await quotas.ingest(c, later) == {"items": 1, "gone": 1}
        week = await c.fetchrow("SELECT * FROM quotas WHERE id = $1", week["id"])
        assert week["remaining"] == 25 and week["warn_below"] == 30 and week["note"] == "主力账号" and week["checked_at"] == NOW
        assert await c.fetchval("SELECT auto_error FROM quotas WHERE auto_key LIKE '%:daily'") == "这次采集没再看到它"
        # 失败的一次只记一笔，数不动
        await quotas.ingest(c, quotas.hg_batch(hg_push(error="RuntimeError: HG 的 snapshot() 超时")))
        run = await c.fetchrow("SELECT * FROM quota_runs WHERE source = 'hg'")
        assert not run["ok"] and "超时" in run["error"] and await c.fetchval("SELECT remaining FROM quotas WHERE id = $1", week["id"]) == 25
        with pytest.raises(ValueError):
            await quotas.ingest(c, {"source": "evil", "collected_at": at, "items": []})
        with pytest.raises(ValueError):   # 来源和 auto_key 前缀要对得上
            await quotas.ingest(c, {"source": "colab", "collected_at": at, "items": items})


@pytest.mark.asyncio(loop_scope="session")
async def test_ingest_one_failed_account_keeps_its_number_and_says_why(pool, qclean, tmp_path):
    exe, root = _fake_colab(tmp_path)
    (tmp_path / "accounts" / "acct3" / "token.json").write_text("{}")
    async with pool.acquire() as c:
        # 第一次 midori 也查到了
        first = {"source": "colab", "via": "本机 colab 命令行", "collected_at": NOW.isoformat(), "items": [
            {"auto_key": "colab:midori", "service": "Colab", "name": "midori", "unit": "CU", "remaining": "224.22", "total": None,
             "resets_on": None, "resets_at": None, "reset_kind": "到期作废", "checked_at": NOW.isoformat()}]}
        assert await quotas.ingest(c, first) == {"items": 1, "gone": 0}
        b = await quotas.collect_colab(exe, root)
        assert len(b["failed"]) == 2
        assert await quotas.ingest(c, b) == {"items": 1, "gone": 0, "failed": 2}
        mid = await c.fetchrow("SELECT * FROM quotas WHERE auto_key = 'colab:midori'")
        assert mid["remaining"] == Decimal("224.22") and mid["checked_at"] == NOW and "refresh token expired" in mid["auto_error"]
        run = await c.fetchrow("SELECT * FROM quota_runs WHERE source = 'colab'")
        assert run["ok"] and run["items"] == 1 and "midori：Error: refresh token expired" in run["error"]
        d = await quotas.digest(c, TODAY, NOW)
        st = {i["name"]: i["status"] for i in d["items"]}
        assert st == {"midori": "gone", "snzw · sn…@gmail.com": "ok"} and any("这次没查到" in x["text"] for x in d["stale"])
        # 下次查到了就恢复
        assert await quotas.ingest(c, first | {"collected_at": (NOW + timedelta(minutes=30)).isoformat()}) == {"items": 1, "gone": 1}
        assert await c.fetchval("SELECT auto_error FROM quotas WHERE auto_key = 'colab:midori'") == ""


@pytest.mark.asyncio(loop_scope="session")
async def test_manual_edit_of_numbers_moves_last_checked_but_a_note_does_not(pool, qclean, settings):
    sealer = Sealer(settings.seal_key.get_secret_value())
    c_ = domains.get_collection("quotas")
    async with pool.acquire() as c:
        q = await domains.create(c, c_, {"service": "Colab", "name": "Colab Pro", "unit": "CU", "remaining": "42.5", "total": "100",
                                         "resets_on": "2026-12-01", "reset_kind": "到期作废"}, sealer, "owner:test", "web")
        await c.execute("UPDATE quotas SET checked_at = now() - interval '40 days' WHERE id = $1", q["id"])
        await domains.update(c, c_, q["id"], {"note": "学校的作业用"}, sealer, actor="test")
        assert (await c.fetchval("SELECT now() - checked_at FROM quotas WHERE id = $1", q["id"])).days >= 39
        await domains.update(c, c_, q["id"], {"remaining": "40"}, sealer, actor="test")
        assert (await c.fetchval("SELECT now() - checked_at FROM quotas WHERE id = $1", q["id"])).total_seconds() < 60
        with pytest.raises(domains.Invalid):
            await domains.create(c, c_, {"service": "Grok", "reset_kind": "随便"}, sealer, "owner:test", "web")


# ---------- 提醒 ----------

def row(**kw):
    base = {"service": "Colab", "name": "Colab Pro", "unit": "CU", "remaining": Decimal("50"), "total": Decimal("100"), "warn_below": None,
            "resets_on": None, "resets_at": None, "reset_kind": "定期重置", "archived": False, "auto_key": None, "auto_error": "", "checked_at": NOW}
    return base | kw


def test_judge_rules():
    j = lambda **kw: quotas.judge(row(**kw), TODAY, NOW)  # noqa: E731
    assert j()["status"] == "ok" and j()["alert"] is None
    low = j(remaining=Decimal("15"), resets_on=date(2026, 11, 20))
    assert low["status"] == "low" and "还剩 15 CU / 100 CU" in low["alert"] and "2026-11-20 重置（13 天后）" in low["alert"]
    # 一天内就重置的窗口（Codex 5 小时、每日），快用完也不提醒
    assert j(remaining=Decimal("5"), unit="%", resets_at=NOW + timedelta(hours=3), resets_on=TODAY)["status"] == "low_soon_reset"
    assert j(remaining=Decimal("0"))["status"] == "exhausted"
    # 自己定的提醒线优先：没有总量的余额
    assert j(total=None, unit="USD", remaining=Decimal("4"), warn_below=Decimal("5"), reset_kind="不重置")["status"] == "low"
    assert j(total=None, unit="USD", remaining=Decimal("4"), reset_kind="不重置")["status"] == "ok"
    exp = j(reset_kind="到期作废", resets_on=TODAY + timedelta(days=10))
    assert exp["status"] == "expiring" and "10 天后（2026-11-17）到期作废" in exp["alert"]
    assert j(reset_kind="到期作废", resets_on=TODAY - timedelta(days=2))["status"] == "expired"
    # 快作废的又剩得少：要紧的是还有没用完的，按快作废说
    both = j(reset_kind="到期作废", resets_on=TODAY + timedelta(days=8), remaining=Decimal("12"))
    assert both["status"] == "expiring" and both["alert"] == "Colab · Colab Pro：8 天后（2026-11-15）到期作废，还剩 12 CU / 100 CU"
    # 过了重置点的不提醒（记的是重置前的数），只算旧
    past = j(remaining=Decimal("3"), auto_key="cpa:x", resets_at=NOW - timedelta(hours=1), resets_on=TODAY)
    assert past["status"] == "past_reset" and past["alert"] is None and "已过重置点" in past["stale"]
    assert j(checked_at=NOW - timedelta(days=45))["stale"].endswith("该更新了")
    assert j(auto_error="这次采集没再看到它", auto_key="cpa:y")["status"] == "gone"
    assert j(archived=True, remaining=Decimal("0"))["alert"] is None


@pytest.mark.asyncio(loop_scope="session")
async def test_digest_orders_alerts_and_labels_manual_items(pool, qclean):
    async with pool.acquire() as c:
        await c.execute("""INSERT INTO quotas(service, name, unit, remaining, total, resets_on, reset_kind, created_by) VALUES
            ('Colab', 'Colab Pro', 'CU', 30, 100, '2026-11-12', '到期作废', 't'),
            ('Grok', 'SuperGrok', '次', 2, 50, '2026-11-30', '定期重置', 't'),
            ('OpenAI API', '', 'USD', 0, NULL, NULL, '不重置', 't')""")
        d = await quotas.digest(c, TODAY, NOW)
    assert [a["service"] for a in d["alerts"]] == ["OpenAI API", "Grok", "Colab"]   # 用完 > 快用完 > 快作废
    colab = next(i for i in d["items"] if i["service"] == "Colab")
    assert colab["how"] == "手工" and colab["days_left"] == 5 and colab["ratio"] == 0.3
    assert "Billing" in next(i for i in d["items"] if i["service"] == "OpenAI API")["why_manual"]


# ---------- 页面、设置、管家 ----------

@pytest.fixture
def wired(monkeypatch):
    fake = FakeNenrin()
    real_n = nenrin.NenrinClient
    monkeypatch.setattr(server, "NenrinClient", lambda s: real_n(s, transport=httpx.MockTransport(fake.handler)))
    return fake


@pytest.mark.asyncio(loop_scope="session")
async def test_pages_keys_and_refresh(pool, qclean, settings, wired, monkeypatch):
    async with pool.acquire() as c:
        reader = await create_key(c, "reader", ["read"])
        await c.execute("INSERT INTO quotas(service, name, unit, remaining, total, reset_kind, warn_below, created_by) VALUES ('Grok', 'SuperGrok', '次', 3, 50, '定期重置', 5, 't')")

    async def fake_fetch(p, api_key, transport=None):
        assert api_key == "sk-ds-secret-1234"
        return {"source": p.key, "via": "OCI 直连", "collected_at": NOW.isoformat(),
                "items": [{"auto_key": f"api:{p.key}:CNY", "service": p.service, "name": "账户余额", "unit": "CNY", "remaining": "12.5", "total": None,
                           "resets_on": None, "resets_at": None, "reset_kind": "不重置", "checked_at": NOW.isoformat()}]}
    monkeypatch.setattr(quotas, "fetch_provider", fake_fetch)

    async def fake_colab(colab_bin=None, accounts_dir=None):
        return {"source": "colab", "via": "本机 colab 命令行", "collected_at": NOW.isoformat(), "failed": [],
                "items": [{"auto_key": "colab:snzw", "service": "Colab", "name": "snzw", "unit": "CU", "remaining": "964.36", "total": None,
                           "resets_on": None, "resets_at": None, "reset_kind": "到期作废", "checked_at": NOW.isoformat()}]}
    monkeypatch.setattr(quotas, "collect_colab", fake_colab)
    with TestClient(server.build_app(settings.model_copy(update={"dev_owner": True})), client=("127.0.0.1", 5000)) as tc:
        h = {"Authorization": f"Bearer {reader}"}
        j = tc.get("/api/quotas", headers=h).json()
        assert [a["service"] for a in j["alerts"]] == ["Grok"] and {m["service"] for m in j["manual"]} == {"OpenAI API", "Anthropic API", "Gemini API"}
        src = {s["source"]: s for s in j["sources"]}
        assert src["deepseek"]["needs_key"] and not src["deepseek"]["has_key"] and not src["hg"]["needs_key"] and "cpa" not in src
        assert src["colab"]["refreshable"] and not src["colab"]["needs_key"] and "grok" in src and not src["grok"].get("refreshable")
        assert tc.get("/api/today", headers=h).json()["quotas_due"][0]["service"] == "Grok"   # 今天页和早报用的同一份
        # key 只有本人能填；页面上只看到尾号
        assert tc.post("/api/quotas/keys", json={"provider": "deepseek", "api_key": "x"}, headers=h).status_code == 403
        assert tc.post("/api/quotas/keys", json={"provider": "nope", "api_key": "x"}).status_code == 400
        r = tc.post("/api/quotas/keys", json={"provider": "deepseek", "api_key": "sk-ds-secret-1234"})
        assert r.status_code == 200, r.text
        ds = next(s for s in r.json()["sources"] if s["source"] == "deepseek")
        assert ds["has_key"] and ds["key_tail"] == "1234" and "sk-ds-secret" not in r.text
        r = tc.post("/api/quotas/refresh")
        assert r.status_code == 200, r.text
        assert r.json()["refreshed"]["deepseek"] == {"items": 1, "gone": 0} and r.json()["refreshed"]["colab"] == {"items": 1, "gone": 0}
        assert next(i for i in r.json()["items"] if i["service"] == "Colab")["how"] == "自动 · Colab（OCI 上的 colab 命令行）"
        item = next(i for i in r.json()["items"] if i["service"] == "DeepSeek")
        assert item["remaining"] == 12.5 and item["auto"] and item["how"].startswith("自动")
        assert tc.post("/api/quotas/keys", json={"provider": "deepseek", "clear": True}).status_code == 200
    async with pool.acquire() as c:
        assert await c.fetchval("SELECT count(*) FROM settings WHERE key = 'quota.key.deepseek'") == 0
        assert await c.fetchval("SELECT count(*) FROM audit_log WHERE action = 'quota_key'") == 2


@pytest.mark.asyncio(loop_scope="session")
async def test_cli_ingest_records_failed_collections_too(pool, qclean, settings, monkeypatch, capsys):
    """回归：采集失败（ssh 连不上）时命令行只打印错误不写库，页面一直显示上次成功。"""
    import io
    import json
    import sys

    import asyncpg

    from hakoniwa import cli

    async def conn():
        return await asyncpg.connect(settings.dsn)
    monkeypatch.setattr(cli, "_jconn", conn)
    ok = {"source": "grok", "via": "本机 grok 命令行", "collected_at": NOW.isoformat(), "items": [_quota_item("grok:credits", timedelta(0), NOW)]}
    bad = {"source": "grok", "via": "本机 grok 命令行", "collected_at": (NOW + timedelta(hours=1)).isoformat(), "error": "ssh: Could not resolve hostname", "items": []}
    for batch in (ok, bad):
        monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps([batch], ensure_ascii=False)))
        await cli.quota_ingest(None)
    async with pool.acquire() as c:
        run = await c.fetchrow("SELECT * FROM quota_runs WHERE source = 'grok'")
        assert not run["ok"] and "resolve hostname" in run["error"] and await c.fetchval("SELECT count(*) FROM quotas") == 1
    assert "Could not resolve" in capsys.readouterr().out


@pytest.mark.asyncio(loop_scope="session")
async def test_cli_collect_prints_grok_and_colab_batches(monkeypatch, capsys):
    import argparse

    from hakoniwa import cli

    async def grok(grok_bin=None, tz="Asia/Tokyo", timeout=45):
        return {"source": "grok", "collected_at": NOW.isoformat(), "items": []}

    async def colab(colab_bin=None, accounts_dir=None):
        return {"source": "colab", "collected_at": NOW.isoformat(), "error": "没登录"}
    monkeypatch.setattr(quotas, "collect_grok", grok)
    monkeypatch.setattr(quotas, "collect_colab", colab)
    await cli.quota_collect(argparse.Namespace(sources=["grok", "colab"], ingest=False))
    assert [b["source"] for b in json.loads(capsys.readouterr().out)] == ["grok", "colab"]


# ---------- 2026-11-11 ACT-302：API 探针重试、停更的自动额度归档 ----------

@pytest.mark.asyncio(loop_scope="session")
async def test_fetch_provider_retries_once_on_transient_errors(monkeypatch):
    monkeypatch.setattr(quotas, "RETRY_PAUSE", 0)
    calls = {"n": 0}

    def flaky(req: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        if calls["n"] == 1:
            raise httpx.ConnectTimeout("slow", request=req)
        return httpx.Response(200, json={"data": {"total_credits": 10, "total_usage": 4}})
    ok = await quotas.fetch_provider(quotas.PROVIDERS["openrouter"], "sk-or-1", httpx.MockTransport(flaky))
    assert calls["n"] == 2 and not ok.get("error") and ok["items"][0]["remaining"] == "6"

    calls["n"] = 0

    def five_hundred_then_ok(req: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        return httpx.Response(503) if calls["n"] == 1 else httpx.Response(200, json={"is_available": True, "balance_infos": [{"currency": "CNY", "total_balance": "5"}]})
    assert not (await quotas.fetch_provider(quotas.PROVIDERS["deepseek"], "k", httpx.MockTransport(five_hundred_then_ok))).get("error") and calls["n"] == 2

    calls["n"] = 0

    def always_down(req: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        return httpx.Response(502)
    bad = await quotas.fetch_provider(quotas.PROVIDERS["moonshot"], "k", httpx.MockTransport(always_down))
    assert calls["n"] == 2 and "HTTP 502" in bad["error"] and bad["items"] == []     # 试两次就放弃，不一直耗着

    calls["n"] = 0

    def unauthorized(req: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        return httpx.Response(401)
    assert "不认这把 key" in (await quotas.fetch_provider(quotas.PROVIDERS["openrouter"], "k", httpx.MockTransport(unauthorized)))["error"] and calls["n"] == 1   # 认证错不重试


@pytest.mark.asyncio(loop_scope="session")
async def test_collect_api_runs_providers_together_and_one_failure_does_not_block_others(pool, qclean, settings, monkeypatch):
    monkeypatch.setattr(quotas, "RETRY_PAUSE", 0)
    s = Sealer(settings.seal_key.get_secret_value())
    async with pool.acquire() as c:
        await quotas.save_key(c, s, "openrouter", "sk-or-1", "test")
        await quotas.save_key(c, s, "deepseek", "sk-ds", "test")

        def handler(req: httpx.Request) -> httpx.Response:
            if req.url.host == "api.deepseek.com":
                raise httpx.ReadTimeout("hang", request=req)
            return httpx.Response(200, json={"data": {"total_credits": 10, "total_usage": 1}})
        got = {b["source"]: b for b in await quotas.collect_api(c, s, httpx.MockTransport(handler))}
    assert got["openrouter"]["items"][0]["remaining"] == "9" and "ReadTimeout" in got["deepseek"]["error"]


def _quota_item(key, age, now, name=None):
    return {"auto_key": key, "service": "Codex", "name": name or key, "unit": "%", "remaining": "50", "total": "100", "resets_on": None, "resets_at": None,
            "reset_kind": "定期重置", "checked_at": (now - age).isoformat()}


@pytest.mark.asyncio(loop_scope="session")
async def test_retire_stale_archives_only_retired_source_rows_with_history_and_rollback(pool, qclean):
    """只归档「来源采集成功、却不再报这一条、且一天没新数」的退役行：先存 row_history，幂等，能放回；仍在报数的、刚丢的、手工的都不碰。"""
    now = datetime.now(timezone.utc)                 # retire_stale 用库里的 now()，这里也用真实时间
    live = _quota_item("colab:live", timedelta(hours=1), now)
    stale_but_reported = _quota_item("colab:idle", timedelta(days=20), now)     # 账号没流量、数很旧，但来源还在报它：不碰（页面上标过期就够）
    retired = _quota_item("colab:oldscheme", timedelta(days=3), now)
    just_dropped = _quota_item("colab:justdropped", timedelta(hours=2), now)
    async with pool.acquire() as c:
        await quotas.ingest(c, {"source": "colab", "via": "本机 colab 命令行", "collected_at": (now - timedelta(hours=1)).isoformat(),
                                "items": [live, stale_but_reported, retired, just_dropped]})
        await c.execute("INSERT INTO quotas(service, name, unit, remaining, checked_at, created_by) VALUES ('手工', '手工很旧', 'CU', 5, now() - interval '90 days', 'test')")
        got = await quotas.ingest(c, {"source": "colab", "via": "本机 colab 命令行", "collected_at": now.isoformat(), "items": [live, stale_but_reported]})
        assert got == {"items": 2, "gone": 2}
        # HG 的条目不归档：HG 页面上的条目本来就时有时无，归档了它再显示时这边就看不到了
        await quotas.ingest(c, quotas.hg_batch(hg_push(hg_reading(seen=now - timedelta(days=3)), at=now - timedelta(hours=1))))
        assert (await quotas.ingest(c, quotas.hg_batch(hg_push(at=now))))["gone"] == 1
        dry = await quotas.retire_stale(c, dry_run=True)
        assert [r["auto_key"] for r in dry] == ["colab:oldscheme"] and await c.fetchval("SELECT count(*) FROM quotas WHERE archived") == 0       # dry-run 不改
        done = await quotas.retire_stale(c)
        assert [r["auto_key"] for r in done] == ["colab:oldscheme"]
        row = await c.fetchrow("SELECT archived, note, checked_at FROM quotas WHERE auto_key = 'colab:oldscheme'")
        assert row["archived"] and "来源不再报这一条" in row["note"] and row["checked_at"] == now - timedelta(days=3)    # checked_at 不被动
        snap = await c.fetchrow("SELECT before FROM row_history WHERE tbl='quotas' AND actor=$1", quotas.RETIRE_ACTOR)
        before = snap["before"] if isinstance(snap["before"], dict) else json.loads(snap["before"])
        assert before["auto_key"] == "colab:oldscheme" and before["archived"] is False and before["note"] == ""      # 改前整行
        assert await c.fetchval("SELECT count(*) FROM quotas WHERE archived") == 1                                              # 其余一条没动
        assert await c.fetchval("SELECT NOT archived FROM quotas WHERE auto_key = 'colab:idle'")
        assert await c.fetchval("SELECT NOT archived FROM quotas WHERE auto_key = 'colab:justdropped'")              # 刚丢的先留着
        assert await c.fetchval("SELECT NOT archived AND auto_error <> '' FROM quotas WHERE source = 'auto:hg'")               # HG 不再显示的：标着，但不归档
        assert await quotas.retire_stale(c) == []                                                                              # 幂等
        # --days 才会把「还在报但太旧」的也归档
        assert [r["auto_key"] for r in await quotas.retire_stale(c, 7)] == ["colab:idle"]
        # 回滚：放回改前的样子
        assert sorted(await quotas.unretire(c)) == sorted([r["id"] for r in await c.fetch("SELECT id FROM quotas WHERE auto_key IN ('colab:oldscheme', 'colab:idle')")])
        assert await c.fetchval("SELECT count(*) FROM quotas WHERE archived") == 0 and await c.fetchval("SELECT note FROM quotas WHERE auto_key = 'colab:oldscheme'") == ""


@pytest.mark.asyncio(loop_scope="session")
async def test_retire_stale_ratio_matches_the_scoring_query_and_reappearing_keys_recover(pool, qclean):
    now = datetime.now(timezone.utc)
    keep, gone = _quota_item("colab:acct", timedelta(minutes=5), now), _quota_item("grok:old", timedelta(days=5), now)
    async with pool.acquire() as c:
        await quotas.ingest(c, {"source": "grok", "via": "x", "collected_at": (now - timedelta(hours=2)).isoformat(), "items": [gone]})
        await quotas.ingest(c, {"source": "grok", "via": "x", "collected_at": (now - timedelta(hours=1)).isoformat(), "items": [_quota_item("grok:new", timedelta(minutes=5), now)]})
        sql = """SELECT count(*) FILTER (WHERE auto_error = '' AND checked_at >= now() - interval '24 hours') AS ok, count(*) AS total
                 FROM quotas WHERE auto_key IS NOT NULL AND auto_key <> '' AND NOT archived"""
        assert tuple(await c.fetchrow(sql)) == (1, 2)                       # 旧键没人报了：拖低比例
        await quotas.retire_stale(c)
        assert tuple(await c.fetchrow(sql)) == (1, 1)                       # 归档后只剩活的
        # 来源又报了它：数据照常更新（archived 保持用户/归档的决定，不被采集器悄悄翻回）
        await quotas.ingest(c, {"source": "grok", "via": "x", "collected_at": now.isoformat(), "items": [gone, _quota_item("grok:new", timedelta(minutes=1), now)]})
        assert await c.fetchval("SELECT archived FROM quotas WHERE auto_key = 'grok:old'") and await c.fetchval("SELECT auto_error FROM quotas WHERE auto_key = 'grok:old'") == ""
        assert keep["auto_key"] == "colab:acct"


@pytest.mark.asyncio(loop_scope="session")
async def test_cli_quota_retire_stale_lists_marks_and_rolls_back(pool, qclean, settings, monkeypatch, capsys):
    import argparse

    import asyncpg

    from hakoniwa import cli
    from hakoniwa.db import _init_conn

    async def conn():
        c = await asyncpg.connect(settings.dsn)
        await _init_conn(c)                                  # 和线上的 _jconn 一样带 jsonb 编解码
        return c
    monkeypatch.setattr(cli, "_jconn", conn)
    now = datetime.now(timezone.utc)
    async with pool.acquire() as c:
        for hours, items in ((3, [_quota_item("colab:cccccccccc", timedelta(days=30), now), _quota_item("colab:keepkeep00", timedelta(minutes=5), now)]),
                             (1, [_quota_item("colab:keepkeep00", timedelta(minutes=1), now)])):
            await quotas.ingest(c, {"source": "colab", "via": "x", "collected_at": (now - timedelta(hours=hours)).isoformat(), "items": items})
    ns = lambda **kw: argparse.Namespace(**({"days": None, "dry_run": False, "rollback": False} | kw))  # noqa: E731
    await cli.quota_retire_stale(ns(dry_run=True))
    assert "可标记 1 条" in capsys.readouterr().out
    await cli.quota_retire_stale(ns())
    assert "已标记 1 条" in capsys.readouterr().out
    async with pool.acquire() as c:
        assert await c.fetchval("SELECT archived FROM quotas WHERE auto_key = 'colab:cccccccccc'")
    await cli.quota_retire_stale(ns(rollback=True))
    assert "已放回 1 条" in capsys.readouterr().out
    async with pool.acquire() as c:
        assert not await c.fetchval("SELECT archived FROM quotas WHERE auto_key = 'colab:cccccccccc'")


# ---------- 额度条和 HG 管理台同步（2026-11-15） ----------

def _hg_env(pool, settings):
    from hakoniwa import events
    return events.Env(pool, Sealer(settings.seal_key.get_secret_value()), settings, None, None, None, lambda: TODAY)


async def _push_hg(env, payload):
    """和 Mac mini 上的推送脚本一样：一条 hg/quota 事件进 /api/ingest 的那个入口，再由调度器按规则落库。"""
    from hakoniwa import events
    async with env.pool.acquire() as c:
        await events.ingest(c, env.sealer, source="hg", kind="quota", payload=payload, actor="key:mac-collector-macmini", urgency="quiet")
    return await events.route_pending(env)


HG_PAGE = (   # HG 页面上的顺序：Claude 的 5 小时、每周，Codex 的 5 小时、次窗口。不是按「谁快用完」排的
    dict(provider="claude", provider_name="Claude", account_id="c1", account="fu…@gmail.com · 主力", window="five_hour", window_name="5 小时", remaining=95, order=0),
    dict(provider="claude", provider_name="Claude", account_id="c1", account="fu…@gmail.com · 主力", window="weekly", window_name="每周", remaining=34, order=1),
    dict(provider="codex", window="five_hour", window_name="5 小时", remaining=0, order=2),
    dict(provider="codex", window="secondary", window_name="次窗口", remaining=100, reset=None, order=3),
)


@pytest.mark.asyncio(loop_scope="session")
async def test_hg_push_lands_as_quota_rows_and_the_bar_shows_what_hg_shows(pool, qclean, settings):
    """用户 2026-11-15：「那个额度条 我觉得就是和HG上面的同步就可以 同步显示HG上面的那些东西」。
    HG 推来几条，额度条就是这几条、同一个顺序；HG 下一次不再显示的，额度条也不显示；别的来源的额度不混进来。"""
    from hakoniwa import observatory

    env = _hg_env(pool, settings)
    async with pool.acquire() as c:   # 别的来源和手工登记的额度：照旧在表里，但不进这一排
        await quotas.ingest(c, {"source": "colab", "via": "本机 colab 命令行", "collected_at": NOW.isoformat(), "items": [_quota_item("colab:snzw", timedelta(0), NOW)]})
        await c.execute("INSERT INTO quotas(service, name, unit, remaining, total, created_by) VALUES ('OpenAI API', '手工登记', 'USD', 1, 50, 't')")
    stats = await _push_hg(env, hg_push(*(hg_reading(**r) for r in HG_PAGE), hidden=19))
    assert stats["routed"] == 1 and stats["notified"] == 0
    async with pool.acquire() as c:
        ev = await c.fetchrow("SELECT status, routed_to, urgency, note FROM events WHERE source = 'hg'")
        assert (ev["status"], ev["routed_to"], ev["urgency"]) == ("routed", "quotas", "quiet") and json.loads(ev["note"]) == {"items": 4, "gone": 0, "hidden": 19}
        rows = await c.fetch("SELECT * FROM quotas WHERE source = 'auto:hg' ORDER BY sort_order")
        assert [r["auto_key"] for r in rows] == ["hg:claude:c1:five_hour", "hg:claude:c1:weekly", "hg:codex:acct1:five_hour", "hg:codex:acct1:secondary"]
        assert [(r["service"], r["name"], r["unit"], r["remaining"]) for r in rows[:2]] == [
            ("Claude", "fu…@gmail.com · 主力 · 5 小时", "%", Decimal("95")), ("Claude", "fu…@gmail.com · 主力 · 每周", "%", Decimal("34"))]
        assert rows[0]["checked_at"] == NOW - timedelta(minutes=10) and rows[0]["resets_at"] == NOW + timedelta(days=4) and rows[0]["reset_kind"] == "定期重置"
        assert rows[3]["resets_at"] is None and rows[3]["reset_kind"] == "不重置"
        fleet = await observatory._build_fleet_telemetry(c, TODAY, NOW + timedelta(minutes=3))
    assert [h["name"] for h in fleet["hands"]] == ["Claude · fu…@gmail.com · 主力 · 5 小时", "Claude · fu…@gmail.com · 主力 · 每周",
                                                   "Codex (GPT) · yi…@gmail.com · 5 小时", "Codex (GPT) · yi…@gmail.com · 次窗口"]
    assert [h["quota_label"] for h in fleet["hands"]] == ["剩余 95%", "剩余 34%", "剩余 0%", "剩余 100%"]
    assert fleet["hands"][2]["tone"] == "danger" and not any(h["outdated"] for h in fleet["hands"])
    assert fleet["hands"][0]["checked_at"] == (NOW - timedelta(minutes=10)).isoformat()
    assert fleet["quota_sync"]["ok"] is True and fleet["quota_sync"]["label"] == "和 HG 同步 · 3 分钟前"

    # 五分钟后 HG 不再显示 Codex 的 5 小时窗口（读数过期了）：额度条里也没有了，其余的顺序照 HG 的新顺序
    later = NOW + timedelta(minutes=5)
    await _push_hg(env, hg_push(*(hg_reading(**(r | {"order": i})) for i, r in enumerate(HG_PAGE) if r["remaining"] != 0), at=later))
    async with pool.acquire() as c:
        assert await c.fetchval("SELECT auto_error FROM quotas WHERE auto_key = 'hg:codex:acct1:five_hour'") == quotas.GONE_NOTE
        fleet = await observatory._build_fleet_telemetry(c, TODAY, later)
    assert [h["name"].split(" · ")[-1] for h in fleet["hands"]] == ["5 小时", "每周", "次窗口"] and fleet["quota_sync"]["label"] == "和 HG 同步 · 刚刚"

    # HG 一条都没显示、同步也正常：空的，不是「同步停了」
    await _push_hg(env, hg_push(at=later + timedelta(minutes=5)))
    async with pool.acquire() as c:
        fleet = await observatory._build_fleet_telemetry(c, TODAY, later + timedelta(minutes=6))
    assert fleet["hands"] == [] and fleet["quota_sync"]["ok"] is True


@pytest.mark.asyncio(loop_scope="session")
async def test_old_cpa_batches_are_ignored_and_do_not_touch_hg_rows(pool, qclean, settings, monkeypatch, capsys):
    """MacBook 上装着的旧采集器每小时还会交一次 cpa 批次：不写库、不报错，也不能把 HG 的条目标成「没再看到」。"""
    import io
    import sys

    import asyncpg

    from hakoniwa import cli

    async with pool.acquire() as c:
        await quotas.ingest(c, quotas.hg_batch(hg_push(hg_reading())))
        before = [dict(r) for r in await c.fetch("SELECT * FROM quotas ORDER BY id")]
        old = {"source": "cpa", "via": "ssh macmini", "collected_at": (NOW + timedelta(hours=1)).isoformat(), "items": [_quota_item("cpa:codex:abc:weekly", timedelta(hours=2), NOW)]}
        got = await quotas.ingest(c, old)
        assert list(got) == ["skipped"] and "HG" in got["skipped"]
        assert "skipped" in await quotas.ingest(c, old | {"items": [], "error": "ssh: connect timed out"})      # 失败的旧批次也一样
        assert [dict(r) for r in await c.fetch("SELECT * FROM quotas ORDER BY id")] == before
        assert await c.fetchval("SELECT count(*) FROM quota_runs WHERE source = 'cpa'") == 0

    async def conn():
        return await asyncpg.connect(settings.dsn)
    monkeypatch.setattr(cli, "_jconn", conn)
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps([old], ensure_ascii=False)))                     # 旧采集器走的就是这条命令
    await cli.quota_ingest(None)
    assert "cpa ok" in capsys.readouterr().out                                                                # 不报错
    async with pool.acquire() as c:
        assert [dict(r) for r in await c.fetch("SELECT * FROM quotas ORDER BY id")] == before


@pytest.mark.asyncio(loop_scope="session")
async def test_bar_says_so_when_the_hg_sync_has_stopped(pool, qclean, settings):
    """同步断了要照实说：超过 20 分钟没有新的推送，或最近一次 HG 那边没采到，额度条每一条都淡下去写「同步停了」，不再当余量显示。"""
    from hakoniwa import observatory

    env = _hg_env(pool, settings)
    async with pool.acquire() as c:
        never = await observatory._build_fleet_telemetry(c, TODAY, NOW)
    assert never["hands"] == [] and never["quota_sync"]["ok"] is False and never["quota_sync"]["label"] == "还没和 HG 同步过"

    await _push_hg(env, hg_push(hg_reading(), hg_reading(window="five_hour", window_name="5 小时", remaining=5, order=1)))
    async with pool.acquire() as c:
        fresh = await observatory._build_fleet_telemetry(c, TODAY, NOW + timedelta(minutes=19))
        stale = await observatory._build_fleet_telemetry(c, TODAY, NOW + timedelta(hours=2))
    assert fresh["quota_sync"]["ok"] is True and [h["quota_label"] for h in fresh["hands"]] == ["剩余 66%", "剩余 5%"]
    assert stale["quota_sync"] == {"ok": False, "label": "和 HG 的同步停了 · 上次是 2 小时前", "collected_at": NOW.isoformat(), "error": ""}
    assert len(stale["hands"]) == 2
    for h in stale["hands"]:
        assert h["outdated"] and h["quota_label"] == "同步停了" and h["tone"] == "stale" and not h["healthy"]
        assert not h["has_ratio"] and h["remaining_pct"] is None and h["usage_pct"] is None

    # HG 那边这次没采到（脚本交来带 error 的事件）：数不动，同步算停了
    stats = await _push_hg(env, hg_push(at=NOW + timedelta(minutes=5), error="RuntimeError: HG 管理台的发布目录不在"))
    assert stats["routed"] == 1
    async with pool.acquire() as c:
        assert await c.fetchval("SELECT count(*) FROM quotas WHERE source = 'auto:hg' AND auto_error = ''") == 2
        failed = await observatory._build_fleet_telemetry(c, TODAY, NOW + timedelta(minutes=8))
    assert failed["quota_sync"]["ok"] is False and failed["quota_sync"]["label"] == "和 HG 的同步停了 · 3 分钟前那次没采到"
    assert "发布目录不在" in failed["quota_sync"]["error"] and all(h["outdated"] for h in failed["hands"])


def test_hg_batch_refuses_a_malformed_push_instead_of_dropping_rows():
    """推来的内容有一条不对（缺字段、余量不是 0–100）：整批算没采到，不悄悄少记一条。"""
    assert quotas.hg_batch(hg_push(hg_reading()))["items"][0]["auto_key"] == "hg:codex:acct1:weekly"
    assert quotas.hg_batch(hg_push(hg_reading(scope="gpt-5")))["items"][0]["auto_key"] == "hg:codex:acct1:weekly:gpt-5"
    for bad in (hg_reading(remaining=None), hg_reading(remaining=140), hg_reading(account_id=""), "不是对象"):
        b = quotas.hg_batch(hg_push(hg_reading(), bad))
        assert b["items"] == [] and "第 2 条" in b["error"]
    assert "items" in quotas.hg_batch({"collected_at": NOW.isoformat()})["error"]


@pytest.mark.asyncio(loop_scope="session")
async def test_observatory_does_not_show_an_outdated_number_as_remaining(pool, qclean):
    """2026-11-15 线上：12 条额度里 3 条早过了重置点，新空间观测台照旧写「剩余 0.5%」（红）「剩余 99.2%」「剩余 100%」。
    过了重置点、HG 还没推来新读数的那几分钟，记的是重置前的旧数：照实说，不画条、不上提醒色。
    （HG 这次没再报的条目已经不显示了，见上面的测试。）"""
    from hakoniwa import observatory

    async with pool.acquire() as c:
        await quotas.ingest(c, quotas.hg_batch(hg_push(
            hg_reading(window="five_hour", window_name="5 小时", remaining=0.5, reset=NOW + timedelta(minutes=2), order=0),
            hg_reading(remaining=60, order=1))))
        before = await observatory._build_fleet_telemetry(c, TODAY, NOW + timedelta(minutes=1))
        fleet = await observatory._build_fleet_telemetry(c, TODAY, NOW + timedelta(minutes=4))    # 重置点过了，下一次推送还没到

    assert [h["quota_label"] for h in before["hands"]] == ["剩余 0.5%", "剩余 60%"] and before["hands"][0]["tone"] == "danger"
    past, fresh = fleet["hands"]
    assert fresh["quota_label"] == "剩余 60%" and fresh["tone"] == "ok" and fresh["has_ratio"] and not fresh["outdated"]
    assert past["quota_label"] == "已重置 · 等下次采集" and "剩余" not in past["quota_label"]
    assert past["outdated"] and past["tone"] == "stale" and not past["has_ratio"]
    assert past["remaining_pct"] is None and past["usage_pct"] is None
    assert past["checked_at"] == (NOW - timedelta(minutes=10)).isoformat()           # 这个数是什么时候看到的，带给页面
    assert fleet["quota_sync"]["ok"] is True


@pytest.mark.asyncio(loop_scope="session")
async def test_migration_archives_old_cpa_rows_with_history_and_can_be_put_back(pool, qclean):
    """093 迁移：没归档的旧 cpa 条目标成「不再跟踪」并写明原因，改前整行进 row_history；迁移注释里的 SQL 能原样放回。别的条目不动。"""
    from importlib import resources

    sql = resources.files("hakoniwa").joinpath("migrations/093_hg_quota_sync.sql").read_text(encoding="utf-8")
    data_part = sql.split("ALTER TABLE quotas ADD COLUMN sort_order integer;", 1)[1]             # 加列那句建库时已经跑过
    restore = "\n".join(ln.lstrip("- ") for ln in sql.splitlines() if ln.startswith("--      "))
    assert restore.startswith("UPDATE quotas q SET archived = false") and restore.rstrip().endswith(";")
    async with pool.acquire() as c:
        await c.execute("""INSERT INTO quotas(service, name, unit, remaining, auto_key, note, archived, created_by, source) VALUES
                           ('Codex', '周窗口', '%', 60, 'cpa:codex:a:w10080', '', false, 'collector', 'auto:cpa'),
                           ('Codex', '5 小时窗口', '%', 10, 'cpa:codex:a:w300', '主力账号', false, 'collector', 'auto:cpa'),
                           ('Codex', '早就归档的', '%', 10, 'cpa:codex:old:weekly', '旧备注', true, 'collector', 'auto:cpa'),
                           ('Colab', 'snzw', 'CU', 900, 'colab:snzw', '', false, 'collector', 'auto:colab'),
                           ('OpenAI API', '手工登记', 'USD', 1, NULL, '', false, 't', 'web')""")
        await c.execute(data_part)
        rows = {r["auto_key"] or r["service"]: r for r in await c.fetch("SELECT * FROM quotas")}
        assert rows["cpa:codex:a:w10080"]["archived"] and rows["cpa:codex:a:w10080"]["note"] == "2026-11-15 起额度改从 HG 同步，旧 cpa 条目归档"
        assert rows["cpa:codex:a:w300"]["archived"] and rows["cpa:codex:a:w300"]["note"] == "主力账号；2026-11-15 起额度改从 HG 同步，旧 cpa 条目归档"
        assert rows["cpa:codex:old:weekly"]["note"] == "旧备注"                                 # 早就归档的不重复标
        assert not rows["colab:snzw"]["archived"] and not rows["OpenAI API"]["archived"]
        hist = await c.fetch("SELECT row_id, before FROM row_history WHERE tbl = 'quotas' AND actor = 'quota-hg-switch' ORDER BY row_id")
        assert [h["row_id"] for h in hist] == [rows["cpa:codex:a:w10080"]["id"], rows["cpa:codex:a:w300"]["id"]]
        snap = hist[1]["before"] if isinstance(hist[1]["before"], dict) else json.loads(hist[1]["before"])
        assert snap["archived"] is False and snap["note"] == "主力账号" and snap["auto_key"] == "cpa:codex:a:w300"
        await c.execute(data_part)                                                               # 再跑一遍什么都不变
        assert await c.fetchval("SELECT count(*) FROM row_history WHERE actor = 'quota-hg-switch'") == 2
        await c.execute(restore)
        back = {r["auto_key"]: r for r in await c.fetch("SELECT * FROM quotas WHERE auto_key LIKE 'cpa:%'")}
        assert not back["cpa:codex:a:w10080"]["archived"] and back["cpa:codex:a:w10080"]["note"] == ""
        assert not back["cpa:codex:a:w300"]["archived"] and back["cpa:codex:a:w300"]["note"] == "主力账号"
        assert back["cpa:codex:old:weekly"]["archived"]
