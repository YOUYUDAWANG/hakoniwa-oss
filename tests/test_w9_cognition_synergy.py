"""六件事一起走：近期原话、三向行动、bg 单行、C2 撤回、C1 剥离、前缀稳定、批量回读工具还在。

对照的是同一套代码把三个开关全部关上和全部打开。关上时不挂近期块、不装 C1 钩子、检索声明走现役词法。
这是机制协同，不是把现役虹夏换成另一套主脑。
"""

from __future__ import annotations

import importlib.util
from pathlib import Path
from types import SimpleNamespace

from hakoniwa import cognition_recent, cognition_retrieval

ROOT = Path(__file__).resolve().parents[1]
_FORBIDDEN_TOPIC_WORDS = ("发烧", "可可", "暖气", "_TOPIC_CLUSTERS")


def _load_daemon(tag: str):
    spec = importlib.util.spec_from_file_location(tag, ROOT / "deploy" / "runtime" / "nijika_hermes_daemon.py")
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _arm(monkeypatch, on: bool) -> None:
    monkeypatch.setenv("HAKONIWA_COGNITION_COMPACTION_V2", "1" if on else "0")
    monkeypatch.setenv("HAKONIWA_COGNITION_RETRIEVAL_V2", "1" if on else "0")
    monkeypatch.setenv("HAKONIWA_COGNITION_RECENT_BLOCK", "1" if on else "0")


def test_recent_block_default_off_and_three_way_actions():
    assert cognition_recent.decide_recent_lane(7, main_thread=False, env={}) == "off"
    assert cognition_recent.decide_recent_lane(7, main_thread=False, env={"HAKONIWA_COGNITION_RECENT_BLOCK": "1"}) == "side"
    assert cognition_recent.decide_recent_lane(7, main_thread=True, env={"HAKONIWA_COGNITION_RECENT_BLOCK": "1"}) == "off"
    assert cognition_recent.decide_recent_lane(7, main_thread=True, env={"HAKONIWA_COGNITION_RECENT_BLOCK": "7"}) == "main"
    assert cognition_recent.decide_recent_lane(None, main_thread=False, trigger="owner", env={"HAKONIWA_COGNITION_RECENT_BLOCK": "1"}) == "off"
    assert cognition_recent.decide_recent_lane(7, main_thread=False, trigger="schedule", env={"HAKONIWA_COGNITION_RECENT_BLOCK": "1"}) == "off"

    quotes = [
        "过几天再说，先别定。",
        "我得把实验记录补上。",
        "设计稿还没交。",
        "要不要换一条路线，还没定。",
        "别替我把这件事写进待办。",
    ]
    block = cognition_recent.compose_recent_block(
        quotes=quotes,
        jobs=[{"job_id": "run-9", "status": "running", "tool": "hakoniwa_nijika_recall"}],
        portrait_excerpts=["我得把实验记录补上。"],
    )
    assert "【近期】" in block
    assert "过几天 未解析" in block
    assert "我得把实验记录补上" not in block.split("行动", 1)[0]
    assert "- self 我得把实验记录补上。" in block
    assert "waiting_for 设计稿" in block
    assert "open_decision" in block
    assert "- self 别替我" not in block
    assert "WORKING_STATE" not in block
    bg = block.split("bg:", 1)[1]
    assert cognition_recent.token_ceiling("bg:" + bg) < cognition_recent.BG_TOKEN_BUDGET
    source = (ROOT / "hakoniwa" / "cognition_recent.py").read_text(encoding="utf-8")
    for word in _FORBIDDEN_TOPIC_WORDS:
        assert word not in source


def test_switches_do_not_fight_prefix_compaction_or_tool_artifact(monkeypatch):
    daemon = _load_daemon("w9_synergy_daemon")
    blocks = daemon._tb
    hygiene = blocks._sh
    user = "过几天再看，我答应把笔记补上。"
    persisted = blocks.chat_transcript_text(user, {}, [], "owner")
    assert "【近期】" not in persisted and "bg:" not in persisted

    quotes = [user]
    jobs = [{"job_id": "bg1", "status": "completed", "tool": "hakoniwa_digest", "result_brief": "整理完了"}]
    on_block = cognition_recent.compose_recent_block(quotes=quotes, jobs=jobs)
    off_ctx = {"main_thread": False, "chat_thread_id": 4}
    on_ctx = {**off_ctx, "cognition_recent_block": on_block}
    base_turn = "【箱庭本轮资料不会写在这里】常驻笔记保持原样"
    off_turn = blocks.attach_recent_block_to_turn_context(base_turn, off_ctx)
    on_turn = blocks.attach_recent_block_to_turn_context(base_turn, on_ctx)
    assert off_turn == base_turn
    assert on_turn.startswith(base_turn)
    assert "【近期】" in on_turn and "bg:" in on_turn
    assert "【箱庭会话常驻背景】" not in on_turn
    assert persisted == blocks.chat_transcript_text(user, on_ctx, [], "owner")
    assert "WORKING_STATE" not in on_turn

    full_prompt = user + "\n\n【箱庭本轮资料】常驻笔记保持原样"
    body = full_prompt[len(user):]
    prompt_ctx = {
        "standing_notes": [{"key": "pref", "body": "常驻笔记保持原样"}],
        "cognition_recent_block": on_block,
        "chat_thread_id": 4,
        "main_thread": False,
    }
    formatted = daemon.format_turn_prompt(kind="user_chat", job="ask", prompt=body, context=prompt_ctx)
    transcript = blocks.chat_transcript_text(user, prompt_ctx, [], "owner")
    turn_context = blocks.attach_recent_block_to_turn_context(formatted, prompt_ctx)
    assert transcript == user
    assert "【近期】" not in transcript and "【近期】" not in formatted
    assert "cognition_recent_block" not in formatted
    assert "常驻笔记保持原样" in formatted
    assert turn_context.startswith(formatted) and "【近期】" in turn_context[len(formatted):]
    assert formatted.index("常驻笔记保持原样") < turn_context.index("【近期】")

    assert "hakoniwa_tool_artifact" in blocks.TALKER_BASE_TOOLS
    assert "hakoniwa_relayed_consent" in blocks.TALKER_BASE_TOOLS
    assert len(blocks.TALKER_BASE_TOOLS) == 12
    assert "hakoniwa_tool_artifact" in blocks.USER_CHAT_AUTONOMY_RULE
    assert "批量" in blocks.USER_CHAT_AUTONOMY_RULE

    _arm(monkeypatch, False)
    assert hygiene.compaction_v2_enabled() is False
    assert cognition_retrieval.retrieval_v2_enabled() is False
    qual_pack = {
        "observations": ["他说「把笔记补上」。"],
        "om_epoch": 1,
        "items": [{
            "trust": "nijika_hypothesis",
            "ref": "concern:note",
            "completeness": "full",
            "uncertain": True,
            "excerpt": "笔记：还没补",
            "evidence_refs": ["concern:note"],
            "counter_examples": ["本人纠正过"],
            "uncertainty_note": "后台推断挂念",
        }],
        "inner": {"feel": {"text": "还好", "at": "12-06 01:00"}},
    }
    accompany_pack = {"heart_accompany": True, "note": "此轮为情绪吐露而非任务委派：先接住。"}
    off_items = blocks._format_memory_pack_block(qual_pack)
    off_heart = blocks._format_memory_pack_block(accompany_pack)
    assert off_items == (
        "【近期滚动热观察（稳定会话前缀，自然融入认知，不要机械复述）】\n"
        "- 他说「把笔记补上」。\n"
        "【相关记忆参考（需要查原文时调 hakoniwa_nijika_recall）】\n"
        "- 笔记：还没补（你之前的念头，拿不准就直接问他）\n"
        "【你自己的（你的心情、你的看法、你写过的日记）】\n"
        "- [此刻心情｜12-06 01:00]：还好"
    )
    assert off_heart == ""
    off_prompt = daemon.format_turn_prompt(
        kind="user_chat", job="ask", prompt="他说的原话",
        context={"memory_pack": qual_pack, "standing_notes": [{"key": "pref", "body": "常驻笔记保持原样"}]},
    )
    assert "依据=" not in off_prompt and "【陪伴提示】" not in off_prompt
    assert "常驻笔记保持原样" in off_prompt and "笔记：还没补" in off_prompt
    agent = SimpleNamespace(context_compressor=SimpleNamespace(
        _generate_summary=lambda messages: "untouched",
        compress=lambda messages: messages,
    ))
    assert hygiene.install_summary_hygiene_hook(agent) is False
    assert agent.context_compressor._generate_summary.__name__ == "<lambda>"

    _arm(monkeypatch, True)
    assert hygiene.compaction_v2_enabled() is True
    assert cognition_retrieval.retrieval_v2_enabled() is True
    on_items = blocks._format_memory_pack_block(qual_pack)
    on_heart = blocks._format_memory_pack_block(accompany_pack)
    assert "依据=" not in on_items and "反例=" not in on_items and "不确定性=" not in on_items
    assert "你之前的念头，拿不准就直接问他" in on_items and "注意：本人纠正过" in on_items
    assert on_heart == ""
    on_prompt = daemon.format_turn_prompt(
        kind="user_chat", job="ask", prompt="他说的原话",
        context={"memory_pack": qual_pack, "standing_notes": [{"key": "pref", "body": "常驻笔记保持原样"}]},
    )
    assert off_prompt.index("常驻笔记保持原样") == on_prompt.index("常驻笔记保持原样")
    assert "注意：本人纠正过" in on_prompt
    assert hygiene.install_summary_hygiene_hook(agent) is True
    assert agent.context_compressor._generate_summary.__name__ in ("_wrapped_gen", "_inst_wrapped_gen")

    fold = [
        {"role": "user", "content": "周六发表定在下午 14:00", "display_metadata": {"portrait_refs": ["portrait:101"]}},
        {"role": "assistant", "content": "记下了。"},
        {"role": "user", "content": "伴手礼选白釉茶杯", "display_metadata": {"portrait_refs": ["portrait:102"]}},
        {"role": "assistant", "content": "茶杯记下了。"},
    ]
    entries = hygiene.extract_turn_provenance_entries(fold)
    summary = (
        "[CONTEXT COMPACTION — REFERENCE ONLY] Earlier turns were compacted:\n"
        "## Key Decisions\n"
        "- 周六发表定在下午 14:00。\n"
        "- 伴手礼选白釉茶杯。\n\n"
        "--- END OF CONTEXT SUMMARY — respond to the message below, not the summary above ---"
    )
    merged = {
        "role": "user",
        "content": summary,
        "display_metadata": {"compacted_portrait_refs": ["portrait:101", "portrait:102"], "compaction_provenance": entries},
    }
    current = {"role": "user", "content": user}
    captured: list[list[dict]] = []
    compressor = SimpleNamespace(select_context=lambda msgs, **_kw: (captured.append(msgs), msgs)[1])
    runner = SimpleNamespace(context_compressor=compressor)
    with blocks.request_context(
        runner, "",
        withdrawn_portrait_refs=["portrait:102"],
        valid_portrait_refs=["portrait:101"],
        compacted_portrait_refs=["portrait:101", "portrait:102"],
        compaction_provenance=entries,
    ):
        runner.context_compressor.select_context(
            [merged, current],
            conversation_messages=[merged, current],
            incoming_message=current,
            budget_tokens=64000,
        )
    scrubbed = captured[-1][0]["content"]
    assert "14:00" in scrubbed
    assert "白釉茶杯" not in scrubbed
    assert "白釉茶杯" not in on_block
    assert "过几天 未解析" in on_block


def test_w10_recent_block_fixes_retraction_veto_question_and_cancelled_bg():
    """Wave 10 盲评收口：当前问句不抽行动、后句改口清退旧 self、veto 覆盖 open_decision、cancelled 无 withheld=1。"""
    import asyncio

    # 1) 支持 all 与 1,64 混合配置，保持 0 秒级回退
    assert cognition_recent.decide_recent_lane(64, main_thread=True, env={"HAKONIWA_COGNITION_RECENT_BLOCK": "all"}) == "main"
    assert cognition_recent.decide_recent_lane(7, main_thread=False, env={"HAKONIWA_COGNITION_RECENT_BLOCK": "all"}) == "side"
    assert cognition_recent.decide_recent_lane(64, main_thread=True, env={"HAKONIWA_COGNITION_RECENT_BLOCK": "1,64"}) == "main"
    assert cognition_recent.decide_recent_lane(7, main_thread=False, env={"HAKONIWA_COGNITION_RECENT_BLOCK": "1,64"}) == "side"
    assert cognition_recent.decide_recent_lane(64, main_thread=True, env={"HAKONIWA_COGNITION_RECENT_BLOCK": "0"}) == "off"

    # 2) 后句改口撤销旧 self + 同一句带「别帮我记」不落 open_decision
    block = cognition_recent.compose_recent_block(quotes=[
        "我得把这周末去横滨看展的票订了",
        "算了，周末想在家睡懒觉，横滨不去了",
        "下周要不要去小画廊还没决定，对了这些都别帮我记成待办",
    ])
    assert "横滨看展" in block.split("行动", 1)[0]
    assert "- self 我得把这周末去横滨" not in block
    assert "open_decision" not in block
    assert "- self 无" in block

    # 3) attach_recent_block 不把当前问句抽成行动，且无历史无 jobs 时返回空串
    ctx: dict = {}
    out = asyncio.run(cognition_recent.attach_recent_block(
        ctx, lane="main",
        user_text="帮我过一眼我这边哪些在等别人、哪些没定？",
        prior_quotes=["我得把桌边充电线换一根"],
        jobs=[],
    ))
    assert "waiting_for 别人" not in out
    assert "- self 我得把桌边充电线换一根" in out
    empty_ctx: dict = {}
    assert asyncio.run(cognition_recent.attach_recent_block(empty_ctx, lane="main", user_text="今天好冷", prior_quotes=[], jobs=[])) == ""
    assert "cognition_recent_block" not in empty_ctx

    # 4) cancelled 不附带 withheld=1，仅 permission_revoked 附带；jobs_from_live 正确提取 dict 工具名
    bg = cognition_recent.render_bg_line([
        {"job_id": "j1", "status": "cancelled", "tool": "page_fetch"},
        {"job_id": "j2", "status": "permission_revoked", "tool": "mail_read"},
    ])
    assert "j1|cancelled|page_fetch" in bg and "j1|cancelled|page_fetch withheld=1" not in bg
    assert "j2|permission_revoked|mail_read withheld=1" in bg
    live_jobs = cognition_recent.jobs_from_live({99: {"phase": "tool", "active_tool": {"name": "hakoniwa_digest"}}})
    assert live_jobs == [{"job_id": 99, "status": "tool", "tool": "hakoniwa_digest"}]
