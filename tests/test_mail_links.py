"""信里有畸形链接时不能让整轮收信崩（2026-11-15 回归）。

2026-11-14 06:49 起，一封信里有「http://[」开头的链接，extract_links 里 urlparse 抛 ValueError("Invalid IPv6 URL")，
hakoniwa-mail.service 每 10 分钟崩一次，一天多没收进新信。
"""

from __future__ import annotations

from hakoniwa import mail


def test_malformed_link_is_skipped_not_fatal() -> None:
    text = "活动详情 http://[2001:db8::1/path 以及 https://example.com/ok 请查收"
    rich = '<a href="http://[::1">坏链接</a><a href="https://example.com/a">好链接</a>'
    links = mail.extract_links(rich, text)
    urls = [x["url"] for x in links]
    assert "https://example.com/a" in urls and any(u.startswith("https://example.com/ok") for u in urls)
    assert not any("[" in u for u in urls)
