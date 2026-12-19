"""实时语音通话桥接路由（/api/voice-call/*）与 voice_call 对话口吻回归测试。"""

from __future__ import annotations

import io
import json
import wave

import httpx
import pytest
from starlette.applications import Starlette
from starlette.testclient import TestClient

from hakoniwa import butler_http, chat_bridge_runtime, plain_chat, voice_call


class _Who:
    def __init__(self, *, is_viewer: bool = False):
        self.kind = "viewer" if is_viewer else "owner"
        self.via = "viewer" if is_viewer else "session"
        self.is_viewer = is_viewer
        self.actor = "viewer" if is_viewer else "owner"


def _make_app(*, viewer: bool = False):
    who = _Who(is_viewer=viewer)

    def api_wrap(_level, owner_only=False):
        def deco(fn):
            async def endpoint(request):
                return await fn(request, who)
            return endpoint
        return deco

    async def body_fn(request):
        raw = await request.body()
        return json.loads(raw.decode("utf-8")) if raw else {}

    def json_fn(code, data):
        from starlette.responses import JSONResponse
        return JSONResponse(data, status_code=code)

    return Starlette(routes=voice_call.build_routes(api_wrap=api_wrap, body_fn=body_fn, json_fn=json_fn))


def test_reply_form_voice_call_registered():
    assert "voice_call" in plain_chat.REPLY_FORMS
    assert "voice_call" in butler_http.REPLY_FORMS
    hint = chat_bridge_runtime.REPLY_FORM_HINTS.get("voice_call", "")
    assert "日语" in hint and "通话" in hint


def test_pcm16_to_wav_valid_and_guards():
    wav_data = voice_call.pcm16_to_wav(b"\x00\x00\x01\x00" * 100, sample_rate=16000)
    with wave.open(io.BytesIO(wav_data), "rb") as w:
        assert w.getnchannels() == 1
        assert w.getsampwidth() == 2
        assert w.getframerate() == 16000
        assert w.getnframes() == 200

    with pytest.raises(ValueError):
        voice_call.pcm16_to_wav(b"\x00\x01\x02")
    with pytest.raises(ValueError):
        voice_call.pcm16_to_wav(b"\x00\x00", sample_rate=4000)


def test_viewer_blocked_on_all_voice_call_routes():
    client = TestClient(_make_app(viewer=True))
    assert client.get("/api/voice-call/status").status_code == 403
    assert client.get("/api/voice-call/voices").status_code == 403
    assert client.post("/api/voice-call/voices/tsukiko-call-ja/prepare").status_code == 403
    assert client.post("/api/voice-call/asr", content=b"\x00\x00", headers={"content-type": "audio/pcm"}).status_code == 403
    assert client.post("/api/voice-call/tts", json={"text": "もしもし", "voice_id": "tsukiko-call-ja"}).status_code == 403
    assert client.post("/api/voice-call/session/start", json={}).status_code == 403
    assert client.post("/api/voice-call/turn", json={"text": "你好"}).status_code == 403
    assert client.post("/api/voice-call/session/end", json={"call_id": "call12345678"}).status_code == 403


def test_voices_status_prepare_asr_and_tts_stream(monkeypatch):
    calls: list[tuple[str, str]] = []
    tts_attempts = {"n": 0}

    class _FakeResp:
        def __init__(self, status_code: int, payload=None, chunks=None, headers=None):
            self.status_code = status_code
            self._payload = payload
            self._chunks = chunks or []
            self.headers = headers or {}

        @property
        def is_success(self):
            return 200 <= self.status_code < 300

        def json(self):
            return self._payload

        def raise_for_status(self):
            if self.status_code >= 400:
                raise httpx.HTTPStatusError("err", request=None, response=self)

        async def aread(self):
            return b"busy"

        async def aiter_bytes(self, chunk_size=4096):
            for c in self._chunks:
                yield c

    class _StreamCM:
        def __init__(self, resp):
            self._resp = resp

        async def __aenter__(self):
            return self._resp

        async def __aexit__(self, *args):
            return False

    class _FakeAsyncClient:
        def __init__(self, *args, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        async def aclose(self):
            return None

        async def get(self, url, **kwargs):
            calls.append(("GET", url))
            if url.endswith(":7995/health"):
                return _FakeResp(200, {"ok": True, "loaded": True})
            if url.endswith(":29962/health"):
                return _FakeResp(200, {"status": "ok", "ready": True, "voice_library": {"count": 30, "ready_count": 2}})
            if url.endswith("/v1/voices"):
                return _FakeResp(200, {"data": [
                    {"id": "sc-amana-ja", "name": "大崎甘奈 · 电话", "reference_language": "ja", "ready": False},
                    {"id": "tsukiko-call-ja", "name": "筒隠月子 · 电话", "reference_language": "ja", "ready": True},
                    {"id": "../bad", "name": "bad", "reference_language": "ja", "ready": True},
                ]})
            if url.endswith("/v1/voices/sc-amana-ja"):
                return _FakeResp(200, {"id": "sc-amana-ja", "default_reference_id": "neutral", "ready": False})
            return _FakeResp(404, {})

        async def post(self, url, **kwargs):
            calls.append(("POST", url))
            if url.endswith("/prepare"):
                return _FakeResp(200, {"prepare_state": "ready"})
            if url.endswith("/v1/audio/transcriptions"):
                return _FakeResp(200, {"text": "今天帮我看看日程"})
            return _FakeResp(404, {})

        def stream(self, method, url, **kwargs):
            calls.append((f"STREAM:{method}", url))
            tts_attempts["n"] += 1
            if tts_attempts["n"] == 1:
                return _StreamCM(_FakeResp(429))
            return _StreamCM(_FakeResp(
                200,
                chunks=[b"\x01\x02" * 64, b"\x03\x04" * 64],
                headers={"x-tts-sample-rate": "48000", "x-tts-sample-format": "s16le"},
            ))

    monkeypatch.setattr(voice_call.httpx, "AsyncClient", _FakeAsyncClient)
    client = TestClient(_make_app())

    r_st = client.get("/api/voice-call/status")
    assert r_st.status_code == 200
    assert r_st.json()["asr_ready"] is True
    assert r_st.json()["tts_ready"] is True
    assert r_st.json()["voices_count"] == 30

    r_vs = client.get("/api/voice-call/voices")
    assert r_vs.status_code == 200
    ids = [v["id"] for v in r_vs.json()["voices"]]
    assert ids == ["tsukiko-call-ja", "sc-amana-ja"]  # 过滤非法 id 且 tsukiko 置顶

    assert client.post("/api/voice-call/voices/bad$id/prepare").status_code == 400
    assert client.post("/api/voice-call/voices/..a/prepare").status_code == 400
    r_prep = client.post("/api/voice-call/voices/sc-amana-ja/prepare")
    assert r_prep.status_code == 200 and r_prep.json()["ready"] is True

    r_asr = client.post("/api/voice-call/asr?rate=16000", content=b"\x00\x00" * 1600, headers={"content-type": "audio/pcm"})
    assert r_asr.status_code == 200 and r_asr.json()["text"] == "今天帮我看看日程"
    assert client.post("/api/voice-call/asr", content=b"", headers={"content-type": "audio/pcm"}).status_code == 400
    assert client.post("/api/voice-call/tts", json={"text": "あ" * 321, "voice_id": "tsukiko-call-ja"}).status_code == 400

    r_tts = client.post("/api/voice-call/tts", json={"text": "もしもし、先輩。", "voice_id": "tsukiko-call-ja"})
    assert r_tts.status_code == 200
    assert r_tts.headers["x-tts-sample-rate"] == "48000"
    assert len(r_tts.content) == 256
    assert tts_attempts["n"] == 2  # 429 自动退避重试成功


def test_dedicated_voice_session_turn_stream_and_selective_summary(monkeypatch):
    from datetime import date, datetime, timezone
    from types import SimpleNamespace

    voice_call.clear_active_calls()
    created_journals: list[dict] = []
    llm_calls: list[dict] = []

    class _FakeConn:
        async def fetch(self, sql, *args):
            if "calendar_events" in sql:
                return [{"summary": "下午三点和导师开会", "start_at": datetime(2026, 12, 18, 15, 0, tzinfo=timezone.utc), "all_day": False}]
            if "concerns" in sql:
                return [{"title": "修完箱庭语音通话"}]
            if "journal" in sql:
                return []
            return []

    class _AcquireCM:
        async def __aenter__(self):
            return _FakeConn()

        async def __aexit__(self, *args):
            return False

    class _FakePool:
        def acquire(self):
            return _AcquireCM()

    class _FakeSealer:
        def open(self, s):
            return s

    async def _fake_load_cfg(conn, sealer):
        return voice_call.LLMConfig(
            kind="openai",
            base_url="http://127.0.0.1:9999/v1",
            api_key="test",
            model_deep="deep-m",
            model_fast="fast-voice-m",
            model_chat="chat-m",
            enabled=True,
        )

    class _FakeLLM:
        def __init__(self, cfg, **kwargs):
            self.purpose = kwargs.get("purpose")
            self.reasoning_effort = kwargs.get("reasoning_effort")

        async def aclose(self):
            return None

        async def chat(self, model, system, messages, tools, max_tokens=260, on_text=None, **kwargs):
            llm_calls.append({"purpose": self.purpose, "model": model, "system": system, "messages": list(messages), "effort": self.reasoning_effort})
            if self.purpose == "voice_call.summary":
                if any("明天去东京" in m["content"] for m in messages):
                    return SimpleNamespace(text='{"has_substance": true, "summary": "决定明天去东京见导师并顺便买新耳机。"}', served_model=model)
                return SimpleNamespace(text='{"has_substance": false, "summary": ""}', served_model=model)
            reply_text = "うん、わかったよ。気をつけてね！"
            if on_text is not None:
                await on_text("うん、わかったよ。")
                await on_text(reply_text)
            return SimpleNamespace(text=reply_text, served_model=model)

    async def _fake_domains_create(conn, col, data, sealer, *, actor, source):
        created_journals.append({"col": col.name, "data": dict(data), "actor": actor, "source": source})
        return {"id": 42, **data}

    monkeypatch.setattr(voice_call, "load_llm_config", _fake_load_cfg)
    monkeypatch.setattr(voice_call, "LLM", _FakeLLM)
    monkeypatch.setattr(voice_call.domains, "create", _fake_domains_create)

    who = _Who(is_viewer=False)

    def api_wrap(_level, owner_only=False):
        def deco(fn):
            async def endpoint(request):
                return await fn(request, who)
            return endpoint
        return deco

    async def body_fn(request):
        raw = await request.body()
        return json.loads(raw.decode("utf-8")) if raw else {}

    def json_fn(code, data):
        from starlette.responses import JSONResponse
        return JSONResponse(data, status_code=code)

    fake_state = SimpleNamespace(pool=_FakePool(), sealer=_FakeSealer(), llm_transport=None)
    app = Starlette(
        routes=voice_call.build_routes(
            api_wrap=api_wrap,
            body_fn=body_fn,
            json_fn=json_fn,
            state=fake_state,
            today_fn=lambda: date(2026, 12, 18),
            now_fn=lambda: datetime(2026, 12, 18, 9, 0, tzinfo=timezone.utc),
        )
    )
    client = TestClient(app)

    # 1. Start dedicated session with lightweight today context
    r_start = client.post("/api/voice-call/session/start", json={"voice_id": "tsukiko-call-ja"})
    assert r_start.status_code == 200
    cid = r_start.json()["call_id"]
    assert r_start.json()["has_context"] is True

    # 2. Two streaming turns stay inside the isolated call session and use fast model + reasoning_effort=none
    r_t1 = client.post("/api/voice-call/turn", json={"call_id": cid, "text": "喂，我明天去东京见导师，顺便想买个新耳机。"})
    assert r_t1.status_code == 200
    assert "event: start" in r_t1.text
    assert "event: delta" in r_t1.text
    assert "event: done" in r_t1.text
    assert "うん、わかったよ。気をつけてね！" in r_t1.text
    assert llm_calls[0]["model"] == "fast-voice-m"
    assert llm_calls[0]["effort"] == "none"
    assert "下午三点和导师开会" in llm_calls[0]["system"]

    r_t2 = client.post("/api/voice-call/turn", json={"call_id": cid, "text": "好的，到时候帮我记着带录音笔和充电器。"})
    assert r_t2.status_code == 200
    # Turn 2 sees turn 1 history inside the isolated voice session
    assert len(llm_calls[1]["messages"]) == 3

    # 3. End call -> substantive call saves 1 encrypted journal summary via domains.create
    r_end = client.post("/api/voice-call/session/end", json={"call_id": cid})
    assert r_end.status_code == 200
    assert r_end.json()["saved"] is True
    assert len(created_journals) == 1
    assert created_journals[0]["col"] == "journal"
    assert created_journals[0]["actor"] == "butler"
    assert created_journals[0]["source"] == "voice_call"
    assert "【语音通话小结】" in created_journals[0]["data"]["body"]

    # 4. Trivial 1-turn call skips summary completely (no DB spam)
    r_s2 = client.post("/api/voice-call/session/start", json={})
    cid2 = r_s2.json()["call_id"]
    client.post("/api/voice-call/turn", json={"call_id": cid2, "text": "喂听得到吗"})
    r_end2 = client.post("/api/voice-call/session/end", json={"call_id": cid2})
    assert r_end2.status_code == 200
    assert r_end2.json()["saved"] is False
    assert r_end2.json()["reason"] == "trivial_call"
    assert len(created_journals) == 1
