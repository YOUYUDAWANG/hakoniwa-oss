"""2026-11-19 Batch 2A 后端真门禁、统一审计、开源减负与采集器真身收口回归测试。"""

from __future__ import annotations

from pathlib import Path

from hakoniwa import agent_ui, t3_dispatch

ROOT = Path(__file__).resolve().parent.parent


def test_agent_ui_recognizes_hakoniwa_nijika_action_record():
    ref = agent_ui.tool_ui_reference(
        "mcp_alife_hakoniwa_nijika_action",
        {"op": "record", "action": {"type": "schedule_add", "date": "2026-11-20"}},
    )
    assert ref == {"kind": "page", "page": "calendar", "date": "2026-11-20"}
    ref2 = agent_ui.tool_ui_reference(
        "hakoniwa_nijika_action",
        {"op": "record", "action": {"type": "add", "collection": "transactions", "data": {"amount": 100}}},
    )
    assert ref2 == {"kind": "page", "page": "economy", "track": "personal"}
    # suggest 不是直接写入，不产生页面写入指针
    assert agent_ui.tool_ui_reference(
        "hakoniwa_nijika_action",
        {"op": "suggest", "action": {"type": "schedule_add", "date": "2026-11-20"}},
    ) is None


def test_t3_dispatch_uses_unified_server_api_routes():
    assert not hasattr(t3_dispatch, "APIRouter")
    assert not hasattr(t3_dispatch, "_auth_guard")
    from hakoniwa import http_core
    rs = t3_dispatch.routes(http_core)
    paths = {r.path for r in rs}
    assert "/api/dev/deliverables" in paths
    assert "/api/dev/deliverables/{deliverable_id:int}/merge" in paths
    assert "/api/connectors/dev-deliverable" in paths


def test_collector_real_body_lives_in_hakoniwa_collector():
    real = (ROOT / "deploy/mac/hakoniwa-collector.py").read_text(encoding="utf-8")
    shim = (ROOT / "deploy/mac/alife-collector.py").read_text(encoding="utf-8")
    assert len(real) > 20_000
    assert "~/Library/Logs/hakoniwa-collect.log" in real
    assert "PYTEST_CURRENT_TEST" in real
    assert len(shim) < 2_000 and "hakoniwa-collector.py" in shim


def test_mac_scripts_have_local_env_and_ssh_keepalive():
    for rel in ("deploy/mac/sample-machines.sh", "deploy/mac/collect.sh"):
        txt = (ROOT / rel).read_text(encoding="utf-8")
        assert ".config/hakoniwa/local.env" in txt
        assert "ServerAliveInterval=" in txt
        assert "-m hakoniwa.cli" in txt
    inst = (ROOT / "deploy/hands/install.sh").read_text(encoding="utf-8")
    assert "t3-run.sh" in inst and "t3-release.sh" in inst
