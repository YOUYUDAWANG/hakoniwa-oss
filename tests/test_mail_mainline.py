"""主力邮箱升级后端专项回归测试（锁死 OM-1 / OM-2 / OM-3 / OM-4 / OM-5）。"""

from __future__ import annotations

import base64
from datetime import datetime, timezone
from email import message_from_bytes, policy
from pathlib import Path

import httpx
import pytest

from hakoniwa import mail, mail_search, mailbox
from hakoniwa.seal import Sealer


def test_om3_smtp_build_message_keeps_bcc_out_of_visible_headers_and_attaches_files():
    msg = mailbox.build_message(
        "me@example.com",
        ["to@example.com"],
        ["cc@example.com"],
        "带附件测试",
        "正文内容",
        bcc_header=None,
        attachments=[{"filename": "report.pdf", "mime": "application/pdf", "data": b"%PDF-1.4\nhello"}],
    )
    raw = msg.as_bytes()
    assert b"Bcc:" not in raw
    parsed = message_from_bytes(raw, policy=policy.default)
    assert parsed.is_multipart()
    atts = list(parsed.iter_attachments())
    assert len(atts) == 1
    assert atts[0].get_filename() == "report.pdf"
    assert atts[0].get_payload(decode=True) == b"%PDF-1.4\nhello"


def test_om3_gmail_build_raw_allows_bcc_header_for_gmail_server_stripping():
    raw_b64 = mailbox.build_raw(
        "me@example.com",
        ["to@example.com"],
        [],
        "密送测试",
        "正文",
        bcc_header=["secret@example.com"],
    )
    raw = base64.urlsafe_b64decode(raw_b64.encode())
    assert b"Bcc: secret@example.com" in raw


@pytest.mark.asyncio
async def test_om3_upload_attachment_encrypts_in_blobstore_and_enforces_limit(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("HAKONIWA_BLOB_DIR", str(tmp_path))
    from hakoniwa import config
    config.get_settings.cache_clear()
    try:
        sealer = Sealer(base64.b64encode(b"k" * 32).decode())
        meta = await mailbox.upload_attachment(b"hello-attachment", "invoice/2026.txt", "text/plain; charset=utf-8", sealer=sealer)
        assert meta["filename"] == "invoice_2026.txt"
        assert meta["mime"] == "text/plain"
        assert meta["size"] == len(b"hello-attachment")
        # 磁盘上绝不落明文
        files = [p for p in tmp_path.rglob("*") if p.is_file()]
        assert len(files) == 1
        assert b"hello-attachment" not in files[0].read_bytes()
        loaded = await mailbox._load_outbox_attachment_bytes(sealer, mailbox._seal_outbox_attachments(sealer, [meta]))
        assert loaded[0]["data"] == b"hello-attachment"
        with pytest.raises(mail.MailError):
            await mailbox.upload_attachment(b"", "empty.txt", "text/plain", sealer=sealer)
    finally:
        config.get_settings.cache_clear()


def test_om2_and_om5_gmail_parse_message_routes_spam_sent_phishing_and_ics():
    ics_raw = (
        "BEGIN:VCALENDAR\r\nVERSION:2.0\r\nMETHOD:REQUEST\r\nBEGIN:VEVENT\r\n"
        "UID:u1@test\r\nDTSTART:20261210T050000Z\r\nDTEND:20261210T060000Z\r\n"
        "SUMMARY:对账会议\r\nEND:VEVENT\r\nEND:VCALENDAR"
    )
    msg_spam = {
        "id": "g-spam-1",
        "threadId": "t-spam-1",
        "internalDate": "1764892800000",
        "labelIds": ["SPAM", "UNREAD"],
        "payload": {
            "headers": [
                {"name": "From", "value": "support@example.com <evil@example.com>"},
                {"name": "Subject", "value": "アカウント制限のお知らせ"},
                {"name": "Authentication-Results", "value": "mx.google.com; spf=fail; dkim=fail; dmarc=fail"},
            ],
            "parts": [
                {"mimeType": "text/html", "body": {"data": base64.urlsafe_b64encode(b'<a href="https://scam.xyz">https://amazon.co.jp</a>').decode()}},
                {"mimeType": "text/calendar", "filename": "invite.ics", "body": {"data": base64.urlsafe_b64encode(ics_raw.encode()).decode()}},
            ],
        },
    }
    parsed = mail.parse_message(msg_spam)
    assert parsed["box"] == "spam"
    assert parsed["security_level"] == "danger"
    assert "伪装" in parsed["security_summary"] or "认证未通过" in parsed["security_summary"]
    assert "BEGIN:VEVENT" in parsed["ics"]

    msg_sent = {
        "id": "g-sent-1",
        "threadId": "t-sent-1",
        "internalDate": "1764892800000",
        "labelIds": ["SENT"],
        "payload": {
            "headers": [
                {"name": "From", "value": "me@example.com"},
                {"name": "Subject", "value": "已发送测试"},
            ],
            "body": {"data": base64.urlsafe_b64encode(b"sent body").decode()},
        },
    }
    parsed_sent = mail.parse_message(msg_sent)
    assert parsed_sent["box"] == "sent"
    assert parsed_sent["unread"] is False
    assert parsed_sent["security_level"] == ""


def test_review_regressions_imapf_id_and_pure_bcc_and_ics_reply_mime():
    # 分片1 B4: parse_imap_id 拒绝 imapf: 防误打 INBOX；parse_imap_id_full 准确带出 folder_role
    assert mail.parse_imap_id("imapf:sent:me@example.com:9:3") is None
    assert mail.parse_imap_id_full("imapf:sent:me@example.com:9:3") == ("me@example.com", "9", 3, "sent")
    assert mail.parse_imap_id_full("imapf:spam:me@example.com:9:4") == ("me@example.com", "9", 4, "spam")
    assert mail.parse_imap_id_full("imap:me@example.com:9:1") == ("me@example.com", "9", 1, "inbox")

    # 分片2 I2: 纯密送发送时 To 填 undisclosed-recipients:; 且不含 Bcc 头
    bcc_only = mailbox.build_message("me@example.com", [], [], "仅密送", "正文", bcc_header=None)
    raw_bcc = bcc_only.as_bytes()
    assert b"To: undisclosed-recipients:;" in raw_bcc
    assert b"Bcc:" not in raw_bcc

    # 分片2 I6: METHOD:REPLY 回执带标准 text/calendar; method="REPLY"
    att = {
        "filename": "reply.ics",
        "mime": "text/calendar",
        "params": {"method": "REPLY"},
        "disposition": "inline",
        "data": b"BEGIN:VCALENDAR\r\nMETHOD:REPLY\r\nEND:VCALENDAR\r\n",
    }
    rsvp_msg = mailbox.build_message("me@example.com", ["org@example.com"], [], "接受：评审会", "已接受", attachments=[att])
    raw_rsvp = rsvp_msg.as_bytes()
    assert b"text/calendar" in raw_rsvp
    assert b"method=" in raw_rsvp.lower() and b"reply" in raw_rsvp.lower()


@pytest.mark.asyncio
async def test_review_regression_attachment_client_size_spoof_rejected(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    # 分片2 I3: 客户端虚报 size=0 无法绕过 25MB 总上限，服务端按真实 blob 字节重算
    monkeypatch.setenv("HAKONIWA_BLOB_DIR", str(tmp_path))
    monkeypatch.setattr(mailbox, "MAX_ATT_BYTES", 1024)
    monkeypatch.setattr(mailbox, "MAX_TOTAL_ATT_BYTES", 1500)
    from hakoniwa import config
    config.get_settings.cache_clear()
    try:
        sealer = Sealer(base64.b64encode(b"k" * 32).decode())
        m1 = await mailbox.upload_attachment(b"x" * 900, "a.bin", "application/octet-stream", sealer=sealer)
        m2 = await mailbox.upload_attachment(b"y" * 900, "b.bin", "application/octet-stream", sealer=sealer)
        spoofed = [{**m1, "size": 0}, {**m2, "size": 0}]
        with pytest.raises(mail.MailError, match="25 MB"):
            mailbox._seal_outbox_attachments(sealer, spoofed)
    finally:
        config.get_settings.cache_clear()


@pytest.mark.asyncio(loop_scope="session")
async def test_store_accepts_sent_and_spam_boxes(pool, clean, settings):
    """回归：202 迁移后 mail_messages 允许 sent 与 spam 入库，不再触发 CheckViolationError 导致整个邮箱同步卡死。"""
    sealer = Sealer(settings.seal_key.get_secret_value())
    now_dt = datetime(2026, 12, 5, 2, 0, tzinfo=timezone.utc)
    async with pool.acquire() as conn:
        await conn.execute(
            "INSERT INTO mail_accounts(email, refresh_token, scope, connected_by, kind) VALUES ($1, $2, 'imap', 'owner', 'imap')",
            "qq@example.com", sealer.seal("secret"),
        )
        for box_name, subj in (("sent", "已发送发票回执"), ("spam", "低价抽奖推广邮件")):
            await mail._store(conn, sealer, "qq@example.com", {
                "id": f"imapf:{box_name}:qq@example.com:1:99",
                "received_at": now_dt,
                "sender_domain": "example.com",
                "subject": subj,
                "body": f"正文 {subj}",
                "msgid": f"<m-{box_name}@example.com>",
                "sender": "sender@example.com",
                "box": box_name,
                "unread": box_name == "spam",
            })
        rows = await conn.fetch("SELECT id, box, status FROM mail_messages ORDER BY box")
        assert [(r["box"], r["status"]) for r in rows] == [("sent", "skip"), ("spam", "skip")]

        # 验证默认搜信排除 spam，防止已放通入库的垃圾广告污染搜索结果，而显式 include_spam=True 可查到
        await mail._store(conn, sealer, "qq@example.com", {
            "id": "imap:qq@example.com:1:100",
            "received_at": now_dt,
            "sender_domain": "bank.example.com",
            "subject": "重要账单提醒",
            "body": "本期账单关键词 TOK_NEEDLE_77 请确认",
            "full_body": "本期账单关键词 TOK_NEEDLE_77 请确认",
            "msgid": "<m-inbox@example.com>",
            "sender": "bill@bank.example.com",
            "box": "inbox",
            "unread": True,
        })
        await mail._store(conn, sealer, "qq@example.com", {
            "id": "imapf:spam:qq@example.com:1:101",
            "received_at": now_dt,
            "sender_domain": "scam.example.com",
            "subject": "垃圾广告含相同关键词 TOK_NEEDLE_77",
            "body": "钓鱼账单 TOK_NEEDLE_77 点击领取",
            "full_body": "钓鱼账单 TOK_NEEDLE_77 点击领取",
            "msgid": "<m-spam2@example.com>",
            "sender": "spam@scam.example.com",
            "box": "spam",
            "unread": True,
        })
        cand_default, _ = await mail_search.fetch_indexed_candidates(conn, sealer, "TOK_NEEDLE_77")
        assert [r["id"] for r in cand_default] == ["imap:qq@example.com:1:100"]
        cand_with_spam, _ = await mail_search.fetch_indexed_candidates(conn, sealer, "TOK_NEEDLE_77", include_spam=True)
        assert len(cand_with_spam) == 2

        listed = await mailbox.aggregate_inbox(conn, sealer, q="TOK_NEEDLE_77", limit=10)
        assert [m["id"] for m in listed["messages"]] == ["imap:qq@example.com:1:100"]


@pytest.mark.asyncio(loop_scope="session")
async def test_sync_isolates_single_account_unexpected_exception(pool, clean, settings, monkeypatch):
    """回归：单个账号同步发生未预料异常时仅记录到该账号 last_error，绝不拖垮其他邮箱账号同步。"""
    sealer = Sealer(settings.seal_key.get_secret_value())
    async with pool.acquire() as conn:
        await conn.execute(
            "INSERT INTO mail_accounts(email, refresh_token, scope, connected_by, kind) VALUES ($1, $2, 'imap', 'owner', 'imap'), ($3, $4, 'imap', 'owner', 'imap')",
            "a_broken@example.com", sealer.seal("p1"),
            "b_healthy@example.com", sealer.seal("p2"),
        )

    async def _fake_sync_imap(conn, sealer_, acct):
        if acct["email"] == "a_broken@example.com":
            raise RuntimeError("simulated DB check error")
        return 3

    monkeypatch.setattr(mail, "sync_imap_account", _fake_sync_imap)
    async with httpx.AsyncClient() as client:
        res = await mail.sync(pool, sealer, client)
    assert res["b_healthy@example.com"] == 3
    assert "RuntimeError" in str(res["a_broken@example.com"])
    async with pool.acquire() as conn:
        err = await conn.fetchval("SELECT last_error FROM mail_accounts WHERE email='a_broken@example.com'")
        assert "RuntimeError: simulated DB check error" in err
