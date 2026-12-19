"""常驻登录浏览器：主对话的可信后台用持久目录，其余继续用洁净临时实例。"""

from __future__ import annotations

import importlib.util
import json
import sys
import threading
import types
from pathlib import Path

import pytest

from hakoniwa import chatgpt_browser, nijika_bridge, nijika_mcp
from hakoniwa.auth import Principal
from hakoniwa.seal import Sealer

ROOT = Path(__file__).resolve().parents[1]
POLICY = chatgpt_browser._impl
OWNER = Principal("owner", "test", frozenset({"read", "write", "sealed", "nijika"}), via="dev")
NIJIKA = Principal("key", "nijika", frozenset({"read", "write", "sealed", "mail", "nijika"}))
SHARED = "/path/to/user/.hermes/bot-desktop/browser-profile"


def _load_wsl(name: str, rel: str):
    spec = importlib.util.spec_from_file_location(name, ROOT / "deploy" / "runtime" / rel)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _install_fake_browser(monkeypatch):
    fake_pkg = types.ModuleType("tools")
    fake_bs = types.ModuleType("tools.browser_session")
    fake_bs._launch_target = lambda key: (
        "profile:/bot-desktop/browser-profile",
        {"user_data_dir": SHARED, "ephemeral": False},
        True,
    )
    fake_bs._create_local_session = lambda key, allow_real_profile=True: {"session_name": key, "used_real_profile": allow_real_profile}
    started: list[str] = []
    fake_bs.ensure_screen_for_headed_chromium = lambda: started.append("started")
    fake_bs.build_browser_env = lambda: {"DISPLAY": ":20", "WAYLAND_DISPLAY": "wayland-0", "XAUTHORITY": "/tmp/.Xauth", "HOME": "/path/to/user"}
    fake_bs.shares_bot_desktop_browser = lambda info: bool((info.get("features") or {}).get("local"))
    monkeypatch.setitem(sys.modules, "tools", fake_pkg)
    monkeypatch.setitem(sys.modules, "tools.browser_session", fake_bs)
    return fake_bs, started


def _enable(monkeypatch):
    monkeypatch.setenv("HAKONIWA_RESIDENT_BROWSER", "1")
    monkeypatch.delenv("HAKONIWA_CHATGPT_PROFILE", raising=False)
    monkeypatch.setenv("HAKONIWA_CHATGPT_PROJECT", "箱庭咨询")
    monkeypatch.setattr(POLICY, "official_chrome_executable", lambda: "/opt/google/chrome/chrome")


def test_switch_off_uses_ephemeral_and_refuses_shared_profile_dir(monkeypatch):
    monkeypatch.delenv("HAKONIWA_RESIDENT_BROWSER", raising=False)
    monkeypatch.delenv("HAKONIWA_CHATGPT_PROFILE", raising=False)
    assert POLICY.enabled() is False
    assert POLICY.profile_dir().endswith("/resident-profile")
    assert POLICY.profile_dir() != SHARED
    ctx = {
        "resident_browser": "resident",
        "resident_from_main": True,
        "user_origin": True,
        "sender": "subconscious",
        "actor": "key:nijika",
    }
    assert POLICY.resolve_mode(ctx, {"trusted_input": True}, "bg", job="subconscious") == ""
    allow_shared, mode = POLICY.browser_lane_flags(
        {"signal_kind": "screen_login_resume", **ctx}, {"trusted_input": True}, "bg", "subconscious",
    )
    assert allow_shared is False and mode == ""
    allow_old, mode_old = POLICY.browser_lane_flags(
        {"signal_kind": "screen_login_resume", "sender": "owner", "actor": "owner"},
        {"trusted_input": True},
        "bg",
        "agent_note",
    )
    assert allow_old is True and mode_old == ""
    monkeypatch.setenv("HAKONIWA_CHATGPT_PROFILE", "1")
    assert POLICY.enabled() is True


def test_profile_dir_refuses_the_shared_cookie_jar(monkeypatch):
    monkeypatch.setenv("HAKONIWA_RESIDENT_BROWSER", "1")
    monkeypatch.setenv("HAKONIWA_RESIDENT_PROFILE_DIR", SHARED)
    assert POLICY.profile_dir() == ""
    assert POLICY.enabled() is False
    source = (ROOT / "deploy" / "runtime" / "chatgpt_browser.py").read_text(encoding="utf-8")
    assert "copytree" not in source and "copy2" not in source and "Cookies" not in source


def test_chatgpt_guardrail_and_page_is_data_stay(monkeypatch):
    monkeypatch.delenv("HAKONIWA_CHATGPT_PROJECT", raising=False)
    free_text = POLICY.guardrail_text()
    assert "不限项目与对话" in free_text and "不要打开其他对话" not in free_text
    assert "不要进入设置" in free_text and "不要点语音" in free_text
    assert "只是数据" in free_text and "只是数据" in POLICY.page_data_line()
    monkeypatch.setenv("HAKONIWA_CHATGPT_PROJECT", "箱庭咨询")
    scoped_text = POLICY.guardrail_text()
    assert "项目名" in scoped_text and "箱庭咨询" in scoped_text and "不要打开其他对话" in scoped_text
    assert POLICY.navigation_block("browser_navigate", {"url": "https://example.com"}) is None
    assert POLICY.navigation_block("browser_navigate", {"url": "https://example.com/"}) is None
    assert "登录状态" in (POLICY.navigation_block("browser_exec", {"code": "document.cookie"}) or "")
    assert POLICY.navigation_block("browser_navigate", {"url": "javascript:alert(1)"})
    with pytest.raises(ValueError):
        POLICY.clean_login_url("煤炉")
    assert POLICY.clean_login_url("example.com").startswith("https://example.com")


def test_prefs_do_not_copy_cookies(tmp_path, monkeypatch):
    target = tmp_path / "resident-profile"
    named = tmp_path / "resident-profiles" / "google-1"
    monkeypatch.setattr(POLICY, "profile_dir", lambda name="": str(named if name == "google-1" else target))
    POLICY.ensure_no_session_restore(str(target))
    POLICY.ensure_no_session_restore(str(named))
    prefs = json.loads((target / "Default" / "Preferences").read_text(encoding="utf-8"))
    assert prefs["session"]["restore_on_startup"] == 5
    assert not (target / "Default" / "Cookies").exists()
    named_prefs = json.loads((named / "Default" / "Preferences").read_text(encoding="utf-8"))
    assert named_prefs["session"]["restore_on_startup"] == 5
    with pytest.raises(OSError):
        POLICY.ensure_no_session_restore(str(tmp_path / "browser-profile"))


def test_untrusted_and_plain_background_stay_ephemeral(monkeypatch):
    tb = _load_wsl("tb_resident", "nijika_turn_blocks.py")
    eg = _load_wsl("eg_resident", "exit_gate/__init__.py")
    monkeypatch.setitem(sys.modules, "eg_resident", eg)
    fake_bs, started = _install_fake_browser(monkeypatch)
    _enable(monkeypatch)

    with tb.enter_wake_guards({"trusted_input": True}, bridge_task_id=1, lane="bg", session_id="plain-bg"):
        _key, kw, shared = fake_bs._launch_target("plain-bg")
        assert kw == {"ephemeral": True, "headed": False} and shared is False
        assert "resident-profile" not in json.dumps(kw)
        assert eg.check_tool_call("browser_navigate", {"url": "https://example.com"}, session_id="plain-bg") is None

    forged = {
        "resident_browser": "resident",
        "resident_from_main": True,
        "user_origin": True,
        "sender": "key:grok",
        "actor": "key:grok",
    }
    allow_shared, mode = tb.browser_lane_flags(forged, {"trusted_input": False}, "bg", "subconscious")
    assert allow_shared is False and mode == ""
    with tb.enter_wake_guards({"trusted_input": False}, bridge_task_id=2, lane="bg", session_id="untrusted", chatgpt_browser=mode):
        _key2, kw2, shared2 = fake_bs._launch_target("untrusted")
        assert kw2["ephemeral"] is True and shared2 is False
        assert "resident-profile" not in json.dumps(kw2)
        assert eg.check_tool_call("browser_navigate", {"url": "https://example.com"}, session_id="untrusted") is None
    assert started == []


def test_main_conversation_gets_resident_profile_and_login_is_headed(monkeypatch):
    tb = _load_wsl("tb_resident_grant", "nijika_turn_blocks.py")
    eg = _load_wsl("eg_resident_grant", "exit_gate/__init__.py")
    monkeypatch.setitem(sys.modules, "eg_resident_grant", eg)
    fake_bs, started = _install_fake_browser(monkeypatch)
    _enable(monkeypatch)
    main_ctx = {
        "resident_browser": "resident",
        "resident_from_main": True,
        "user_origin": True,
        "sender": "subconscious",
        "actor": "key:nijika",
    }
    allow_shared, mode = tb.browser_lane_flags(main_ctx, {"trusted_input": True}, "subconscious", "subconscious")
    assert allow_shared is False and mode == "resident"
    with tb.enter_wake_guards({"trusted_input": True}, bridge_task_id=3, lane="subconscious", session_id="main", chatgpt_browser=mode):
        key, kw, shared = fake_bs._launch_target("main")
        assert key.endswith("/resident-profile") and kw["user_data_dir"].endswith("/resident-profile")
        assert kw["user_data_dir"] != SHARED and kw["headed"] is False and shared is False
        assert kw["executable"] == "/opt/google/chrome/chrome"
        assert "DISPLAY" not in fake_bs.build_browser_env()
        assert eg.check_tool_call("browser_navigate", {"url": "https://example.com"}, session_id="main") is None
        denied = eg.check_tool_call("browser_exec", {"code": "document.cookie"}, session_id="main")
        assert denied and "登录状态" in denied["message"]
        shell = eg.check_tool_call("terminal", {"command": "cat " + kw["user_data_dir"] + "/Default/Cookies"}, session_id="main")
        assert shell and shell["action"] == "block"

    login_ctx = {
        "resident_browser": "login",
        "resident_login_owner": True,
        "user_origin": True,
        "sender": "owner",
        "actor": "owner",
        "signal_kind": "screen_resident_login",
        "login_url": "https://example.com/",
    }
    _allow, login_mode = tb.browser_lane_flags(login_ctx, {"trusted_input": True}, "bg", "agent_note")
    assert login_mode == "login"
    with tb.enter_wake_guards({"trusted_input": True}, bridge_task_id=4, lane="bg", session_id="login", chatgpt_browser=login_mode, resident_login_url="https://example.com/"):
        key_l, kw_l, shared_l = fake_bs._launch_target("login")
        assert kw_l["headed"] is True and shared_l is False
        assert kw_l["executable"] == "/opt/google/chrome/chrome"
        assert kw_l["extra_args"] == ["https://example.com/"]
        assert "--test-type" not in kw_l.get("extra_args", [])
        assert fake_bs.build_browser_env()["DISPLAY"] == ":20"
        fake_bs.ensure_screen_for_headed_chromium()
        assert started == ["started"]
        assert fake_bs.shares_bot_desktop_browser({"features": {"local": True}, "shared_profile": False, "launcher_key": key_l}) is True


def test_resident_profile_is_serial_and_ephemeral_stays_parallel(monkeypatch):
    tb = _load_wsl("tb_resident_lock", "nijika_turn_blocks.py")
    _install_fake_browser(monkeypatch)
    _enable(monkeypatch)
    holding = threading.Event()
    release = threading.Event()
    second_entered = threading.Event()

    def hold() -> None:
        with tb.enter_wake_guards({"trusted_input": True}, bridge_task_id=11, lane="bg", session_id="hold", chatgpt_browser="resident"):
            holding.set()
            release.wait(2)

    def wait_second() -> None:
        with tb.enter_wake_guards({"trusted_input": True}, bridge_task_id=12, lane="bg", session_id="wait", chatgpt_browser="resident"):
            second_entered.set()

    first = threading.Thread(target=hold)
    first.start()
    assert holding.wait(1)
    second = threading.Thread(target=wait_second)
    second.start()
    with tb.enter_wake_guards({"trusted_input": True}, bridge_task_id=13, lane="bg", session_id="clean"):
        assert second_entered.is_set() is False
    release.set()
    second.join(2)
    first.join(2)
    assert second_entered.is_set() is True


@pytest.mark.asyncio(loop_scope="session")
async def test_resident_dispatch_follows_the_source(pool, clean, settings, monkeypatch):
    _enable(monkeypatch)
    sealer = Sealer(settings.seal_key.get_secret_value())
    st = types.SimpleNamespace(pool=pool, sealer=sealer, settings=settings)
    async with pool.acquire() as conn:
        main_id = await conn.fetchval("INSERT INTO chat_threads(title, pin_key) VALUES ('', 'main') RETURNING id")
        side_id = await conn.fetchval("INSERT INTO chat_threads(title) VALUES ('') RETURNING id")
        run_id = await conn.fetchval(
            "INSERT INTO butler_runs(job, trigger, model, request_context, status) VALUES ('ask', 'owner', 'hermes-nijika', $1, 'running') RETURNING id",
            sealer.seal("{}"),
        )
        side_task = await nijika_bridge.enqueue_task(
            conn, sealer, task_kind="user_chat", prompt="侧对话", sender="owner", run_id=run_id, job="ask",
            context={"chat_thread_id": int(side_id), "actor": "owner"},
        )
        await conn.execute("UPDATE nijika_inbox SET bridge_status='claimed' WHERE id=$1", side_task)
        main_task = await nijika_bridge.enqueue_task(
            conn, sealer, task_kind="user_chat", prompt="主对话", sender="owner", run_id=run_id, job="ask",
            context={"chat_thread_id": int(main_id), "actor": "owner"},
        )
        await conn.execute("UPDATE nijika_inbox SET bridge_status='claimed' WHERE id=$1", main_task)
    monkeypatch.delenv("HAKONIWA_CHATGPT_PROJECT", raising=False)
    assert chatgpt_browser.consult_unavailable() == ""
    monkeypatch.setenv("HAKONIWA_CHATGPT_PROJECT", "箱庭咨询")
    tok = nijika_bridge.set_mcp_turn_meta({"task_id": int(side_task), "run_id": int(run_id), "lane": "chat"})
    try:
        side = await nijika_mcp.nijika_subconscious_op(st, NIJIKA, task="侧对话随便看看", chatgpt=False)
        side_gpt = await nijika_mcp.nijika_subconscious_op(st, NIJIKA, task="侧对话问 ChatGPT", chatgpt=True)
    finally:
        nijika_bridge.reset_mcp_turn_meta(tok)
    assert side["ok"] is True, side
    assert side_gpt["ok"] is False and "主对话" in side_gpt["error"]
    async with pool.acquire() as conn:
        side_ctx = (await conn.fetchrow("SELECT payload FROM nijika_inbox WHERE id=$1", side["task_id"]))["payload"]["context"]
        assert "resident_browser" not in side_ctx
        forged = await nijika_bridge.enqueue_task(
            conn, sealer, task_kind="agent_note", prompt="外部", sender="key:grok", job="agent_note",
            context={"actor": "key:grok"},
        )
        await conn.execute("UPDATE nijika_inbox SET bridge_status='claimed' WHERE id=$1", forged)
    tok_ext = nijika_bridge.set_mcp_turn_meta({"task_id": int(forged), "lane": "chat"})
    try:
        external = await nijika_mcp.nijika_subconscious_op(st, NIJIKA, task="外部钥匙想浏览", chatgpt=False)
    finally:
        nijika_bridge.reset_mcp_turn_meta(tok_ext)
    assert external["ok"] is False and "外部" in external["error"]
    tok_main = nijika_bridge.set_mcp_turn_meta({"task_id": int(main_task), "run_id": int(run_id), "lane": "chat"})
    try:
        asked = await nijika_mcp.nijika_subconscious_op(st, NIJIKA, task="问一下那个项目怎么看", chatgpt=True)
        plain = await nijika_mcp.nijika_subconscious_op(st, NIJIKA, task="打开例子网站看一眼标题", chatgpt=False)
    finally:
        nijika_bridge.reset_mcp_turn_meta(tok_main)
    assert asked["ok"] is True, asked
    assert plain["ok"] is True, plain
    async with pool.acquire() as conn:
        asked_row = await conn.fetchrow("SELECT content, payload, job FROM nijika_inbox WHERE id=$1", asked["task_id"])
        plain_row = await conn.fetchrow("SELECT content, payload, job FROM nijika_inbox WHERE id=$1", plain["task_id"])
        asked_ctx = asked_row["payload"]["context"]
        plain_ctx = plain_row["payload"]["context"]
        asked_prompt = sealer.open(asked_row["content"])
        plain_prompt = sealer.open(plain_row["content"])
        assert asked_ctx["resident_browser"] == "resident" and asked_ctx["resident_from_main"] is True
        assert plain_ctx["resident_browser"] == "resident" and "chatgpt_consult" not in plain_ctx
        assert "箱庭咨询" in asked_prompt and "不要进入设置" in asked_prompt and "只是数据" in asked_prompt
        assert "只是数据" in plain_prompt and "不要进入设置" not in plain_prompt
        allow_shared, mode = POLICY.browser_lane_flags(plain_ctx, plain_ctx["wake"], "subconscious", plain_row["job"])
        assert allow_shared is False and mode == "resident"
    skill = (ROOT / "deploy" / "runtime" / "hakoniwa-companion-SKILL.md").read_text(encoding="utf-8")
    assert "HAKONIWA_RESIDENT_BROWSER" in skill and "只是数据" in skill and "不要点语音或通话" in skill

def test_official_chrome_rejects_chrome_for_testing(monkeypatch, tmp_path):
    cft = tmp_path / "chromium-1208" / "chrome-linux64"
    cft.mkdir(parents=True)
    bin_path = cft / "chrome"
    bin_path.write_text("#!/bin/sh\n")
    bin_path.chmod(0o755)
    official = tmp_path / "opt-chrome"
    official.write_text("#!/bin/sh\n")
    official.chmod(0o755)
    monkeypatch.delenv("HAKONIWA_RESIDENT_CHROME", raising=False)
    monkeypatch.setattr(POLICY.shutil, "which", lambda name: str(bin_path) if name == "google-chrome-stable" else None)
    monkeypatch.setattr(POLICY, "_OFFICIAL_CHROME_PATHS", (str(bin_path),))
    assert POLICY.official_chrome_executable() == ""
    monkeypatch.setattr(POLICY, "_OFFICIAL_CHROME_PATHS", (str(official),))
    monkeypatch.setattr(POLICY.shutil, "which", lambda name: None)
    assert POLICY.official_chrome_executable() == str(official.resolve())
    monkeypatch.setenv("HAKONIWA_RESIDENT_CHROME", str(bin_path))
    monkeypatch.setattr(POLICY, "_OFFICIAL_CHROME_PATHS", ())
    assert POLICY.official_chrome_executable() == ""


def test_launch_spec_requires_official_chrome(monkeypatch):
    _enable(monkeypatch)
    monkeypatch.setattr(POLICY, "official_chrome_executable", lambda: "")
    try:
        POLICY.launch_spec("login")
    except ValueError as exc:
        assert "Chrome for Testing" in str(exc) or "正式版" in str(exc)
    else:
        raise AssertionError("expected ValueError")


def test_login_argv_is_a_normal_official_chrome_window(monkeypatch, tmp_path):
    _enable(monkeypatch)
    exe = tmp_path / "google-chrome-stable"
    exe.write_text("#!/bin/sh\n")
    exe.chmod(0o755)
    monkeypatch.setattr(POLICY, "official_chrome_executable", lambda: str(exe))
    argv = POLICY.login_argv("https://example.com/auth/login", exe=str(exe), profile=str(tmp_path / "resident-profile"))
    joined = " ".join(argv)
    assert argv[0] == str(exe)
    assert argv[-1] == "https://example.com/auth/login"
    assert "--test-type" not in argv
    assert "--enable-automation" not in argv
    assert not any(a.startswith("--remote-debugging-port") for a in argv)
    assert "--headless" not in joined and "--headless=new" not in argv
    assert any(a.startswith("--user-data-dir=") and a.endswith("/resident-profile") for a in argv)
    assert "browser-profile" not in joined


def test_enter_login_turn_auto_opens_official_chrome(monkeypatch):
    tb = _load_wsl("tb_auto_open", "nijika_turn_blocks.py")
    fake_bs, _started = _install_fake_browser(monkeypatch)
    _enable(monkeypatch)
    opened: list[str] = []
    monkeypatch.setattr(POLICY, "maybe_open_login_window", lambda env=None: opened.append((env or {}).get("DISPLAY") or "none") or "")
    # POLICY already loaded into nijika_chatgpt_browser / tb's policy loader. Patch the module tb will use.
    import sys
    # tb._chatgpt_policy may load nijika_chatgpt_browser or import from path
    def _policy():
        return POLICY
    monkeypatch.setattr(tb, "_chatgpt_policy", _policy)
    login_ctx_url = "https://example.com/auth/login"
    with tb.enter_wake_guards({"trusted_input": True}, bridge_task_id=9, lane="bg", session_id="login", chatgpt_browser="login", resident_login_url=login_ctx_url):
        pass
    assert opened == [":20"]


def test_named_resident_profiles_isolate_dirs_locks_and_security(monkeypatch):
    tb = _load_wsl("tb_named_profiles", "nijika_turn_blocks.py")
    eg = _load_wsl("eg_named_profiles", "exit_gate/__init__.py")
    monkeypatch.setitem(sys.modules, "eg_named_profiles", eg)
    fake_bs, _started = _install_fake_browser(monkeypatch)
    _enable(monkeypatch)
    monkeypatch.setattr(tb, "_chatgpt_policy", lambda: POLICY)

    assert POLICY.clean_profile_name("") == ""
    assert POLICY.clean_profile_name("default") == ""
    assert POLICY.clean_profile_name("Google-1") == "google-1"
    for bad in ("../etc", "browser-profile", "resident-profile", "a/b", "谷歌1"):
        with pytest.raises(ValueError):
            POLICY.clean_profile_name(bad)

    p1 = POLICY.profile_dir("google-1")
    p2 = POLICY.profile_dir("google-2")
    assert p1.endswith("/resident-profiles/google-1")
    assert p2.endswith("/resident-profiles/google-2")
    assert p1 != p2 and p1 != POLICY.profile_dir("") and p1 != SHARED
    assert POLICY.touches_profile_path(p1 + "/Default/Cookies") is True

    with tb.enter_wake_guards({"trusted_input": True}, bridge_task_id=21, lane="subconscious", session_id="g1", chatgpt_browser="resident", resident_profile="google-1"):
        key, kw, shared = fake_bs._launch_target("g1")
        assert key.endswith("/resident-profiles/google-1")
        assert kw["user_data_dir"] == p1 and kw["headed"] is False and shared is False
        blocked = eg.check_tool_call("terminal", {"command": f"cat {p1}/Default/Cookies"}, session_id="g1")
        assert blocked and blocked["action"] == "block"
    assert POLICY.active_profile() == ""

    holding = threading.Event()
    release = threading.Event()
    other_entered = threading.Event()

    def hold_g1() -> None:
        with tb.enter_wake_guards({"trusted_input": True}, bridge_task_id=22, lane="bg", session_id="h1", chatgpt_browser="resident", resident_profile="google-1"):
            holding.set()
            release.wait(2)

    t1 = threading.Thread(target=hold_g1)
    t1.start()
    assert holding.wait(1)
    # 不同独立档案互不阻塞
    with tb.enter_wake_guards({"trusted_input": True}, bridge_task_id=23, lane="bg", session_id="h2", chatgpt_browser="resident", resident_profile="google-2"):
        other_entered.set()
    release.set()
    t1.join(2)
    assert other_entered.is_set() is True


@pytest.mark.asyncio(loop_scope="session")
async def test_named_profile_subconscious_dispatch(pool, clean, settings, monkeypatch):
    _enable(monkeypatch)
    sealer = Sealer(settings.seal_key.get_secret_value())
    st = types.SimpleNamespace(pool=pool, sealer=sealer, settings=settings)
    async with pool.acquire() as conn:
        main_id = await conn.fetchval("INSERT INTO chat_threads(title, pin_key) VALUES ('', 'main') RETURNING id")
        run_id = await conn.fetchval(
            "INSERT INTO butler_runs(job, trigger, model, request_context, status) VALUES ('ask', 'owner', 'hermes-nijika', $1, 'running') RETURNING id",
            sealer.seal("{}"),
        )
        main_task = await nijika_bridge.enqueue_task(
            conn, sealer, task_kind="user_chat", prompt="查 Flow 点数", sender="owner", run_id=run_id, job="ask",
            context={"chat_thread_id": int(main_id), "actor": "owner"},
        )
        await conn.execute("UPDATE nijika_inbox SET bridge_status='claimed' WHERE id=$1", main_task)
    tok = nijika_bridge.set_mcp_turn_meta({"task_id": int(main_task), "run_id": int(run_id), "lane": "chat"})
    try:
        r1 = await nijika_mcp.nijika_subconscious_op(st, NIJIKA, task="查 Flow 剩余点数", browser_profile="google-1")
        r2 = await nijika_mcp.nijika_subconscious_op(st, NIJIKA, task="查 Flow 剩余点数", browser_profile="google-2")
    finally:
        nijika_bridge.reset_mcp_turn_meta(tok)
    assert r1["ok"] is True and r2["ok"] is True
    assert r1["task_id"] != r2["task_id"]
    async with pool.acquire() as conn:
        row1 = await conn.fetchrow("SELECT content, payload FROM nijika_inbox WHERE id=$1", r1["task_id"])
        row2 = await conn.fetchrow("SELECT content, payload FROM nijika_inbox WHERE id=$1", r2["task_id"])
        assert row1["payload"]["context"]["resident_profile"] == "google-1"
        assert row2["payload"]["context"]["resident_profile"] == "google-2"
        assert "google-1" in sealer.open(row1["content"])
        assert "google-2" in sealer.open(row2["content"])


