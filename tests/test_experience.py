"""Read-only investigation and conservative display classification."""

from hakoniwa import trajectory
from hakoniwa.chat_bridge_runtime import clean_chat_input


def test_area_matching_does_not_treat_project_names_as_people():
    assert trajectory.normalize_area("人") == "关系与联结"
    assert trajectory.normalize_area("合伙人") == "关系与联结"
    assert trajectory.normalize_area("人生", "未归类") == "未归类"
    assert trajectory.normalize_area("个人资源", "未归类") == "未归类"
    assert trajectory.normalize_area("科研", "未归类") == "学习与成长"


def test_clean_chat_input_parses_gap_prompt():
    gap_prompt = (
        "你刚才主动向我确认（人脉缺口）：「示例联系人还没有记录关系类型或认识背景，方便跟我说一句吗？」。\n"
        "我的回答是：「他是示例公司包装的合伙人，每两周联系一次」。\n"
        "请立刻按我的回答，用 record 把对应信息整理归档进「人生」。"
    )
    cleaned = clean_chat_input(gap_prompt, "ask")
    assert cleaned["display_input"] == "他是示例公司包装的合伙人，每两周联系一次"
    assert "示例联系人" in cleaned["context_question"]
    assert cleaned["context_area"] == "人脉缺口"

