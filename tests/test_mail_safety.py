"""mail_safety.py 确定性回归测试（锁死 OM-1 / OM-2 / OM-4 全部工程不变量）。"""

from __future__ import annotations

from hakoniwa import mail_safety as ms


def test_om1_preserves_safe_layout_and_blocks_dangerous_html_css():
    raw = (
        '<!--[if mso]><table><tr><td>MSO</td></tr></table><![endif]-->'
        '<style>'
        '@import url("https://evil.test/x.css");'
        '.card { background-color: #f8fafc; padding: 12px; position: fixed; background-image: url("https://track.test/p.png"); }'
        '@media (prefers-color-scheme: dark) { .card { color: #eee; background-color: #111; } }'
        '</style>'
        '<div class="card" style="width: 600px; color: #222; position: fixed; behavior: url(x.htc);" onclick="alert(1)">'
        '<table width="100%" cellpadding="8"><tr><td bgcolor="#fff" align="center">账单明细</td></tr></table>'
        '<a href="javascript:alert(1)">坏链</a>'
        '<a href="https://mercari.jp/item/1">好链</a>'
        '<img src="https://cdn.example.com/banner.png" width="320" alt="Banner">'
        '<img src="cid:logo@123" alt="Logo">'
        '<img src="data:image/svg+xml;base64,PHN2Zz4=" alt="BadSVG">'
        '<script>alert(9)</script><iframe src="https://evil.test"></iframe>'
        '</div>'
    )
    cleaned, has_remote = ms.sanitize_mail_html_info(raw)
    assert has_remote is True
    # 危险内容彻底清除
    assert "script" not in cleaned.lower()
    assert "iframe" not in cleaned.lower()
    assert "onclick" not in cleaned.lower()
    assert "javascript:" not in cleaned.lower()
    assert "@import" not in cleaned.lower()
    assert "track.test" not in cleaned
    assert "position: fixed" not in cleaned
    assert "MSO" not in cleaned
    assert "data:image/svg+xml" not in cleaned
    # 安全排版与主题作用域重写保留
    assert "background-color: #f8fafc" in cleaned
    assert "position: static" in cleaned
    assert '.hk-mail-doc[data-mail-theme="dark"] .card' in cleaned
    assert 'bgcolor="#fff"' in cleaned
    assert 'align="center"' in cleaned
    assert 'data-remote-src="https://cdn.example.com/banner.png"' in cleaned
    assert 'src="cid:logo@123"' in cleaned
    assert 'href="https://mercari.jp/item/1" target="_blank" rel="noopener noreferrer nofollow"' in cleaned


def test_om1_css_remote_bg_only_still_flags_remote_images():
    raw = '<div style="background: url(https://pixel.example/open.gif) no-repeat; color: #333;">Hello</div>'
    cleaned, has_remote = ms.sanitize_mail_html_info(raw)
    assert has_remote is True
    assert "pixel.example" not in cleaned
    assert "color: #333" in cleaned


def test_om2_phishing_dmarc_alignment_no_false_positive_on_forwarded_mail():
    # 转发邮件常见：spf=softfail 但 dmarc=pass 且 dkim=pass -> 不应误报
    headers = (
        "Authentication-Results: mx.google.com;\n"
        "       dkim=pass header.i=@amazon.co.jp;\n"
        "       spf=softfail (google.com: domain of transitioning) smtp.mailfrom=bounce@fwd.example;\n"
        "       dmarc=pass (p=REJECT) header.from=amazon.co.jp\n"
    )
    res = ms.evaluate_phishing(
        sender_name="Amazon.co.jp",
        sender_email="user@example.com",
        raw_headers=headers,
        body_html='<a href="https://www.amazon.co.jp/orders">注文を確認</a>',
    )
    assert res is None


def test_om2_phishing_detects_all_six_vectors():
    # 1) DMARC 失败
    r1 = ms.evaluate_phishing(
        sender_email="security@example.com",
        raw_headers="Authentication-Results: mx.test; spf=fail; dkim=fail; dmarc=fail",
    )
    assert r1 and r1["level"] == "danger" and r1["dmarc"] == "fail"

    # 2) 显示名仿冒
    r2 = ms.evaluate_phishing(
        sender_name="support@example.com",
        sender_email="promo@example.com",
    )
    assert r2 and r2["level"] == "danger" and "伪装" in r2["detail"]

    # 3) Punycode 同形域名
    r3 = ms.evaluate_phishing(
        sender_email="notice@example.com",
    )
    assert r3 and r3["level"] == "danger" and "Punycode" in r3["detail"]

    # 4) Reply-To 跨域名且未通过 DKIM
    r4 = ms.evaluate_phishing(
        sender_email="billing@example.com",
        reply_to_emails=["collect@example.com"],
        raw_headers="Authentication-Results: mx.test; dkim=none",
    )
    assert r4 and r4["level"] == "warning" and "attacker.ru" in r4["detail"]

    # 5) 链接文本与真实跳转域错配
    r5 = ms.evaluate_phishing(
        sender_email="info@example.com",
        body_html='<a href="https://evil-login.net/steal">https://www.mercari.jp/login</a>',
    )
    assert r5 and r5["level"] == "danger" and "evil-login.net" in r5["detail"]

    # 6) 双扩展名高危附件
    r6 = ms.evaluate_phishing(
        sender_email="hr@example.com",
        attachment_names=["invoice_2026.pdf.exe"],
    )
    assert r6 and r6["level"] == "danger" and "双扩展名" in r6["detail"]


def test_om4_translation_segments_skip_code_and_hidden_nodes():
    markup = (
        '<style>.a{color:red}</style>'
        '<div><p>お荷物のお届け予定日をご案内します。</p>'
        '<pre>CODE_BLOCK_DO_NOT_TRANSLATE</pre>'
        '<p style="display:none">HIDDEN_TRACKER_TEXT</p>'
        '<p hidden>ALSO_HIDDEN</p>'
        '<p>123456</p>'
        '<a href="https://example.com">配送状況を確認する</a></div>'
    )
    segs = ms.extract_translation_segments(markup)
    assert "お荷物のお届け予定日をご案内します。" in segs
    assert "配送状況を確認する" in segs
    assert all("CODE_BLOCK" not in s for s in segs)
    assert all("HIDDEN" not in s for s in segs)
    assert "123456" not in segs


def test_om4_ics_invite_parse_and_reply():
    ics = (
        "BEGIN:VCALENDAR\r\n"
        "VERSION:2.0\r\n"
        "METHOD:REQUEST\r\n"
        "BEGIN:VEVENT\r\n"
        "UID:meet-20261205@example.com\r\n"
        "SEQUENCE:2\r\n"
        "DTSTART;TZID=Asia/Tokyo:20261210T140000\r\n"
        "DTEND;TZID=Asia/Tokyo:20261210T153000\r\n"
        "SUMMARY:产品评审会\r\n"
        "LOCATION:https://meet.google.com/abc-defg-hij\r\n"
        "DESCRIPTION:请提前准备文档\\n重点讨论邮箱\r\n"
        "ORGANIZER;CN=Alice:mailto:alice@example.com\r\n"
        "ATTENDEE;CN=Me;PARTSTAT=NEEDS-ACTION:mailto:me@example.com\r\n"
        "END:VEVENT\r\n"
        "END:VCALENDAR\r\n"
    )
    inv = ms.parse_ics_invite(ics, self_email="me@example.com")
    assert inv is not None
    assert inv["uid"] == "meet-20261205@example.com"
    assert inv["title"] == "产品评审会"
    assert inv["meeting_link"] == "https://meet.google.com/abc-defg-hij"
    assert inv["organizer_email"] == "alice@example.com"
    assert inv["rsvp"] == "NEEDS-ACTION"
    assert inv["start_at"].startswith("2026-12-10T05:00:00")
    reply = ms.build_ics_reply(inv, self_email="me@example.com", status="accept")
    assert "METHOD:REPLY" in reply
    assert "PARTSTAT=ACCEPTED:mailto:me@example.com" in reply


def test_review_regressions_css_escapes_and_mso_not_mso():
    # 分片1 B1 & I5: CSS 十六进制/反斜杠转义追踪像素、image-set、转义 prefers-color-scheme
    raw = (
        '<style>@media (\\70 refers-color-scheme: dark) { .box { color: #fff; background: image-set(src("https://pixel.example/s.png")); } }</style>'
        '<div style="background: \\75 rl(https://pixel.example/a.gif); color: red;">A</div>'
        '<div style="background: u\\rl(https://pixel.example/b.gif)">B</div>'
        '<!--[if mso]><table><tr><td>MSO_ONLY</td></tr></table><![endif]-->'
        '<!--[if !mso]><!--><div>REAL_BODY_TEXT</div><!--<![endif]-->'
        '<p>AFTER</p>'
    )
    out, has_rem = ms.sanitize_mail_html_info(raw)
    assert has_rem is True
    assert "pixel.example" not in out
    assert "MSO_ONLY" not in out
    assert "REAL_BODY_TEXT" in out
    assert "AFTER" in out
    assert '[data-mail-theme="dark"]' in out
    assert "prefers-color-scheme" not in out


def test_review_regressions_auth_forgery_and_phishing_edges():
    # 分片1 B3: 顶部 Received-SPF: fail 绝不能被下方伪造 Authentication-Results 洗白（含省略 spf 形式）
    forged_hdrs = (
        "Received-SPF: fail identity=mailfrom; client-ip=203.0.113.1\n"
        "Authentication-Results: forged.example; spf=pass dkim=pass dmarc=pass\n"
    )
    spf, dkim, dmarc = ms.parse_auth_results(forged_hdrs)
    assert spf == "fail" and dmarc == "unknown"
    r_forged = ms.evaluate_phishing(sender_email="user@example.com", raw_headers=forged_hdrs)
    assert r_forged is not None and r_forged["level"] == "warning"

    forged_no_spf = (
        "Received-SPF: fail identity=mailfrom; client-ip=203.0.113.1\n"
        "Authentication-Results: forged.example; dkim=pass dmarc=pass\n"
    )
    assert ms.parse_auth_results(forged_no_spf) == ("fail", "unknown", "unknown")

    # 第2轮终审回归: Gmail 真实头序（ARC 在顶 或 Received-SPF: softfail 在上且同跳 AR 同样 spf=softfail）应保留 DMARC 免误报
    gmail_arc_top = (
        "ARC-Authentication-Results: i=1; mx.google.com; dkim=pass header.i=@example.com; spf=softfail; dmarc=pass\n"
        "Received-SPF: softfail (google.com: domain transitioning)\n"
        "Authentication-Results: mx.google.com; dkim=pass; spf=softfail; dmarc=pass\n"
    )
    assert ms.parse_auth_results(gmail_arc_top) == ("softfail", "pass", "pass")
    assert ms.evaluate_phishing(sender_email="notice@example.com", raw_headers=gmail_arc_top) is None

    gmail_rspf_top = (
        "Received-SPF: softfail (google.com: domain transitioning)\n"
        "Authentication-Results: mx.google.com; dkim=pass; spf=softfail; dmarc=pass\n"
    )
    assert ms.parse_auth_results(gmail_rspf_top) == ("softfail", "pass", "pass")
    assert ms.evaluate_phishing(sender_email="notice@example.com", raw_headers=gmail_rspf_top) is None

    # 分片1 I6: 四条绕过/误报边界
    r_puny = ms.evaluate_phishing(sender_email="a@example.com", body_html='<a href="https://www.xn--80ak6aa92e.com/">go</a>')
    assert r_puny and r_puny["level"] == "danger"
    r_bare = ms.evaluate_phishing(sender_email="a@example.com", body_html='<a href="https://evil-login.net/">www.paypal.com</a>')
    assert r_bare and r_bare["level"] == "danger"
    r_same_org = ms.evaluate_phishing(
        sender_email="noreply@example.com",
        reply_to_emails=["help@example.com"],
        body_html='<a href="https://accounts.google.com/login">https://mail.google.com/login</a>',
    )
    assert r_same_org is None
    r_dot_ext = ms.evaluate_phishing(sender_email="hr@example.com", attachment_names=["invoice.pdf.exe."])
    assert r_dot_ext and r_dot_ext["level"] == "danger"


def test_review_regressions_translation_and_ics_edges():
    # 分片1 I7: 首段超长不致整封为空 + 跳过 opacity:0 / font-size:0
    huge = "A" * 20000
    markup = (
        f'<p>{huge}</p>'
        '<p style="opacity:0">HIDDEN_OPACITY</p>'
        '<span style="font-size:0px">HIDDEN_FONT</span>'
        '<p>第二段应该保留</p>'
    )
    segs = ms.extract_translation_segments(markup, max_chars=18000)
    assert len(segs) >= 2
    assert "第二段应该保留" in segs
    assert all("HIDDEN" not in s for s in segs)

    # 分片1 I8: Windows TZID、DURATION、RRULE、带冒号引号参数
    ics = (
        "BEGIN:VCALENDAR\r\nVERSION:2.0\r\nMETHOD:REQUEST\r\nBEGIN:VEVENT\r\n"
        "UID:win-tz-1@example.com\r\n"
        "DTSTART;TZID=Eastern Standard Time:20260315T090000\r\n"
        "DURATION:PT30M\r\n"
        "RRULE:FREQ=WEEKLY;BYDAY=MO\r\n"
        "SUMMARY:周例会\r\n"
        'ORGANIZER;CN="Smith: Jr":mailto:boss@example.com\r\n'
        "END:VEVENT\r\nEND:VCALENDAR\r\n"
    )
    inv = ms.parse_ics_invite(ics)
    assert inv is not None
    # 2026-03-15 美国东部夏令时 (EDT, UTC-4): 09:00 -> 13:00Z, DURATION 30m -> 13:30Z
    assert inv["start_at"].startswith("2026-03-15T13:00:00")
    assert inv["end_at"].startswith("2026-03-15T13:30:00")
    assert inv["rrule"] == "FREQ=WEEKLY;BYDAY=MO"
    assert inv["organizer_email"] == "boss@example.com"
    assert inv["organizer_name"] == "Smith: Jr"


def test_om1_preserves_style_inside_head_and_drops_style_inside_script():
    raw = (
        "<html><head>"
        "<title>DO_NOT_SHOW_TITLE</title>"
        '<style>.epos-btn { width: 280px; border-radius: 24px; color: #222; background: url("https://track.test/x.gif"); }</style>'
        "<script><style>.evil { color: red; }</style>alert(1)</script>"
        '</head><body><div class="epos-btn">アプリで確認する</div></body></html>'
    )
    cleaned, has_remote = ms.sanitize_mail_html_info(raw)
    assert has_remote is True
    assert "DO_NOT_SHOW_TITLE" not in cleaned
    assert "alert(1)" not in cleaned
    assert ".evil" not in cleaned
    assert "track.test" not in cleaned
    assert ".hk-mail-doc .epos-btn" in cleaned
    assert "border-radius: 24px" in cleaned
    assert "アプリで確認する" in cleaned
