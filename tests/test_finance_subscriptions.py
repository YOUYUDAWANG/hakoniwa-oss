"""计划阶段 3.2：订阅和扣费并进财务汇总。在用的订阅、未来 30 天要扣的、近 30 天扣过的；以前她读不到扣费明细。"""

from __future__ import annotations

from datetime import date, timedelta

import pytest

from hakoniwa import domains
from hakoniwa.seal import Sealer


@pytest.mark.asyncio(loop_scope="session")
async def test_finance_digest_carries_subscriptions(pool, clean, settings):
    sealer = Sealer(settings.seal_key.get_secret_value())
    today = date.today()
    async with pool.acquire() as c:
        await domains.create(c, domains.COLLECTIONS["manual_subscriptions"],
                             {"service": "Netflix", "amount": 1490, "currency": "JPY", "period": "month",
                              "next_renewal": (today + timedelta(days=12)).isoformat()}, sealer, "test", "fixture")
        await domains.create(c, domains.COLLECTIONS["manual_subscriptions"],
                             {"service": "年费的云盘", "amount": 12000, "currency": "JPY", "period": "year",
                              "next_renewal": (today + timedelta(days=90)).isoformat()}, sealer, "test", "fixture")
        await c.execute("INSERT INTO mail_accounts(email, refresh_token, scope, connected_by) VALUES ('me@example.com', $1, '', 'test')",
                        sealer.seal("not-a-token"))
        await c.execute("""INSERT INTO mail_messages(id, account, received_at, sender_domain, subject, sender, sealed_body, status)
                           VALUES ('m1', 'me@example.com', now(), 'spotify.com', $1, $1, $1, 'done')""", sealer.seal("x"))
        await c.execute("""INSERT INTO charges(message_id, account, merchant, product, kind, amount, currency, period, charged_on, note)
                           VALUES ('m1', 'me@example.com', 'Spotify', 'Premium', 'subscription', 980, 'JPY', 'month', $1, '')""",
                        today - timedelta(days=3))
        out = await domains.finance_digest(c, sealer, today)
    subs = out["subscriptions"]
    assert [s["merchant"] for s in subs["next_30_days"]] == ["Netflix", "Spotify"]            # 90 天后那笔不在 30 天里
    assert subs["next_30_days"][1]["estimated"] is True                                        # Spotify 是按上次扣费推的
    assert subs["next_30_days"][0]["on"] == (today + timedelta(days=12)).isoformat() and subs["next_30_days"][0]["manual"] is True
    assert [c["merchant"] for c in subs["charged_last_30_days"]] == ["Spotify"]
    assert subs["active"] >= 2 and subs["monthly_by_currency"]["JPY"] > 1490
    assert list(out)[0] == "subscriptions"     # 短的放前面：她那边超长结果只留头尾
    # 他手记的订阅带编号（2026-11-16 评测 S2：汇总里没编号，她看出币种记错了也没法直接改，就先问了他）
    assert subs["next_30_days"][0]["id"] == subs["manual"][0]["id"]
    assert [m["service"] for m in subs["manual"]] == ["Netflix", "年费的云盘"] and all(isinstance(m["id"], int) for m in subs["manual"])
