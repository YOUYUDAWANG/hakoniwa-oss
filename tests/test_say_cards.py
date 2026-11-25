"""2026-11-10 定事卡（docs/plans/say-things-20261110.md）：要用户定的事入库前程序查写法，
不合格让模型重写一次、再不合格不出；旧卡片照常显示；「这类事别再问我」按 kind 记 90 天；没执行过动作的决定能放回「等你定」。"""

from __future__ import annotations

import json
from datetime import date, timedelta

import pytest
from starlette.testclient import TestClient

from types import SimpleNamespace

from hakoniwa import confirm_cards as items, nijika_mcp, server
from hakoniwa.brain import plain

from fakes import ASK, CARD
from test_butler import OWNER, FakeLLM, make_brain

GOOD = {"key": "diary:dup-20220802", "kind": "整理", "title": "两篇重复的日记，建议留完整那篇",
        "did": "比对过了：一篇写到第二段就断了，另一篇是五段完整版",
        "evidence": [{"label": "两篇的对比", "text": "Obsidian 那篇 212 字，OneNote 那篇 1040 字，前两段一样。"}],
        "options": [{"label": "留完整那篇", "does": "accept"}, {"label": "两篇都留", "does": "reject"}, {"label": "我自己看看", "does": "later"}],
        "recommend": 1, "due": "2026-11-13", "action": {"type": "none"}}


@pytest.mark.parametrize(("title", "labels"), [
    ("演示站的紫色，要不要改成官网那套墨色", ["改成官网那套墨色", "这次不改成官网那套墨色"]),
    ("演示站要不要补英文", ["补英文", "这次不补英文"]),
    ("英文介绍怎么写", []),
    ("要不要改成墨色还是保留紫色", []),
])
def test_inquiry_without_choices_offers_only_unambiguous_answers(title, labels):
    options = items.card_options({"type": "inquire", "options": []}, [], 1, decision_title=title)
    assert options == [{"label": label, "does": "answer", "recommended": False} for label in labels]


def test_card_problems():
    """2026-11-23 Wave I：已彻底删除 plain 里的空壳文案警察存根，保留结构整理辅助函数。"""
    assert not hasattr(plain, "card_problems")
    assert not hasattr(plain, "problems")
    assert plain.clean_evidence([{"label": "来信", "text": "11 月 8 日"}]) == [{"label": "来信", "text": "11 月 8 日"}]


def _st(pool, brain, settings):
    return SimpleNamespace(pool=pool, sealer=brain.env().sealer, settings=settings, brain=brain)


@pytest.mark.asyncio(loop_scope="session")
async def test_inquire_accepts_flexible_options_without_vague_word_gate(pool, clean, settings):
    """2026-11-23 解绑：不再拿 VAGUE_OPTIONS 文字狱硬打回提问卡。"""
    brain, _ = await make_brain(pool, settings, FakeLLM())
    card = {"key": "ask:first", "title": "两件事的先后顺序等你定"}
    assert (await nijika_mcp._mcp_inquire(_st(pool, brain, settings), **card, options=["先补英文", "先改配色"]))["ok"]


@pytest.mark.asyncio(loop_scope="session")
async def test_card_is_stored_with_did_evidence_and_recommended_option(pool, clean, settings):
    brain, _ = await make_brain(pool, settings, FakeLLM())
    st = _st(pool, brain, settings)
    out = await nijika_mcp._mcp_suggest(st, **GOOD)
    assert out["ok"], out
    # 2026-11-15 起两个以上回答要写 then（选了以后她接着做什么）
    q = await nijika_mcp._mcp_inquire(st, **{**ASK, "key": "ask:meet", "title": "导师问周四下午能不能见面，你还没回",
                                              "options": [{"label": "能，三点见", "then": "我回信约周四三点"}, {"label": "时间让他定", "then": "我回信请老师挑时间"},
                                                          {"label": "这周不行", "then": "我回信改约下周"}],
                                              "recommend": 2, "evidence": [{"label": "来信", "text": "问下午 2 点到 5 点哪段方便"}]})
    assert q["ok"], q
    async with pool.acquire() as c:
        it = await items.get(c, brain.env().sealer, out["item"], brain.env().today)
        ask = await items.get(c, brain.env().sealer, q["item"], brain.env().today)
        raw = await c.fetchrow("SELECT did, evidence, choices FROM butler_items WHERE id=$1", out["item"])
        pend = await items.pending(c, brain.env().sealer, brain.env().today)
    assert it["did"].startswith("比对过了") and it["evidence"] == GOOD["evidence"] and it["due"] == "2026-11-13"
    assert it["options"] == [{"label": "留完整那篇", "does": "accept", "recommended": True}, {"label": "两篇都留", "does": "reject", "recommended": False},
                             {"label": "我自己看看", "does": "later", "recommended": False}]
    assert "比对" not in raw["did"] and "对比" not in raw["evidence"] and "完整" not in raw["choices"]      # 三样都是封存的
    assert [o["label"] for o in ask["options"]] == ["能，三点见", "时间让他定", "这周不行"] and [o["does"] for o in ask["options"]] == ["answer"] * 3
    assert [o["recommended"] for o in ask["options"]] == [False, True, False] and ask["evidence"][0]["label"] == "来信"
    assert [p["id"] for p in pend] == [out["item"], q["item"]]   # 有期限的排在前面，尽管它更早


@pytest.mark.asyncio(loop_scope="session")
async def test_cards_are_not_rejected_for_question_titles_or_missing_did(pool, clean, settings):
    """2026-11-23 解绑：取消文字狱退卡安检，只拦非法 options 类型，其余直接放行入库。"""
    brain, _ = await make_brain(pool, settings, FakeLLM())
    st = _st(pool, brain, settings)
    q_card = {**GOOD, "key": "diary:dup", "title": "这两篇日记要不要合并？", "did": "", "options": [{"label": "好", "does": "accept"}]}
    res = await nijika_mcp._mcp_suggest(st, **q_card)
    assert res["ok"] is True
    bad_type = await nijika_mcp._mcp_suggest(st, **{**GOOD, "key": "diary:bad-opts", "options": "不是列表"})
    assert bad_type["ok"] is False and "列表" in bad_type["error"]


@pytest.mark.asyncio(loop_scope="session")
async def test_old_rows_still_show_and_side_effect_cards_always_get_a_no(pool, clean, settings):
    brain, _ = await make_brain(pool, settings, FakeLLM())
    env = brain.env()
    async with pool.acquire() as c:
        old = await items.create(c, env.sealer, run_id=None, key="old:goal", mode="suggested", kind="目标", title="建目标：日语 N1", why="说过想考",
                                 action={"type": "add", "collection": "goals", "data": {"title": "日语 N1"}}, status="open", detail="原来的依据是一段话")
        note = await items.create(c, env.sealer, run_id=None, key="old:sleep", mode="suggested", kind="提醒", title="早点睡", why="", action={"type": "none"}, status="open")
        oldq = await items.create(c, env.sealer, run_id=None, key="ask:old", mode="suggested", kind="叩问", title="示例联系人负责什么？", why="",
                                  action={"type": "inquire", "options": ["进货", "客服", "财务", "仓库"]}, status="open")
        a, b, q = [await items.get(c, env.sealer, i, env.today) for i in (old, note, oldq)]
    assert a["did"] == "" and a["evidence"] == [] and a["due"] is None and a["detail"] == "原来的依据是一段话"
    assert a["options"] == [{"label": "记上这条", "does": "accept", "recommended": False}, {"label": "不用", "does": "reject", "recommended": False}]
    assert b["options"] == [{"label": "知道了", "does": "accept", "recommended": False}]
    assert [o["label"] for o in q["options"]] == ["进货", "客服", "财务", "仓库"]          # 旧提问的四个选项原样留着
    st = _st(pool, brain, settings)
    out = await nijika_mcp._mcp_suggest(st, **{**CARD, "key": "person:huawei", "kind": "联系", "title": "把示例联系人记成一个联系人",
                                                "action": {"type": "add", "collection": "people", "data": {"name": "示例联系人"}}})
    assert out["ok"], out
    async with pool.acquire() as c:
        it = await items.get(c, env.sealer, out["item"], env.today)
    assert [(o["label"], o["does"]) for o in it["options"]] == [("照这样办", "accept"), ("先不用", "reject")]   # 会改东西的建议，程序补一个「不」


@pytest.mark.asyncio(loop_scope="session")
async def test_dont_ask_this_kind_again_and_undo_puts_it_back(pool, clean, settings):
    brain, _ = await make_brain(pool, settings, FakeLLM())
    env = brain.env()
    st = _st(pool, brain, settings)
    first = await nijika_mcp._mcp_suggest(st, **GOOD)
    async with pool.acquire() as c:
        it = await items.decide(c, env, first["item"], "reject", OWNER, reason=items.MUTE_REASON)
        assert it["status"] == "rejected" and it["muted_kind"] is True and it["can_reopen"] is True
    # 2026-11-23 解绑：同类别静音不再硬拒绝，改为放行并在 note 里附历史参考提醒
    hinted = await nijika_mcp._mcp_suggest(st, **{**GOOD, "key": "diary:another", "title": "另一篇日记缺了结尾，建议补上"})
    assert hinted["ok"] is True and "别再问" in hinted.get("note", "")
    other_kind = await nijika_mcp._mcp_suggest(st, **{**GOOD, "key": "remind:x", "kind": "提醒", "title": "体检报告出来了，建议这周去取"})
    assert other_kind["ok"], other_kind
    async with pool.acquire() as c:
        back = await items.undo(c, env, first["item"], OWNER)                            # 撤销：原样放回「等你定」，这一类也不再停
        assert back["status"] == "open" and back["muted_kind"] is False and back["decided_at"] is None
        assert await items.muted_kind(c, "整理") is None
        later = await items.decide(c, env, first["item"], "later", OWNER)
        assert later["status"] == "later" and later["can_reopen"] is True and later["snooze_until"] == (env.today + timedelta(days=items.LATER_DAYS)).isoformat()
        assert (await items.undo(c, env, first["item"], OWNER))["status"] == "open"
        done = await items.decide(c, env, first["item"], "accept", OWNER)               # type=none：只是「知道了」，也能放回去
        assert done["status"] == "accepted" and done["can_reopen"] is True
        assert (await items.undo(c, env, first["item"], OWNER))["status"] == "open"
    assert (await nijika_mcp._mcp_suggest(st, **{**GOOD, "key": "diary:third", "title": "第三篇日记建议补上"}))["ok"] is True


@pytest.mark.asyncio(loop_scope="session")
async def test_decide_endpoint_mutes_kind_and_undo_endpoint_reopens(pool, clean, settings):
    brain, _ = await make_brain(pool, settings, FakeLLM())
    async with pool.acquire() as c:
        iid = await items.create(c, brain.env().sealer, run_id=None, key="diary:dup", mode="suggested", kind="整理", title="两篇重复的日记，建议留完整那篇", why="",
                                 action={"type": "none"}, status="open", did="比对过了", due=date(2026, 11, 13),
                                 choices=[{"label": "留完整那篇", "does": "accept"}, {"label": "两篇都留", "does": "reject"}], recommend=1)
    h = {"Origin": settings.origin}
    with TestClient(server.build_app(settings.model_copy(update={"dev_owner": True})), client=("127.0.0.1", 5000)) as tc:
        card = next(i for i in tc.get("/api/butler", headers=h).json()["pending"] if i["id"] == iid)
        assert card["did"] == "比对过了" and card["options"][0] == {"label": "留完整那篇", "does": "accept", "recommended": True} and card["due"] == "2026-11-13"
        r = tc.post(f"/api/butler/items/{iid}/decide", json={"decision": "reject", "reason": items.MUTE_REASON}, headers=h)
        assert r.status_code == 200 and r.json()["item"]["muted_kind"] is True
        assert all(i["id"] != iid for i in tc.get("/api/butler", headers=h).json()["pending"])
        r = tc.post(f"/api/butler/items/{iid}/undo", json={}, headers=h)
        assert r.status_code == 200 and r.json()["item"]["status"] == "open"
        assert any(i["id"] == iid for i in tc.get("/api/butler", headers=h).json()["pending"])


# ---- 2026-11-11 邮件提醒也按定事卡出（ACT-501 / D5.1）----

def test_mail_reminders_all_create_say_cards_statically():
    """mail.py 里每一处 items.create 都带 did 和 choices（评分脚本用同样的 ast 检查）。"""
    import ast
    from pathlib import Path

    tree = ast.parse((Path(server.__file__).parent / "mail.py").read_text(encoding="utf-8"))
    total = card = 0
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "create" \
                and isinstance(node.func.value, ast.Name) and node.func.value.id in ("items", "butler_items"):
            total += 1
            if {"did", "choices"} <= {kw.arg for kw in node.keywords if kw.arg}:
                card += 1
    assert total == 2 and card == total


def test_remind_card_is_valid_and_falls_back_on_ugly_input():
    from hakoniwa import mail

    ok = mail._remind_card("Anthropic 2026-11-10 续费", "翻了邮箱收据：上次 2026-10-10 扣过款。", "从邮箱收据识别到的周期订阅。",
                           [("来信", "Anthropic · Claude Max")], "有一笔订阅快续费了")
    assert ok["title"] == "Anthropic 2026-11-10 续费" and len(ok["choices"]) == 3 and ok["evidence"][0]["label"] == "来信"
    # 含英文/下划线商家名或编号时保留真实标题，不再被抹成通用废话
    kept = mail._remind_card("学校：请确认 hk_pulse 提交了吗", "读了这组邮件。", "首页点「替我办」。",
                              [("来信", "请确认 hk_pulse 有没有提交？")], "有一封重要邮件要处理")
    assert kept["title"] == "学校：请确认 hk_pulse 提交了吗" and "hk_pulse" in kept["evidence"][0]["text"] and "？" not in kept["evidence"][0]["text"]


@pytest.mark.asyncio(loop_scope="session")
async def test_mail_post_extract_events_stores_say_cards(pool, clean, settings):
    from hakoniwa import mail
    from hakoniwa.seal import Sealer

    sealer = Sealer(settings.seal_key.get_secret_value())
    today_ = date(2026, 11, 6)
    async with pool.acquire() as c:
        await c.execute("INSERT INTO mail_accounts(email, refresh_token, scope, connected_by) VALUES ('me@example.com', 'tok', 's', 'owner')")
        await c.execute("INSERT INTO mail_messages(id, account, received_at, sender_domain, subject, body, status) VALUES ('m1', 'me@example.com', now(), 'anthropic.com', '', '', 'done')")
        await c.execute(
            """INSERT INTO charges(message_id, account, merchant, product, kind, amount, currency, period, charged_on, next_renewal, note)
               VALUES ('m1', 'me@example.com', 'Anthropic', 'Claude Max', 'subscription', 200, 'USD', 'month', '2026-10-10', '2026-11-10', ''),
                      ('m1', 'me@example.com', 'Apple_Store', '配件', 'one_time', 15800, 'JPY', 'none', '2026-11-05', NULL, '')""")
        assert (await mail.post_extract_events(c, sealer, today_))["suggestions"] == 2
        rows = await c.fetch("SELECT title, why, did, evidence, choices, recommend FROM butler_items WHERE key LIKE 'renew:%' OR key LIKE 'charge-big:%'")
    assert len(rows) == 2
    for r in rows:
        title, why, did = sealer.open(r["title"]), sealer.open(r["why"]), sealer.open(r["did"])
        choices, evidence = json.loads(sealer.open(r["choices"])), json.loads(sealer.open(r["evidence"]))
        assert title and did and evidence and 1 <= len(choices) <= 3 and r["recommend"] == 1


@pytest.mark.asyncio(loop_scope="session")
async def test_her_line_is_not_silenced_by_offers_quiet_or_held(pool, clean, settings):
    """W1-7：助手主动发来的未读消息不再被 offers.held 静音 7 天或 3 小时冷却封口。"""
    from datetime import datetime, timedelta, timezone
    from hakoniwa import offers, plain_chat, say
    from hakoniwa.seal import Sealer

    sealer = Sealer(settings.seal_key.get_secret_value())
    now = datetime(2026, 11, 23, 9, 0, tzinfo=timezone.utc)
    async with pool.acquire() as c:
        # 即使显式 mute 让 offers.held 非空，助手主动发来的未读消息依然正常显示
        await offers.mute(c, offers.SAY, True, "owner:test")
        assert await offers.held(c, "owner:test", offers.SAY, now) != ""
        await plain_chat.post_from_her(
            c, sealer, text="刚把今天的日程和邮件帮你过了一遍，有两件事需要留意。", topic="morning"
        )
        got = await say.her_line(c, sealer, "owner:test", now)
    assert got["offer"] is not None and got["quiet"] == ""
    assert "日程和邮件" in got["offer"]["line"]
