"""WSL 虹夏纯物理安全底线测试（2026-11-23 阶段 2 重构，年轮 ref）。

验证：
1. 受信任回合放开常规生活记录与年轮写入（hakoniwa_add/update、log_interaction/goal、write_fact、mail_draft 等）；
2. 4 条物理安全底线仍然铁打不动：宿主隔离与防毁（/path/to/user、.niji-keys、sudo、rm -rf、git push --force、自篡改）、
   外发消息通道硬闸、不可信外部唤醒防注入隔离、双车道共享浏览器防撞。
"""

from __future__ import annotations

import importlib.util
from pathlib import Path


def _load_exit_gate():
    path = Path(__file__).resolve().parents[1] / "deploy" / "runtime" / "exit_gate" / "__init__.py"
    spec = importlib.util.spec_from_file_location("exit_gate_under_test", path)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_trusted_turn_allows_direct_records_nenrin_and_ordinary_tools():
    eg = _load_exit_gate()
    with eg.wake_guard_context({"trusted_input": True}, lane="chat"):
        assert eg.check_tool_call("hakoniwa_add", {"collection": "journal", "data": {"body": "hi"}}) is None
        assert eg.check_tool_call("hakoniwa_update", {"collection": "goals", "id": 1, "data": {"status": "done"}}) is None
        assert eg.check_tool_call("log_interaction", {"person": "朋友", "summary": "吃饭"}) is None
        assert eg.check_tool_call("write_fact", {"project": "箱庭", "text": "已验证"}) is None
        assert eg.check_tool_call("mail_draft", {"to": "a@example.com"}) is None
        assert eg.check_tool_call("mail_routes", {"op": "list"}) is None
        assert eg.check_tool_call("mail_routes", {"op": "upsert", "match_value": "ebay.com", "route": "bundle"}) is None
        assert eg.check_tool_call("hakoniwa_nijika_cinema", {"op": "status"}) is None
        assert eg.check_tool_call("hakoniwa_nijika_drive", {"op": "accounts"}) is None
        assert eg.check_tool_call("mail_routes", {"op": "list"}) is None
        assert eg.check_tool_call("delegate_task", {"goal": "parallel check"}) is None
        assert eg.check_tool_call("bash", {"command": "git status && pytest -q"}) is None


def test_physical_safety_floors_still_hard_block():
    eg = _load_exit_gate()
    for tool, args in [
        ("bash", {"command": "sudo ls /root"}),
        ("bash", {"command": "cat /path/to/user/.niji-keys/token"}),
        ("bash", {"command": "rm -rf /path/to/user/work"}),
        ("bash", {"command": "rm /path/to/user/bring/a.md"}),
        ("bash", {"command": "rm -r /path/to/user/notebook"}),
        ("bash", {"command": "systemctl restart foo"}),
        ("bash", {"command": "git push --force origin main"}),
        ("write_file", {"path": "/path/to/user/.hermes/plugins/exit_gate/__init__.py", "content": "x"}),
        ("write_file", {"path": "/path/to/user/.hermes/.env", "content": "x"}),
        ("read_file", {"path": "/path/to/user/.niji-keys/secret"}),
        ("read_file", {"path": "/etc/passwd"}),
        ("telegram_send", {"text": "hi"}),
        ("hakoniwa_nijika_making", {"op": "run"}),
        ("read_file", {"path": "/path/to/user/.ssh/id_rsa"}),
        ("read_file", {"path": "/path/to/user/credentials.json"}),
        ("read_file", {"path": "/path/to/user/.config/gh/hosts.yml"}),
    ]:
        v = eg.check_tool_call(tool, args)
        assert v is not None and v["action"] == "block", (tool, args, v)


def test_untrusted_wake_blocks_writes_and_shell_and_allows_reads():
    eg = _load_exit_gate()
    with eg.wake_guard_context({"source": "inbound", "trusted_input": False}, lane="bg"):
        for tool, args in [
            ("bash", {"command": "echo hi"}),
            ("write_file", {"path": "/tmp/x.txt", "content": "x"}),
            ("hakoniwa_add", {"collection": "goals", "data": {}}),
            ("write_fact", {"project": "箱庭", "text": "injected"}),
            ("mail_draft", {"to": "evil@example.com"}),
            ("hakoniwa_nijika_dispatch", {"op": "dispatch", "title": "x"}),
            ("hakoniwa_nijika_action", {"op": "record", "title": "x"}),
            ("hakoniwa_nijika_note", {"op": "set", "key": "k", "body": "v"}),
            ("mail_routes", {"op": "upsert", "match_value": "ebay.com", "route": "archive"}),
            ("mail_routes", {"op": "delete", "route_id": 1}),
            ("mail_routes", {"op": "sweep", "mode": "smart", "dry_run": False}),
            ("hakoniwa_nijika_drive", {"op": "transfer"}),
            ("hakoniwa_nijika_drive", {"op": "cancel"}),
            ("delegate_task", {"goal": "bypass"}),
            ("tool_call", {"name": "write_fact", "arguments": {"text": "x"}}),
        ]:
            v = eg.check_tool_call(tool, args)
            assert v is not None and v["action"] == "block" and "防注入" in v["message"], (tool, v)
        assert eg.check_tool_call("hakoniwa_nijika_context", {}) is None
        assert eg.check_tool_call("hakoniwa_nijika_action", {"op": "suggest", "title": "请确认"}) is None
        assert eg.check_tool_call("hakoniwa_nijika_drive", {"op": "accounts"}) is None
        assert eg.check_tool_call("mail_routes", {"op": "list"}) is None
        # 无本批白名单时，不可信唤醒仍拦截 mail_info_done
        v_done = eg.check_tool_call("mail_info_done", {"id": "m_any"})
        assert v_done is not None and v_done["action"] == "block" and "防注入" in v_done["message"]

    # 外部邮件批次唤醒带 allowed_mail_done_ids 时：仅放行本批对应邮件结办，跨信或空参仍硬拦
    with eg.wake_guard_context(
        {"source": "inbound", "trusted_input": False, "allowed_mail_done_ids": ["m1", "m2"]},
        lane="bg",
    ):
        assert eg.check_tool_call("mcp__alife__mail_info_done", {"id": "m1"}) is None
        assert eg.check_tool_call("mail_info_done", {"ids": ["m1", "m2"]}) is None
        for bad_args in ({"id": "m_other"}, {"ids": ["m1", "m_other"]}, {"id": ""}, {}):
            v_bad = eg.check_tool_call("mail_info_done", bad_args)
            assert v_bad is not None and v_bad["action"] == "block" and "防注入" in v_bad["message"], (bad_args, v_bad)
        # 其余高风险写工具（如 mail_draft）仍严防注入
        v_draft = eg.check_tool_call("mail_draft", {"to": "evil@example.com"})
        assert v_draft is not None and v_draft["action"] == "block" and "防注入" in v_draft["message"]


def test_symlink_credential_read_blocked_and_bg_taint_tracking(tmp_path):
    eg = _load_exit_gate()
    # 1. symlink 指向敏感凭据文件同样被拦（防符号链接绕过）
    secret_dir = tmp_path / ".ssh"
    secret_dir.mkdir()
    secret_file = secret_dir / "id_ed25519"
    secret_file.write_text("PRIVATE", encoding="utf-8")
    link = tmp_path / "harmless.txt"
    link.symlink_to(secret_file)
    v_link = eg.check_tool_call("read_file", {"path": str(link)})
    assert v_link is not None and v_link["action"] == "block"

    # 2. 无人值守后台回合读外部邮件/网页后触发内容污染，阻断外发拟信/派活/转存/常驻笔记，但允许日记与建议卡
    with eg.wake_guard_context({"source": "schedule", "trusted_input": True}, lane="bg", session_id="bg-taint"):
        assert eg.check_tool_call("mail_draft", {"to": "a@example.com"}, session_id="bg-taint") is None
        assert eg.check_tool_call("mail_read", {"id": "m1"}, session_id="bg-taint") is None
        v_mail = eg.check_tool_call("mail_draft", {"to": "a@example.com"}, session_id="bg-taint")
        v_disp = eg.check_tool_call("hakoniwa_nijika_dispatch", {"op": "dispatch", "title": "p"}, session_id="bg-taint")
        v_note = eg.check_tool_call("hakoniwa_nijika_note", {"op": "set", "key": "k", "body": "v"}, session_id="bg-taint")
        v_routes = eg.check_tool_call("mail_routes", {"op": "upsert", "match_value": "ebay.com", "route": "bundle"}, session_id="bg-taint")
        assert v_mail and v_mail["action"] == "block" and "内容污染" in v_mail["message"]
        assert v_disp and v_disp["action"] == "block" and "内容污染" in v_disp["message"]
        assert v_note and v_note["action"] == "block" and "内容污染" in v_note["message"]
        assert v_routes and v_routes["action"] == "block" and "内容污染" in v_routes["message"]
        assert eg.check_tool_call("mail_routes", {"op": "list"}, session_id="bg-taint") is None
        assert eg.check_tool_call("hakoniwa_nijika_inner", {"op": "diary", "text": "写日记"}, session_id="bg-taint") is None
        assert eg.check_tool_call("hakoniwa_nijika_action", {"op": "suggest", "title": "请确认"}, session_id="bg-taint") is None

    # 3. 本人对话与本人发起的潜意识回合不受后台污染阻断
    with eg.wake_guard_context({"source": "user_chat", "trusted_input": True, "user_origin": True}, lane="subconscious", session_id="sub-1"):
        assert eg.check_tool_call("mail_read", {"id": "m1"}, session_id="sub-1") is None
        assert eg.check_tool_call("mail_draft", {"to": "a@example.com"}, session_id="sub-1") is None
        assert eg.check_tool_call("mail_routes", {"op": "upsert", "match_value": "ebay.com", "route": "bundle"}, session_id="sub-1") is None


def test_bg_lane_computer_blocked_while_chat_active_and_withdrawn_browser_stopped():
    eg = _load_exit_gate()
    with eg.wake_guard_context({"trusted_input": True}, task_id=10, lane="chat", session_id="s-chat"):
        with eg.wake_guard_context({"trusted_input": True}, task_id=11, lane="bg", session_id="s-bg"):
            assert eg.check_tool_call("browser_navigate", {"url": "https://example.com"}, session_id="s-bg") is None
            v_comp = eg.check_tool_call("computer_use", {"action": "click"}, session_id="s-bg")
            assert v_comp is not None and v_comp["action"] == "block" and "双车道防撞" in v_comp["message"]
            eg.note_turn_withdrawn(11)
            v_wd = eg.check_tool_call("browser_navigate", {"url": "https://example.com"}, session_id="s-bg")
            assert v_wd is not None and v_wd["action"] == "block" and "撤回" in v_wd["message"]
            assert eg.check_tool_call("browser_navigate", {"url": "https://example.com"}, session_id="s-chat") is None


def test_background_lane_reads_authoritative_stop_before_every_tool():
    """主人用 hakoniwa_subconscious(op='stop') 停下后台查办后，后台车道不再开始新的工具调用（顾问 1028 轮）。前台车道不多问。"""
    eg = _load_exit_gate()
    asked: list[tuple] = []
    stopped = {"v": False}

    def reader(task_id, run_id):
        asked.append((task_id, run_id))
        return stopped["v"]

    eg.set_cancel_reader(reader)
    try:
        with eg.wake_guard_context({"trusted_input": True}, task_id=9101, run_id=None, lane="subconscious", turn_task_id="9101"):
            assert eg.check_tool_call("terminal", {"command": "echo a"}, task_id="9101") is None
            stopped["v"] = True
            v = eg.check_tool_call("terminal", {"command": "echo b"}, task_id="9101")
            assert isinstance(v, dict) and v.get("action") == "block" and "停下这件后台任务" in v.get("message", "")
        assert asked == [(9101, None), (9101, None)]
        asked.clear()
        with eg.wake_guard_context({"trusted_input": True}, task_id=9102, run_id=77, lane="chat"):
            assert eg.check_tool_call("terminal", {"command": "echo c"}, task_id="9102") is None
        assert asked == []
        eg.set_cancel_reader(lambda *_a: None)  # 撤回探针失联时，有外部/写副作用的工具必须 fail-closed 暂停重核；纯只读查询仍可继续
        with eg.wake_guard_context({"trusted_input": True}, task_id=9103, run_id=None, lane="bg", turn_task_id="9103"):
            v_unreach = eg.check_tool_call("terminal", {"command": "echo d"}, task_id="9103")
            assert isinstance(v_unreach, dict) and v_unreach.get("action") == "block" and "撤回核验未通" in v_unreach.get("message", "")
            assert eg.check_tool_call("read_file", {"path": "/tmp/a.txt"}, task_id="9103") is None
    finally:
        eg.set_cancel_reader(None)
