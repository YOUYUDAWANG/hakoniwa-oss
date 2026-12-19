"""一日复盘里只放这一天发生在他身上的事，用人看得懂的话（2026-11-15 回归，素材取自 11-14 的真实情况，人名换掉）。

11-14 的时间线上看到的：
- 凌晨 04:27「这是聊天组件上线验收。请仅用 terminal 执行 printf chat-ui-ok…」，是 agent 借对话框做验收发的，进了时间线和自动日记；
- 随身总结露出 analysis / chunkIDs / UUID / 整段逐句转写（end：2026-11-14T15:13:29…），标题写着「在地点5…」，时间是同步时刻不是发生时刻；
- 凌晨 02:45 挂着 10 份作废、重做中的工坊交付，写着 revising / discarded；
- 地名是「23-1, Kanda Nishikicho 3-Chōme」，录音标题拿门牌地址当名字；
- 足迹第 1 站标题是内神田，下面却写着南麻布；
- 「声音 29：……」没被当成说话人，整句连前缀一起当成了正文。
"""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
import json
from zoneinfo import ZoneInfo

import pytest

from hakoniwa import daytalk, domains, place_names, review_hub
from hakoniwa.seal import Sealer

JST = ZoneInfo("Asia/Tokyo")
DAY = date(2026, 11, 14)
C1, C2 = "603FAF9F-919C-47BC-9F88-F93B8134AFFD", "C08E7BA4-917C-485E-B4D4-79073F9507E3"

CHUNK_SUMMARY = f"""analysis：
  addressings：
    - callQuote：老王大哥，你儿子要不要来参加一下？
      callerSpeaker：0
      term：老王大哥
  analyzedAt：2026-11-14T17:30:59.452+09:00
  noCommitmentReason：对话均为聚会落座寒暄。
at：2026-11-14T15:09:00.982+09:00
chunkIDs：- {C1}
kind：chunkSummaries
text：在朋友新办公室参加社区活动，大家落座闲聊后进行换座破冰与自我介绍。"""

PERIOD_CARD = f"""at：2026-11-14T15:09:00.982+09:00
chunkIDs：
  - {C1}
  - {C2}
conversationIDs：
  - {C1}@0
end：2026-11-14T15:39:01.038+09:00
kind：periodCards
text：
  在地点5参加社区活动，落座前交流卡牌业务与AI项目合作，随后依次自我介绍。
  落座前交流卡牌业务与AI项目合作"""

TRANSCRIPT_ONLY = f"""chunkIDs：
  - {C1}
end：2026-11-14T15:39:01.038+09:00
firstChunkStart：2026-11-14T15:09:00.982+09:00
sentences：
  - end：2026-11-14T15:13:29.792+09:00
    speakerName：陈老师
    start：2026-11-14T15:13:27.622+09:00
    text：好，大家下午好。"""


def test_place_names_read_like_places() -> None:
    assert place_names.name("23-1, Kanda Nishikicho 3-Chōme") == "神田錦町3丁目"
    assert place_names.area("Tokyo Chiyoda Kanda Nishikicho", label="神田錦町3丁目") == "千代田区"
    assert place_names.name("7, Minamiazabu 1-Chōme") == "南麻布1丁目"
    assert place_names.name("東京大学") == "東京大学"                       # 已经是日文的不动
    assert place_names.name("12, Unknownmachi 4-Chome") == "Unknownmachi 4丁目"  # 没收录的不猜，只去门牌


def test_agent_acceptance_messages_are_not_his_words() -> None:
    assert daytalk.is_probe("这是聊天组件上线验收。请仅用 terminal 执行 printf chat-ui-ok，然后自然地用两句话告诉我")
    assert daytalk.is_probe("做一个上线验收用的小作品：标题“计数小灯”")
    assert daytalk.is_probe("继续修改chat-ui-acceptance-counter：实际截图白底配浅字看不清")
    assert daytalk.is_probe("【验收】看看主页能不能打开")
    assert not daytalk.is_probe("昨天那个上线验收怎么样了")       # 他自己提到「验收」不算
    assert not daytalk.is_probe("我希望esc键可以退出到上一层")
    # 会话标题 / 自留地作品名：可能丢掉【】或使用【演练归档】标记，仍按验收/演练残留认
    assert daytalk.is_probe("【演练】拟真多轮测试")
    assert daytalk.is_probe("【演练归档】4项卡点修复复验")
    assert not daytalk.is_probe("今天去参加了消防演练")
    assert daytalk.is_probe_label("【验收】计数器")
    assert daytalk.is_probe_label("【演练归档】拟真多轮聊天体检")
    assert daytalk.is_probe_label("演练归档：体检")
    assert daytalk.is_probe_label("验收查询今日日")
    assert daytalk.is_probe_label("chat-ui-acceptance-counter")
    assert not daytalk.is_probe_label("昨天那个上线验收怎么样了")
    assert not daytalk.is_probe_label("今天去参加了消防演练")
    assert not daytalk.is_probe_label("和虹夏的对话")


def test_speaker_like_voice_n_is_a_speaker() -> None:
    chunk = {"client_id": "fanear:x", "plain_transcript": "声音 29：我认识的，我就是小唐带我来的。", "flagged": False,
             "started_at": datetime(2026, 11, 14, 15, 9, tzinfo=JST)}
    turns, _ = review_hub.parse_transcript_turns([chunk], JST)
    assert turns[0]["speaker_label"] == "声音 29" and turns[0]["text"].startswith("我认识的")


async def _note(conn, sealer: Sealer, key: str, title: str, body: str, updated: datetime) -> None:
    await conn.execute(
        "INSERT INTO fanear_notes(note_key, kind, title, on_date, body, updated_at) VALUES ($1, 'summary', $2, $3, $4, $5)",
        key, sealer.seal(title), DAY, sealer.seal(body), updated)


@pytest.mark.asyncio(loop_scope="session")
async def test_timeline_only_has_his_day_in_plain_words(pool, clean, settings) -> None:
    sealer = Sealer(settings.seal_key.get_secret_value())
    synced = datetime(2026, 11, 14, 18, 49, tzinfo=JST)
    async with pool.acquire() as conn:
        await _note(conn, sealer, f"summary:analysis-{C1}", "参加社区活动破冰与交流", CHUNK_SUMMARY, synced)
        await _note(conn, sealer, f"summary:{C1}@0", "在地点5参加社区活动破冰", PERIOD_CARD, synced)
        await _note(conn, sealer, f"summary:{C1}@266640", "参加社区活动破冰", TRANSCRIPT_ONLY, synced)
        for cid, h, m in ((C1, 15, 9), (C2, 15, 24)):
            await conn.execute(
                """INSERT INTO day_recordings (client_id, device, started_at, ended_at, on_date, lang, transcript, flagged, created_by)
                   VALUES ($1, '饭耳', $2, $3, $4, 'zh', $5, false, 'owner')""",
                f"fanear:{cid}", datetime(2026, 11, 14, h, m, tzinfo=JST), datetime(2026, 11, 14, h, m + 14, tzinfo=JST), DAY,
                sealer.seal("陈老师：好，大家下午好，今天我们来到朋友的新办公室，先请大家依次做一下自我介绍，讲讲最近在忙的项目。\n"
                            "声音 29：我认识的，我就是小唐带我来的，我们在一个论坛认识的，最近在做卡牌和AI相关的合作项目。"))
        await conn.execute(
            """INSERT INTO place_visits(client_id, arrived_at, departed_at, on_date, name, area, created_by)
               VALUES ('visit-1', $1, $2, $3, $4, $5, 'owner')""",
            datetime(2026, 11, 14, 13, 42, tzinfo=JST), datetime(2026, 11, 14, 17, 20, tzinfo=JST), DAY,
            sealer.seal("23-1, Kanda Nishikicho 3-Chōme"), sealer.seal("Tokyo Chiyoda Kanda Nishikicho"))
        start = datetime(2026, 11, 14, 4, 27, tzinfo=JST)
        probe = await conn.fetchval(
            "INSERT INTO butler_runs(job, trigger, model, input, status, started_at) VALUES ('ask','owner','hermes-nijika',$1,'done',$2) RETURNING id",
            sealer.seal("这是聊天组件上线验收。请仅用 terminal 执行 printf chat-ui-ok，然后自然地用两句话告诉我这次检查完成了。"), start)
        follow = await conn.fetchval(
            "INSERT INTO butler_runs(job, trigger, model, input, status, started_at, thread_id) VALUES ('ask','owner','hermes-nijika',$1,'done',$2,$3) RETURNING id",
            sealer.seal("把颜色改成暖黑底浅色字"), start + timedelta(minutes=5), probe)
        await conn.execute(
            "INSERT INTO butler_runs(job, trigger, model, input, status, started_at, thread_id) VALUES ('ask','owner','hermes-nijika',$1,'done',$2,$3)",
            sealer.seal("再加一个减一按钮"), start + timedelta(minutes=8), follow)
        await conn.execute(
            "INSERT INTO butler_runs(job, trigger, model, input, status, started_at) VALUES ('ask','owner','hermes-nijika',$1,'done',$2)",
            sealer.seal("我希望esc键可以退出到上一层"), datetime(2026, 11, 14, 6, 50, tzinfo=JST))
        late = datetime(2026, 11, 15, 2, 45, tzinfo=JST)
        for i, state in enumerate(("deployed", "discarded", "revising", "discarded")):
            await conn.execute(
                """INSERT INTO dev_deliverables(event_id, project, title, state, head_sha, branch, test_passed, coder_hand, updated_at)
                   VALUES ($1, '箱庭', $2, $3, 'abc', 'nijika/x', 9, 'grok-cli', $4)""",
                f"d{i}", f"交付{i}：主页清单高度调整", state, late if state != "deployed" else datetime(2026, 11, 14, 18, 42, tzinfo=JST))

        snap = await review_hub.build_daily_review(
            conn, sealer, settings, on_d=DAY, today_d=DAY, now_dt=datetime(2026, 11, 14, 23, 0, tzinfo=JST))

    tl = snap["timeline"]
    dump = json.dumps(tl, ensure_ascii=False)
    for leak in ("chunkIDs", "analysis：", "callQuote", C1, "2026-11-14T15", "地点5", "Chōme", "Kanda", "printf",
                 "上线验收", "减一按钮", "revising", "discarded", "deployed"):
        assert leak not in dump, leak
    assert "我希望esc键可以退出到上一层" in dump

    # 2026-11-15：饭耳整理弃掉——不单列小结，也不用它的标题/正文盖录音场次
    assert [it for it in tl if it["kind"] == "note"] == []
    assert snap["day_notes"] == []

    places = [it for it in tl if it["kind"] == "place"]
    assert places and places[0]["title"] == "神田錦町3丁目" and places[0]["sub"] == "千代田区"

    sessions = [it for it in tl if it["kind"] == "session"]
    assert sessions and "神田錦町" in sessions[0]["title"]
    assert "参加社区活动破冰" not in sessions[0]["title"]
    assert "声音 29" not in sessions[0]["sub"]
    assert "chunkIDs" not in sessions[0]["sub"]

    shipped = [it for it in tl if it["kind"] == "deliverable"]
    assert [it["title"] for it in shipped] == ["交付0：主页清单高度调整"] and shipped[0]["badge"] == "箱庭上线"


@pytest.mark.asyncio(loop_scope="session")
async def test_footprint_stop_takes_name_and_area_from_the_same_visit(pool, clean, settings) -> None:
    sealer = Sealer(settings.seal_key.get_secret_value())
    t0 = datetime(2026, 11, 14, 12, 20, tzinfo=JST)
    bundle = {
        "route": [{"lat": 35.6530 + i * 0.0001, "lon": 139.7300, "dt": t0 + timedelta(minutes=10 * i), "speed": 0.3, "acc": 8.0}
                  for i in range(10)],
        "stops": [{"lat": 35.6530, "lon": 139.7300, "arr_dt": t0, "dep_dt": t0 + timedelta(minutes=80), "name": ""}],
        "motions": [], "reported_distance_m": 0.0, "reported_moving_s": 0,
    }
    async with pool.acquire() as conn:
        for cid, h, m, name, area in (("v1", 12, 25, "7, Minamiazabu 1-Chōme", "Tokyo Minato Minamiazabu"),
                                       ("v2", 13, 25, "2-3, Uchikanda 3-Chōme", "Tokyo Chiyoda Uchikanda")):
            await conn.execute(
                """INSERT INTO place_visits(client_id, arrived_at, departed_at, on_date, name, area, created_by)
                   VALUES ($1, $2, $3, $4, $5, $6, 'owner')""",
                cid, datetime(2026, 11, 14, h, m, tzinfo=JST), datetime(2026, 11, 14, h, m + 10, tzinfo=JST), DAY,
                sealer.seal(name), sealer.seal(area))
        fp = await review_hub._build_day_footprint_summary(conn, sealer, on_d=DAY, tz=JST, raw_day_bundle=bundle)
    first = fp["stops"][0]
    assert (first["name"], first["area"]) == ("南麻布1丁目", "港区")
    for st in fp["stops"]:
        assert not ("内神田" in st["name"] and st["area"] == "港区")


def test_fallback_title_names_only_people_he_knows() -> None:
    chunk = {"client_id": "c", "plain_transcript": "说话人 0：你来，我来，我来\n说话人 1：那我就拿，我来吧", "flagged": False,
             "started_at": datetime(2026, 11, 14, 16, 9, tzinfo=JST)}
    turns, _ = review_hub.parse_transcript_turns([chunk], JST)
    title = review_hub._default_session_title(
        turns, "substantive", datetime(2026, 11, 14, 16, 9, tzinfo=JST), "神田錦町3丁目", [],
        duration_minutes=45,
    )
    assert title == "在神田錦町 · 待了约 45 分钟"


def test_bare_speaker_alias_does_not_stick_and_home_uses_place_title() -> None:
    """裸「说话人」不能靠全局别名变成华维；回家后旁音场应用地点轨迹标题（2026-11-15）。"""
    assert review_hub._is_generic_speaker_label("说话人")
    assert review_hub._is_generic_speaker_label("说话人 0")
    assert not review_hub._is_generic_speaker_label("华维")
    hit = review_hub._resolve_speaker(
        "说话人", {}, {"说话人": {"person_id": 2, "display_name": "华维"}},
        {2: {"name": "华维"}}, {"华维": 2},
    )
    assert hit["label"] == "说话人" and hit["person_id"] is None and hit["trust"] == "anonymous"
    hit2 = review_hub._resolve_speaker(
        "说话人", {"说话人": {"name": "华维", "person_id": 2, "is_self": False}},
        {"说话人": {"person_id": 2, "display_name": "华维"}},
        {2: {"name": "华维"}}, {"华维": 2},
    )
    assert hit2["label"] == "华维" and hit2["person_id"] == 2 and hit2["trust"] == "session"
    clean = {"turns": [
        {"idx": 0, "scene": "transit", "keep": False},
        {"idx": 1, "scene": "transit", "keep": False},
        {"idx": 2, "scene": "transit", "keep": False},
        {"idx": 3, "scene": "ambient", "keep": False},
        {"idx": 4, "scene": "conversation", "keep": True},
    ]}
    title = review_hub._default_session_title(
        [], "casual", datetime(2026, 11, 9, 18, 21, tzinfo=JST), "弥生町2丁目", [],
        prev_place="西池袋1丁目", duration_minutes=45, clean=clean,
    )
    assert "西池袋" in title and "弥生町" in title and "华维" not in title


@pytest.mark.asyncio(loop_scope="session")
async def test_people_aka_does_not_auto_bind_asr_labels(pool, clean, settings) -> None:
    """华哥＝华维没错，但饭耳会把别人也标成华哥：只 suggested，标题不认（2026-11-15）。"""
    sealer = Sealer(settings.seal_key.get_secret_value())
    async with pool.acquire() as conn:
        await domains.create(
            conn, domains.COLLECTIONS["people"],
            {"name": "华维", "aka": "华哥"}, sealer, "owner", "test",
        )
        people_by_id, people_by_name, aliases, people_by_aka = await review_hub._load_people_maps(conn, sealer)
    assert "华维" in people_by_name and "华哥" in people_by_aka and "华哥" not in people_by_name
    hit = review_hub._resolve_speaker(
        "华哥", {}, aliases, people_by_id, people_by_name, people_by_aka,
    )
    assert hit["label"] == "华哥" and hit["person_id"] is None and hit["trust"] == "suggested"
    assert hit["hint_name"] == "华维"
    hit_n = review_hub._resolve_speaker(
        "华维", {}, aliases, people_by_id, people_by_name, people_by_aka,
    )
    assert hit_n["trust"] == "suggested" and hit_n["person_id"] is None and hit_n["hint_name"] == "华维"
    # 未确认的 suggested 不进标题
    turns = [{
        "person_id": None, "is_self": False, "trust": "suggested",
        "speaker_label": "华哥", "hint_person_id": hit["hint_person_id"],
    }]
    title = review_hub._default_session_title(
        turns, "substantive", datetime(2026, 11, 10, 15, 0, tzinfo=JST), "西新宿", [],
        duration_minutes=75,
    )
    assert "华维" not in title and "华哥" not in title
    # 本场确认后才进标题
    turns_ok = [{
        "person_id": hit["hint_person_id"], "is_self": False, "trust": "session",
        "speaker_label": "华维",
    }]
    title_ok = review_hub._default_session_title(
        turns_ok, "substantive", datetime(2026, 11, 10, 15, 0, tzinfo=JST), "西新宿", [],
        duration_minutes=75,
    )
    assert "华维" in title_ok


async def _aw(conn, sealer: Sealer, at: datetime, seconds: int, app: str) -> None:
    await conn.execute(
        """INSERT INTO events (source, kind, actor, hash, occurred_at, title, payload)
           VALUES ('mac-collector', 'activitywatch', 'collector', $1, $2, $3, $4)""",
        f"aw-{at.isoformat()}", at, sealer.seal(app),
        sealer.seal(json.dumps({"active_seconds": seconds, "apps": [{"app": app, "active_seconds": seconds}]})))


@pytest.mark.asyncio(loop_scope="session")
async def test_overview_and_rhythm_count_the_same_day(pool, clean, settings) -> None:
    """一日总览与身心节律统一按自然日 00:00–24:00 统计，分钟数与跨天序列完全一致。"""
    sealer = Sealer(settings.seal_key.get_secret_value())
    now = datetime(2026, 11, 15, 2, 30, tzinfo=JST)
    async with pool.acquire() as conn:
        await _aw(conn, sealer, datetime(2026, 11, 14, 2, 10, tzinfo=JST), 1800, "Cursor")   # 算 11-14 的 02:00 (30m)
        await _aw(conn, sealer, datetime(2026, 11, 14, 14, 10, tzinfo=JST), 2400, "Cursor")  # 算 11-14 的 14:00 (40m)
        await _aw(conn, sealer, datetime(2026, 11, 15, 1, 10, tzinfo=JST), 1200, "Cursor")   # 算 11-15 的 01:00 (20m)
        daily = await review_hub.build_daily_review(conn, sealer, settings, on_d=DAY, today_d=date(2026, 11, 15), now_dt=now)
        rhythm = await review_hub.build_rhythm_review(conn, sealer, settings, on_d=DAY, today_d=date(2026, 11, 15), now_dt=now)
    mac = rhythm["selected_day"]["mac"]
    assert mac["total_minutes"] == 70
    assert round(daily["kpis"]["mac_screen"]["total_minutes"]) == 70
    bars = mac["hourly_spectrum"]
    assert [b["hour"] for b in bars[:2]] == [0, 1] and bars[-1]["hour"] == 23
    two_am = next(b for b in bars if b["hour"] == 2)
    assert two_am["minutes"] == 30 and two_am["ref"]["id"] == "2026-11-14@hour:02"
    day15 = next(x for x in rhythm["history"]["series"] if x["date"] == "2026-11-15")
    assert day15["mac_minutes"] == 20


def test_short_stops_fold_into_one_route_but_long_stays_stand_alone() -> None:
    """Wave H：不再把 <=45 分钟的真实短停强行折叠成一条「路上 · N 处」，完整保留每处足迹。"""
    def pl(st: str, et: str, label: str, area: str) -> dict:
        return {"start_time": st, "end_time": et, "label": label, "area": area}
    places = [pl("12:25", "12:32", "南麻布1丁目", "港区"), pl("12:32", "12:38", "三田2丁目", "港区"),
              pl("12:38", "12:52", "三田2丁目", "港区"), pl("13:06", "13:19", "芝5丁目", "港区"),
              pl("13:25", "13:36", "内神田3丁目", "千代田区"), pl("13:42", "17:27", "神田錦町3丁目", "千代田区"),
              pl("17:27", "17:40", "内神田1丁目", "千代田区")]
    tl = review_hub._build_day_timeline(events=[], places=places, sessions=[], day_notes=[], deliverables=[], talk_lines=[], journals=[])
    assert len(tl) == len(places)
    assert tl[0]["title"] == "南麻布1丁目" and tl[5]["title"] == "神田錦町3丁目" and tl[-1]["title"] == "内神田1丁目"
    assert all(it["kind"] == "place" and "路上 ·" not in (it.get("badge") or "") for it in tl)


@pytest.mark.asyncio(loop_scope="session")
async def test_mentor_is_not_told_zero_spending_when_nothing_was_recorded(pool, clean, settings) -> None:
    """11-14 去场贩买周边，个人账没记，点评说成「0 円花销、浏览没有转化为购买」，还把作废的开发交付算成「交付 12 项」。"""
    import httpx

    from hakoniwa.brain import llm as brain_llm

    sealer = Sealer(settings.seal_key.get_secret_value())
    seen: list[dict] = []

    def handler(req: httpx.Request) -> httpx.Response:
        seen.append(json.loads(json.loads(req.content)["messages"][-1]["content"]))
        body = {"headline": "h", "body": "b", "calibration": "c"}
        return httpx.Response(200, json={"choices": [{"message": {"role": "assistant", "content": json.dumps(body)}, "finish_reason": "stop"}],
                                         "usage": {"prompt_tokens": 1, "completion_tokens": 1}})

    async with pool.acquire() as conn:
        await brain_llm.save_config(conn, sealer, {"kind": "openai", "base_url": "https://gw.test/v1", "api_key": "k",
                                                   "model_deep": "d", "model_fast": "f", "enabled": True}, "owner")
        for i, state in enumerate(("deployed", "discarded", "revising")):
            await conn.execute(
                """INSERT INTO dev_deliverables(event_id, project, title, state, head_sha, branch, test_passed, coder_hand, updated_at)
                   VALUES ($1, '箱庭', $1, $2, 'abc', 'nijika/x', 9, 'grok-cli', $3)""",
                f"m{i}", state, datetime(2026, 11, 14, 18, 0, tzinfo=JST))
        # 用煤炉信用卡买的水和饭记在公司账上（11-15 预期明）：个人账仍然「没记」，但煤炉账要单列出来
        await conn.execute(
            """INSERT INTO transactions(on_date, direction, amount, currency, category, merchant, owner, created_by, source)
               VALUES ($1, '支出', 1200, 'JPY', '餐饮', 'ローソン', '公司', 'test', 'test')""", DAY)
        snap = await review_hub.build_daily_review(conn, sealer, settings, on_d=DAY, today_d=DAY,
                                                   now_dt=datetime(2026, 11, 14, 23, 0, tzinfo=JST), refresh_mentor=True,
                                                   llm_transport=httpx.MockTransport(handler))
    spend = snap["kpis"]["personal_spend"]
    assert spend["display"] == "没记" and spend["recorded"] is False and "煤炉账 ¥1,200" in spend["sub"]
    facts = seen[-1]
    assert facts["business_expense_jpy"] == 1200 and facts["business_expense_items"] == ["ローソン"]
    assert facts["personal_expense_jpy"] == "没记账" and facts["personal_expense_recorded"] is False
    assert facts["sleep_hours"] == "没测" and "null" not in json.dumps(facts)
    assert facts["shipped_changes_count"] == 1 and "deliverables_count" not in facts
    assert any("メルカリ" in n for n in facts["context_notes"])


@pytest.mark.asyncio(loop_scope="session")
async def test_footprint_names_do_not_shift_when_visits_outnumber_stops(pool, clean, settings) -> None:
    """11-14：GPS 停留点 7 个、到访 11 条，按到访顺序配「到达最近」的停留点，名字整体错一位——
    在神田錦町待的 3 小时 45 分钟标成了内神田，还多插出几站重复的（2026-11-15 回归）。"""
    sealer = Sealer(settings.seal_key.get_secret_value())

    def t(hm: str) -> datetime:
        h, m = map(int, hm.split(":"))
        return datetime(2026, 11, 14, h, m, tzinfo=JST)

    stops = [("12:25", "13:06", "三田綱町児童遊園附近"), ("13:06", "13:19", "芝5-33-36"), ("13:25", "13:42", "絶滅メディア博物館附近"),
             ("13:42", "17:27", "神田锦町3-23-1"), ("17:27", "17:49", "絶滅メディア博物館附近")]
    bundle = {
        "route": [{"lat": 35.65 + i * 0.002, "lon": 139.74 + i * 0.001, "dt": t("12:20") + timedelta(minutes=10 * i), "speed": 1.0, "acc": 8.0}
                  for i in range(36)],
        "stops": [{"lat": 35.65 + i * 0.01, "lon": 139.74, "arr_dt": t(a), "dep_dt": t(b), "name": n} for i, (a, b, n) in enumerate(stops)],
        "motions": [], "reported_distance_m": 0.0, "reported_moving_s": 0,
    }
    visits = [("12:25", "12:32", "7, Minamiazabu 1-Chōme"), ("12:32", "12:38", "20-14, Mita 2-Chōme"), ("12:38", "12:52", "20-12, Mita 2-Chōme"),
              ("12:52", "13:06", "3-2, Mita 3-Chōme"), ("13:06", "13:19", "34-6, Shiba 5-Chōme"), ("13:25", "13:36", "2-3, Uchikanda 3-Chōme"),
              ("13:36", "13:42", "25, Kanda Nishikicho 1-Chōme"), ("13:42", "17:27", "23-1, Kanda Nishikicho 3-Chōme"),
              ("17:27", None, "1-14, Uchikanda 1-Chōme"), ("17:40", "17:49", "3-4, Otemachi 2-Chōme")]
    async with pool.acquire() as conn:
        for i, (a, b, n) in enumerate(visits):
            await conn.execute(
                """INSERT INTO place_visits(client_id, arrived_at, departed_at, on_date, name, area, created_by)
                   VALUES ($1, $2, $3, $4, $5, $6, 'owner')""",
                f"v{i}", t(a), t(b) if b else None, DAY, sealer.seal(n), sealer.seal("Tokyo Chiyoda"))
        fp = await review_hub._build_day_footprint_summary(conn, sealer, on_d=DAY, tz=JST, raw_day_bundle=bundle)
    got = [(st["start_time"], st["name"]) for st in fp["stops"]]
    assert ("13:42", "神田錦町3丁目") in got and ("13:25", "内神田3丁目") in got and ("13:06", "芝5丁目") in got
    assert len(fp["stops"]) == 5, got                       # 停留点里的短挪动不另算一站


@pytest.mark.asyncio(loop_scope="session")
async def test_rhythm_drill_titles_show_tokyo_hours(pool, clean, settings) -> None:
    """采集器写的标题末尾是 UTC 小时段：东京凌晨 1 点那一格的原件写着「macbook · 16:00-17:00」（2026-11-15 回归）。"""
    from hakoniwa import cellar

    sealer = Sealer(settings.seal_key.get_secret_value())
    async with pool.acquire() as conn:
        await conn.execute(
            """INSERT INTO events (source, kind, actor, hash, occurred_at, title, payload)
               VALUES ('mac-collector', 'activitywatch', 'collector', 'aw-utc-1', $1, $2, $3)""",
            datetime(2026, 11, 15, 2, 0, tzinfo=JST), sealer.seal("屏幕节律 · macbook · 16:00-17:00"),
            sealer.seal(json.dumps({"window_start": "2026-11-14T16:00:00Z", "active_seconds": 720,
                                    "apps": [{"app": "Google Chrome", "active_seconds": 360}]})))
        sheet = await cellar._sheet_generic(conn, sealer, "rhythm", "2026-11-15@hour:01")
    dump = json.dumps(sheet, ensure_ascii=False)
    assert "macbook · 01:00-02:00" in dump and "16:00-17:00" not in dump


def test_stop_is_matched_to_the_calendar_event_held_there() -> None:
    """11-14 12:25–13:06 在三田那一站，就是日程里的「Astrize 场贩」（地点 東京都港区三田5-2-30），页面只写着「三田3丁目」。"""
    ev = [{"title": "Astrize 场贩：买圈出的周边", "location": "白金高輪 SELENE b2（東京都港区三田5-2-30）",
           "start_at": "2026-11-14T12:00:00+09:00", "end_at": None},
          {"title": "线上会议", "location": "", "start_at": "2026-11-14T12:30:00+09:00", "end_at": "2026-11-14T13:00:00+09:00"}]
    t = lambda h, m: datetime(2026, 11, 14, h, m, tzinfo=JST)  # noqa: E731
    assert review_hub._event_for_stop(ev, t(12, 25), t(13, 6), "三田3丁目") == "Astrize 场贩：买圈出的周边"
    assert review_hub._event_for_stop(ev, t(12, 25), t(13, 6), "芝5丁目") == ""        # 时间对得上但地点不是这里
    assert review_hub._event_for_stop(ev, t(15, 0), t(16, 0), "三田3丁目") == ""        # 地点对但时间过了



@pytest.mark.asyncio(loop_scope="session")
async def test_stop_event_reaches_the_itinerary_the_page_renders(pool, clean, settings) -> None:
    """足迹页的停留列表是从 itinerary 渲染的：日程名只放在 stops 里，页面上看不到（2026-11-15）。"""
    from hakoniwa import gcal

    sealer = Sealer(settings.seal_key.get_secret_value())
    t0 = datetime(2026, 11, 14, 12, 25, tzinfo=JST)
    bundle = {"route": [{"lat": 35.648 + i * 0.0001, "lon": 139.740, "dt": t0 + timedelta(minutes=5 * i), "speed": 0.3, "acc": 8.0} for i in range(10)],
              "stops": [{"lat": 35.648, "lon": 139.740, "arr_dt": t0, "dep_dt": t0 + timedelta(minutes=41), "name": "三田3-2"}],
              "motions": [], "reported_distance_m": 0.0, "reported_moving_s": 0}
    async with pool.acquire() as conn:
        await gcal.write_local(conn, sealer, {"title": "Astrize 场贩", "date": "2026-11-14", "time": "12:00",
                                              "location": "東京都港区三田5-2-30"})
        fp = await review_hub._build_day_footprint_summary(conn, sealer, on_d=DAY, tz=JST, raw_day_bundle=bundle)
    stop = next(it for it in fp["itinerary"] if it["kind"] == "stop")
    assert stop["event"] == "Astrize 场贩"


def test_self_speaker_guess_must_be_a_speaker_in_the_script() -> None:
    turns = [{"speaker_label": "声音 29", "has_explicit_speaker": True, "is_self": False},
             {"speaker_label": "陈老师", "has_explicit_speaker": True, "is_self": False}]
    assert review_hub._clean_self_speaker("声音 29", turns) == "声音 29"
    assert review_hub._clean_self_speaker("声音 99", turns) == ""                      # 剧本里没有这个人
    assert review_hub._clean_self_speaker("声音 29", turns + [{"speaker_label": "我", "has_explicit_speaker": True, "is_self": True}]) == ""


@pytest.mark.asyncio(loop_scope="session")
async def test_rhythm_health_matrix_reads_each_days_value(pool, clean, settings) -> None:
    """健康矩阵每天的值要读得到：取值函数的两个参数传反过，窗口里每天都是空的，选中日写「当日未测」（2026-11-15 回归）。"""
    sealer = Sealer(settings.seal_key.get_secret_value())
    now = datetime(2026, 11, 14, 21, 0, tzinfo=JST)
    async with pool.acquire() as conn:
        for back, steps in ((2, 6200.0), (1, 7100.0), (0, 8300.0)):
            await conn.execute(
                """INSERT INTO health_metrics (kind, on_date, value, unit, source, created_by)
                   VALUES ('步数', $1, $2, '步', 'apple_health', 'test')""",
                DAY - timedelta(days=back), steps)
        rhythm = await review_hub.build_rhythm_review(conn, sealer, settings, on_d=DAY, today_d=DAY, now_dt=now)
    cards = [item for group in rhythm["history"]["health_groups"] for item in group["items"]]
    assert len(cards) == 1
    card = cards[0]
    assert card["day_measured"] is True and card["day_value"] == 8300
    assert card["recorded_days"] == 3
    by_date = {p["date"]: p["value"] for p in card["points"]}
    assert by_date["2026-11-12"] == 6200 and by_date["2026-11-13"] == 7100 and by_date["2026-11-14"] == 8300
    assert card["max_value"] == 8300 and card["range_display"] != "区间暂无样本"


def test_daytalk_command_chatter_filter_and_diary_compose_order() -> None:
    from hakoniwa import daytalk

    # Wave B 已拆除脆弱正则 is_command_or_chatter，保留 compose 正文在前、原话在后的结构
    assert not hasattr(daytalk, "is_command_or_chatter")
    composed = daytalk.compose(["今天聊完心里踏实下来了"], "下午去谈完合作，回去路上想清楚了下一步。")
    assert composed.startswith("下午去谈完合作")
    assert daytalk.DIARY_QUOTES_MARKER in composed and "「今天聊完心里踏实下来了」" in composed


def test_recording_kind_and_day_worth_filters_mic_test_and_video_noise() -> None:
    # Wave H：取消 60 字测试关键词正则截杀，本人独白不再在初判阶段被误判为 noise，交由强模型清洗判别
    mic_turns = [{"idx": 0, "text": "你是在录音吗？是不是正在录音？刚才也没弹权限，我现在对着手机试一下。", "raw_speaker": "我", "has_explicit_speaker": True, "is_self": True}]
    kind, _ = review_hub.classify_session_kind(mic_turns, mic_turns[0]["text"], flagged=False)
    assert kind == "monologue"

    # 纯匿名他声、0 句本人说话（如播放动漫/视频旁音）不误升 substantive
    vid_turns = [
        {"idx": i, "text": "这是哪里啊快点跑吧别被发现啦", "raw_speaker": f"S0{(i % 2) + 1}", "has_explicit_speaker": True, "is_self": False}
        for i in range(25)
    ]
    v_kind, _ = review_hub.classify_session_kind(vid_turns, "\n".join(t["text"] for t in vid_turns), flagged=False)
    assert v_kind == "casual"

    # 一日总览只准入重点/标星/厚实已剖析独白，屏蔽零碎独白和短闲聊
    assert review_hub._session_worth_for_day({"session_kind": "monologue", "char_count": 120, "analysis_source": "deterministic", "flagged": False}) is False
    assert review_hub._session_worth_for_day({"session_kind": "casual", "char_count": 150, "analysis_source": "deterministic", "flagged": False}) is False
    assert review_hub._session_worth_for_day({"session_kind": "substantive", "char_count": 900, "analysis_source": "llm_verified", "flagged": False}) is True
    assert review_hub._session_worth_for_day({"session_kind": "monologue", "char_count": 80, "analysis_source": "deterministic", "flagged": True}) is True

    # 运维复查超时交付不进一天
    assert review_hub._is_real_deliverable({"state": "deployed", "title": "复查超时，稍后自动再试"}) is False
    assert review_hub._is_real_deliverable({"state": "deployed", "title": "统一跨夜睡眠计算"}) is True


@pytest.mark.asyncio(loop_scope="session")
async def test_e2e_cross_midnight_sleep_qq_chatter_filtered_and_interview_diary(pool, clean, settings) -> None:
    """端到端回归：跨午夜 19:48→05:08（9.2h）全链路不报睡眠不足；QQ 群闲聊/书房工具指令/测试独白不进一天；无日记时给采访入口而非硬拼伪日记。"""
    from hakoniwa import domains

    sealer = Sealer(settings.seal_key.get_secret_value())
    d17, d18, d19 = date(2026, 11, 17), date(2026, 11, 18), date(2026, 11, 19)
    now = datetime(2026, 11, 19, 11, 0, tzinfo=JST)

    async with pool.acquire() as conn:
        # 1. 睡眠：11-17 整觉 6.0h；11-18 19:48→11-19 05:08 整觉 9.2h（health_metrics 模拟被自然日腰斩成 3.9h 和 5.3h）
        for sid, on_d, st, hrs in (
            ("s17", d17, datetime(2026, 11, 17, 4, 0, tzinfo=JST), 6.0),
            ("s18a", d18, datetime(2026, 11, 18, 19, 48, tzinfo=JST), 3.9),
            ("s18b", d18, datetime(2026, 11, 18, 23, 45, tzinfo=JST), 0.95),
            ("s19a", d19, datetime(2026, 11, 19, 0, 42, tzinfo=JST), 4.35),
        ):
            await conn.execute(
                """INSERT INTO health_samples (source, sample_id, kind, on_date, measured_at, value, unit, mode, created_by)
                   VALUES ('apple_health', $1, '睡眠', $2, $3, $4, '小时', 'delta', 'test')""",
                sid, on_d, st, hrs,
            )
        for on_d, hrs in ((d17, 6.0), (d18, 3.9), (d19, 5.3)):
            await conn.execute(
                """INSERT INTO health_metrics (kind, on_date, value, unit, source, created_by)
                   VALUES ('睡眠', $1, $2, '小时', 'apple_health', 'test')""",
                on_d, hrs,
            )

        # 2. 11-19 的噪声源：QQ 群闲聊 + 书房画壁纸指令 + 短麦克风测试录音 + 正常电脑活跃
        await conn.execute(
            """INSERT INTO events (source, kind, actor, hash, occurred_at, title, payload)
               VALUES ('qq', 'said', 'collector:qq', 'qq-1', $1, $2, $3),
                      ('mac-collector', 'activitywatch', 'collector', 'aw-19', $4, $5, $6)""",
            datetime(2026, 11, 19, 9, 41, tzinfo=JST),
            sealer.seal("群里说的一句话"),
            sealer.seal(json.dumps({"text": "发点表情包吧 试用已经拉闸了", "scope": "g1"}, ensure_ascii=False)),
            datetime(2026, 11, 19, 8, 0, tzinfo=JST),
            sealer.seal("Cursor"),
            sealer.seal(json.dumps({"active_seconds": 3000, "apps": [{"app": "Cursor", "active_seconds": 3000}]}, ensure_ascii=False)),
        )
        await conn.execute(
            """INSERT INTO butler_runs (job, trigger, model, input, started_at, status)
               VALUES ('ask', 'owner', 'hermes-nijika', $1, $2, 'done')""",
            sealer.seal("帮我生成一个适合用的新壁纸"),
            datetime(2026, 11, 19, 6, 6, tzinfo=JST),
        )
        await conn.execute(
            """INSERT INTO day_recordings (client_id, device, started_at, ended_at, on_date, lang, transcript, flagged, created_by)
               VALUES ('mic-test-19', 'watch', $1, $2, $3, 'zh', $4, false, 'owner')""",
            datetime(2026, 11, 19, 9, 25, tzinfo=JST),
            datetime(2026, 11, 19, 9, 26, tzinfo=JST),
            d19,
            sealer.seal("我：你是在录音吗？是不是正在录音？刚才也没弹出麦克风允许权限，我现在试一下。"),
        )

        # 3. 核验健康汇总（全系统统一口径：11-19 整觉 9.2h，近 7 晚均值 7.6h，不把 11-18 当 3.9h 失眠夜）
        hd = await domains.health_digest(conn, d19, tz=JST)
        assert hd["sleep"]["valid_nights"] == 2 and hd["sleep"]["avg_7d"] == 7.6
        latest_slp = next(x for x in hd["latest"] if x["kind"] == "睡眠")
        assert latest_slp["on_date"] == "2026-11-19" and round(latest_slp["value"], 1) == 9.2

        # 4. 核验 11-18 & 11-19 一日复盘
        snap18 = await review_hub.build_daily_review(conn, sealer, settings, on_d=d18, today_d=d19, now_dt=now)
        snap19 = await review_hub.build_daily_review(conn, sealer, settings, on_d=d19, today_d=d19, now_dt=now)

    assert snap18["kpis"]["sleep"]["hours"] is None and "19:48" in snap18["kpis"]["sleep"]["display"]
    assert snap19["kpis"]["sleep"]["hours"] == 9.2 and snap19["kpis"]["sleep"]["display"] == "9.2h"
    for snap in (snap18, snap19):
        m_txt = json.dumps(snap["mentor"], ensure_ascii=False)
        assert "偏少" not in m_txt and "警戒线" not in m_txt and "补觉" not in m_txt

    # 11-19 一天视图（timeline + day_blocks）零 QQ 群闲聊、零麦克风测试录音（本人真实聊天不再被关键词正则吞掉）
    day19_view = json.dumps({"timeline": snap19["timeline"], "day_blocks": snap19["day_blocks"]}, ensure_ascii=False)
    for noise in ("表情包", "拉闸", "你是在录音吗"):
        assert noise not in day19_view, noise

    # 收口动作是采访式日记入口，绝无硬拼伪日记
    kinds = [w["payload"]["kind"] for w in snap19["wrapup_actions"]]
    assert "diary_interview" in kinds and "journal" not in kinds


@pytest.mark.asyncio(loop_scope="session")
async def test_daily_review_finance_totals_not_truncated_by_display_limit(pool, clean, settings) -> None:
    """一日复盘：个人账与煤炉账超过 40 笔展示上限时，全天总额与总笔数必须全量汇总，不被 LIMIT 40 截断。"""
    sealer = Sealer(settings.seal_key.get_secret_value())
    d = date(2026, 11, 22)
    async with pool.acquire() as conn:
        # 43 笔个人 JPY 支出（每笔 100）+ 1 笔个人 USD 支出（12.5）+ 1 笔个人 JPY 收入（5000）= 45 笔
        for i in range(43):
            await conn.execute(
                """INSERT INTO transactions(on_date, direction, amount, currency, category, merchant, owner, book, note, created_by, source)
                   VALUES ($1, '支出', 100, 'JPY', '餐饮', $2, '个人', '个人收支', '', 'owner', 'test')""",
                d, f"小店{i}",
            )
        await conn.execute(
            """INSERT INTO transactions(on_date, direction, amount, currency, category, merchant, owner, book, note, created_by, source)
               VALUES ($1, '支出', 12.5, 'USD', '其他', '海外店', '个人', '个人收支', '', 'owner', 'test'),
                      ($1, '收入', 5000, 'JPY', '收入', '返现', '个人', '个人收支', '', 'owner', 'test')""",
            d,
        )
        # 45 笔公司（煤炉）JPY 支出（每笔 200 -> 总额 9000）
        for i in range(45):
            await conn.execute(
                """INSERT INTO transactions(on_date, direction, amount, currency, category, merchant, owner, book, note, created_by, source)
                   VALUES ($1, '支出', 200, 'JPY', '公司经营', $2, '公司', '合伙卡牌', '', 'owner', 'test')""",
                d, f"进货{i}",
            )
        snap = await review_hub.build_daily_review(
            conn, sealer, settings, on_d=d, today_d=d, now_dt=datetime(2026, 11, 22, 22, 0, tzinfo=JST),
        )

    ps = snap["kpis"]["personal_spend"]
    assert ps["expense_jpy"] == 4300
    assert ps["income_jpy"] == 5000
    assert ps["other_currencies"] == {"USD": 12.5}
    assert ps["tx_count"] == 45
    assert ps["business_expense_jpy"] == 9000
    assert "个人账 45 笔" in ps["sub"] and "¥9,000" in ps["sub"]
    assert len(snap["finance"]["items"]) == 40
