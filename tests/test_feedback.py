"""「他怎么接的你」反馈包（hakoniwa/feedback.py）进 nijika_context。

2026-11-13 给虹夏出复盘题时，她要翻几十次工具、去读落盘的原始输出才拼出用户对她的反应，
而且程序批量清理掉的卡片和「他没理」看起来一样。这里验证：上下文里直接有这一包，
他亲手定的、没回应过期的、系统清理的分开数；同学群的话不算他对她说的；纠正过的理解带着他的纠正。
"""

from __future__ import annotations

import json
from datetime import UTC, date, datetime, timedelta
from types import SimpleNamespace

import pytest

from hakoniwa import feedback, mcp_tool_output, nijika_mcp
from hakoniwa import offers
from hakoniwa.seal import Sealer

NOW = datetime(2026, 11, 13, 1, 0, tzinfo=UTC)          # 东京 10:00
TODAY = date(2026, 11, 13)


def test_lesson_method_only_shares_a_complete_sourced_summary():
    def method(summary="先查原件", title="邮件", evidence="回读记录"):
        body = feedback.lesson_body(summary, evidence, "留给复盘看", title)
        assert "留给复盘看" in body
        return feedback.lesson_method(body)

    assert method() == ("邮件", "先查原件")
    assert method(evidence="原件\n附录") == ("邮件", "先查原件")
    assert method(summary="查" * 180) == ("邮件", "查" * 180)
    for text in ("", "两行\n提示", "查" * 181):
        assert method(summary=text) is None
    assert method(title="") is None
    assert method(title="话题\n另起一行") is None
    assert method(evidence="") is None
    assert feedback.lesson_method("经验假设（不是用户决定）：老笔记\n来源与结果：过往记录") is None


@pytest.mark.asyncio(loop_scope="session")
async def test_review_in_mcp_preview_keeps_mark_and_how_to_revisit_it(pool, clean, settings, tmp_path):
    from hakoniwa.auth import Principal

    seal = Sealer(settings.seal_key.get_secret_value())
    who = Principal("key", "test", frozenset({"read", "write", "sealed", "nijika"}), "test")
    ctx = await nijika_mcp.nijika_context_op(_state(pool, seal), who, sections="portrait")
    review = ctx["his_response"]
    key = "lesson:mail:practice"
    review["message_marks"]["not_landed"] = [{"i_said": "上次的答复", "lesson_at_claim": key}]
    review["his_words"] = [{"text": "原话" * 150} for _ in range(30)]
    for size in (1, 3, 8):
        ctx["portrait"] = {"items": [
            {f"field{n}": "材料" * 400 for n in range(size)} for _ in range(7)
        ]}
        preview = mcp_tool_output.bound_mcp_tool_output(
            ctx, tool_name="hakoniwa_nijika_context", owner_actor="key:test", policy_id="nijika",
            blob_dir=tmp_path, sealer=seal,
        )
        assert preview["_artifact_overflow"]["persisted"]
        visible = preview["his_response"]
        assert visible["message_marks"]["not_landed"][0]["lesson_at_claim"] == key
        if size == 1:
            assert visible["how_to_read"] == feedback.HOW_TO_READ
        for term in ("lesson_at_claim", "op='learn'", "title", "summary", "evidence"):
            assert term in visible["how_to_read"]


@pytest.mark.asyncio(loop_scope="session")
async def test_same_song_silence_playback_star_and_refusal(pool, clean):
    async with pool.acquire() as c:
        for outcome, action in [("shown", ""), ("ignored", ""), ("adopted", "music.star"), ("rejected", "music.undo_picks")]:
            o = await offers.log(c, "owner:x", offers.offer("music.continue", "接着放吧"), song_id="test-song")
            if outcome != "shown":
                assert await offers.decide(c, "owner:x", o["id"], outcome, action)
        for old_action in ("kept", ""):
            await c.execute("""INSERT INTO nijika_offers(owner,kind,song_id,line,options,outcome,action)
                VALUES ('owner:x','music.continue','test-song','旧记录','[]','adopted',$1)""", old_action)
        row, = await feedback.offer_stats(c)
        assert (row["shown"], row["ignored"], row["starred"], row["adopted"], row["rejected"], row["unknown"]) == (6, 2, 1, 1, 1, 1)
        assert (await offers.stats(c, "owner:x"))["kinds"][0]["adoption"] == .5


def _state(pool, sealer):
    brain = SimpleNamespace(now_fn=lambda: NOW, today_fn=lambda: TODAY, settings=SimpleNamespace(timezone="Asia/Tokyo"))
    return SimpleNamespace(pool=pool, sealer=sealer, brain=brain)


async def _card(conn, sealer, *, kind, title, status, decided_by, answer=None, mode="suggested", days_ago=1):
    action = {"type": "inquire", "question": title}
    if answer:
        action["answer"] = answer
    created = NOW - timedelta(days=days_ago)
    await conn.execute(
        """INSERT INTO butler_items (key, mode, kind, title, why, action, undo, status, created_at, decided_at, decided_by)
           VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11)""",
        f"t:{abs(hash(title))}", mode, kind, sealer.seal(title), sealer.seal(""), sealer.seal(json.dumps(action, ensure_ascii=False)),
        sealer.seal("{}"), status, created, None if status == "open" else created + timedelta(hours=2), decided_by)


async def _said(conn, sealer, at, text, *, where=None):
    if where == "同学群":
        await conn.execute("INSERT INTO events (source, kind, title, payload, occurred_at, hash, actor) VALUES ('qq','said',$1,$2,$3,$4,'qq')",
                           sealer.seal(""), sealer.seal(json.dumps({"text": text}, ensure_ascii=False)), at, f"qq-{abs(hash(text))}")
        return
    await conn.execute("INSERT INTO butler_runs (job, trigger, model, input, started_at, status) VALUES ('ask','owner','hermes-nijika',$1,$2,'done')",
                       sealer.seal(text), at)


@pytest.mark.asyncio(loop_scope="session")
async def test_context_carries_his_response_split_by_who_decided(pool, clean, settings):
    sealer = Sealer(settings.seal_key.get_secret_value())
    async with pool.acquire() as conn:
        await _card(conn, sealer, kind="叩问", title="要不要把旧日记里的两篇重复删掉", status="rejected", decided_by="owner:passkey:Mac · Chrome",
                    answer="这种小事你自己定就行，别问我")
        await _card(conn, sealer, kind="叩问", title="论文这周推进了吗", status="expired", decided_by="reach")
        await _card(conn, sealer, kind="提醒", title="系统清掉的旧提醒", status="expired", decided_by="p1-cleanup")
        await _card(conn, sealer, kind="提醒", title="PayPay 卡信息确认", status="accepted", decided_by="owner:passkey:iPhone")
        await _card(conn, sealer, kind="提醒", title="十五天前的", status="rejected", decided_by="owner", days_ago=20)
        await _card(conn, sealer, kind="派活", title="自己做掉的事", status="done", decided_by=None, mode="done")
        await conn.execute("INSERT INTO nijika_offers (owner, kind, line, options, outcome, shown_at) VALUES ('owner:x','music.first','听这首？','[]','ignored',$1)",
                           NOW - timedelta(hours=3))
        await conn.execute(
            """INSERT INTO portrait_items (facet, text, quotes, status, correction, created_on, seen_at, basis, decided_at, decided_by)
               VALUES ('focus', $1, '[]', 'corrected', $2, $3, $3, 'recent', $4, 'owner')""",
            sealer.seal("最近在意开包小游戏"), sealer.seal("那是上周的事了，现在在忙箱庭"), TODAY, NOW - timedelta(days=1))
        await _said(conn, sealer, NOW - timedelta(hours=2), "你说的有些事已经被解决了，先看最新进展再说")
        await _said(conn, sealer, NOW - timedelta(hours=1), "群里随便聊的话", where="同学群")

    from hakoniwa.auth import Principal
    who = Principal(kind="key", name="test", scopes=frozenset({"read", "write", "sealed", "mail", "nijika"}), via="test")
    ctx = await nijika_mcp.nijika_context_op(_state(pool, sealer), who)
    hr = ctx["his_response"]
    assert "enc:" not in str(hr)

    cards = hr["cards"]
    assert cards["by_him"]["叩问"] == {"took": 0, "passed": 1}
    assert cards["by_him"]["提醒"] == {"took": 1, "passed": 0}          # 20 天前那张不在 14 天窗口里
    assert cards["lapsed"] == {"叩问": 1}
    assert cards["by_system"] == {"提醒": 1}                             # 程序清理的不算他的态度
    assert {(c["offer"], c["outcome"]) for c in cards["recent_choices"]} == {
        ("PayPay 卡信息确认", "accepted"), ("要不要把旧日记里的两篇重复删掉", "rejected")}
    not_taken = {c["title"]: c for c in cards["recent_not_taken"]}
    assert not_taken["要不要把旧日记里的两篇重复删掉"]["his_answer"] == "这种小事你自己定就行，别问我"
    assert not_taken["论文这周推进了吗"]["how"] == "lapsed"
    assert "系统清掉的旧提醒" not in not_taken and "自己做掉的事" not in not_taken

    words = [w["text"] for w in hr["his_words"]]
    assert "你说的有些事已经被解决了，先看最新进展再说" in words
    assert "群里随便聊的话" not in words

    assert hr["offers"][0]["kind"] == "music.first" and hr["offers"][0]["ignored"] == 1
    assert hr["portrait_corrections"][0]["his_correction"] == "那是上周的事了，现在在忙箱庭"
    assert "lesson:" in hr["how_to_read"]


@pytest.mark.asyncio(loop_scope="session")
async def test_one_broken_part_does_not_sink_the_pack(pool, clean, settings, monkeypatch):
    sealer = Sealer(settings.seal_key.get_secret_value())

    async def boom(conn):
        raise RuntimeError("offers 表坏了")

    monkeypatch.setattr(feedback, "offer_stats", boom)
    async with pool.acquire() as conn:
        out = await feedback.block(conn, sealer, NOW, __import__("zoneinfo").ZoneInfo("Asia/Tokyo"))
    assert out["offers"] == {"unavailable": "RuntimeError：这次没取到"}
    assert isinstance(out["cards"], dict) and isinstance(out["his_words"], list)


@pytest.mark.asyncio(loop_scope="session")
async def test_pack_shows_which_of_her_songs_he_cut_short_desk_marks_and_unshipped_work(pool, clean, settings):
    """第二版：她 11-13 复盘说看不到「哪首是我排的、切歌是嫌弃还是听完」、台面卡点没点、交付最后的下场。"""
    import uuid
    sealer = Sealer(settings.seal_key.get_secret_value())
    now = datetime.now(UTC)

    async def play(title, queued_by, outcome, listened):
        await conn.execute(
            """INSERT INTO music_plays(owner, play_id, song_id, title, artist, duration, listened, position, reason, outcome, queued_by, started_at)
               VALUES ('owner:t', $1, $2, $3, '某歌手', 200, $4, $4, 'changed', $5, $6, $7)""",
            str(uuid.uuid4()), title, title, listened, outcome, queued_by, now - timedelta(hours=1))

    async with pool.acquire() as conn:
        await play("她排的听完了", "nijika", "finished", 200)
        await play("她排的十秒就切", "nijika", "skipped", 10)
        await play("她排的听了一大半", "nijika", "partial", 150)
        await play("他自己点的切了", "user", "skipped", 5)
        await conn.execute("INSERT INTO desk_card_marks(desk_version, desk_stamp, card_id, title_sealed, verdict) VALUES (1, now(), 'c1', $1, 'hide')",
                           sealer.seal("推谷助手真机体验"))
        await conn.execute("INSERT INTO dev_deliverables(event_id, project, title, state) VALUES ('fb-1', '箱庭', '修好歌词对轴', 'deployed')")
        await conn.execute("INSERT INTO dev_deliverables(event_id, project, title, state) VALUES ('fb-2', '箱庭', '和主仓重复的修复', 'discarded')")
        out = await feedback.block(conn, sealer, NOW, __import__("zoneinfo").ZoneInfo("Asia/Tokyo"))

    m = out["music"]
    assert m["her_picks"] == {"finished": 1, "skipped": 1, "partial": 1} and m["his_picks"] == {"skipped": 1}
    assert [s["title"] for s in m["his_skips_early"]] == ["她排的十秒就切"]       # 听了一大半的不算很快切掉
    assert out["desk_marks"] == [{"title": "推谷助手真机体验", "his_mark": "hide", "at": out["desk_marks"][0]["at"]}]
    assert out["deliverables"]["by_state"] == {"deployed": 1, "discarded": 1}
    assert [d["title"] for d in out["deliverables"]["not_shipped"]] == ["和主仓重复的修复"]
    assert "没有记录" in out["how_to_read"]


@pytest.mark.asyncio(loop_scope="session")
async def test_reading_seen_sanctuary_feedback_and_cellar_brief_sheet(pool, clean, settings):
    """第三版：消除 2026-11-13 虹夏自己复盘指出的盲区——早报与阅读台制物点开记录 seen_at、自留地打开与点心反馈，以及新空间底册直接调取简报/笔记原件。"""
    from hakoniwa import cellar

    sealer = Sealer(settings.seal_key.get_secret_value())
    async with pool.acquire() as conn:
        bid = await conn.fetchval(
            "INSERT INTO briefs(kind, slug, on_date, title, body) VALUES ('自由时间制物', 'yahoo-net-audit', current_date, $1, $2) RETURNING id",
            sealer.seal("雅虎实收净额核查"),
            sealer.seal("查清了受取金額字段与手续费口径。"),
        )
        mbid = await conn.fetchval(
            "INSERT INTO briefs(kind, on_date, title, body) VALUES ('早报', current_date, $1, $2) RETURNING id",
            sealer.seal("先把昨天漏掉的午饭补上"),
            sealer.seal("早上好，今天先歇一歇。"),
        )
        await conn.execute(
            """INSERT INTO sanctuary_creations(slug, kind, title, nijika_words, code_html, seen_at, user_heart)
               VALUES ('mercari-net-calc', 'mini_tool', '煤炉净额速算', '顺手算实收', '<p>ok</p>', now(), 1)"""
        )
        await conn.execute(
            "INSERT INTO butler_notes(key, body, by_user) VALUES ('lesson:care:desk-pacing', $1, false)",
            sealer.seal("白天台面绝不挂夜晚措辞"),
        )

        # 非本人读取不打已读标记；本人打开底册简报原件时自动记录 seen_at
        sheet_guest = await cellar.get_cellar_sheet(conn, sealer, kind="brief", ident=str(bid), mark_seen=False)
        assert sheet_guest and sheet_guest["title"] == "雅虎实收净额核查"
        assert await conn.fetchval("SELECT seen_at FROM briefs WHERE id=$1", bid) is None

        sheet_owner = await cellar.get_cellar_sheet(conn, sealer, kind="making", ident="yahoo-net-audit", mark_seen=True)
        assert sheet_owner and "受取金額" in sheet_owner["body_text"]
        assert await conn.fetchval("SELECT seen_at FROM briefs WHERE id=$1", bid) is not None

        note_sheet = await cellar.get_cellar_sheet(conn, sealer, kind="note", ident="lesson:care:desk-pacing")
        assert note_sheet and "白天台面绝不挂夜晚措辞" in note_sheet["body_text"]

    from hakoniwa.auth import Principal
    who = Principal(kind="key", name="test", scopes=frozenset({"read", "write", "sealed", "mail", "nijika"}), via="test")
    ctx = await nijika_mcp.nijika_context_op(_state(pool, sealer), who)
    hr = ctx["his_response"]
    by_title = {r["title"]: r for r in hr["reading"]}
    assert by_title["雅虎实收净额核查"]["seen_at"] is not None
    assert by_title["先把昨天漏掉的午饭补上"]["seen_at"] is None

    # 自留地只回她新做的造物（排除预置样品），带打开与点心状态
    assert hr["sanctuary"] == [{
        "slug": "mercari-net-calc",
        "kind": "mini_tool",
        "title": "煤炉净额速算",
        "seen_at": hr["sanctuary"][0]["seen_at"],
        "hearted": True,
    }]
    assert hr["sanctuary"][0]["seen_at"] is not None
    assert "insight_hint" in ctx and "dispatch(op='learn')" in ctx["learning"]["workflow"]

    # 若同一日期早报正文重写了，seen_at 重置为未读；正文未变则保留 seen_at
    async with pool.acquire() as conn:
        await conn.execute("UPDATE briefs SET seen_at = now() WHERE id = $1", mbid)
        # 用这条早报自己的日期：它是按连接时区（东京）的 current_date 建的，东京 0–9 点时和 UTC 日期差一天，
        # 拿 UTC 日期改写会写到另一行，这条断言每天早上都会失败（2026-11-14 04 点踩到）
        mdate = (await conn.fetchval("SELECT on_date FROM briefs WHERE id = $1", mbid)).isoformat()
    await nijika_mcp.nijika_brief_op(
        _state(pool, sealer), who, op="write_brief", kind="morning",
        title="先把昨天漏掉的午饭补上", body="早上好，今天先歇一歇。", on_date=mdate, merge=False, run_id=0,
    )
    async with pool.acquire() as conn:
        assert await conn.fetchval("SELECT seen_at FROM briefs WHERE id = $1", mbid) is not None
    await nijika_mcp.nijika_brief_op(
        _state(pool, sealer), who, op="write_brief", kind="morning",
        title="下午重新整理的一版", body="更新了下午的安排。", on_date=mdate, merge=False, run_id=0,
    )
    async with pool.acquire() as conn:
        assert await conn.fetchval("SELECT seen_at FROM briefs WHERE id = $1", mbid) is None


@pytest.mark.asyncio(loop_scope="session")
async def test_evolve_signals_incremental_window_and_triggers(pool, clean, settings):
    """自进化增量信号包：保留设计约定、命中真实摩擦/故障/虹夏经验，无新活动时 has_new 为 False。"""
    from zoneinfo import ZoneInfo
    from hakoniwa import ops_health

    sealer = Sealer(settings.seal_key.get_secret_value())
    tz = ZoneInfo("Asia/Tokyo")
    now = datetime.now(UTC)
    since = now - timedelta(hours=2)

    async with pool.acquire() as conn:
        # 先测空库（无新信号且无故障）→ has_new 必须为 False（零消耗刹车前提）
        empty = await feedback.evolve_signals(conn, sealer, now, tz, since=since, jobs_on={})
        assert empty["ok"] is True and empty["has_new"] is False and empty["signals"] == []

        # 写入：用户吐槽原话 + 虹夏 ux 经验 + 台面收起卡 + 外部故障
        await _said(conn, sealer, now - timedelta(minutes=30), "今天台面顶上那个提示有点遮挡，能不能改成收起来")
        await conn.execute(
            "INSERT INTO butler_notes(key, body, updated_at) VALUES ('lesson:ux:desk-clean', $1, $2)",
            sealer.seal("台面首屏别堆多余内部说明"), now - timedelta(minutes=20),
        )
        await conn.execute(
            "INSERT INTO desk_card_marks(desk_version, desk_stamp, card_id, title_sealed, verdict, created_at) VALUES (2, now(), 'c9', $1, 'hide', $2)",
            sealer.seal("旧推广卡"), now - timedelta(minutes=15),
        )
        await ops_health.record_fail(conn, "mail", "IMAP timeout", now=now - timedelta(minutes=40))
        await ops_health.record_fail(conn, "mail", "IMAP timeout", now=now - timedelta(minutes=10))
        # 自进化自身后台止损废弃单不应形成自产自销摩擦信号；普通废弃单与用户驳回单应正常进入
        await conn.execute(
            """INSERT INTO dev_deliverables(event_id, origin, project, title, state, updated_at)
               VALUES
                 ('evolve-self-disc', 'self-evolve', '箱庭', '[自进化] 自动止损单', 'discarded', $1),
                 ('t3-user-fail', 't3-wsl', '箱庭', '用户派活失败单', 'failed', $1)""",
            now - timedelta(minutes=8),
        )

        got = await feedback.evolve_signals(conn, sealer, now, tz, since=since, jobs_on={})

    assert got["ok"] is True and got["has_new"] is True
    sig_ids = {s["id"] for s in got["signals"]}
    assert "ops:mail" in sig_ids
    assert "lesson:lesson:ux:desk-clean" in sig_ids
    assert any(sid.startswith("word:") for sid in sig_ids)
    assert any(sid.startswith("desk_hide:") for sid in sig_ids)
    assert any(b["title"] == "用户派活失败单" for b in got["details"]["bad_deliverables"])
    assert not any("[自进化] 自动止损单" in b["title"] for b in got["details"]["bad_deliverables"])
    assert any("有点遮挡" in w["text"] for w in got["details"]["his_words"])
    assert "enc:" not in json.dumps(got, ensure_ascii=False)

    # 推进 since 到 now 之后（并清掉 mail 故障）→ 不再重复触发
    async with pool.acquire() as conn:
        await ops_health.record_ok(conn, "mail", now=now + timedelta(seconds=1))
        quiet = await feedback.evolve_signals(conn, sealer, now + timedelta(seconds=5), tz, since=now + timedelta(seconds=2), jobs_on={})
    assert quiet["has_new"] is False and quiet["signals"] == []


@pytest.mark.asyncio(loop_scope="session")
async def test_evolve_signals_chat_timing_reads_real_keys_and_slow_tools(pool, clean, settings):
    """chat_timing 摘要对齐 summarize_chat_timing 真实键名（n/p50_s/p90_s/first_visible_p50_ms/p90_ms/count），不再全空或 KeyError。"""
    from zoneinfo import ZoneInfo

    sealer = Sealer(settings.seal_key.get_secret_value())
    tz = ZoneInfo("Asia/Tokyo")
    now = datetime.now(UTC)
    since = now - timedelta(hours=1)
    created = now - timedelta(minutes=10)
    claimed = created + timedelta(seconds=1)
    replied = created + timedelta(seconds=65)
    timing_json = json.dumps({
        "first_progress_ms": 1200,
        "first_visible_ms": 2400,
        "api_calls": 2,
        "tools": [{"name": "mcp__alife__hakoniwa_nijika_stage", "ms": 12500}],
    })

    async with pool.acquire() as conn:
        rid = await conn.fetchval(
            """INSERT INTO butler_runs(job, trigger, model, status, input, summary, started_at, finished_at)
               VALUES ('ask', 'owner', 'hermes-nijika', 'done', $1, $2, $3, $4) RETURNING id""",
            sealer.seal("再来一个全身照吧"), sealer.seal("好了"), created, replied,
        )
        await conn.execute(
            """INSERT INTO nijika_inbox(task_kind, run_id, payload, bridge_status, created_at, claimed_at, replied_at, timing)
               VALUES ('user_chat', $1, $2, 'done', $3, $4, $5, $6::jsonb)""",
            rid, sealer.seal("{}"), created, claimed, replied, timing_json,
        )
        got = await feedback.evolve_signals(conn, sealer, now, tz, since=since, jobs_on={})

    ct = got["details"]["chat_timing"]
    assert ct["turns"] == 1
    assert ct["total_s"]["p50"] == 65.0 and ct["total_s"]["p90"] == 65.0
    assert ct["first_visible_ms"]["p50"] == 2400.0
    sig_ids = {s["id"] for s in got["signals"]}
    assert any(sid.startswith("timing:slow_turn:") for sid in sig_ids)
    assert "timing:slow_tool:mcp__alife__hakoniwa_nijika_stage" in sig_ids


@pytest.mark.asyncio(loop_scope="session")
async def test_feedback_timing_attributes_tools_only_to_current_owner_slow_turns(pool, clean, settings):
    """仅改变外部/上次/非慢轮，不应让本人慢答凭空多出工具，也不应掩盖本人慢轮的低频慢工具。"""
    from zoneinfo import ZoneInfo
    from hakoniwa import chat_timing

    now = datetime.now(UTC)
    since = now - timedelta(hours=1)
    sealer = Sealer(settings.seal_key.get_secret_value())
    async with pool.acquire() as conn:
        async def add(trigger, age_s, seconds, tools):
            created = now - timedelta(seconds=age_s)
            done = created + timedelta(seconds=seconds)
            rid = await conn.fetchval(
                """INSERT INTO butler_runs(job,trigger,model,status,input,summary,started_at,finished_at)
                   VALUES ('ask',$1,'synthetic','done',$2,$2,$3,$4) RETURNING id""",
                trigger, sealer.seal("合成"), created, done,
            )
            timing = {"first_visible_ms": seconds * 1000 - 312,
                      "tools": [{"name": name, "ms": ms} for name, ms in tools]}
            await conn.execute(
                """INSERT INTO nijika_inbox(task_kind,run_id,payload,bridge_status,created_at,claimed_at,replied_at,timing)
                   VALUES ('user_chat',$1,$2,'done',$3,$3,$4,$5::jsonb)""",
                rid, sealer.seal("{}"), created, done, json.dumps(timing),
            )

        async def report():
            got = await feedback.evolve_signals(conn, sealer, now, ZoneInfo("Asia/Tokyo"), since=since, jobs_on={})
            ct = got["details"]["chat_timing"]
            flags = [s["id"] for s in got["signals"] if s["kind"] == "slow_tool"]
            return ct, flags

        await add("owner", 600, 84, [])
        baseline, flags = await report()
        assert baseline["turns"] == 1 and baseline["first_visible_ms"]["p50"] == 83688
        assert not flags
        await add("key:alice", 500, 20, [("external", 15000)])
        await add("owner", 3600, 65, [("before", 9000)])
        await add("owner", 10, 95, [("after", 11000)])
        assert await report() == (baseline, [])
        await add("owner", 450, 19, [("short_turn", 13000)])
        ct, flags = await report()
        assert ct["turns"] == 2 and ct["slow_tools"] == [] and not flags

        # 16 个更高频的快工具，足以挤掉原来按频次截断的前 15 名。
        fast = [(f"quick{i}", 50) for i in range(16)]
        await add("owner", 300, 65, fast)
        await add("owner", 200, 75, fast + [("target", 10000)])
        ct, flags = await report()
        assert ct["turns"] == 4
        assert [t["name"] for t in ct["slow_tools"]] == ["target"]
        assert flags == ["timing:slow_tool:target"]
        overview = await chat_timing.summarize_chat_timing(conn, days=2)
        assert overview["n"] == 7 and len(overview["tools"]) == 15

        # 反馈仍只列最近五个慢轮，不能把第六轮的工具安到这五个头上。
        await add("owner", 1200, 90, [("older_slow", 18000)])
        await add("owner", 1050, 90, [])
        await add("owner", 900, 90, [])
        ct, flags = await report()
        assert ct["turns"] == 7 and flags == ["timing:slow_tool:target"]


@pytest.mark.asyncio(loop_scope="session")
async def test_evolve_signals_ongoing_ops_and_stale_jobs_do_not_retrigger_after_since(pool, clean, settings, monkeypatch):
    """持续外部故障（如 S10 离线）和早已停摆的任务仅在首次越过 since 窗口时触发一次，推进 since 后保留在 details 但不再反复触发；恢复后再新开才重新触发。"""
    from zoneinfo import ZoneInfo
    from hakoniwa import jobs_registry, ops_health

    sealer = Sealer(settings.seal_key.get_secret_value())
    tz = ZoneInfo("Asia/Tokyo")
    now = datetime.now(UTC)

    async with pool.acquire() as conn:
        await ops_health.record_fail(conn, "s10_phone_guard", "19080 不通", now=now - timedelta(minutes=50))
        await ops_health.record_fail(conn, "s10_phone_guard", "19080 不通", now=now - timedelta(minutes=40))

        # 1) 故障在 since 之后打开 → 首次命中触发
        first = await feedback.evolve_signals(conn, sealer, now, tz, since=now - timedelta(hours=2), jobs_on={})
        assert first["has_new"] is True
        assert [s["id"] for s in first["signals"]] == ["ops:s10_phone_guard"]

        # 2) 同一故障继续连败、since 已推进到 open_since 之后 → details 如实保留，但 signals 不再重复唤醒
        await ops_health.record_fail(conn, "s10_phone_guard", "19080 不通（连败）", now=now - timedelta(minutes=5))
        ongoing = await feedback.evolve_signals(conn, sealer, now, tz, since=now - timedelta(minutes=20), jobs_on={})
        assert ongoing["has_new"] is False and ongoing["signals"] == []
        assert any(o["key"] == "s10_phone_guard" and o["fails"] == 3 for o in ongoing["details"]["ops_open"])

        # 3) 恢复后再次新开故障 → open_since 晚于 since，重新触发一次
        await ops_health.record_ok(conn, "s10_phone_guard", now=now + timedelta(minutes=1))
        await ops_health.record_fail(conn, "s10_phone_guard", "再次断连", now=now + timedelta(minutes=2))
        await ops_health.record_fail(conn, "s10_phone_guard", "再次断连", now=now + timedelta(minutes=3))
        reopened = await feedback.evolve_signals(
            conn, sealer, now + timedelta(minutes=4), tz, since=now, jobs_on={},
        )
        assert reopened["has_new"] is True
        assert [s["id"] for s in reopened["signals"]] == ["ops:s10_phone_guard"]

        # 4) stale_jobs 同理：早已停摆的留在 details 不重复触发，since 后新越过阈值的正常触发
        await ops_health.record_ok(conn, "s10_phone_guard", now=now + timedelta(minutes=5))

        async def fake_jobs_health(_conn, _on):
            return {
                "ok": False,
                "stale": ["old_job", "old_failed_mail", "fresh_job"],
                "jobs": [
                    {"name": "old_job", "state": "stale", "age": 7200, "stale_after": 960},
                    {"name": "old_failed_mail", "state": "failed", "age": 7200, "stale_after": 960},
                    {"name": "fresh_job", "state": "stale", "age": 1200, "stale_after": 960},
                ],
            }

        monkeypatch.setattr(jobs_registry, "health", fake_jobs_health)
        job_pack = await feedback.evolve_signals(
            conn, sealer, now + timedelta(minutes=6), tz, since=now - timedelta(minutes=24), jobs_on={},
        )
        assert job_pack["details"]["stale_jobs"] == ["old_job", "old_failed_mail", "fresh_job"]
        assert [s["id"] for s in job_pack["signals"]] == ["job:fresh_job"]
