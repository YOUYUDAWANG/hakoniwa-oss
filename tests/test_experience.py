"""Read-only investigation and conservative display classification."""

import pytest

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
        "你刚才主动向我确认（人脉缺口）：「华维还没有记录关系类型或认识背景，方便跟我说一句吗？」。\n"
        "我的回答是：「他是緑華包装的合伙人，每两周联系一次」。\n"
        "请立刻按我的回答，用 record 把对应信息整理归档进「人生」。"
    )
    cleaned = clean_chat_input(gap_prompt, "ask")
    assert cleaned["display_input"] == "他是緑華包装的合伙人，每两周联系一次"
    assert "华维" in cleaned["context_question"]
    assert cleaned["context_area"] == "人脉缺口"



# ---------- Wave 7：领域归一不再子串误判 ----------


def test_area_matching_uses_whole_words_not_substrings():
    """Wave 6 的五个反例：子串包含会把不相干的东西归错领域。"""
    fb = "生活与体验"
    # 「不健康的加班节奏」里有「健康」，不是身心健康的事
    assert trajectory.normalize_area("不健康的加班节奏", fb) == fb
    # 「科研项目周报」先撞上「科研」会被抢走；整词不认识就不猜
    assert trajectory.normalize_area("科研项目周报", fb) == fb
    # 「综合」是个泛词，不该被强行归到工作与事业
    assert trajectory.normalize_area("综合", fb) == fb
    # 「早稻田生活」里有「生活」，但它是整词「早稻田生活」
    assert trajectory.normalize_area("早稻田生活", fb) == fb
    # 「工作与生活的平衡」同时涉及两个领域，硬归任何一个都是在替用户下判断
    assert trajectory.normalize_area("工作与生活的平衡", fb) == fb


def test_area_matching_splits_on_separators_and_requires_every_part():
    # 带分隔符：拆开后每一项都认识才归，归第一项所在的领域
    assert trajectory.normalize_area("学习 / 工作") == "学习与成长"
    assert trajectory.normalize_area("工作, 健康") == "工作与事业"
    # 有一项不认识：说明没理解整个名字，不猜
    assert trajectory.normalize_area("科研、周报") == "生活与体验"
    assert trajectory.normalize_area("健康 / 加班节奏") == "生活与体验"
    # 归一后的领域名本身也认
    assert trajectory.normalize_area("人生里程碑") == "人生里程碑"


def test_history_view_keeps_origin_milestones_and_recent():
    """默认视图是有界的，但一定留得住：最早那次、用户标的里程碑、最近的几条。"""
    def ev(i: int, kind: str = "学业") -> dict:
        return {"id": i, "on_date": f"20{20 + i // 10:02d}-01-01", "title": f"经历 {i}", "kind": kind}

    # 从新到旧：id 20 最新，id 1 最旧。20 条普通经历，中间夹一条用户标的里程碑（id 10）
    events = [ev(i) for i in range(20, 0, -1)]
    events[10]["kind"] = "里程碑"
    assert events[10]["id"] == 10
    view = trajectory._history_view(events, full=False)
    ids = [e["id"] for e in view]
    assert len(view) < len(events)                 # 有界
    assert ids[0] == 20                             # 最新
    assert ids[-1] == 1                             # 最早原点没有被挤掉
    assert 10 in ids                                # 用户标的里程碑留着：它不在最新 5 条里，也不是最早那条
    assert ids == sorted(ids, reverse=True)         # 仍按时间从新到旧

    # 装得下就全给，不做取舍
    small = [ev(i) for i in range(4, 0, -1)]
    assert trajectory._history_view(small, full=False) == small

    # 要完整历史时给全部
    assert trajectory._history_view(events, full=True) == events


def _trajectory_env(settings, fake):
    import httpx

    from hakoniwa import nenrin

    return nenrin.NenrinClient(settings, transport=httpx.MockTransport(fake.handler))


@pytest.mark.asyncio(loop_scope="session")
async def test_trajectory_keeps_origin_and_goal_exclusion_stays_local(pool, clean, settings):
    """轨迹里每个领域的「过去」不再只有最新五条；一个目标排除的经历不会从整个领域消失。"""
    from datetime import date, timedelta

    from fakes import FakeNenrin

    from hakoniwa import domains
    from hakoniwa.seal import Sealer

    sealer = Sealer(settings.seal_key.get_secret_value())
    nenrin_client = _trajectory_env(settings, FakeNenrin())
    today = date(2026, 12, 5)
    async with pool.acquire() as conn:
        made = []
        for n in range(9):
            row = await domains.create(
                conn, domains.COLLECTIONS["life_events"],
                {"on_date": today - timedelta(days=4000 - n * 30), "title": f"合成经历 {n}", "kind": "学业"},
                sealer, actor="test", source="test",
            )
            made.append(int(row["id"]))
        origin_id, latest_id = made[0], made[-1]
        goal = await domains.create(
            conn, domains.COLLECTIONS["goals"],
            {"title": "合成目标", "area": "学习", "status": "进行中"},
            sealer, actor="test", source="test",
        )
        # 用户在这个目标上纠正过一条关联：最新那条经历和这个目标无关
        await conn.execute("UPDATE goals SET excluded_event_ids = $2::bigint[] WHERE id = $1", int(goal["id"]), [latest_id])

    out = await trajectory.build(pool, nenrin_client, sealer, today, sealed=False)
    thread = next(t for t in out["threads"] if t["area"] == "学习与成长")
    ids = [e["id"] for e in thread["past_events"]]

    # 最早那次（六年前）在线程里；以前只留最新 5 条，它永远看不到
    assert ids[-1] == origin_id
    assert ids[0] == latest_id
    assert thread["total_events"] == 9
    assert thread["has_more_history"] is True

    # 这个目标自己的建议里没有它排除的那条
    assert latest_id not in thread["active_goals"][0]["suggested_event_ids"]
    assert origin_id in thread["active_goals"][0]["suggested_event_ids"]
    # 但那段经历仍在整个领域的「过去」里：它确实发生过
    assert latest_id in ids

    # 要这个领域的完整历史时给全量；别的领域仍是有界视图
    full = await trajectory.build(pool, nenrin_client, sealer, today, sealed=False, full_history_area="学习与成长")
    full_thread = next(t for t in full["threads"] if t["area"] == "学习与成长")
    assert len(full_thread["past_events"]) == 9 and full_thread["has_more_history"] is False
    assert out["events_capped"] is False
