"""D3 执行与自动化地基验收测试套件（ACT-303 / ACT-304 / ACT-305）：
1. 全表 10/10 执行手 modes 规范定义、第三道闸权限分级、真实通电对齐（严禁把未授权手硬标 enabled=true）；
2. colab H3 重算力启动器：quotas 剩余 CU 阈值熔断 + 最长运行 TTL 自动关停看门狗（正常完成、异常抛错、超时强杀全路径释放）；
3. mika 手机端受控派活契约与 ADB 连通状态探测（序列号掩码、未解锁不伪装成功、operate 强制本人批准）；
4. verify_spec 四种白名单探针（sql_scalar 只读事务、http_check 允许列表与键值断言、file_sha256 哈希与路径防穿越、pytest 限定 tests/）
   以及注入/越界拦截；
5. 单事务原子结案（status='done'、verified_by='program'、row_history 快照、settings 状态键、年轮摘要）与失败回退/事务中途异常整单回滚。
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import sys
from datetime import date
from decimal import Decimal
from pathlib import Path

import httpx
import pytest

TESTS_DIR = Path(__file__).resolve().parent.parent
if str(TESTS_DIR) not in sys.path:
    sys.path.insert(0, str(TESTS_DIR))

from hakoniwa import hands, nenrin  # noqa: E402
from hakoniwa import card_actions as actions, confirm_cards as items  # noqa: E402
from hakoniwa.seal import Sealer  # noqa: E402

from fakes import FakeNenrin  # noqa: E402

TODAY = date(2026, 11, 11)


@pytest.mark.asyncio(loop_scope="session")
async def test_d3_1_all_10_hands_have_structured_modes_and_strict_third_gate(pool, clean):
    async with pool.acquire() as c:
        rows = await c.fetch("SELECT id, kind, modes, quota, enabled, note FROM hands ORDER BY id")
        assert len(rows) == 10
        by_id = {r["id"]: r for r in rows}
        for hid, r in by_id.items():
            ok, errs = hands.validate_hand_modes(r["modes"])
            assert ok, f"{hid} modes 违规: {errs}"
        # 8 只真实已验证手启用，claude-code 与 mika 如实保持 enabled=false
        enabled_ids = {hid for hid, r in by_id.items() if r["enabled"]}
        assert enabled_ids == {"grok-build", "cursor", "cursor-oci", "agy", "codex", "dsh", "macmini-shop", "colab"}
        assert len(enabled_ids) >= 7
        assert not by_id["claude-code"]["enabled"] and "登录" in by_id["claude-code"]["note"]
        assert not by_id["mika"]["enabled"] and "ADB" in by_id["mika"]["note"]


@pytest.mark.asyncio(loop_scope="session")
async def test_d3_5_colab_budget_circuit_breaker_and_ttl_watchdog_teardown(pool, clean):
    calls: list[list[str]] = []

    async def fake_runner(argv: list[str], timeout: float = 60.0) -> tuple[int, str, str]:
        calls.append(list(argv))
        return 0, "ok\n", ""

    async with pool.acquire() as c:
        await c.execute("DELETE FROM quotas WHERE lower(service) = 'colab'")
        # 1. 无账号或余额低于阈值：触发熔断，绝不调用 h3ctl up
        await c.execute(
            "INSERT INTO quotas(service, name, unit, remaining, reset_kind, auto_key, auto_error, created_by, source) "
            "VALUES ('Colab', 'low_acct', 'CU', 19.5, '到期作废', 'colab:low_acct', '', 'collector', 'auto:colab')"
        )
        b_low = await hands.check_colab_budget(c, min_cu=50)
        assert not b_low["ok"] and "低于熔断阈值" in b_low["reason"]
        with pytest.raises(hands.ColabBudgetError):
            await hands.launch_colab_compute(c, min_cu=50, ttl_seconds=5.0, runner=fake_runner, h3ctl_bin="/opt/h3ctl")
        assert calls == []

        # 2. 充足算力（acct3=300 CU, midori=120 CU，但有 auto_error 的账号不计入可用池）
        await c.execute(
            """INSERT INTO quotas(service, name, unit, remaining, reset_kind, auto_key, auto_error, created_by, source) VALUES
               ('Colab', 'acct3', 'CU', 300.0, '到期作废', 'colab:acct3', '', 'collector', 'auto:colab'),
               ('Colab', 'expired_acct', 'CU', 999.0, '到期作废', 'colab:expired_acct', 'token expired', 'collector', 'auto:colab')"""
        )
        b_ok = await hands.check_colab_budget(c, min_cu=50)
        assert b_ok["ok"] and Decimal(b_ok["total_cu"]) == Decimal("319.5") and b_ok["best_account"] == "acct3"

        # 3. 正常完成：自动选最高余额账号 acct3 拉起并在结束时调用 down --force
        async def fast_job():
            return {"frames": 24}

        res_ok = await hands.launch_colab_compute(
            c, gpu="L4", session="job1", min_cu=50, ttl_seconds=10.0, work=fast_job, runner=fake_runner, h3ctl_bin="/opt/h3ctl"
        )
        assert res_ok["ok"] and not res_ok["timed_out"] and res_ok["teardown_ok"]
        assert res_ok["account"] == "acct3" and res_ok["result"] == {"frames": 24}
        assert calls == [
            ["/opt/h3ctl", "up", "-a", "acct3", "-g", "L4", "-s", "job1", "-p", "fast"],
            ["/opt/h3ctl", "down", "-a", "acct3", "-s", "job1", "--force"],
        ]

        # 4. 超出最长运行 TTL：看门狗立即中断任务并强制执行 down --force 释放 GPU
        calls.clear()

        async def hung_job():
            await asyncio.sleep(30.0)

        res_ttl = await hands.launch_colab_compute(
            c, gpu="G4", session="hung1", min_cu=50, ttl_seconds=0.08, work=hung_job, runner=fake_runner, h3ctl_bin="/opt/h3ctl"
        )
        assert not res_ttl["ok"] and res_ttl["timed_out"] is True and res_ttl["teardown_ok"] is True
        assert calls[-1] == ["/opt/h3ctl", "down", "-a", "acct3", "-s", "hung1", "--force"]

        # 5. 工作协程内部抛错：依然先执行 down --force 再向上抛出原异常
        calls.clear()

        async def crashing_job():
            raise RuntimeError("OOM in workflow")

        with pytest.raises(RuntimeError, match="OOM"):
            await hands.launch_colab_compute(
                c, gpu="G4", session="crash1", min_cu=50, ttl_seconds=10.0, work=crashing_job, runner=fake_runner, h3ctl_bin="/opt/h3ctl"
            )
        assert calls[-1] == ["/opt/h3ctl", "down", "-a", "acct3", "-s", "crash1", "--force"]


@pytest.mark.asyncio(loop_scope="session")
async def test_d3_5_mika_mobile_contract_and_honest_adb_probe(pool, clean, settings):
    sealer = Sealer(settings.seal_key.get_secret_value())
    # operate 模式缺少本人批准必须拒绝
    with pytest.raises(ValueError, match="approved_by"):
        hands.build_mika_contract("operate", "打开设置页")
    with pytest.raises(ValueError, match="白名单"):
        hands.build_mika_contract("check", "查状态", probe="rm_rf")

    async def empty_adb(argv, timeout=8.0):
        return 0, "List of devices attached\n\n", ""

    async def authed_adb(argv, timeout=8.0):
        if "devices" in argv:
            return 0, "List of devices attached\nR58M42ABCDEF\tdevice usb:1-1 product:beyond1lte model:SM_G9730\n", ""
        return 0, "Current Battery Service state:\n  level: 86\n  status: 2\n", ""

    st_none = await hands.probe_mika_adb(adb_bin="/usr/bin/true", runner=empty_adb)
    assert not st_none["ok"] and st_none["authorized_count"] == 0

    st_ok = await hands.probe_mika_adb(adb_bin="/usr/bin/true", runner=authed_adb)
    assert st_ok["ok"] and st_ok["authorized_count"] == 1
    assert st_ok["devices"][0]["serial"] == "***CDEF" and "R58M42AB" not in json.dumps(st_ok)

    async with pool.acquire() as c:
        iid = await items.create(
            c, sealer, run_id=None, key="dispatch:mika-bat", mode="done", kind="派活", title="查 S10 电量",
            why="", action={"type": "dispatch", "project": "人生", "to": "mika", "mode": "check", "task": "看电量"},
            status="accepted", exec_={"hand": "mika", "mode": "check", "event_id": "dispatch-mika-1", "state": "sent"},
        )
        # 手机未连接时绝不伪装回报
        unavail = await hands.mika_dispatch_and_report(
            c, sealer, event_id="dispatch-mika-1", task="看电量", mode="check", probe="battery", adb_bin="/usr/bin/true", runner=empty_adb
        )
        assert not unavail["ok"] and unavail["state"] == "device_unavailable"
        assert await c.fetchval("SELECT count(*) FROM hand_reports WHERE item_id=$1", iid) == 0

        # 手机已授权在线时正常采回只读电量报告
        reported = await hands.mika_dispatch_and_report(
            c, sealer, event_id="dispatch-mika-1", task="看电量", mode="check", probe="battery", adb_bin="/usr/bin/true", runner=authed_adb
        )
        assert reported["ok"] and reported["item_id"] == iid
        reps = await hands.reports(c, sealer, item_id=iid, full=True)
        assert "level: 86" in reps[0]["text"]


def test_d3_4_verify_spec_whitelist_blocks_injection_ssrf_and_path_traversal(tmp_path):
    safe_dir = tmp_path / "safe"
    safe_dir.mkdir()
    good_file = safe_dir / "artifact.json"
    good_file.write_text('{"ok": true}')
    secret_file = safe_dir / ".env.production"
    secret_file.write_text("SECRET=1")

    # 1. 非法探针类型或夹带 shell 参数
    with pytest.raises(hands.VerifySpecError):
        hands.validate_verify_spec([{"type": "shell", "cmd": "id"}])
    with pytest.raises(hands.VerifySpecError):
        hands.validate_verify_spec([{"type": "pytest", "targets": ["tests/test_cli.py"], "shell": True}])

    # 2. SQL 注入、多语句、写操作与服务端读文件函数拦截
    for bad_sql in (
        "DELETE FROM hands",
        "SELECT 1; DROP TABLE hands",
        "SELECT 1 -- comment",
        "WITH d AS (DELETE FROM hands RETURNING 1) SELECT count(*) FROM d",
        "SELECT pg_read_file('/etc/passwd')",
    ):
        with pytest.raises(hands.VerifySpecError):
            hands.validate_verify_spec([{"type": "sql_scalar", "sql": bad_sql, "op": "eq", "expected": 1}])

    # 3. HTTP 非白名单外网/元数据地址与 POST 方法拦截
    for bad_http in (
        {"type": "http_check", "url": "http://169.254.169.254/latest/meta-data/"},
        {"type": "http_check", "url": "https://evil.example.com/hook"},
        {"type": "http_check", "url": "http://127.0.0.1:8890/health", "method": "POST"},
    ):
        with pytest.raises(hands.VerifySpecError):
            hands.validate_verify_spec([bad_http])

    # 4. 文件路径穿越与敏感密钥文件拦截
    with pytest.raises(hands.VerifySpecError):
        hands.validate_verify_spec([{"type": "file_sha256", "path": str(tmp_path / "outside.txt")}], allowed_roots=[safe_dir])
    with pytest.raises(hands.VerifySpecError):
        hands.validate_verify_spec([{"type": "file_sha256", "path": str(secret_file)}], allowed_roots=[safe_dir])
    with pytest.raises(hands.VerifySpecError):
        hands.validate_verify_spec([{"type": "file_sha256", "path": "~/services/hermes-alice-proto/SOUL.md"}], allowed_roots=[Path.home()])

    # 5. pytest 越出 tests/ 目录拦截
    for bad_target in ("hakoniwa/hands.py", "tests/../setup.py", "/etc/passwd", "tests/test_cli.py;id"):
        with pytest.raises(hands.VerifySpecError):
            hands.validate_verify_spec([{"type": "pytest", "targets": [bad_target]}])


@pytest.mark.asyncio(loop_scope="session")
async def test_d3_4_all_four_probes_atomic_settlement_nenrin_sync_and_rollback(pool, clean, settings, tmp_path):
    sealer = Sealer(settings.seal_key.get_secret_value())
    fake_nenrin = FakeNenrin()
    fake_nenrin.known_projects.add("hakoniwa")
    nen_client = nenrin.NenrinClient(settings, transport=httpx.MockTransport(fake_nenrin.handler))

    # 构造受控临时仓库以快速确定性地验证 file_sha256 与 pytest 子进程探针
    mini_repo = tmp_path / "mini_repo"
    (mini_repo / "tests").mkdir(parents=True)
    smoke_test = mini_repo / "tests" / "test_mini_ok.py"
    smoke_test.write_text("def test_mini_math():\n    assert 2 + 2 == 4\n")
    failing_test = mini_repo / "tests" / "test_mini_fail.py"
    failing_test.write_text("def test_mini_broken():\n    assert 2 + 2 == 5\n")
    report_artifact = mini_repo / "report_out.txt"
    report_artifact.write_text("verified artifact payload\n")
    expected_sha = hashlib.sha256(report_artifact.read_bytes()).hexdigest()

    http_mock = httpx.MockTransport(
        lambda req: httpx.Response(200, json={"ok": True, "service": {"state": "healthy", "workers": 3}})
    )

    full_spec = {
        "summary": "四类确定性探针全部核验通过",
        "status_kv": {"key": "hands.status.last_patrol", "value": "all_green"},
        "nenrin": {
            "project": "hakoniwa",
            "text": "2026-11-11 D3 巡检派活经 sql_scalar/http_check/file_sha256/pytest 四重确定性断言自动结案。",
            "evidence_date": "2026-11-11",
        },
        "checks": [
            {"type": "sql_scalar", "name": "hands_count", "sql": "SELECT count(*) FROM hands", "op": "eq", "expected": 10},
            {
                "type": "http_check",
                "name": "health_json",
                "url": "http://127.0.0.1:8890/health",
                "expect_status": 200,
                "json_expect": {"ok": True, "service.state": "healthy", "service.workers": 3},
            },
            {"type": "file_sha256", "name": "artifact_hash", "path": str(report_artifact), "exists": True, "sha256": expected_sha},
            {"type": "pytest", "name": "mini_pytest", "targets": ["tests/test_mini_ok.py"]},
        ],
    }

    try:
        async with pool.acquire() as c:
            # --- 场景 A：事务中途异常时整单 100% 原子回滚（不留脏 hand_reports / row_history / settings / status='done'） ---
            rollback_id = await items.create(
                c, sealer, run_id=None, key="dispatch:atomic-rb", mode="done", kind="派活", title="回滚测试派活",
                why="", action={"type": "dispatch", "project": "人生", "to": "cursor-oci", "mode": "check", "task": "t"},
                status="accepted", exec_={"hand": "cursor-oci", "mode": "check", "event_id": "ev-rb-1", "state": "sent", "verify_spec": full_spec},
            )

            async def boom_hook(_conn):
                raise RuntimeError("simulated mid-transaction crash")

            with pytest.raises(RuntimeError, match="simulated mid-transaction crash"):
                await hands.save_report(
                    c,
                    sealer,
                    "ev-rb-1",
                    "报告正文",
                    "cursor-oci",
                    "check",
                    repo_root=mini_repo,
                    allowed_roots=[mini_repo],
                    http_transport=http_mock,
                    _tx_hook=boom_hook,
                )

            rb_row = await c.fetchrow("SELECT status, exec FROM butler_items WHERE id=$1", rollback_id)
            assert rb_row["status"] == "accepted" and rb_row["exec"].get("state") == "sent" and "verified_by" not in rb_row["exec"]
            assert await c.fetchval("SELECT count(*) FROM hand_reports WHERE item_id=$1", rollback_id) == 0
            assert await c.fetchval("SELECT count(*) FROM row_history WHERE tbl='butler_items' AND row_id=$1", rollback_id) == 0
            assert await c.fetchval("SELECT value FROM settings WHERE key='hands.status.last_patrol'") is None

            # --- 场景 B：四类探针全过，单事务结案 + row_history 快照 + settings 写入 + 年轮写回 ---
            got_id = await hands.save_report(
                c,
                sealer,
                "ev-rb-1",
                "结论：OCI 与本地产物核查全绿。",
                "cursor-oci",
                "check",
                nenrin=nen_client,
                repo_root=mini_repo,
                allowed_roots=[mini_repo],
                http_transport=http_mock,
            )
            assert got_id == rollback_id
            settled = await items.get(c, sealer, rollback_id, TODAY)
            assert settled["status"] == "done"
            assert settled["exec"]["state"] == "done" and settled["exec"]["verified_by"] == "program"
            assert settled["exec"]["verify_detail"]["passed_count"] == 4
            assert settled["action"]["verification"]["by"] == "program"
            assert settled["exec"].get("nenrin_fact") is not None
            assert await c.fetchval("SELECT value FROM settings WHERE key='hands.status.last_patrol'") == "all_green"
            hist = await c.fetchrow("SELECT actor, before FROM row_history WHERE tbl='butler_items' AND row_id=$1", rollback_id)
            before = hist["before"] if isinstance(hist["before"], dict) else json.loads(hist["before"])
            assert hist["actor"] == "program-verify" and before["status"] == "accepted"

            # --- 场景 C：任一探针未通过（pytest 失败），绝不伪装成功，置 needs_review 交回复核 ---
            fail_spec = {
                "checks": [
                    {"type": "sql_scalar", "name": "sql_ok", "sql": "SELECT 1", "op": "eq", "expected": 1},
                    {"type": "pytest", "name": "broken_suite", "targets": ["tests/test_mini_fail.py"]},
                ]
            }
            fail_id = await items.create(
                c, sealer, run_id=None, key="dispatch:atomic-fail", mode="done", kind="派活", title="失败回退测试",
                why="", action={"type": "dispatch", "project": "人生", "to": "codex", "mode": "review", "task": "t"},
                status="accepted", exec_={"hand": "codex", "mode": "review", "event_id": "ev-fail-1", "state": "sent", "verify_spec": fail_spec},
            )
            await hands.save_report(
                c, sealer, "ev-fail-1", "交回报告但测试未过", "codex", "review", repo_root=mini_repo, allowed_roots=[mini_repo]
            )
            failed_item = await items.get(c, sealer, fail_id, TODAY)
            assert failed_item["status"] == "accepted"
            assert failed_item["exec"]["state"] == "needs_review"
            assert "verified_by" not in failed_item["exec"]
            assert failed_item["exec"]["verify_detail"]["failed"] == ["broken_suite"]

            # 修复失败测试后通过 items.program_verify_dispatch 复跑，成功结案
            failing_test.write_text("def test_mini_broken():\n    assert 2 + 2 == 4\n")
            env = actions.Env(sealer=sealer, nenrin=nen_client, loop=None, today=TODAY)
            re_verified = await items.program_verify_dispatch(c, env, fail_id, repo_root=mini_repo, allowed_roots=[mini_repo])
            assert re_verified["ok"] and re_verified["item"]["status"] == "done"
            assert re_verified["item"]["exec"]["verified_by"] == "program"
    finally:
        await nen_client.aclose()


@pytest.mark.asyncio(loop_scope="session")
async def test_d3_scoring_metrics_across_five_dispatches_and_four_distinct_hands(pool, clean, settings):
    """对齐 docs/archive/optimization_plan.md §2.4 L334-345 的打分 SQL：5 单跨 5 只不同手全部经 verified_by='program' 自动结案且 needs_review=0。"""
    sealer = Sealer(settings.seal_key.get_secret_value())
    dispatches = [
        ("grok-build", "research"),
        ("cursor-oci", "check"),
        ("agy", "answer"),
        ("codex", "review"),
        ("macmini-shop", "check"),
    ]
    async with pool.acquire() as c:
        for idx, (hid, mode) in enumerate(dispatches, 1):
            ev_id = f"dispatch-score-{idx}"
            await items.create(
                c,
                sealer,
                run_id=None,
                key=f"dispatch:score-{hid}",
                mode="done",
                kind="派活",
                title=f"巡检 {hid}",
                why="",
                action={"type": "dispatch", "project": "人生", "to": hid, "mode": mode, "task": "只读核验"},
                status="accepted",
                exec_={
                    "hand": hid,
                    "mode": mode,
                    "event_id": ev_id,
                    "state": "sent",
                    "verify_spec": [
                        {"type": "sql_scalar", "name": "hand_exists", "sql": "SELECT count(*) FROM hands WHERE id = $1 AND enabled = true", "params": [hid], "op": "eq", "expected": 1}
                    ],
                },
            )
            await hands.save_report(c, sealer, ev_id, f"结论：{hid} 只读核验完成。", hid, mode)

        distinct_hands = await c.fetchval("SELECT count(DISTINCT hand) FROM hand_reports")
        disp = await c.fetchrow(
            """SELECT count(*) AS total,
                      count(*) FILTER (WHERE coalesce(exec->>'verified_by', '') <> '') AS verified,
                      count(*) FILTER (WHERE exec->>'verified_by' = 'program') AS prog_verified,
                      count(*) FILTER (WHERE exec->>'state' = 'needs_review') AS needs_review
               FROM butler_items
               WHERE (kind='派活' OR key LIKE 'dispatch%') AND status IN ('accepted', 'done')"""
        )
        assert distinct_hands >= 5
        assert disp["total"] == 5 and disp["verified"] == 5 and disp["prog_verified"] == 5 and disp["needs_review"] == 0


@pytest.mark.asyncio(loop_scope="session")
async def test_stageb_script_refuses_apply_without_seal_key(monkeypatch, settings):
    """Stage B 实测脚本 --apply 模式缺少 HAKONIWA_SEAL_KEY 时必须硬拦截抛错，绝不用空密钥或临时密钥。"""
    import importlib.util
    from pydantic import SecretStr
    from hakoniwa import config

    spec = importlib.util.spec_from_file_location(
        "p23_hands_probe_and_verify",
        Path(__file__).resolve().parents[2] / "scripts" / "p23_hands_probe_and_verify.py",
    )
    mod = importlib.util.module_from_spec(spec)
    assert spec and spec.loader
    spec.loader.exec_module(mod)

    # dry-run 只读预览无需访问线上库即可校验全部 6 单 verify_spec 合法性
    dry = await mod.dispatch_and_verify_on_oci(apply=False)
    assert dry["apply"] is False and dry["planned_dispatches"] == 6

    empty_cfg = settings.model_copy(update={"seal_key": SecretStr("")})
    monkeypatch.setattr(config, "get_settings", lambda: empty_cfg)
    with pytest.raises(RuntimeError, match="HAKONIWA_SEAL_KEY"):
        await mod.dispatch_and_verify_on_oci(apply=True)

