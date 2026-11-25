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
