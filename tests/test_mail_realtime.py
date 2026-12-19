"""实时收信守护引擎（IMAP IDLE + Gmail historyId 脉搏 + 跨进程 pg_notify -> SSE）单测。"""

from __future__ import annotations

import threading
import httpx
import pytest

from hakoniwa import mail, mail_realtime, mail_triage, streams
from hakoniwa.seal import Sealer


class _FakeSocket:
    def __init__(self, pending_count: int = 1):
        self._pending = pending_count

    def settimeout(self, _t: float) -> None:
        pass

    def pending(self) -> int:
        return self._pending


class _FakeIMAP:
    def __init__(self, caps: tuple[str, ...], lines: list[bytes]):
        self.capabilities = caps
        self._lines = list(lines)
        self.sent: list[bytes] = []
        self._sock = _FakeSocket(pending_count=1)
        self.logged_out = False

    def select(self, _box: str, readonly: bool = True):
        return ("OK", [b"1"])

    def _new_tag(self) -> bytes:
        return b"A001"

    def socket(self):
        return self._sock

    def send(self, data: bytes) -> None:
        self.sent.append(data)

    def readline(self) -> bytes:
        return self._lines.pop(0) if self._lines else b""

    def logout(self) -> None:
        self.logged_out = True


def test_imap_idle_detects_exists_and_sends_done(monkeypatch):
    fake = _FakeIMAP(
        caps=("IMAP4REV1", "IDLE"),
        lines=[b"+ idling\r\n", b"* 42 EXISTS\r\n", b"A001 OK IDLE terminated\r\n"],
    )
    monkeypatch.setattr(mail, "_imap_login", lambda *args: fake)
    stop = threading.Event()
    res = mail_realtime._imap_idle_wait_once("imap.test", 993, "u@test", "pw", stop, renew_seconds=5.0)
    assert res == "activity"
    assert b"A001 IDLE\r\n" in fake.sent
    assert b"DONE\r\n" in fake.sent
    assert fake.logged_out is True


def test_imap_idle_returns_unsupported_when_capability_absent(monkeypatch):
    fake = _FakeIMAP(caps=("IMAP4REV1",), lines=[])
    monkeypatch.setattr(mail, "_imap_login", lambda *args: fake)
    stop = threading.Event()
    res = mail_realtime._imap_idle_wait_once("imap.test", 993, "u@test", "pw", stop, renew_seconds=5.0)
    assert res == "unsupported"
    assert fake.logged_out is True


@pytest.mark.asyncio(loop_scope="session")
async def test_gmail_delta_probe_distinguishes_unchanged_and_changed(monkeypatch, settings):
    sealer = Sealer(settings.seal_key.get_secret_value())
    client = mail.Client("cid", "csec")
    acct = {"email": "u@example.com", "history_id": "1001", "refresh_token": sealer.seal("rt")}

    async def _fake_tok(_http, _client, _rt):
        return "tok"

    monkeypatch.setattr(mail, "access_token", _fake_tok)

    # 1) 无变动
    t_same = httpx.MockTransport(lambda req: httpx.Response(200, json={"historyId": "1001"}))
    async with httpx.AsyncClient(transport=t_same) as http:
        assert await mail_realtime._check_gmail_account_has_delta(http, client, sealer, acct) is False

    # 2) 有新 historyId / history 条目
    t_diff = httpx.MockTransport(lambda req: httpx.Response(200, json={"historyId": "1009", "history": [{"id": "1009"}]}))
    async with httpx.AsyncClient(transport=t_diff) as http:
        assert await mail_realtime._check_gmail_account_has_delta(http, client, sealer, acct) is True


@pytest.mark.asyncio(loop_scope="session")
async def test_notify_mail_changed_emits_pg_notify_and_sse(pool, clean):
    streams.clear_space_events()
    before_seq = streams.space_seq()
    received: list[str] = []

    def _on_notify(_c, _pid, _ch, payload):
        received.append(payload)

    async with pool.acquire() as listener, pool.acquire() as writer:
        await listener.add_listener("alife_events", _on_notify)
        try:
            await mail_triage.notify_mail_changed(writer, reason="test")
            await listener.fetchval("SELECT 1")
        finally:
            await listener.remove_listener("alife_events", _on_notify)
    assert "mail_changed:test" in received
    evts = streams.recent_space_events(since_id=before_seq)
    assert any(e["event"] == "resource_changed" and e["data"].get("collection") == "mail" for e in evts)
