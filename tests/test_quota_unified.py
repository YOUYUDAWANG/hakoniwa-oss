"""统一额度只读对账视图（HG + Cockpit Tools + Magpie + T3 + 箱庭额度表）回归与契约测试。"""

from __future__ import annotations

import hashlib
import json
import re
import sqlite3
import subprocess
import sys
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from threading import Thread

import httpx
import pytest

from hakoniwa import quota_unified, quotas

ROOT = Path(__file__).resolve().parents[1]
PUSH_SCRIPT = ROOT / "deploy" / "mac" / "quota-telemetry-push.py"
NOW = datetime(2026, 12, 7, 3, 0, tzinfo=timezone.utc)  # 东京 2026-12-07 12:00


def _fp(email: str) -> str:
    return hashlib.sha256(email.strip().lower().encode("utf-8")).hexdigest()[:12]


def _make_run(src: str, *, at: datetime = NOW - timedelta(minutes=2), ok: bool = True, error: str = "", items: int = 1, snapshot: dict | None = None) -> dict:
    return {
        "collected_at": at.isoformat(),
        "ok": ok,
        "error": error,
        "items": items,
        "via": f"test:{src}",
        "snapshot": snapshot,
    }


def test_cross_source_grok_and_claude_reconciliation_no_double_counting():
    """真实跨源对账：Grok 三源一致不重复累计；Claude 采样间隔 4h 分歧按时间解释并择最新。"""
    grok_fp = _fp("user@example.com")
    claude_fp = _fp("fubukinyanya@example.com")
    magpie_snap = {
        "schema": "magpie.quota.v1",
        "source": "magpie",
        "collected_at": (NOW - timedelta(minutes=1)).isoformat(),
        "via": "Magpie HTTP",
        "upstream_quotas": [
            {
                "provider": "grok",
                "provider_label": "Grok",
                "account": "ha…@gmail.com",
                "account_fp": grok_fp,
                "window": "7 days",
                "window_label": "7 days",
                "kind": "window",
                "remaining": 44.0,
                "total": 100.0,
                "unit": "%",
                "resets_at": "2026-12-07T13:34:03+00:00",
                "observed_at": (NOW - timedelta(minutes=1)).isoformat(),
            },
            {
                "provider": "claude",
                "provider_label": "Claude Code",
                "account": "fu…@gmail.com",
                "account_fp": claude_fp,
                "plan": "pro",
                "window": "5 hours",
                "window_label": "5 hours",
                "kind": "window",
                "remaining": 93.0,
                "total": 100.0,
                "unit": "%",
                "resets_at": "2026-12-07T03:09:00+00:00",
                "observed_at": (NOW - timedelta(hours=4, minutes=30)).isoformat(),
            },
        ],
        "local_metering": {
            "date": "2026-12-07",
            "sampled_at": (NOW - timedelta(minutes=1)).isoformat(),
            "via": "Magpie HTTP",
            "direct": {"cursor": {"calls": 12, "input_tokens": 5000, "output_tokens": 1200, "cache_read_tokens": 0, "cache_write_tokens": 0, "cost_usd": 0.42}},
            "via_hg_cpa": {"cpa": {"calls": 8, "input_tokens": 9000, "output_tokens": 800, "cache_read_tokens": 0, "cache_write_tokens": 0, "cost_usd": 0.0}},
            "truncated": False,
            "error": "",
        },
    }
    runs = {
        "hg": _make_run("hg", at=NOW - timedelta(minutes=5), items=2),
        "grok": _make_run("grok", at=NOW - timedelta(minutes=20), items=1),
        "magpie": _make_run("magpie", at=NOW - timedelta(minutes=1), items=2, snapshot=magpie_snap),
    }
    quota_rows = [
        {
            "id": 1, "service": "Grok", "name": "ha…@gmail.com · 每周", "unit": "%",
            "remaining": Decimal("44"), "total": Decimal("100"),
            "resets_on": date(2026, 12, 7), "resets_at": datetime(2026, 12, 7, 13, 34, 3, tzinfo=timezone.utc),
            "reset_kind": "定期重置", "archived": False, "source": "auto:hg", "auto_key": "hg:grok:g1:weekly",
            "auto_error": "", "checked_at": NOW - timedelta(minutes=5),
        },
        {
            "id": 2, "service": "Grok", "name": "SuperGrok Heavy · 每周额度", "unit": "%",
            "remaining": Decimal("44"), "total": Decimal("100"),
            "resets_on": date(2026, 12, 7), "resets_at": datetime(2026, 12, 7, 13, 34, 3, tzinfo=timezone.utc),
            "reset_kind": "定期重置", "archived": False, "source": "auto:grok", "auto_key": "grok:credits",
            "auto_error": "", "checked_at": NOW - timedelta(minutes=20),
        },
        {
            "id": 3, "service": "Claude", "name": "fu…@gmail.com · 5 小时", "unit": "%",
            "remaining": Decimal("90"), "total": Decimal("100"),
            "resets_on": date(2026, 12, 7), "resets_at": datetime(2026, 12, 7, 3, 9, tzinfo=timezone.utc),
            "reset_kind": "定期重置", "archived": False, "source": "auto:hg", "auto_key": "hg:claude:c1:five_hour",
            "auto_error": "", "checked_at": NOW - timedelta(minutes=5),
        },
    ]

    view = quota_unified.reconcile_quota_view(quota_rows=quota_rows, runs=runs, now_dt=NOW)

    grok_accts = [a for a in view["upstream_quotas"] if a["provider"] == "grok"]
    assert len(grok_accts) == 1
    assert set(grok_accts[0]["sources"]) == {"grok", "hg", "magpie"}
    [gw] = grok_accts[0]["windows"]
    assert gw["window"] == "weekly"
    assert gw["remaining"] == 44.0  # 绝不跨源累加为 132%
    assert gw["primary_source"] == "magpie"
    assert gw["reconciliation"] == "consistent"
    assert len(gw["observations"]) == 3

    claude_accts = [a for a in view["upstream_quotas"] if a["provider"] == "claude"]
    assert len(claude_accts) == 1
    [cw] = claude_accts[0]["windows"]
    assert cw["window"] == "five_hour"
    assert cw["remaining"] == 90.0  # 选用更新的 hg（11:55 vs magpie 07:30）
    assert cw["primary_source"] == "hg"
    assert cw["reconciliation"] == "diverged_by_sample_time"
    assert "hg" in cw["reconciliation_note"] and "magpie" in cw["reconciliation_note"]

    # 本地计量严格与上游余额隔离，且明确拆出 direct 与 via_hg_cpa
    lm = view["local_metering"]
    assert lm["not_upstream_balance"] is True
    assert lm["direct"]["cursor"]["calls"] == 12
    assert lm["via_hg_cpa"]["cpa"]["calls"] == 8
    assert "去重" in lm["dedup_warning"] and "相加" in lm["dedup_warning"]
    assert all(a["provider"] != "cpa" for a in view["upstream_quotas"])


def test_same_masked_prefix_accounts_never_collide_and_ambiguous_hg_stays_unmerged():
    """两个同为 ha…@gmail.com 的 Antigravity 账号按 account_fp 严格分轨；无指纹旧 HG 不强行猜合并。"""
    fp1 = _fp("user@example.com")
    fp2 = _fp("user@example.com")
    assert fp1 != fp2
    cockpit_snap = {
        "schema": "cockpit.quota.v1",
        "source": "cockpit",
        "collected_at": (NOW - timedelta(minutes=1)).isoformat(),
        "via": "Cockpit",
        "upstream_quotas": [
            {
                "provider": "antigravity", "account": "ha…@gmail.com", "account_fp": fp1,
                "window": "gemini-5h", "window_label": "Gemini 5 小时", "kind": "window",
                "remaining": 94.0, "total": 100.0, "unit": "%",
                "resets_at": (NOW + timedelta(hours=4)).isoformat(),
                "observed_at": (NOW - timedelta(minutes=1)).isoformat(),
            },
            {
                "provider": "antigravity", "account": "ha…@gmail.com", "account_fp": fp2,
                "window": "gemini-5h", "window_label": "Gemini 5 小时", "kind": "window",
                "remaining": 99.0, "total": 100.0, "unit": "%",
                "resets_at": (NOW + timedelta(hours=2)).isoformat(),
                "observed_at": (NOW - timedelta(minutes=1)).isoformat(),
            },
        ],
    }
    runs = {
        "cockpit": _make_run("cockpit", at=NOW - timedelta(minutes=1), items=2, snapshot=cockpit_snap),
        "hg": _make_run("hg", at=NOW - timedelta(minutes=2), items=1),
    }
    legacy_hg_rows = [
        {
            "id": 10, "service": "Antigravity", "name": "ha…@gmail.com · Gemini 5 小时", "unit": "%",
            "remaining": Decimal("50"), "total": Decimal("100"),
            "resets_on": date(2026, 12, 7), "resets_at": NOW + timedelta(hours=3),
            "reset_kind": "定期重置", "archived": False, "source": "auto:hg", "auto_key": "hg:antigravity:raw1:gemini-5h",
            "auto_error": "", "checked_at": NOW - timedelta(minutes=2),
        }
    ]
    view = quota_unified.reconcile_quota_view(quota_rows=legacy_hg_rows, runs=runs, now_dt=NOW)
    ag_accts = [a for a in view["upstream_quotas"] if a["provider"] == "antigravity"]
    # 两个带 fp 的账号 + 1 个无 fp 存在歧义的旧 HG 行 = 3 个独立组，绝不串号
    assert len(ag_accts) == 3
    by_key = {a["account_key"]: a for a in ag_accts}
    assert by_key[f"antigravity:fp:{fp1}"]["windows"][0]["remaining"] == 94.0
    assert by_key[f"antigravity:fp:{fp2}"]["windows"][0]["remaining"] == 99.0
    raw_acct = next(a for a in ag_accts if a["match_confidence"] == "ambiguous_masked_unmerged")
    assert "防串号" in raw_acct["reconciliation_note"]


def test_disconnected_stale_past_reset_and_t3_ready_never_fake_upstream_balance():
    """断源、过期、已过重置点、鉴权失效绝不编数；T3 ready 在无新鲜上游读数时明示不能证明上游有余额。"""
    hajimi_fp = _fp("user@example.com")
    # 场景 A：Cockpit 断源超 30 分钟，Magpie 某号登录过期且另一窗口已过重置点，Colab 同步报错，T3 显示 ready
    cockpit_stale = {
        "schema": "cockpit.quota.v1",
        "source": "cockpit",
        "collected_at": (NOW - timedelta(hours=2)).isoformat(),
        "upstream_quotas": [
            {
                "provider": "antigravity", "account": "ha…@gmail.com", "account_fp": hajimi_fp,
                "window": "gemini-5h", "kind": "window", "remaining": 97.0, "total": 100.0, "unit": "%",
                "resets_at": (NOW + timedelta(hours=2)).isoformat(),
                "observed_at": (NOW - timedelta(hours=2)).isoformat(),
            },
        ],
    }
    magpie_fresh = {
        "schema": "magpie.quota.v1",
        "source": "magpie",
        "collected_at": (NOW - timedelta(minutes=2)).isoformat(),
        "upstream_quotas": [
            {
                "provider": "codex", "account": "fu…@gmail.com", "account_fp": _fp("fubukinyanya@example.com"),
                "window": "account", "kind": "window", "remaining": None, "status": "auth_error",
                "error": "fu…@gmail.com's sign-in has expired",
                "observed_at": (NOW - timedelta(minutes=2)).isoformat(),
            },
            {
                "provider": "claude", "account": "fu…@gmail.com", "account_fp": _fp("fubukinyanya@example.com"),
                "window": "5 hours", "kind": "window", "remaining": 15.0, "total": 100.0, "unit": "%",
                "resets_at": (NOW - timedelta(minutes=10)).isoformat(),  # 已过重置点
                "observed_at": (NOW - timedelta(hours=1)).isoformat(),
            },
        ],
    }
    runs = {
        "cockpit": _make_run("cockpit", at=NOW - timedelta(hours=2), items=1, snapshot=cockpit_stale),
        "magpie": _make_run("magpie", at=NOW - timedelta(minutes=2), items=2, snapshot=magpie_fresh),
        "colab": _make_run("colab", at=NOW - timedelta(minutes=10), ok=False, error="refresh token expired", items=0),
    }
    quota_rows = [
        {
            "id": 9, "service": "Colab", "name": "acct3 · ch…@gmail.com", "unit": "CU",
            "remaining": Decimal("2351.17"), "total": None, "resets_on": None, "resets_at": None,
            "reset_kind": "到期作废", "archived": False, "source": "auto:colab", "auto_key": "colab:acct3",
            "auto_error": "", "checked_at": NOW - timedelta(days=4),
        },
    ]
    t3_ov = {
        "reachable": True,
        "sampled_at": NOW.isoformat(),
        "pool": {
            "profile": "default",
            "allowed_providers": ["antigravity_hifumi"],
            "disabled": ["antigravity_blue"],
            "providers": [
                {"rank": 1, "provider": "antigravity_hifumi", "label": "AGY·hifumi", "model": "gemini-4-neon", "state": "ready"}
            ],
        },
    }

    view = quota_unified.reconcile_quota_view(
        quota_rows=quota_rows, runs=runs, t3_overview=t3_ov, t3_configured=True, now_dt=NOW, include_stale=True,
    )
    assert view["sources"]["cockpit"]["state"] == "stale"
    assert view["sources"]["colab"]["state"] == "error"

    ag = next(a for a in view["upstream_quotas"] if a["provider"] == "antigravity")
    assert ag["windows"][0]["status"] == "stale"
    assert ag["windows"][0]["remaining"] is None  # 断源旧数绝不当当前余额

    cl = next(a for a in view["upstream_quotas"] if a["provider"] == "claude")
    assert cl["windows"][0]["status"] == "past_reset"
    assert cl["windows"][0]["remaining"] is None  # 过重置点绝不返回 15%

    cx = next(a for a in view["upstream_quotas"] if a["provider"] == "codex")
    assert cx["windows"][0]["status"] == "auth_error"
    assert cx["windows"][0]["remaining"] is None

    cb = next(a for a in view["upstream_quotas"] if a["provider"] == "colab")
    assert cb["balances"][0]["status"] == "source_error"
    assert cb["balances"][0]["remaining"] is None

    # T3 显示 ready 但 Cockpit 断源，必须明确 upstream_quota_proven=False
    t3_hifumi = next(p for p in view["dispatch_pool"]["providers"] if p["provider"] == "antigravity_hifumi")
    assert t3_hifumi["scheduler_state"] == "ready"
    assert t3_hifumi["upstream_quota_proven"] is False
    assert "不能证明上游有余额" in t3_hifumi["note"]

    # 场景 B：T3 自身断源不可达时，不影响上游额度返回且如实标 unreachable
    view_no_t3 = quota_unified.reconcile_quota_view(
        quota_rows=quota_rows, runs=runs, t3_overview=None, t3_configured=True, t3_error="连不上 WSL T3 网关：ConnectError", now_dt=NOW,
    )
    assert view_no_t3["dispatch_pool"]["reachable"] is False
    assert view_no_t3["sources"]["t3"]["state"] == "unreachable"
    assert any(g["source"] == "t3" for g in view_no_t3["gaps"])


def test_quota_telemetry_push_script_reads_ro_sqlite_magpie_http_and_fallback(tmp_path):
    """验证 MacBook 采集脚本 --print 模式：脱敏无原邮箱、拆出 via_hg_cpa、HTTP 断连退回 quotas.json。"""
    cockpit_dir = tmp_path / "cockpit"
    cockpit_dir.mkdir()
    con1 = sqlite3.connect(cockpit_dir / "antigravity_accounts.sqlite")
    con1.execute("CREATE TABLE summaries (account_id TEXT, email TEXT, name TEXT, plan_type TEXT)")
    con1.execute("INSERT INTO summaries VALUES ('aid-1', 'user@example.com', 'cat', 'Pro')")
    con1.commit()
    con1.close()

    obs_ms = int((NOW - timedelta(minutes=2)).timestamp() * 1000)
    rst_ms = int((NOW + timedelta(hours=3)).timestamp() * 1000)
    con2 = sqlite3.connect(cockpit_dir / "platform-quota-history-v1.sqlite")
    con2.execute("""CREATE TABLE quota_observations (
        platform TEXT, account_id TEXT, account_created_at INT, metric TEXT, label TEXT,
        observed_at INT, remaining INT, reset_at INT)""")
    con2.execute("INSERT INTO quota_observations VALUES ('antigravity', 'aid-1', 1, 'gemini-5h', 'Five Hour', ?, 91, ?)", (obs_ms, rst_ms))
    con2.commit()
    con2.close()

    # 起一个最小假 Magpie HTTP 服务（返回额度 + 含 CPA/HG 转发的今日请求）
    class FakeMagpie(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            if self.path.startswith("/v1/magpie/quotas"):
                body = {"data": [{
                    "provider": "grok", "name": "Grok", "user": "user@example.com",
                    "windows": [{"name": "7 days", "used": 56, "remaining": 44, "resetsAt": "2026-12-07T13:34:03Z"}],
                    "readAt": NOW.isoformat(),
                }]}
            else:
                body = {"rows": [
                    {"t": NOW.isoformat(), "provider": "cursor", "in": 100, "out": 50, "cost": 0.05},
                    {"t": NOW.isoformat(), "provider": "cpa", "host": "127.0.0.1:8317", "in": 200, "out": 80, "cost": 0.0},
                ]}
            raw = json.dumps(body).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

    srv = HTTPServer(("127.0.0.1", 0), FakeMagpie)
    port = srv.server_address[1]
    th = Thread(target=srv.serve_forever, daemon=True)
    th.start()
    try:
        magpie_dir = tmp_path / "magpie"
        magpie_dir.mkdir()
        proc = subprocess.run(
            [
                sys.executable, str(PUSH_SCRIPT), "--print",
                "--cockpit-dir", str(cockpit_dir),
                "--magpie-dir", str(magpie_dir),
                "--magpie-http", f"http://127.0.0.1:{port}",
            ],
            capture_output=True, text=True, timeout=20,
        )
        assert proc.returncode == 0, proc.stderr
        assert "user@example.com" not in proc.stdout
        assert not re.search(r"[A-Za-z0-9._%+-]{3,}@[A-Za-z0-9.-]+\.[A-Za-z]{2,}", proc.stdout)
        evs = {e["source"]: e["payload"] for e in json.loads(proc.stdout)["events"]}
        assert evs["cockpit"]["upstream_quotas"][0]["account_fp"] == _fp("user@example.com")
        assert evs["cockpit"]["upstream_quotas"][0]["remaining"] == 91.0
        assert evs["magpie"]["upstream_quotas"][0]["account_fp"] == _fp("user@example.com")
        assert evs["magpie"]["local_metering"]["direct"]["cursor"]["calls"] == 1
        assert evs["magpie"]["local_metering"]["via_hg_cpa"]["cpa"]["calls"] == 1
    finally:
        srv.shutdown()

    # Magpie HTTP 不可达时：退回只读 quotas.json 并标明降级
    (magpie_dir / "quotas.json").write_text(json.dumps({
        "grok/user@example.com": {
            "at": NOW.isoformat(),
            "quota": {
                "provider": "grok", "name": "Grok", "user": "user@example.com",
                "windows": [{"name": "7 days", "used": 56, "resetsAt": "2026-12-07T13:34:03Z"}],
                "readAt": NOW.isoformat(),
            },
        }
    }), encoding="utf-8")
    proc2 = subprocess.run(
        [
            sys.executable, str(PUSH_SCRIPT), "--print", "--sources", "magpie",
            "--magpie-dir", str(magpie_dir), "--magpie-http", "http://127.0.0.1:1",
        ],
        capture_output=True, text=True, timeout=20,
    )
    assert proc2.returncode == 0, proc2.stderr
    assert "user@example.com" not in proc2.stdout
    mp = json.loads(proc2.stdout)["events"][0]["payload"]
    assert "降级" in mp["via"]
    assert mp["upstream_quotas"][0]["remaining"] == 44.0


@pytest.mark.asyncio
async def test_fetch_t3_overview_handles_unreachable_gracefully():
    def bad_handler(req: httpx.Request) -> httpx.Response:
        return httpx.Response(502, text="bad gateway")

    data, err = await quota_unified.fetch_t3_overview("http://127.0.0.1:19773", "tok", transport=httpx.MockTransport(bad_handler))
    assert data is None and "502" in err


def test_sanitize_telemetry_strips_emails_and_secret_keys():
    payload = {
        "collected_at": NOW.isoformat(),
        "upstream_quotas": [{
            "provider": "claude",
            "account": "secret.user@example.com",
            "account_fp": _fp("secret.user@example.com"),
            "window": "5 hours",
            "remaining": 88,
            "total": 100,
            "unit": "%",
            "observed_at": NOW.isoformat(),
            "extras": {"api_token": "sk-should-drop", "limit": 1000, "note": "owner secret.user@example.com"},
        }],
    }
    clean = quotas.sanitize_telemetry_payload("magpie", payload, NOW)
    s = json.dumps(clean["snapshot"], ensure_ascii=False)
    assert "secret.user@example.com" not in s
    assert "sk-should-drop" not in s
    assert "se…@example.com" in s


@pytest.mark.asyncio(loop_scope="session")
async def test_db_ingest_unified_api_and_mcp_digest_end_to_end(pool, clean, settings, monkeypatch):
    """真库端到端：events.route(cockpit/magpie/hg) -> quota_runs.snapshot -> GET /api/quotas/unified & hakoniwa_digest(kind='quotas')。"""
    from starlette.testclient import TestClient
    from hakoniwa import events, nenrin, server
    from hakoniwa.auth import create_key
    from hakoniwa.seal import Sealer
    from fakes import FakeNenrin

    fake = FakeNenrin()
    real = nenrin.NenrinClient
    monkeypatch.setattr(server, "NenrinClient", lambda s: real(s, transport=httpx.MockTransport(fake.handler)))

    sealer = Sealer(settings.seal_key.get_secret_value())
    env = events.Env(pool=pool, settings=settings, sealer=sealer, today_fn=lambda: date(2026, 12, 7))
    grok_fp = _fp("user@example.com")
    now_live = datetime.now(timezone.utc)
    reset_future = (now_live + timedelta(hours=6)).isoformat()

    async with pool.acquire() as c:
        await c.execute("TRUNCATE quotas, quota_runs RESTART IDENTITY")
        # 1. HG 推送 Grok 44%
        hg_ev = {
            "source": "hg", "kind": "quota", "actor": "collector", "occurred_at": now_live,
            "payload": {
                "collected_at": (now_live - timedelta(minutes=3)).isoformat(),
                "hidden": 0,
                "items": [{
                    "provider": "grok", "provider_name": "Grok", "account_id": "g1",
                    "account": "ha…@gmail.com", "account_fp": grok_fp,
                    "window": "weekly", "window_name": "每周", "scope": "",
                    "remaining": 44, "reset_at": int((now_live + timedelta(hours=6)).timestamp() * 1000),
                    "observed_at": int((now_live - timedelta(minutes=3)).timestamp() * 1000), "order": 0,
                }],
            },
        }
        out_hg = await events._hg_quota(env, c, hg_ev)
        assert out_hg.status == "routed" and out_hg.urgency == "quiet"

        # 2. Cockpit 推送 Antigravity（静默入 quota_runs.snapshot，不写 quotas 表）
        cp_ev = {
            "source": "cockpit", "kind": "quota", "actor": "collector", "occurred_at": now_live,
            "payload": {
                "collected_at": (now_live - timedelta(minutes=1)).isoformat(),
                "upstream_quotas": [{
                    "provider": "antigravity", "account": "ha…@gmail.com", "account_fp": grok_fp,
                    "window": "gemini-5h", "window_label": "Gemini 5 小时", "kind": "window",
                    "remaining": 95, "total": 100, "unit": "%",
                    "resets_at": reset_future, "observed_at": (now_live - timedelta(minutes=1)).isoformat(),
                }],
            },
        }
        out_cp = await events._telemetry_quota(env, c, cp_ev)
        assert out_cp.status == "routed" and out_cp.routed_to == "quota_runs" and out_cp.urgency == "quiet"

        # 3. Magpie 推送 Grok 44% + 本地计量（含 via_hg_cpa）
        mp_ev = {
            "source": "magpie", "kind": "quota", "actor": "collector", "occurred_at": now_live,
            "payload": {
                "collected_at": now_live.isoformat(),
                "upstream_quotas": [{
                    "provider": "grok", "account": "ha…@gmail.com", "account_fp": grok_fp,
                    "window": "7 days", "window_label": "7 days", "kind": "window",
                    "remaining": 44, "total": 100, "unit": "%",
                    "resets_at": reset_future, "observed_at": now_live.isoformat(),
                }],
                "local_metering": {
                    "date": "2026-12-07", "sampled_at": now_live.isoformat(),
                    "direct": {"cursor": {"calls": 5, "input_tokens": 1000, "output_tokens": 200, "cache_read_tokens": 0, "cache_write_tokens": 0, "cost_usd": 0.1}},
                    "via_hg_cpa": {"cpa": {"calls": 3, "input_tokens": 2000, "output_tokens": 400, "cache_read_tokens": 0, "cache_write_tokens": 0, "cost_usd": 0.0}},
                },
            },
        }
        out_mp = await events._telemetry_quota(env, c, mp_ev)
        assert out_mp.status == "routed" and out_mp.routed_to == "quota_runs" and out_mp.urgency == "quiet"

        # 确认 Cockpit/Magpie 没有污染原有 quotas 表（仅 HG 那 1 条）
        q_cnt = await c.fetchval("SELECT count(*) FROM quotas")
        assert q_cnt == 1

        key_read = await create_key(c, "reader", ["read"])

    # 启动测试应用，验证 GET /api/quotas/unified 与 MCP hakoniwa_digest(kind="quotas")
    with TestClient(server.build_app(settings)) as tc:
        r = tc.get("/api/quotas/unified", headers={"Authorization": f"Bearer {key_read}"})
        assert r.status_code == 200, r.text
        body = r.json()
        assert body["schema_version"] == quota_unified.SCHEMA_VERSION
        grok = next(a for a in body["upstream_quotas"] if a["provider"] == "grok")
        assert set(grok["sources"]) == {"hg", "magpie"}
        assert grok["windows"][0]["remaining"] == 44.0
        assert grok["windows"][0]["reconciliation"] == "consistent"
        assert body["local_metering"]["via_hg_cpa"]["cpa"]["calls"] == 3

        # 同样通过 MCP hakoniwa_digest(kind="quotas") 查询（不需要 sealed 作用域）
        mcp_r = tc.post(
            "/mcp",
            headers={"Authorization": f"Bearer {key_read}", "Accept": "application/json, text/event-stream"},
            json={"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "hakoniwa_digest", "arguments": {"kind": "quotas", "provider": "grok"}}},
        )
        assert mcp_r.status_code == 200, mcp_r.text
        res = mcp_r.json().get("result", {})
        assert not res.get("isError"), res
        out_mcp = res.get("structuredContent") or json.loads("".join(p.get("text", "") for p in res.get("content", [])))
        assert out_mcp["schema_version"] == quota_unified.SCHEMA_VERSION
        assert len(out_mcp["upstream_quotas"]) == 1
        assert out_mcp["upstream_quotas"][0]["windows"][0]["remaining"] == 44.0

    # 5. 验证断源报错（ok=false）：Cockpit 报错后 Antigravity 立即变为 source_error / remaining=None
    async with pool.acquire() as c:
        await events._telemetry_quota(env, c, {
            "source": "cockpit", "kind": "quota", "actor": "collector", "occurred_at": now_live,
            "payload": {"collected_at": now_live.isoformat(), "error": "SQLite 不可读"},
        })
        view_err = await quota_unified.build_unified_quota_view(c, now_dt=now_live, include_stale=True)
        assert view_err["sources"]["cockpit"]["state"] == "error"
        ag_err = next(a for a in view_err["upstream_quotas"] if a["provider"] == "antigravity")
        assert ag_err["windows"][0]["status"] == "source_error"
        assert ag_err["windows"][0]["remaining"] is None
        await c.execute("TRUNCATE quotas, quota_runs RESTART IDENTITY")
