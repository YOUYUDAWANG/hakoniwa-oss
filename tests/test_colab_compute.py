"""colab 的 compute 派活：采纳过的一件活 → 开机、干活、关机、交报告。

2026-11-18 之前能力表里这种方式登记着「可用」，但没有任何地方真的去开机（中台没有接单规则，启动函数没人调）。
这里守的是不花冤枉算力的那几条：不该开的在开机前拒掉；开了以后不管成没成都关机；关机没确认时兜底关机留着。
不连数据库：用到库的两处（这只手能不能派、余额够不够）用一个假连接顶上。
"""

from __future__ import annotations

import json
from decimal import Decimal

import httpx
import pytest

from hakoniwa import hands

DETAIL = "项目：箱庭\n要做的事：\n{task}\n\n交给：Colab（compute：通过 H3 启动器拉起 Colab GPU，最长 120 分钟）\n怎么算做完：开过并且关了"
MODES = [{"mode": "check", "hub": "colab-check", "level": "auto", "desc": ""}, {"mode": "compute", "hub": "colab-compute", "level": "ask", "desc": ""}]


class FakeConn:
    def __init__(self, cu: str = "500", enabled: bool = True):
        self.cu, self.enabled = cu, enabled

    async def fetchrow(self, sql, *args):
        return {"id": "colab", "name": "Colab", "kind": "compute", "host": "", "good_at": "", "modes": json.dumps(MODES),
                "quota": "colab", "enabled": self.enabled, "note": "" if self.enabled else "没接好"}

    async def fetch(self, sql, *args):
        from datetime import datetime, timezone
        return [{"auto_key": "colab:acct-a", "name": "acct-a", "remaining": Decimal(self.cu), "checked_at": datetime.now(timezone.utc), "auto_error": ""}]


class Rig:
    """假的启动器：记下每条命令；假的兜底关机：记下有没有被撤掉。"""

    def __init__(self, tmp_path, *, status=None, up_rc=0, down_rc=0, still_assigned=0):
        self.home = tmp_path / "colab-h3"
        (self.home / "workflows").mkdir(parents=True)
        self.bin = str(self.home / "h3ctl")
        self.status = status or {"comfy_tunnel": {"online": False}, "active_runtime": {}}
        self.up_rc, self.down_rc, self.still_assigned = up_rc, down_rc, still_assigned
        self.calls: list[list[str]] = []
        self.guard_after: float | None = None
        self.guard_cancelled = False
        self.slept: list[float] = []

    async def runner(self, argv, timeout):
        self.calls.append(argv[1:])
        if argv[1] == "status":
            return 0, json.dumps(self.status), ""
        if argv[1] == "up":
            return self.up_rc, "", "boom" if self.up_rc else ""
        if argv[1] == "usage":     # 账号上还占不占机器：关机到底成没成以它为准
            return 0, json.dumps({"accounts": [{"account": "acct-a", "assignments": self.still_assigned, "sessions": [], "error": None}]}), ""
        return self.down_rc, "", ""

    def guard(self, exe, session, after):
        self.guard_after = after
        return lambda: setattr(self, "guard_cancelled", True)

    async def sleep(self, seconds):
        self.slept.append(seconds)

    def verbs(self):
        return [c[0] for c in self.calls if c[0] != "usage"]

    async def run(self, task, conn=None, **kw):
        return await hands.run_colab_dispatch(conn or FakeConn(), DETAIL.format(task=task), run_id="dispatch-9-abc", runner=self.runner,
                                              guard=self.guard, h3ctl_bin=self.bin, sleep=self.sleep, **kw)


def test_task_text_is_read_from_the_task_section_only():
    spec = hands.parse_colab_task(DETAIL.format(task="把 Colab 开 45 分钟，用 l4，我要调一下工作流"))
    assert (spec["minutes"], spec["gpu"], spec["workflow"]) == (45, "L4", None)
    # 「交给」那一行里的「120 分钟」不算；什么都没写就是默认
    assert hands.parse_colab_task(DETAIL.format(task="开一下 Colab"))["minutes"] == hands.COLAB_HOLD_DEFAULT_MINUTES
    assert hands.parse_colab_task(DETAIL.format(task="开 1.5 小时"))["minutes"] == 90
    assert hands.parse_colab_task(DETAIL.format(task="开 600 分钟"))["minutes"] == hands.COLAB_HOLD_MAX_MINUTES
    assert hands.parse_colab_task(DETAIL.format(task="开 1 分钟"))["minutes"] == hands.COLAB_HOLD_MIN_MINUTES
    wf = hands.parse_colab_task(DETAIL.format(task="跑一下 工作流：Loop_2K.json，出一段循环动画"))
    assert wf["workflow"] == "Loop_2K.json" and wf["gpu"] == "G4"
    assert hands.parse_colab_task(DETAIL.format(task="工作流：../../etc/x.json"))["workflow"] is None   # 只认文件名，不认路径


@pytest.mark.asyncio
async def test_hold_opens_waits_and_always_shuts_down(tmp_path):
    rig = Rig(tmp_path)
    res = await rig.run("开 20 分钟")
    assert rig.verbs() == ["status", "up", "down"]
    assert rig.calls[1][1:] == ["-a", "acct-a", "-g", "G4", "-s", "h3", "-p", "fast"]
    assert "--force" in rig.calls[2]
    assert rig.slept == [20 * 60.0] and res["ok"] and not res["timed_out"]
    assert rig.guard_cancelled and rig.guard_after > 20 * 60          # 兜底关机定在正常收工之后，收工后撤掉
    text = hands.colab_report(res)
    assert text.splitlines()[0] == "结论：Colab 开了 20 分钟，已经关机。" and "acct-a" in text


@pytest.mark.asyncio
async def test_refuses_before_spending_anything(tmp_path):
    rig = Rig(tmp_path)
    with pytest.raises(hands.ColabBudgetError):          # 余额不到 50 CU
        await rig.run("开 20 分钟", conn=FakeConn(cu="12"))
    assert "up" not in rig.verbs() and rig.guard_cancelled

    rig = Rig(tmp_path / "b")
    with pytest.raises(hands.ColabLaunchError, match="没有叫 nope.json"):
        await rig.run("工作流：nope.json")
    assert rig.calls == [] and rig.guard_after is None    # 连状态都不用查

    rig = Rig(tmp_path / "c", status={"comfy_tunnel": {"online": True}, "active_runtime": {"account": "acct-b"}})
    with pytest.raises(hands.ColabLaunchError, match="已经有一台"):
        await rig.run("开 20 分钟")
    assert rig.verbs() == ["status"]                      # 不开，也不去关别人开的那台

    rig = Rig(tmp_path / "d")
    with pytest.raises(hands.ColabLaunchError, match="没接好"):
        await rig.run("开 20 分钟", conn=FakeConn(enabled=False))
    assert "up" not in rig.verbs()


@pytest.mark.asyncio
async def test_failed_start_still_shuts_down(tmp_path):
    """开到一半失败时机器可能已经分到了：照样关。关机也没成的话兜底关机不能撤。"""
    rig = Rig(tmp_path, up_rc=1)
    with pytest.raises(hands.ColabLaunchError, match="启动失败"):
        await rig.run("开 20 分钟")
    assert rig.verbs() == ["status", "up", "down"] and rig.guard_cancelled

    rig = Rig(tmp_path / "b", up_rc=1, down_rc=1)
    with pytest.raises(hands.ColabTeardownError):
        await rig.run("开 20 分钟")
    assert rig.verbs() == ["status", "up", "down"] and not rig.guard_cancelled


@pytest.mark.asyncio
async def test_shutdown_not_confirmed_keeps_the_guard_and_says_so(tmp_path):
    rig = Rig(tmp_path, down_rc=1)
    res = await rig.run("开 20 分钟")
    assert not res["ok"] and not rig.guard_cancelled
    assert "关机没确认成功" in hands.colab_report(res).splitlines()[0]


@pytest.mark.asyncio
async def test_workflow_is_submitted_and_results_are_saved(tmp_path):
    rig = Rig(tmp_path)
    wf = {"1": {"class_type": "KSampler", "inputs": {}}}
    (rig.home / "workflows" / "loop.json").write_text(json.dumps(wf))
    seen: dict = {"polls": 0}

    def fake_ui(req: httpx.Request) -> httpx.Response:
        if req.url.path == "/prompt":
            seen["prompt"] = json.loads(req.content)["prompt"]
            return httpx.Response(200, json={"prompt_id": "p1"})
        if req.url.path == "/history/p1":
            seen["polls"] += 1
            if seen["polls"] < 2:
                return httpx.Response(200, json={})
            return httpx.Response(200, json={"p1": {"status": {"status_str": "success", "completed": True}, "outputs": {
                "9": {"gifs": [{"filename": "loop 0001(最终).mp4", "subfolder": "", "type": "output"}],
                      "images": [{"filename": "preview.png", "subfolder": "", "type": "temp"}]}}}})
        if req.url.path == "/view":
            assert req.url.params["filename"] == "loop 0001(最终).mp4"     # 取的时候用原名
            return httpx.Response(200, content=b"x" * 2048)
        return httpx.Response(404)

    res = await rig.run("跑 工作流：loop.json", transport=httpx.MockTransport(fake_ui))
    assert seen["prompt"] == wf and rig.verbs() == ["status", "up", "down"] and res["ok"]
    saved = rig.home / "outputs" / "dispatch-9-abc" / "loop_0001____.mp4"       # 存的时候改成地址里能直接用的名字
    assert saved.read_bytes() == b"x" * 2048
    url = "/api/compute/outputs/dispatch-9-abc/loop_0001____.mp4"
    assert res["result"]["files"] == [{"name": "loop_0001____.mp4", "bytes": 2048, "url": url}]      # 临时预览图不算结果
    text = hands.colab_report(res)
    assert "出了 1 个文件，已经关机" in text.splitlines()[0]
    assert f"[loop_0001____.mp4]({url})" in text      # 报告里带能点开的地址
    from hakoniwa import compute_outputs
    assert compute_outputs.resolve(rig.home / "outputs", "dispatch-9-abc", "loop_0001____.mp4") == saved.resolve()


@pytest.mark.asyncio
async def test_workflow_error_shuts_down_and_reports_the_reason(tmp_path):
    rig = Rig(tmp_path)
    (rig.home / "workflows" / "loop.json").write_text(json.dumps({"1": {"class_type": "X", "inputs": {}}}))

    def fake_ui(req: httpx.Request) -> httpx.Response:
        if req.url.path == "/prompt":
            return httpx.Response(200, json={"prompt_id": "p1"})
        return httpx.Response(200, json={"p1": {"status": {"status_str": "error", "messages": [["execution_error", {"exception_message": "显存不够"}]]}}})

    with pytest.raises(hands.ColabLaunchError, match="显存不够"):
        await rig.run("工作流：loop.json", transport=httpx.MockTransport(fake_ui))
    assert rig.verbs() == ["status", "up", "down"] and rig.guard_cancelled

    (rig.home / "workflows" / "ui.json").write_text(json.dumps({"nodes": [], "links": []}))
    with pytest.raises(hands.ColabLaunchError, match="不是能直接提交的格式"):
        await rig.run("工作流：ui.json")


@pytest.mark.asyncio
async def test_dry_run_checks_without_starting(tmp_path):
    rig = Rig(tmp_path)
    out = await rig.run("开 20 分钟，T4", dry_run=True)
    assert out["dry_run"] and out["mode_ok"] and out["budget"]["ok"] and out["spec"]["gpu"] == "T4"
    assert rig.verbs() == ["status"] and rig.guard_after is None


@pytest.mark.asyncio
async def test_shutdown_command_succeeding_is_not_proof(tmp_path):
    """2026-11-18 真机验收时发现：启动器的关机命令不看停机成没成，总是返回成功。
    账号上还占着机器时不能报「已经关机」，兜底关机也不能撤。"""
    rig = Rig(tmp_path, still_assigned=1)
    res = await rig.run("开 20 分钟")
    assert rig.verbs() == ["status", "up", "down"] and [c[0] for c in rig.calls].count("usage") == 2    # 等一会儿又看了一次
    assert not res["ok"] and not res["teardown_ok"] and not rig.guard_cancelled
    assert "关机没确认成功" in hands.colab_report(res).splitlines()[0]

    rig = Rig(tmp_path / "b", up_rc=1, still_assigned=1)      # 开机失败、关机命令说成功，机器其实还占着
    with pytest.raises(hands.ColabTeardownError, match="还占着机器"):
        await rig.run("开 20 分钟")
    assert not rig.guard_cancelled


@pytest.mark.asyncio
async def test_workflow_inputs_are_uploaded_and_staging_is_waited_for(tmp_path):
    """新开的机器上没有工作流点名的输入图，模型也还在后台往下拉：图由这边带过去；只因为文件还不在被拒收时过一会儿再交。"""
    rig = Rig(tmp_path)
    wf = {"5": {"class_type": "LoadImage", "inputs": {"image": "scene.webp"}}, "9": {"class_type": "LoraLoaderModelOnly", "inputs": {"lora_name": "motion.safetensors"}}}
    (rig.home / "workflows" / "loop.json").write_text(json.dumps(wf))
    (rig.home / "inputs").mkdir()
    (rig.home / "inputs" / "scene.webp").write_bytes(b"img-bytes")
    seen = {"order": [], "prompts": 0}

    def fake_ui(req: httpx.Request) -> httpx.Response:
        seen["order"].append(req.url.path)
        if req.url.path == "/upload/image":
            assert b"img-bytes" in req.content and b'filename="scene.webp"' in req.content
            return httpx.Response(200, json={"name": "scene.webp"})
        if req.url.path == "/prompt":
            seen["prompts"] += 1
            if seen["prompts"] < 3:      # 头两次：点名的文件还没拉下来
                return httpx.Response(400, json={"error": {"type": "prompt_outputs_failed_validation", "message": "x"}, "node_errors": {
                    "9": {"class_type": "LoraLoaderModelOnly", "errors": [{"type": "value_not_in_list", "details": "lora_name: 'motion.safetensors' not in ['a', 'b']"}]}}})
            return httpx.Response(200, json={"prompt_id": "p1"})
        return httpx.Response(200, json={"p1": {"status": {"status_str": "success", "completed": True}, "outputs": {}}})

    res = await rig.run("工作流：loop.json", transport=httpx.MockTransport(fake_ui))
    assert seen["order"][:2] == ["/upload/image", "/prompt"] and seen["prompts"] == 3
    assert rig.slept == [30.0, 30.0] and res["ok"] and res["result"]["uploaded"] == ["scene.webp"]

    def broken(req: httpx.Request) -> httpx.Response:       # 节点不认识：等也没用，马上报，不烧着机器干等
        if req.url.path == "/upload/image":
            return httpx.Response(200, json={})
        return httpx.Response(400, json={"error": {"type": "invalid_prompt", "message": "Cannot execute because node Foo does not exist."}, "node_errors": {}})

    rig2 = Rig(tmp_path / "b")
    (rig2.home / "workflows" / "loop.json").write_text(json.dumps(wf))
    with pytest.raises(hands.ColabLaunchError, match="node Foo does not exist"):
        await rig2.run("工作流：loop.json", transport=httpx.MockTransport(broken))
    assert rig2.slept == [] and rig2.verbs() == ["status", "up", "down"]

    def never(req: httpx.Request) -> httpx.Response:        # 一直缺文件：等到上限就报，报的是缺哪个
        return httpx.Response(400, json={"node_errors": {"9": {"class_type": "LoraLoaderModelOnly", "errors": [
            {"type": "value_not_in_list", "details": "lora_name: 'motion.safetensors' not in ['a']"}]}}})

    rig3 = Rig(tmp_path / "c")
    (rig3.home / "workflows" / "loop.json").write_text(json.dumps(wf))
    with pytest.raises(hands.ColabLaunchError, match="motion.safetensors.*文件不在"):
        await rig3.run("工作流：loop.json", transport=httpx.MockTransport(never))
    assert sum(rig3.slept) == hands.COLAB_STAGING_WAIT_SECONDS
