"""验证手表多语转写接口与贴身感知生活态切换（人物小抄 / 久坐疲劳 / 深夜防熬夜 / 嘈杂环境静默门控）。"""

from __future__ import annotations

import json
from datetime import date, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch
from zoneinfo import ZoneInfo

import pytest
from starlette.requests import Request

from hakoniwa import life_transitions, plain_chat


class _DummySealer:
    def hmac_hex(self, data: str, *, context: bytes) -> str:
        return "synthetic-segment"

    def seal(self, s: str) -> str:
        return f"enc:{s}"

    def open(self, s: str) -> str:
        return s[4:] if s.startswith("enc:") else s


class _FakeConn:
    def __init__(self, *, watch_sensor: dict | None = None, cal_events: list | None = None):
        self.watch_sensor = watch_sensor
        self.cal_events = cal_events or []

    async def fetchval(self, sql: str, *args):
        if "life.watch_sensor_latest" in sql:
            return f"enc:{json.dumps(self.watch_sensor, ensure_ascii=False)}" if self.watch_sensor else None
        return None

    async def fetchrow(self, sql: str, *args):
        if "iphone_snapshots" in sql:
            return {"active_sealed": f"enc:{json.dumps(self.cal_events, ensure_ascii=False)}"}
        return None


@pytest.mark.asyncio
async def test_detect_transitions_emits_meeting_brief_fatigue_and_respects_noise_gate():
    tz = ZoneInfo("Asia/Tokyo")
    now = datetime(2026, 11, 26, 14, 48, tzinfo=tz)
    sealer = _DummySealer()

    fake_state = {
        "now": {"sleep": {"state": "old"}, "phone_signals": {}},
        "episodes": [],
    }
    cal_events = [
        {"id": "ev-1", "title": "及川研组会", "start_at": "2026-11-26T15:00:00+09:00", "location": "63号馆", "all_day": False}
    ]
    quiet_sensor = {
        "heart_rate": 92,
        "hrv_ms": 30,
        "activity_state": "静坐",
        "ambient_db": -48,
        "captured_at": (now - timedelta(minutes=2)).isoformat(),
        "stationary_since": (now - timedelta(minutes=105)).isoformat(),
    }

    with patch.object(life_transitions.life_state, "read_state", AsyncMock(return_value=fake_state)):
        trs = await life_transitions.detect_transitions(
            _FakeConn(watch_sensor=quiet_sensor, cal_events=cal_events),
            sealer,
            date(2026, 11, 26),
            now_dt=now,
        )
    kinds = {t["kind"] for t in trs}
    assert "pre_meeting_brief" in kinds
    assert "fatigue_nudge" in kinds

    # 嘈杂环境（ambient_db >= -26）时自动压住久坐疲劳非紧急提醒，但仍保留见人前 12 分钟人物小抄
    noisy_sensor = {**quiet_sensor, "ambient_db": -22}
    with patch.object(life_transitions.life_state, "read_state", AsyncMock(return_value=fake_state)):
        trs_noisy = await life_transitions.detect_transitions(
            _FakeConn(watch_sensor=noisy_sensor, cal_events=cal_events),
            sealer,
            date(2026, 11, 26),
            now_dt=now,
        )
    kinds_noisy = {t["kind"] for t in trs_noisy}
    assert "pre_meeting_brief" in kinds_noisy
    assert "fatigue_nudge" not in kinds_noisy


@pytest.mark.asyncio
async def test_detect_transitions_emits_late_night_dump():
    tz = ZoneInfo("Asia/Tokyo")
    now = datetime(2026, 11, 26, 1, 15, tzinfo=tz)
    sealer = _DummySealer()
    fake_state = {"now": {"sleep": {"state": "missing"}, "phone_signals": {}}, "episodes": []}
    awake_sensor = {
        "heart_rate": 72,
        "activity_state": "静坐",
        "ambient_db": -52,
        "captured_at": (now - timedelta(minutes=3)).isoformat(),
    }
    with patch.object(life_transitions.life_state, "read_state", AsyncMock(return_value=fake_state)):
        trs = await life_transitions.detect_transitions(
            _FakeConn(watch_sensor=awake_sensor),
            sealer,
            date(2026, 11, 26),
            now_dt=now,
        )
    assert any(t["kind"] == "late_night_dump" for t in trs)


@pytest.mark.asyncio
async def test_api_transcribe_returns_chinese_text_from_moss_asr():
    class _FakeResp:
        status_code = 200
        text = ""

        def json(self):
            return {"status": "completed", "segments": [{"text": "松屋吃了890日元"}, {"text": "帮我记账"}]}

    class _FakeClient:
        def __init__(self, *a, **kw):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

        async def post(self, url, **kw):
            assert url.endswith("/v1/audio/transcriptions")
            return _FakeResp()

    scope = {"type": "http", "method": "POST", "path": "/api/chat/transcribe", "query_string": b"name=utt.m4a", "headers": []}

    async def _receive():
        return {"type": "http.request", "body": b"\x00\x01fake-m4a", "more_body": False}

    req = Request(scope, receive=_receive)
    fake_settings = SimpleNamespace(
        asr_url="http://asr.local:8080",
        asr_key=SimpleNamespace(get_secret_value=lambda: "secret-key"),
    )
    fake_state = SimpleNamespace(settings=fake_settings)
    with patch.object(plain_chat.http_core, "state", fake_state), patch.object(plain_chat.httpx, "AsyncClient", _FakeClient):
        resp = await plain_chat.api_transcribe(req, SimpleNamespace(actor="owner"))
    assert resp.status_code == 200
    body = json.loads(resp.body.decode("utf-8"))
    assert body["ok"] is True
    assert body["text"] == "松屋吃了890日元帮我记账"


@pytest.mark.asyncio
async def test_api_watch_talk_transcribes_starts_main_turn_and_returns_reply():
    import asyncio

    class _FakePoolCtx:
        def __init__(self, conn):
            self.conn = conn

        async def __aenter__(self):
            return self.conn

        async def __aexit__(self, *a):
            return False

    class _FakePool:
        def __init__(self, conn):
            self.conn = conn

        def acquire(self):
            return _FakePoolCtx(self.conn)

    class _FakeDBConn:
        async def fetchrow(self, sql: str, *args):
            if "ORDER BY id DESC" in sql:
                return {"id": 99, "role": "assistant", "status": "done"}
            if "WHERE id=$1" in sql:
                return {
                    "id": 101,
                    "status": "done",
                    "parts": 'enc:[{"type":"text","text":"记好了：松屋 890 日元已入账。"}]',
                    "error": "",
                }
            return None

    fake_job = SimpleNamespace(message_id=101, text="记好了：松屋 890 日元已入账。", settled=asyncio.Event())
    fake_job.settled.set()

    scope = {
        "type": "http",
        "method": "POST",
        "path": "/api/chat/watch-talk",
        "query_string": b"source=raise_to_speak&sensor=HR72&name=utt.m4a",
        "headers": [(b"content-type", b"audio/mp4")],
    }

    async def _receive():
        return {"type": "http.request", "body": b"\x00\x01fake-m4a", "more_body": False}

    req = Request(scope, receive=_receive)
    fake_state = SimpleNamespace(pool=_FakePool(_FakeDBConn()), sealer=_DummySealer())
    captured_prompt = {}

    async def _fake_start_turn(who, tid, parent_id, text, file_ids, model, extra, audit_as="chat_send"):
        captured_prompt["tid"] = tid
        captured_prompt["parent_id"] = parent_id
        captured_prompt["text"] = text
        return fake_job

    with (
        patch.object(plain_chat, "_stopping", False),
        patch.object(plain_chat.http_core, "state", fake_state),
        patch.object(plain_chat, "_transcribe_audio_bytes", AsyncMock(return_value=("松屋吃了890日元", None))),
        patch.object(plain_chat.chat_main, "ensure_main_thread", AsyncMock(return_value=7)),
        patch.object(plain_chat, "start_turn", _fake_start_turn),
    ):
        resp = await plain_chat.api_watch_talk(req, SimpleNamespace(actor="owner"))

    assert resp.status_code == 200
    body = json.loads(resp.body.decode("utf-8"))
    assert body["ok"] is True
    assert body["spoken"] == "松屋吃了890日元"
    assert body["reply"] == "记好了：松屋 890 日元已入账。"
    assert body["reply_id"] == "msg-101"
    assert captured_prompt["tid"] == 7
    assert captured_prompt["parent_id"] == 99
    assert "松屋吃了890日元" in captured_prompt["text"]


@pytest.mark.asyncio
async def test_iphone_watch_sensor_rule_writes_updated_by():
    from hakoniwa import events

    executed: list[tuple[str, tuple]] = []

    class _SensorConn:
        async def fetchval(self, sql: str, *args):
            return None

        async def execute(self, sql: str, *args):
            executed.append((sql, args))

    env = SimpleNamespace(
        settings=SimpleNamespace(timezone="Asia/Tokyo"),
        sealer=_DummySealer(),
    )
    ev = {
        "occurred_at": "2026-11-27T00:30:00+09:00",
        "payload": {"heart_rate": 74, "activity_state": "静坐", "ambient_db": -50},
    }
    with patch.object(events.life_state, "mark_dirty", AsyncMock()):
        out = await events._iphone_watch_sensor(env, _SensorConn(), ev)
    assert out.status == "routed"
    assert executed and "updated_by" in executed[0][0] and "'watch_sensor'" in executed[0][0]


@pytest.mark.asyncio
async def test_api_watch_talk_ignores_single_char_raise_noise_without_calling_llm():
    scope = {
        "type": "http",
        "method": "POST",
        "path": "/api/chat/watch-talk",
        "query_string": b"source=raise_to_speak&name=utt.m4a",
        "headers": [(b"content-type", b"audio/mp4")],
    }

    async def _receive():
        return {"type": "http.request", "body": b"\x00\x01fake-m4a", "more_body": False}

    req = Request(scope, receive=_receive)
    start_mock = AsyncMock()
    with (
        patch.object(plain_chat, "_stopping", False),
        patch.object(plain_chat, "_transcribe_audio_bytes", AsyncMock(return_value=("嗯。", None))),
        patch.object(plain_chat, "start_turn", start_mock),
    ):
        resp = await plain_chat.api_watch_talk(req, SimpleNamespace(actor="owner"))

    assert resp.status_code == 200
    body = json.loads(resp.body.decode("utf-8"))
    assert body["ok"] is False
    assert "防误触" in body["error"]
    start_mock.assert_not_called()


def test_watch_direct_sensor_rule_registered():
    from hakoniwa import events

    assert ("iphone", "watch_sensor") in events.RULES
    assert ("watch", "watch_sensor") in events.RULES
    assert events.RULES[("watch", "watch_sensor")] is events.RULES[("iphone", "watch_sensor")]


def test_home_voice_scope_isolation_and_prompt():
    from hakoniwa.auth import Principal, SCOPES, allows

    assert "home_voice" in SCOPES
    assert allows(frozenset({"home_voice"}), "home_voice") is True
    assert allows(frozenset({"write", "sealed", "nijika"}), "home_voice") is False
    assert allows(frozenset({"home_voice"}), "sealed_data") is False
    assert allows(frozenset({"home_voice"}), "write") is False
    assert allows(Principal("owner", "owner", frozenset(SCOPES)), "home_voice") is True

    prompt = plain_chat._format_watch_talk_prompt("把客厅灯打开", "home_mic", "")
    assert "家里语音唤醒" in prompt
    assert "1-2 句" not in prompt
    assert "先查全箱庭记忆" in prompt
    assert "（不打扰）" in prompt
    assert "把客厅灯打开" in prompt


@pytest.mark.asyncio
async def test_api_watch_talk_elevates_home_voice_key_for_main_thread_continuation():
    import asyncio
    from hakoniwa.auth import Principal

    scope = {
        "type": "http",
        "method": "POST",
        "path": "/api/chat/watch-talk",
        "query_string": b"source=home_mic",
        "headers": [(b"content-type", b"application/json")],
    }
    body_bytes = json.dumps({"text": "把灯打开"}).encode("utf-8")

    async def _receive():
        return {"type": "http.request", "body": body_bytes, "more_body": False}

    req = Request(scope, receive=_receive)
    settled = asyncio.Event()
    settled.set()
    fake_job = SimpleNamespace(message_id=99, text="好啦，灯打开了", settled=settled)

    captured_who = {}

    async def _fake_start_turn(who, *args, **kwargs):
        captured_who["who"] = who
        return fake_job

    class _Conn:
        async def fetchrow(self, sql, *args):
            if "chat_messages" in sql and "thread_id=$1" in sql:
                return {"id": 88, "role": "assistant", "status": "done"}
            return {"status": "done", "parts": None, "error": None}

    class _Pool:
        def acquire(self):
            class _CM:
                async def __aenter__(self_inner):
                    return _Conn()
                async def __aexit__(self_inner, *exc):
                    return False
            return _CM()

    fake_state = SimpleNamespace(pool=_Pool(), sealer=_DummySealer())
    hv_who = Principal("key", "home-voice-desk", frozenset({"home_voice"}), via="key")
    with (
        patch.object(plain_chat, "_stopping", False),
        patch.object(plain_chat.http_core, "state", fake_state),
        patch.object(plain_chat.chat_main, "ensure_main_thread", AsyncMock(return_value=1)),
        patch.object(plain_chat, "start_turn", side_effect=_fake_start_turn),
    ):
        resp = await plain_chat.api_watch_talk(req, hv_who)

    assert resp.status_code == 200
    assert captured_who["who"].kind == "owner"
    assert captured_who["who"].actor == "owner:home_voice:home-voice-desk"


@pytest.mark.asyncio
async def test_api_watch_talk_home_mic_supports_silent_and_stream():
    import asyncio
    from hakoniwa.auth import Principal

    hv_who = Principal("key", "home-voice-desk", frozenset({"home_voice"}), via="key")

    class _Conn:
        async def fetchrow(self, sql, *args):
            if "chat_messages" in sql and "thread_id=$1" in sql:
                return {"id": 88, "role": "assistant", "status": "done"}
            return {"status": "done", "parts": None, "error": None}

    class _Pool:
        def acquire(self):
            class _CM:
                async def __aenter__(self_inner):
                    return _Conn()
                async def __aexit__(self_inner, *exc):
                    return False
            return _CM()

    fake_state = SimpleNamespace(pool=_Pool(), sealer=_DummySealer())

    # 1. Silent sentinel -> silent=True, reply=""
    settled = asyncio.Event()
    settled.set()
    silent_job = SimpleNamespace(message_id=100, text="（不打扰）", settled=settled)

    async def _recv_silent():
        return {"type": "http.request", "body": json.dumps({"text": "哎算了"}).encode(), "more_body": False}

    req_silent = Request(
        {"type": "http", "method": "POST", "path": "/api/chat/watch-talk", "query_string": b"source=home_mic", "headers": [(b"content-type", b"application/json")]},
        receive=_recv_silent,
    )
    with (
        patch.object(plain_chat, "_stopping", False),
        patch.object(plain_chat.http_core, "state", fake_state),
        patch.object(plain_chat.chat_main, "ensure_main_thread", AsyncMock(return_value=1)),
        patch.object(plain_chat, "start_turn", AsyncMock(return_value=silent_job)),
    ):
        resp_s = await plain_chat.api_watch_talk(req_silent, hv_who)
    data_s = json.loads(resp_s.body)
    assert data_s["silent"] is True
    assert data_s["status"] == "silent"
    assert data_s["reply"] == ""

    # 2. stream=1 -> SSE StreamingResponse
    stream_job = SimpleNamespace(
        message_id=101,
        events=[(1, 'id: 1\nevent: done\ndata: {"message":{"parts":[{"type":"text","text":"在呢"}]}}\n\n')],
        closed=True,
        subscribers=set(),
        terminal=None,
    )

    async def _recv_stream():
        return {"type": "http.request", "body": json.dumps({"text": "小夏在吗"}).encode(), "more_body": False}

    req_stream = Request(
        {"type": "http", "method": "POST", "path": "/api/chat/watch-talk", "query_string": b"source=home_mic&stream=1", "headers": [(b"content-type", b"application/json")]},
        receive=_recv_stream,
    )
    with (
        patch.object(plain_chat, "_stopping", False),
        patch.object(plain_chat.http_core, "state", fake_state),
        patch.object(plain_chat.chat_main, "ensure_main_thread", AsyncMock(return_value=1)),
        patch.object(plain_chat, "start_turn", AsyncMock(return_value=stream_job)),
    ):
        resp_sse = await plain_chat.api_watch_talk(req_stream, hv_who)
    assert resp_sse.media_type == "text/event-stream"
