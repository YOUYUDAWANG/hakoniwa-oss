"""MCP 大工具输出治理与暗号加密外置回归测试（含生命周期、多主体策略隔离、无损回退与字节口径验证）。"""

from __future__ import annotations

import json
import os
import threading
import time
from pathlib import Path

import httpx
import pytest
from starlette.testclient import TestClient

from hakoniwa import mcp_tool_output, nenrin, nijika_bridge, server
from hakoniwa.auth import create_key
from hakoniwa.seal import Sealer, new_key

from fakes import FakeNenrin


def _make_sealer() -> Sealer:
    return Sealer(new_key())


def _call_mcp(tc: TestClient, key: str, tool: str, args: dict, headers_extra: dict[str, str] | None = None) -> tuple[str, dict | str]:
    body = {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": tool, "arguments": args}}
    headers = {
        "Accept": "application/json, text/event-stream",
        "Content-Type": "application/json",
        "Authorization": f"Bearer {key}",
        **(headers_extra or {}),
    }
    resp = tc.post("/mcp", json=body, headers=headers)
    assert resp.status_code == 200
    res = resp.json().get("result", {})
    text = "".join(c.get("text", "") for c in res.get("content", []))
    return ("error", text) if res.get("isError") else ("ok", res.get("structuredContent") or json.loads(text))


def test_small_payload_passes_through_unchanged(tmp_path: Path):
    sealer = _make_sealer()
    orig = {"ok": True, "count": 2, "items": [{"id": 1, "title": "普通小返回"}]}
    out = mcp_tool_output.bound_mcp_tool_output(
        orig, tool_name="hakoniwa_list", owner_actor="key:test", policy_id="read", blob_dir=tmp_path, sealer=sealer,
    )
    assert out == orig
    assert not (tmp_path / "mcp_tool_outputs").exists()


def test_compact_single_line_json_and_list_offload_and_roundtrip(tmp_path: Path):
    """复现现网 60K 紧凑单行 JSON：控制内联 <=12K 字、HMAC 加密落盘、精确报告 chars 与 utf8 bytes、分页拼回一致并可检索。"""
    sealer = _make_sealer()
    big_t3 = {
        "ok": True,
        "thread_id": "th_big_60k",
        "environment_id": "wsl",
        "status": "running",
        "messages": [
            {"id": i, "role": "assistant", "text": ("超长构建日志片段🔥e\u0301" * 160) + (f" TARGET_MARKER_{i}" if i == 17 else "")}
            for i in range(42)
        ],
        "diff": "+" + ("x" * 24_000),
    }
    raw_expected = json.dumps(big_t3, ensure_ascii=False)
    assert len(raw_expected) > 55_000

    bounded = mcp_tool_output.bound_mcp_tool_output(
        big_t3,
        tool_name="hakoniwa_nijika_t3",
        owner_actor="key:nijika",
        policy_id="nijika_t3",
        blob_dir=tmp_path,
        sealer=sealer,
    )
    assert len(json.dumps(bounded, ensure_ascii=False)) <= mcp_tool_output.MAX_INLINE_CHARS
    assert bounded["thread_id"] == "th_big_60k"
    assert isinstance(bounded["messages"], list) and len(bounded["messages"]) > 0
    meta = bounded["_artifact_overflow"]
    assert meta["truncated"] is True and meta["persisted"] is True
    assert meta["lines_clipped"] >= 1
    assert meta["total_chars"] == len(raw_expected)
    assert meta["total_utf8_bytes"] == len(raw_expected.encode("utf-8"))
    assert meta["total_utf8_bytes"] > meta["total_chars"]
    assert meta["snapshot_semantics"] == "historical_snapshot"
    ref = str(meta["artifact_ref"])
    assert ref.startswith("v2:nijika_t3:")

    # 磁盘落盘文件必须经 Sealer AES-256-GCM 加密且绝不含明文隐私标识，权限 0600
    seal_files = list((tmp_path / "mcp_tool_outputs" / "v2" / "nijika_t3").rglob("*.seal"))
    assert len(seal_files) == 1
    disk_txt = seal_files[0].read_text(encoding="utf-8")
    assert disk_txt.startswith("enc:v1:")
    assert "TARGET_MARKER_17" not in disk_txt and "th_big_60k" not in disk_txt
    assert (os.stat(seal_files[0]).st_mode & 0o777) == 0o600

    # 分页完整拼回，字符与字节 100% 还原
    assembled: list[str] = []
    off = 0
    while True:
        page = mcp_tool_output.read_tool_artifact(
            ref,
            caller_actor="key:nijika",
            allowed_policies={"read", "sealed_data", "nijika", "nijika_t3"},
            blob_dir=tmp_path,
            sealer=sealer,
            offset=off,
            limit=8000,
        )
        assert page["chunk"].encode("utf-8").decode("utf-8") == page["chunk"]
        assembled.append(page["chunk"])
        if not page["has_more"]:
            break
        assert page["next_offset"] > off
        off = page["next_offset"]
    assert "".join(assembled) == raw_expected

    q_res = mcp_tool_output.read_tool_artifact(
        ref,
        caller_actor="key:nijika",
        allowed_policies={"nijika_t3"},
        blob_dir=tmp_path,
        sealer=sealer,
        query="TARGET_MARKER_17",
    )
    assert q_res["match_count"] >= 1
    assert any("TARGET_MARKER_17" in m["snippet"] for m in q_res["matches"])


def test_scope_bucket_isolation_and_exclusion_whitelist_and_retention(tmp_path: Path):
    """验证 read/mail/sealed_data 跨策略与跨主体越权拦截、防自驱逐白名单、路径穿越拒绝与 7 天清理。"""
    sealer = _make_sealer()
    secret_payload = {"items": [{"id": i, "secret": "用户私密日记_" + ("a" * 800)} for i in range(25)]}
    res = mcp_tool_output.bound_mcp_tool_output(
        secret_payload, owner_actor="key:alice", policy_id="sealed_data", tool_name="hakoniwa_list", blob_dir=tmp_path, sealer=sealer,
    )
    sealed_ref = res["_artifact_overflow"]["artifact_ref"]
    assert sealed_ref.startswith("v2:sealed_data:")

    with pytest.raises(PermissionError):
        mcp_tool_output.read_tool_artifact(
            sealed_ref, caller_actor="key:alice", allowed_policies={"read"}, blob_dir=tmp_path, sealer=sealer,
        )

    # 同权限不同主体亦禁止互读
    with pytest.raises(PermissionError):
        mcp_tool_output.read_tool_artifact(
            sealed_ref, caller_actor="key:bob", allowed_policies={"read", "sealed_data"}, blob_dir=tmp_path, sealer=sealer,
        )

    # mail 策略隔离
    mail_payload = {"messages": [{"id": f"m{i}", "subject": "账单_" + ("b" * 900)} for i in range(25)]}
    m_res = mcp_tool_output.bound_mcp_tool_output(
        mail_payload, owner_actor="key:alice", policy_id="mail", tool_name="mail_search", blob_dir=tmp_path, sealer=sealer,
    )
    mail_ref = m_res["_artifact_overflow"]["artifact_ref"]
    assert mail_ref.startswith("v2:mail:")
    with pytest.raises(PermissionError):
        mcp_tool_output.read_tool_artifact(
            mail_ref, caller_actor="key:alice", allowed_policies={"read", "sealed_data"}, blob_dir=tmp_path, sealer=sealer,
        )
    assert mcp_tool_output.read_tool_artifact(
        mail_ref, caller_actor="key:alice", allowed_policies={"mail"}, blob_dir=tmp_path, sealer=sealer, query="账单_bb",
    )["match_count"] >= 1

    # 非法路径穿越 ref 拒绝
    for bad in ("../etc/passwd", "v2:sealed_data:../../x", "bad:0123456789abcdef01234567"):
        with pytest.raises(ValueError):
            mcp_tool_output.read_tool_artifact(
                bad, caller_actor="key:alice", allowed_policies={"read", "sealed_data", "mail"}, blob_dir=tmp_path, sealer=sealer,
            )

    # 防自驱逐白名单
    large_read = {"artifact_ref": sealed_ref, "chunk": "z" * 19_000}
    self_out = mcp_tool_output.bound_mcp_tool_output(
        large_read, owner_actor="key:alice", policy_id="sealed_data", tool_name="hakoniwa_tool_artifact", blob_dir=tmp_path, sealer=sealer,
    )
    assert self_out is large_read and "_artifact_overflow" not in self_out

    # 7 天过期清理
    old_file = tmp_path / "mcp_tool_outputs" / "sealed" / "deadbeef0123456789abcdef.seal"
    old_file.parent.mkdir(parents=True, exist_ok=True)
    old_file.write_text("enc:v1:old", encoding="utf-8")
    old_ts = time.time() - (mcp_tool_output.RETENTION_SECONDS + 120)
    os.utime(old_file, (old_ts, old_ts))
    removed = mcp_tool_output.cleanup_expired_artifacts(tmp_path, force=True, sealer=sealer)
    assert removed == 1
    assert not old_file.exists()
    assert list((tmp_path / "mcp_tool_outputs" / "v2" / "sealed_data").rglob("*.seal"))


def test_f1_to_f4_unicode_case_failclosed_bucket_and_hard_budget(tmp_path: Path):
    """覆盖 Unicode 膨胀不偏移、无密钥屏蔽预览、未知负载从严与极限字典 <=12K。"""
    sealer = _make_sealer()
    tricky = {"items": [{"idx": 1, "note": ("İ" * 240) + "👩‍🔬e\u0301" + ("中" * 5000) + " FIND_UNI_HIT " + ("尾" * 8000)}]}
    b_res = mcp_tool_output.bound_mcp_tool_output(
        tricky, owner_actor="key:nijika", policy_id="nijika", tool_name="hakoniwa_nijika_context", blob_dir=tmp_path, sealer=sealer,
    )
    ref_u = b_res["_artifact_overflow"]["artifact_ref"]
    q_u = mcp_tool_output.read_tool_artifact(
        ref_u, caller_actor="key:nijika", allowed_policies={"nijika"}, blob_dir=tmp_path, sealer=sealer, query="FIND_UNI_HIT",
    )
    assert q_u["match_count"] == 1 and "FIND_UNI_HIT" in q_u["matches"][0]["snippet"]
    q_u["matches"][0]["snippet"].encode("utf-8").decode("utf-8")

    sealed_no_key = mcp_tool_output.bound_mcp_tool_output(
        {"items": [{"secret": "PRIVATE_SECRET_XYZ_" + ("a" * 15_000)}]},
        owner_actor="key:aris",
        policy_id="sealed_data",
        tool_name="hakoniwa_list",
        blob_dir=tmp_path,
        sealer=None,
    )
    assert sealed_no_key["_artifact_overflow"]["persisted"] is False
    assert "PRIVATE_SECRET_XYZ" not in json.dumps(sealed_no_key, ensure_ascii=False)
    assert "items" not in sealed_no_key

    ambiguous = mcp_tool_output.bound_mcp_tool_output(
        {"data": "x" * 16_000}, owner_actor="key:aris", tool_name="unknown_tool", allow_sealed=False, blob_dir=tmp_path, sealer=sealer,
    )
    amb_ref = ambiguous["_artifact_overflow"]["artifact_ref"]
    assert amb_ref.startswith("v2:sealed_data:")
    with pytest.raises(PermissionError):
        mcp_tool_output.read_tool_artifact(
            amb_ref, caller_actor="key:aris", allowed_policies={"read"}, blob_dir=tmp_path, sealer=sealer,
        )

    huge_keys = {f"big_{i}": "k" * 700 for i in range(40)}
    huge_keys["ok"] = True
    fit_out = mcp_tool_output.bound_mcp_tool_output(
        huge_keys, owner_actor="key:aris", policy_id="read", tool_name="hakoniwa_list", blob_dir=tmp_path, sealer=sealer,
    )
    assert len(json.dumps(fit_out, ensure_ascii=False)) <= mcp_tool_output.MAX_INLINE_CHARS
    assert fit_out["_artifact_overflow"]["truncated"] is True


def test_reuse_after_7d_does_not_delete_just_persisted_artifact(tmp_path: Path):
    """复现并回归锁死缺陷 #1：同内容 >7 天后复写必须先清理再写盘并刷新 mtime，绝不可返回 persisted=True 却引用空文件。"""
    sealer = _make_sealer()
    payload = {"items": [{"id": i, "body": "复写验证载荷_" + ("x" * 700)} for i in range(25)]}
    t0 = 1_765_000_000.0
    first = mcp_tool_output.bound_mcp_tool_output(
        payload, owner_actor="key:alice", policy_id="sealed_data", tool_name="hakoniwa_list",
        blob_dir=tmp_path, sealer=sealer, now=t0,
    )
    ref = first["_artifact_overflow"]["artifact_ref"]
    seal_files = list((tmp_path / "mcp_tool_outputs" / "v2" / "sealed_data").rglob("*.seal"))
    assert len(seal_files) == 1
    # 模拟 8 天前的残留文件（既未扫除、mtime 也超 7 天）
    t_day8 = t0 + (8 * 86_400)
    os.utime(seal_files[0], (t0, t0))

    reused = mcp_tool_output.bound_mcp_tool_output(
        payload, owner_actor="key:alice", policy_id="sealed_data", tool_name="hakoniwa_list",
        blob_dir=tmp_path, sealer=sealer, now=t_day8,
    )
    assert reused["_artifact_overflow"]["persisted"] is True
    assert reused["_artifact_overflow"]["artifact_ref"] == ref
    assert seal_files[0].is_file()
    assert seal_files[0].stat().st_mtime >= t_day8 - 1.0
    read_back = mcp_tool_output.read_tool_artifact(
        ref, caller_actor="key:alice", allowed_policies={"sealed_data"}, blob_dir=tmp_path, sealer=sealer, now=t_day8 + 60,
    )
    assert "复写验证载荷_" in read_back["chunk"]

    # 推进至第 31 天（超过 MAX_RETENTION_SECONDS=30 天隐私硬上限）后，旧任务周期失效，不会因反复读写无限永生
    t_day31 = t0 + (31 * 86_400)
    with pytest.raises(mcp_tool_output.ArtifactExpiredError) as exc_info:
        mcp_tool_output.read_tool_artifact(
            ref, caller_actor="key:alice", allowed_policies={"sealed_data"}, blob_dir=tmp_path, sealer=sealer, now=t_day31,
        )
    assert "当前最新实时状态" in str(exc_info.value)


def test_active_task_retention_protection_and_hard_privacy_cap(tmp_path: Path):
    """验证三级保留：活跃任务依赖的结果 7~30 天内免删；任务结束立刻随清理失效；超 30 天绝对隐私上限强删。"""
    sealer = _make_sealer()
    t0 = 1_765_000_000.0
    payload = {"items": [{"id": i, "text": "任务依赖证据_" + ("y" * 700)} for i in range(25)]}
    res = mcp_tool_output.bound_mcp_tool_output(
        payload, owner_actor="key:nijika", policy_id="nijika", tool_name="hakoniwa_nijika_context",
        task_ref="inbox:99", blob_dir=tmp_path, sealer=sealer, now=t0,
    )
    assert res["_artifact_overflow"]["retention_class"] == "active_task"
    ref = res["_artifact_overflow"]["artifact_ref"]

    t_day10 = t0 + (10 * 86_400)
    removed_active = mcp_tool_output.cleanup_expired_artifacts(
        tmp_path, force=True, sealer=sealer, active_task_refs={"inbox:99"}, now=t_day10,
    )
    assert removed_active == 0
    got = mcp_tool_output.read_tool_artifact(
        ref, caller_actor="key:nijika", allowed_policies={"nijika"},
        active_task_refs={"inbox:99"}, blob_dir=tmp_path, sealer=sealer, now=t_day10,
    )
    assert got["retention_class"] == "active_task" and "任务依赖证据_" in got["chunk"]

    # Grok F3 回归：活跃任务期间于 t0+10d 同内容复写不得把 expires_at 续期到 t0+17d/30d；一旦任务完结，立刻过期清理
    t_reuse = t0 + (10 * 86_400)
    re_active = mcp_tool_output.bound_mcp_tool_output(
        payload, owner_actor="key:nijika", policy_id="nijika", tool_name="hakoniwa_nijika_context",
        task_ref="inbox:99", active_task_refs={"inbox:99"}, blob_dir=tmp_path, sealer=sealer, now=t_reuse,
    )
    assert re_active["_artifact_overflow"]["persisted"] is True
    assert len(mcp_tool_output.read_tool_artifact(
        ref, caller_actor="key:nijika", allowed_policies={"nijika"},
        active_task_refs={"inbox:99"}, blob_dir=tmp_path, sealer=sealer, now=t_reuse + 60,
    )["chunk"]) > 0

    # 任务完结后即受原 7 天 TTL 约束，清理立即移除且读取立刻失效
    removed_done = mcp_tool_output.cleanup_expired_artifacts(
        tmp_path, force=True, sealer=sealer, active_task_refs=set(), now=t_reuse + 4000,
    )
    assert removed_done == 1
    with pytest.raises(FileNotFoundError):
        mcp_tool_output.read_tool_artifact(
            ref, caller_actor="key:nijika", allowed_policies={"nijika"},
            active_task_refs=set(), blob_dir=tmp_path, sealer=sealer, now=t_reuse + 4000,
        )

    # 即使任务永远挂在 active_task_refs 中，超 30 天仍受硬隐私上限强删
    res2 = mcp_tool_output.bound_mcp_tool_output(
        payload, owner_actor="key:nijika", policy_id="nijika", tool_name="hakoniwa_nijika_context",
        task_ref="inbox:100", blob_dir=tmp_path, sealer=sealer, now=t0,
    )
    t_day31 = t0 + (31 * 86_400)
    removed_cap = mcp_tool_output.cleanup_expired_artifacts(
        tmp_path, force=True, sealer=sealer, active_task_refs={"inbox:100"}, now=t_day31,
    )
    assert removed_cap >= 1
    with pytest.raises(FileNotFoundError):
        mcp_tool_output.read_tool_artifact(
            res2["_artifact_overflow"]["artifact_ref"], caller_actor="key:nijika", allowed_policies={"nijika"},
            active_task_refs={"inbox:100"}, blob_dir=tmp_path, sealer=sealer, now=t_day31,
        )


def test_tilde_blob_dir_expands_home_and_distinct_char_byte_units(tmp_path: Path, monkeypatch):
    """验证 `~/.hakoniwa/blobs` 展开到 HOME（非 `./~/`），并明确区分 chars 与 UTF-8 bytes。"""
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.chdir(tmp_path)
    sealer = _make_sealer()
    # 12,500 个汉字：chars≈12,520，但 UTF-8 字节约 37,500+（3 倍）
    payload = {"items": [{"note": "中" * 12_500}]}
    out = mcp_tool_output.bound_mcp_tool_output(
        payload, owner_actor="key:alice", policy_id="read", tool_name="hakoniwa_list",
        blob_dir="~/.hakoniwa/blobs", sealer=sealer,
    )
    meta = out["_artifact_overflow"]
    assert meta["persisted"] is True
    assert not (tmp_path / "~").exists()
    assert list((tmp_path / ".hakoniwa" / "blobs" / "mcp_tool_outputs" / "v2" / "read").rglob("*.seal"))
    assert meta["total_chars"] < 13_000
    assert meta["total_utf8_bytes"] > meta["total_chars"] * 2.5


def test_key_rotation_corruption_backup_restore_and_v1_tightening(tmp_path: Path):
    """验证密钥轮换、密文损坏、备份恢复不复活过期数据，以及遗留 v1 文件严格收紧隔离。"""
    sealer1 = _make_sealer()
    sealer2 = _make_sealer()
    t0 = 1_765_000_000.0
    res = mcp_tool_output.bound_mcp_tool_output(
        {"items": [{"secret": "S_" + ("a" * 14_000)}]},
        owner_actor="key:alice", policy_id="sealed_data", tool_name="hakoniwa_list",
        blob_dir=tmp_path, sealer=sealer1, now=t0,
    )
    ref = res["_artifact_overflow"]["artifact_ref"]

    # 1. 密钥轮换 -> 抛出明确 ArtifactCryptoError（非 500 崩溃）
    with pytest.raises(mcp_tool_output.ArtifactCryptoError) as crypto_err:
        mcp_tool_output.read_tool_artifact(
            ref, caller_actor="key:alice", allowed_policies={"sealed_data"}, blob_dir=tmp_path, sealer=sealer2, now=t0 + 60,
        )
    assert "密钥轮换" in str(crypto_err.value)

    # 2. 备份恢复边界：文件 mtime 被改成当前，但信封内认证 expires_at 已过 10 天 -> 绝不复活
    seal_path = next((tmp_path / "mcp_tool_outputs" / "v2" / "sealed_data").rglob("*.seal"))
    backup_bytes = seal_path.read_text(encoding="utf-8")
    t_day10 = t0 + (10 * 86_400)
    os.utime(seal_path, (t_day10, t_day10))
    with pytest.raises(mcp_tool_output.ArtifactExpiredError):
        mcp_tool_output.read_tool_artifact(
            ref, caller_actor="key:alice", allowed_policies={"sealed_data"}, blob_dir=tmp_path, sealer=sealer1, now=t_day10,
        )

    # 3. 密文损坏 -> ArtifactCryptoError
    seal_path.parent.mkdir(parents=True, exist_ok=True)
    seal_path.write_text(backup_bytes[:-6] + "AAAAAA", encoding="utf-8")
    with pytest.raises(mcp_tool_output.ArtifactCryptoError):
        mcp_tool_output.read_tool_artifact(
            ref, caller_actor="key:alice", allowed_policies={"sealed_data"}, blob_dir=tmp_path, sealer=sealer1, now=t0 + 60,
        )

    # 4. 遗留 v1 文件收紧权限：外部 read+sealed key 被拒，owner 可在 7 天内读、满 7 天强过期
    v1_file = tmp_path / "mcp_tool_outputs" / "sealed" / "0123456789abcdef01234567.seal"
    v1_file.parent.mkdir(parents=True, exist_ok=True)
    v1_file.write_text(sealer1.seal('{"legacy": "ok"}'), encoding="utf-8")
    os.utime(v1_file, (t0, t0))
    v1_ref = "sealed:0123456789abcdef01234567"
    with pytest.raises(PermissionError):
        mcp_tool_output.read_tool_artifact(
            v1_ref, caller_actor="key:alice", caller_is_owner=False,
            allowed_policies={"read", "sealed_data"}, blob_dir=tmp_path, sealer=sealer1, now=t0 + 60,
        )
    got_v1 = mcp_tool_output.read_tool_artifact(
        v1_ref, caller_actor="passkey:owner", caller_is_owner=True,
        allowed_policies={"read", "sealed_data", "nijika"}, blob_dir=tmp_path, sealer=sealer1, now=t0 + 60,
    )
    assert "legacy" in got_v1["chunk"]
    with pytest.raises(mcp_tool_output.ArtifactExpiredError):
        mcp_tool_output.read_tool_artifact(
            v1_ref, caller_actor="passkey:owner", caller_is_owner=True,
            allowed_policies={"read", "sealed_data", "nijika"}, blob_dir=tmp_path, sealer=sealer1, now=t0 + (8 * 86_400),
        )


@pytest.mark.asyncio(loop_scope="session")
async def test_cross_principal_and_cross_policy_isolation_end_to_end(pool, clean, settings, monkeypatch):
    """端到端 /mcp 对抗验证：同作用域跨主体拦截、nijika/sealed_data 策略隔离、巡检/不信任回合隔离与撤销清理。"""
    fake = FakeNenrin()
    real = nenrin.NenrinClient
    monkeypatch.setattr(server, "NenrinClient", lambda s: real(s, transport=httpx.MockTransport(fake.handler)))

    async with pool.acquire() as c:
        alice = await create_key(c, "alice-e2e", ["read", "write", "sealed"])
        bob = await create_key(c, "bob-e2e", ["read", "write", "sealed"])
        ro_sealed = await create_key(c, "ro-sealed-e2e", ["read", "sealed"])
        nijika_key = await create_key(c, "nijika-e2e", ["read", "write", "sealed", "nijika"])
        nijika_unsealed = await create_key(c, "nijika-plain-e2e", ["read", "write", "nijika"])

    with TestClient(server.build_app(settings)) as tc:
        # 1. alice 写封存集合列表并触发外置
        for i in range(18):
            st_add, _ = _call_mcp(tc, alice, "log_interaction", {
                "person": "喜多郁代",
                "summary": f"第{i}次排练_" + ("吉他谱面校对_" * 115) + (f" needle_{i}" if i == 9 else ""),
                "kind": "见面",
            })
            assert st_add == "ok"

        st_l, out_l = _call_mcp(tc, alice, "hakoniwa_list", {"collection": "interactions", "limit": 20})
        assert st_l == "ok"
        assert len(json.dumps(out_l, ensure_ascii=False)) <= mcp_tool_output.MAX_INLINE_CHARS
        sealed_ref = str((out_l.get("_artifact_overflow") or {}).get("artifact_ref") or "")
        assert sealed_ref.startswith("v2:sealed_data:")

        # 同作用域不同主体 bob -> 必须被 403 拦截
        st_bob, err_bob = _call_mcp(tc, bob, "hakoniwa_tool_artifact", {"ref": sealed_ref})
        assert st_bob == "error" and "403" in str(err_bob)

        # write+nijika 但缺少 sealed -> 同样不得越权读 sealed_data
        st_no_seal, err_no_seal = _call_mcp(tc, nijika_unsealed, "hakoniwa_tool_artifact", {"ref": sealed_ref})
        assert st_no_seal == "error" and "403" in str(err_no_seal)

        # alice 本人可完整检索
        st_ok, hit = _call_mcp(tc, alice, "hakoniwa_tool_artifact", {"ref": sealed_ref, "query": "needle_9"})
        assert st_ok == "ok" and hit["match_count"] >= 1
        assert any("needle_9" in m["snippet"] for m in hit["matches"])

        # 2. 产生 nijika 策略与 nijika_t3 / nijika_t3_patrol 策略归档：验证 ["read", "sealed"] 只读键不得越权读取
        real_sealer = Sealer(settings.seal_key.get_secret_value())
        nijika_ctx_ref = mcp_tool_output.bound_mcp_tool_output(
            {"items": [{"k": i, "v": "N_" + ("n" * 800)} for i in range(22)]},
            owner_actor="key:nijika-e2e", policy_id="nijika", tool_name="hakoniwa_nijika_context",
            blob_dir=settings.blob_dir, sealer=real_sealer,
        )["_artifact_overflow"]["artifact_ref"]
        t3_ref = mcp_tool_output.bound_mcp_tool_output(
            {"items": [{"k": i, "v": "T3_" + ("t" * 800)} for i in range(22)]},
            owner_actor="key:nijika-e2e", policy_id="nijika_t3", tool_name="hakoniwa_nijika_t3",
            blob_dir=settings.blob_dir, sealer=real_sealer,
        )["_artifact_overflow"]["artifact_ref"]
        patrol_ref = mcp_tool_output.bound_mcp_tool_output(
            {"items": [{"k": i, "v": "PT_" + ("p" * 800)} for i in range(22)]},
            owner_actor="key:nijika-e2e", policy_id="nijika_t3_patrol", tool_name="hakoniwa_nijika_t3",
            patrol_target=("wsl", "th_allowed"), blob_dir=settings.blob_dir, sealer=real_sealer,
        )["_artifact_overflow"]["artifact_ref"]

        # ro_sealed (["read", "sealed"]) 不得读 nijika / nijika_t3 / nijika_t3_patrol
        for forbidden_ref in (nijika_ctx_ref, t3_ref, patrol_ref):
            st_r, err_r = _call_mcp(tc, ro_sealed, "hakoniwa_tool_artifact", {"ref": forbidden_ref})
            assert st_r == "error" and "403" in str(err_r)

        # 不信任桥接回合：即使持 nijika_key，若当前回合为外部无权限 / patrol_target 不匹配，必须拦截 nijika_t3 与跨会话 patrol
        async def _fake_untrusted_turn(*a, **kw):
            return {"caller_scopes": frozenset(), "trusted_input": False, "patrol_overview": False, "patrol_target": ("wsl", "th_other")}
        monkeypatch.setattr(nijika_bridge, "active_turn_context", _fake_untrusted_turn)
        st_untrust, err_untrust = _call_mcp(tc, nijika_key, "hakoniwa_tool_artifact", {"ref": t3_ref})
        assert st_untrust == "error" and "403" in str(err_untrust)
        st_wrong_pt, err_wrong_pt = _call_mcp(tc, nijika_key, "hakoniwa_tool_artifact", {"ref": patrol_ref})
        assert st_wrong_pt == "error" and "403" in str(err_wrong_pt)

        # 精确匹配同巡检目标则放行
        async def _fake_match_patrol(*a, **kw):
            return {"caller_scopes": frozenset(), "trusted_input": False, "patrol_overview": False, "patrol_target": ("wsl", "th_allowed")}
        monkeypatch.setattr(nijika_bridge, "active_turn_context", _fake_match_patrol)
        st_ok_pt, got_pt = _call_mcp(tc, nijika_key, "hakoniwa_tool_artifact", {"ref": patrol_ref})
        assert st_ok_pt == "ok" and "PT_" in got_pt["chunk"]

        # Grok F2 回归：即使是两个都带有 owner 身份标记但 actor 不同的主体，v2 也绝不允许跨主体互读
        owner_a_ref = mcp_tool_output.bound_mcp_tool_output(
            {"items": [{"k": i, "v": "OWN_" + ("o" * 800)} for i in range(22)]},
            owner_actor="passkey:ownerA", owner_kind="owner", policy_id="nijika_t3", tool_name="hakoniwa_nijika_t3",
            blob_dir=settings.blob_dir, sealer=real_sealer,
        )["_artifact_overflow"]["artifact_ref"]
        with pytest.raises(PermissionError):
            mcp_tool_output.read_tool_artifact(
                owner_a_ref, caller_actor="viewer:ownerB", caller_is_owner=True,
                allowed_policies={"read", "sealed_data", "mail", "nijika", "nijika_t3"},
                blob_dir=settings.blob_dir, sealer=real_sealer,
            )

        # Grok F1 端到端回归：权限收窄实时拦截 + 通过真实 HTTP api_keys_revoke 吊销密钥联动清理磁盘归档
        async with pool.acquire() as c:
            await c.execute("UPDATE api_keys SET scopes=$1 WHERE name='alice-e2e'", ["read"])
            alice_id = await c.fetchval("SELECT id FROM api_keys WHERE name='alice-e2e'")
        st_narrow, err_narrow = _call_mcp(tc, alice, "hakoniwa_tool_artifact", {"ref": sealed_ref})
        assert st_narrow == "error" and "403" in str(err_narrow)
        alice_hash = mcp_tool_output._owner_bucket("key:alice-e2e")
        assert list((Path(settings.blob_dir) / "mcp_tool_outputs" / "v2" / "sealed_data" / alice_hash).glob("*.seal"))
        settings_dev = settings.model_copy(update={"dev_owner": True})
        with TestClient(server.build_app(settings_dev), client=("127.0.0.1", 50000)) as tc_dev:
            rev_resp = tc_dev.post(f"/api/keys/{alice_id}/revoke")
            assert rev_resp.status_code == 200 and rev_resp.json()["ok"] is True
        assert not list((Path(settings.blob_dir) / "mcp_tool_outputs" / "v2" / "sealed_data" / alice_hash).glob("*.seal"))


@pytest.mark.asyncio(loop_scope="session")
async def test_lossless_rollback_toggle_restart_and_concurrent_read_cleanup(pool, clean, settings, monkeypatch):
    """验证开关无损回退、模拟重启后历史归档仍可读，以及并发读写与清理线程无竞争崩溃。"""
    fake = FakeNenrin()
    real = nenrin.NenrinClient
    monkeypatch.setattr(server, "NenrinClient", lambda s: real(s, transport=httpx.MockTransport(fake.handler)))

    async with pool.acquire() as c:
        aris = await create_key(c, "aris-rollback", ["read", "write", "sealed"])

    with TestClient(server.build_app(settings)) as tc_on:
        for i in range(18):
            st_add, _ = _call_mcp(tc_on, aris, "log_interaction", {
                "person": "后藤一里",
                "summary": f"第{i}条历史_" + ("练习记录_" * 140) + f" hist_{i}",
                "kind": "见面",
            })
            assert st_add == "ok"
        st_l, out_on = _call_mcp(tc_on, aris, "hakoniwa_list", {"collection": "interactions", "limit": 20})
        assert st_l == "ok"
        old_ref = str((out_on.get("_artifact_overflow") or {}).get("artifact_ref") or "")
        assert old_ref.startswith("v2:sealed_data:")

    # 模拟服务重启且关闭新外置开关：新大返回全量内联透传，但历史 old_ref 仍 100% 可复读
    settings_off = settings.model_copy(update={"mcp_tool_output_offload_enabled": False})
    with TestClient(server.build_app(settings_off)) as tc_off:
        st_inline, out_inline = _call_mcp(tc_off, aris, "hakoniwa_list", {"collection": "interactions", "limit": 20})
        assert st_inline == "ok"
        assert "_artifact_overflow" not in out_inline
        assert len(json.dumps(out_inline, ensure_ascii=False)) > mcp_tool_output.MAX_INLINE_CHARS

        st_hist, hist_got = _call_mcp(tc_off, aris, "hakoniwa_tool_artifact", {"ref": old_ref, "query": "hist_12"})
        assert st_hist == "ok" and hist_got["match_count"] >= 1

    # 并发读写 + 清理竞争压测
    conc_sealer = _make_sealer()
    c_dir = Path(settings.blob_dir) / "_conc_test"
    c_ref = mcp_tool_output.bound_mcp_tool_output(
        {"items": [{"n": i, "txt": "CONC_" + ("k" * 700)} for i in range(25)]},
        owner_actor="key:conc", policy_id="read", tool_name="hakoniwa_list", blob_dir=c_dir, sealer=conc_sealer,
    )["_artifact_overflow"]["artifact_ref"]
    errs: list[Exception] = []

    def _reader():
        try:
            for _ in range(15):
                r = mcp_tool_output.read_tool_artifact(
                    c_ref, caller_actor="key:conc", allowed_policies={"read"}, blob_dir=c_dir, sealer=conc_sealer,
                )
                assert "CONC_" in r["chunk"]
        except Exception as exc:  # noqa: BLE001
            errs.append(exc)

    def _cleaner():
        try:
            for _ in range(15):
                mcp_tool_output.cleanup_expired_artifacts(c_dir, force=True, sealer=conc_sealer)
        except Exception as exc:  # noqa: BLE001
            errs.append(exc)

    threads = [threading.Thread(target=_reader) for _ in range(6)] + [threading.Thread(target=_cleaner) for _ in range(2)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert not errs


@pytest.mark.asyncio(loop_scope="session")
async def test_field_level_sealed_collection_narrowing_blocks_historical_read(pool, clean, settings, monkeypatch):
    """验证非封存集合含字段级封存字段时（life_events.detail），权限由 write+sealed 收窄为 read 后禁止复读历史归档；纯公开集合（goals）仍可读。"""
    fake = FakeNenrin()
    real = nenrin.NenrinClient
    monkeypatch.setattr(server, "NenrinClient", lambda s: real(s, transport=httpx.MockTransport(fake.handler)))

    async with pool.acquire() as c:
        field_key = await create_key(c, "field-narrow-e2e", ["read", "write", "sealed"])

    with TestClient(server.build_app(settings)) as tc:
        for i in range(18):
            st_ev, _ = _call_mcp(tc, field_key, "hakoniwa_add", {
                "collection": "life_events",
                "data": {
                    "on_date": "2026-12-01",
                    "title": f"排练记录 #{i}",
                    "detail": f"私密细节_{i}_" + ("仅封存可读字段正文_" * 80) + (f" EV_NEEDLE_{i}" if i == 8 else ""),
                },
            })
            assert st_ev == "ok"
            st_g, _ = _call_mcp(tc, field_key, "hakoniwa_add", {
                "collection": "goals",
                "data": {
                    "title": f"公开目标 #{i}",
                    "why": f"目标原因_{i}_" + ("公开进度描述_" * 110) + (f" GOAL_NEEDLE_{i}" if i == 8 else ""),
                },
            })
            assert st_g == "ok"

        st_le, out_le = _call_mcp(tc, field_key, "hakoniwa_list", {"collection": "life_events", "limit": 20})
        assert st_le == "ok"
        le_ref = str((out_le.get("_artifact_overflow") or {}).get("artifact_ref") or "")
        assert le_ref.startswith("v2:sealed_data:")

        st_gl, out_gl = _call_mcp(tc, field_key, "hakoniwa_list", {"collection": "goals", "limit": 20})
        assert st_gl == "ok"
        gl_ref = str((out_gl.get("_artifact_overflow") or {}).get("artifact_ref") or "")
        assert gl_ref.startswith("v2:read:")

        # 收窄前均正常读回
        st_r1, hit_le = _call_mcp(tc, field_key, "hakoniwa_tool_artifact", {"ref": le_ref, "query": "EV_NEEDLE_8"})
        assert st_r1 == "ok" and hit_le["match_count"] >= 1
        st_r2, hit_gl = _call_mcp(tc, field_key, "hakoniwa_tool_artifact", {"ref": gl_ref, "query": "GOAL_NEEDLE_8"})
        assert st_r2 == "ok" and hit_gl["match_count"] >= 1

        # 收窄为仅 read 后：含字段级封存的 life_events 历史归档被 403 拦截，纯公开 goals 历史归档仍正常可读
        async with pool.acquire() as c:
            await c.execute("UPDATE api_keys SET scopes=$1 WHERE name='field-narrow-e2e'", ["read"])

        st_blocked, err_blocked = _call_mcp(tc, field_key, "hakoniwa_tool_artifact", {"ref": le_ref})
        assert st_blocked == "error" and "403" in str(err_blocked)

        st_allowed, hit_gl_after = _call_mcp(tc, field_key, "hakoniwa_tool_artifact", {"ref": gl_ref, "query": "GOAL_NEEDLE_8"})
        assert st_allowed == "ok" and hit_gl_after["match_count"] >= 1


def _spill(blob_dir: Path, sealer, payload: dict, **kwargs) -> str:
    out = mcp_tool_output.bound_mcp_tool_output(payload, blob_dir=blob_dir, sealer=sealer, **kwargs)
    ref = str((out.get("_artifact_overflow") or {}).get("artifact_ref") or "")
    assert ref.startswith("v2:")
    return ref


def _pad(secret: str, n: int = 13_000) -> dict:
    return {"items": [{"secret": secret, "pad": "x" * n}]}


def _read_kwargs(blob_dir: Path, sealer, **over) -> dict:
    base = {
        "caller_actor": "key:alice",
        "caller_is_owner": False,
        "allowed_policies": {"read"},
        "blob_dir": blob_dir,
        "sealer": sealer,
    }
    base.update(over)
    return base


def _item_chars(item: dict) -> int:
    if not item.get("ok"):
        return 0
    if "chunk" in item:
        return len(item["chunk"])
    return sum(len(m.get("snippet") or "") for m in item.get("matches") or [])


def test_batch_read_matches_single_and_merges_refs(tmp_path: Path):
    """只传 ref 的单条回读保持原结构；refs 混用字符串和字典，并只去掉与单独 ref 重复的那条。"""
    sealer = _make_sealer()
    alice = _spill(tmp_path, sealer, _pad("ALICE_NEEDLE"), owner_actor="key:alice", policy_id="read", tool_name="hakoniwa_list")
    other = _spill(tmp_path, sealer, _pad("OTHER_NEEDLE"), owner_actor="key:alice", policy_id="read", tool_name="hakoniwa_list")
    kw = _read_kwargs(tmp_path, sealer)

    solo = mcp_tool_output.read_tool_artifact(alice, offset=15, limit=400, **kw)
    wrapped = mcp_tool_output.read_tool_artifacts_batch([{"ref": alice, "offset": 15, "limit": 400}], **kw)
    assert wrapped["batch"] is True and wrapped["ok_count"] == 1
    body = {k: v for k, v in wrapped["items"][0].items() if k != "ok"}
    assert wrapped["items"][0]["ok"] is True and body == solo

    with pytest.raises(PermissionError):
        mcp_tool_output.read_tool_artifact(alice, caller_actor="key:bob", allowed_policies={"read"}, blob_dir=tmp_path, sealer=sealer)

    assert mcp_tool_output.merge_artifact_refs(alice, None) is None
    assert mcp_tool_output.merge_artifact_refs(alice, []) is None
    with pytest.raises(ValueError, match="refs 必须是列表"):
        mcp_tool_output.merge_artifact_refs(alice, "not-a-list")
    merged = mcp_tool_output.merge_artifact_refs(
        alice,
        [alice, {"ref": other, "limit": 300}, {"ref": other, "offset": 40, "limit": 300}],
        offset=5,
        limit=250,
        query="",
    )
    assert merged == [
        {"ref": alice, "offset": 5, "limit": 250, "query": ""},
        {"ref": other, "limit": 300},
        {"ref": other, "offset": 40, "limit": 300},
    ]
    mixed = mcp_tool_output.read_tool_artifacts_batch(
        [alice, {"ref": other, "offset": 40, "limit": 300, "query": "OTHER_NEEDLE"}],
        **kw,
    )
    assert mixed["count"] == 2 and mixed["ok_count"] == 2
    assert mixed["items"][0]["chunk"]
    assert mixed["items"][1]["match_count"] >= 1
    assert any("OTHER_NEEDLE" in m["snippet"] for m in mixed["items"][1]["matches"])
    assert mixed["budget_used"] == _item_chars(mixed["items"][0]) + _item_chars(mixed["items"][1])
    assert mixed["budget_used"] <= mcp_tool_output.MAX_BATCH_TOTAL_CHARS

    from hakoniwa import mcp_tools
    params = mcp_tools.mcp._tool_manager._tools["hakoniwa_tool_artifact"].parameters
    assert "ref" in params["properties"] and "refs" in params["properties"]
    assert "ref" not in set(params.get("required") or [])
    assert "最多 8 条" in mcp_tools.INSTRUCTIONS


def test_batch_partial_failure_does_not_widen_access(tmp_path: Path):
    """一条成功不能给后面的跨主体、跨策略、过期、撤回、坏格式或坏密文放行，失败项也不带出正文或密文。"""
    sealer = _make_sealer()
    t0 = 1_765_000_000.0
    kw = _read_kwargs(tmp_path, sealer, now=t0 + 60)
    alice = _spill(tmp_path, sealer, _pad("ALICE_NEEDLE"), owner_actor="key:alice", policy_id="read", tool_name="hakoniwa_list", now=t0)
    bob = _spill(tmp_path, sealer, _pad("BOB_SECRET_NEEDLE"), owner_actor="key:bob", policy_id="read", tool_name="hakoniwa_list", now=t0)
    mail = _spill(tmp_path, sealer, _pad("MAIL_SECRET_NEEDLE"), owner_actor="key:alice", policy_id="mail", tool_name="mail_search", now=t0)
    sealed = _spill(tmp_path, sealer, _pad("SEALED_SECRET_NEEDLE"), owner_actor="key:alice", policy_id="sealed_data", tool_name="hakoniwa_list", now=t0)
    expired = _spill(tmp_path, sealer, _pad("EXPIRED_NEEDLE"), owner_actor="key:alice", policy_id="read", tool_name="hakoniwa_list", now=t0)
    purged = _spill(tmp_path, sealer, _pad("PURGED_NEEDLE"), owner_actor="key:purge-me", policy_id="read", tool_name="hakoniwa_list", now=t0)
    crypto = _spill(tmp_path, sealer, _pad("CRYPTO_NEEDLE"), owner_actor="key:alice", policy_id="read", tool_name="hakoniwa_list", now=t0)
    active_ok = _spill(
        tmp_path, sealer, _pad("ACTIVE_NEEDLE"), owner_actor="key:alice", policy_id="read",
        tool_name="hakoniwa_list", task_ref="inbox:7", now=t0,
    )
    active_hard = _spill(
        tmp_path, sealer, _pad("HARDCAP_NEEDLE"), owner_actor="key:alice", policy_id="read",
        tool_name="hakoniwa_list", task_ref="inbox:8", now=t0,
    )
    patrol = _spill(
        tmp_path, sealer, _pad("PATROL_NEEDLE"), owner_actor="key:alice", policy_id="nijika_t3_patrol",
        tool_name="hakoniwa_nijika_t3", patrol_target=("wsl", "th_ok"), now=t0,
    )
    assert mcp_tool_output.purge_artifacts(tmp_path, sealer=sealer, owner_actor="key:purge-me") >= 1
    crypto_path = next((tmp_path / "mcp_tool_outputs" / "v2" / "read").rglob(f"{crypto.rsplit(':', 1)[1]}.seal"))
    cipher = crypto_path.read_text(encoding="utf-8")
    assert cipher.startswith("enc:v1:")
    cipher_mark = cipher[16:48]
    crypto_path.write_text(cipher[:-6] + "AAAAAA", encoding="utf-8")

    v1_path = tmp_path / "mcp_tool_outputs" / "sealed" / "0123456789abcdef01234567.seal"
    v1_path.parent.mkdir(parents=True, exist_ok=True)
    v1_path.write_text(sealer.seal('{"legacy":"V1_NEEDLE"}'), encoding="utf-8")
    os.utime(v1_path, (t0, t0))
    v1_ref = "sealed:0123456789abcdef01234567"

    hidden = ("BOB_SECRET_NEEDLE", "MAIL_SECRET_NEEDLE", "SEALED_SECRET_NEEDLE", "EXPIRED_NEEDLE", "PURGED_NEEDLE", "CRYPTO_NEEDLE", "V1_NEEDLE", "PATROL_NEEDLE", cipher_mark, "enc:v1:")
    batch = mcp_tool_output.read_tool_artifacts_batch(
        [
            "not-a-ref",
            alice,
            {"ref": bob, "allowed_policies": ["sealed_data"], "caller_actor": "key:bob"},
            mail,
            sealed,
            {"ref": alice, "limit": "SECRET_IN_LIMIT"},
            {"ref": {"nested": "SECRET_NESTED"}},
            123,
        ],
        **kw,
    )
    assert batch["items"][0]["error_code"] == "invalid_ref"
    assert batch["items"][1]["ok"] is True and "ALICE_NEEDLE" in batch["items"][1]["chunk"]
    assert [item["error_code"] for item in batch["items"][2:5]] == ["forbidden", "forbidden", "forbidden"]
    assert batch["items"][5]["error"] == "limit 须为整数"
    assert batch["items"][6]["error"] == "ref 须为字符串" and batch["items"][6]["artifact_ref"] == ""
    for item in batch["items"]:
        if item.get("ok"):
            continue
        blob = json.dumps(item, ensure_ascii=False)
        for needle in (*hidden, "SECRET_IN_LIMIT", "SECRET_NESTED"):
            assert needle not in blob

    day8 = t0 + 8 * 86_400
    life = mcp_tool_output.read_tool_artifacts_batch(
        [expired, active_ok, purged, crypto, v1_ref],
        **_read_kwargs(tmp_path, sealer, allowed_policies={"read", "sealed_data"}, now=day8, active_task_refs={"inbox:7"}),
    )
    assert [item["error_code"] if not item.get("ok") else "ok" for item in life["items"]] == [
        "expired", "ok", "not_found", "crypto_error", "forbidden",
    ]
    assert "ACTIVE_NEEDLE" in life["items"][1]["chunk"]
    for item in life["items"]:
        if item.get("ok"):
            continue
        blob = json.dumps(item, ensure_ascii=False)
        for needle in hidden:
            assert needle not in blob

    hard = mcp_tool_output.read_tool_artifacts_batch(
        [active_hard],
        **_read_kwargs(tmp_path, sealer, now=t0 + 31 * 86_400, active_task_refs={"inbox:8"}),
    )
    assert hard["items"][0]["error_code"] == "expired"
    assert "HARDCAP_NEEDLE" not in json.dumps(hard["items"][0], ensure_ascii=False)

    patrol_bad = mcp_tool_output.read_tool_artifacts_batch(
        [alice, patrol],
        **_read_kwargs(
            tmp_path, sealer, now=t0 + 60,
            allowed_policies={"read", "nijika_t3_patrol"},
            patrol_target=("wsl", "th_other"),
        ),
    )
    assert patrol_bad["items"][0]["ok"] is True
    assert patrol_bad["items"][1]["error_code"] == "forbidden"
    assert "PATROL_NEEDLE" not in json.dumps(patrol_bad["items"][1], ensure_ascii=False)
    patrol_ok = mcp_tool_output.read_tool_artifacts_batch(
        [patrol],
        **_read_kwargs(
            tmp_path, sealer, now=t0 + 60,
            allowed_policies={"read", "nijika_t3_patrol"},
            patrol_target=("wsl", "th_ok"),
        ),
    )
    assert patrol_ok["items"][0]["ok"] is True and "PATROL_NEEDLE" in patrol_ok["items"][0]["chunk"]

    owner = mcp_tool_output.read_tool_artifacts_batch(
        [v1_ref],
        **_read_kwargs(tmp_path, sealer, caller_actor="passkey:owner", caller_is_owner=True, now=t0 + 60),
    )
    assert owner["items"][0]["ok"] is True and "V1_NEEDLE" in owner["items"][0]["chunk"]


def test_batch_cap_and_char_budget(tmp_path: Path):
    """超过 8 条直接拒绝；成功条目按剩余预算切，预算用尽后仍鉴权，但不再返回正文。"""
    sealer = _make_sealer()
    kw = _read_kwargs(tmp_path, sealer)
    big = _spill(
        tmp_path, sealer,
        {"items": [{"note": "BUDGET_NEEDLE" + ("B" * 30_000)}]},
        owner_actor="key:alice", policy_id="read", tool_name="hakoniwa_list",
    )
    bob = _spill(tmp_path, sealer, _pad("BOB_SECRET_NEEDLE"), owner_actor="key:bob", policy_id="read", tool_name="hakoniwa_list")
    with pytest.raises(ValueError, match="8"):
        mcp_tool_output.read_tool_artifacts_batch(["not-a-ref"] * 9, **kw)
    with pytest.raises(ValueError, match="须提供 ref 或 refs"):
        mcp_tool_output.read_tool_artifacts_batch([], **kw)

    out = mcp_tool_output.read_tool_artifacts_batch(
        [
            {"ref": big, "limit": 20_000},
            {"ref": big, "limit": 20_000},
            bob,
            {"ref": big, "limit": 20_000},
            "not-a-ref",
        ],
        **kw,
    )
    assert out["items"][0]["ok"] is True and len(out["items"][0]["chunk"]) == 20_000
    assert out["items"][1]["ok"] is True and len(out["items"][1]["chunk"]) == 4_000
    assert out["items"][2]["error_code"] == "forbidden"
    assert out["items"][3]["error_code"] == "budget_exhausted" and out["items"][3]["budget_exhausted"] is True
    assert "chunk" not in out["items"][3]
    assert out["items"][4]["error_code"] == "invalid_ref"
    used = _item_chars(out["items"][0]) + _item_chars(out["items"][1])
    assert used == out["budget_used"] == mcp_tool_output.MAX_BATCH_TOTAL_CHARS
    for item in out["items"][2:]:
        blob = json.dumps(item, ensure_ascii=False)
        assert "BUDGET_NEEDLE" not in blob and "BOB_SECRET_NEEDLE" not in blob and "enc:" not in blob


@pytest.mark.asyncio(loop_scope="session")
async def test_tool_artifact_batch_refs_on_the_wire(pool, clean, settings, monkeypatch):
    """工具层：只传 ref 仍是旧结构；refs 返回批量结果；空参与超过 8 条在工具边界报错。"""
    fake = FakeNenrin()
    real = nenrin.NenrinClient
    monkeypatch.setattr(server, "NenrinClient", lambda s: real(s, transport=httpx.MockTransport(fake.handler)))
    async with pool.acquire() as conn:
        alice = await create_key(conn, "w8-batch-alice", ["read"])
        await create_key(conn, "w8-batch-bob", ["read"])
    sealer = Sealer(settings.seal_key.get_secret_value())
    blob = Path(settings.blob_dir)
    alice_ref = _spill(blob, sealer, _pad("WIRE_ALICE"), owner_actor="key:w8-batch-alice", policy_id="read", tool_name="hakoniwa_list")
    bob_ref = _spill(blob, sealer, _pad("WIRE_BOB"), owner_actor="key:w8-batch-bob", policy_id="read", tool_name="hakoniwa_list")

    with TestClient(server.build_app(settings)) as tc:
        st_one, one = _call_mcp(tc, alice, "hakoniwa_tool_artifact", {"ref": alice_ref, "limit": 350})
        assert st_one == "ok" and "chunk" in one and "items" not in one and len(one["chunk"]) == 350

        st_bob, err_bob = _call_mcp(tc, alice, "hakoniwa_tool_artifact", {"ref": bob_ref})
        assert st_bob == "error" and "403" in str(err_bob)

        st_mix, mixed = _call_mcp(tc, alice, "hakoniwa_tool_artifact", {
            "refs": [alice_ref, {"ref": bob_ref, "query": "WIRE_BOB"}],
        })
        assert st_mix == "ok" and mixed["batch"] is True and mixed["count"] == 2
        assert mixed["items"][0]["ok"] is True and "WIRE_ALICE" in mixed["items"][0]["chunk"]
        assert mixed["items"][1]["ok"] is False and mixed["items"][1]["error_code"] == "forbidden"
        assert "WIRE_BOB" not in json.dumps(mixed["items"][1], ensure_ascii=False)

        st_merge, merged = _call_mcp(tc, alice, "hakoniwa_tool_artifact", {
            "ref": alice_ref,
            "limit": 350,
            "refs": [{"ref": alice_ref, "limit": 9000}, bob_ref],
        })
        assert st_merge == "ok" and merged["count"] == 2
        assert merged["items"][0]["ok"] is True and len(merged["items"][0]["chunk"]) == 350
        assert merged["items"][1]["error_code"] == "forbidden"

        st_empty, err_empty = _call_mcp(tc, alice, "hakoniwa_tool_artifact", {})
        assert st_empty == "error" and "ref" in str(err_empty)
        st_over, err_over = _call_mcp(tc, alice, "hakoniwa_tool_artifact", {"refs": ["not-a-ref"] * 9})
        assert st_over == "error" and "8" in str(err_over)


def test_batch_overflow_and_huge_ref_do_not_break_or_echo(tmp_path: Path):
    """审查加固回归：单条 offset/limit 传 inf 不拖垮整批；超长非法句柄不原样回显放大响应。"""
    sealer = _make_sealer()
    kw = _read_kwargs(tmp_path, sealer)
    alice = _spill(tmp_path, sealer, _pad("SAFE_ALICE"), owner_actor="key:alice", policy_id="read", tool_name="hakoniwa_list")
    huge_bad_ref = "v2:read:" + ("z" * 50_000)

    out = mcp_tool_output.read_tool_artifacts_batch(
        [
            {"ref": alice, "offset": float("inf")},
            {"ref": alice, "limit": float("inf")},
            huge_bad_ref,
            alice,
        ],
        **kw,
    )
    assert out["count"] == 4 and out["ok_count"] == 1
    assert out["items"][0]["error_code"] == "invalid_ref" and "offset" in out["items"][0]["error"]
    assert out["items"][1]["error_code"] == "invalid_ref" and "limit" in out["items"][1]["error"]
    assert out["items"][2]["error_code"] == "invalid_ref"
    assert out["items"][2]["artifact_ref"] == "<ref_too_long>"
    assert len(json.dumps(out["items"][2], ensure_ascii=False)) < 300
    assert out["items"][3]["ok"] is True and "SAFE_ALICE" in out["items"][3]["chunk"]
