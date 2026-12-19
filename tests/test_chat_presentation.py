"""让小夏编排普通主聊回复。正文先落库，展示生成不能阻止下一句或取得工具权限。"""
import asyncio
import json

import httpx
import pytest

from hakoniwa import chat_interact, chat_presentation as cp, plain_chat
from test_plain_chat import Gateway, chat_clean, done_message, parse, running, turn, until, use_fake_brain

CHOICE = '{"kind":"choice","prompt":"偏爱哪种纸？","options":["方格","横线"]}'
INLINE = '{"kind":"inline","title":"节拍"}\n<input type="range" id="t" data-chat-state><output></output>'


class LayoutGateway(Gateway):
    def __init__(self, reply):
        super().__init__()
        self.reply = reply
        self.release = asyncio.Event()

    async def handler(self, request):
        if request.url.path.endswith("/chat/completions"):
            data = json.loads(request.content)
            if data["messages"][0]["content"] == cp.SYSTEM:
                self.calls.append(data)
                await self.release.wait()
                if isinstance(self.reply, Exception):
                    raise self.reply
                return httpx.Response(200, json={"choices": [
                    {"message": {"role": "assistant", "content": self.reply}, "finish_reason": "stop"}
                ]})
        return super().handler(request)


def test_private_visual_main_only_and_no_repeated_controls():
    ctx = dict(client_surface="ios", main_thread=True, reply_form="page", _caller_scopes=["sealed", "write", "private_ai"])
    assert cp.eligible("owner", ctx)
    assert not cp.eligible("another", ctx)
    for patch in (dict(main_thread=False), dict(reply_form="bubble"), dict(client_surface="watch"),
                  dict(_caller_scopes=["write"]), dict(chat_scope={"area": "book"}), dict(no_observe=True),
                  dict(sensitive=True), dict(focus_context={"id": 2}), dict(chat_file_ids=[1]), dict(secret_refs=["a"])):
        assert not cp.eligible("owner", ctx | patch)
    text = {"type": "text", "text": "已有答案"}
    assert cp.accepts([{"type": "tool"}, text])
    for kind in ("widget", "suggestions", "page", "place_map", "item", "steer", "text"):
        assert not cp.accepts([text, {"type": kind}])
    assert not cp.accepts([dict(text, text="[图](hakoniwa://creation/old)")])


def test_only_local_display_or_ordinary_answers():
    header = INLINE.splitlines()[0]
    for reply in ('', '[]', '{"kind":"text"}', CHOICE + 'more', '{"kind":"inline"}',
                  header + '<button onclick="', header + '<p>重复</p>', header + '<input type=password>',
                  header + '<input><iframe src="//bad.example"></iframe>'):
        assert cp.parse(reply) is None
    spec = json.loads(CHOICE)
    card = cp.parse(json.dumps(dict(spec, multi=True, id="forged", t3_target="x", relayed_consent_id=42)))
    assert card["mode"] == "multi" and card["id"] != "forged"
    assert not card.get("t3_target") and not card.get("relayed_consent_id")
    assert not cp.parse(json.dumps(dict(spec, options=[{"label": "公开", "value": "隐藏"}, "二"])))


async def open_main(ac):
    ac.headers["user-agent"] = "Mozilla/5.0"
    return (await ac.get("/api/chat/current?main=1")).json()["main_thread"]["id"]


@pytest.mark.asyncio(loop_scope="session")
@pytest.mark.parametrize("layout", [CHOICE, INLINE, '{"kind":"text"}', TimeoutError()])
async def test_enrich_the_delivered_answer_on_the_same_id(settings, monkeypatch, chat_clean, layout):
    gw = LayoutGateway(layout)
    async with running(settings, monkeypatch, gw, model_chat="chosen", enabled=True) as ac:
        tid = await open_main(ac)
        question, answer = "想挑个本子。", "平时更偏爱方格还是横线？"
        fake = use_fake_brain(monkeypatch)
        ev = await turn(ac, fake, tid, question, answer)
        original = done_message(ev)
        mid = original["id"]
        assert ev[-1][2]["presentation_pending"] is True
        await until(lambda: gw.calls)
        request = gw.calls[0]
        assert request["model"] == "chosen" and not request.get("tools")
        assert len(request["messages"]) == 2
        assert json.loads(request["messages"][1]["content"]) == {"question": question, "answer": answer}
        url = f"/api/chat/threads/{tid}?limit=10"
        early = (await ac.get(url)).json()
        assert early["presentation_pending"] and early["messages"][-1]["parts"] == original["parts"]
        gw.release.set()
        await until(lambda: mid not in plain_chat._presentations)
        saved = (await ac.get(url)).json()
        msg = saved["messages"][-1]
        assert not saved.get("presentation_pending") and len(saved["messages"]) == 2
        assert msg["id"] == mid and msg["status"] == "done"
        parts = msg["parts"]
        replay = parse((await ac.get(f"/api/chat/messages/{mid}/events")).text)
        assert done_message(replay)["parts"] == parts
        if layout == INLINE:
            slug = parts[-1]["slug"]
            assert parts[-1]["type"] == "page" and parts[0]["text"].startswith(answer + "\n\n")
            assert parts[0]["text"].count(f"hakoniwa://creation/{slug}") == 1
            obj = (await ac.get(f"/api/sanctuary/creations/{slug}")).json()
            assert obj["code_html"] == INLINE.splitlines()[1]
        elif layout == CHOICE:
            assert parts[:-1] == original["parts"] and parts[-1]["type"] == "widget"
            option = parts[-1]["options"][1]
            _, said, _ = chat_interact.resolve_widget_submission(parts[-1], {"value": option["value"]})
            assert "横线" in said
        else:
            assert parts == original["parts"]


@pytest.mark.asyncio(loop_scope="session")
async def test_new_turn_before_layout_discards_result_and_creates_no_artifact(pool, settings, monkeypatch, chat_clean):
    gw = LayoutGateway(INLINE)
    async with running(settings, monkeypatch, gw, model_chat="chosen", enabled=True) as ac:
        fake = use_fake_brain(monkeypatch)
        tid = await open_main(ac)
        first = done_message(await turn(ac, fake, tid, "第一句"))
        await until(lambda: gw.calls)
        async with pool.acquire() as conn:
            count = await conn.fetchval("SELECT count(*) FROM sanctuary_creations")
        second = await turn(ac, fake, tid, "下一句", parent=first["id"], reply_form="bubble")
        assert not second[-1][2].get("presentation_pending")
        gw.release.set()
        await until(lambda: first["id"] not in plain_chat._presentations)
        assert len(gw.calls) == 1
        messages = (await ac.get(f"/api/chat/threads/{tid}")).json()["messages"]
        assert messages[1]["parts"] == first["parts"] and len(messages) == 4
        async with pool.acquire() as conn:
            assert await conn.fetchval("SELECT count(*) FROM sanctuary_creations") == count
