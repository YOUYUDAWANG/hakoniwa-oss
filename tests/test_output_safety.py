import pytest
import httpx
from hakoniwa.brain.llm import Config, LLM, public_text, visible_reply


def test_explicit_blocks_and_normal_text():
    assert public_text("<think>private</think>回答") == "回答"
    assert public_text("正文\n<thinking>private</thinking>结论") == "正文\n结论"
    assert public_text("<analysis>draft</analysis>最终答复") == "最终答复"
    assert public_text("Thinking 是这个按钮的名字") == "Thinking 是这个按钮的名字"


def test_code_blocks_with_think_tags_are_never_destroyed():
    """Wave A 回归：回复中含代码示例的 <think>/<analysis> 标签绝不被销毁或标失败；块外未闭合标签与流式一致剥除。"""
    sample = "示例：\n```xml\n<think>unclosed example\n<analysis>demo\n```\n正文保留。"
    assert public_text(sample) == sample
    assert visible_reply(sample) == sample
    inline = "HTML 示例里写了 `<think>` 和 `<analysis>` 标签，不用担心。"
    assert public_text(inline) == inline
    # 块外未闭合标签：最终落库与流式展示一致剥除草稿尾巴
    assert public_text("正文保留\n<think>没闭合的草稿") == "正文保留"
    assert visible_reply("正文保留\n<think>没闭合的草稿", streaming=False) == "正文保留"
    assert public_text("<think>只有未闭合草稿") == ""


def test_streaming_does_not_swallow_normal_english_prefixes():
    """Wave A 回归：流式输出不再把以 t/a/r/l 开头的正常英文回复吞成空串。"""
    for prefix in ("T", "Th", "The ", "Actually, it works.", "React renders fast.", "Let's check the logs."):
        assert visible_reply(prefix, streaming=True) == prefix.strip()
    assert visible_reply("<think>drafting...", streaming=True) == ""
    assert visible_reply("<think>done</think>你好", streaming=True) == "你好"


@pytest.mark.asyncio
async def test_separate_reasoning_fields_and_tools_preserved():
    def handler(req):
        return httpx.Response(200, json={
            "choices": [{
                "message": {
                    "reasoning_content": "private",
                    "content": [{"type": "thinking", "text": "private"}, {"type": "text", "text": "回答"}],
                    "tool_calls": [{"id": "1", "function": {"name": "lookup", "arguments": '{"q":"valid"}'}}],
                },
                "finish_reason": "tool_calls",
            }]
        })
    client = LLM(Config("openai", "https://test", "test", "m", "m", True), transport=httpx.MockTransport(handler))
    try:
        r = await client.chat("m", "system", [], [])
        assert r.text == "回答" and r.tool_calls[0].args == {"q": "valid"}
        assert "private" not in str(r.raw_assistant)
    finally:
        await client.aclose()


def test_public_reply_preserves_text_without_jargon_censorship():
    from hakoniwa import nijika_bridge
    raw = "我查了 butler_runs #88 和 commit a1b2c3d4，已经修好啦。"
    assert nijika_bridge.public_reply(raw) == raw


def test_public_boundary_keeps_delimited_answers_and_ordinary_text():
    assert visible_reply("<think>hidden</think>好呀") == "好呀"
    assert visible_reply("这首歌叫 Thought。") == "这首歌叫 Thought。"
    assert visible_reply("我想和你聊聊。", streaming=True) == "我想和你聊聊。"


def test_visible_reply_strips_raw_tool_and_dsml_markup_outside_code_blocks():
    from hakoniwa.brain.llm import inspect_and_clean_reply
    # V6 + V7 回归：覆盖双全角竖线 DSML、随机后缀、命名空间前缀与孤立 </assistant><tool_result>，同时保护代码块
    dsml_paired = '先说结论。\n<｜DSML｜function_calls><｜DSML｜invoke name="terminal">ls</｜DSML｜invoke></｜DSML｜function_calls>\n没有连终端。'
    assert visible_reply(dsml_paired) == "先说结论。\n\n没有连终端。"
    assert visible_reply('正文保留\n<｜｜DSML｜｜ calls><｜｜DSML｜｜ invoke name="terminal">ls') == "正文保留"
    assert visible_reply("先看这里<tool_call><function=Bash>ls</function></tool_call>，收尾。") == "先看这里，收尾。"
    assert visible_reply('正常句<tool_call_24b82c79><function=terminal>ls</function></tool_call_24b82c79>结束。') == "正常句结束。"
    assert visible_reply('正常句<seed:tool_call><function name="Shell">ls</function></seed:tool_call>结束。') == "正常句结束。"
    assert visible_reply("说明情况。</assistant><tool_result>Error: Command failed to spawn: Aborted</tool_result>") == "说明情况。"
    assert visible_reply("保留前文<tool_result>raw</tool_result>与后文") == "保留前文与后文"
    assert visible_reply("保留<tool_result>单边残片") == "保留单边残片"
    assert visible_reply("<thought>内部想法</thought><function_call><tool>terminal</tool></function_call>本轮未接工具。") == "本轮未接工具。"
    assert visible_reply("正在想<tool_c", streaming=True) == "正在想"
    assert visible_reply("正在想<｜｜DSML", streaming=True) == "正在想"
    assert visible_reply("正在想</assistant", streaming=True) == "正在想"
    fenced = "示例：\n```xml\n<tool_call_24b82c79><function=Bash>ls</function></tool_call_24b82c79>\n<｜｜DSML｜｜function_calls></｜｜DSML｜｜function_calls>\n<seed:tool_call></seed:tool_call>\n```\n保留。"
    assert visible_reply(fenced) == fenced
    # inspect_and_clean_reply 可观测异常标记：绝不用清洗掩盖裸协议泄漏或被洗空
    cleaned, anom = inspect_and_clean_reply("<tool_call>repl<arg_key>code</arg_key></tool_call>", finish="stop")
    assert cleaned == "" and "raw_tool_markup" in anom and "stripped_to_empty" in anom
    cleaned2, anom2 = inspect_and_clean_reply("<think>draft</think>截断正文", finish="length")
    assert cleaned2 == "截断正文" and "raw_think_markup" in anom2 and "truncated_length" in anom2


@pytest.mark.asyncio
async def test_llm_chat_records_raw_anomalies_and_logs_warning(monkeypatch):
    from hakoniwa.brain import llm as llm_mod
    warnings: list[str] = []
    orig_warn = llm_mod.log.warning
    monkeypatch.setattr(llm_mod.log, "warning", lambda msg, *a, **kw: (warnings.append(msg % a if a else str(msg)), orig_warn(msg, *a, **kw)))

    def handler(_req):
        return httpx.Response(200, json={
            "choices": [{
                "message": {"role": "assistant", "content": '答复开头。<seed:tool_call><function name="Shell">ls</function></seed:tool_call>'},
                "finish_reason": "stop",
            }],
            "usage": {"prompt_tokens": 10, "completion_tokens": 20},
        })
    client = LLM(Config("openai", "https://test", "test", "m", "m", True), transport=httpx.MockTransport(handler))
    try:
        reply = await client.chat("m", "sys", [{"role": "user", "content": "hi"}], [])
        assert reply.text == "答复开头。"
        assert reply.raw_anomalies == ("raw_tool_markup",)
        assert any("模型原始回复含协议异常" in w and "raw_tool_markup" in w for w in warnings)
    finally:
        await client.aclose()
