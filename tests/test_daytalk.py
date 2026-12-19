"""聊天即日记（2026-11-10）：用户在对话里说的话由程序按天收起来，晚间整理写成当天的日记。模型是假的。"""

from __future__ import annotations

import json
from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

import pytest

from hakoniwa import daytalk, domains
from hakoniwa import confirm_cards as items
from hakoniwa.seal import Sealer

from test_butler import OWNER, FakeLLM, make_brain

TZ = ZoneInfo("Asia/Tokyo")
TODAY = date(2026, 11, 8)


async def said(pool, sealer, text: str, at: datetime, job: str = "ask", trigger: str = "owner") -> int:
    async with pool.acquire() as c:
        return await c.fetchval("INSERT INTO butler_runs(job, trigger, model, input, status, started_at) VALUES ($1, $2, 'm', $3, 'done', $4) RETURNING id",
                                job, trigger, sealer.seal(text), at)


def at(hour: int, minute: int = 0, day: date = TODAY) -> datetime:
    return datetime.combine(day, time(hour, minute), TZ)


def test_day_starts_at_midnight():
    assert daytalk.diary_date(at(0, 0)) == TODAY
    assert daytalk.diary_date(at(3, 59)) == TODAY
    assert daytalk.diary_date(at(23, 59)) == TODAY
    assert daytalk.diary_date(at(23, 59, TODAY - timedelta(days=1))) == TODAY - timedelta(days=1)


@pytest.mark.asyncio(loop_scope="session")
async def test_lines_keep_only_what_the_owner_said_that_day(pool, clean, settings):
    sealer = Sealer(settings.seal_key.get_secret_value())
    early = await said(pool, sealer, "凌晨还在想音乐播放器的事", at(0, 30, TODAY))                         # 自然日 00:30，算今天
    a = await said(pool, sealer, "今天去了下北泽，有点累但是很开心", at(15))
    await said(pool, sealer, "【意图】聊聊待办\n请先核对当前待办……", at(16))                         # 按钮触发的，不是他说的
    b = await said(pool, sealer, "【意图】还没想好\n你之前主动问我：「论文卡在哪了」。\n我现在回答你：「还没想好怎么写实验部分」。\n请按我的回答处理（resolve_item decision=answer），再用一两句话告诉我记好了什么。", at(17))
    await said(pool, sealer, "别人经爱丽丝说的话", at(18), trigger="key:alice")                     # 外部通道不算
    await said(pool, sealer, "", at(18, 30), job="mentor")                                          # 没说话
    await said(pool, sealer, "第二天凌晨两点半的话", at(2, 30, TODAY + timedelta(days=1)))          # 次日自然日，不算今天
    await said(pool, sealer, "第二天早上的话", at(9, 0, TODAY + timedelta(days=1)))
    async with pool.acquire() as c:
        got = await daytalk.lines(c, sealer, TODAY, TZ)
    assert [x["run_id"] for x in got] == [early, a, b]
    assert got[2]["text"] == "还没想好怎么写实验部分" and got[2]["asked"] == "论文卡在哪了" and got[1]["at"] == "15:00"


@pytest.mark.asyncio(loop_scope="session")
async def test_wsl_companion_bridge_and_levenshtein_092_hard_gate(pool, clean, settings):
    """ACT-105：打通箱庭对话 + WSL 虹夏书房续聊与上下文摘要；引文硬核验通过逐字子串或归一化 Levenshtein >= 0.92，
    严格拦截虹夏书房她自己的话、同学群他人发言以及相似度 < 0.92 的改写编造，落库 journal(source='talk')。"""
    sealer = Sealer(settings.seal_key.get_secret_value())
    async with pool.acquire() as c:
        # 1. 箱庭网页本人原话
        r_web = await c.fetchval(
            "INSERT INTO butler_runs(job, trigger, model, input, status, started_at) VALUES ('ask', 'owner', 'm', $1, 'done', $2) RETURNING id",
            sealer.seal("下午把修士论文第三章的实验基线全部跑完了，心里踏实不少。"), at(15, 10),
        )
        # 2. WSL 虹夏书房主动带来的内容（nijika-home/brought，属于虹夏自己的话，只能进 wsl_context，绝不能当设计约定）
        await c.execute(
            "INSERT INTO events(source, kind, hash, occurred_at, actor, title, payload, urgency) VALUES ('nijika-home','brought','wb1',$1,'nijika-home-out',$2,$3,'urgent')",
            at(19, 0),
            sealer.seal("虹夏带了一样东西给你"),
            sealer.seal(json.dumps({"date": TODAY.isoformat(), "text": "我今天翻了你上周的笔记，觉得你最怕的是白忙一场"}, ensure_ascii=False)),
        )
        # 3. 用户在箱庭回答 WSL 虹夏书房的那一句（hermes-nijika bridge）
        r_wsl = await c.fetchval(
            "INSERT INTO butler_runs(job, trigger, model, input, summary, status, started_at, finished_at) VALUES ('ask', 'owner', 'hermes-nijika', $1, $2, 'done', $3, $4) RETURNING id",
            sealer.seal("你之前主动问我：「觉得你最怕的是白忙一场」。\n我现在回答你：「确实，只要每天能看到一点推进就不会慌了」。"),
            sealer.seal("嗯，那我们把每天做成的留个脚印。"),
            at(19, 20),
            at(19, 21),
        )
        # 4. 兜底 hakoniwa-reply 事件（当尚未绑定已有 run_id 时也不漏采）
        ev_reply = await c.fetchval(
            "INSERT INTO events(source, kind, hash, occurred_at, actor, title, payload, urgency) VALUES ('hakoniwa-reply','brought','hr1',$1,'owner','',$2,'quiet') RETURNING id",
            at(20, 5),
            sealer.seal(json.dumps({"title": "今晚早点休息", "answer": "今晚十一点半前一定关电脑睡觉"}, ensure_ascii=False)),
        )
        # 5. 群聊他人发言（heard）
        await c.execute(
            "INSERT INTO events(source, kind, hash, occurred_at, actor, title, payload, urgency) VALUES ('qq','heard','qh1',$1,'collector:qq','',$2,'quiet')",
            at(20, 30),
            sealer.seal(json.dumps({"name": "师兄", "text": "我的论文第四章今天终于定稿交上去了"}, ensure_ascii=False)),
        )

        pack = await daytalk.pack_daytalk(c, sealer, TODAY, TZ)
        assert [x["run_id"] for x in pack["lines"]] == [r_web, r_wsl, -ev_reply]
        assert pack["lines"][1]["where"] == "虹夏书房" and pack["lines"][1]["asked"] == "觉得你最怕的是白忙一场"
        assert len(pack["wsl_context"]) == 2 and any("最怕的是白忙一场" in x["summary"] for x in pack["wsl_context"])

        # Wave B 解绑：拆除滑窗 Levenshtein 硬核验，quotes 可选且尽力关联 run_id，不再因轻微转述拒收整篇日记
        hit, bad = daytalk.match_quotes(["只要每天能看到一点推进就不会慌了", "转述概括"], pack["lines"])
        assert r_wsl in hit and bad == ["转述概括"]

        saved = await daytalk.save_talk_diary(
            c, sealer, on_date=TODAY, tz=TZ,
            quotes=["下午把修士论文第三章的实验基线全部跑完了！心里踏实不少", "只要每天能看到一点推进就不会慌了", "今晚十一点半前一定关电脑睡觉"],
            body="下午跑完了论文第三章的实验基线，和虹夏聊完觉得每天看到一点推进就不慌了，打算十一点半前睡。",
            mood=4,
        )
        assert saved["ok"], saved
        j_row = await c.fetchrow("SELECT * FROM journal WHERE id=$1", saved["journal"])
        assert j_row["source"] == "talk" and j_row["on_date"] == TODAY and j_row["mood"] == 4
        assert sorted(j_row["run_ids"]) == sorted([r_web, r_wsl, -ev_reply])


@pytest.mark.asyncio(loop_scope="session")
async def test_words_typed_with_focus_context_are_the_owners_words(pool, clean, settings):
    """回归（2026-11-15 体验审查）：台面就地说话栏、看着某一页说的话被包成「【意图】…\\n【当前专注上下文】…\\n设计约定：…」，
    日记程序见到【意图】开头就当成按钮触发、整句丢掉：近 7 天这样说的 21 句全没进一日复盘和日记。
    借这个入口验收的话（设计约定以【验收】开头）仍然不收。"""
    sealer = Sealer(settings.seal_key.get_secret_value())

    def wrapped(words: str) -> str:
        return (f"【意图】{words}\n【当前专注上下文】桌面应用「当下台面」；当前视图：「当下台面」。"
                f"若预期「这个」「这条」「他/她」「这笔」等指代而未复述名字，默认指代该专注对象（需要更多字段可用对应编号查询）。\n设计约定：{words}")
    mine = await said(pool, sealer, wrapped("每个月固定订阅还有谷歌的20X Ultra"), at(10))
    await said(pool, sealer, wrapped("【验收】现在几点了？"), at(11))
    async with pool.acquire() as c:
        got = await daytalk.lines(c, sealer, TODAY, TZ)
    assert [x["run_id"] for x in got] == [mine]
    assert got[0]["text"] == "每个月固定订阅还有谷歌的20X Ultra"


@pytest.mark.asyncio(loop_scope="session")
async def test_save_talk_diary_allows_next_day_interview_when_day_had_no_chat(pool, clean, settings):
    """回归（2026-11-23）：周六没在箱庭说过话、次日凌晨通过日记采访补说时，允许正常落库并核验次日采访原话。"""
    sealer = Sealer(settings.seal_key.get_secret_value())
    next_day = TODAY + timedelta(days=1)
    r_next = await said(
        pool, sealer,
        "今天见的是郭子豪，我们倒是已经确定合作了，各自去做各自擅长的事情。",
        at(3, 21, next_day),
    )
    async with pool.acquire() as c:
        saved = await daytalk.save_talk_diary(
            c, sealer, on_date=TODAY, tz=TZ,
            quotes=["我们倒是已经确定合作了", "完全编造的一句没说过的话"],
            body="周六出门见了郭子豪，把合作定下来了。",
            mood=4,
        )
        assert saved["ok"], saved
        row = await c.fetchrow("SELECT * FROM journal WHERE id=$1", saved["journal"])
        body_plain = sealer.open(row["body"])
        assert row["on_date"] == TODAY and row["source"] == "talk"
        assert r_next in row["run_ids"]
        assert "我们倒是已经确定合作了" in body_plain
        assert "完全编造的一句没说过的话" not in body_plain


@pytest.mark.asyncio(loop_scope="session")
async def test_drill_archive_thread_runs_are_excluded_from_lines_and_wsl_context(pool, clean, settings):
    """回归（2026-11-27 现场信号 words_batch:895）：【演练归档】会话里的拟真提问与回复
    即使单句不带【验收】前缀，也不得混入本人原话（daytalk.lines / 日页 / 复盘 / 自进化）与 wsl_context。"""
    sealer = Sealer(settings.seal_key.get_secret_value())
    async with pool.acquire() as c:
        drill_tid = await c.fetchval(
            "INSERT INTO chat_threads(title, archived) VALUES ($1, true) RETURNING id",
            sealer.seal("【演练归档】拟真多轮聊天体检"),
        )
        real_tid = await c.fetchval(
            "INSERT INTO chat_threads(title, archived) VALUES ($1, false) RETURNING id",
            sealer.seal("虹夏"),
        )
        r_drill_1 = await c.fetchval(
            "INSERT INTO butler_runs(job, trigger, model, input, summary, status, started_at, finished_at) VALUES ('ask','owner','hermes-nijika',$1,$2,'done',$3,$4) RETURNING id",
            sealer.seal("现在几点啦？明天上午我有没有什么日程安排？"),
            sealer.seal("现在是凌晨 3:33，明天上午日历空着。"),
            at(3, 33),
            at(3, 34),
        )
        r_drill_2 = await c.fetchval(
            "INSERT INTO butler_runs(job, trigger, model, input, summary, status, started_at, finished_at, thread_id) VALUES ('ask','owner','hermes-nijika',$1,$2,'done',$3,$4,$5) RETURNING id",
            sealer.seal("刚躺下准备眯一会儿 （手表抬腕口述｜心率 68 · HRV 31ms）"),
            sealer.seal("记下了，明天提醒你。"),
            at(3, 35),
            at(3, 36),
            r_drill_1,
        )
        r_real = await c.fetchval(
            "INSERT INTO butler_runs(job, trigger, model, input, summary, status, started_at, finished_at) VALUES ('ask','owner','hermes-nijika',$1,$2,'done',$3,$4) RETURNING id",
            sealer.seal("再来一张 我喜欢的画风"),
            sealer.seal("好呀，第二张换个角度来画。"),
            at(3, 51),
            at(3, 54),
        )
        for tid, rid, u_txt in (
            (drill_tid, r_drill_1, "现在几点啦？"),
            (drill_tid, r_drill_2, "刚躺下准备眯一会儿"),
            (real_tid, r_real, "再来一张 我喜欢的画风"),
        ):
            u_mid = await c.fetchval(
                "INSERT INTO chat_messages(thread_id, role, speaker, parts, status) VALUES ($1,'user','user',$2,'done') RETURNING id",
                tid,
                sealer.seal(json.dumps([{"type": "text", "text": u_txt}], ensure_ascii=False)),
            )
            await c.execute(
                "INSERT INTO chat_messages(thread_id, parent_id, role, speaker, parts, status, run_id) VALUES ($1,$2,'assistant','nijika',$3,'done',$4)",
                tid,
                u_mid,
                sealer.seal(json.dumps([{"type": "text", "text": "收到"}], ensure_ascii=False)),
                rid,
            )

        got_lines = await daytalk.lines(c, sealer, TODAY, TZ)
        got_wsl = await daytalk.wsl_context(c, sealer, TODAY, TZ)

    assert [x["run_id"] for x in got_lines] == [r_real]
    assert got_lines[0]["text"] == "再来一张 我喜欢的画风"
    assert [x["summary"] for x in got_wsl] == ["好呀，第二张换个角度来画。"]
