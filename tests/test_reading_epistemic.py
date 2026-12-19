"""本人共读：实际保存、领取、格式化请求；不调用模型。"""

from unittest.mock import AsyncMock

import pytest

from hakoniwa import apns, chat_main, context_builder, nijika_bridge, plain_chat, reading_partner, server
from test_context_builder import _daemon
from test_oauth import _owner_session
from test_plain_chat import Gateway, bubble, chat_clean, done_message, read, running, until_db
from test_reading_cognition import clean_books, sealer


@pytest.mark.asyncio(loop_scope="session")
@pytest.mark.parametrize("case", [
    *reading_partner.EPISTEMIC_ROLES, "mixed", "comment", "untagged", "conflict", "obsolete", "unrelated",
])
async def test_cross_book_roles_reach_reading_prompt(pool, chat_clean, clean_books, settings, monkeypatch, case):
    monkeypatch.setattr(plain_chat, "NIJIKA_POLL", 0.01)
    monkeypatch.setattr(nijika_bridge, "_push_told", AsyncMock())
    for name in ("enqueue_decide_sync", "notify_decision_card", "notify_nijika_complete"):
        monkeypatch.setattr(apns, name, AsyncMock())

    async def book(name):
        return await pool.fetchval(
            "INSERT INTO book_downloads(title,authors,extension,file_name,file_path,file_size,actor) "
            "VALUES($1,'合成作者','epub','fake.epub','/tmp/nonexistent-synthetic.epub',0,'owner') RETURNING id", name,
        )

    gw = Gateway()
    async with running(settings, monkeypatch, gw, owner=False) as ac:
        ac.cookies.set("hk_session", await _owner_session(pool, settings))
        ac.headers["Origin"] = server.state.settings.origin
        monkeypatch.setattr(server.state.brain, "_kick_chat_title", lambda *args: None)
        seal = server.state.sealer
        async with pool.acquire() as c:
            await nijika_bridge.ensure_state_row(c)
            await c.execute("UPDATE nijika_bridge_state SET host='lab',last_seen_at=now() WHERE id=1")
            await context_builder.set_mode(c, "inject")
            tid = await chat_main.ensure_main_thread(c, seal)

        async def save(title, role, quote, comment=""):
            res = await ac.post("/api/books/cognition/feedback", json={
                "kind": "save_thought", "book_id": await book(title), "quote": quote,
                "comment": comment, "epistemic_role": role,
            })
            assert res.status_code == 200 and res.json()["epistemic_role"] == role
            return res.json()["excerpt_id"]

        role = case if case in reading_partner.EPISTEMIC_ROLES else "ai_explanation"
        quote = "海潮意象还像是告别"
        comment = "可暂时理解为等候" if case == "comment" else ""
        if case == "mixed":
            await save("冬日雏菊", "user_view", "海潮意象指向重逢")
        saved = await save("青色灯塔", role, quote, comment)
        legacy = {"untagged": "", "conflict": "epistemic:ai_explanation,epistemic:user_view",
                  "obsolete": "epistemic:retired"}
        if case in legacy:
            await pool.execute("UPDATE excerpts SET tags=$2 WHERE id=$1", saved, legacy[case])

        focus = str(await book("雨夜树梢"))
        query = "书签位置" if case == "unrelated" else "海潮意象 再比较这段。"
        stream = bubble(ac, query, thread_id=tid, scope={"area": "books", "object": focus},
                        focus={"collection": "books", "id": focus, "title": "雨夜树梢"})
        await until_db(pool, "SELECT EXISTS(SELECT 1 FROM nijika_inbox WHERE task_kind='user_chat' AND bridge_status='pending')")
        task = (await nijika_bridge.poll_and_claim(pool, seal, host="lab", wait_sec=0, lane="chat"))["task"]
        ctx = task["context"]
        prompt = _daemon().format_turn_prompt(kind="user_chat", job="ask", prompt=task["prompt"], context=ctx)
        await nijika_bridge.complete_task(pool, seal, server.state.brain, {
            "task_id": task["task_id"], "run_id": task["run_id"], "status": "done", "reply": "合成结束标记",
        })
        assert done_message(await read(stream))["status"] == "done"
        assert not gw.calls and not gw.title_calls

    line = next((s for s in prompt.splitlines() if "跨书思考关联" in s), "")
    if case == "unrelated":
        assert not line and quote not in prompt
        return
    cross = next(i for i in ctx["memory_pack"]["items"] if i["reason"] == "cognitive_and_crossbook")
    assert cross["trust"] == ("user_confirmed" if case == "user_view" else "source_extracted")
    label = "归属未明" if case in legacy else reading_partner.EPISTEMIC_ROLES[role]
    assert f"[标注：{label}]《青色灯塔》「{comment or quote}」" in line
    assert line.count(label) == 1
    if case == "mixed":
        assert "[标注：本人观点]《冬日雏菊》「海潮意象指向重逢」" in line


@pytest.mark.asyncio(loop_scope="session")
async def test_cross_book_uses_bound_reading_source_before_limit_and_unseal(pool, clean_books, sealer):
    """只用合成标记记录解封次数，编辑标签不改变书籍来源。"""
    from hakoniwa import domains

    opened = []

    class Marker:
        def open(self, value):
            opened.append(value)
            return "合成标记"

    async with pool.acquire() as conn:
        here, other = [
            await conn.fetchval("INSERT INTO book_downloads(title) VALUES('合成书名') RETURNING id")
            for _ in range(2)
        ]
        saved = await reading_partner.save_reading_thought(
            conn, sealer, book_id=other, quote="合成术语", comment="合成标记",
        )
        await domains.update(
            conn, domains.get_collection("excerpts"), saved["excerpt_id"], {"tags": "旧标签"}, sealer, actor="owner",
        )
        token = await conn.fetchval("SELECT comment FROM excerpts WHERE id=$1", saved["excerpt_id"])
        # 所有排在前面的行都用相同词、标签和出处；这些字段不能替代可信来源或占用名额。
        invalid = [
            ("web", ""), ("web", f"books:{other}"), ("books", f"books:{here}"),
            ("books", ""), ("books", f"books:0{other}"), ("books", "books:0"),
            ("books", f"books:{other + 100}"), ("books", "books:" + "9" * 40),
        ]
        await conn.executemany(
            """INSERT INTO excerpts(on_date, text, source_ref, comment, tags, origin, created_by, source)
               SELECT on_date, text, source_ref, '占位', 'epistemic:user_view', $2, 'owner', $3
               FROM excerpts WHERE id=$1""",
            [(saved["excerpt_id"], origin, source) for source, origin in invalid * 3],
        )
        links = await reading_partner._find_cross_book_links(
            conn, Marker(), book_id=here, concept_keys=["合成术语"], query_terms=[],
        )
        assert opened == [token]
        assert [(link["note"], link["epistemic_role"]) for link in links] == [("合成标记", "unknown")]


@pytest.mark.asyncio(loop_scope="session")
@pytest.mark.parametrize("query", ["《合成问题笔记》", "合成术语"])
async def test_highlight_keeps_question_and_reference_without_asserting_user_stance(pool, clean_books, query):
    async with pool.acquire() as conn:
        here, other = [
            await conn.fetchval("INSERT INTO book_downloads(title) VALUES($1) RETURNING id", title)
            for title in ("对照课本", "合成问题笔记")
        ]
        note = "门没有关，" + "甲" * 130 + "他愿意留下吗？"
        hid = await conn.fetchval(
            "INSERT INTO book_highlights(book_id,cfi,quote,note) VALUES($1,'synthetic','合成术语',$2) RETURNING id",
            other, note,
        )
        [link] = await reading_partner._find_cross_book_links(
            conn, None, book_id=here, concept_keys=[], query_terms=[query], query_text=query,
        )
        assert link["epistemic_role"] == "unknown" and link["quote"] == "合成术语"
        assert len(link["note"]) <= 140 and "…" in link["note"] and link["note"].endswith("他愿意留下吗？")
        items = await reading_partner.build_scoped_reading_pack_items(
            conn, None, chat_scope={"area": "books", "object": str(here)}, focus_context={}, user_text=query,
        )
        cross = next(item for item in items if item["reason"] == "cognitive_and_crossbook")
        assert cross["evidence_refs"] == [f"book_highlight:{hid}"]
        assert cross["trust"] == "source_extracted" and not cross.get("uncertain")
        assert "[划线笔记，未表明立场]《合成问题笔记》" in cross["excerpt"]
        assert len(cross["excerpt"]) <= 380 and cross["excerpt"].endswith("他愿意留下吗？」")


@pytest.mark.asyncio(loop_scope="session")
@pytest.mark.parametrize("extra", [0, 1, 140])
async def test_saved_reading_excerpt_endings_survive_prompt_budget(pool, clean_books, sealer, extra):
    """同一主题两条阅读摘录：带标注的评注与仅原文的疑问分别限长，不能拼成肯定。"""
    query = "纸鸢图案"
    async with pool.acquire() as conn:
        await context_builder.set_mode(conn, "inject")
        here, other = [
            await conn.fetchval("INSERT INTO book_downloads(title) VALUES($1) RETURNING id", title)
            for title in ("长亭", "风筝集")
        ]
        chapter = "傍晚" * (10 if extra > 1 else 1)
        prefix = "[AI 解释] "
        comment = "门前的纸鸢说明来客已至，".ljust(140 + extra - len(prefix) - 6, "甲") + "其实并不是。"
        quote = query.ljust(120 + extra - 6, "乙") + "是在迎客吗？"
        for text, note, role in [(quote, "", "author_view"), (query, comment, "ai_explanation")]:
            await reading_partner.save_reading_thought(
                conn, sealer, book_id=other, chapter_title=chapter, quote=text, comment=note, epistemic_role=role,
            )
        first, second = await reading_partner._find_cross_book_links(
            conn, sealer, book_id=here, query_text=query, query_terms=[query], concept_keys=[],
        )
        task = {"kind": "user_chat", "user_source": "owner", "prompt": query, "user_text_length": len(query)}
        ctx = {"chat_scope": {"area": "books", "object": str(here)}, "memory_pack_meta": {"mode": "inject"}}
        await context_builder.restore_chat_memory(conn, task, ctx, sealer, allow_private=True, trusted_input=True)
        prompt = _daemon().format_turn_prompt(kind="user_chat", job="ask", prompt=query, context=ctx)
        cross = next(i for i in ctx["memory_pack"]["items"] if i["reason"] == "cognitive_and_crossbook")
        excerpt = cross["excerpt"]
        assert excerpt in prompt and len(excerpt) <= 380 and cross["trust"] == "source_extracted"
        assert excerpt.count("AI 解释") == 1 and excerpt.count("作者观点") == 1
        assert "其实并不是。」" in excerpt and excerpt.endswith("是在迎客吗？」")
        if extra > 1:
            assert len(excerpt) == 380
        for shown, original, limit in [(first["note"], prefix + comment, 140), (second["quote"], quote, 120)]:
            assert len(shown) == limit and len(original) == limit + extra
            assert shown == (original[:limit - 33] + "…" + original[-32:] if extra else original)
