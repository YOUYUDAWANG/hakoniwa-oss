"""Step 6.1：Core Profile 可编辑摘要视图（真源分层不变 + 乐观锁安全编辑 + 双时态元数据）回归测试。

覆盖清单：
1. 分层汇总与真源边界：butler_notes 按五类（preferences/habits/style/rules/other）聚合，
   nijika_inner active feel/view 以 subjective_readonly 只读展示（不混入 inactive 与 diary）；
2. 双时态元数据：effective_at 与 observed_at 显式透出，自定义 effective_at 跨更新保留与覆盖；
3. 乐观锁安全编辑：强制 by_user=true、原子递增 revision 并刷新 write_token、冲突必抛 409 且绝不静默覆盖，
   并验证写入后的条目受 Wave 2 note_sync by_user 写保护；
4. 删除与删除冲突：错误 expected_revision 必返 409，正确 expected_revision 原子删除并清理附属元数据，
   不存在时无 expected_revision 返回 404；
5. shareable_to_nenrin 严守 Wave 2 note_sync 隐私白名单（仅 pref:/habit:/style:）；
6. HTTP 路由权限守门：匿名 401、非 owner 全作用域 API key 403、owner 正常读写删；
7. CLI (`hakoniwa profile show [--json]`) 文本与 JSON 输出。
"""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
from types import SimpleNamespace

import httpx
import pytest

from hakoniwa import cli, core_profile as cp, nijika_inner, note_sync, server
from hakoniwa.auth import create_key
from hakoniwa.seal import Sealer


@pytest.mark.asyncio(loop_scope="session")
async def test_core_profile_layered_aggregation_bitemporal_and_privacy_whitelist(pool, clean, settings):
    """验证分层聚合、双时态字段、主观态只读隔离与 Wave 2 隐私共享白名单。"""
    sealer = Sealer(settings.seal_key.get_secret_value())

    assert cp.SHARE_PROJECT == note_sync.SHARE_PROJECT == "用户画像与偏好"
    assert cp.SHARE_PREFIXES == note_sync.SHARE_PREFIXES == ("pref:", "habit:", "style:")

    async with pool.acquire() as conn:
        # 1) 管家写入一条未指定 effective_at 的历史偏好（by_user=false）与一条私密人物备忘（不可共享）
        await conn.execute(
            """INSERT INTO butler_notes(key, body, by_user, revision, write_token)
               VALUES
               ('pref:morning_len', $1, false, 1, gen_random_uuid()),
               ('person:alice', $2, false, 1, gen_random_uuid()),
               ('rule:no_guess', $3, true, 2, gen_random_uuid()),
               ('lesson:verify_first', $4, false, 1, gen_random_uuid())""",
            sealer.seal("早报保持三段以内"),
            sealer.seal("好友，喜欢手冲咖啡"),
            sealer.seal("不确定的数据直接写未知"),
            sealer.seal("上线前先跑全量门禁"),
        )
        # 2) 通过 Core Profile 写入带显式 effective_at 与 project 的习惯与风格条目
        res_habit = await cp.upsert_core_profile_item(
            conn,
            sealer,
            key="habit:sleep_time",
            value="工作日尽量一点前睡觉",
            project="健康作息",
            effective_at="2026-10-01",
        )
        assert res_habit["ok"] is True and res_habit["created"] is True
        assert res_habit["item"]["by_user"] is True
        assert res_habit["item"]["revision"] == 1
        assert res_habit["item"]["effective_at"] == "2026-10-01"
        assert res_habit["item"]["project"] == "健康作息"
        assert res_habit["item"]["shareable_to_nenrin"] is True

        res_style = await cp.upsert_core_profile_item(
            conn,
            sealer,
            key="style:answer_order",
            value="先给结论再展开细节",
            effective_at=datetime(2026, 11, 15, 9, 30, tzinfo=timezone.utc),
        )
        assert res_style["item"]["effective_at"] == "2026-11-15T09:30:00+00:00"

        # 3) 虹夏主观态层：active feel + active view + 一条被取代的旧 feel + 一条 diary（diary 不混入）
        await nijika_inner.write(conn, sealer, "feel", "早上刚下雨有点困")
        await nijika_inner.write(conn, sealer, "feel", "午后放晴精神好了")
        await nijika_inner.write(conn, sealer, "view", "极繁海报只在活动页好用，日常还是留白舒服", about="极繁排版")
        await nijika_inner.write(conn, sealer, "diary", "今天陪他调试了一下午")

        profile = await cp.build_core_profile(conn, sealer, include_subjective=True)
        profile_no_subj = await cp.build_core_profile(conn, sealer, include_subjective=False)

    assert profile["ok"] is True
    assert profile["total_items"] == 6
    assert profile["user_authored"] == 3  # rule:no_guess, habit:sleep_time, style:answer_order
    assert profile["shareable_count"] == 3  # pref:, habit:, style:
    assert profile["stats"]["total_items"] == 6
    assert profile["stats"]["user_authored"] == 3
    assert profile["stats"]["shareable_count"] == 3
    assert profile["generated_at"]

    cats = profile["categories"]
    assert [it["key"] for it in cats["preferences"]] == ["pref:morning_len"]
    assert [it["key"] for it in cats["habits"]] == ["habit:sleep_time"]
    assert [it["key"] for it in cats["style"]] == ["style:answer_order"]
    assert {it["key"] for it in cats["rules"]} == {"rule:no_guess", "lesson:verify_first"}
    assert [it["key"] for it in cats["other"]] == ["person:alice"]

    by_key = {it["key"]: it for it in profile["items"]}
    # 双时态校验：历史未指定 effective_at 时默认等于 observed_at；指定过则保持独立有效时间
    assert by_key["pref:morning_len"]["effective_at"] == by_key["pref:morning_len"]["observed_at"]
    assert by_key["habit:sleep_time"]["effective_at"] == "2026-10-01"
    assert by_key["habit:sleep_time"]["observed_at"] != "2026-10-01"

    # 严格隐私白名单校验
    for k in ("pref:morning_len", "habit:sleep_time", "style:answer_order"):
        assert by_key[k]["shareable_to_nenrin"] is True
        assert by_key[k]["share_project"] == "用户画像与偏好"
    for k in ("person:alice", "rule:no_guess", "lesson:verify_first"):
        assert by_key[k]["shareable_to_nenrin"] is False
        assert by_key[k]["share_project"] is None

    # 主观态只读隔离校验
    subj = profile["subjective_layer"]
    assert subj["source_layer"] == "subjective_readonly"
    assert subj["source_table"] == "nijika_inner"
    assert subj["editable"] is False
    assert subj["included"] is True
    assert len(subj["feel"]) == 1
    assert subj["feel"][0]["text"] == "午后放晴精神好了"
    assert subj["feel"][0]["source_layer"] == "subjective_readonly"
    assert subj["feel"][0]["editable"] is False
    assert len(subj["views"]) == 1
    assert subj["views"][0]["about"] == "极繁排版"
    assert subj["views"][0]["source_layer"] == "subjective_readonly"
    assert subj["total"] == 2

    # include_subjective=False 时不混入主观态
    assert profile_no_subj["subjective_layer"]["included"] is False
    assert profile_no_subj["subjective_layer"]["feel"] == []
    assert profile_no_subj["subjective_layer"]["views"] == []
    assert profile_no_subj["subjective_layer"]["total"] == 0


@pytest.mark.asyncio(loop_scope="session")
async def test_core_profile_optimistic_lock_by_user_guard_and_delete(pool, clean, settings):
    """验证乐观锁递增 revision + 刷新 write_token、409 冲突保护、Wave 2 by_user 写保护与删除清理。"""
    sealer = Sealer(settings.seal_key.get_secret_value())

    async with pool.acquire() as conn:
        # 1) 初始条目由管家写入（by_user=false, revision=1）
        await conn.execute(
            "INSERT INTO butler_notes(key, body, by_user, revision, write_token) VALUES ($1, $2, false, 1, gen_random_uuid())",
            "pref:tone",
            sealer.seal("管家猜测的语气"),
        )
        old_row = await conn.fetchrow("SELECT revision, write_token FROM butler_notes WHERE key='pref:tone'")
        old_token = str(old_row["write_token"])

        # 2) 用错误版本号更新 -> 必抛 ProfileRevisionConflictError，库中原值不变
        with pytest.raises(cp.ProfileRevisionConflictError) as exc_info:
            await cp.upsert_core_profile_item(
                conn,
                sealer,
                key="pref:tone",
                value="不应覆盖的正文",
                expected_revision=99,
            )
        assert exc_info.value.expected_revision == 99
        assert exc_info.value.actual_revision == 1
        still = await conn.fetchrow("SELECT body, by_user, revision, write_token FROM butler_notes WHERE key='pref:tone'")
        assert sealer.open(still["body"]) == "管家猜测的语气"
        assert still["by_user"] is False and int(still["revision"]) == 1 and str(still["write_token"]) == old_token

        # 3) 用正确 expected_revision=1 更新 -> by_user=true, revision=2, write_token 换新
        upd = await cp.upsert_core_profile_item(
            conn,
            sealer,
            key="pref:tone",
            value="直率简洁、有热乎气",
            expected_revision=1,
            effective_at="2026-12-01",
        )
        assert upd["created"] is False
        assert upd["item"]["by_user"] is True
        assert upd["item"]["revision"] == 2
        assert upd["item"]["write_token"] != old_token
        assert upd["item"]["effective_at"] == "2026-12-01"
        tok_v2 = upd["item"]["write_token"]

        # 4) 二次更新仅改 value 不传 effective_at -> 保留原 effective_at，revision -> 3，write_token 再换新
        upd2 = await cp.upsert_core_profile_item(
            conn,
            sealer,
            key="pref:tone",
            value="直率简洁、少客套",
            expected_revision=2,
        )
        assert upd2["item"]["revision"] == 3
        assert upd2["item"]["write_token"] != tok_v2
        assert upd2["item"]["effective_at"] == "2026-12-01"

        # 5) 对不存在的 key 传 expected_revision > 0 必报冲突
        with pytest.raises(cp.ProfileRevisionConflictError) as miss_exc:
            await cp.upsert_core_profile_item(
                conn,
                sealer,
                key="pref:nonexistent",
                value="测试",
                expected_revision=1,
            )
        assert miss_exc.value.actual_revision is None

    # 6) 验证 Wave 2 不变量：经过 Core Profile 编辑（by_user=True）的笔记，管家 note_sync.write_note 不可覆盖或删除
    st = SimpleNamespace(pool=pool, sealer=sealer, brain=None)
    blocked_overwrite = await note_sync.write_note(st, "pref:tone", "管家企图覆写", share=False)
    assert blocked_overwrite["ok"] is False and "用户亲自写或改过" in blocked_overwrite["error"]
    blocked_delete = await note_sync.write_note(st, "pref:tone", "", share=False)
    assert blocked_delete["ok"] is False and "用户亲自写或改过" in blocked_delete["error"]

    async with pool.acquire() as conn:
        # 7) 删除冲突（传错 expected_revision=2，当前为 3）-> 必抛冲突且不删除
        with pytest.raises(cp.ProfileRevisionConflictError) as del_conflict:
            await cp.delete_core_profile_item(conn, key="pref:tone", expected_revision=2)
        assert del_conflict.value.expected_revision == 2
        assert del_conflict.value.actual_revision == 3
        assert await conn.fetchval("SELECT count(*) FROM butler_notes WHERE key='pref:tone'") == 1

        # 8) 正确 expected_revision=3 删除 -> 成功且清理附属元数据
        del_ok = await cp.delete_core_profile_item(conn, key="pref:tone", expected_revision=3)
        assert del_ok == {"ok": True, "deleted": True, "key": "pref:tone", "previous_revision": 3}
        assert await conn.fetchval("SELECT count(*) FROM butler_notes WHERE key='pref:tone'") == 0
        assert await conn.fetchval("SELECT count(*) FROM settings WHERE key='core_profile.meta:pref:tone'") == 0

        # 9) 再次删除不存在条目：无 expected_revision 返回 deleted=False；带 expected_revision 抛冲突
        del_none = await cp.delete_core_profile_item(conn, key="pref:tone")
        assert del_none["deleted"] is False
        with pytest.raises(cp.ProfileRevisionConflictError):
            await cp.delete_core_profile_item(conn, key="pref:tone", expected_revision=3)

        # 10) 合法性校验拦截非法 key / 空 value / 被禁前缀 / 非法 effective_at
        for bad_key in ("", "ab", "Pref:Upper", "pref:has space", "watch:ops_item", "ops:check", "nenrin:123"):
            with pytest.raises(cp.ProfileValidationError):
                await cp.upsert_core_profile_item(conn, sealer, key=bad_key, value="有效内容")
        with pytest.raises(cp.ProfileValidationError):
            await cp.upsert_core_profile_item(conn, sealer, key="pref:empty_val", value="   ")
        with pytest.raises(cp.ProfileValidationError):
            await cp.upsert_core_profile_item(conn, sealer, key="pref:bad_date", value="ok", effective_at="not-a-date")


@pytest.mark.asyncio(loop_scope="session")
async def test_core_profile_http_owner_only_conflicts_and_cli(pool, clean, settings, monkeypatch, capsys):
    """端到端验证 HTTP 路由（GET/PUT/DELETE、owner_only 401/403、409 乐观锁冲突、400/404）与 CLI 输出。"""
    sealer = Sealer(settings.seal_key.get_secret_value())
    async with pool.acquire() as conn:
        api_key = await create_key(conn, "profile-non-owner", ["read", "write", "sealed", "nijika"])
        await nijika_inner.write(conn, sealer, "feel", "今天状态很稳")
        await nijika_inner.write(conn, sealer, "view", "保持克制的 UI 最耐看", about="界面克制")

    # 1) 未启用 dev_owner 时匿名访问全部返回 401
    s_strict = settings.model_copy(update={"dev_owner": False})
    app_strict = server.build_app(s_strict)
    async with app_strict.router.lifespan_context(app_strict):
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app_strict), base_url="http://127.0.0.1:8890") as client:
            assert (await client.get("/api/profile/core")).status_code == 401
            assert (await client.put("/api/profile/core/items/pref:foo", json={"value": "bar"})).status_code == 401
            assert (await client.delete("/api/profile/core/items/pref:foo")).status_code == 401

    # 2) dev_owner=True 模式下验证非 owner key 必拒 403，以及 owner 完整 CRUD + 乐观锁 409
    s_dev = settings.model_copy(update={"dev_owner": True})
    app = server.build_app(s_dev)
    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1:8890") as client:
            key_hdr = {"Authorization": f"Bearer {api_key}"}
            assert (await client.get("/api/profile/core", headers=key_hdr)).status_code == 403
            assert (await client.put("/api/profile/core/items/pref:foo", headers=key_hdr, json={"value": "bar"})).status_code == 403
            assert (await client.delete("/api/profile/core/items/pref:foo", headers=key_hdr)).status_code == 403

            # owner 创建条目
            r_create = await client.put(
                "/api/profile/core/items/pref:editor_theme",
                json={"value": "浅色纸感留白", "project": "审美", "effective_at": "2026-12-10"},
            )
            assert r_create.status_code == 200
            c_data = r_create.json()
            assert c_data["ok"] is True and c_data["created"] is True
            assert c_data["item"]["revision"] == 1
            assert c_data["item"]["by_user"] is True
            assert c_data["item"]["shareable_to_nenrin"] is True
            assert c_data["item"]["effective_at"] == "2026-12-10"

            # owner 读取完整 Core Profile
            r_get = await client.get("/api/profile/core")
            assert r_get.status_code == 200
            p_data = r_get.json()
            assert p_data["total_items"] == 1
            assert p_data["user_authored"] == 1
            assert p_data["shareable_count"] == 1
            assert p_data["subjective_layer"]["source_layer"] == "subjective_readonly"
            assert len(p_data["subjective_layer"]["feel"]) == 1
            assert len(p_data["subjective_layer"]["views"]) == 1

            # owner 用过期版本更新 -> 409
            r_stale_put = await client.put(
                "/api/profile/core/items/pref:editor_theme",
                json={"value": "不应生效", "expected_revision": 5},
            )
            assert r_stale_put.status_code == 409
            assert r_stale_put.json()["error"] == "revision_conflict"
            assert r_stale_put.json()["actual_revision"] == 1

            # owner 用正确版本更新 -> 200 & revision=2
            r_ok_put = await client.put(
                "/api/profile/core/items/pref:editor_theme",
                json={"value": "浅色纸感 + 大色块", "expected_revision": 1},
            )
            assert r_ok_put.status_code == 200
            assert r_ok_put.json()["item"]["revision"] == 2

            # 非法请求体（缺少 value / 禁用前缀）-> 400
            assert (await client.put("/api/profile/core/items/pref:editor_theme", json={})).status_code == 400
            assert (await client.put("/api/profile/core/items/watch:bad", json={"value": "nope"})).status_code == 400

            # 删除版本冲突（query expected_revision=1 vs 实际 2）-> 409
            r_stale_del = await client.delete("/api/profile/core/items/pref:editor_theme?expected_revision=1")
            assert r_stale_del.status_code == 409
            assert r_stale_del.json()["error"] == "revision_conflict"

            # CLI `hakoniwa profile show [--json]` 在条目仍存在时验收
            async def _fake_conn():
                class _OneConn:
                    def __init__(self, inner):
                        self._inner = inner

                    def __getattr__(self, item):
                        return getattr(self._inner, item)

                    async def close(self):
                        await pool.release(self._inner)

                return _OneConn(await pool.acquire())

            monkeypatch.setattr(cli, "_conn", _fake_conn)
            monkeypatch.setattr(cli, "get_settings", lambda: settings)

            await cli.profile_show_cmd(argparse.Namespace(json=True, no_subjective=False))
            cli_json = json.loads(capsys.readouterr().out)
            assert cli_json["ok"] is True
            assert cli_json["total_items"] == 1
            assert cli_json["categories"]["preferences"][0]["key"] == "pref:editor_theme"
            assert cli_json["subjective_layer"]["source_layer"] == "subjective_readonly"

            await cli.profile_show_cmd(argparse.Namespace(json=False, no_subjective=False))
            cli_txt = capsys.readouterr().out
            assert "Core Profile 分层摘要视图" in cli_txt
            assert "pref:editor_theme" in cli_txt
            assert "subjective_readonly" in cli_txt
            assert "界面克制" in cli_txt

            # owner 读取关闭主观态层的轻量视图
            r_get_no_subj = await client.get("/api/profile/core?include_subjective=false")
            assert r_get_no_subj.status_code == 200
            assert r_get_no_subj.json()["subjective_layer"]["included"] is False
            assert r_get_no_subj.json()["subjective_layer"]["total"] == 0

            # 正确版本删除（支持 query 参数）-> 200
            r_ok_del = await client.delete("/api/profile/core/items/pref:editor_theme?expected_revision=2")
            assert r_ok_del.status_code == 200
            assert r_ok_del.json()["deleted"] is True and r_ok_del.json()["previous_revision"] == 2

            # 删除不存在的条目（无 expected_revision）-> 404
            r_miss_del = await client.delete("/api/profile/core/items/pref:editor_theme")
            assert r_miss_del.status_code == 404

            # 再创建一条验证 DELETE JSON body 携带 expected_revision（冲突 409 + 匹配 200）
            r_c2 = await client.put("/api/profile/core/items/habit:walk", json={"value": "饭后散步二十分钟"})
            assert r_c2.status_code == 200 and r_c2.json()["item"]["revision"] == 1
            r_d2_conflict = await client.request("DELETE", "/api/profile/core/items/habit:walk", json={"expected_revision": 9})
            assert r_d2_conflict.status_code == 409
            r_d2_ok = await client.request("DELETE", "/api/profile/core/items/habit:walk", json={"expected_revision": 1})
            assert r_d2_ok.status_code == 200 and r_d2_ok.json()["deleted"] is True


def test_core_profile_cli_parser_wiring(monkeypatch):
    """验证 hakoniwa profile show [--json] 子命令已正确挂载到 cli.main()。"""
    captured: list[argparse.Namespace] = []

    async def _fake_profile_show(a: argparse.Namespace) -> None:
        captured.append(a)

    monkeypatch.setattr(cli, "profile_show_cmd", _fake_profile_show)
    monkeypatch.setattr("sys.argv", ["hakoniwa", "profile", "show", "--json"])
    cli.main()
    assert len(captured) == 1
    assert captured[0].cmd == "profile"
    assert captured[0].pfc == "show"
    assert captured[0].json is True
    assert captured[0].no_subjective is False

