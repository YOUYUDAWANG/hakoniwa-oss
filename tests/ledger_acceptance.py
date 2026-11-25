"""验收用的个人生活账写进测试库。

一笔 69,844 日元、一笔 298 人民币、预算 100,000 日元，牌价 1 人民币 = 21.5 日元。
改前的首屏不把这张牌价折进预算，余量是 ¥30,156。
改后折进去：本月支出 ¥76,251，余量是 ¥23,749。

首屏实拍是 tests/fixtures/ledger-spend-before.jpg 和 ledger-spend-after.jpg，
分别由改前、改后两个进程读同一份库拍下来。说明在 ledger-spend.note.txt。
把这几行写进库、或只在新版代码里开关牌价，都不能代替那两张页面截图。
"""

from __future__ import annotations

from datetime import date, datetime, timezone
from urllib.parse import urlparse
from zoneinfo import ZoneInfo

import asyncpg

from hakoniwa import fx

CNY_TO_JPY = 21.5
YEN_SPEND = 69844
CNY_SPEND = 298
BUDGET_JPY = 100_000
# 69,844 + 298 × 21.5 = 76,251；100,000 − 76,251 = 23,749；100,000 − 69,844 = 30,156
FOLDED_SPEND = 76251
FOLDED_REMAINING = 23749
UNFOLDED_REMAINING = 30156


def is_gate_database(dsn: str) -> bool:
    name = urlparse(dsn).path.lstrip("/").split("?", 1)[0]
    return name.startswith("hakoniwa_wt_")


async def write_acceptance_ledger(conn, *, on_date: date, fetched_at: datetime) -> None:
    """个人预算、两笔支出和牌价在同一个事务里写完。"""
    quote = fx.FxQuote(
        rates_to_jpy={"JPY": 1.0, "CNY": CNY_TO_JPY},
        fetched_at=fetched_at,
        rate_date=on_date.isoformat(),
        source_label="欧洲央行",
    )
    async with conn.transaction():
        await conn.execute("DELETE FROM transactions WHERE owner = '个人'")
        await conn.execute("DELETE FROM budgets WHERE owner = '个人'")
        await conn.execute("DELETE FROM manual_subscriptions WHERE owner = '个人'")
        await conn.execute(
            """INSERT INTO budgets (category, owner, currency, monthly_limit, created_by)
               VALUES ('餐饮', '个人', 'JPY', $1, 'test')""",
            BUDGET_JPY,
        )
        await conn.execute(
            """INSERT INTO transactions
                 (on_date, direction, amount, currency, category, merchant, owner, created_by)
               VALUES
                 ($1, '支出', $2, 'JPY', '数码', '数码店', '个人', 'test'),
                 ($1, '支出', $3, 'CNY', '其他', '企业微信认证', '个人', 'test')""",
            on_date,
            YEN_SPEND,
            CNY_SPEND,
        )
        await conn.execute(
            """INSERT INTO settings(key, value, updated_by) VALUES ($1, $2, 'fx')
               ON CONFLICT (key) DO UPDATE
               SET value = EXCLUDED.value, updated_by = EXCLUDED.updated_by, updated_at = now()""",
            fx._LAST_QUOTE_KEY,
            fx._quote_blob(quote),
        )


async def seed_gate_database(dsn: str) -> None:
    """整轮测试结束后把这几行留在隔离库里。截图用的是同一个库。"""
    if not dsn or not is_gate_database(dsn):
        return
    now = datetime.now(timezone.utc)
    today = now.astimezone(ZoneInfo("Asia/Tokyo")).date()
    conn = await asyncpg.connect(dsn)
    try:
        await write_acceptance_ledger(conn, on_date=today, fetched_at=now)
    finally:
        await conn.close()
