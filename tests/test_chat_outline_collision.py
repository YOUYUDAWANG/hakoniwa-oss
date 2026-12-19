"""Only the sampled outline on the active branch may disambiguate two short previews."""

import pytest

from test_plain_chat import Gateway, chat_clean, done_message, new_thread, running, turn, use_fake_brain


@pytest.mark.asyncio(loop_scope="session")
async def test_same_prefix_plain_turns_show_distinct_tails_only_on_their_branch(pool, chat_clean, settings, monkeypatch):
    async with running(settings, monkeypatch, Gateway()) as ac:
        fake = use_fake_brain(monkeypatch)
        tid = await new_thread(ac)

        expected_ids = []

        async def send(text, parent=None):
            reply = done_message(await turn(ac, fake, tid, text, parent=parent, answer="收到。"))
            expected_ids.append(reply["parent_id"])
            return reply["id"]

        async def outline(head):
            response = await ac.get(f"/api/chat/side?thread={tid}&head={head}")
            assert response.status_code == 200
            return response.json()["outline"]

        prefix = "刚才那本画册的内页，我想来想去还是更喜欢我试了几次的颜色，这回只留"
        start = await send("春日画册内页先用石榴红。")
        earlier = await send(prefix + "鹅黄色。", start)
        later = await send(prefix + "苍绿色。", earlier)
        aside = await send("刚刚散步看到一只灰色鸽子。", later)
        current = await send("刚才最后选的什么颜色？", aside)
        sibling = await send("给我看看画册。", earlier)
        rows = await outline(current)
        assert len(rows) == 5
        assert [row["message_id"] for row in rows] == expected_ids[:5]
        for row, color in zip(rows[1:3], ("鹅黄色", "苍绿色")):
            text = row["summary"]
            assert text.startswith("刚才那本") and "…" in text and text.endswith(color)
            assert len(text) <= 24
        other = await outline(sibling)
        assert len(other) == 3
        assert other[1]["summary"] == prefix[:24] + "…"


def test_alternates_never_disambiguate_a_hidden_or_untrusted_suffix():
    from hakoniwa.chat_side_tasks import distinct_outline, outline_alternative

    title = "箱庭工作台"
    prefix = title + " · "
    summary = prefix + "风" * (24-len(prefix)) + "…"
    parts = [{"type": "text", "text": "风" * 35 + "秋日鹅黄色。"}]
    first = outline_alternative(parts, [], summary, title)
    assert first.startswith(prefix) and first.endswith("鹅黄色") and len(first) == 24
    assert not outline_alternative(parts, None, summary, title)
    assert not outline_alternative(parts, [{"type": "widget"}], summary, title)
    assert not outline_alternative(parts + [{"type": "file"}], [], summary, title)
    link = [{"type": "text", "text": "风" * 35 + "[说明](https://test.invalid/hidden)"}]
    assert not outline_alternative(link, [], summary, title)
    row = {"message_id": 1, "summary": summary}
    other = dict(row, message_id=2)
    for missing in ("", first):
        assert distinct_outline([(first, row, False), (missing, other, False)]) == [row, other]
