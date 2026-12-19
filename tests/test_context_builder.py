"""第 2 波潜意识滚动观察记忆（Observational Memory，2026-11-26）回归测试。

覆盖：
1. 告别手写关键词正则：隐晦表达（不含「以前/日记/难过」等触发词）同样拿到长期观察脉络与虹夏内心；
2. 前缀缓存冻结与增量追加：同一会话首轮注入完整观察前缀，次轮无新增时输出空串 100% 命中缓存，有新观察时仅增量注入尾巴；
3. Reflector 超阈值归并与改口淘汰旧判断：不会把已被推翻的旧画像留在有效观察里；
4. 受限页面话题（chat_scope）隐私隔离：严禁注入全局观察或内心，仅匹配页面对象相关挂念；
5. shadow / off / non_owner 边界及 nijika_inbox 密文落库不泄明文。
"""

from __future__ import annotations

import importlib.util
import json
from datetime import date
from pathlib import Path

import pytest

from hakoniwa import context_builder as cb
from hakoniwa import nijika_bridge, nijika_inner
from hakoniwa.seal import Sealer


@pytest.fixture
def sealer(settings) -> Sealer:
    return Sealer(settings.seal_key.get_secret_value())


def _daemon():
    path = Path(__file__).resolve().parents[1] / "deploy" / "runtime" / "nijika_hermes_daemon.py"
    spec = importlib.util.spec_from_file_location("nhd_om_test", path)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_plan_dict_omits_query_and_excerpt():
    item = cb.PackItem(
        ref="concern:1", domain="concern", on_date="2026-11-26",
        trust="nijika_hypothesis", completeness="full", uncertain=False,
        reason="query_concern", excerpt="秘密正文", query="敏感词",
    )
    plan = item.plan_dict()
    assert "query" not in plan and "excerpt" not in plan
    inj = item.inject_dict()
    assert "query" not in inj and inj["excerpt"] == "秘密正文"


def test_wsl_daemon_observational_prefix_freeze_and_delta_append():
    mod = _daemon()
    fp = mod.FrozenSessionPrefix("sid-om-1", 0)
    pack_v1 = {
        "version": 2,
        "lane": "observational",
        "om_epoch": 1,
        "reflections": ["[长期理解] 他讨厌被催早点睡"],
        "observations": ["[2026-11-25 · 日记] 和导师讨论了实验主线"],
        "inner": {"feel": {"text": "今晚很踏实"}},
    }
    # 首轮：完整注入长期底座 + 近期观察 + 内心
    t1 = mod.format_turn_prompt(
        kind="user_chat", job="ask", prompt="今天路过车站突然有点恍惚",
        context={"memory_pack": pack_v1, "pulse_header": "[实时脉搏] test"},
        frozen_prefix=fp, session_has_history=False,
    )
    assert "近期滚动热观察" in t1
    assert "他讨厌被催早点睡" in t1 and "和导师讨论了实验主线" in t1

    # 次轮无新观察：观察日志与未变的内心均零复读，100% 保护 KV Cache
    t2 = mod.format_turn_prompt(
        kind="user_chat", job="ask", prompt="接着走走",
        context={"memory_pack": pack_v1, "pulse_header": "[实时脉搏] test"},
        frozen_prefix=fp, session_has_history=True,
    )
    assert "近期滚动热观察" not in t2 and "和导师讨论了实验主线" not in t2

    # 后台 Observer 刚在末尾追加 1 行新观察：仅增量输出新增行，不重刷旧前缀
    pack_v2 = {**pack_v1, "observations": [*pack_v1["observations"], "[2026-11-26 · 对话] 他决定把 iOS 做成 Muse 主对话形态"]}
    t3 = mod.format_turn_prompt(
        kind="user_chat", job="ask", prompt="你觉得呢",
        context={"memory_pack": pack_v2, "pulse_header": "[实时脉搏] test"},
        frozen_prefix=fp, session_has_history=True,
    )
    assert "潜意识观察刚追加" in t3
    assert "Muse 主对话形态" in t3
    assert "他讨厌被催早点睡" not in t3


@pytest.mark.asyncio(loop_scope="session")
async def test_observational_memory_collects_without_keyword_regex_and_seals_in_inbox(pool, sealer, settings, clean):
    async with pool.acquire() as conn:
        await cb.set_mode(conn, "inject")
        await conn.execute(
            "INSERT INTO journal(on_date, body, created_by) VALUES ($1, $2, 'owner')",
            date(2026, 11, 20), sealer.seal("那天在下北泽Livehouse门口站了很久，想起以前练琴的事"),
        )
        run_id = await conn.fetchval(
            "INSERT INTO butler_runs(job, trigger, model, status, input, summary) VALUES ('ask', 'owner', 'bridge', 'done', $1, $2) RETURNING id",
            sealer.seal("教授那样从容的人我大概很难变成"), sealer.seal("你对别人分寸重才累，不是不从容"),
        )
        chat_tid = await conn.fetchval("INSERT INTO chat_threads(title, pin_key) VALUES ('', 'main') RETURNING id")
        u_mid = await conn.fetchval(
            "INSERT INTO chat_messages(thread_id, role, speaker, parts, status) VALUES ($1, 'user', 'user', $2, 'done') RETURNING id",
            chat_tid, sealer.seal(json.dumps([{"type": "text", "text": "教授那样从容的人我大概很难变成"}], ensure_ascii=False)),
        )
        await conn.execute(
            "INSERT INTO chat_messages(thread_id, parent_id, role, speaker, parts, status, run_id) VALUES ($1, $2, 'assistant', 'nijika', $3, 'done', $4)",
            chat_tid, u_mid, sealer.seal(json.dumps([{"type": "text", "text": "你对别人分寸重才累，不是不从容"}], ensure_ascii=False)), run_id,
        )
        await nijika_inner.write(conn, sealer, "view", "他累的时候容易否定自己", about="对自己太狠")

        # 问句完全不含「以前/日记/难过/记得」等旧正则词，照样获得完整潜意识观察前缀与内心
        built = await cb.build_for_user_chat(
            conn, sealer, user_text="今天吹着晚风突然有点发呆", settings=settings, today_d=date(2026, 11, 26),
        )
        pack = built.pack_for_inject()
        assert pack is not None and pack["lane"] == "observational"
        joined = "\n".join(pack["observations"])
        assert "下北泽Livehouse" in joined and "教授那样从容的人" in joined
        assert pack["inner"]["views"][0]["about"] == "对自己太狠"

        # 密封落入 nijika_inbox，数据库 JSON 绝不含明文，认领后才还原
        sealed = cb.seal_inject_pack(sealer, pack)
        assert sealed and sealed.startswith("enc:")
        tid = await nijika_bridge.enqueue_task(
            conn, sealer, task_kind="user_chat", prompt="发呆", job="ask",
            context={"memory_pack": pack, "memory_pack_plan": built.plan(), "memory_pack_sealed": sealed, "memory_pack_meta": built.meta()},
        )
        raw_payload = await conn.fetchval("SELECT payload::text FROM nijika_inbox WHERE id=$1", tid)
        assert "下北泽Livehouse" not in raw_payload and "教授那样从容" not in raw_payload

    claimed = await nijika_bridge.claim_task(pool, sealer, host="test", lane="chat")
    assert claimed is not None and claimed["task_id"] == tid
    mp = claimed["context"].get("memory_pack")
    assert isinstance(mp, dict) and "下北泽Livehouse" in "\n".join(mp.get("observations") or [])


@pytest.mark.asyncio(loop_scope="session")
async def test_hot_stream_trims_to_sliding_window_without_fake_reflections(pool, sealer, clean):
    async with pool.acquire() as conn:
        for i in range(cb.OBSERVATION_MAX_LINES + 8):
            await conn.execute(
                "INSERT INTO journal(on_date, body, created_by) VALUES ($1, $2, 'owner')",
                date(2026, 11, 1), sealer.seal(f"第 {i + 1} 条生活记录片段"),
            )
            if (i + 1) % 20 == 0:
                await cb.observe_incremental(conn, sealer, date(2026, 11, 26))
        out = await cb.observe_incremental(conn, sealer, date(2026, 11, 26))
        assert out["ok"] is True and out["epoch"] >= 2
        built = await cb.build_for_user_chat(conn, sealer, user_text="聊聊近况", mode="inject")
        assert len(built.observations) == cb.OBSERVATION_MAX_LINES
        assert built.reflections == []
        assert f"第 {cb.OBSERVATION_MAX_LINES + 8} 条生活记录片段" in built.observations[-1]


@pytest.mark.asyncio(loop_scope="session")
async def test_scoped_shadow_off_and_concern_relevance_boundaries(pool, sealer, settings, clean, monkeypatch):
    async def fake_pursuing(conn, sealer, limit=12):
        return [
            {"key": "next:heavy", "title": "权重最高但无关", "view": "别的事", "weight": 9.0},
            {"key": "cinema:extended", "title": "加长版字幕", "view": "下载任务失败", "weight": 2.0},
            {"key": "school:name", "title": "学位记姓名", "view": "不能替他确认，他自己决定", "weight": 2.0},
            {"key": "cal-trip", "title": "东京出差日历", "view": "只应在日历相关时出现", "weight": 2.0},
            {"key": "wallpaper-surprise", "title": "周六壁纸惊喜", "view": "画还在生成", "weight": 2.0},
        ]

    monkeypatch.setattr("hakoniwa.heart.pursuing", fake_pursuing)
    async with pool.acquire() as conn:
        await conn.execute(
            "INSERT INTO journal(on_date, body, created_by) VALUES ($1, $2, 'owner')",
            date(2026, 11, 22), sealer.seal("绝密私人日记内容"),
        )
        await cb.observe_incremental(conn, sealer, date(2026, 11, 26))

        # 1. scoped 页面话题：严格隔离全局观察与日记，只注入页面匹配挂念
        cal = await cb.build_for_user_chat(
            conn, sealer, user_text="这天安排怎样", settings=settings,
            chat_scope={"area": "calendar", "object": "day-1"},
            focus_context={"title": "东京出差", "kind": "event"}, mode="inject",
        )
        assert cal.intent == "scoped" and cal.observations == [] and cal.inner == {}
        assert [i.ref for i in cal.items] == ["concern:cal-trip"]

        # 2. 主对话问句相关挂念优先于无关高权重挂念
        wall = await cb.build_for_user_chat(conn, sealer, user_text="壁纸惊喜那件事卡在哪一步了", mode="inject")
        refs = [i.ref for i in wall.items]
        assert "concern:wallpaper-surprise" in refs and "concern:next:heavy" not in refs

        unrelated = await cb.build_for_user_chat(conn, sealer, user_text="那个任务你自己能不能做", mode="inject")
        assert not unrelated.items
        isolated = await cb.build_for_user_chat(conn, sealer, user_text="学位记姓名", scope="work", mode="inject")
        assert not isolated.items
        assert "字幕" not in cb._concern_query_tokens("汉字，幕布")

        # 3. shadow / off / non_owner 边界
        await cb.set_mode(conn, "shadow")
        sh = await cb.build_for_user_chat(conn, sealer, user_text="你好", mode="shadow")
        await cb.record_run(conn, sh)
        assert sh.pack_for_inject() is None
        off = await cb.build_for_user_chat(conn, sealer, user_text="你好", mode="off")
        assert off.skipped == "mode_off"
        bg = await cb.build_for_user_chat(conn, sealer, user_text="你好", trigger="schedule", mode="inject")
        assert bg.skipped == "non_owner_trigger"


@pytest.mark.asyncio(loop_scope="session")
async def test_observe_incremental_skips_drill_archive_threads(pool, sealer, clean):
    """【演练归档】会话里的拟真测试对话不得写入潜意识滚动热观察，以免污染后续真实对话记忆。"""
    async with pool.acquire() as conn:
        drill_tid = await conn.fetchval(
            "INSERT INTO chat_threads(title, archived) VALUES ($1, true) RETURNING id",
            sealer.seal("【演练归档】4项卡点修复复验"),
        )
        r_drill = await conn.fetchval(
            "INSERT INTO butler_runs(job, trigger, model, status, input, summary) VALUES ('ask','owner','hermes-nijika','done',$1,$2) RETURNING id",
            sealer.seal("帮我看眼库里《女高中生的虚度日常》一共几集、带没带中文字幕"),
            sealer.seal("全 12 集齐了，但只有日语字幕。"),
        )
        drill_u = await conn.fetchval(
            "INSERT INTO chat_messages(thread_id, role, speaker, parts, status) VALUES ($1,'user','user',$2,'done') RETURNING id",
            drill_tid, sealer.seal(json.dumps([{"type": "text", "text": "帮我看眼库里《女高中生的虚度日常》一共几集、带没带中文字幕"}], ensure_ascii=False)),
        )
        await conn.execute(
            "INSERT INTO chat_messages(thread_id, parent_id, role, speaker, parts, status, run_id) VALUES ($1,$2,'assistant','nijika',$3,'done',$4)",
            drill_tid, drill_u, sealer.seal(json.dumps([{"type": "text", "text": "全 12 集齐了，但只有日语字幕。"}], ensure_ascii=False)), r_drill,
        )
        real_tid = await conn.fetchval("INSERT INTO chat_threads(title, pin_key) VALUES ('', 'main') RETURNING id")
        r_real = await conn.fetchval(
            "INSERT INTO butler_runs(job, trigger, model, status, input, summary) VALUES ('ask','owner','hermes-nijika','done',$1,$2) RETURNING id",
            sealer.seal("再来一张 我喜欢的画风"),
            sealer.seal("第二张换水彩胶片风来画。"),
        )
        real_u = await conn.fetchval(
            "INSERT INTO chat_messages(thread_id, role, speaker, parts, status) VALUES ($1,'user','user',$2,'done') RETURNING id",
            real_tid, sealer.seal(json.dumps([{"type": "text", "text": "再来一张 我喜欢的画风"}], ensure_ascii=False)),
        )
        await conn.execute(
            "INSERT INTO chat_messages(thread_id, parent_id, role, speaker, parts, status, run_id) VALUES ($1,$2,'assistant','nijika',$3,'done',$4)",
            real_tid, real_u, sealer.seal(json.dumps([{"type": "text", "text": "第二张换水彩胶片风来画。"}], ensure_ascii=False)), r_real,
        )
        out = await cb.observe_incremental(conn, sealer, date(2026, 11, 27))
        assert out["ok"] is True and out["appended"] == 1
        built = await cb.build_for_user_chat(conn, sealer, user_text="聊聊近况", mode="inject")
        joined = "\n".join(built.observations)
        assert "再来一张 我喜欢的画风" in joined
        assert "女高中生的虚度日常" not in joined


@pytest.mark.asyncio(loop_scope="session")
async def test_main_claim_reads_current_confirmed_topic_without_copying_portrait(pool, clean, settings, sealer):
    from hakoniwa import chat_main, clock
    from test_butler import FakeLLM, make_brain

    today = clock.today()
    brain, _ = await make_brain(pool, settings, FakeLLM(), today=today)
    async with pool.acquire() as conn:
        tid = await chat_main.ensure_main_thread(conn, sealer)
        async def seed(words, facet="want", status="confirmed", days=0):
            return await conn.fetchval(
                """INSERT INTO portrait_items(facet,text,quotes,status,seen_at,created_on)
                   VALUES ($1,$2,$3,$4,$5::date - $6::int,$5) RETURNING id""",
                facet, sealer.seal(words), sealer.seal("[]"), status, today, days,
            )
        current = await seed("陶艺练习先做旧泥样品")
        await seed("陶艺练习涉及私人病历", "health")
        await seed("陶艺练习只是未确认猜测", status="proposed")
        await seed("陶艺练习曾是上月首要任务", facet="focus", days=20)
        await seed("钢琴课先弹音阶")

    route = {"chat_thread_id": tid, "main_thread": True, "_caller_scopes": ["sealed"]}
    question = "我想继续陶艺练习，上次决定从哪里开始？"

    async def queue(extra=None, trigger="owner"):
        _, _, queued = await brain._begin_full("ask", trigger, question, None, "fast", {**route, **(extra or {})})
        assert queued
        return queued

    claimed_contexts = []
    async def prompt(queued):
        task = await nijika_bridge.claim_task(pool, sealer, host="test", lane="chat")
        assert task["task_id"] == queued
        claimed_contexts.append(task["context"])
        if task["context"].get("portrait_refs"):
            async with pool.acquire() as conn:
                saved = await conn.fetchval("SELECT payload->'portrait_refs' FROM nijika_inbox WHERE id=$1", queued)
                assert saved == task["context"]["portrait_refs"]
        if task["context"].get("withdrawn_portrait_refs"):
            assert task["context"]["withdrawn_portrait_refs"] == [f"portrait:{current}"]
        await nijika_bridge.complete_task(pool, sealer, brain, {"task_id": queued, "status": "done", "reply": "收到"})
        return _daemon().format_turn_prompt(kind="user_chat", job="ask", prompt=task["prompt"], context=task["context"])

    queued = await queue()
    async with pool.acquire() as conn:
        await conn.execute("UPDATE portrait_items SET text=$1 WHERE id=$2", sealer.seal("陶艺练习先捏空心泥球"), current)
        payload = await conn.fetchval("SELECT payload::text FROM nijika_inbox WHERE id=$1", queued)
        assert "旧泥样品" not in payload and "空心泥球" not in payload
    rendered = await prompt(queued)
    assert "陶艺练习先捏空心泥球" in rendered
    assert any(it.get("trust") == "user_confirmed" for it in (claimed_contexts[-1].get("memory_pack") or {}).get("items", []))
    for excluded in ("旧泥样品", "私人病历", "未确认猜测", "上月首要任务", "钢琴课"):
        assert excluded not in rendered

    for extra in ({"chat_scope": {"area": "music"}}, {"scope": "work"}, {"sensitive": True},
                  {"chat_thread_id": tid + 1000}, {"wake": {"trusted_input": False}}, {"_caller_scopes": ["read"]}):
        assert "空心泥球" not in await prompt(await queue(extra))
    queued = await queue()
    async with pool.acquire() as conn:
        await conn.execute("UPDATE portrait_items SET status='dropped' WHERE id=$1", current)
    assert "空心泥球" not in await prompt(queued)
    assert claimed_contexts[-1]["withdrawn_portrait_refs"] == [f"portrait:{current}"]


@pytest.mark.asyncio(loop_scope="session")
async def test_current_main_portrait_real_correction_budget_and_visibility(pool, clean, sealer):
    """独立验收：真实纠正事务、撤回及有界输出，不把旧判断当现行事实。"""
    from hakoniwa import chat_main, clock, portrait

    today = clock.today()
    async with pool.acquire() as conn:
        tid = await chat_main.ensure_main_thread(conn, sealer)
        await cb.set_mode(conn, "inject")
        context = {"chat_thread_id": tid, "main_thread": True}
        async def seed(words):
            return await conn.fetchval(
                "INSERT INTO portrait_items(facet,text,quotes,status,seen_at,created_on) "
                "VALUES ('want',$1,$2,'confirmed',$3,$3) RETURNING id",
                sealer.seal(words), sealer.seal("[]"), today,
            )
        old = await seed("陶艺练习先做旧泥样品")
        corrected = await portrait.decide(conn, sealer, old, "correct", "陶艺练习先捏空心泥球", today, "owner:chat")
        items = await cb.current_main_portrait(conn, sealer, context, "陶艺练习")
        assert len(items) == 1
        assert items[0]["ref"] == f"portrait:{corrected['replaced_by']}"
        assert "纠正了旧判断" in items[0]["excerpt"]
        assert "旧泥样品" in items[0]["excerpt"] and "空心泥球" in items[0]["excerpt"]
        assert "不要沿用旧判断" in items[0]["excerpt"]
        await portrait.decide(conn, sealer, corrected["replaced_by"], "drop", "", today, "owner:chat")
        assert await cb.current_main_portrait(conn, sealer, context, "陶艺练习") == []
        for text in ("陶艺练习先做杯子", "陶艺练习先做盘子", "陶艺练习先做碗", "陶艺练习" + "细节" * 130):
            await seed(text)
        items = await cb.current_main_portrait(conn, sealer, context, "陶艺练习")
        assert len(items) == 2
        assert all(len(item["excerpt"]) <= 240 for item in items)
        assert sum(len(item["excerpt"]) for item in items) <= 480
        assert all("细节" not in item["excerpt"] for item in items)
        for extra in ({"no_observe": True}, {"main_thread": False}, {"chat_scope": {"area": "music"}}, {"scope": "work"}):
            assert await cb.current_main_portrait(conn, sealer, {**context, **extra}, "陶艺练习") == []
        for mode in ("off", "shadow"):
            await cb.set_mode(conn, mode)
            assert await cb.current_main_portrait(conn, sealer, context, "陶艺练习") == []
        await cb.set_mode(conn, "inject")
        await conn.execute("UPDATE chat_threads SET archived=true WHERE id=$1", tid)
        assert await cb.current_main_portrait(conn, sealer, context, "陶艺练习") == []

@pytest.mark.asyncio(loop_scope="session")
async def test_portrait_old_preference_and_corrected_source(pool, clean, sealer):
    from hakoniwa import chat_main, clock, portrait
    async with pool.acquire() as conn:
        tid = await chat_main.ensure_main_thread(conn, sealer)
        await cb.set_mode(conn, "inject")
        context = {"chat_thread_id": tid, "main_thread": True}
        async def seed(text):
            return await conn.fetchval("INSERT INTO portrait_items(facet,text,quotes,status,seen_at,created_on) VALUES ('want',$1,$2,'confirmed',$3,$3) RETURNING id", sealer.seal(text), sealer.seal('[]'), clock.today())
        coffee = await seed('木工榫卯练习先锯燕尾榫小样')
        for i in range(40):
            await seed(f'阳台薄荷浇水观察叶片状态第{i}项')
        assert [x['ref'] for x in await cb.current_main_portrait(conn,sealer,context,'木工榫卯练习今天接着做，先从哪里开始？')] == [f'portrait:{coffee}']
        old = await seed('水彩练习先铺普鲁士蓝冷底')
        changed = await portrait.decide(conn,sealer,old,'correct','铅笔松散轮廓，再铺赭石暖底',clock.today(),'owner')
        items = await cb.current_main_portrait(conn,sealer,context,'普鲁士蓝还照旧吗？')
        assert items[0]['ref'] == f"portrait:{changed['replaced_by']}"
        assert '不要沿用旧判断' in items[0]['excerpt']
        await portrait.decide(conn,sealer,changed['replaced_by'],'drop','',clock.today(),'owner')
        assert await cb.current_main_portrait(conn,sealer,context,'普鲁士蓝还照旧吗？') == []


def test_withdrawn_provenance_changes_request_only_and_leaves_legacy_history():
    from types import SimpleNamespace
    import copy
    mod = _daemon()
    source = {'role':'user','content':'炉具带什么？','display_metadata':{'portrait_refs':['portrait:17']}}
    history = [source, {'role':'assistant','content':'原先的炉具决定'}, {'role':'user','content':'照旧吗？'}]
    saved = copy.deepcopy(history)
    # Hermes strips UI metadata and prepends the system message for model input.
    messages = [{'role':'system','content':'虹夏'}, *[{k:v for k,v in x.items() if k!='display_metadata'} for x in history]]
    agent=SimpleNamespace(context_compressor=SimpleNamespace(select_context=lambda messages, **kwargs: messages))
    with mod._tb.request_context(agent,'',withdrawn_portrait_refs=['portrait:17']):
        request=agent.context_compressor.select_context(messages,conversation_messages=history,incoming_message=history[-1],budget_tokens=0)
    assert request[1]["content"] == "炉具带什么？"
    assert "撤回" in request[-1]["content"]
    assert "原先的炉具决定" not in request[-1]["content"] and "原先的炉具决定" not in request[1]["content"]
    assert history == saved and messages[1]["content"] == "炉具带什么？"
    legacy=[{k:v for k,v in x.items() if k!='display_metadata'} for x in history]
    with mod._tb.request_context(agent,'',withdrawn_portrait_refs=['portrait:17']):
        request=agent.context_compressor.select_context(messages,conversation_messages=legacy,incoming_message=legacy[-1],budget_tokens=0)
    assert "撤回" not in request[1]["content"] and "撤回" not in request[-1]["content"]  # No invented provenance for pre-upgrade history.

@pytest.mark.asyncio(loop_scope="session")
async def test_withdrawal_matches_recent_visible_answer_without_sending_revoked_text(pool, clean, sealer):
    import hashlib
    from hakoniwa import chat_main, clock, portrait
    async with pool.acquire() as conn:
        tid = await chat_main.ensure_main_thread(conn,sealer)
        original='露营炉具决定用轻量化钛合金柴火炉'
        item=await conn.fetchval("INSERT INTO portrait_items(facet,text,quotes,status,seen_at,created_on) VALUES ('want',$1,$2,'confirmed',$3,$3) RETURNING id",sealer.seal(original),sealer.seal('[]'),clock.today())
        old_answer='上次定的是带轻量化钛合金柴火炉。'
        await conn.execute("INSERT INTO chat_messages(thread_id,role,speaker,parts,status) VALUES ($1,'assistant','nijika',$2,'done')",tid,sealer.seal(json.dumps([{'type':'text','text':old_answer}])))
        assert await cb.withdrawn_answer_digests(conn,sealer,tid)==[]
        await portrait.decide(conn,sealer,item,'drop','',clock.today(),'owner')
        digests=await cb.withdrawn_answer_digests(conn,sealer,tid)
        assert digests == [hashlib.sha256(old_answer.encode()).hexdigest()]
        assert original not in str(digests) and old_answer not in str(digests)
        # An unrelated new branch is not retrospectively invalidated.
        await conn.execute("INSERT INTO chat_messages(thread_id,role,speaker,parts,status) VALUES ($1,'assistant','nijika',$2,'done')",tid,sealer.seal(json.dumps([{'type':'text','text':'露营记得看天气预报。'}])))
        assert await cb.withdrawn_answer_digests(conn,sealer,tid)==[]
        other=await conn.fetchval("INSERT INTO chat_threads(title) VALUES ($1) RETURNING id",sealer.seal('另一会话'))
        foreign=await conn.fetchval("INSERT INTO chat_messages(thread_id,role,speaker,parts,status) VALUES ($1,'assistant','nijika',$2,'done') RETURNING id",other,sealer.seal(json.dumps([{'type':'text','text':old_answer}])))
        await conn.execute("INSERT INTO chat_messages(thread_id,parent_id,role,speaker,parts,status) VALUES ($1,$2,'user','user',$3,'done')",tid,foreign,sealer.seal('[]'))
        assert await cb.withdrawn_answer_digests(conn,sealer,tid)==[]


def test_withdrawn_answer_fingerprint_only_marks_exact_assistant_reply():
    import hashlib
    from types import SimpleNamespace
    mod=_daemon()
    old='上次定的是带轻量化钛合金柴火炉。'
    messages=[{'role':'assistant','content':old},{'role':'user','content':'照旧吗？'}]
    agent=SimpleNamespace(context_compressor=SimpleNamespace(select_context=lambda messages,**kwargs:messages))
    with mod._tb.request_context(agent,'',withdrawn_answer_digests=[hashlib.sha256(old.encode()).hexdigest()]):
        request=agent.context_compressor.select_context(messages,conversation_messages=messages,incoming_message=messages[-1],budget_tokens=0)
    assert request[0]["content"] == old
    assert "撤回" in request[-1]["content"] and "无关的其他有效工程与事实决定继续保留" in request[-1]["content"]
    assert messages[0]['content']==old


def test_normal_request_does_not_hash_old_answers(monkeypatch):
    from types import SimpleNamespace
    mod=_daemon()
    def unexpected(*args,**kwargs):
        raise AssertionError('ordinary turn must not hash historical answers')
    monkeypatch.setattr(mod._tb.hashlib,'sha256',unexpected)
    history=[{'role':'assistant','content':'旧回答'*1000},{'role':'user','content':'今天好呀'}]
    agent=SimpleNamespace(context_compressor=SimpleNamespace(select_context=lambda messages,**kwargs:messages))
    with mod._tb.request_context(agent,'本轮普通资料'):
        result=agent.context_compressor.select_context(history,conversation_messages=history,incoming_message=history[-1],budget_tokens=0)
    assert result[0]==history[0]


@pytest.mark.asyncio(loop_scope="session")
async def test_portrait_content_words_recall_without_generic_phrase_injection(pool, clean, sealer):
    from hakoniwa import chat_main, clock
    cases = [
        ('手冲咖啡水温不超过九十度', '刚磨了点豆子准备手冲，壶里烧到几度合适？', True),
        ('连熬三晚反胃只想喝热白粥', '有点反胃，今天点什么外卖？', True),
        ('痛风发作不喝浓肉汤', '我痛风需要注意啥？', True),
        ('便当只放番茄炒蛋和紫米饭', '便当放什么来着？', True),
        ('星期五下午先准备课题组文献汇报幻灯片', '星期五早上抽血，先准备点水带着能喝吗？', False),
        ('最近晚上看屏幕眼睛干涩', '最近晚上想用高压锅炖牛腩，多久合适？', False),
        ('整理桌面线材先准备魔术贴扎带', '整理衣柜换季毛衣怎样少起褶？', False),
        ('星期三下午复习德语虚拟式', '星期三下午去修车需要提前预约吗？', False),
        ('准备视频剪辑时按机位分类', '准备早餐煎鸡蛋放多少油？', False),
        ('晚上练习小提琴避免揉弦', '晚上想看一部悬疑电影', False),
        ('整理研究笔记统一用Zettelkasten编号', '整理厨房橱柜怎么节省空间？', False),
    ]
    async with pool.acquire() as conn:
        tid=await chat_main.ensure_main_thread(conn,sealer)
        await cb.set_mode(conn,'inject')
        for words,question,expected in cases:
            await conn.execute('DELETE FROM portrait_items')
            await conn.execute("INSERT INTO portrait_items(facet,text,quotes,status,seen_at,created_on) VALUES ('want',$1,$2,'confirmed',$3,$3)",sealer.seal(words),sealer.seal('[]'),clock.today())
            items=await cb.current_main_portrait(conn,sealer,{'chat_thread_id':tid,'main_thread':True},question)
            assert bool(items) == expected, (question,items)


@pytest.mark.asyncio(loop_scope="session")
@pytest.mark.parametrize("domain", ["reading", "music"])
async def test_scene_c_actual_recall_then_correction_and_unrelated_turn(pool, sealer, settings, clean, domain):
    """Scene C: real enqueue/claim/prompt, isolated authored evidence and corrected current recall. No model response."""
    from hakoniwa import books, chat_main, clock, music_http, music_talk, portrait
    from test_butler import FakeLLM, make_brain

    today = clock.today()
    gw = FakeLLM()
    brain, _ = await make_brain(pool, settings, gw, today=today)
    from zoneinfo import ZoneInfo
    topic = "夏夜车站吉他前奏" if domain == "music" else "折桥寓言的沉默"
    former = f"{topic}：当时把停顿理解为赞同"
    current = f"{topic}：停顿只是在犹豫，不表示赞同"
    unrelated = "中午公交票去哪里报销？"
    originally_heard = "前奏的人停了一拍才进主旋律"
    quote = "他收住话音，把那封未拆的信放回桌角。"
    song = {"id": "scene-c-1", "title": "夏夜车站", "artist": "虚构演奏者"}

    async with pool.acquire() as c:
        await cb.set_mode(c, "inject")
        tid = await chat_main.ensure_main_thread(c, sealer)
        former_id = await c.fetchval(
            "INSERT INTO portrait_items(facet,text,quotes,status,seen_at,created_on) "
            "VALUES ('want',$1,$2,'confirmed',$3,$3) RETURNING id",
            sealer.seal(former), sealer.seal(json.dumps([{"kind": "said", "quote": former, "date": str(today)}], ensure_ascii=False)),
            today,
        )
        if domain == "reading":
            async def book(name):
                return await c.fetchval(
                    "INSERT INTO book_downloads(title,authors,extension,file_name,file_path,file_size,actor) VALUES($1,'合成作者','epub','placeholder.epub','/tmp/nonexistent-synthetic.epub',0,'owner') RETURNING id",
                    name,
                )

            source = await book("折桥寓言")
            other = await book("河岸练习")
            hl = (await books.add_highlight(c, source, cfi="epubcfi(/6/2!/4/2:0)", quote=quote,
                                            note=former, chapter_title="合成第一章"))["highlight"]["id"]
            scoped = {"chat_scope": {"area": "books", "object": str(other)}, "focus_context": {"collection": "books", "id": str(other), "title": "河岸练习"}}
            scoped_question = "你还记得我读《折桥寓言》时怎么解释那个停顿吗？"
        else:
            note_id = (await music_talk.remember_note(c, sealer, music_http.OWNER_KEY, song, originally_heard))["id"]
            await music_talk.remember_note(c, sealer, music_http.OWNER_KEY,
                                           {**song, "artist": "另一个虚构艺人"}, "另一首同名曲不能串进来")
            scoped = {"chat_scope": {"area": "music", "object": song["id"]},
                      "focus_context": {"collection": "music", "kind": "song", "id": song["id"], "title": song["title"], "subtitle": song["artist"]}}
            scoped_question = "这首的前奏我以前说过什么？"
        reach_before = await c.fetchval("SELECT count(*) FROM her_reach_log")

    base = {"chat_thread_id": tid, "main_thread": True, "_caller_scopes": ["sealed"]}
    mod = _daemon()

    async def queue(q, extra=None):
        _, _, queued = await brain._begin_full("ask", "owner", q, None, "fast", {**base, **(extra or {})})
        assert queued
        return queued

    async def claim(queued):
        task = (await nijika_bridge.poll_and_claim(pool, sealer, host="synthetic-c", wait_sec=0, lane="chat"))["task"]
        assert task["task_id"] == queued
        ctx = task["context"]
        model_input = mod.format_turn_prompt(kind="user_chat", job="ask", prompt=task["prompt"], context=ctx)
        await nijika_bridge.complete_task(pool, sealer, brain, {"task_id":queued, "run_id":task["run_id"], "status":"done", "reply":"合成结束标记，不代表小夏作答。"})
        return model_input, ctx

    first, first_ctx = await claim(await queue(topic + "，我以前怎么理解这段？"))
    approved = [i["ref"] for i in first_ctx.get("memory_pack", {}).get("items", []) if i.get("domain") == "portrait"]
    assert approved == [f"portrait:{former_id}"] and former in first
    if domain == "reading":
        sc, sc_ctx = await claim(await queue(scoped_question, scoped))
        match = next(i for i in sc_ctx['memory_pack']['items'] if i['reason'] == 'cognitive_and_crossbook')
        assert match['evidence_refs'] == [f'book_highlight:{hl}']
        assert "《河岸练习》" in sc and "跨书思考关联" in sc and "《折桥寓言》" in sc and former in sc
        # Simulate ordinary library growth: adding notes to another book must
        # not evict evidence from the book that was explicitly named.
        async with pool.acquire() as c:
            noise = await book("合成无关笔记本")
            await c.execute(
                """INSERT INTO book_highlights (book_id,cfi,quote,note,updated_at)
                   SELECT $1,'noise:' || n,'无关句子','无关看法',now() + n * interval '1 second'
                   FROM generate_series(1,19) AS n""", noise,
            )
        for n in (19, 20):
            if n == 20:
                async with pool.acquire() as c:
                    await c.execute("""INSERT INTO book_highlights (book_id,cfi,quote,note,updated_at)
                                       VALUES ($1,'noise:20','无关句子','无关看法',now() + interval '20 seconds')""", noise)
            recall, ctx = await claim(await queue(scoped_question, scoped))
            refs = [r for i in ctx.get("memory_pack", {}).get("items", []) for r in i.get("evidence_refs", [])]
            assert refs == [f"book_highlight:{hl}"], f"{n} unrelated notes: {refs}"
            assert former in recall
    else:
        # Current behavior is measured separately: explicit per-song retrieve keeps the owner's exact words.
        async with pool.acquire() as c:
            original = await music_talk.notes(c, sealer, music_http.OWNER_KEY, song["title"], song["artist"])
            assert [(n["id"], n["quote"]) for n in original] == [(note_id, originally_heard)]
            explicit = await music_talk.chat_block(c, sealer, ZoneInfo("Asia/Tokyo"), owner=music_http.OWNER_KEY, song=song)
            assert originally_heard in explicit and "另一首同名曲不能串进来" not in explicit

    queued = await queue(topic + "，现在还是这样想的吗？")
    async with pool.acquire() as c:
        correction = await portrait.decide(c, sealer, former_id, "correct", current, today, "owner")
        if domain == "reading":
            await books.update_highlight(c, source, hl, note=current)
            record = await c.fetchrow("SELECT quote,note FROM book_highlights WHERE id=$1 AND book_id=$2", hl, source)
            assert dict(record) == {"quote":quote, "note":current}
    corrected, after = await claim(queued)
    assert [i["ref"] for i in after["memory_pack"]["items"] if i.get("domain") == "portrait"] == [f"portrait:{correction['replaced_by']}"]
    assert current in corrected and "不要沿用旧判断" in corrected
    assert f"旧判断「{former}」" in corrected
    assert f"portrait:{former_id}" in after.get("withdrawn_portrait_refs", [])
    if domain == "reading":
        sc, _ = await claim(await queue(scoped_question, scoped))
        assert "《折桥寓言》" in sc and current in sc and former not in sc
        quiet_scope, _ = await claim(await queue("这本书的第一章标题是什么？", scoped))
        assert "《折桥寓言》" not in quiet_scope and current not in quiet_scope
        # A second edition with no notes still makes a name ambiguous.
        pending = await queue(scoped_question, scoped)
        async with pool.acquire() as c:
            duplicate = await book("折桥寓言")
        ambiguous, _ = await claim(pending)
        assert current not in ambiguous
        # Keyword matching in a separate recent-notes path must not bypass it.
        async with pool.acquire() as c:
            await books.add_highlight(c, duplicate, cfi="epubcfi(/6/2!/4/2:0)", quote="同名版本的合成句子。",
                                      note="同名另一册的看法 误匹配暗号")
        ambiguous, ctx = await claim(await queue(scoped_question + " 误匹配暗号", scoped))
        assert "同名另一册的看法" not in ambiguous and current not in ambiguous
        assert not any(i.get("evidence_refs") for i in ctx.get("memory_pack", {}).get("items", []))

        # Revocation of the source between enqueue and delivery must not
        # restore the old sealed snapshot (including already queued turns).
        async with pool.acquire() as c:
            await c.execute("DELETE FROM book_downloads WHERE id=$1", duplicate)
        pending = await queue(scoped_question, scoped)
        async with pool.acquire() as c:
            await books.update_highlight(c, source, hl, note="二次改口：只记得那封信")
        latest, last_ctx = await claim(pending)
        assert "二次改口：只记得那封信" in latest and current not in latest
        assert f"book_highlight:{hl}" in str(last_ctx.get("memory_pack", {}))
        pending = await queue(scoped_question, scoped)
        async with pool.acquire() as c:
            await c.execute("DELETE FROM book_downloads WHERE id=$1", source)
        withdrawn, _ = await claim(pending)
        assert "二次改口：只记得那封信" not in withdrawn and quote not in withdrawn
        restricted, _ = await claim(await queue(scoped_question, {**scoped, "_caller_scopes": []}))
        assert "跨书思考关联" not in restricted and "正在共读" not in restricted
    else:
        music_scoped, ctx = await claim(await queue(scoped_question, scoped))
        assert "夏夜车站" in music_scoped and "另一首同名曲不能串进来" not in music_scoped

        def refs(envelope):
            return [r for i in envelope.get("memory_pack", {}).get("items", [])
                    if i["domain"] == "music" for r in i["evidence_refs"]]

        assert originally_heard in music_scoped and refs(ctx) == [f"song_note:{note_id}"]
        assert current not in music_scoped and former not in music_scoped  # no global portrait on page
        pending = await queue(scoped_question, scoped)
        amended = "更正：这版换气在主旋律之后，不是前奏。"
        async with pool.acquire() as c:
            await c.execute(
                """INSERT INTO music_plays(owner,play_id,song_id,title,artist,duration,listened,position,
                    reason,outcome,queued_by,started_at)
                   VALUES ($1,'scene-c-play',$2,$3,$4,200,200,200,'ended','finished','user',now())""",
                music_http.OWNER_KEY, song["id"], song["title"], song["artist"],
            )
            corrected_note = await music_talk.remember_note(c, sealer, music_http.OWNER_KEY, song, amended)
            live = {**song, "id": "scene-c-2", "title": "夏夜车站 (Live)"}
            for i in range(10):
                await music_talk.remember_note(c, sealer, music_http.OWNER_KEY, live, f"现场版的独立感想 {i}")
            await music_talk.remember_note(c, sealer, "owner:other", song, "其他账户的感想")
        newer, newer_ctx = await claim(pending)
        assert refs(newer_ctx) == [f"song_note:{corrected_note['id']}", f"song_note:{note_id}"]
        assert newer.index(amended) < newer.index(originally_heard)
        assert "放过这首 1 次" in newer and "还没放过这首" not in newer
        assert "不代表现在" in newer and "更正" in newer
        assert all(x not in newer for x in ("现场版的独立感想", "其他账户的感想", current, former))
        for flag in ({"_caller_scopes": []}, {"no_observe": True}, {"scope": "work"}):
            withheld, withheld_ctx = await claim(await queue(scoped_question, {**scoped, **flag}))
            assert not refs(withheld_ctx) and amended not in withheld and originally_heard not in withheld
        wrong = {**scoped, "chat_scope": {"area": "music", "object": live["id"]}}
        assert not refs((await claim(await queue(scoped_question, wrong)))[1])
        pending = await queue(scoped_question, scoped)
        async with pool.acquire() as c:
            await c.execute("DELETE FROM music_song_notes WHERE id=ANY($1::bigint[])", [note_id, corrected_note["id"]])
        gone, gone_ctx = await claim(pending)
        assert not refs(gone_ctx) and originally_heard not in gone and amended not in gone

    other, other_ctx = await claim(await queue(unrelated))
    assert not [i for i in other_ctx.get("memory_pack", {}).get("items", []) if i.get("domain") == "portrait"]
    assert former not in other and current not in other and originally_heard not in other and quote not in other
    async with pool.acquire() as c:
        assert await c.fetchval("SELECT count(*) FROM her_reach_log") == reach_before
    assert gw.requests == []


@pytest.mark.asyncio(loop_scope="session")
async def test_cinema_scope_only_exact_live_concern_on_claim(pool, clean, settings, sealer):
    from hakoniwa import chat_main, clock, heart
    from test_butler import FakeLLM, make_brain

    brain, _ = await make_brain(pool, settings, FakeLLM(), today=clock.today())
    async with pool.acquire() as conn:
        tid = await chat_main.ensure_main_thread(conn, sealer)

        async def seed(key, view):
            return await conn.fetchval(
                """INSERT INTO concerns(key,origin,title,view,status)
                   VALUES($1,'user',$2,$3,'waiting') RETURNING id""",
                key, sealer.seal("同名片"), sealer.seal(view),
            )
        a = await seed("cinema:40", "旧片未补")
        other = await seed("cinema:401", "本片字幕")
        await seed("music:401", "同号歌曲")

    async def request(obj, *, focus=None, mark=None, extra=None):
        ctx = {"chat_thread_id": tid, "main_thread": True, "_caller_scopes": ["sealed"],
               "chat_scope": {"area": "cinema", "object": obj},
               "focus_context": focus or {"title": "同名片" if obj else "放映厅", "app_label": "放映厅"}, **(extra or {})}
        _, _, qid = await brain._begin_full("ask", "owner", "下一话呢？", None, "fast", ctx)
        async with pool.acquire() as conn:
            queued = await conn.fetchval("SELECT payload->'context' FROM nijika_inbox WHERE id=$1", qid)
            if obj:
                assert not queued.get("memory_pack_sealed")
            if obj == "401":
                legacy = cb.seal_inject_pack(sealer, {"version": 2, "lane": "scoped", "items": [
                    {"ref": "concern:cinema:40", "domain": "concern", "excerpt": "过时串片"},
                ]})
                await conn.execute(
                    "UPDATE nijika_inbox SET payload=jsonb_set(payload, '{context,memory_pack_sealed}', to_jsonb($2::text)) WHERE id=$1",
                    qid, legacy,
                )
            if mark:
                await heart.user_mark(conn, sealer, mark[0], mark[1], "本人纠正勿外带", clock.now())
        task = await nijika_bridge.claim_task(pool, sealer, host="test", lane="chat")
        assert task["task_id"] == qid and task["context"]["chat_scope"]["object"] == obj
        await nijika_bridge.complete_task(pool, sealer, brain, {"task_id": qid, "status": "done", "reply": "收到"})
        return [i["excerpt"] for i in task["context"].get("memory_pack", {}).get("items", [])]

    assert await request("40") == ["同名片：旧片未补"]
    assert await request("401") == ["同名片：本片字幕"]
    assert set(await request("")) == {"同名片：旧片未补", "同名片：本片字幕"}
    assert not await request("4")
    assert not await request("401", focus={"title": "同名片", "id": "40"})
    assert not await request("401", extra={"no_observe": True})
    assert not await request("40", mark=(a, "correct"))
    assert not await request("40")
    assert await request("401") == ["同名片：本片字幕"]
    assert not await request("401", mark=(other, "mute"))


@pytest.mark.asyncio(loop_scope="session")
async def test_main_claim_reuses_one_relevant_lesson_without_replaying_its_source(pool, clean, settings, sealer):
    from types import SimpleNamespace

    from hakoniwa import chat_main, clock, growth, nijika_mcp, plain_chat
    from hakoniwa.auth import Principal
    from test_butler import FakeLLM, make_brain

    brain, _ = await make_brain(pool, settings, FakeLLM(), today=clock.today())
    st = SimpleNamespace(pool=pool, sealer=sealer, brain=brain)
    who = Principal("key", "nijika-home", frozenset({"read", "write", "sealed", "nijika"}), "test")
    async with pool.acquire() as c:
        tid = await chat_main.ensure_main_thread(c, sealer)
    key = "lesson:life:market"
    question = "卖家又回复什么了？顺便帮我写个草稿，先别发。"
    method = "卖家回复先看原话，再核对草稿是否保存。"
    evidence = "只在复盘时查看的原始邮件和编号"

    async def learn(k, summary, source=evidence, title="卖家"):
        result = await nijika_mcp.nijika_dispatch_op(
            st, who, op="learn", run_id=0, key=k, title=title, summary=summary, evidence=source, detail="不随本轮转交的细节",
        )
        assert result["ok"]
        assert result["reusable"] is bool(source and title)

    async def queue(text=question, **extra):
        route = {"chat_thread_id": tid, "main_thread": True, "_caller_scopes": ["sealed"], **extra}
        _, _, qid = await brain._begin_full("ask", "owner", text, None, "fast", route)
        assert qid
        return qid

    async def claim(qid):
        task = await nijika_bridge.claim_task(pool, sealer, host="test", lane="chat")
        assert task["task_id"] == qid
        async with pool.acquire() as c:
            stored = await c.fetchval("SELECT (payload || timing)::text FROM nijika_inbox WHERE id=$1", qid)
        assert evidence not in stored and method not in stored and key not in stored
        ctx = task["context"]
        rendered = _daemon().format_turn_prompt(kind="user_chat", job="ask", prompt=task["prompt"], context=ctx)
        assert evidence not in rendered and "不随本轮转交" not in rendered
        await nijika_bridge.complete_task(pool, sealer, brain, {"task_id": qid, "status": "done", "reply": "收到"})
        return [i for i in ctx.get("memory_pack", {}).get("items", []) if i["domain"] == "lesson"], rendered

    await learn(key, "卖家回复的老办法是只看标题。")
    queued = await queue()
    await learn(key, method, title="卖家 卖家说 站内信 ジモティー")
    await learn("lesson:life:unsourced", "卖家回复草稿缺少来源。", "")
    await learn("lesson:life:legacy", "卖家回复草稿仅供复盘。", title="")
    await learn("lesson:life:other", "查账单先核币种。", question)
    await learn("lesson:life:partial", "卖家回复要分清日期。")
    assert (await nijika_mcp.nijika_context_op(st, who, scope="work"))["learning"]["topic_recall"] == "inject"
    items, rendered = await claim(queued)
    assert [i["ref"] for i in items] == [key]
    assert items[0]["trust"] != "user_confirmed"
    assert method in rendered and "老办法" not in rendered and "缺少来源" not in rendered
    async with pool.acquire() as c:
        run_id = await c.fetchval("SELECT run_id FROM nijika_inbox WHERE id=$1", queued)
        message = await plain_chat.post_from_her(c, sealer, thread_id=tid, run_id=run_id, text="回执已核对")
        mid = message["message_id"]
        assert await growth.set_mark(c, mid, "got")
        assert (await growth.recent_marks(c, sealer))[0]["lesson_at_claim"] == key
        other = await plain_chat.post_from_her(c, sealer, thread_id=tid, text="回执已核对")
        assert await growth.set_mark(c, other["message_id"], "missed")
        marks = {m["message_id"]: m for m in await growth.recent_marks(c, sealer)}
        assert "lesson_at_claim" not in marks[other["message_id"]]
        assert await growth.set_mark(c, other["message_id"], "")
        assert await growth.set_mark(c, mid, "")
        assert not await growth.recent_marks(c, sealer)
    for text in ("卖家说啥？", "ジモティー有消息吗", "站内信呢"):
        assert [i["ref"] for i in (await claim(await queue(text)))[0]] == [key]
    for text in ("最近工作好累", "商场的卖家挺热情", "今天聊点什么？", "会议邮件回复写份草稿"):
        assert not (await claim(await queue(text)))[0]
    # 短语里的片段加上做法里的常用词，不能把相册导出认成数据库全量导出。
    backup = "lesson:ops:backup"
    await learn(backup, "核对导出和验读，只交代能证实的进度。", title="备份 全量导出")
    assert not (await claim(await queue("我刚才交代你导出相册的事结果怎样了？")))[0]
    assert [i["ref"] for i in (await claim(await queue("今早全量导出来了吗？")))[0]] == [backup]
    await learn("lesson:engineering:retry", "查原单核实请求号。", title="工坊 超时")
    assert not (await claim(await queue("视频播放器请求超时了，为什么？")))[0]
    items, _ = await claim(await queue("工坊那个任务又超时了"))
    assert [i["ref"] for i in items] == ["lesson:engineering:retry"]
    for extra in ({"scope": "work"}, {"chat_scope": {"area": "music"}}, {"no_observe": True},
                  {"sensitive": True}, {"wake": {"trusted_input": False}}, {"_caller_scopes": ["read"]},
                  {"chat_thread_id": tid + 1}):
        assert not (await claim(await queue(**extra)))[0]
    queued = await queue()
    async with pool.acquire() as c:
        await c.execute("DELETE FROM butler_notes WHERE key IN ($1, 'lesson:life:partial')", key)
    assert not (await claim(queued))[0]
    await learn(key, method)
    queued = await queue()
    async with pool.acquire() as c:
        await cb.set_mode(c, "off")
    assert not (await claim(queued))[0]
    assert (await nijika_mcp.nijika_context_op(st, who, scope="work"))["learning"]["topic_recall"] == "off"


@pytest.mark.asyncio(loop_scope="session")
async def test_owner_main_concerns_are_rechecked_at_claim(pool, clean, settings, sealer):
    from hakoniwa import chat_main, clock, heart
    from test_butler import FakeLLM, make_brain

    brain, _ = await make_brain(pool, settings, FakeLLM(), today=clock.today())
    async with pool.acquire() as c:
        tid = await chat_main.ensure_main_thread(c, sealer)
        ids = [await c.fetchval(
            """INSERT INTO concerns(key,origin,title,view,status)
               VALUES($1,'user',$2,$3,'waiting') RETURNING id""",
            f"user:{k}", sealer.seal("云海列车字幕"), sealer.seal(words),
        ) for k, words in (("a", "等待旧字幕"), ("b", "剧版校对中"))]
        await c.execute(
            """INSERT INTO portrait_items(facet,text,quotes,status,seen_at,created_on)
               VALUES('want',$1,$2,'confirmed',$3,$3)""",
            sealer.seal("云海列车只要原声"), sealer.seal("[]"), clock.today(),
        )

    async def ask(*, mark=None, extra=None, archive=False):
        ctx = {"chat_thread_id": tid, "main_thread": True, "_caller_scopes": ["sealed"], **(extra or {})}
        _, _, qid = await brain._begin_full("ask", "owner", "云海列车字幕进度呢？", None, "fast", ctx)
        async with pool.acquire() as c:
            if mark == "pause":
                await heart.set_paused(c, sealer, ids[0], "", True, clock.now())
            elif mark:
                await heart.user_mark(c, sealer, ids[0], mark, "电影版当时已经看完", clock.now())
            if archive:
                await c.execute("UPDATE chat_threads SET archived=true WHERE id=$1", tid)
        task = await nijika_bridge.claim_task(pool, sealer, host="test", lane="chat")
        assert task["task_id"] == qid
        async with pool.acquire() as c:
            assert "电影版当时已经看完" not in await c.fetchval("SELECT payload::text FROM nijika_inbox WHERE id=$1", qid)
        await nijika_bridge.complete_task(pool, sealer, None, {"task_id": qid, "status": "done", "reply": "收到"})
        return task["context"].get("memory_pack", {}).get("items", [])

    normal = await ask()
    assert any("等待旧字幕" in i["excerpt"] and i["trust"] == "nijika_hypothesis" for i in normal)
    for items in (await ask(mark="correct"), await ask()):
        got = {i["ref"]: i for i in items}
        fixed = got["concern:user:a"]
        assert fixed["trust"] == "owner_quote" and "本人纠正时说：「电影版当时已经看完」" in fixed["excerpt"]
        assert "等待旧字幕" not in str(items)
        assert "剧版校对中" in got["concern:user:b"]["excerpt"]
        assert any("云海列车只要原声" in i["excerpt"] and i["trust"] == "user_confirmed" for i in items)
    for extra in ({"no_observe": True}, {"sensitive": True}, {"_caller_scopes": ["read"]},
                  {"wake": {"trusted_input": False}}, {"scope": "work"}):
        assert not await ask(extra=extra)
    paused = await ask(mark="pause")
    assert not any(i["ref"] == "concern:user:a" for i in paused)
    assert any(i["ref"] == "concern:user:b" for i in paused)
    async with pool.acquire() as c:
        await heart.set_paused(c, sealer, ids[0], "", False, clock.now())
    assert any("电影版当时已经看完" in i["excerpt"] for i in await ask())
    muted = await ask(mark="mute")
    assert not any(i["ref"] == "concern:user:a" for i in muted)
    assert any(i["ref"] == "concern:user:b" for i in muted)
    assert not await ask(archive=True)

@pytest.mark.asyncio(loop_scope="session")
async def test_direct_work_titles_do_not_trade_places_with_shared_actions(pool, clean, settings, sealer):
    from hakoniwa import chat_main, clock, heart
    from test_butler import FakeLLM, make_brain

    brain, _ = await make_brain(pool, settings, FakeLLM(), today=clock.today())
    async with pool.acquire() as c:
        tid = await chat_main.ensure_main_thread(c, sealer)

        async def seed(key, title, weight):
            return await c.fetchval(
                """INSERT INTO concerns(key,origin,title,view,status,weight)
                   VALUES($1,'user',$2,$3,'waiting',$4) RETURNING id""",
                key, sealer.seal(title), sealer.seal(key + "的旧进度"), weight,
            )

        a = await seed("a", "霁月", 1)
        await seed("b", "《青川》补番 第一季", 9)
        await seed("c", "北海 第一季", 8)
        await seed("e", "霁月续篇", 7)
        await seed("f", "录音归档", 3)
        await seed("cinema:102", "芦苇 找字幕", 8)
        await seed("g", "搬家 纸箱", 2)
        await seed("h", "采购 三脚架", 2)
        await c.execute(
            """INSERT INTO portrait_items(facet,text,quotes,status,seen_at,created_on)
               VALUES('want',$1,$2,'confirmed',$3,$3)""",
            sealer.seal("录音归档保留无损版本"), sealer.seal("[]"), clock.today(),
        )
        await c.execute(
            """INSERT INTO portrait_items(facet,text,quotes,status,seen_at,created_on)
               VALUES('want',$1,$2,'confirmed',$3,$3)""",
            sealer.seal("霁月只想听日语原声"), sealer.seal("[]"), clock.today(),
        )

    async def ask(text, *, mark=None, legacy=False, rename=False):
        ctx = {"chat_thread_id": tid, "main_thread": True, "_caller_scopes": ["sealed"]}
        _, _, qid = await brain._begin_full("ask", "owner", text, None, "fast", ctx)
        async with pool.acquire() as c:
            sealed = await c.fetchval("SELECT payload#>>'{context,memory_pack_sealed}' FROM nijika_inbox WHERE id=$1", qid)
            pack = cb.open_inject_pack(sealer, sealed) or {}
            picks = [i["ref"] for i in pack.get("items", []) if i["domain"] == "concern"]
            if legacy:
                # A high-scoring unrelated pair filled both slots before the fix.
                prev = {"version": 2, "lane": "observational", "items": [
                    cb.PackItem(ref=f"concern:{key}", domain="concern", excerpt=f"{title}：{key}的旧进度").inject_dict()
                    for key, title in (("b", "《青川》补番 第一季"), ("c", "北海 第一季"))
                ]}
                await c.execute(
                    "UPDATE nijika_inbox SET payload=jsonb_set(payload,'{context,memory_pack_sealed}',to_jsonb($2::text)) WHERE id=$1",
                    qid, cb.seal_inject_pack(sealer, prev),
                )
            if mark:
                await heart.user_mark(c, sealer, a, mark, "当时已补完", clock.now())
            if rename:
                await c.execute("UPDATE concerns SET title=$1 WHERE id=$2", sealer.seal("改名后另一部"), a)
        task = await nijika_bridge.claim_task(pool, sealer, host="test", lane="chat")
        assert task["task_id"] == qid
        await nijika_bridge.complete_task(pool, sealer, None, {"task_id": qid, "status": "done", "reply": "收到"})
        items = task["context"].get("memory_pack", {}).get("items", [])
        return picks, {i["ref"]: i["excerpt"] for i in items if i["domain"] == "concern"}, items

    for text in ("云雀补番 第一季", "云雀第一季", "云雀补番", "云雀找字幕", "昨天的第一季后来呢？"):
        picks, refs, _ = await ask(text)
        _, legacy_refs, _ = await ask(text, legacy=True)
        assert not picks and not refs and not legacy_refs
    picks, refs, _ = await ask("纸箱买好了？")
    assert picks == ["concern:g"] and set(refs) == {"concern:g"}
    picks, refs, _ = await ask("三脚架买好了？")
    assert picks == ["concern:h"] and set(refs) == {"concern:h"}
    picks, refs, _ = await ask("青川补番怎么样了？")
    assert picks == ["concern:b"] and set(refs) == {"concern:b"}
    for text in ("给《霁月》补番", "给霁月补番", "霁月第一季呢？", "《霁月》第二季第一集呢？"):
        picks, refs, _ = await ask(text)
        assert picks == ["concern:a"] and set(refs) == {"concern:a"}
    for text in ("《霁月续篇》第一季", "霁月续篇第一季"):
        picks, refs, _ = await ask(text)
        assert picks == ["concern:e"] and set(refs) == {"concern:e"}
    picks, refs, _ = await ask("《云雀》补番 第一季")
    assert not picks and not refs
    picks, refs, items = await ask("《霁月》第一季补番，录音归档我想保留什么版本？")
    assert set(picks) == set(refs) == {"concern:a", "concern:f"}
    assert any(i["domain"] == "portrait" and "无损版本" in i["excerpt"] for i in items)
    picks, refs, _ = await ask("《云雀》第一季补番，顺便问下录音归档。")
    assert picks == ["concern:f"] and set(refs) == {"concern:f"}
    for text in ("《霁月》第一季", "霁月第一季"):
        _, refs, _ = await ask(text, legacy=True)
        assert not refs
    _, refs, items = await ask("《霁月》第一季我想听什么原声？", mark="correct")
    assert "当时已补完" in refs["concern:a"] and "旧进度" not in refs["concern:a"]
    assert any(i["domain"] == "portrait" and "日语原声" in i["excerpt"] for i in items)
    _, refs, _ = await ask("给霁月补番", rename=True)
    assert not refs
    async with pool.acquire() as c:
        await c.execute("UPDATE concerns SET title=$1 WHERE id=$2", sealer.seal("霁月"), a)
        await seed("d", "霁月", 2)
        await c.execute("UPDATE concerns SET updated_at=updated_at-interval '1 day'")
    _, refs, _ = await ask("给霁月补番")
    assert set(refs) == {"concern:a", "concern:d"} and all("同名待辨" in s for s in refs.values())
    _, refs, _ = await ask("给霁月补番", mark="mute")
    assert set(refs) == {"concern:d"}
    _, refs, _ = await ask("昨天的第一季后来呢？")
    assert not refs


def test_work_name_and_separate_task_do_not_promote_modifiers():
    labels = {"a": "月痕", "b": "第三话", "c": "录音归档", "d": "月痕续篇 第三话"}
    assert cb._named_concern_matches("《月痕》第三话，录音归档呢？", labels) == {"a": False, "c": False}
    assert cb._named_concern_matches("《银雪》第三话", labels) == {}
    assert cb._named_concern_matches("《月痕》与《第三话》", labels) == {"a": False, "b": False}

    labels = {"a": "Up", "b": "月痕"}
    assert cb._named_concern_matches("做个 backup", labels) is None
    assert cb._named_concern_matches("月痕的backup放哪儿？", labels) == {"b": False}
    assert cb._named_concern_matches("我想看Up第三集", labels) == {"a": False}


@pytest.mark.parametrize(("title", "other", "query", "unknown"), [
    ("南口信号 第5話字幕", "港町 第5話字幕", "南口信号の第5話を探して", "東京ランプの第5話を探して"),
    ("『南口信号』第5話字幕待ち", "『港町』の第5話を探して", "南口信号の第5話を探して", "東京ランプの第5話を探して"),
    ('"Pine Door" season five subtitles', '"Lake Fox" season five subtitles',
     "Find Pine Door season five subtitles", "Find River Ash season five subtitles"),
])
def test_bound_concern_titles_need_identity_not_actions(title, other, query, unknown):
    labels = {"cinema:1": title, "cinema:2": other}
    assert cb._named_concern_matches(query, labels) == {"cinema:1": False}
    assert cb._named_concern_matches(unknown, labels) == {}


def test_bound_concern_does_not_assign_a_work_from_leading_action():
    labels = {"cinema:1": "找字幕 北海", "cinema:2": "River Ash"}
    assert cb._named_concern_matches("云雀找字幕", labels) == {}
    assert cb._named_concern_matches("River Valley", labels) == {}


def test_bound_concern_year_disambiguates_only_when_present():
    labels = {"cinema:1": "北海 1996", "cinema:2": "北海 2024"}
    assert cb._named_concern_matches("北海有字幕吗", labels) == {"cinema:1": True, "cinema:2": True}
    assert cb._named_concern_matches("北海 2024 有字幕吗", labels) == {"cinema:2": False}
    assert cb._named_concern_matches("云雀 1996 有字幕吗", labels) == {}


@pytest.mark.asyncio(loop_scope="session")
@pytest.mark.parametrize("old_title", ["《钟河》第五季字幕", "钟河 第五季字幕", "钟河第五季字幕"])
async def test_main_pulse_does_not_override_current_concern_evidence(pool, clean, settings, sealer, old_title, monkeypatch):
    from hakoniwa import chat_main, clock, heart
    from test_butler import FakeLLM, make_brain

    brain, _ = await make_brain(pool, settings, FakeLLM(), today=clock.today())
    async with pool.acquire() as c:
        tid = await chat_main.ensure_main_thread(c, sealer)
        cid = await heart.add(c, sealer, "user", "user:a", old_title)
        await c.execute("UPDATE concerns SET view=$1 WHERE id=$2", sealer.seal("旧译本进度"), cid)

    async def ask(text, *, legacy=False):
        ctx = {"chat_thread_id": tid, "main_thread": True, "_caller_scopes": ["sealed"]}
        _, _, qid = await brain._begin_full("ask", "owner", text, None, "fast", ctx)
        async with pool.acquire() as c:
            sealed = await c.fetchval("SELECT payload#>>'{context,memory_pack_sealed}' FROM nijika_inbox WHERE id=$1", qid)
            queued = cb.open_inject_pack(sealer, sealed) or {}
            refs = [i["ref"] for i in queued.get("items", []) if i["domain"] == "concern"]
            if legacy:
                prev = {"version": 2, "lane": "observational", "items": [
                    cb.PackItem(ref="concern:user:a", domain="concern", excerpt=old_title + "：旧译本进度").inject_dict()
                ]}
                await c.execute(
                    "UPDATE nijika_inbox SET payload=jsonb_set(payload,'{context,memory_pack_sealed}',to_jsonb($2::text)) WHERE id=$1",
                    qid, cb.seal_inject_pack(sealer, prev),
                )
        task = await nijika_bridge.claim_task(pool, sealer, host="test", lane="chat")
        assert task["task_id"] == qid
        await nijika_bridge.complete_task(pool, sealer, None, {"task_id": qid, "status": "done", "reply": "收到"})
        pulse = task["context"]["pulse_header"]
        assert "心事：活跃" in pulse and "[实时脉搏]" in pulse and "台面：" in pulse and "待拍板" in pulse
        pack = task["context"].get("memory_pack", {})
        for item in pack.get("items", []):
            if item.get("reason") == "owner_correction":
                assert item["evidence_refs"] == [item["ref"]] == ["concern:user:a"]
                assert item["trust"] == "owner_quote"
        return refs, pulse, cb.format_memory_pack_block({"items": pack.get("items", [])})

    refs, pulse, facts = await ask("冬塔第五季字幕找到了吗？")
    _, _, legacy = await ask("冬塔第五季字幕找到了吗？", legacy=True)
    async with pool.acquire() as c:
        await heart.user_mark(c, sealer, cid, "correct", "上次已经补完", clock.now())
        await c.execute("UPDATE concerns SET updated_at=updated_at-interval '1 day'")
    _, same_pulse, correct = await ask("钟河第五季字幕呢？")
    _, switched, unrelated = await ask("收音棚灯架买到了吗？", legacy=True)
    assert not refs and not facts and not legacy
    assert old_title not in pulse + same_pulse + switched + correct
    assert "本人纠正时说" in correct and "上次已经补完" in correct and "旧译本进度" not in correct
    assert not unrelated

    _, _, implicit = await ask("第五季字幕怎么样了？")
    assert not implicit
    async with pool.acquire() as c:
        await heart.add(c, sealer, "user", "user:b", "高塔第五季字幕")
        desk = await heart.add(c, sealer, "user", "user:c", "胶片终稿核对")
        await c.execute("UPDATE concerns SET view=$1 WHERE id=$2", sealer.seal("还在等实验报告"), desk)
    _, _, ambiguous = await ask("第五季字幕怎么样了？", legacy=True)
    assert not ambiguous
    monkeypatch.setenv("HAKONIWA_COGNITION_RETRIEVAL_V2", "1")
    picks, overview, facts = await ask("今晚手头实验还有什么要紧的事我先理理？")
    assert picks == ["concern:user:c"] and "还在等实验报告" in facts
    assert "心事：活跃 3 条" in overview and "高塔" not in overview


@pytest.mark.parametrize(("label", "requested"), [
    ("收音棚第{}批灯架", "收音棚第二批灯架还需要装吗"),
    ("木枕第{}季字幕", "木枕第二季字幕找到了吗"),
    ("木枕 第{}季字幕", "木枕第二季呢"),
    ("木枕第{}季字幕", "《木枕》第二季呢"),
    ("《木枕》第{}季字幕", "木枕第二季呢"),
    ("《木枕》第{}季字幕", "《木枕》第二季呢"),
])
def test_ordinal_cannot_override_an_explicit_batch(label, requested):
    labels = {"a": label.format("一"), "b": label.format("二")}
    assert cb._named_concern_matches(requested, labels) == {"b": False}


def test_ordinal_cannot_lend_an_unmentioned_branch_its_predecessor():
    assert cb._named_concern_matches("新宿第三营业所快递呢", {"a": "新宿第二营业所快递"}) == {}


@pytest.mark.parametrize(("stored", "asked"), [("二", "2"), ("2", "二"), ("二", "２"), ("二", "٢"), ("十", "10")])
def test_concern_ordinal_compares_whole_numbers_only(stored, asked):
    labels = {"a": "《木枕》第一季字幕", "b": f"《木枕》第{stored}季字幕", "c": "《木枕》第二十季字幕"}
    assert cb._named_concern_matches(f"《木枕》第{asked}季字幕呢？", labels) == {"b": False}
    assert cb._named_concern_matches("木枕第二十季字幕呢？", labels) == {"c": False}
    assert cb._named_concern_matches("木枕第21季字幕呢？", labels) == {}


@pytest.mark.asyncio(loop_scope="session")
async def test_specific_episode_does_not_inherit_another_episode_correction(pool, clean, settings, sealer):
    from hakoniwa import chat_main, clock, heart
    from test_butler import FakeLLM, make_brain

    brain, _ = await make_brain(pool, settings, FakeLLM(), today=clock.today())
    async with pool.acquire() as c:
        tid = await chat_main.ensure_main_thread(c, sealer)
        old = await heart.add(c, sealer, "user", "user:old", "《灯台》第二季第八集缺字幕")
        await heart.user_mark(c, sealer, old, "correct", "这个已经办完了", clock.now())

    async def ask(text, *, legacy=False):
        ctx = {"chat_thread_id": tid, "main_thread": True, "_caller_scopes": ["sealed"]}
        _, _, qid = await brain._begin_full("ask", "owner", text, None, "fast", ctx)
        async with pool.acquire() as c:
            sealed = await c.fetchval("SELECT payload#>>'{context,memory_pack_sealed}' FROM nijika_inbox WHERE id=$1", qid)
            pack = cb.open_inject_pack(sealer, sealed) or {}
            picks = [i["ref"] for i in pack.get("items", []) if i["domain"] == "concern"]
            if legacy:
                prev = {"version": 2, "lane": "observational", "items": [
                    cb.PackItem(ref="concern:user:old", domain="concern", excerpt="《灯台》第二季第八集缺字幕").inject_dict()
                ]}
                await c.execute(
                    "UPDATE nijika_inbox SET payload=jsonb_set(payload,'{context,memory_pack_sealed}',to_jsonb($2::text)) WHERE id=$1",
                    qid, cb.seal_inject_pack(sealer, prev),
                )
        task = await nijika_bridge.claim_task(pool, sealer, host="test", lane="chat")
        assert task["task_id"] == qid
        await nijika_bridge.complete_task(pool, sealer, None, {"task_id": qid, "status": "done", "reply": "收到"})
        items = task["context"].get("memory_pack", {}).get("items", [])
        return picks, {i["ref"]: i["excerpt"] for i in items if i["domain"] == "concern"}

    query = "《灯台》第二季第三集字幕有了吗？"
    only = await ask(query)
    legacy = await ask(query, legacy=True)
    async with pool.acquire() as c:
        await heart.add(c, sealer, "user", "user:new", "《灯台》第二季第三集字幕")
    both = await ask(query)
    assert only == legacy == ([], {})
    assert both[0] == ["concern:user:new"] and set(both[1]) == {"concern:user:new"}
    picks, refs = await ask("灯台第2季第8话字幕呢？")
    assert picks == ["concern:user:old"] and refs == {"concern:user:old": "本人纠正时说：「这个已经办完了」"}


def test_serial_conflicts_are_per_work_and_per_unit():
    titles = {"a": "《灯台》第二季第八集", "b": "《灯台》第二季第三集", "c": "《灯台》第三季第八集"}
    assert cb._named_concern_matches("《灯台》第二季第三集", titles) == {"b": False}
    assert cb._named_concern_matches("《灯台》第八集", titles) == {"a": True, "c": True}
    assert cb._named_concern_matches("《灯台》第二季", titles) == {"a": True, "b": True}
    assert cb._named_concern_matches("《灯台》第二季第8话和第3集", titles) == {"a": True, "b": True}
    assert cb._named_concern_matches("《灯台》第二季第3集和《云端》第二季第8集", titles) == {"b": False}
    for query in ("《灯台》第二季第3集和《灯台》第三季第8集", "《灯台》第二季第3集和第三季第8集", "灯台 S02E03 与 S03E08"):
        assert cb._named_concern_matches(query, titles) == {"b": True, "c": True}
        assert cb._named_concern_matches(query, {"a": titles["a"]}) == {}
    assert cb._named_concern_matches("《灯台》第2季第8集", {"x": "《灯台》第二季第3集、第三季第8集"}) == {}
    assert cb._named_concern_matches("《灯台》第二十季第20集", {"x": "《灯台》第20季第二十话"}) == {"x": False}
    assert cb._named_concern_matches("《灯台》第二十季第20集", {"x": "《灯台》第二季第二集"}) == {}


@pytest.mark.parametrize("title", ["灯台 S02E08", "《灯台》S02E08", "灯台第二季第8集", "《灯台》第二季第8集"])
def test_numbered_concern_can_compare_season_episode_formats(title):
    assert cb._named_concern_matches("《灯台》第二季第3集", {"a": title}) == {}
    assert cb._named_concern_matches("灯台 S02E03", {"a": title}) == {}
    assert cb._named_concern_matches("灯台 S02E08", {"a": title}) == {"a": False}
    assert cb._named_concern_matches("《灯台》第二季第八集", {"a": title}) == {"a": False}
