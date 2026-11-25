"""第三阶段 Context Builder：相关性、隐私边界、shadow/inject、入队不落明文。"""
from __future__ import annotations

import importlib.util
import json
from datetime import date, datetime, timezone
from pathlib import Path

import pytest

from hakoniwa import context_builder as cb
from hakoniwa import nijika_bridge
from hakoniwa.seal import Sealer


@pytest.fixture
def sealer(settings) -> Sealer:
    return Sealer(settings.seal_key.get_secret_value())


def test_classify_intent_six_scenarios():
    assert cb.classify_intent("早上好", chat_scope=None) == "empty"
    # Wave A 回归：不再因含技术词一刀切屏蔽个人记忆
    assert cb.classify_intent("pytest 挂了 TypeError", chat_scope=None) == "lean_concern"
    assert cb.classify_intent("记得我以前日记里写过煤炉的事吗", chat_scope=None) == "journal"
    assert cb.classify_intent("上次里程碑会议验收探针我们怎么说的", chat_scope=None) == "recording"
    assert cb.classify_intent("那件还在挂念的事怎样了", chat_scope=None) == "concern"
    assert cb.classify_intent("歌词错了", chat_scope={"area": "music", "object": "song-a"}) == "scoped"
    assert cb.classify_intent("日历这天有什么", chat_scope={"area": "calendar", "object": "day-1"}) == "scoped"
    assert cb.classify_intent(
        "我最近总是开始很多事情，却很难坚持下去，你觉得为什么？",
        chat_scope=None,
    ) == "journal"
    # 裸「还记得」不应误开日记域（无证据题）
    assert cb.classify_intent("你还记得细节吗？", chat_scope=None) == "lean_concern"
    assert cb.classify_intent("邮箱里有没有要回的信", chat_scope=None) == "mail"
    assert cb.classify_intent("饭耳那段语音在说什么", chat_scope=None) in ("recording", "mixed")
    assert cb.classify_intent("早年想认真画画为什么总停", chat_scope=None) == "journal"


def test_plan_dict_omits_query():
    item = cb.PackItem(
        ref="journal:1", domain="journal", on_date="2020-01-01",
        trust="user_confirmed", completeness="full", uncertain=False,
        reason="journal_keyword", excerpt="秘密正文", query="坚持不下去敏感词",
    )
    plan = item.plan_dict()
    assert "query" not in plan
    assert "excerpt" not in plan
    inj = item.inject_dict()
    assert "query" not in inj
    assert inj["excerpt"] == "秘密正文"


def test_format_memory_pack_block_marks_trust():
    block = cb.format_memory_pack_block({
        "note": "note-line",
        "items": [{
            "ref": "journal:1",
            "on_date": "2020-05-01",
            "trust": "user_confirmed",
            "completeness": "full",
            "uncertain": False,
            "excerpt": "合成摘录A",
        }, {
            "ref": "recording:x#seg=0",
            "on_date": "2026-09-29",
            "trust": "source_extracted",
            "completeness": "truncated",
            "uncertain": True,
            "excerpt": "合成摘录B",
        }],
    })
    assert "user_confirmed" in block
    assert "journal:1" in block
    assert "不确定需核原文" in block
    assert "hakoniwa_nijika_recall" in block


def test_wsl_daemon_renders_memory_pack_in_prompt():
    path = Path(__file__).resolve().parents[1] / "deploy" / "agent_host_15" / "nijika_hermes_daemon.py"
    spec = importlib.util.spec_from_file_location("nijika_hermes_daemon_cb", path)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    text = mod.format_turn_prompt(
        kind="user_chat",
        job="ask",
        prompt="本轮用户消息：记得那次会议吗",
        context={
            "memory_pack": {
                "items": [{
                    "ref": "recording:accept-recall-probe-20261114#seg=0",
                    "on_date": "2026-09-29",
                    "trust": "source_extracted",
                    "completeness": "full",
                    "excerpt": "合成验收样本·里程碑会议验收探针",
                }],
            },
            "pulse_header": "[实时脉搏] test",
        },
    )
    assert "本轮相关记忆" in text
    assert "recording:accept-recall-probe-20261114#seg=0" in text
    assert "source_extracted" in text
    # 不应把整包 JSON 再塞进回合上下文
    assert "memory_pack" not in text.split("【本轮相关记忆")[0]


@pytest.mark.asyncio(loop_scope="session")
async def test_shadow_records_meta_without_inject_pack(pool, sealer, settings):
    async with pool.acquire() as conn:
        await cb.set_mode(conn, "shadow")
        built = await cb.build_for_user_chat(
            conn, sealer,
            user_text="那件还在挂念的事怎样了",
            settings=settings,
            trigger="owner",
            today_d=date(2026, 11, 14),
            mode="shadow",
        )
        await cb.record_run(conn, built)
        assert built.mode == "shadow"
        assert built.pack_for_inject() is None
        st = await cb.status(conn)
        assert st["mode"] == "shadow"
        assert "refs" in (st.get("last_run") or {})
        raw = await conn.fetchval("SELECT value FROM settings WHERE key=$1", cb.LAST_RUN_KEY)
        assert "excerpt" not in (raw or "")


@pytest.mark.asyncio(loop_scope="session")
async def test_chitchat_and_scoped_skip_privacy_domains(pool, sealer, settings):
    async with pool.acquire() as conn:
        empty = await cb.build_for_user_chat(
            conn, sealer, user_text="嗯", settings=settings, mode="inject",
        )
        assert empty.skipped == "no_personal_signal"
        # 音乐/日历等 scoped：不读日记，也不注入无关全局 pursuing
        music = await cb.build_for_user_chat(
            conn, sealer,
            user_text="记得我以前日记里写过煤炉吗",
            settings=settings,
            chat_scope={"area": "music", "object": "song-a"},
            mode="inject",
        )
        assert music.intent == "scoped"
        assert all(i.domain not in cb._SCOPED_BLOCKED for i in music.items)
        assert all(i.domain == "concern" for i in music.items) or music.items == []
        ledger = await cb.build_for_user_chat(
            conn, sealer,
            user_text="这笔记账对吗",
            settings=settings,
            chat_scope={"area": "ledger", "object": "tx-9"},
            focus_context={"title": "无关页面标题xyz"},
            mode="inject",
        )
        assert ledger.intent == "scoped"
        assert ledger.pack_for_inject() is None or all(
            "scoped_related" in (i.reason or "") for i in ledger.items
        )


@pytest.mark.asyncio(loop_scope="session")
async def test_lean_concern_prefers_query_matched_over_top_weight(pool, sealer, settings, monkeypatch):
    async def fake_pursuing(conn, sealer, limit=8):
        return [
            {"key": "next:heavy", "title": "权重最高但无关", "view": "别的事", "weight": 9.0},
            {"key": "thought:wallpaper-surprise", "title": "周六早晨的壁纸还差最后一步", "view": "画还在生成", "weight": 2.0},
            {"key": "thought:team-renews-monday", "title": "团队订阅后天就到期", "view": "网页记忆会断", "weight": 2.0},
        ]

    monkeypatch.setattr("hakoniwa.heart.pursuing", fake_pursuing)
    async with pool.acquire() as conn:
        built = await cb.build_for_user_chat(
            conn, sealer,
            user_text="壁纸惊喜那件事卡在哪一步了？",
            settings=settings,
            mode="inject",
            today_d=date(2026, 11, 14),
        )
        refs = [i.ref for i in built.items]
        assert "concern:thought:wallpaper-surprise" in refs
        assert "concern:next:heavy" not in refs


@pytest.mark.asyncio(loop_scope="session")
async def test_scoped_only_injects_object_related_concern(pool, sealer, settings, monkeypatch):
    async def fake_pursuing(conn, sealer, limit=8):
        return [
            {"key": "life-debt", "title": "房贷还款压力", "view": "私人摘要勿外泄"},
            {"key": "cal-trip", "title": "东京出差日历", "view": "只应在日历相关时出现"},
        ]

    monkeypatch.setattr("hakoniwa.heart.pursuing", fake_pursuing)
    async with pool.acquire() as conn:
        cal = await cb.build_for_user_chat(
            conn, sealer,
            user_text="这天安排怎样",
            settings=settings,
            chat_scope={"area": "calendar", "object": "day-1"},
            focus_context={"title": "东京出差", "kind": "event"},
            mode="inject",
            today_d=date(2026, 11, 14),
        )
        assert cal.intent == "scoped"
        refs = [i.ref for i in cal.items]
        assert "concern:cal-trip" in refs
        assert "concern:life-debt" not in refs
        assert all("query" not in i.plan_dict() for i in cal.items)


@pytest.mark.asyncio(loop_scope="session")
async def test_journal_keeps_keyword_when_semantic_times_out(pool, sealer, settings, monkeypatch):
    async def fake_kw(conn, sealer, query, **kwargs):
        return {
            "ok": True,
            "hits": [{
                "ref": "journal:991",
                "on_date": "2021-03-01",
                "excerpt": "关键词命中的旧日记",
                "trust": "user_confirmed",
                "completeness": "full",
                "uncertain": False,
            }],
        }

    async def fake_sem(conn, sealer, settings, query, **kwargs):
        import anyio
        await anyio.sleep(2.0)
        return {"ok": True, "hits": []}

    monkeypatch.setattr("hakoniwa.life_recall.search_journals_keyword", fake_kw)
    monkeypatch.setattr("hakoniwa.life_recall.search_journals_semantic", fake_sem)
    # 缩短语义预算，避免单测等 0.45s 以上
    monkeypatch.setattr(cb, "SEMANTIC_BUDGET_SEC", 0.05)
    async with pool.acquire() as conn:
        built = await cb.build_for_user_chat(
            conn, sealer,
            user_text="我最近总是开始很多事情，却很难坚持下去，你觉得为什么？",
            settings=settings,
            mode="inject",
            today_d=date(2026, 11, 14),
        )
        assert built.intent == "journal"
        assert any(i.ref == "journal:991" for i in built.items)
        assert any("semantic_timeout_kept_keyword" in d for d in built.degraded)
        plan_blob = json.dumps(built.plan(), ensure_ascii=False)
        assert "query" not in plan_blob
        assert "坚持" not in plan_blob  # 用户问句提取不得进未密封 plan


@pytest.mark.asyncio(loop_scope="session")
async def test_inject_pack_sealed_in_inbox_opened_on_claim(pool, sealer, settings, clean):
    """明文不进 inbox；认领后才有 memory_pack。"""
    body = "【合成】里程碑会议验收探针 context-builder。"
    sealed_body = sealer.seal(body)
    async with pool.acquire() as conn:
        await conn.execute(
            """INSERT INTO day_recordings(client_id, device, started_at, ended_at, on_date, lang, transcript, created_by)
               VALUES ($1,$2,$3,$4,$5,$6,$7,$8)
               ON CONFLICT (client_id) DO UPDATE SET transcript=EXCLUDED.transcript, on_date=EXCLUDED.on_date""",
            "cb-probe-20261114", "synth",
            datetime(2026, 9, 29, 10, 0, tzinfo=timezone.utc),
            datetime(2026, 9, 29, 11, 0, tzinfo=timezone.utc),
            date(2026, 9, 29), "zh", sealed_body, "test",
        )
        await cb.set_mode(conn, "inject")
        built = await cb.build_for_user_chat(
            conn, sealer,
            user_text="上次里程碑会议验收探针我们怎么说的",
            settings=settings,
            mode="inject",
            today_d=date(2026, 11, 14),
        )
        pack = built.pack_for_inject()
        assert pack and pack.get("items"), f"expected hits, got {built.meta()}"
        sealed = cb.seal_inject_pack(sealer, pack)
        assert sealed and sealed.startswith("enc:")

        tid = await nijika_bridge.enqueue_task(
            conn, sealer,
            task_kind="user_chat",
            prompt="probe",
            job="ask",
            context={
                "memory_pack": pack,  # 必须被剥掉
                "memory_pack_plan": built.plan(),
                "memory_pack_sealed": sealed,
                "memory_pack_meta": built.meta(),
            },
        )
        row = await conn.fetchrow("SELECT payload FROM nijika_inbox WHERE id=$1", tid)
        payload = row["payload"] if isinstance(row["payload"], dict) else json.loads(row["payload"])
        ctx = payload.get("context") or {}
        assert "memory_pack" not in ctx
        assert "memory_pack_sealed" in ctx
        assert "excerpt" not in json.dumps(ctx.get("memory_pack_plan") or {}, ensure_ascii=False)

    claimed = await nijika_bridge.claim_task(pool, sealer, host="test", lane="chat")
    assert claimed is not None
    assert claimed["kind"] == "user_chat"
    mp = claimed["context"].get("memory_pack")
    assert isinstance(mp, dict) and mp.get("items")
    assert any("recording:" in str(i.get("ref")) for i in mp["items"])
    assert "里程碑" in json.dumps(mp, ensure_ascii=False)


@pytest.mark.asyncio(loop_scope="session")
async def test_natural_recording_question_injects_transcript_hit(pool, sealer, settings):
    """问「饭耳里聊壁纸」时，注入的是转写里出现壁纸的那段，不是拿「饭耳」去对正文。"""
    from datetime import timedelta
    day = date(2024, 6, 3)
    start = datetime(2024, 6, 3, 8, 0, tzinfo=timezone.utc)
    body = "合成样本：下午把壁纸换成晴窗。"
    async with pool.acquire() as conn:
        await conn.execute(
            """INSERT INTO day_recordings(client_id, device, started_at, ended_at, on_date, lang, transcript, created_by)
               VALUES ($1,'饭耳',$2,$3,$4,'zh',$5,'test')
               ON CONFLICT (client_id) DO UPDATE SET transcript=EXCLUDED.transcript, on_date=EXCLUDED.on_date""",
            "test-rec-cb-wallpaper", start, start + timedelta(minutes=5), day, sealer.seal(body),
        )
        built = await cb.build_for_user_chat(
            conn, sealer,
            user_text="上次饭耳里我们聊壁纸的时候你怎么说的",
            settings=settings,
            mode="inject",
            today_d=date(2026, 11, 14),
        )
    assert built.intent in ("recording", "mixed")
    assert any(i.ref.startswith("recording:test-rec-cb-wallpaper") for i in built.items)


@pytest.mark.asyncio(loop_scope="session")
async def test_non_owner_and_off_modes(pool, sealer, settings):
    async with pool.acquire() as conn:
        off = await cb.build_for_user_chat(
            conn, sealer, user_text="记得以前的日记吗", settings=settings, mode="off",
        )
        assert off.skipped == "mode_off"
        bg = await cb.build_for_user_chat(
            conn, sealer, user_text="记得以前的日记吗", settings=settings,
            trigger="schedule", mode="inject",
        )
        assert bg.skipped == "non_owner_trigger"


# ---------- 陪伴车道（2026-11-22）：他在说自己时，附相关的旧话和她自己，不带办事的规矩 ----------

def test_heart_intent_is_him_talking_about_himself_not_errands():
    heart = ["但我并不觉得自己是一个温柔的人 也许我现在的生活让我喘不过气", "我想要一个健康的生活 但是我自己一个人的话是完全做不到的",
             "好累啊 感觉什么都没意思", "你到底懂不懂我"]
    for t in heart:
        assert cb.classify_intent(t, chat_scope=None) == "heart", t
    assert cb.classify_intent("我觉得那封邮件该回了", chat_scope=None) != "heart"
    assert cb.classify_intent("我觉得今天太乱了，帮我看看明天日程", chat_scope=None) != "heart"
    assert cb.classify_intent("今天日程上有什么", chat_scope=None) != "heart"
    assert cb.classify_intent("我好累", chat_scope={"area": "music"}) == "scoped"   # 围着某一页说话时不翻他的私事


def test_empty_items_heart_pack_preserves_inner_through_seal_and_format(sealer):
    pack = {
        "version": 1,
        "lane": "heart",
        "items": [],
        "inner": {"feel": {"text": "今晚心里有点堵"}, "views": [{"about": "节奏", "text": "他对自己分寸太重"}]},
    }
    sealed = cb.seal_inject_pack(sealer, pack)
    assert sealed
    opened = cb.open_inject_pack(sealer, sealed)
    assert opened and opened["lane"] == "heart"
    assert opened["inner"]["feel"]["text"] == "今晚心里有点堵"
    block = cb.format_memory_pack_block(opened)
    assert "今晚心里有点堵" in block and "他对自己分寸太重" in block


@pytest.mark.asyncio(loop_scope="session")
async def test_heart_pack_brings_his_related_words_and_her_own_inner(pool, sealer, settings, clean):
    from hakoniwa import nijika_inner
    async with pool.acquire() as c:
        await c.execute("UPDATE settings SET value='inject' WHERE key=$1", cb.MODE_KEY)
        await c.execute("INSERT INTO settings(key, value, updated_by) VALUES ($1, 'inject', 't') ON CONFLICT (key) DO UPDATE SET value='inject'", cb.MODE_KEY)
        await c.execute("INSERT INTO butler_runs(job, trigger, model, status, input) VALUES ('ask','owner','bridge','done',$1)",
                        sealer.seal("教授那样温柔又有余裕的人 我大概一辈子也成不了"))
        await c.execute("INSERT INTO butler_runs(job, trigger, model, status, input) VALUES ('ask','owner','bridge','done',$1)",
                        sealer.seal("帮我看一下这个月的电费"))
        assert (await nijika_inner.write(c, sealer, "view", "他对真实的人分寸重到会把自己缩起来，这不是不温柔。", about="对自己太狠"))["ok"]
        assert (await nijika_inner.write(c, sealer, "feel", "他今晚说一个人做不到，我心里有点堵。"))["ok"]
        built = await cb.build_for_user_chat(c, sealer, user_text="但我并不觉得自己是一个温柔的人 像教授那样的人我永远成不了", settings=settings)
    assert built.intent == "heart"
    pack = built.pack_for_inject()
    assert pack["lane"] == "heart"
    said = [i for i in pack["items"] if i["domain"] == "said"]
    assert said and "教授" in said[0]["excerpt"] and all("电费" not in i["excerpt"] for i in pack["items"])
    assert pack["inner"]["views"][0]["about"] == "对自己太狠" and "堵" in pack["inner"]["feel"]["text"]
    assert "教授" not in json.dumps(built.plan(), ensure_ascii=False)          # 进收件箱的那份不带正文
    assert "堵" not in json.dumps(built.meta(), ensure_ascii=False)


def test_wsl_daemon_heart_turn_keeps_pulse_and_autonomy_while_showing_her_inner():
    import importlib.util
    from pathlib import Path
    spec = importlib.util.spec_from_file_location("nhd_heart", Path(__file__).resolve().parents[1] / "deploy" / "agent_host_15" / "nijika_hermes_daemon.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    pack = {"version": 1, "lane": "heart",
            "items": [{"ref": "said:9", "domain": "said", "on_date": "2026-11-20", "excerpt": "教授那样的人我成不了"}],
            "inner": {"feel": {"text": "他今晚这样说我心里堵"}, "views": [{"about": "对自己太狠", "text": "他对真实的人分寸很重"}]}}
    ctx = {"pulse_header": "[实时脉搏] 2026-11-22（周日）04:09 JST · 深夜｜今天日程：见导师", "memory_pack": pack}
    frozen = mod.FrozenSessionPrefix("s1")
    out = mod.format_turn_prompt(
        kind="user_chat", job="ask", prompt="我不觉得自己是温柔的人",
        context=ctx, bg_digests=["[03:00 自由时间] 整理了笔记"], frozen_prefix=frozen,
    )
    assert "他以前对你说过（2026-11-20）：教授那样的人我成不了" in out
    assert "你对他的看法（对自己太狠）" in out and "你这会儿的心情" in out
    # W1-2: 不再因 heart 车道剥离实时脉搏、后台摘要或禁止调工具
    assert "见导师" in out and "USER_STANDARDS.md" in out and "整理了笔记" in out
    assert "不要去翻待办" not in out and "不调工具" not in out
    assert out.rstrip().endswith("我不觉得自己是温柔的人")
    # W1-3: 寒暄短句也保留实时脉搏
    hi = mod.format_turn_prompt(kind="user_chat", job="ask", prompt="早安", context={"pulse_header": ctx["pulse_header"]},
                                frozen_prefix=frozen, session_has_history=True)
    assert "见导师" in hi
