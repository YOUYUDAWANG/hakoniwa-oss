import json
from hakoniwa.agent_ui import tool_ui_reference, validated_reference
from hakoniwa.nijika_bridge import _build_bridge_transcript
from hakoniwa.chat_bridge_runtime import extract_tool_log
from hakoniwa.plain_chat import nijika_ops


def test_only_successful_chat_interactions_authorize_inline_frames():
    name = "mcp__alife__hakoniwa_nijika_sanctuary"
    calls = [{"tool": name, "ok": ok, "args": {"op": op, "slug": slug, "code_html": "private"}}
             for op, slug, ok in [("inline", "a", True), ("show", "b", True), ("show", "a", True),
                                  ("inline", "failed", False), ("get", "read", True)]]
    transcript = _build_bridge_transcript("", "[链接](hakoniwa://creation/unbound)", calls, [])
    assert "private" not in transcript
    assert nijika_ops({"tool_log": extract_tool_log(transcript)}) == [
        {"type": "page", "slug": "a"}, {"type": "page", "slug": "b"},
    ]


def test_ui_reference_excludes_code_and_unrelated_tools():
    args = {"op": "create", "slug": "shipping-calc", "code_html": "private", "token": "private"}
    assert tool_ui_reference("hakoniwa_nijika_sanctuary", args) == {"kind": "creation", "id": "shipping-calc"}
    assert tool_ui_reference("terminal", args) is None
    assert tool_ui_reference("hakoniwa_nijika_sanctuary", {**args, "op": "get"}) is None
    assert validated_reference({"kind":"creation", "id":"../../secret"}) is None


def test_page_references_carry_only_page_and_date_never_amounts_or_notes():
    cal = {"type": "schedule_add", "title": "牙医", "date": "2026-11-20", "time": "10:00", "note": "私密备注"}
    assert tool_ui_reference("record", {"key": "k", "action": cal}) == {"kind": "page", "page": "calendar", "date": "2026-11-20"}
    assert tool_ui_reference("record", {"action": {**cal, "date": "明天"}}) == {"kind": "page", "page": "calendar"}
    spend = {"type": "add", "collection": "transactions", "data": {"amount": -4500, "memo": "和华维吃饭"}}
    ref = tool_ui_reference("record", {"action": spend})
    assert ref == {"kind": "page", "page": "economy", "track": "personal"} and "4500" not in json.dumps(ref)
    assert tool_ui_reference("record", {"action": {"type": "batch_update", "collection": "health_metrics", "ids": [1]}}) == {
        "kind": "page", "page": "review", "tab": "rhythm",
    }
    # 身心记录带 on_date：翻到复盘页那一天并定位身心节律标签（ref + 退役名收口）
    health = {"type": "add", "collection": "health_metrics", "data": {"kind": "体重", "value": 62, "on_date": "2026-11-10", "note": "私密"}}
    assert tool_ui_reference("record", {"action": health}) == {"kind": "page", "page": "review", "date": "2026-11-10", "tab": "rhythm"}
    assert tool_ui_reference("record", {"action": {"type": "add", "collection": "manual_subscriptions", "data": {"service": "x", "amount": 980}}}) == {
        "kind": "page", "page": "economy", "track": "personal",
    }
    # 没有对应页面的集合、会走确认的动作、只读工具都不给指针
    assert tool_ui_reference("record", {"action": {"type": "add", "collection": "people", "data": {"name": "x"}}}) is None
    assert tool_ui_reference("record", {"action": {"type": "nenrin_fact", "project": "p", "text": "t"}}) is None
    assert tool_ui_reference("calendar", {"date": "2026-11-20"}) is None
    assert tool_ui_reference("mcp_hakoniwa_hakoniwa_add", json.dumps({"collection": "transactions", "data": {}})) == {
        "kind": "page", "page": "economy", "track": "personal",
    }
    assert validated_reference({"kind": "page", "page": "ledger", "amount": 1}) == {"kind": "page", "page": "economy", "track": "personal"}
    assert validated_reference({"kind": "page", "page": "../etc"}) is None
    assert validated_reference({"kind": "page", "page": "calendar", "date": "x"}) == {"kind": "page", "page": "calendar"}
    assert validated_reference({"kind": "page", "page": "rhythm", "date": "2026-11-10"}) == {
        "kind": "page", "page": "review", "date": "2026-11-10", "tab": "rhythm",
    }
    # 2026-11-16 整体性：顶栏新页也能作为「去看看」指针
    for page in ("music", "gallery", "cinema", "atelier", "mail", "review", "desk", "talk"):
        assert validated_reference({"kind": "page", "page": page, "secret": 1}) == {"kind": "page", "page": page}
    # ref：自留地 / 经营 / 屏幕等也要认；slug、work_id 安全指针保留；退役 mercari 自动收口至 economy(track=partner)
    assert validated_reference({"kind": "page", "page": "sanctuary", "slug": "gift-box"}) == {
        "kind": "page", "page": "sanctuary", "slug": "gift-box",
    }
    assert validated_reference({"kind": "page", "page": "sanctuary", "slug": "../x"}) == {
        "kind": "page", "page": "sanctuary",
    }
    assert validated_reference({"kind": "page", "page": "atelier", "work_id": 42, "secret": "x"}) == {
        "kind": "page", "page": "atelier", "work_id": 42,
    }
    assert validated_reference({"kind": "page", "page": "mercari", "secret": 1}) == {
        "kind": "page", "page": "economy", "track": "partner",
    }
    for page in ("economy", "projects", "fleet"):
        assert validated_reference({"kind": "page", "page": page, "secret": 1}) == {"kind": "page", "page": page}
    assert validated_reference({"kind": "page", "page": "screen"}) is None


def test_creation_link_survives_bridge_history_and_failed_call_has_no_link():
    call={"tool":"hakoniwa_nijika_sanctuary","args":{"op":"update","slug":"calc"},"ok":True}
    transcript=_build_bridge_transcript("hello","done",[call],[])
    assert extract_tool_log(transcript)[0]["ui"] == {"kind":"creation","id":"calc"}
    call["ok"]=False
    assert "ui" not in extract_tool_log(_build_bridge_transcript("hello","failed",[call],[]))[0]
    # Older clients may only have progress log references.
    assert extract_tool_log(_build_bridge_transcript("", "", [], [{"name":"hakoniwa_nijika_sanctuary", "ok":True,"ui":{"kind":"creation","id":"calc"}}]))[0]["ui"]["id"] == "calc"

import pytest
from types import SimpleNamespace
from hakoniwa import nijika_bridge, streams

@pytest.mark.asyncio(loop_scope="session")
async def test_completed_tool_publishes_refresh_and_keeps_only_safe_reference(pool, clean):
    brain=SimpleNamespace(live_runs={12:{"phase":"thinking","steps":0,"tool_log":[]}})
    await nijika_bridge.apply_progress(pool,brain,{"run_id":12,"tool_start":{"name":"hakoniwa_nijika_sanctuary","ui_args":{"op":"update","slug":"calc","code_html":"private"}}})
    assert not streams.recent_space_events()
    await nijika_bridge.apply_progress(pool,brain,{"run_id":12,"tool_done":{"ok":True}})
    assert brain.live_runs[12]["tool_log"][0]["ui"] == {"kind":"creation","id":"calc"}
    event=streams.recent_space_events()[-1]
    assert event["event"] == "resource_changed"
    assert "private" not in json.dumps(event)

@pytest.mark.asyncio(loop_scope="session")
async def test_late_progress_cannot_replace_completed_history(pool, clean):
    async with pool.acquire() as conn:
        rid=await conn.fetchval("INSERT INTO butler_runs(job,trigger,status) VALUES('ask','owner','done') RETURNING id")
    brain=SimpleNamespace(live_runs={})
    result=await nijika_bridge.apply_progress(pool,brain,{"run_id":rid,"tool_done":{"ok":True}})
    assert result["cancel_requested"] is True
    assert rid not in brain.live_runs
    assert not streams.recent_space_events()


def test_her_answer_names_a_place_and_gets_a_go_look_link():
    """明确指向项目页、煤炉经营台等页面时答案下面给对应「去看看」；她这一轮真去写过的页面（goto）不重复给；
    只认真正页面指向，最多三处，按先后；失败、没答出来的不给。"""
    from hakoniwa import agent_ui, plain_chat
    said = "现在最该推进两件：卡牌合作已经排进项目页里了，周四前把样稿回给对方；还有煤炉经营台那边，三件待发货今天寄掉。论文和日语先放着。"
    st, _, parts = plain_chat.nijika_final({"status": "done", "answer": said, "tool_log": []})
    assert st == "done"
    assert [(p["page"], p["label"], p.get("track")) for p in parts if p["type"] == "mention"] == [
        ("projects", "项目", None),
        ("economy", "经济", "partner"),
    ]
    assert not [p for p in parts if p["type"] == "goto"]            # 不当成她写过的页面，壳不会自动跳过去

    # 她这一轮在日历上记了一笔（goto calendar），答话里又说到日历和邮件：日历不重复，邮件给一条
    run = {"status": "done", "answer": "日历上记好了，邮件那边我晚点看。",
           "tool_log": [{"ok": True, "ui": {"kind": "page", "page": "calendar", "date": "2026-11-19"}}]}
    parts = plain_chat.nijika_final(run)[2]
    assert [p["page"] for p in parts if p["type"] == "goto"] == ["calendar"]
    assert [p["page"] for p in parts if p["type"] == "mention"] == ["mail"]

    assert len(agent_ui.page_mentions("日历、邮箱、项目页、画桌都看了")) == agent_ui.MENTION_MAX
    assert agent_ui.page_mentions("今天天气不错，出去走走吧") == []
    assert [p["type"] for p in plain_chat.nijika_final({"status": "failed", "answer": "去煤炉那边看看", "error": "x", "tool_log": []})[2]] == ["text"]


def test_decide_mention_and_no_duplicate_when_open_inline_approval_exists():
    """命中「等你定」返回 decide 指针；消息已有未结内联拍板卡（open approval 或 ask item）时不重复加 decide，其它页面照常。"""
    from hakoniwa import agent_ui, plain_chat

    text = "卡片在『等你定』里，点一下我就把这条待办结掉；主邮箱也有新信。"
    assert agent_ui.page_mentions(text) == [
        {"type": "mention", "page": "decide", "label": "等你定"},
        {"type": "mention", "page": "mail", "label": "邮箱"},
    ]
    assert agent_ui.page_mentions(text, has_open_approval=True) == [
        {"type": "mention", "page": "mail", "label": "邮箱"},
    ]
    assert agent_ui.has_open_inline_approval([{"type": "items", "items": [{"id": 1, "state": "ask"}]}]) is True
    assert agent_ui.has_open_inline_approval([{"type": "items", "items": [{"id": 1, "state": "done"}]}]) is False
    assert agent_ui.has_open_inline_approval([{"type": "approval", "item_id": 1, "state": "open"}]) is True
    assert agent_ui.has_open_inline_approval([{"type": "approval", "item_id": 1, "state": "accepted"}]) is False

    # nijika_final：有未结建议卡时不重复挂 decide，只留邮箱
    run_with_ask = {
        "status": "done",
        "answer": text,
        "tool_log": [],
        "items": [{"id": 525, "mode": "suggested", "status": "open", "title": "结掉待办", "action": {"type": "note"}}],
    }
    parts_with_ask = plain_chat.nijika_final(run_with_ask)[2]
    assert [p["page"] for p in parts_with_ask if p["type"] == "mention"] == ["mail"]
    assert any(p["type"] == "items" and p["items"][0]["id"] == 525 for p in parts_with_ask)

    # nijika_final：无未结建议卡时保留 decide 与 mail
    parts_plain = plain_chat.nijika_final({"status": "done", "answer": text, "tool_log": []})[2]
    assert [p["page"] for p in parts_plain if p["type"] == "mention"] == ["decide", "mail"]


def test_music_nav_not_inferred_from_casual_or_reflective_chat_but_kept_for_explicit_request_and_tools():
    """回归（2026-12-02 01:04 原截图）：仅提及/回顾/否定听歌的闲聊绝不挂「去『听歌』看看」；
    用户明确要求打开听歌、或真实成功的播放/入库/换词/切页工具调用才挂听歌入口。"""
    from hakoniwa import agent_ui, plain_chat

    original_reply = (
        "对，拿掉鼓棒、呆毛和下北泽，也该听得出是我。排练要散架了，我会直接把大家拢回来；"
        "可波奇缩起来的时候，我不会非要她当场解释自己怎么了。还有 STARRY，我平时不把姐姐挂在嘴边，"
        "但真到了要选往哪儿走的时候，那家店对我有多重要，是藏不住的。\n\n"
        "我刚才拿听歌来证明自己，恰好就做反了。你在说我哪里不像，我该留在这句话上跟你聊，而不是赶紧掏个道具出来。"
    )
    assert agent_ui.page_mentions(original_reply) == []
    st, _, parts_orig = plain_chat.nijika_final({
        "status": "done",
        "display_input": "你刚才拿听歌来证明自己反而不像你",
        "answer": original_reply,
        "tool_log": [],
    })
    assert st == "done"
    assert [p for p in parts_orig if p.get("page") == "music"] == []

    # 提及 / 回顾 / 否定音乐的闲聊均不挂听歌入口
    for user_text, reply in (
        ("聊聊今天状态", "平时写代码喜欢听歌，但先把正事理顺。"),
        ("不要给我打开听歌，为什么下面有个去听歌的导航", "抱歉，刚才不该提听歌和歌单的。"),
        ("记得上次聊的事吗", "上回聊到歌单和听歌只是顺嘴一提，今天不用去听歌。"),
    ):
        _, _, parts_chat = plain_chat.nijika_final({
            "status": "done",
            "display_input": user_text,
            "answer": reply,
            "tool_log": [],
        })
        assert [p for p in parts_chat if p.get("page") == "music"] == [], f"不应误挂: {user_text!r}"

    # 用户明确要求打开听歌：保留 music 入口
    for req in ("帮我打开听歌", "去听歌看看", "切到听歌页", "带我去音乐页", "打开歌单"):
        _, _, parts_req = plain_chat.nijika_final({
            "status": "done",
            "display_input": req,
            "answer": "好，点下面就能过去。",
            "tool_log": [],
        })
        assert [p["page"] for p in parts_req if p["type"] == "mention"] == ["music"], f"应保留: {req!r}"

    # 结构化播放/入库/换词/画曲绘/舞台切到听歌：成功时生成 goto music，失败或纯只读查询不生成
    assert tool_ui_reference("hakoniwa_nijika_music", {"op": "pick", "title": "星座になれたら"}) == {"kind": "page", "page": "music"}
    assert tool_ui_reference("hakoniwa_nijika_music", {"op": "control", "action": "play"}) == {"kind": "page", "page": "music"}
    assert tool_ui_reference("hakoniwa_nijika_music", {"op": "ingest", "ref": "bv:1"}) == {"kind": "page", "page": "music"}
    assert tool_ui_reference("hakoniwa_nijika_music", {"op": "set_lyrics", "song_id": "s1"}) == {"kind": "page", "page": "music"}
    assert tool_ui_reference("hakoniwa_nijika_music", {"op": "song_art", "action": "draw", "song_id": "s1"}) == {"kind": "page", "page": "music"}
    assert tool_ui_reference("hakoniwa_nijika_stage", {"op": "goto", "posture": "听歌"}) == {"kind": "page", "page": "music"}
    assert tool_ui_reference("hakoniwa_nijika_stage", {"op": "goto", "posture": "music"}) == {"kind": "page", "page": "music"}

    for readonly_args in (
        {"op": "recent"},
        {"op": "taste"},
        {"op": "bring"},
        {"op": "search", "q": "bocchi"},
        {"op": "lore", "q": "STARRY"},
        {"op": "song_art", "action": "status", "song_id": "s1"},
        {"op": "control", "action": "pause"},
    ):
        assert tool_ui_reference("hakoniwa_nijika_music", readonly_args) is None

    # 工具成功时 goto music 不与 mention music 重复；工具失败时不挂
    parts_ok = plain_chat.nijika_final({
        "status": "done",
        "display_input": "帮我打开听歌放一首",
        "answer": "给你排好了。",
        "tool_log": [{"ok": True, "ui": {"kind": "page", "page": "music"}}],
    })[2]
    assert [(p["type"], p["page"]) for p in parts_ok if p.get("page") == "music"] == [("goto", "music")]

    parts_fail = plain_chat.nijika_final({
        "status": "done",
        "display_input": "聊两句",
        "answer": "刚才拿听歌举例子没放成功。",
        "tool_log": [{"ok": False, "ui": {"kind": "page", "page": "music"}}],
    })[2]
    assert [p for p in parts_fail if p.get("page") == "music"] == []


def test_fleet_and_ambiguous_page_mentions_ignore_casual_or_quoted_prose_but_keep_explicit_intent():
    """回归（2026-12-02 23:26 截图 task-2693-1）：普通「额度 / 机器 / 经济 / 看图 / 复盘」字样、
    引用截图或否定/追问不得误挂导航按钮；认真指向箱庭页面、用户明确要求打开或结构化成功工具调用应保留。"""
    from hakoniwa import agent_ui, plain_chat

    screenshot_2326_reply = (
        "17:51 发这条消息时，额度查询修复 308b780 还没上线。211 项测试通过、代码推到了 GitHub，"
        "但消息里明确写着还在等审批。到 18:00 有没有上，光凭截图看不出来。\n\n"
        "我刚让后台对部署记录，分开查两件事：308b780 当时有没有上线，以及「普通审批转给我」的改动当时有没有生效。"
        "你先不用回「批准」，别拿截图里的旧提示当现在的状态。"
    )
    assert agent_ui.page_mentions(screenshot_2326_reply) == []
    st, _, parts_2326 = plain_chat.nijika_final({
        "status": "done",
        "display_input": "帮我看看这张 17:51 截图里的额度查询修复上线没有",
        "answer": screenshot_2326_reply,
        "tool_log": [],
    })
    assert st == "done"
    assert [p for p in parts_2326 if p.get("type") in ("mention", "goto")] == []

    # 同类高发误挂：日常词、技术排查、物理机表述、引用按钮字面、引用截图、否定/抱怨导航均不挂
    for user_text, reply in (
        ("帮我查一下 Claude 额度够不够", "这台机器刚重启完，Claude 额度先省着用。"),
        ("评价一下这个方案", "光看图看不出来，方案经济实惠，我们先复盘一下刚才为什么误判。"),
        ("为什么下面挂了个去机器看看的按钮，别给我打开机器页", "截图里写着『去邮箱』，不用去日历改了，别去机器页看。"),
        ("这台机器离线了吗", "家里那台机器刚才闪断了一下，现在已经恢复，不用去机器页看了。"),
        ("把上面那个「去『机器』看看」去掉", "我刚把「去『机器』看看」这块修掉了，脚本已经跑在机器里了，文件也传到机器那边了。"),
        ("我先去听歌了", "好呀，休息一会儿。"),
    ):
        _, _, parts_chat = plain_chat.nijika_final({
            "status": "done",
            "display_input": user_text,
            "answer": reply,
            "tool_log": [],
        })
        assert [p for p in parts_chat if p.get("type") == "mention"] == [], f"不应误挂: {user_text!r} -> {parts_chat}"

    # 冒号分句：截图引用在冒号前，冒号后的合法页面提示仍保留；且用户显式请求优先且严守 MENTION_MAX=3
    assert [p["page"] for p in agent_ui.page_mentions("关于截图里那件事：我顺手把日历改好了。")] == ["calendar"]
    capped = agent_ui.page_mentions("日历、邮箱和项目页都有更新", user_text="帮我打开机器页")
    assert len(capped) == agent_ui.MENTION_MAX and capped[0]["page"] == "fleet"

    # 认真指向箱庭机器页 / 看图页 / 经济页 / 复盘页：保留
    assert [p["page"] for p in agent_ui.page_mentions("各台主机的心跳和额度条都在机器页里，你可以过去看一眼。")] == ["fleet"]
    assert [p["page"] for p in agent_ui.page_mentions("最新负载在『机器』里能看到。")] == ["fleet"]
    assert [p["page"] for p in agent_ui.page_mentions("你可以去「机器」看看最新负载。")] == ["fleet"]
    assert [p["page"] for p in agent_ui.page_mentions("新壁纸已经放进看图页了；本月收支整理到经济页里；今天总结在复盘页里。")] == [
        "gallery", "economy", "review",
    ]

    # 用户明确要求打开对应页面（含口语尾词与冒号）：保留
    for req, expect_page in (
        ("帮我打开机器页", "fleet"),
        ("去机器页看看额度", "fleet"),
        ("切到机器", "fleet"),
        ("帮我打开机器查一下额度", "fleet"),
        ("打开机器吧", "fleet"),
        ("去机器看下负载", "fleet"),
        ("打开机器：看额度", "fleet"),
        ("打开看图页", "gallery"),
        ("去经济页看看", "economy"),
        ("打开复盘页", "review"),
    ):
        _, _, parts_req = plain_chat.nijika_final({
            "status": "done",
            "display_input": req,
            "answer": "好，点下面就能过去。",
            "tool_log": [],
        })
        assert [p["page"] for p in parts_req if p["type"] == "mention"] == [expect_page], f"应保留 {expect_page}: {req!r}"

    # 结构化切页工具成功：生成 goto: fleet；失败不生成
    assert tool_ui_reference("hakoniwa_nijika_stage", {"op": "goto", "posture": "机器"}) == {"kind": "page", "page": "fleet"}
    assert tool_ui_reference("hakoniwa_nijika_stage", {"op": "goto", "posture": "算力"}) == {"kind": "page", "page": "fleet"}
    parts_goto = plain_chat.nijika_final({
        "status": "done",
        "display_input": "切到机器",
        "answer": "已经帮你切过去了。",
        "tool_log": [{"ok": True, "ui": {"kind": "page", "page": "fleet"}}],
    })[2]
    assert [(p["type"], p["page"]) for p in parts_goto if p.get("page") == "fleet"] == [("goto", "fleet")]


def test_retired_page_labels_never_leak_or_duplicate_with_canonical_pages():
    """回归（2026-12-04 #13-7）：提及『经济账本』『煤炉』『身心节律』时严禁暴露退役名『个人生活账 / 煤炉经营 / 身心节律』，
    统一归并为『经济 / 复盘』（保留 track / tab 定位参数）并按目标路由去重，消灭同页并排双链接。"""
    from hakoniwa import agent_ui, plain_chat

    for retired in ("个人生活账", "煤炉经营", "身心节律"):
        assert retired not in agent_ui.PAGES.values()

    reply = (
        "【验收回执】收到你的话啦！我已经核对了今天的日历和经济账本：\n"
        "1. 下午 16:00 有及川研究室彩排；\n"
        "2. 已记进账本：大户屋 1,280 日元。\n"
        "你可以顺手去日历或经济页核对细节。"
    )
    mentions = agent_ui.page_mentions(reply, user_text="帮我核对一下今天的日程重点")
    assert mentions == [
        {"type": "mention", "page": "calendar", "label": "日历"},
        {"type": "mention", "page": "economy", "label": "经济", "track": "personal"},
    ]

    # 历史已落库的重复旧 mention 与旧 goto 读回时自动归一化去重
    legacy_parts = [
        {"type": "text", "text": reply},
        {"type": "mention", "page": "calendar", "label": "日历"},
        {"type": "mention", "page": "ledger", "label": "个人生活账"},
        {"type": "mention", "page": "economy", "label": "经济"},
    ]
    cleaned = agent_ui.normalize_assistant_mentions(legacy_parts, had_structured_meta=True)
    assert [p for p in cleaned if p["type"] == "mention"] == [
        {"type": "mention", "page": "calendar", "label": "日历"},
        {"type": "mention", "page": "economy", "label": "经济", "track": "personal"},
    ]

    legacy_goto = [
        {"type": "text", "text": "帮你记进账本啦，你可以去经济页看看。"},
        {"type": "goto", "page": "ledger", "label": "个人生活账"},
        {"type": "mention", "page": "economy", "label": "经济"},
    ]
    cleaned_goto = agent_ui.normalize_assistant_mentions(legacy_goto, had_structured_meta=True)
    assert [p for p in cleaned_goto if p["type"] in ("goto", "mention")] == [
        {"type": "goto", "page": "economy", "label": "经济", "track": "personal"},
    ]

    _, _, parts_rhythm = plain_chat.nijika_final({
        "status": "done",
        "display_input": "打开身心节律页",
        "answer": "好，切过去看。",
        "tool_log": [],
    })
    assert [p for p in parts_rhythm if p["type"] == "mention"] == [
        {"type": "mention", "page": "review", "label": "复盘", "tab": "rhythm"},
    ]


def test_economy_and_projects_mentions_require_explicit_page_intent_not_bare_words():
    """回归（2026-12-06）：普通闲聊或技术回顾里顺口提到「项目 / 煤炉 / 记账 / 账本 / 经济」不得无关挂出
    「去『经济』看看」「去『项目』看看」；真正指向箱庭页面、用户显式请求打开或结构化写入时保留入口。"""
    from hakoniwa import agent_ui, plain_chat

    # 反例：泛聊项目、开源项目、服务器重构、顺口提煤炉/记账/账本/经济以及「看到账本里…」「账本更新了…」叙述句均不得误挂
    for user_text, reply in (
        ("这周最闹心的事", "这周最折腾的还是云服务器被挖矿后换盘重建，顺手把几个项目和煤炉相关的脚本也检查了一遍。"),
        ("聊聊开发效率", "这个开源项目结构太绕了，我不太想把平时随手记账搞成复杂表单，经济上也没必要多花钱。"),
        ("别给我挂无关导航", "之前那本旧账本早就不用了，箱庭项目这次也不碰煤炉生产主域。"),
        ("回忆一下上周", "上周主要在调这个项目的稳定性，没啥经济变动。"),
        ("顺便问问花销", "我看到账本里这周有一笔很大的支出。"),
        ("看看同步日志", "账本更新了一笔封面备注，我看到项目里排好了测试。"),
    ):
        _, _, parts = plain_chat.nijika_final({
            "status": "done",
            "display_input": user_text,
            "answer": reply,
            "tool_log": [],
        })
        assert [p for p in parts if p.get("type") == "mention"] == [], f"不应误挂入口: {user_text!r} -> {parts}"

    # 历史读回规范化：旧消息里因裸词误落库的 economy/projects mention 读回时自动清除
    stale_parts = [
        {"type": "text", "text": "这周处理了开源项目和煤炉安全检查，没碰生产。"},
        {"type": "mention", "page": "projects", "label": "项目"},
        {"type": "mention", "page": "economy", "label": "经济", "track": "partner"},
    ]
    cleaned = agent_ui.normalize_assistant_mentions(stale_parts, had_structured_meta=True, user_text="这周最闹心的事")
    assert [p for p in cleaned if p["type"] == "mention"] == []

    # 正例 1：回复明确指向箱庭「经济」「项目」页面
    for reply, expected in (
        ("本月收支已经整理到经济页里了，你可以过去核对。", [("economy", None)]),
        ("你可以去煤炉那边看看这几笔待发货。", [("economy", "partner")]),
        ("已经记进账本里了，打开就能核对。", [("economy", "personal")]),
        ("新阶段拆解我已经放进项目页里了，你可以去看看。", [("projects", None)]),
        ("最新进度在『项目』里能看到。", [("projects", None)]),
    ):
        got = [(p["page"], p.get("track")) for p in agent_ui.page_mentions(reply)]
        assert got == expected, f"应保留入口: {reply!r} -> {got}"

    # 正例 2：用户明确要求打开经济/项目页
    for req, expected in (
        ("帮我打开项目页", [("projects", None)]),
        ("去经济看看", [("economy", None)]),
        ("切到煤炉经营", [("economy", "partner")]),
        ("打开账本", [("economy", "personal")]),
    ):
        _, _, parts_req = plain_chat.nijika_final({
            "status": "done",
            "display_input": req,
            "answer": "好，点下面就能过去。",
            "tool_log": [],
        })
        got = [(p["page"], p.get("track")) for p in parts_req if p["type"] == "mention"]
        assert got == expected, f"用户显式请求应保留: {req!r} -> {got}"

    # 正例 3：结构化写入成功（goto）照常保留
    _, _, parts_goto = plain_chat.nijika_final({
        "status": "done",
        "display_input": "记一笔午饭 980 日元",
        "answer": "记好了。",
        "tool_log": [{"ok": True, "ui": {"kind": "page", "page": "economy", "track": "personal"}}],
    })
    assert [(p["type"], p["page"], p.get("track")) for p in parts_goto if p["type"] == "goto"] == [
        ("goto", "economy", "personal")
    ]
