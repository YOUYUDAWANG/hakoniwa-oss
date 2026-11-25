"""同一件事只起一个名字（hakoniwa/words.py）。

2026-11-12 盘点：编程手的名字三张表、交付状态四张表、几个决定两套词，同一只手一处叫「Codex」一处叫「Codex CLI」
一处叫「Codex 验证手」，同一个状态一处写「等你点合并上线」一处写「等你点头」。这里守住：只有一张表，页面用的那份是
从它生成的，页面和后端别处不再自己写一份。"""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

from hakoniwa import living_desk, t3_dispatch, words

ROOT = Path(__file__).resolve().parents[1]
STATIC = ROOT / "hakoniwa" / "static"


def test_page_copy_of_the_table_is_generated_from_the_backend_one():
    assert (STATIC / "words.js").read_text(encoding="utf-8") == words.render_js(), (
        "static/words.js 和 hakoniwa/words.py 对不上：改了 words.py 以后跑 python -m hakoniwa.words > hakoniwa/static/words.js")


def test_backend_modules_read_names_and_states_from_the_one_table():
    assert set(words.HAND_ALIASES.values()) <= set(words.HAND_LABELS)
    assert t3_dispatch.AWAITING_STATES == {k for k, v in words.DELIVERABLE_STATES.items() if v.awaiting}
    for gone in ("HANDOFF_STATE_WORDS", "HANDOFF_STATE_SHORT", "HANDOFF_STATE_FACT"):
        assert not hasattr(living_desk, gone), gone


def test_one_hand_has_one_name_however_it_is_written():
    for raw in ("codex", "codex-cli", "Codex", "key:codex-cli", "codex-cli-0.9"):
        assert words.hand_label(raw) == "Codex", raw
    assert words.hand_label("cursor-agent(grok-4.7-xhigh)") == words.hand_label("cursor") == "Cursor · Grok 4.7"
    assert words.hand_label("grok build") == "Grok Build" and words.hand_label("antigravity") == "Antigravity"
    assert words.hand_label("") == "" and words.hand_label("没见过的手") == "没见过的手"   # 认不出就照原样，不编


def test_every_state_says_whether_it_waits_for_the_user_and_whether_it_is_over():
    awaiting = {k for k, v in words.DELIVERABLE_STATES.items() if v.awaiting}
    assert awaiting == {"ready", "ready_unreviewed", "needs_fix", "conflict_blocked", "failed"}
    # 已上线、撤回了、不要了的算了结，不再当成「交回来等你看」的
    assert words.OPEN_STATES == set(words.DELIVERABLE_STATES) - {"deployed", "reverted", "discarded"}
    for state, w in words.DELIVERABLE_STATES.items():
        assert w.label and w.short and len(w.short) <= 6, state
        assert "合并" not in w.label and "分支" not in w.label, state   # 给用户看的话不用这类词
    assert words.state_words("没见过的状态").label == "没见过的状态"


def test_pages_do_not_keep_their_own_copies():
    space_api = (STATIC / "space" / "space-api.js").read_text(encoding="utf-8")
    drawer = (STATIC / "space" / "workshop-drawer.js").read_text(encoding="utf-8")
    preview = (STATIC / "views" / "os-preview-win.js").read_text(encoding="utf-8")
    curtain = (STATIC / "views" / "curtain-words.js").read_text(encoding="utf-8")
    for name, src in (("space-api.js", space_api), ("workshop-drawer.js", drawer), ("os-preview-win.js", preview)):
        assert "from '../words.js'" in src, f"{name} 没有从统一的表拿字"
    # 页面代码里不再写手的名字（新空间的 space-api.js 末尾有一段演示数据，不算）
    for name, src in (("workshop-drawer.js", drawer), ("os-preview-win.js", preview), ("curtain-words.js", curtain)):
        for label in set(words.HAND_LABELS.values()) | {"Codex CLI", "Codex 验证手"}:
            assert f"'{label}'" not in src, f"{name} 里又写了一份手的名字：{label}"
    assert "const HAND_LABELS" not in space_api and "function stateLabelOf" not in space_api
    assert "CODER_HAND_LABELS" not in preview
    # 几个决定的按钮：从表里拿，不再有「合并上线 / 退回重改 / 丢弃分支」
    for name, src in (("workshop-drawer.js", drawer), ("os-preview-win.js", preview)):
        for key in ("merge", "revise", "discard"):
            assert f"DELIVERABLE_ACTIONS.{key}" in src, f"{name} 的「{words.DELIVERABLE_ACTIONS[key]}」没有从表里拿"
        body = src.split("\n\n", 1)[1]
        for old in ("合并上线", "退回重改", "丢弃分支"):
            assert old not in body, f"{name} 里还有旧说法：{old}"


def test_page_helpers_follow_the_same_rules_as_the_backend():
    if shutil.which("node") is None:
        pytest.skip("要本机的 node")
    samples = ["codex", "Codex", "key:codex-cli", "cursor-agent(grok-4.7-xhigh)", "grok build", "agy", "claude-code", "", "没见过的手"]
    script = (
        f"import {{ handLabel, stateWords }} from {json.dumps((STATIC / 'words.js').as_uri())};"
        f"console.log(JSON.stringify({{hands: {json.dumps(samples, ensure_ascii=False)}.map(handLabel),"
        "short: ['ready','deployed','没见过的状态'].map((s) => stateWords(s).short)}))"
    )
    r = subprocess.run(["node", "--input-type=module", "-e", script], capture_output=True, text=True, timeout=30)
    assert r.returncode == 0, r.stderr
    got = json.loads(r.stdout)
    assert got["hands"] == [words.hand_label(s) for s in samples]
    assert got["short"] == [words.state_words(s).short for s in ("ready", "deployed", "没见过的状态")]


def test_checks_and_review_are_said_the_same_way_on_both_sides():
    """「检查 / 测试 / 测试门禁」「另一只手 / Codex」：同一件事原来几种说法（2026-11-12 agy 验收）。"""
    assert words.checks_words(45) == "45 项检查通过" and words.checks_words(3, 2) == "2 项检查没过" and words.checks_words(0) == "没有检查记录"
    assert words.review_words("pass", "codex") == ("Codex 复查通过", "Codex")
    assert words.review_words("revise", "cursor-agent(grok-4.7-xhigh)")[0] == "Cursor · Grok 4.7 复查后要求修改"
    # 没有真的复查过时不报名字：存的是「最后试过的那只手」
    assert words.review_words("timeout", "agy") == ("复查超时了，过一会再试", "")
    assert words.review_words("unavailable", "cursor") == ("复查手暂时没接上，过一会再试", "")
    assert words.review_words("quota_skipped", "codex") == ("复查手的额度用完了", "")
    assert words.review_words("", "codex") == ("没有人复查过", "")
    if shutil.which("node") is None:
        pytest.skip("要本机的 node")
    cases = [["pass", "codex"], ["revise", "agy"], ["timeout", "agy"], ["unavailable", "cursor"], ["quota_skipped", "codex"], ["unreviewed", "codex"], ["weird", ""]]
    script = (
        f"import {{ checksWords, reviewWords }} from {json.dumps((STATIC / 'words.js').as_uri())};"
        f"console.log(JSON.stringify({{review: {json.dumps(cases)}.map(([v, r]) => reviewWords(v, r)),"
        "checks: [[45, 0], [3, 2], [0, 0]].map(([p, f]) => checksWords(p, f))}))"
    )
    r = subprocess.run(["node", "--input-type=module", "-e", script], capture_output=True, text=True, timeout=30)
    assert r.returncode == 0, r.stderr
    got = json.loads(r.stdout)
    assert got["review"] == [list(words.review_words(v, rv)) for v, rv in cases]
    assert got["checks"] == [words.checks_words(45), words.checks_words(3, 2), words.checks_words(0)]
    # 检查计数统一用这张表，不再各写「通过 N 项测试」「N 项通过 · 0 跳过」
    for name in ("views/os-preview-win.js", "space/workshop-drawer.js"):
        src = (STATIC / name).read_text(encoding="utf-8")
        assert "checksWords(" in src and "项测试" not in src and "项通过 ·" not in src, name


def test_each_step_has_both_ways_of_saying_it_and_pages_share_them():
    """进度步骤原来两处各写各的：旧桌面的进度条「测试过了：117 条通过」「正在写代码」，新空间的抽屉
    「跑检查：117 项通过」「开始改」。现在一张表里并排两句，用同一个词、只差时态：now（现在在做什么）、log（做过什么）。
    agy 验收指出过两点：手的名字两边各漏一半；两句话不同根。"""
    for key, w in words.RUN_STEP_WORDS.items():
        assert set(w) == {"now", "log"} and w["now"] and w["log"], key
        assert "测试" not in w["now"] + w["log"] and "门禁" not in w["now"] + w["log"], key   # 统一叫检查
    # 同根：谁在做，两句都写名字；结果类的步骤两句是同一句话
    for key in ("cloning", "coding"):
        assert "{hand}" in words.RUN_STEP_WORDS[key]["now"] and "{hand}" in words.RUN_STEP_WORDS[key]["log"], key
    assert "{reviewer}" in words.RUN_STEP_WORDS["review"]["now"] and "{reviewer}" in words.RUN_STEP_WORDS["review"]["log"]
    assert "改代码" in words.RUN_STEP_WORDS["coding"]["now"] and "改代码" in words.RUN_STEP_WORDS["coding"]["log"]
    assert "交回来了" in words.RUN_STEP_WORDS["completed"]["now"] and "交回来了" in words.RUN_STEP_WORDS["completed"]["log"]
    for key in ("test_gate_pass", "test_gate_fail", "review_missed", "review_done", "failed"):
        assert words.RUN_STEP_WORDS[key]["now"].rstrip("。") == words.RUN_STEP_WORDS[key]["log"], key
    curtain = (STATIC / "views" / "curtain-words.js").read_text(encoding="utf-8")
    drawer = (STATIC / "space" / "workshop-drawer.js").read_text(encoding="utf-8")
    assert "describeRunStep(" in curtain and "describeRunStep(" in drawer
    for own in ("正在写代码", "正在改代码", "正在跑测试", "开始改", "检查过了：", "交回来了"):   # 两边都不再自己写步骤的句子
        assert own not in curtain.split("\n\n", 1)[1] and own not in drawer, own
    if shutil.which("node") is None:
        pytest.skip("要本机的 node")
    script = (
        f"import {{ describeRunStep }} from {json.dumps((STATIC / 'words.js').as_uri())};"
        "const r = (ev, o) => describeRunStep(ev, o);"
        "console.log(JSON.stringify(["
        "r({step:'coding', detail:{round:2}}, {hand:'Grok Build'}),"
        "r({step:'test_gate', detail:{passed:117, failed:0}}),"
        "r({step:'review'}, {reviewer:'Codex'}),"
        "r({step:'review', detail:{verdict:'unavailable', reviewer:'cursor-agent(grok-4.7-xhigh)'}}),"
        "r({step:'review', detail:{verdict:'revise', reviewer:'cursor-agent(grok-4.7-xhigh)'}}),"
        "r({step:'preview_slot_ready'}, {previewLive:false}),"
        "r({step:'failed', status:'failed', detail:{}}),"
        "r({step:'没见过的一步'}, {hand:'Codex'}),"
        "r({step:'cloning'}, {hand:'Claude Code', again:true}),"
        "]))"
    )
    r = subprocess.run(["node", "--input-type=module", "-e", script], capture_output=True, text=True, timeout=30)
    assert r.returncode == 0, r.stderr
    coding, gate, ask, missed, revise, closed, failed, unknown, again = json.loads(r.stdout)
    assert (coding["now"], coding["log"]) == ("Grok Build 正在改代码（第 2 轮）。", "Grok Build 开始改代码（第 2 轮）")
    assert (gate["now"], gate["log"]) == ("检查过了：117 项通过。", "检查过了：117 项通过")
    assert (ask["now"], ask["log"]) == ("正在请 Codex 复查。", "请 Codex 复查")
    # 没人接住复查：两句都不报最后试过的那只手的名字
    assert "暂时没接上" in missed["now"] and "暂时没接上" in missed["log"] and "ursor" not in missed["now"] + missed["log"]
    assert "额度" not in missed["now"] + missed["log"]
    # 复查要求修改：这就是为什么会有下一轮，步骤记录里要看得到
    assert revise["log"] == words.review_words("revise", "cursor")[0] == "Cursor · Grok 4.7 复查后要求修改"
    assert closed["log"] == "当时开过预览，现在已经关了" and closed["tone"] == "done"
    assert failed["tone"] == "failed" and failed["pill"] == "没跑成" and "没有留下原因" in failed["now"]
    assert unknown["log"] == "没见过的一步"   # 认不出的步骤照原样，不编
    assert again["log"] == "Claude Code 又开了副本重做（没记下为什么）"   # 不知道原因就说不知道
