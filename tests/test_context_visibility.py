"""回归：上下文包中「他是谁、此刻在干嘛」排在最前面（repeat_guard 已在 2026-11-23 阶段 2 彻底移除）。"""

from hakoniwa import nijika_mcp


def test_who_he_is_and_what_he_is_doing_now_come_first_in_her_context():
    first = nijika_mcp.CONTEXT_FIRST
    assert first[:2] == ("ok", "today")
    assert first.index("insight_sketch") < first.index("portrait") < first.index("rhythm") < first.index("recordings")
    assert first.index("recordings") < first.index("mail_todos") < first.index("heart_concerns")
