"""Mac mini 上的推送脚本（deploy/mac/hg-quota-push.py）：挑出来的条目要和 HG 管理台额度页显示的一样。

用一个假的 HG 发布目录（最小的 backend.py 和 domain.py）跑 --print，看它打出的 payload。
"""

from __future__ import annotations

import json
import subprocess
import sys
import textwrap
import time
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "deploy" / "mac" / "hg-quota-push.py"

# HG 的 domain.decorate：读数超过一小时没更新、或重置点已过算过期（stale）；余量是 0–100 的有限数才有效（valid）
FAKE_DOMAIN = """
import math

def decorate(q, now_ms):
    out = dict(q)
    out["stale"] = (now_ms - q["observed_at"] > 3600_000) or bool(q.get("reset_at") and q["reset_at"] <= now_ms)
    r = q.get("remaining")
    out["valid"] = isinstance(r, (int, float)) and not isinstance(r, bool) and math.isfinite(r) and 0 <= r <= 100
    return out
"""


def _run(tmp_path, backend_src, *args):
    (tmp_path / "backend.py").write_text(textwrap.dedent(backend_src), encoding="utf-8")
    (tmp_path / "domain.py").write_text(FAKE_DOMAIN, encoding="utf-8")
    # 没有钥匙、指向一个连不上的地址：--print 本来就不该碰网络
    env = {"HG_RELEASE_DIR": str(tmp_path), "HOME": str(tmp_path), "HAKONIWA_SERVER": "http://127.0.0.1:1", "PATH": "/usr/bin:/bin"}
    return subprocess.run([sys.executable, str(SCRIPT), *args], capture_output=True, text=True, env=env, timeout=30)


def test_print_shows_exactly_what_the_hg_page_shows(tmp_path):
    now = int(time.time() * 1000)
    fresh, old, soon, passed = now - 60_000, now - 2 * 3600_000, now + 3600_000, now - 60_000
    snapshot = {
        "accounts": [
            {"id": "acc-claude", "provider": "claude", "enabled": True, "email": "user@example.com", "label": "user@example.com", "note": "主力"},
            {"id": "acc-off", "provider": "codex", "enabled": False, "email": "stopped@example.com", "label": "", "note": ""},
            {"id": "acc-codex", "provider": "codex", "enabled": True, "email": "ab@example.org", "label": "", "note": ""},
            {"id": "acc-new", "provider": "deepsea", "enabled": True, "email": "", "label": "backup zed.long@example.net", "note": ""},
        ],
        "quotas": [
            # Claude：每周两条取最紧的（34 < 80）；5 小时在每周前面（HG 的 windowOrder）；过期的、过了重置点的不出
            {"id": 1, "account_id": "acc-claude", "provider": "claude", "window": "weekly", "scope": "opus", "remaining": 80, "reset_at": soon, "observed_at": fresh},
            {"id": 2, "account_id": "acc-claude", "provider": "claude", "window": "weekly", "scope": "", "remaining": 34, "reset_at": soon, "observed_at": fresh},
            {"id": 3, "account_id": "acc-claude", "provider": "claude", "window": "five_hour", "scope": "", "remaining": 95, "reset_at": soon, "observed_at": fresh},
            {"id": 4, "account_id": "acc-claude", "provider": "claude", "window": "daily", "scope": "", "remaining": 1, "reset_at": soon, "observed_at": old},
            {"id": 5, "account_id": "acc-claude", "provider": "claude", "window": "monthly", "scope": "", "remaining": 2, "reset_at": passed, "observed_at": fresh},
            # 停用的账号：读数再新也不出
            {"id": 6, "account_id": "acc-off", "provider": "codex", "window": "weekly", "scope": "", "remaining": 50, "reset_at": soon, "observed_at": fresh},
            {"id": 7, "account_id": "acc-off", "provider": "codex", "window": "daily", "scope": "", "remaining": 50, "reset_at": soon, "observed_at": old},
            # Codex：不在 windowOrder 里的（次窗口）排最后；余量不是 0–100 的不出；没有重置时间的照出
            {"id": 8, "account_id": "acc-codex", "provider": "codex", "window": "secondary", "scope": "", "remaining": 100, "reset_at": None, "observed_at": fresh},
            {"id": 9, "account_id": "acc-codex", "provider": "codex", "window": "daily", "scope": "", "remaining": 100, "reset_at": soon, "observed_at": fresh},
            {"id": 10, "account_id": "acc-codex", "provider": "codex", "window": "five_hour", "scope": "", "remaining": 0, "reset_at": soon, "observed_at": fresh},
            {"id": 11, "account_id": "acc-codex", "provider": "codex", "window": "billing", "scope": "", "remaining": 140, "reset_at": soon, "observed_at": fresh},
            # HG 的名字表里没有的服务和窗口：用原名
            {"id": 12, "account_id": "acc-new", "provider": "deepsea", "window": "hourly", "scope": "", "remaining": 7.5, "reset_at": soon, "observed_at": fresh},
        ],
    }
    r = _run(tmp_path, f"""
        def snapshot():
            print("HG 自己往标准输出打的东西，不该混进结果")
            return {snapshot!r}
        """, "--print")
    assert r.returncode == 0, r.stderr
    out = json.loads(r.stdout)
    rows = [(i["provider_name"], i["account"], i["window_name"], i["remaining"]) for i in out["items"]]
    assert rows == [
        ("Claude", "fu…@gmail.com · 主力", "5 小时", 95),
        ("Claude", "fu…@gmail.com · 主力", "每周", 34),
        ("Codex (GPT)", "ab…@example.org", "5 小时", 0),
        ("Codex (GPT)", "ab…@example.org", "每日", 100),
        ("Codex (GPT)", "ab…@example.org", "次窗口", 100),
        ("deepsea", "backup ze…@example.net", "hourly", 7.5),
    ]
    assert [i["order"] for i in out["items"]] == [0, 1, 2, 3, 4, 5]
    first = out["items"][0]
    assert first == {"provider": "claude", "provider_name": "Claude", "account_id": "acc-claude", "account": "fu…@gmail.com · 主力",
                     "account_fp": "c242a6fc3d50", "window": "five_hour",
                     "window_name": "5 小时", "scope": "", "remaining": 95, "reset_at": soon, "observed_at": fresh, "order": 0}
    assert out["items"][4]["reset_at"] is None
    assert out["hidden"] == 2                                   # 启用账号名下过期的两条（Claude 的每日、每月）；停用账号的不算
    assert "collected_at" in out and "error" not in out
    for email in ("fuyuki.longname", "stopped@", "zed.long"):   # 原始邮箱不离开 Mac mini
        assert email not in r.stdout


def test_hg_failure_is_reported_as_not_collected(tmp_path):
    """HG 读不出来：payload 带 error（箱庭据此知道这次没采到），退出码非零；没有钥匙、连不上箱庭时也是非零，不装作成功。"""
    broken = """
        def snapshot():
            raise RuntimeError("observations.sqlite 打不开，账号 user@example.com")
        """
    r = _run(tmp_path, broken, "--print")
    out = json.loads(r.stdout)
    assert r.returncode == 1 and out["items"] == [] and out["error"].startswith("RuntimeError: observations.sqlite 打不开")
    assert "someone.real" not in r.stdout and "so…@gmail.com" in out["error"]

    r = _run(tmp_path, broken)                                  # 真去交：这里没有钥匙
    assert r.returncode == 2 and "钥匙" in r.stderr
    (tmp_path / ".config" / "hakoniwa").mkdir(parents=True)
    (tmp_path / ".config" / "hakoniwa" / "collector.key").write_text("hk_test_key\n", encoding="utf-8")
    r = _run(tmp_path, broken)                                  # 有钥匙，但箱庭连不上
    assert r.returncode == 2 and "没交上去" in r.stderr and "hk_test_key" not in r.stderr + r.stdout


def test_forwards_hg_external_quotas_when_available(tmp_path):
    """HG 升级带 external_quotas.py 后，hg-quota-push.py 顺手把 cockpit/magpie 脱敏快照一并转发给箱庭。"""
    from hakoniwa.quotas import sanitize_telemetry_payload

    now = int(time.time() * 1000)
    (tmp_path / "external_quotas.py").write_text(textwrap.dedent(f"""
        def load_snapshots():
            return {{
                "cockpit": {{
                    "source": "cockpit",
                    "collected_at_ms": {now - 30_000},
                    "ok": True,
                    "via": "Cockpit Tools SQLite (mode=ro)",
                    "payload": {{
                        "upstream_quotas": [{{
                            "provider": "antigravity",
                            "account": "ha…@gmail.com",
                            "account_fp": "a8a8d41369a1",
                            "window": "gemini-5h",
                            "kind": "window",
                            "remaining": 98.0,
                            "total": 100.0,
                            "unit": "%",
                            "observed_at_ms": {now - 40_000},
                            "resets_at_ms": {now + 3_600_000},
                        }}]
                    }},
                }},
                "magpie": {{
                    "source": "magpie",
                    "collected_at_ms": {now - 20_000},
                    "ok": False,
                    "via": "Magpie HTTP",
                    "error": "connection refused for user@example.com",
                    "payload": {{}},
                }},
                "t3_pool": {{
                    "source": "t3_pool",
                    "collected_at_ms": {now - 10_000},
                    "ok": True,
                    "via": "WSL T3 Pool",
                    "payload": {{
                        "pool": {{
                            "profile": "default",
                            "allowed_providers": ["antigravity_hifumi"],
                            "disabled": ["antigravity_blue"],
                            "providers": [
                                {{"rank": 1, "provider": "antigravity_hifumi", "state": "ready", "model": "gemini-4-neon"}}
                            ],
                        }}
                    }},
                }},
            }}
    """), encoding="utf-8")
    r = _run(tmp_path, "def snapshot():\n    return {'accounts': [], 'quotas': []}\n", "--print", "--with-external")
    assert r.returncode == 0, r.stderr
    assert "user@example.com" not in r.stdout
    out = json.loads(r.stdout)
    evs = {e["source"]: e for e in out["external_events"]}
    assert set(evs) == {"cockpit", "magpie", "t3_pool"}

    clean_c = sanitize_telemetry_payload("cockpit", evs["cockpit"]["payload"])
    assert clean_c["ok"] is True and clean_c["items"] == 1
    assert clean_c["snapshot"]["upstream_quotas"][0]["account_fp"] == "a8a8d41369a1"
    assert clean_c["snapshot"]["upstream_quotas"][0]["observed_at"] is not None
    assert clean_c["snapshot"]["upstream_quotas"][0]["resets_at"] is not None

    clean_m = sanitize_telemetry_payload("magpie", evs["magpie"]["payload"])
    assert clean_m["ok"] is False and "ra…@gmail.com" in clean_m["error"]

    clean_t = sanitize_telemetry_payload("t3_pool", evs["t3_pool"]["payload"])
    assert clean_t["ok"] is True and clean_t["items"] == 2
    assert clean_t["snapshot"]["pool"]["providers"][0]["provider"] == "antigravity_hifumi"

