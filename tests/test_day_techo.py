"""那一天手账（day_techo）：24h 带钟点生活底片、分时段还原与猜想法、就地纠偏闭环测试。"""

from __future__ import annotations

import json
from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

import httpx
import pytest
from starlette.testclient import TestClient

from hakoniwa import day_page, day_techo, day_techo_analytics, daytalk, domains, nijika_mcp, server
from hakoniwa.auth import Principal
from hakoniwa.brain import llm as brain_llm
from hakoniwa.seal import Sealer
from test_butler import FakeLLM, make_brain
from test_daytalk import said

TZ = ZoneInfo("Asia/Tokyo")
DAY = date(2026, 11, 27)
NEXT_DAY_NOW = datetime(2026, 11, 28, 4, 20, tzinfo=TZ)


def _at(h: int, m: int = 0, d: date = DAY) -> datetime:
    return datetime.combine(d, time(h, m), TZ)


def _mock_llm_transport(reply_obj: dict, captured_prompts: list[str] | None = None) -> httpx.MockTransport:
    def handler(request: httpx.Request) -> httpx.Response:
        if captured_prompts is not None:
            body = json.loads(request.content.decode("utf-8"))
            captured_prompts.append(json.dumps(body.get("messages") or [], ensure_ascii=False))
        payload = {
            "choices": [{"index": 0, "message": {"role": "assistant", "content": json.dumps(reply_obj, ensure_ascii=False)}, "finish_reason": "stop"}],
            "usage": {"prompt_tokens": 320, "completion_tokens": 180},
        }
        return httpx.Response(200, json=payload, headers={"content-type": "application/json"})

    return httpx.MockTransport(handler)


@pytest.mark.asyncio(loop_scope="session")
async def test_day_film_filters_trivial_commands_and_keeps_timed_signals(pool, clean, settings):
    sealer = Sealer(settings.seal_key.get_secret_value())
    await said(pool, sealer, "测试一哈", _at(0, 12))
    await said(pool, sealer, "给我换上歌词", _at(12, 5))
    await said(pool, sealer, "现在三端都打通了，看着睡眠图对不上还是有点难受", _at(21, 15))

    async with pool.acquire() as c:
        await c.execute(
            """INSERT INTO health_samples(source, sample_id, kind, on_date, measured_at, value, unit, mode, note, created_by)
               VALUES ('apple_health', 'sl-1', '睡眠', $1, $2, 280, '分钟', 'delta', '', 'test')""",
            DAY, _at(12, 30),
        )
        await c.execute(
            """INSERT INTO place_visits(client_id, arrived_at, departed_at, on_date, name, area, created_by)
               VALUES ('pv-1', $1, $2, $3, $4, $5, 'test')""",
            _at(18, 0), _at(19, 20), DAY, sealer.seal("西早稻田"), sealer.seal("新宿区"),
        )
        for i in range(4):
            await c.execute(
                """INSERT INTO music_plays(owner, play_id, song_id, title, artist, album, reason, outcome, started_at)
                   VALUES ('o', $1, 's-wish', 'Wish Song', 'Liella!', '', 'ended', 'finished', $2)""",
                f"mp-{i}", _at(20, 10 + i * 5),
            )
        await c.execute(
            """INSERT INTO cinema_watches(owner, watch_id, item_id, title, episode_label, player, watched, finished, started_at)
               VALUES ('o', 'w-1', 'ep-1', '学生会也有洞！', 'S01E01', 'browser', 1400, true, $1)""",
            _at(9, 20),
        )
        from hakoniwa import media_shadow_events
        await media_shadow_events.emit_cinema_watch(
            c, watch_id="w-1", item_id="ep-1", title="学生会也有洞！", episode_label="S01E01",
            player="browser", watched=1400, finished=True, started_at=_at(9, 20),
            owner="o", sealer=sealer, actor="test",
        )
        film = await day_techo.build_day_film(c, sealer, settings, DAY, now=NEXT_DAY_NOW)

    assert film["filtered_trivial_commands"] == 2
    assert [w["text"] for w in film["meaningful_words"]] == ["现在三端都打通了，看着睡眠图对不上还是有点难受"]
    assert any(sp["time"] == "12:30–17:10" for sp in film["sleep_spans"])
    assert film["places"] == [{"time": "18:00–19:20", "place": "西早稻田", "area": "新宿区"}]
    assert len(film["music_clusters"]) == 1
    mc = film["music_clusters"][0]
    assert mc["time"] == "20:10–20:25" and mc["plays"] == 4
    assert mc["tracks"] == ["《Wish Song - Liella!》×4"]
    assert mc["listening_mode"] == "单曲循环集中" and mc["finished"] == 4
    assert film["watched"] and film["watched"][0]["title"] == "学生会也有洞！"


@pytest.mark.asyncio(loop_scope="session")
async def test_techo_generate_feedback_digest_and_recompute_preserves_truth(pool, clean, settings):
    sealer = Sealer(settings.seal_key.get_secret_value())
    await said(pool, sealer, "今天把三端工作台总算跑顺了", _at(20, 40))

    async with pool.acquire() as c:
        await brain_llm.save_config(
            c, sealer,
            {"kind": "openai", "base_url": "https://api.example.com/v1", "api_key": "sk-test-key", "model_deep": "gemini-test", "enabled": True},
            "owner",
        )
        await day_page.freeze(c, sealer, settings, DAY, now=NEXT_DAY_NOW)

        sample_reply = {
            "lead": "白天补足一觉，晚上把三端工作台真正串成了一体。",
            "chapters": [
                {
                    "id": "ch-1",
                    "time": "12:30–17:10",
                    "title": "午后长觉",
                    "doing": "中午过后一觉睡到傍晚五点多。",
                    "guess": "我猜你是前一天熬得太深加上心里烦躁，躲进被窝逃避下午的事。",
                    "clues": ["午睡 4.7h"],
                },
                {
                    "id": "ch-2",
                    "time": "20:00–22:30",
                    "title": "打通三端",
                    "doing": "晚上把手表、手机和电脑三端工作台接通。",
                    "guess": "东西真正按你设想连起来那一刻，你心里其实挺得意的。",
                    "clues": ["三端打通"],
                },
            ],
            "overall_guess": "嘴上嫌大杂烩，其实已经在享受自己搭出来的顺手劲了。",
        }
        techo = await day_techo.generate_techo(
            c, sealer, settings, DAY, now=NEXT_DAY_NOW,
            llm_transport=_mock_llm_transport(sample_reply),
        )
        assert len(techo["chapters"]) == 2

        frozen = await day_page.latest(c, sealer, DAY)
        assert frozen is not None and frozen["version"] == 2
        assert frozen["page"]["techo"]["lead"] == sample_reply["lead"]

        # 点「猜中了」
        r_ok = await day_techo.record_feedback(
            c, sealer, settings, DAY, target_id="ch-2", verdict="spot_on", now=NEXT_DAY_NOW,
        )
        assert r_ok["notified_nijika"] is False
        assert r_ok["techo"]["chapters"][1]["feedback"]["verdict"] == "spot_on"

        # 点「想歪了」并写下真实想法 → 落库手账 + 向 nijika_inbox 投递静默消化任务
        r_fix = await day_techo.record_feedback(
            c, sealer, settings, DAY,
            target_id="ch-1",
            verdict="off_mark",
            note="其实完全没烦躁，纯粹是凌晨折腾太晚困了补觉",
            now=NEXT_DAY_NOW,
        )
        assert r_fix["notified_nijika"] is True
        assert r_fix["techo"]["chapters"][0]["feedback"]["note"] == "其实完全没烦躁，纯粹是凌晨折腾太晚困了补觉"

        inbox_row = await c.fetchrow(
            "SELECT task_kind, sender, job, content FROM nijika_inbox WHERE sender = 'techo_feedback' ORDER BY id DESC LIMIT 1"
        )
        assert inbox_row is not None and inbox_row["task_kind"] == "agent_note"
        prompt_txt = sealer.open(inbox_row["content"])
        assert "纯粹是凌晨折腾太晚困了补觉" in prompt_txt and "hakoniwa_nijika_inner" in prompt_txt

        # 重新还原同一天：本人写过的真实纠偏必须送进重算提示词，且保存在 corrections_history 不丢失
        prompts_seen: list[str] = []
        sample_reply_v2 = {
            **sample_reply,
            "chapters": [
                {
                    "id": "ch-1",
                    "time": "12:30–17:10",
                    "title": "补回熬夜的觉",
                    "doing": "中午过后踏实补了一觉到五点。",
                    "guess": "凌晨折腾得太晚，身体终于老老实实把欠的觉讨回来了。",
                    "clues": ["午睡 4.7h"],
                },
                sample_reply["chapters"][1],
            ],
        }
        techo_v2 = await day_techo.generate_techo(
            c, sealer, settings, DAY, now=NEXT_DAY_NOW + timedelta(minutes=5),
            llm_transport=_mock_llm_transport(sample_reply_v2, prompts_seen),
        )
        assert prompts_seen and "纯粹是凌晨折腾太晚困了补觉" in prompts_seen[0]
        assert any("纯粹是凌晨折腾太晚困了补觉" in h["note"] for h in techo_v2.get("corrections_history", []))
        assert techo_v2["chapters"][1]["feedback"]["verdict"] == "spot_on"


@pytest.mark.asyncio(loop_scope="session")
async def test_mcp_write_techo_and_http_feedback_endpoints(pool, clean, settings):
    brain, _ = await make_brain(pool, settings, FakeLLM(), today=date(2026, 11, 28), clock=time(4, 30))
    st = server.state
    st.pool, st.sealer, st.settings, st.brain, st.nenrin = pool, brain.sealer, settings, brain, None
    who = Principal(kind="key", name="nijika-wsl", scopes=frozenset({"nijika", "sealed", "write"}), via="bearer")

    res = await nijika_mcp.nijika_action_op(
        st, who,
        op="write_techo",
        on_date="2026-11-26",
        lead="去吃了心心念念的寿司，晚上继续打磨曲绘与工坊。",
        chapters=[
            {
                "id": "ch-1",
                "time": "16:30–18:20",
                "title": "はま寿司与超市采购",
                "doing": "傍晚出门吃了寿司，顺路去业务超市买日用品回家。",
                "guess": "在家里连轴盯屏幕盯腻了，借着去吃顿好的给自己换换气。",
                "clues": ["はま寿司", "業務スーパー"],
            }
        ],
        overall_guess="国际贸易刚起步心里没底，但手上的事一件没停。",
    )
    assert res["ok"] is True and res["chapters"] == 1

    with TestClient(server.build_app(settings.model_copy(update={"dev_owner": True})), client=("127.0.0.1", 5000)) as tc:
        dp = tc.get("/api/day-page?date=2026-11-26").json()
        assert dp["page"]["techo"]["chapters"][0]["title"] == "はま寿司与超市采购"
        fb = tc.post(
            "/api/day-page/techo/feedback",
            json={"date": "2026-11-26", "target_id": "ch-1", "verdict": "off_mark", "note": "就是单纯馋三文鱼了"},
            headers={"Origin": "http://testserver"},
        )
        assert fb.status_code == 200 and fb.json()["notified_nijika"] is True
        assert fb.json()["day_page"]["page"]["techo"]["chapters"][0]["feedback"]["note"] == "就是单纯馋三文鱼了"

        ins = tc.get("/api/day-page/techo/insights?date=2026-11-26")
        assert ins.status_code == 200
        ins_body = ins.json()
        assert ins_body["ok"] is True
        assert ins_body["calibration"]["off_mark"] == 1
        assert ins_body["calibration"]["rules"][0]["truth"] == "就是单纯馋三文鱼了"


@pytest.mark.asyncio(loop_scope="session")
async def test_techo_v2_analytics_triggers_artifacts_and_cross_day_patterns(pool, clean, settings):
    """回归（2026-12-01 V2）：听歌自动连播区分、昨日承接与触发源、时段物证挂载、30 天跨天统计规律。"""
    sealer = Sealer(settings.seal_key.get_secret_value())
    prev_day = DAY - timedelta(days=1)

    async with pool.acquire() as c:
        # 1. 写入昨日手账作为跨日承接
        await day_techo.save_techo(
            c, sealer, settings, prev_day,
            {
                "lead": "晚上一直在调曲绘和听歌页。",
                "chapters": [{"id": "ch-1", "time": "21:00–23:50", "title": "夜里改曲绘", "doing": "晚上在调曲绘构图。", "guess": ""}],
                "overall_guess": "手热不想停。",
            },
            now=NEXT_DAY_NOW,
        )
        # 2. 当日听歌（10 次里有 9 次 auto → 自动连播背景音）+ 画桌作品 + 专注会话 + 重要邮件
        for i in range(10):
            await c.execute(
                """INSERT INTO music_plays(owner, play_id, song_id, title, artist, album, reason, outcome, started_by, started_at)
                   VALUES ('o', $1, 's-bg', 'Future Parade', 'Liella!', '', 'ended', 'finished', $2, $3)""",
                f"bg-{i}", "user" if i == 0 else "auto", _at(3, 10 + i * 4),
            )
        zero_vec = "[" + ",".join(["0"] * 512) + "]"
        await c.execute(
            """INSERT INTO music_audio_features(song_id, bpm, energy, calm, embedding)
               VALUES ('s-bg', 118, 0.45, 0.72, $1::vector)""",
            zero_vec,
        )
        wid = await c.fetchval(
            "INSERT INTO atelier_works(title, author) VALUES ($1, 'song_art') RETURNING id",
            sealer.seal("Future Parade 曲绘"),
        )
        vid = await c.fetchval(
            "INSERT INTO atelier_versions(work_id, segments, change, created_at) VALUES ($1, $2, '', $3) RETURNING id",
            wid, sealer.seal("{}"), _at(4, 15),
        )
        img_id = await c.fetchval(
            "INSERT INTO atelier_images(version_id, role, content_type, image) VALUES ($1, 'result', 'image/png', $2) RETURNING id",
            vid, b"\x89PNG\r\n",
        )
        await c.execute(
            """INSERT INTO adhd_sessions(kind, status, title_sealed, started_at, ended_at)
               VALUES ('body_doubling', 'completed', $1, $2, $3)""",
            sealer.seal("修手账底片"), _at(3, 0), _at(3, 45),
        )
        await c.execute(
            """INSERT INTO mail_accounts(email, refresh_token, scope, connected_by)
               VALUES ('me@example.com', 'tok', 'readonly', 'owner')
               ON CONFLICT DO NOTHING"""
        )
        await c.execute(
            """INSERT INTO mail_messages(id, account, received_at)
               VALUES ('m-1', 'me@example.com', $1)""",
            _at(6, 5),
        )
        await c.execute(
            """INSERT INTO mail_info(message_id, account, received_at, sender, sender_domain, kind, summary, action, needs_action)
               VALUES ('m-1', 'me@example.com', $1, $2, 'example.com', 'notice', $3, $4, true)""",
            _at(6, 5), sealer.seal("早稻田奖学金科"), sealer.seal("紧急奖学金申请窗口本周截止"), sealer.seal("核对材料"),
        )

        # 3. 写入近 14 天 life_days 样本验证跨天规律统计（出门步数 vs 宅家入睡时间差）
        for offset in range(1, 13):
            d_i = DAY - timedelta(days=offset)
            is_out = offset % 2 == 0
            feat = {
                "sleep": {"hours": 7.0 if is_out else 5.2, "bedtime_min": 30 if is_out else 150, "nap_hours": 0.0 if is_out else 2.2},
                "metrics": {"steps": {"value": 6800 if is_out else 1200}},
            }
            await c.execute(
                """INSERT INTO life_days(tz_id, local_day, features_sealed, baseline_sealed)
                   VALUES ('Asia/Tokyo', $1, $2, $3) ON CONFLICT (tz_id, local_day) DO UPDATE SET features_sealed = EXCLUDED.features_sealed""",
                d_i, sealer.seal(json.dumps(feat)), sealer.seal("{}"),
            )

        film = await day_techo.build_day_film(c, sealer, settings, DAY, now=NEXT_DAY_NOW)
        assert film["prev_day_context"]["lead"] == "晚上一直在调曲绘和听歌页。"
        assert film["music_clusters"][0]["listening_mode"] == "挂着自动连播当背景音"
        assert "偏安静舒缓" in film["music_clusters"][0].get("audio_mood", "")
        assert film["mail_clues"] and "奖学金" in film["mail_clues"][0]["summary"]
        assert film["focus_sessions"] and film["focus_sessions"][0]["kind"] == "一起做"

        saved = await day_techo.save_techo(
            c, sealer, settings, DAY,
            {
                "lead": "凌晨连播背景歌调曲绘，顺手处理了奖学金邮件。",
                "chapters": [
                    {
                        "id": "ch-1",
                        "time": "03:00–05:00",
                        "title": "调曲绘",
                        "doing": "挂着歌折腾曲绘。",
                        "guess": "",
                        "clues": ["Future Parade"],
                    }
                ],
                "overall_guess": "专注把画调顺了。",
            },
            now=NEXT_DAY_NOW,
        )
        arts = saved["chapters"][0].get("artifacts") or []
        assert any(a["kind"] == "art" and a["image_id"] == img_id for a in arts)
        assert any(a["kind"] == "song" and a["song_id"] == "s-bg" for a in arts)

        patterns = await day_techo_analytics.build_cross_day_patterns(c, sealer, DAY, TZ)
        pids = {p["id"] for p in patterns}
        assert "late_nap" in pids and "steps_bedtime" in pids

        # 回归：把宅家日全部改成 14:30（+870m）白天补觉时，不应算出离谱的十小时入睡差
        for offset in range(1, 13):
            if offset % 2 == 1:
                d_i = DAY - timedelta(days=offset)
                feat = {"sleep": {"hours": 4.5, "bedtime_min": 870, "nap_hours": 0.0}, "metrics": {"steps": {"value": 900}}}
                await c.execute(
                    "UPDATE life_days SET features_sealed = $2 WHERE tz_id = 'Asia/Tokyo' AND local_day = $1",
                    d_i, sealer.seal(json.dumps(feat)),
                )
        patterns_daytime = await day_techo_analytics.build_cross_day_patterns(c, sealer, DAY, TZ)
        assert "steps_bedtime" not in {p["id"] for p in patterns_daytime}


def _play(ts: datetime, title: str, *, song_id: str):
    return {
        "started_at": ts,
        "title": title,
        "artist": "测试歌手",
        "song_id": song_id,
        "outcome": "finished",
        "started_by": "user",
        "energy": None,
        "calm": None,
        "bpm": None,
    }


def test_midnight_cluster_minutes_stay_monotonic_and_daytime_cluster_unchanged():
    """跨午夜听歌簇的坐标继续往前数；墙上的时间字符串不变。同一天的晚间簇仍是原来的分钟。"""
    night = [
        _play(datetime(2026, 12, 4, 23, 50, tzinfo=TZ), "夜曲", song_id="s-night"),
        _play(datetime(2026, 12, 5, 0, 5, tzinfo=TZ), "夜曲", song_id="s-night"),
        _play(datetime(2026, 12, 5, 0, 20, tzinfo=TZ), "夜曲", song_id="s-night"),
    ]
    clusters = day_techo_analytics.cluster_music_behavior(night, TZ, anchor=date(2026, 12, 4))
    assert len(clusters) == 1
    c = clusters[0]
    assert c["time"] == "23:50–00:20"
    assert c["_start_min"] == 1430
    assert c["_end_min"] == 1460

    evening = [
        _play(datetime(2026, 12, 4, 21, 0, tzinfo=TZ), "晚间歌", song_id="s-day"),
        _play(datetime(2026, 12, 4, 21, 30, tzinfo=TZ), "晚间歌", song_id="s-day"),
    ]
    day_c = day_techo_analytics.cluster_music_behavior(evening, TZ, anchor=date(2026, 12, 4))[0]
    assert day_c["time"] == "21:00–21:30"
    assert day_c["_start_min"] == 1260 and day_c["_end_min"] == 1290

    morning = day_techo_analytics.cluster_music_behavior(
        [_play(datetime(2026, 12, 4, 3, 10, tzinfo=TZ), "清晨歌", song_id="s-am")],
        TZ,
        anchor=date(2026, 12, 4),
    )[0]
    assert morning["time"] == "03:10" and morning["_start_min"] == 190


def test_cross_midnight_chapter_keeps_morning_hour_and_base_dawn_does_not_shift():
    assert day_techo_analytics._parse_clock_range("23:00–01:00") == (1380, 1500)
    assert day_techo_analytics._parse_clock_range("02:20–08:20") == (140, 500)
    assert day_techo_analytics._parse_clock_range("03:00–05:00") == (180, 300)
    # 基准日清晨，前面没有深夜章节
    assert day_techo_analytics._monotonic_chapter_span("00:00–04:00", None) == (0, 240)
    assert day_techo_analytics._monotonic_chapter_span("03:00–05:00", 1380) == (180, 300)
    # 排在 22:00 之后的 00:10–00:50 是次日凌晨
    assert day_techo_analytics._monotonic_chapter_span("00:10–00:50", 1420) == (1450, 1490)


async def _insert_art(conn, sealer, title: str, at: datetime) -> int:
    wid = await conn.fetchval(
        "INSERT INTO atelier_works(title, author) VALUES ($1, 'owner') RETURNING id",
        sealer.seal(title),
    )
    vid = await conn.fetchval(
        "INSERT INTO atelier_versions(work_id, segments, change, created_at) VALUES ($1, $2, '', $3) RETURNING id",
        wid, sealer.seal("{}"), at,
    )
    return int(await conn.fetchval(
        "INSERT INTO atelier_images(version_id, role, content_type, image) VALUES ($1, 'result', 'image/png', $2) RETURNING id",
        vid, b"\x89PNG\r\n",
    ))


def _ids(ch: dict, kind: str) -> set:
    return {a.get("image_id") or a.get("song_id") for a in (ch.get("artifacts") or []) if a.get("kind") == kind}


@pytest.mark.asyncio(loop_scope="session")
async def test_midnight_artifacts_mount_without_stealing_daytime(pool, clean, settings):
    """跨午夜章节挂上次日凌晨的画和歌；基准日清晨和晚间仍只挂自己的物证。"""
    sealer = Sealer(settings.seal_key.get_secret_value())
    day = date(2026, 12, 4)
    lo, hi = daytalk.window(day, TZ)
    async with pool.acquire() as c:
        dawn_img = await _insert_art(c, sealer, "清晨画", datetime(2026, 12, 4, 4, 15, tzinfo=TZ))
        base_img = await _insert_art(c, sealer, "零点画", datetime(2026, 12, 4, 0, 30, tzinfo=TZ))
        next_img = await _insert_art(c, sealer, "次日凌晨画", datetime(2026, 12, 5, 0, 20, tzinfo=TZ))
        plays = [
            ("day-a", "s-day", "晚间歌", datetime(2026, 12, 4, 21, 0, tzinfo=TZ)),
            ("day-b", "s-day", "晚间歌", datetime(2026, 12, 4, 21, 30, tzinfo=TZ)),
            ("night-a", "s-night", "夜曲", datetime(2026, 12, 4, 23, 50, tzinfo=TZ)),
            ("night-b", "s-night", "夜曲", datetime(2026, 12, 5, 0, 5, tzinfo=TZ)),
            ("night-c", "s-night", "夜曲", datetime(2026, 12, 5, 0, 20, tzinfo=TZ)),
        ]
        for play_id, song_id, title, at in plays:
            await c.execute(
                """INSERT INTO music_plays(owner, play_id, song_id, title, artist, album, reason, outcome, started_by, started_at)
                   VALUES ('o', $1, $2, $3, '测试歌手', '', 'ended', 'finished', 'user', $4)""",
                play_id, song_id, title, at,
            )

        mounted = await day_techo_analytics.attach_chapter_artifacts(
            c, sealer, day, lo, hi, TZ,
            [
                {"id": "base", "time": "00:00–01:00"},
                {"id": "dawn", "time": "03:00–05:00"},
                {"id": "eve", "time": "21:00–22:00"},
                {"id": "late", "time": "22:30–23:20"},
                {"id": "tail", "time": "00:10–00:50"},
            ],
        )
        by_id = {ch["id"]: ch for ch in mounted}
        assert _ids(by_id["base"], "art") == {base_img}
        assert _ids(by_id["dawn"], "art") == {dawn_img}
        assert _ids(by_id["dawn"], "song") == set()
        assert _ids(by_id["eve"], "song") == {"s-day"}
        assert next_img not in _ids(by_id["eve"], "art")
        assert next_img not in _ids(by_id["late"], "art")
        assert _ids(by_id["tail"], "art") == {next_img}
        assert _ids(by_id["tail"], "song") == {"s-night"}

        cross = await day_techo_analytics.attach_chapter_artifacts(
            c, sealer, day, lo, hi, TZ,
            [{"id": "cross", "time": "23:00–01:00"}],
        )
        assert _ids(cross[0], "art") == {next_img}
        assert _ids(cross[0], "song") == {"s-night"}
        shown = {a["kind"]: a for a in cross[0]["artifacts"]}
        assert shown["art"]["at"] == "00:20"
        assert shown["song"]["title"] == "夜曲"
