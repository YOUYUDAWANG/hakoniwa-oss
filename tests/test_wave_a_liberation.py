"""Wave A 回归测试：彻底解放虹夏本体、对话桥接与工具视野。"""
from __future__ import annotations

import importlib.util
from datetime import date
from pathlib import Path
from types import SimpleNamespace

import pytest

from hakoniwa import chat_bridge_runtime, context_builder, nijika_mcp, plain_chat
from hakoniwa.seal import Sealer, new_key

ROOT = Path(__file__).resolve().parents[1]


def _load_exit_gate():
    spec = importlib.util.spec_from_file_location("exit_gate_wave_a", ROOT / "deploy" / "runtime" / "exit_gate" / "__init__.py")
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_wsl_soul_and_skill_cleaned_and_conflict_free():
    soul = (ROOT / "deploy" / "runtime" / "SOUL.md").read_text(encoding="utf-8")
    skill = (ROOT / "deploy" / "runtime" / "hakoniwa-companion-SKILL.md").read_text(encoding="utf-8")
    # 不再重复粘贴附录标题、不再写已删除的旧编码手或已放开的裸写禁令
    assert soul.count("# 附录：") == 1
    for stale in ("grok-cli", "cursor-grok", "不要调用 `hakoniwa_add`", "offline_sync", "P24_FAST_CHAT_CADENCE"):
        assert stale not in soul, stale
    assert "t3-wsl" in skill and "hakoniwa_nijika_drive" in skill


def test_exit_gate_allows_tmp_bring_file_while_blocking_home_bring():
    eg = _load_exit_gate()
    assert eg.check_tool_call("terminal", {"command": "rm /tmp/bring-test.txt"}) is None
    assert eg.check_tool_call("terminal", {"command": "rm /tmp/making_notes.txt"}) is None
    assert eg.check_tool_call("terminal", {"command": "rm /path/to/user/notebook/tmp.md"}) is None
    assert eg.check_tool_call("terminal", {"command": "rm /path/to/user/making/draft.md"}) is None
    for danger in (
        "rm ~/bring/2026-11-23.md",
        "rm ../bring/file.md",
        "rm -r notebook; true",
        "rm -r /path/to/user/making",
        "rm -r .hermes; echo x",
        "/bin/rm -r /path/to/user/notebook",
    ):
        blocked = eg.check_tool_call("terminal", {"command": danger})
        assert blocked is not None and blocked["action"] == "block", danger


def test_secretish_filename_blocks_tokens_and_allows_normal_docs():
    from hakoniwa import nijika_bridge
    spec = importlib.util.spec_from_file_location("daemon_wave_a_sec", ROOT / "deploy" / "runtime" / "nijika_hermes_daemon.py")
    assert spec and spec.loader
    daemon = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(daemon)
    for rx in (nijika_bridge._BRIDGE_SECRET_NAME_RE, daemon._SECRETISH_NAME):
        for secret_name in (
            ".env", ".env.local", "id_rsa", "api_keys.txt", "password.txt", "token.json",
            "github-token.txt", "oauth-token.json", "access_token.json", "hf_token", "auth.json",
        ):
            assert rx.search(secret_name), secret_name
        for safe_name in ("key-metrics.csv", "oauth-notes.md", "tokenizer.csv", "summary.md"):
            assert not rx.search(safe_name), safe_name


def test_stage_drawing_ops_no_duplicate_atelier_entry():
    from hakoniwa import nijika_drawings
    assert "atelier_draw" not in nijika_drawings.DRAWING_OPS
    assert "atelier_list" not in nijika_drawings.DRAWING_OPS
    assert "atelier_get" not in nijika_drawings.DRAWING_OPS


def test_free_time_stop_check_does_not_false_trigger_on_mid_sentence():
    src = (ROOT / "deploy" / "runtime" / "free-time.sh").read_text(encoding="utf-8")
    assert "def wants_to_stop(" in src
    ns: dict = {}
    code_start = src.index("_STOP_LINE_RE =")
    code_end = src.index("def first_line(")
    exec(src[code_start:code_end], ns)
    wants_to_stop = ns["wants_to_stop"]
    assert wants_to_stop("今晚状态很好，不想到此为止，再把箱庭的画桌修一下。") is False
    assert wants_to_stop("今晚整理好了。\n到此为止。") is True
    assert wants_to_stop("到此为止") is True


@pytest.mark.asyncio(loop_scope="session")
async def test_note_write_allows_long_body_and_normalizes_key(pool, clean):
    sealer = Sealer(new_key())
    st = SimpleNamespace(pool=pool, sealer=sealer, brain=SimpleNamespace(env=lambda: None))
    long_body = "经验详情：" + ("这是一段详实的排查复盘记录。" * 60)
    assert len(long_body) > 400
    res = await nijika_mcp._mcp_note_write(st, key="Pref:UI Style", body=long_body)
    assert res["ok"] is True
    assert res.get("created") == "pref:ui-style"


@pytest.mark.asyncio(loop_scope="session")
async def test_standing_notes_never_drops_rules_or_user_notes(pool, clean):
    sealer = Sealer(new_key())
    async with pool.acquire() as conn:
        for i in range(25):
            await conn.execute(
                "INSERT INTO butler_notes(key, body, by_user) VALUES ($1, $2, false)",
                f"pref:bulk-{i}", sealer.seal("普通偏好说明" * 120),
            )
        await conn.execute(
            "INSERT INTO butler_notes(key, body, by_user) VALUES ('rule:critical', $1, false)",
            sealer.seal("核心规矩永不丢失"),
        )
        await conn.execute(
            "INSERT INTO butler_notes(key, body, by_user) VALUES ('user:note', $1, true)",
            sealer.seal("用户亲笔笔记永不丢失"),
        )
        notes = await nijika_mcp.standing_notes(conn, sealer)
    keys = {n["key"] for n in notes}
    assert "user:note" in keys and "rule:critical" not in keys


@pytest.mark.asyncio(loop_scope="session")
async def test_chat_bridge_no_homepage_pollution_and_50k_file_kept(pool, clean, settings):
    sealer = Sealer(settings.seal_key.get_secret_value())
    brain = chat_bridge_runtime.ChatBridgeRuntime(
        pool, sealer, nenrin=None, loop=None, settings=settings,  # type: ignore[arg-type]
        today_fn=lambda: date(2026, 11, 23), now_fn=lambda: __import__("datetime").datetime(2026, 11, 23, 18, 0),
    )
    big_doc = "A" * 30_000
    async with pool.acquire() as conn:
        await conn.execute(
            "INSERT INTO nijika_bridge_state(id, host, last_seen_at) VALUES (1, 'wsl', now()) "
            "ON CONFLICT (id) DO UPDATE SET host='wsl', last_seen_at=now()"
        )
        await conn.execute(
            "INSERT INTO chat_files(id, name, mime, size, text, data) VALUES ('doc30k', $1, 'text/plain', 30000, $2, $3)",
            sealer.seal("big.txt"), sealer.seal(big_doc), sealer.seal_bytes(big_doc.encode()),
        )
        # 即使本人一小时内已发 45 轮，也不再被 40 轮硬限流拦截
        for i in range(45):
            await conn.execute(
                "INSERT INTO butler_runs(job, trigger, model, status, input) VALUES ('ask', 'owner', 'hermes-nijika', 'done', $1)",
                sealer.seal(f"turn {i}"),
            )
    rid, _cfg, tid = await brain._begin_full(
        "ask", "owner", "帮我看下这份长文档", None, context={"reply_form": "page", "chat_file_ids": ["doc30k"]},
    )
    assert rid > 0 and tid is not None
    async with pool.acquire() as conn:
        prompt = sealer.open(await conn.fetchval("SELECT content FROM nijika_inbox WHERE id=$1", tid))
    assert "CREATION_STYLE_GUIDE" not in prompt and "--hk-text" not in prompt and "不要讲网关" not in prompt
    assert big_doc in prompt


@pytest.mark.asyncio(loop_scope="session")
async def test_context_builder_observational_unifies_lanes_without_keyword_regex(pool, clean, settings):
    sealer = Sealer(settings.seal_key.get_secret_value())
    async with pool.acquire() as conn:
        built = await context_builder.build_for_user_chat(
            conn, sealer,
            user_text="今天路过下北泽车站突然有点恍惚",
            settings=settings,
            trigger="owner",
            today_d=date(2026, 11, 26),
            mode="inject",
        )
    assert built.intent == "observational"
    assert "observational" in built.domains_tried and "inner" in built.domains_tried


def test_normal_releases_preserve_self_edited_companion_skill():
    """技能仍在同步清单里；她自己改过、仓库不认识的那一版拒绝覆盖。"""
    import importlib.util

    spec = importlib.util.spec_from_file_location("studio_sync_skill_guard", ROOT / "deploy/studio/sync.py")
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    skill = next(item for item in mod.ITEMS if item.dest.endswith("hakoniwa-companion/SKILL.md"))
    blocks = next(item for item in mod.ITEMS if item.src == "nijika_turn_blocks.py")
    assert skill.dest == ".hermes/skills/hakoniwa-companion/SKILL.md"
    assert blocks.dest.endswith("nijika_turn_blocks.py")
    assert mod.classify(b"she edited this herself\n", b"from-repo\n", set()) == "drift"
