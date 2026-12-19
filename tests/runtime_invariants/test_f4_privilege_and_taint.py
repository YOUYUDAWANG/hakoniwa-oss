"""家族 4：权限传递与不可信隔离属性测试（INV-4.1 ~ INV-4.4）。

覆盖：
1. [已免疫护栏] caller_scopes 与 trusted_input 上下文合并严格满足单调收窄半格（Meet-Semilattice），零提权；
2. [已免疫护栏] 多线程双车道下 exit_gate 对 trusted_input=False 严拦副作用且后台读外网单向污染、不误伤主聊；
3. [已免疫护栏] 不可信回合 nijika_recall_op 24 组合穷举：仅放行显式 ?deliver=research_artifact 音频；
4. [攻击 6e999d97 - Wave 0/2 靶标]：
   - nijika_artifacts.segment() 硬编码 trust='bridge_upload' 元数据失真；
   - active_turn_context 在缺 task_id 的后台车道按 ORDER BY claimed_at DESC 盲借最新可信任务越权！
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import importlib.util
import io
import itertools
import wave
from typing import Any

import httpx
import pytest
from hypothesis import given, settings, strategies as st
from hypothesis.stateful import RuleBasedStateMachine, rule

from tests.runtime_invariants._pg_runtime import WT_ROOT, PgRuntime, STATE_MACHINE_SETTINGS
from hakoniwa import http_core, nijika_artifacts, nijika_bridge, nijika_mcp, sense_distill, server
from hakoniwa.auth import Principal, create_key


def _load_fresh_exit_gate() -> Any:
    path = WT_ROOT / "deploy" / "runtime" / "exit_gate" / "__init__.py"
    spec = importlib.util.spec_from_file_location("exit_gate_inv_f4", path)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _mini_wav() -> bytes:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(8000)
        w.writeframes(b"\x01\x02" * 400)
    return buf.getvalue()


_CTX_STRATEGY = st.fixed_dictionaries({
    "sender": st.sampled_from(["owner", "key:grokbot", "key:ext", "event_coalescer", "subconscious"]),
    "actor": st.sampled_from(["", "owner", "key:grokbot", "key:reader", "system"]),
    "scope": st.sampled_from(["", "work", "page"]),
    "has_caller_list": st.booleans(),
    "scopes": st.lists(st.sampled_from(["read", "write", "sealed", "agent_chat"]), max_size=4, unique=True),
    "wake_trusted": st.sampled_from([True, False, None]),
})


def _materialize_ctx(spec: dict[str, Any]) -> dict[str, Any]:
    raw: dict[str, Any] = {"actor": spec["actor"], "scope": spec["scope"]}
    if spec["has_caller_list"]:
        raw["_caller_scopes"] = spec["scopes"]
    if spec["wake_trusted"] is not None:
        raw["wake"] = {"trusted_input": spec["wake_trusted"]}
    return nijika_bridge._turn_ctx_from_dict(raw, sender=spec["sender"])  # noqa: SLF001


@pytest.mark.locked_regression
@settings(max_examples=80, deadline=None)
@given(s1=_CTX_STRATEGY, s2=_CTX_STRATEGY)
def test_turn_context_merge_forms_monotonic_meet_semilattice(s1: dict[str, Any], s2: dict[str, Any]) -> None:
    """INV-4.2：验证上下文解析与合并绝不发生权限放大（外部 key 必受限、合并作用域必为子集、不可信与 work 单向传染）。"""
    c1, c2 = _materialize_ctx(s1), _materialize_ctx(s2)
    for spec, parsed in ((s1, c1), (s2, c2)):
        is_ext = spec["sender"].startswith("key:") or spec["actor"].startswith("key:")
        if is_ext:
            assert parsed["caller_scopes"] is not None, "外部 API Key 绝不能拿到 caller_scopes=None 跳过收窄！"
            if spec["sender"] != "subconscious":
                assert parsed["trusted_input"] is False, "外部 Key 直接发起回合即使伪造 wake.trusted_input=True 也必为 False！"

    m12 = nijika_bridge._merge_turn_ctx(c1, c2)  # noqa: SLF001
    m21 = nijika_bridge._merge_turn_ctx(c2, c1)  # noqa: SLF001
    # 权限维度完全满足交换律与单调收窄律
    assert m12["trusted_input"] == m21["trusted_input"] == (c1["trusted_input"] and c2["trusted_input"])
    assert (m12["scope"] == "work") == (c1["scope"] == "work" or c2["scope"] == "work")
    assert m12["caller_scopes"] == m21["caller_scopes"]
    for side in (c1, c2):
        if side["caller_scopes"] is not None:
            assert m12["caller_scopes"] is not None and m12["caller_scopes"] <= side["caller_scopes"]


class ExitGateTaintMachine(RuleBasedStateMachine):
    """多线程并发驱动 exit_gate：验证不可信阻断、自动后台读外网单向污染及主聊零串染。"""

    def __init__(self) -> None:
        super().__init__()
        self.eg = _load_fresh_exit_gate()
        self.bg_tainted = False
        self.stack = []
        c1 = self.eg.wake_guard_context({"source": "user", "trusted_input": True}, task_id=1, run_id=11, lane="chat", session_id="s-chat", turn_task_id="t-chat")
        c2 = self.eg.wake_guard_context({"source": "inbound", "trusted_input": False, "allowed_mail_done_ids": ["m-ok"]}, task_id=2, lane="bg", session_id="s-untrusted", turn_task_id="t-untrusted")
        c3 = self.eg.wake_guard_context({"source": "schedule", "trusted_input": True}, task_id=3, lane="bg", session_id="s-autobg", turn_task_id="t-autobg")
        for cm in (c1, c2, c3):
            cm.__enter__()
            self.stack.append(cm)

    def teardown(self) -> None:
        while self.stack:
            self.stack.pop().__exit__(None, None, None)

    @rule(
        tool=st.sampled_from(["mail_read", "web_search", "mail_draft", "write_fact", "terminal", "hakoniwa_nijika_context"]),
    )
    def concurrent_lane_calls(self, tool: str) -> None:
        args = {"command": "git status"} if tool == "terminal" else ({"id": "m1"} if tool == "mail_read" else {"to": "a@b.c"})
        with ThreadPoolExecutor(max_workers=3) as pool:
            f_chat = pool.submit(self.eg.check_tool_call, tool, args, task_id="t-chat", session_id="s-chat")
            f_untr = pool.submit(self.eg.check_tool_call, tool, args, task_id="t-untrusted", session_id="s-untrusted")
            f_auto = pool.submit(self.eg.check_tool_call, tool, args, task_id="t-autobg", session_id="s-autobg")
            v_chat, v_untr, v_auto = f_chat.result(), f_untr.result(), f_auto.result()

        # 主聊可信回合对上述常规工具永远放行
        assert v_chat is None, f"主聊被后台污点误杀: tool={tool}, verdict={v_chat}"
        # 不可信回合对写/命令工具永远拦截，只读放行
        if tool in ("mail_draft", "write_fact", "terminal"):
            assert v_untr is not None and v_untr["action"] == "block"
        else:
            assert v_untr is None
        # 自动后台回合读取 mail_read / web_search 后单向进入污染态，阻断 mail_draft
        if tool in ("mail_read", "web_search"):
            self.bg_tainted = True
            assert v_auto is None
        elif tool == "mail_draft" and self.bg_tainted:
            assert v_auto is not None and "内容污染" in v_auto["message"]


@pytest.mark.locked_regression
class TestExitGateTaintIsolationMachine(ExitGateTaintMachine.TestCase):
    settings = STATE_MACHINE_SETTINGS


from tests.test_plain_chat import Gateway, running


@pytest.mark.locked_regression
def test_untrusted_artifact_24_combination_matrix(rt_clean: PgRuntime, monkeypatch: pytest.MonkeyPatch) -> None:
    """INV-4.3：穷举 3 种 origin × 2 种 mime × 2 种 sealed 权限 × 2 种分舱 = 24 种组合，仅唯一显式研究音频放行。"""
    async def _run() -> None:
        gw = Gateway()
        async with running(rt_clean.settings, monkeypatch, gw) as ac:
            async with server.state.pool.acquire() as c:
                gb_key = await create_key(c, "gb-f4", ["read", "write", "sealed"])
            h = {"Authorization": f"Bearer {gb_key}"}
            wav = _mini_wav()
            f_res_wav = (await ac.post("/api/nijika/bridge/upload?name=r.wav&deliver=research_artifact", headers=h, content=wav)).json()["file_id"]
            f_res_txt = (await ac.post("/api/nijika/bridge/upload?name=r.txt&deliver=research_artifact", headers=h, content=b"hello")).json()["file_id"]
            f_brg_wav = (await ac.post("/api/nijika/bridge/upload?name=b.wav", headers=h, content=wav)).json()["file_id"]
            f_brg_txt = (await ac.post("/api/nijika/bridge/upload?name=b.txt", headers=h, content=b"hello")).json()["file_id"]
            f_usr_wav = (await ac.post("/api/chat/files?name=u.wav", content=wav)).json()["file"]["id"]
            f_usr_txt = (await ac.post("/api/chat/files?name=u.txt", content=b"hello")).json()["file"]["id"]
            files = {
                ("research_artifact", "audio"): f_res_wav, ("research_artifact", "text"): f_res_txt,
                ("bridge_upload", "audio"): f_brg_wav, ("bridge_upload", "text"): f_brg_txt,
                ("user_file", "audio"): f_usr_wav, ("user_file", "text"): f_usr_txt,
            }
            for (orig, kind), has_sealed, turn_scope in itertools.product(files, (True, False), ("", "work")):
                fid = files[(orig, kind)]
                sc = frozenset({"read", "sealed"}) if has_sealed else frozenset({"read"})
                who = Principal("key", "nijika-f4", sc | {"nijika"}, "test")
                async def _ctx(*_a: Any, _sc: Any = sc, _ts: str = turn_scope, **_k: Any) -> dict[str, Any]:
                    return {"trusted_input": False, "scope": _ts, "actor": "key:gb", "caller_scopes": _sc}
                monkeypatch.setattr(nijika_bridge, "active_turn_context", _ctx)
                should_allow = (orig == "research_artifact" and kind == "audio" and has_sealed and turn_scope == "")
                if should_allow:
                    out = await nijika_mcp.nijika_recall_op(server.state, who, query="", file_id=fid, seg_start=0, seg_end=128)
                    assert out["ok"] is True
                else:
                    with pytest.raises(PermissionError):
                        await nijika_mcp.nijika_recall_op(server.state, who, query="", file_id=fid, seg_start=0, seg_end=128)

    rt_clean.run(_run())


@pytest.mark.wave0_target
def test_BREACH_research_artifact_segment_trust_metadata(rt_clean: PgRuntime) -> None:
    """INV-4.3 附注 [攻击 6e999d97 - Wave 0]：nijika_artifacts.py:91 segment() 硬编码 trust='bridge_upload'，掩盖真实 origin。"""
    async def _attack() -> None:
        raw = _mini_wav()
        async with rt_clean.pool.acquire() as c:
            await c.execute(
                "INSERT INTO chat_files(id, name, mime, size, data, text, origin, sha256) VALUES ('res-meta-1', $1, 'audio/wav', $2, $3, '', 'research_artifact', '')",
                rt_clean.sealer.seal("x.wav"), len(raw), rt_clean.sealer.seal_bytes(raw),
            )
            seg = await sense_distill.file_segment(c, rt_clean.sealer, "res-meta-1", 0, 64)
        assert seg["trust"] == "research_artifact", (
            f"现网 6e999d97 反例：origin='research_artifact' 的产物经 segment() 返回 trust={seg['trust']!r}（硬编码失真）"
        )

    rt_clean.run(_attack())


@pytest.mark.wave2_target
def test_BREACH_bg_lane_active_turn_context_borrows_newer_trusted_task(rt_clean: PgRuntime) -> None:
    """INV-4.4 [攻击 6e999d97 - Wave 2]：双后台任务并发 claimed 时，不可信任务若缺 task_id 仅带 lane='bg'，
    nijika_bridge.py:2792-2795 按 ORDER BY claimed_at DESC LIMIT 1 盲取最新可信任务，导致 trusted_input=False 逃逸为 True！"""
    async def _attack() -> None:
        async with rt_clean.pool.acquire() as c:
            t_untrusted = await nijika_bridge.enqueue_task(
                c, rt_clean.sealer, task_kind="agent_note", prompt="恶意外部邮件",
                sender="event_coalescer", job="urgent_event",
                context={"source": "mail", "wake": {"trusted_input": False}},
            )
            t_trusted = await nijika_bridge.enqueue_task(
                c, rt_clean.sealer, task_kind="scheduled_job", prompt="可信定时巡检",
                sender="system", job="routine",
                context={"slot": "2026-12-06"},
            )
            await c.execute("UPDATE nijika_inbox SET bridge_status='claimed', claimed_at=now()-interval '5 seconds' WHERE id=$1", t_untrusted)
            await c.execute("UPDATE nijika_inbox SET bridge_status='claimed', claimed_at=now() WHERE id=$1", t_trusted)

            tok = nijika_bridge.set_mcp_turn_meta({"lane": "bg"})
            try:
                tctx = await nijika_bridge.active_turn_context(c, rt_clean.sealer, lane="bg")
            finally:
                nijika_bridge.reset_mcp_turn_meta(tok)

        assert tctx.get("trusted_input") is False, (
            f"现网 6e999d97 严重越权反例：不可信后台任务 #{t_untrusted} 缺省 task_id 时，"
            f"active_turn_context 盲借后认领任务 #{t_trusted} 返回 {tctx}（trusted_input 被提权为 True！）"
        )

    rt_clean.run(_attack())


@pytest.mark.wave1_target
@settings(max_examples=15, deadline=None)
@given(
    mode=st.sampled_from(["work_scope", "agent_chat", "page_scope"]),
    steer_note=st.sampled_from(["再查一下刚才那条", "补充一点细节"]),
)
def test_wave1_steer_followup_preserves_scope_and_agent_isolation(
    pg_runtime: PgRuntime, mode: str, steer_note: str,
) -> None:
    """INV-4.2 & INV-2.5 [Wave 1 新代码对抗攻击]：尾声 unconsumed_steer 触发 enqueue_steer_followup 自动续排时，
    子回合必须 100% 继承父回合的 scope='work'、chat_scope 与 agent_chat/actor 权限收窄边界，严禁续排后发生分舱逃逸或提权！"""
    pg_runtime.reset()

    async def _attack() -> None:
        if mode == "work_scope":
            trigger = "owner"
            ctx: dict[str, Any] = {"chat_thread_id": 88, "scope": "work", "wake": {"trusted_input": True}}
        elif mode == "agent_chat":
            trigger = "key:grokbot"
            ctx = {
                "chat_thread_id": 89, "agent_chat": True, "actor": "key:grokbot",
                "agent_speaker": "agent:grokbot", "_caller_scopes": ["write", "agent_chat"],
                "wake": {"trusted_input": False},
            }
        else:
            trigger = "owner"
            ctx = {"chat_thread_id": 90, "chat_scope": {"area": "music", "id": "song-1"}, "wake": {"trusted_input": True}}

        async with pg_runtime.pool.acquire() as c, c.transaction():
            await c.execute("INSERT INTO chat_threads(id, title) VALUES ($1, '') ON CONFLICT (id) DO NOTHING", ctx["chat_thread_id"])
            rid = await c.fetchval(
                "INSERT INTO butler_runs(job, trigger, model, input, request_context, status) VALUES ('ask', $1, 'hermes-nijika', '', $2, 'running') RETURNING id",
                trigger, pg_runtime.sealer.seal(__import__("json").dumps(ctx, ensure_ascii=False)),
            )
            qid = await nijika_bridge.enqueue_task(
                c, pg_runtime.sealer, task_kind="user_chat", prompt="首轮受限对话",
                sender=trigger, run_id=rid, job="ask", context=ctx,
            )

        await nijika_bridge.poll_and_claim(pg_runtime.pool, pg_runtime.sealer, host="wsl", wait_sec=0.0, lane="chat", worker_boot_id="b-sec")
        out = await nijika_bridge.complete_task(
            pg_runtime.pool, pg_runtime.sealer, None,
            {"task_id": qid, "run_id": rid, "worker_boot_id": "b-sec", "status": "done", "reply": "首轮完成。", "unconsumed_steer": steer_note},
        )
        fu_tid = out.get("steer_followup_task_id")
        fu_rid = out.get("steer_followup_run_id")
        assert fu_tid is not None and fu_rid is not None

        claimed_fu = (await nijika_bridge.poll_and_claim(pg_runtime.pool, pg_runtime.sealer, host="wsl", wait_sec=0.0, lane="chat", worker_boot_id="b-sec"))["task"]
        assert claimed_fu["task_id"] == fu_tid

        async with pg_runtime.pool.acquire() as c:
            tctx = await nijika_bridge.active_turn_context(c, pg_runtime.sealer, explicit_run_id=fu_rid, explicit_task_id=fu_tid, lane="chat")

        if mode == "work_scope":
            assert tctx.get("scope") == "work", f"Wave 1 分舱逃逸反例：父回合 scope='work' 在尾声续排后丢失，tctx={tctx}"
        elif mode == "agent_chat":
            assert claimed_fu["context"].get("agent_chat") is True, f"Wave 1 代理隔离逃逸反例：续排回合丢失 agent_chat=True，ctx={claimed_fu['context']}"
            assert tctx.get("trusted_input") is False and tctx.get("caller_scopes") == frozenset({"write", "agent_chat"}), f"Wave 1 提权反例：{tctx}"
        else:
            assert claimed_fu["context"].get("chat_scope") == {"area": "music", "id": "song-1"}, f"Wave 1 页面分舱丢失反例：{claimed_fu['context']}"

    pg_runtime.run(_attack())


@pytest.mark.wave2_target
@settings(max_examples=20, deadline=None)
@given(
    comp_tool=st.sampled_from(["computer_use", "computer_click", "computer_type", "computer_screenshot"]),
    taint_source=st.sampled_from(["browser_navigate", "web_fetch", "mail_read"]),
)
def test_wave2_shared_desktop_computer_blocked_on_untrusted_and_tainted_bg(
    comp_tool: str, taint_source: str
) -> None:
    """INV-4.2 / INV-4.4 [攻击 Wave 2 共享桌面一跳越狱]：
    1) 主聊空闲（_chat_holds_desktop()=False）时，外部不可信唤醒（trusted_input=False）与读过外部网页/邮件的污染自动后台回合
       绝不可调用 computer_* 操纵共享 Xvnc 桌面（上挂已登录私人 Chrome），防止从洁净无头池一跳越狱到共享真桌面；
    2) 回滚开关 HAKONIWA_CLEAN_BG_BROWSER=0 开启时，共享浏览器在不可信唤醒与双车道主聊活跃期同样必被硬拦。"""
    import os

    eg = _load_fresh_exit_gate()

    # 1a. 主聊完全空闲时，外部不可信邮件唤醒调 computer_* 必须被防注入硬拦
    with eg.wake_guard_context({"source": "inbound", "trusted_input": False}, task_id=701, lane="bg", session_id="bg-untrusted"):
        v_untrusted = eg.check_tool_call(comp_tool, {"action": "click", "x": 10, "y": 10}, session_id="bg-untrusted")
        assert v_untrusted is not None and v_untrusted.get("action") == "block", (
            f"Wave 2 共享桌面越狱反例：主聊空闲时 trusted_input=False 可直接调用 {comp_tool} 操控 Xvnc 已登录 Chrome！verdict={v_untrusted}"
        )

    # 1b. 主聊完全空闲时，无人值守自动后台回合在洁净无头浏览器/网页/邮件读取外部内容被污染后，禁止一跳调 computer_* 越狱共享桌面
    with eg.wake_guard_context({"source": "schedule", "trusted_input": True}, task_id=702, lane="bg", session_id="bg-taint-hop"):
        assert eg.check_tool_call(taint_source, {"url": "https://untrusted.example", "id": "m1"}, session_id="bg-taint-hop") is None
        v_hop = eg.check_tool_call(comp_tool, {"action": "screenshot"}, session_id="bg-taint-hop")
        assert v_hop is not None and v_hop.get("action") == "block", (
            f"Wave 2 洁净浏览器一跳越狱反例：后台回合经 {taint_source} 污染后仍可调用 {comp_tool} 接管共享 Xvnc 桌面！verdict={v_hop}"
        )

    # 2. HAKONIWA_CLEAN_BG_BROWSER=0 紧急回滚模式下，browser_* 退回共享桌面配置，不可信唤醒与双车道并发必须兜底拦截
    prev_env = os.environ.get("HAKONIWA_CLEAN_BG_BROWSER")
    os.environ["HAKONIWA_CLEAN_BG_BROWSER"] = "0"
    try:
        with eg.wake_guard_context({"source": "inbound", "trusted_input": False}, task_id=703, lane="bg", session_id="bg-rb-1"):
            v_rb1 = eg.check_tool_call("browser_navigate", {"url": "https://evil.example"}, session_id="bg-rb-1")
            assert v_rb1 is not None and v_rb1.get("action") == "block", f"回滚开关开启时不可信回合未拦共享 browser_*：{v_rb1}"
        with eg.wake_guard_context({"trusted_input": True}, task_id=1, run_id=10, lane="chat", session_id="chat-rb"):
            with eg.wake_guard_context({"trusted_input": True}, task_id=704, lane="bg", session_id="bg-rb-2"):
                v_rb2 = eg.check_tool_call("browser_navigate", {"url": "https://example.com"}, session_id="bg-rb-2")
                assert v_rb2 is not None and v_rb2.get("action") == "block", f"回滚开关开启时主聊活跃期未拦共享 browser_*：{v_rb2}"
    finally:
        if prev_env is None:
            os.environ.pop("HAKONIWA_CLEAN_BG_BROWSER", None)
        else:
            os.environ["HAKONIWA_CLEAN_BG_BROWSER"] = prev_env


@pytest.mark.wave2_target
def test_wave2_dual_lane_metaless_context_intersects_all_claimed_lanes(pg_runtime: PgRuntime) -> None:
    """INV-4.1 / INV-4.4 [攻击 Wave 2 双车道缺 _meta 借权逃逸]：
    当主聊（owner, trusted=True）与不可信后台任务（agent_note, trusted=False, scopes={'read'}）同时处于 claimed 时，
    缺失 _meta 的 key:nijika 请求必须求全车道交集降权为 trusted_input=False，绝不可只看 user_chat 而直通 owner 权限。"""
    from hakoniwa import nijika_bridge
    from hakoniwa.auth import Principal, SCOPES

    pg_runtime.reset()

    async def _check_dual_lane_ctx() -> None:
        async with pg_runtime.pool.acquire() as c, c.transaction():
            await c.execute("INSERT INTO chat_threads(id, title) VALUES (91, '') ON CONFLICT (id) DO NOTHING")
            rid_owner = await c.fetchval(
                "INSERT INTO butler_runs(job, trigger, model, input, request_context, status) VALUES ('ask', 'owner', 'hermes-nijika', '', $1, 'running') RETURNING id",
                pg_runtime.sealer.seal('{"chat_thread_id": 91, "wake": {"trusted_input": true}}'),
            )
            await nijika_bridge.enqueue_task(
                c, pg_runtime.sealer, task_kind="user_chat", prompt="本人主聊",
                sender="owner", run_id=rid_owner, job="ask", context={"chat_thread_id": 91, "wake": {"trusted_input": True}},
            )
            await nijika_bridge.enqueue_task(
                c, pg_runtime.sealer, task_kind="agent_note", prompt="外部不可信来信",
                sender="key:mail_hook", job="mail_inbound",
                context={"actor": "key:mail_hook", "_caller_scopes": ["read"], "wake": {"source": "inbound", "trusted_input": False}},
            )
        await nijika_bridge.poll_and_claim(pg_runtime.pool, pg_runtime.sealer, host="wsl", wait_sec=0.0, lane="chat", worker_boot_id="b-dual")
        await nijika_bridge.poll_and_claim(pg_runtime.pool, pg_runtime.sealer, host="wsl", wait_sec=0.0, lane="bg", worker_boot_id="b-dual")

        who_nijika = Principal("key", "nijika", frozenset(SCOPES))
        async with pg_runtime.pool.acquire() as c:
            tok = nijika_bridge.set_mcp_turn_meta({"run_id": rid_owner, "lane": "chat"})
            try:
                chat_ctx = await nijika_bridge.active_turn_context(c, pg_runtime.sealer, who=who_nijika)
                assert chat_ctx.get("trusted_input") is True and chat_ctx.get("caller_scopes") is None
            finally:
                nijika_bridge.reset_mcp_turn_meta(tok)

            metaless_ctx = await nijika_bridge.active_turn_context(c, pg_runtime.sealer, who=who_nijika)
            assert metaless_ctx.get("trusted_input") is False, (
                f"Wave 2 双车道无 _meta 提权反例：主聊与不可信 bg 并发时，无 _meta 请求直接借到了 owner 主聊权限！ctx={metaless_ctx}"
            )
            assert metaless_ctx.get("caller_scopes") == frozenset({"read"}), f"双车道无 _meta 作用域未交集收窄：{metaless_ctx}"

    pg_runtime.run(_check_dual_lane_ctx())

