"""回归测试：hakoniwa_nijika_action 文档契约、建议卡选项防静默吞掉、记日程宽容别名解析。"""

from __future__ import annotations

from datetime import date
from types import SimpleNamespace

import pytest

from fakes import FakeNenrin
from hakoniwa import card_actions as actions, confirm_cards as items, gcal, mcp_tools, nijika_mcp
from hakoniwa.auth import Principal
from hakoniwa.seal import Sealer

DAY = date(2026, 11, 25)
OWNER = Principal("owner", "test", frozenset({"read", "write", "sealed", "nijika"}), via="test")


def _make_st(pool, settings):
    sealer = Sealer(settings.seal_key.get_secret_value())
    env = actions.Env(sealer=sealer, nenrin=FakeNenrin(), loop=None, today=DAY)
    brain = SimpleNamespace(env=lambda: env, today_fn=lambda: DAY)
    st = SimpleNamespace(pool=pool, sealer=sealer, settings=settings, brain=brain)
    return st, env


def test_hakoniwa_nijika_action_docstring_covers_does_and_common_action_fields():
    """工具说明清晰区分 suggest 与 inquire，并写清 does 与常用动作必填字段。"""
    doc = mcp_tools.hakoniwa_nijika_action.__doc__ or ""
    for token in (
        "suggest",
        "inquire",
        "does",
        "accept",
        "reject",
        "later",
        "schedule_add",
        "schedule_update",
        "mail_done",
        "manual_subscriptions",
        "collection",
        "ids",
    ):
        assert token in doc, f"hakoniwa_nijika_action docstring 缺少关键字：{token}"


def test_clean_choices_normalizes_does_and_preserves_reasonable_label_length():
    cleaned = items.clean_choices([
        {"label": "你去帮我报名并把时间记入日程", "does": " Accept ", "then": "我帮你填表并记日程"},
        {"label": "这次先不去了", "does": "REJECT"},
        {"label": "周五再决定", "does": "later"},
    ])
    assert [c["does"] for c in cleaned] == ["accept", "reject", "later"]
    assert cleaned[0]["label"] == "你去帮我报名并把时间记入日程"
    assert cleaned[0]["then"] == "我帮你填表并记日程"


def test_schedule_add_and_update_parse_natural_aliases_and_iso_datetimes():
    # 1) ISO start/end 自动拆日期与时分，且缺 action.title 时回落到 fallback_title
    a = actions.parse(
        {"type": "schedule_add", "start": "2026-12-09T15:00", "end": "2026-12-09T16:00", "location": "研究室"},
        fallback_title="研究室面谈",
    )
    assert a == {
        "type": "schedule_add",
        "title": "研究室面谈",
        "date": "2026-12-09",
        "time": "15:00",
        "end": "16:00",
        "location": "研究室",
        "note": "",
    }

    # 2) on_date / start_time / end_time（带秒与时区）
    b = actions.parse(
        {"type": "schedule_add", "title": "组会", "on_date": "2026-12-10", "start_time": "09:30:00", "end_time": "10:45:00"}
    )
    assert b["date"] == "2026-12-10" and b["time"] == "09:30" and b["end"] == "10:45"

    # 3) start_date + ISO 带 +09:00 偏移
    c = actions.parse(
        {"type": "schedule_add", "title": "汇报", "start": "2026-12-11T14:00:00+09:00", "end": "2026-12-11T15:30:00+09:00"}
    )
    assert c["date"] == "2026-12-11" and c["time"] == "14:00" and c["end"] == "15:30"

    # 4) 纯日期放进 start（全天日程）
    d = actions.parse({"type": "schedule_add", "title": "休假", "start": "2026-12-12"})
    assert d["date"] == "2026-12-12" and "time" not in d and "end" not in d

    # 5) schedule_update 支持 ISO start/end 与 on_date/start_time/end_time，且不误用外层 fallback_title 覆盖原标题
    u1 = actions.parse(
        {"type": "schedule_update", "id": "hk-1@hakoniwa", "start": "2026-12-09T16:00", "end": "2026-12-09T17:00"},
        fallback_title="把面谈改到四点",
    )
    assert u1 == {"type": "schedule_update", "id": "hk-1@hakoniwa", "date": "2026-12-09", "time": "16:00", "end": "17:00"}
    assert "title" not in u1

    u2 = actions.parse(
        {"type": "schedule_update", "id": "hk-1@hakoniwa", "on_date": "2026-12-15", "start_time": "11:00", "end_time": "12:00"}
    )
    assert u2 == {"type": "schedule_update", "id": "hk-1@hakoniwa", "date": "2026-12-15", "time": "11:00", "end": "12:00"}

    # 6) 错误边界继续严格拦截
    with pytest.raises(actions.ActionError, match="YYYY-MM-DD"):
        actions.parse({"type": "schedule_add", "title": "面谈", "on_date": "12月9日"})
    with pytest.raises(actions.ActionError, match="晚于开始时间"):
        actions.parse({"type": "schedule_add", "title": "面谈", "start": "2026-12-09T16:00", "end": "2026-12-09T15:00"})
    with pytest.raises(actions.ActionError, match="同一天"):
        actions.parse({"type": "schedule_add", "title": "面谈", "start": "2026-12-09T15:00", "end": "2026-12-10T16:00"})
    with pytest.raises(actions.ActionError, match="开始时间"):
        actions.parse({"type": "schedule_add", "title": "面谈", "date": "2026-12-09", "end_time": "16:00"})


@pytest.mark.asyncio(loop_scope="session")
async def test_suggest_none_without_does_auto_converts_to_inquire_preserving_all_buttons(pool, clean, settings):
    """suggest 传入 action={type:'none'} 与不含 does 的 options=[{label,then},...] 时不静默落空，保留全部定制按钮。"""
    st, env = _make_st(pool, settings)
    opts = [
        {"label": "不去", "then": "我帮你忽略这次活动，不再提醒"},
        {"label": "你去报我记日程", "then": "我帮你提交报名并把时间记上日程"},
        {"label": "不报周五再看", "then": "我设个周五提醒，到时候再问你"},
    ]
    res = await nijika_mcp.nijika_action_op(
        st, OWNER, op="suggest", key="event:lab-talk", kind="待办",
        title="下周三的分享会要不要报名",
        why="截止在周五前",
        did="看了邮件里的报名链接和时间",
        action={"type": "none"},
        options=opts,
        recommend=2,
    )
    assert res["ok"] is True, res
    async with pool.acquire() as c:
        card = await items.get(c, env.sealer, res["item"], DAY)
    assert card is not None
    assert card["action"]["type"] == "inquire"
    assert [o["label"] for o in card["options"]] == ["不去", "你去报我记日程", "不报周五再看"]
    assert [o["does"] for o in card["options"]] == ["answer", "answer", "answer"]
    assert [o["recommended"] for o in card["options"]] == [False, True, False]
    assert card["options"][1]["then"] == "我帮你提交报名并把时间记上日程"

    # 转为 inquire 后，本人点击其中任意定制按钮可走 reply 正常落库
    async with pool.acquire() as c:
        replied = await items.reply(c, env, res["item"], "你去报我记日程", OWNER)
    assert replied["status"] == "accepted"
    assert replied["action"]["answer"] == "你去报我记日程"

    # 纯字符串列表 options + action={type:'none'} 同样保留全部定制按钮
    str_res = await nijika_mcp.nijika_action_op(
        st, OWNER, op="suggest", key="event:str-opts", kind="待办",
        title="周末安排怎么选",
        action={"type": "none"},
        options=["在家休息", "去图书馆", "周五再定"],
    )
    assert str_res["ok"] is True, str_res
    async with pool.acquire() as c:
        str_card = await items.get(c, env.sealer, str_res["item"], DAY)
    assert str_card["action"]["type"] == "inquire"
    assert [o["label"] for o in str_card["options"]] == ["在家休息", "去图书馆", "周五再定"]

    # action={type:'none'} 传入无任何合法 label 的非空 options 同样拒绝，不静默存空
    bad_none = await nijika_mcp.nijika_action_op(
        st, OWNER, op="suggest", key="event:bad-none", kind="待办",
        title="非法选项测试",
        action={"type": "none"},
        options=[{"foo": "bar"}],
    )
    assert bad_none["ok"] is False

    # action={type:'none'} 传完整合法 does 时保持原 suggest 形态不变
    keep_none = await nijika_mcp.nijika_action_op(
        st, OWNER, op="suggest", key="event:keep-none", kind="整理",
        title="保留原有 does 的无动作建议卡",
        action={"type": "none"},
        options=[{"label": "留完整那篇", "does": "accept"}, {"label": "两篇都留", "does": "reject"}],
        recommend=1,
    )
    assert keep_none["ok"] is True, keep_none
    async with pool.acquire() as c:
        keep_card = await items.get(c, env.sealer, keep_none["item"], DAY)
    assert keep_card["action"]["type"] == "none"
    assert [(o["label"], o["does"]) for o in keep_card["options"]] == [("留完整那篇", "accept"), ("两篇都留", "reject")]


@pytest.mark.asyncio(loop_scope="session")
async def test_suggest_executable_action_rejects_options_without_valid_does(pool, clean, settings):
    """可执行动作（如 mail_done）传非空 options 但全无合法 does 时直接返回 ok=False，不静默存空 choices=[]。"""
    st, env = _make_st(pool, settings)
    async with pool.acquire() as c:
        await c.execute(
            "INSERT INTO mail_accounts(email, refresh_token, scope, connected_by) "
            "VALUES ('me@example.com', 'tok', 's', 'owner')"
        )
        await c.execute(
            "INSERT INTO mail_messages(id, account, received_at, sender_domain, subject, body, status) "
            "VALUES ('m-test-1', 'me@example.com', now(), 'example.com', '', '', 'done')"
        )
        await c.execute(
            "INSERT INTO mail_info(message_id, account, received_at, kind, summary, due) "
            "VALUES ('m-test-1', 'me@example.com', now(), 'todo', 's', NULL)"
        )

    bad = await nijika_mcp.nijika_action_op(
        st, OWNER, op="suggest", key="mail:bad-opts", kind="待办",
        title="把这封来信标成已处理吗",
        action={"type": "mail_done", "ids": ["m-test-1"]},
        options=[
            {"label": "标成已处理", "then": "清掉这封信的待办"},
            {"label": "先留着", "then": "不动它"},
        ],
    )
    assert bad["ok"] is False
    assert "does" in bad["error"] and "inquire" in bad["error"]
    async with pool.acquire() as c:
        assert await c.fetchval("SELECT count(*) FROM butler_items WHERE key='mail:bad-opts'") == 0

    # 补上合法 does 后一次成功，且保留定制文案与自动补齐的 reject（如缺）
    good = await nijika_mcp.nijika_action_op(
        st, OWNER, op="suggest", key="mail:good-opts", kind="待办",
        title="把这封来信标成已处理吗",
        action={"type": "mail_done", "ids": ["m-test-1"]},
        options=[
            {"label": "标成已处理", "does": "accept", "then": "清掉这封信的待办"},
            {"label": "先留着", "does": "reject", "then": "不动它"},
        ],
        recommend=1,
    )
    assert good["ok"] is True, good
    async with pool.acquire() as c:
        card = await items.get(c, env.sealer, good["item"], DAY)
    assert [(o["label"], o["does"]) for o in card["options"]] == [("标成已处理", "accept"), ("先留着", "reject")]
    assert card["options"][0]["recommended"] is True


@pytest.mark.asyncio(loop_scope="session")
async def test_record_schedule_add_and_update_with_aliases_and_outer_title(pool, clean, settings):
    """还原 run #819 场景：record 传 ISO start/end、on_date/start_time/end_time 或省略 action.title 均一次写入日程。"""
    st, env = _make_st(pool, settings)

    # 场景 1：ISO start/end + 省略 action.title（复用外层 title）
    r1 = await nijika_mcp.nijika_action_op(
        st, OWNER, op="record", key="schedule:lab-1209", kind="待办",
        title="研究室面谈",
        action={"type": "schedule_add", "start": "2026-12-09T15:00", "end": "2026-12-09T16:00"},
    )
    assert r1["ok"] is True, r1
    assert "2026-12-09 15:00" in r1["result"]

    # 场景 2：on_date / start_time / end_time
    r2 = await nijika_mcp.nijika_action_op(
        st, OWNER, op="record", key="schedule:lab-1210", kind="待办",
        title="跟进面谈",
        action={"type": "schedule_add", "on_date": "2026-12-10", "start_time": "10:00", "end_time": "11:00"},
    )
    assert r2["ok"] is True, r2

    async with pool.acquire() as c:
        day1 = await gcal.agenda(c, env.sealer, date(2026, 12, 9), 1, "Asia/Tokyo")
        day2 = await gcal.agenda(c, env.sealer, date(2026, 12, 10), 1, "Asia/Tokyo")
    assert len(day1) == 1 and day1[0]["summary"] == "研究室面谈"
    assert day1[0]["start_at"].startswith("2026-12-09T15:00:00") and day1[0]["end_at"].startswith("2026-12-09T16:00:00")
    assert len(day2) == 1 and day2[0]["summary"] == "跟进面谈"
    assert day2[0]["start_at"].startswith("2026-12-10T10:00:00") and day2[0]["end_at"].startswith("2026-12-10T11:00:00")

    # 场景 3：schedule_update 用 ISO start/end 调整时间，省略 action.title 时保留原标题
    u = await nijika_mcp.nijika_action_op(
        st, OWNER, op="record", key="schedule:lab-1209-move", kind="待办",
        title="把研究室面谈改到四点",
        action={"type": "schedule_update", "id": day1[0]["id"], "start": "2026-12-09T16:00", "end": "2026-12-09T17:00"},
    )
    assert u["ok"] is True, u
    async with pool.acquire() as c:
        moved = await gcal.agenda(c, env.sealer, date(2026, 12, 9), 1, "Asia/Tokyo")
    assert len(moved) == 1 and moved[0]["summary"] == "研究室面谈"
    assert moved[0]["start_at"].startswith("2026-12-09T16:00:00") and moved[0]["end_at"].startswith("2026-12-09T17:00:00")
