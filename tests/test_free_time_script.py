"""虹夏自由时间脚本（deploy/runtime/free-time.sh）的回归测试。

2026-11-13 凌晨的事故：V2 用 `cut -c1-80` 截「最近带过的」标题，把中文按字节切坏，
Python 读环境变量时 UnicodeEncodeError，每晚都掉回备用 CLI（快档模型、35 轮）。
这里用一个假的常驻进程 socket 跑真脚本：中文标题不再让它掉回 CLI；她停下来而时间还早时会续一段，
说「到此为止」就收。
"""

from __future__ import annotations

import ast
import json
import os
import re
import shutil
import socket
import subprocess
import tempfile
import threading
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "deploy" / "runtime" / "free-time.sh"


def _assert_context_calls_read_life_and_understanding(text: str) -> None:
    from hakoniwa.nijika_mcp import _parse_context_sections

    calls = re.findall(r"hakoniwa_nijika_context\([^\n)]*\)", text)
    assert calls
    available = set()
    for call_text in calls:
        call = ast.parse(call_text, mode="eval").body
        arguments = {kw.arg: ast.literal_eval(kw.value) for kw in call.keywords}
        sections = arguments["sections"]
        assert isinstance(sections, str), "MCP sections 参数接受逗号分隔字符串"
        available.update(_parse_context_sections(sections))
    assert {"life", "insight"} <= available


class FakeDaemon:
    def __init__(self, path: Path, replies: list[tuple[str, int]], home: Path, ping_extra: dict | None = None) -> None:
        self.path, self.replies, self.home, self.ping_extra = path, list(replies), home, dict(ping_extra or {})
        self.prompts: list[str] = []
        self.srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.srv.bind(str(path))
        self.srv.listen(8)
        self.thread = threading.Thread(target=self.serve, daemon=True)
        self.thread.start()

    def serve(self) -> None:
        while True:
            try:
                conn, _ = self.srv.accept()
            except OSError:
                return
            with conn:
                msg = json.loads(conn.makefile("r", encoding="utf-8").readline())
                if msg["cmd"] == "ping":
                    pong = {"event": "pong", "ok": True, **self.ping_extra}
                    conn.sendall((json.dumps(pong, ensure_ascii=False) + "\n").encode("utf-8"))
                    continue
                self.prompts.append(msg["prompt"])
                reply, tools = self.replies.pop(0) if self.replies else ("", 0)
                out = [{"event": "started", "model": "gemini-4-carbon-high", "lane": "bg"}]
                out += [{"event": "tool_start", "tool": "read_file", "args": {}}] * tools
                if tools:
                    (self.home / "notebook" / f"seg{len(self.prompts)}.md").write_text("草稿", encoding="utf-8")
                out.append({"event": "done", "status": "done", "reply": reply})
                conn.sendall("".join(json.dumps(e, ensure_ascii=False) + "\n" for e in out).encode("utf-8"))

    def close(self) -> None:
        self.srv.close()


def _run(
    tmp: Path,
    replies: list[tuple[str, int]],
    *,
    ping_extra: dict | None = None,
    extra_env: dict[str, str] | None = None,
) -> tuple[subprocess.CompletedProcess, FakeDaemon, str]:
    home = tmp / "home"
    for d in ("bring", "notebook", "making", "logs", "notes"):
        (home / d).mkdir(parents=True, exist_ok=True)
    # 正是让 V2 崩掉的那种标题：中文长句，第 80 个字节落在一个字的中间
    (home / "bring" / "2026-11-11.md").write_text(
        "今晚我把你刚上线的抽卡工坊 2,886 张卡和渲染代码做了一次体检，顺手查了闪膜层级\n", encoding="utf-8")
    (home / "bring" / "2026-11-10.md").write_text("我把你从 2020 到 2026 年的 236 篇旧日记通读了一遍\n", encoding="utf-8")
    (home / "bring" / "2026-12-06.md").write_text("# 把竹筒搬到 STARRY 后台\n姐姐会不会误会\n", encoding="utf-8")
    sock = Path(tempfile.mkdtemp(dir="/tmp")) / "h.sock"
    daemon = FakeDaemon(sock, replies, home, ping_extra=ping_extra)
    until = (datetime.now(ZoneInfo("Asia/Tokyo")) + timedelta(hours=3)).strftime("%H:%M")
    env = {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "NIJI_HOME": str(home), "NIJIKA_HERMES_SOCK": str(sock),
           "LANG": "C.UTF-8", **(extra_env or {})}
    try:
        res = subprocess.run(["bash", str(SCRIPT), until], env=env, capture_output=True, text=True, timeout=60)
    finally:
        daemon.close()
        shutil.rmtree(sock.parent, ignore_errors=True)
    log = next((home / "logs").glob("free-time-*.log")).read_text(encoding="utf-8")
    return res, daemon, log


@pytest.mark.skipif(shutil.which("bash") is None, reason="需要 bash")
def test_chinese_bring_titles_do_not_drop_to_cli_and_she_can_continue(tmp_path: Path) -> None:
    res, daemon, log = _run(tmp_path, [("先把邮件这条线写进草稿本了。", 3), ("今晚够了，到此为止。", 2), ("不该有第三段", 1)])
    assert res.returncode == 0, res.stderr + log
    assert "回退" not in log and "UnicodeEncodeError" not in log
    assert len(daemon.prompts) == 2
    first, second = daemon.prompts
    _assert_context_calls_read_life_and_understanding(first)
    assert "抽卡工坊" in first and "大概半小时" not in first and "STARRY" not in first
    assert "�" not in first                     # 标题按字符截，不出现被切坏的字
    # W1-4：精简目标导向开场，无强制 KPI 清单，保留用户授权方向与自主收工权
    assert "把生活理顺" in first and "打磨箱庭本身" in first
    assert "显式写清主语" in first and "未执行计划" in first
    assert "四仓隔离" in first and "未实现草稿" in first and "previous_claim" in first and "lapsed" in first and "op='drop'" in first
    assert "放弃了哪两个备选" in first and "严禁把单晚或几分钟试跑包装成数周演化" in first
    assert "到此为止" in first
    assert "先把邮件这条线写进草稿本了" in second and "notebook/seg1.md" in second
    assert "到此为止" in second
    assert "她说到此为止" in log


def test_free_time_context_examples_match_real_tool_contract() -> None:
    # 同时验证常驻路径与 CLI 回退提示，避免回退时重新教给模型失效调用。
    _assert_context_calls_read_life_and_understanding(SCRIPT.read_text(encoding="utf-8"))


@pytest.mark.skipif(shutil.which("bash") is None, reason="需要 bash")
def test_two_segments_without_any_tool_call_end_the_night(tmp_path: Path) -> None:
    res, daemon, log = _run(tmp_path, [("嗯……", 0), ("我再想想", 0), ("不该有第三段", 1)])
    assert res.returncode == 0, res.stderr + log
    assert len(daemon.prompts) == 2
    assert "连续两段没有调用任何工具" in log


@pytest.mark.skipif(shutil.which("bash") is None, reason="需要 bash")
def test_her_stop_is_immediately_respected_without_nagging(tmp_path: Path) -> None:
    """W1-4：她说「到此为止」立刻尊重收工，不再因未满 30 分钟拒停催工。"""
    res, daemon, log = _run(tmp_path, [("已经落完一件，今晚到此为止。", 2), ("不该有第二段", 1)])
    assert res.returncode == 0, res.stderr + log
    assert len(daemon.prompts) == 1
    assert "再请她看一眼" not in log and "她说到此为止" in log


@pytest.mark.skipif(shutil.which("bash") is None, reason="需要 bash")
def test_lightweight_model_guard_blocks_and_respects_override(tmp_path: Path) -> None:
    """V8 护栏：拦截 flash-lite/mini/nano 轻量模型进入 free_time，同时不误杀 minimax 且支持环境变量覆写。"""
    # 1. 默认拦截 flash-lite，安全退出零回合
    res1, d1, log1 = _run(
        tmp_path / "blocked",
        [("不该执行", 1)],
        ping_extra={"deep_model": "gcp-gemini-3.5-flash-lite", "fast_model": "gcp-gemini-3.5-flash-lite"},
    )
    assert res1.returncode == 0 and len(d1.prompts) == 0 and "[护栏拦截]" in log1

    # 2. HAKONIWA_ALLOW_LIGHTWEIGHT_FREE_TIME=1 显式覆写放行
    res2, d2, log2 = _run(
        tmp_path / "override",
        [("已覆写放行，今晚到此为止。", 1)],
        ping_extra={"deep_model": "gpt-5-mini", "fast_model": "gpt-5-mini"},
        extra_env={"HAKONIWA_ALLOW_LIGHTWEIGHT_FREE_TIME": "1"},
    )
    assert res2.returncode == 0 and len(d2.prompts) == 1 and "[护栏覆写]" in log2

    # 3. deep_model 为 minimax-m4（非轻量词元）时绝不误杀
    res3, d3, log3 = _run(
        tmp_path / "minimax",
        [("正常跑完，今晚到此为止。", 1)],
        ping_extra={"deep_model": "trae-ent-minimax-m4", "fast_model": "gcp-gemini-3.5-flash-lite"},
    )
    assert res3.returncode == 0 and len(d3.prompts) == 1 and "[护栏拦截]" not in log3
