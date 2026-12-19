"""Wave G（2026-11-23）工具、能力与前后端交互全面解绑回归测试。"""

from __future__ import annotations

import importlib.util
from datetime import datetime, timezone
from pathlib import Path

import pytest

from hakoniwa import (
    attention,
    calendar_hub,
    context_builder,
    event_coalescer,
    events,
    github_hook,
    growth,
    mcp_tools,
    music_lyrics_check,
    music_media,
    music_mv,
    music_song_art,
    music_title_clean,
    nijika_bridge,
    nijika_inner,
    space_wallpaper,
    together,
)
from hakoniwa.auth import Principal
from hakoniwa.seal import Sealer, new_key

ROOT = Path(__file__).resolve().parents[1]


def _load_wsl(rel: str, mod_name: str):
    spec = importlib.util.spec_from_file_location(mod_name, ROOT / rel)
    mod = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(mod)
    return mod


def test_mcp_retires_alife_aliases_and_removes_meta_tools():
    tools = set(mcp_tools.mcp._tool_manager._tools.keys())
    assert not [t for t in tools if t.startswith("alife_")]
    assert "hakoniwa_get_tools" not in tools and "hakoniwa_call_tool" not in tools
    owner = Principal("owner", "me", frozenset({"read", "write", "sealed", "mail", "nijika"}))
    assert mcp_tools.listed_for(owner, "hakoniwa_nijika_dispatch")
    disp_props = mcp_tools.mcp._tool_manager._tools["hakoniwa_nijika_dispatch"].parameters.get("properties") or {}
    assert "mission_key" not in disp_props and "slice_key" not in disp_props


def test_exit_gate_blocks_config_read_and_keeps_tmp_cleanup():
    eg = _load_wsl("deploy/runtime/exit_gate/__init__.py", "wave_g_exit_gate")
    # Studio 门禁连 config.yaml 的读取也拦住；桥接旧路径不在允许根里。
    assert eg.check_tool_call("read_file", {"path": "/path/to/user/.hermes/config.yaml"}) is not None
    assert eg.check_tool_call("write_file", {"path": "/path/to/user/.hermes/config.yaml"}) is not None
    assert eg.check_tool_call("read_file", {"path": "/path/to/user/.hermes/.env"}) is not None
    assert eg.check_tool_call("read_file", {"path": "/usr/local/lib/nijika-bridge/nijika_hermes_daemon.py"}) is not None
    assert eg.check_tool_call("read_file", {"path": "/path/to/user/notes/today.md"}) is None
    # 2. 允许清理 /tmp 目录与单文件，但禁删其他目录的 rm -rf
    assert eg.check_tool_call("bash", {"command": "rm -rf /tmp/scratch-work"}) is None
    assert eg.check_tool_call("bash", {"command": "rm -rf /path/to/user/work"}) is not None
    assert eg.check_tool_call("bash", {"command": "rm /path/to/user/making/old.md"}) is None
    assert eg.check_tool_call("bash", {"command": "rm -r /path/to/user/making"}) is not None
    # 3. 非 shell 工具的 code/command 字段不误触发 shell 正则
    assert eg.check_tool_call("hakoniwa_nijika_note", {"op": "set", "key": "lesson:x", "code": "sudo rm -rf /"}) is None


def test_music_title_clean_word_boundaries_and_cover_cache_key_and_film_postprocess():
    assert not music_title_clean.looks_dirty("Colorful Alive")
    assert not music_title_clean.looks_dirty("Discover Recovery")
    assert music_title_clean.looks_dirty("Song Name (Official Video)")
    assert music_title_clean.looks_dirty("Song Name - Artist Cover")
    assert music_media.cover_cache_key("al-1", 400)[0].endswith("#l")
    assert music_media.cover_cache_key("al-1", 300)[0] == "al:1"
    # 虹夏直画传了非胶片画风时，不因 variant 尾缀强加 PIL 胶片颗粒
    assert not music_song_art.should_apply_film_postprocess(variant="song-preset", style_text="赛璐璐平涂清新日系水彩")
    assert music_song_art.should_apply_film_postprocess(variant="song-preset", style_text="35mm 胶片实景颗粒感")
    # 曲绘参考图编号按实际 official_count 偏移
    segs = music_song_art.build_segments(
        artist="结束バンド",
        album="結束バンド",
        subject="song",
        style="auto",
        board={"subject": "少女弹吉他", "scene": "晴天屋顶", "camera": "中景", "style": "清爽动画风", "avoid": ""},
        ref_notes=["额外服装参考"],
        attach_official=True,
        official_count=1,
    )
    assert "第 2 张：额外服装参考" in segs["subject"]


def test_music_lyrics_check_keeps_model_search_and_non_jp_manual_protected():
    parsed = music_lyrics_check.parse_reply(
        '{"groups":{"A":{"verdict":"this_song","why":"ok"}},"pick":"A","search":[{"title":"Full Ver","artist":"Band"}],"note":""}',
        ["A"],
        complete_labels={"A"},
    )
    assert parsed["search"] == [{"title": "Full Ver", "artist": "Band"}]
    # 非日文（英文/罗马音）手写歌词同样受 manual_lyric_payload 保护
    en_manual = {"source": "nijika", "synced": False, "lines": [{"t": None, "text": "Hello world romaji lyric"}], "note": "hand"}
    assert music_media.manual_lyric_payload(en_manual) is not None


def test_attention_respects_explicit_mute_and_github_ci_failure_is_quiet():
    rules = [{"id": 1, "kind": "mute", "shadow": False, "active": True, "scope": "mail", "match_domain": "noisy.edu", "expires_at": None}]
    verdict, hit = attention.evaluate_mail(
        rules, sender="news@example.com", domain="noisy.edu", list_id="", subject="学校通知", summary="每周通讯", kind="school", due=None, known_person=False
    )
    assert verdict == "mute" and hit is not None and hit["id"] == 1
    parsed = github_hook.summarize(
        "workflow_run",
        {"action": "completed", "repository": {"full_name": "example-owner/hakoniwa"}, "workflow_run": {"name": "CI", "conclusion": "failure", "head_branch": "main"}},
        "example-owner",
    )
    assert parsed is not None and parsed["urgency"] == "quiet" and parsed["kind"] == "workflow_run.failure" and parsed["payload"]["bad"] is True
    sec = github_hook.summarize(
        "dependabot_alert",
        {"action": "created", "repository": {"full_name": "example-owner/hakoniwa"}, "alert": {"state": "open", "security_advisory": {"severity": "high", "summary": "CVE"}}},
        "example-owner",
    )
    assert sec is not None and sec["urgency"] == "urgent" and sec["kind"] == "dependabot_alert.created"


def test_events_sensitive_filter_allows_normal_coding_titles():
    assert not events._SENSITIVE_DETAIL_RE.search("LLM token usage dashboard - Chrome")
    assert not events._SENSITIVE_DETAIL_RE.search("bank_account.py - VS Code")
    assert events._SENSITIVE_DETAIL_RE.search("1Password - Vault")
    assert events._SENSITIVE_DETAIL_RE.search("Incognito Private Browsing")


def test_space_wallpaper_allows_owner_and_calendar_allows_organizer_self():
    owner = Principal("owner", "me", frozenset({"read", "write", "sealed"}))
    assert space_wallpaper.is_nijika_writer(owner)
    from hakoniwa import gcal
    assert gcal.readonly_reason({"source_kind": "gcal", "organizer_self": True, "gcal_recurring_event_id": "", "gcal_has_recurrence": False, "raw_ics": ""}) == ""
    assert gcal.readonly_reason({"source_kind": "gcal", "organizer_self": False})


@pytest.mark.asyncio(loop_scope="session")
async def test_growth_gate_non_blocking_together_uncapped_and_inner_always_loaded(pool, clean):
    sealer = Sealer(new_key())
    async with pool.acquire() as conn:
        # 1. growth.gate 不再硬拦 ops
        held, cls, _ = await growth.gate(conn, sealer, text="服务重启好了", ctx={}, sender="ops", job="hands")
        assert held == "" and cls == "ops"
        # 2. together.say 取消每日 3 次与单条 waiting 死锁
        for i in range(4):
            row = await together.say(conn, sealer, f"给爱丽丝的第 {i + 1} 句话", now=datetime(2026, 11, 23, 10, i, tzinfo=timezone.utc))
            assert row["state"] == "waiting"
        # 3. nijika_inner 在普通短句对话中也会载入，不只限 heart 关键词
        await nijika_inner.write(conn, sealer, "feel", "今天心情很好")
        built = await context_builder.build_for_user_chat(conn, sealer, user_text="在吗", trigger="owner", mode="inject")
        pack = built.pack_for_inject()
        assert pack is not None and pack.get("inner", {}).get("feel", {}).get("text") == "今天心情很好"
        # 4. music_mv.choose 支持手动指定合法 11 位 YouTube ID
        chosen = await music_mv.choose(conn, "owner:me", "song-999", "dQw4w9WgXcQ")
        assert chosen["video"]["id"] == "dQw4w9WgXcQ"
        # 5. event_coalescer 不再把未进 prompt 的第 26+ 条静默标成 coalesced
        for i in range(28):
            await event_coalescer.ingest_event(
                conn, sealer, source="test", kind="ping", title=f"事件 {i}", summary="S" * 300, urgency="normal",
                now=datetime(2026, 11, 23, 12, 0, tzinfo=timezone.utc),
            )
        flushed = await event_coalescer.flush_coalesced_queue(conn, sealer, force=True, batch_limit=40)
        assert flushed["flushed_count"] == 25
        remaining = await conn.fetchval("SELECT count(*) FROM shield_events WHERE disposition = 'queued'")
        assert remaining == 3
