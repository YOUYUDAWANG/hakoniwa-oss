"""全景观测台（The Observatory）毫秒级数据可视化聚合引擎。

暴露 `GET /api/observatory/snapshot`（内置 30 秒内存热缓存，支持 `?force=1` 强刷），真实聚合四大核心象限：
1. 四本账（2026-11-15 用户分的：个人收支、代购、合伙卡牌、自营生意，见迁移 089）：`personal_finance` 只查
   `book = '个人收支'`，`books` 里代购、合伙卡牌、自营生意各算各的；疑似重复（dup_of）和退货不计入（void_reason）的都不算。
   `mercari_studio` 仍独立聚合 `escrow_orders` 与公司流水；利润、成本、归属登记到哪一步由 `shop.digest` 照实给出；
2. 身心与屏幕节律（ActivityWatch 24h 时段专注光谱 + 睡眠/专注/步数三环）；
3. 主线推进脉络（`goals` + `project_digests` + `project_repos` 近 7 日逐日活跃序列）；
4. 算力舰队（Beszel 全量 + 本机采样）、编码手配额水位与静音护盾统计。
"""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from pathlib import Path
import re
from time import monotonic
from typing import Any, Callable
from zoneinfo import ZoneInfo

import asyncpg
from starlette.requests import Request
from starlette.responses import Response
from starlette.routing import Route

from . import clock, domains, event_coalescer, finance, fx, inventory, life_state, machine_metrics, nijika_bridge, project_pulse, quotas, screen_time, shop, subscriptions as _subscriptions, viewer, words, workshop_rules
from .auth import Principal
from .living_desk import sanitize_plain_text
from .seal import Sealer
from .status import BESZEL_READING_STALE, MACHINE_SAMPLE_STALE, day_label, machine_state, nijika_state

CACHE_TTL_SEC = 30.0
JST = clock.zone()

_SNAPSHOT_CACHE: dict[str, tuple[float, dict[str, Any]]] = {}

_DEEP_APP_RE = re.compile(r"(?:cursor|code|vscode|xcode|iterm|warp|terminal|ghostty|zed|pycharm|intellij|claude|antigravity)", re.I)
_COMMS_APP_RE = re.compile(r"(?:qq|wechat|slack|discord|mail|spark|feishu|lark|telegram|messages)", re.I)
# 浏览器不算「阅读」：浏览器里什么都有（视频、购物、聊天网页），11-14 Chrome 158 分钟全算成了深度创作，
# 总亮屏 446 分钟里 444 分钟是「深度」（2026-11-15）。浏览器归 general。
_READ_APP_RE = re.compile(r"(?:obsidian|notion|pdf|zotero|preview|books|kindle)", re.I)
DEEP_KINDS = ("deep_code", "reading")


def deep_minutes(apps: dict[str, float], active_minutes: float) -> float:
    """这一小时里真正花在写代码、读文献这类应用上的分钟数（按应用加总，不超过这一小时的活跃分钟）。
    原来是看这一小时用得最多的是哪类，整小时都算进去。"""
    return min(active_minutes, sum(m for n, m in apps.items() if _classify_app(n) in DEEP_KINDS))

ESCROW_STAGE_LABELS: tuple[tuple[str, str], ...] = (
    ("awaiting_payment", "待买家付款"),
    ("awaiting_shipment", "待打包发货"),
    ("awaiting_settlement", "运输待收货"),
    ("settled", "已结算回款"),
)


def invalidate_cache() -> None:
    """清空全景观测台内存热缓存（用于测试隔离或账单写入后即时刷新）。"""
    _SNAPSHOT_CACHE.clear()


def _moving_avg(values: list[float], window: int = 7) -> list[float]:
    out: list[float] = []
    for idx in range(len(values)):
        seg = values[max(0, idx - window + 1) : idx + 1]
        out.append(round(sum(seg) / len(seg), 2) if seg else 0.0)
    return out


# 币种的展示顺序。有公开中间价时个人生活账折成日元；没有牌价时才按这个顺序分行。顺序本身不是汇率。
_CURRENCY_ORDER = ("JPY", "CNY", "TRY", "USD", "EUR", "HKD")
_CURRENCY_NAMES = {
    "JPY": "日元",
    "CNY": "人民币",
    "TRY": "里拉",
    "USD": "美元",
    "EUR": "欧元",
    "HKD": "港币",
}
# 四本账（2026-11-15）各自的明细弹窗（cellar 的 kind）
_BOOK_SHEET_KIND = {"个人收支": "personal_finance", "代购": "book_daigou", "合伙卡牌": "book_partner", "自营生意": "book_own"}


def currency_code(raw: Any) -> str:
    cur = str(raw or "JPY").strip().upper()
    return cur or "JPY"


_currency_code = currency_code


def _ordered_money(bag: dict[str, float]) -> dict[str, float]:
    def rank(cur: str) -> tuple[int, str]:
        try:
            return (_CURRENCY_ORDER.index(cur), cur)
        except ValueError:
            return (len(_CURRENCY_ORDER), cur)

    return {cur: bag[cur] for cur in sorted(bag, key=rank)}


def add_money(bag: dict[str, float], currency: Any, amount: float) -> None:
    cur = currency_code(currency)
    bag[cur] = round(bag.get(cur, 0.0) + float(amount or 0.0), 2)


_add_money = add_money


def _prune_money(bag: dict[str, float]) -> dict[str, float]:
    return _ordered_money({k: v for k, v in bag.items() if abs(v) > 1e-9})


def _single_currency_total(bag: dict[str, float]) -> float | None:
    """只有一种币时给出那个数；没有支出时是 0。两种及以上不给一个合计，避免再被当成日元相加。"""
    cleaned = _prune_money(bag)
    if not cleaned:
        return 0.0
    if len(cleaned) == 1:
        return next(iter(cleaned.values()))
    return None


def _plain_amount(value: float, currency: str) -> str:
    rounded = round(float(value), 2)
    sign = "-" if rounded < 0 else ""
    mag = abs(rounded)
    if currency == "JPY" and mag.is_integer():
        return f"{sign}{int(mag):,}"
    text = f"{int(mag):,}" if mag.is_integer() else f"{mag:,.2f}"
    return f"{sign}{text}"


def format_money_phrase(bag: dict[str, float], *, empty: str = "¥0") -> str:
    """一种日元写成 ¥1,280。别的币或多种币各自写清，用「 + 」连起来，不相加、不换算。"""
    cleaned = _prune_money(bag)
    if not cleaned:
        return empty
    if len(cleaned) == 1 and "JPY" in cleaned:
        return f"¥{round(cleaned['JPY']):,}"
    return " + ".join(
        f"{_plain_amount(val, cur)} {_CURRENCY_NAMES.get(cur, cur)}"
        for cur, val in cleaned.items()
    )


def _chart_currency(present: set[str]) -> str | None:
    """折不了日元时，折线只能有一把尺子。有日元就画日元；整段只有一种别的币就画那种；多种又没有日元就不画一个混合高度。"""
    if "JPY" in present:
        return "JPY"
    if len(present) == 1:
        return next(iter(present))
    return None


_QUOTE_UNSET = object()


def _quote_covers(quote: fx.FxQuote | None, foreign: list[str]) -> bool:
    if not foreign:
        return False
    return quote is not None and all(code in quote.rates_to_jpy for code in foreign)


def _categories_in_yen(
    cat_rows: list[Any],
    quote: fx.FxQuote | None,
    total: float | None,
) -> list[dict[str, Any]] | None:
    """同一分类里的不同币折成日元后合成一行，比例按日元合计算。缺牌价就整段放弃。"""
    if quote is None or total is None:
        return None
    merged: dict[str, float] = {}
    for r in cat_rows:
        name = str(r["cat"] or "其他")
        cur = _currency_code(r["currency"])
        amt = round(float(r["cat_sum"] or 0.0), 2)
        if abs(amt) < 1e-9:
            continue
        part = fx.fold_to_jpy({cur: amt}, quote)
        if part is None:
            return None
        merged[name] = round(merged.get(name, 0.0) + part, 2)
    categories = [{
        "name": name,
        "currency": "JPY",
        "amount": c_amt,
        "ratio": round(c_amt / total, 4) if total > 0 else 0.0,
        "ref": {"kind": "personal_finance", "id": f"category:{name}"},
    } for name, c_amt in merged.items()]
    categories.sort(key=lambda c: (-c["amount"], c["name"]))
    return categories


def _row_uses_yen(folded: bool, budget: dict[str, float], budget_shown: dict[str, float]) -> bool:
    """同排支出、预算、余量只有能合成同一笔日元时才用日元。

    没设预算时，支出自己折成日元即可。设了预算但牌价盖不住其中的币，三个数都退回原币，
    不能一边报折算后的日元支出、一边把余量按币种分开。
    """
    if not folded:
        return False
    if not budget:
        return True
    return set(budget_shown) == {"JPY"}


def _align_budget(
    budget: dict[str, float],
    spent: dict[str, float],
    *,
    folded: bool,
    month_jpy: float | None,
    quote: fx.FxQuote | None,
) -> tuple[float | None, dict[str, float], float | None, dict[str, float]]:
    """预算余量和本月支出用同一把尺子。

    支出已经是日元（本来就是，或外币已经按牌价折过），并且预算也能用同一张牌价折成日元时，
    余量 = 日元预算 − 日元支出，三个数都是日元，加起来对得上。
    本月只有日元支出、预算是外币时，只要这张牌价盖得住预算币种，也走这一条。
    不能因为支出没有发生外币折算，就把外币预算原样留下。
    折不了就按币种各算各的：每种预算只扣同币种支出。
    这时调用方必须让同排支出也退回原币，不能继续用传入的日元支出。
    """
    if not budget:
        return 0.0, {}, None, {}

    per_remaining: dict[str, float] = {}
    for cur, limit in budget.items():
        if limit > 0:
            per_remaining[cur] = round(limit - spent.get(cur, 0.0), 2)
    per_remaining = _ordered_money(per_remaining)

    spend_jpy = month_jpy if folded and month_jpy is not None else None
    if (
        spend_jpy is None
        and quote is not None
        and not fx.foreign_currencies(spent)
        and fx.foreign_currencies(budget)
    ):
        # 支出没有外币，本身就是日元。预算那边的外币有牌价时，用这笔日元去扣。
        spend_jpy = _single_currency_total(spent)
    if spend_jpy is not None and quote is not None:
        budget_jpy = fx.fold_to_jpy(budget, quote)
        if budget_jpy is not None:
            remaining = round(budget_jpy - spend_jpy, 2)
            shown_budget = {"JPY": budget_jpy} if budget_jpy else {}
            return budget_jpy, shown_budget, remaining, {"JPY": remaining}

    total = _single_currency_total(budget)
    rem = _single_currency_total(per_remaining) if per_remaining else None
    return total, budget, rem, _prune_money(per_remaining)


def _resolve_ledger_quote(foreign: list[str], quote: Any, now: datetime) -> fx.FxQuote | None:
    """页面打开不等外部汇率。手头的牌价够用就折；不够就这一次按币种分开，并让后台去取下一回用。

    新鲜缓存没有时，内存里过期的成功牌价继续用。失败冷却中才标成 stale。
    库里的上一份牌价由调用方先放进内存。
    """
    if not foreign:
        return None
    if quote is _QUOTE_UNSET:
        cached = fx.cached_quote(now)
        if _quote_covers(cached, foreign):
            return cached
        stale = fx.cached_quote(now, allow_stale=True)
        if _quote_covers(stale, foreign):
            fx.schedule_refresh(now)
            return stale
        fx.schedule_refresh(now)
        return None
    if isinstance(quote, fx.FxQuote) and _quote_covers(quote, foreign):
        return quote
    return None


# ---------- 1. 双轨财务象限（死守个人 / 煤炉公司物理隔离） ----------


async def _build_personal_finance(
    conn: asyncpg.Connection,
    sealer: Sealer,
    today_d: date,
    *,
    owner: str = "个人",
    books: tuple[str, ...] | None = None,
    quote: Any = _QUOTE_UNSET,
    now: datetime | None = None,
    sub_pack: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """按账本聚合流水：个人 = 「个人收支」这本账（代购不算你的支出），公司 = 合伙卡牌 + 自营生意；
    也可以用 books 只看其中一本。疑似重复（dup_of）和退货不计入（void_reason）的都不算；几本账绝不混算。
    预算和固定订阅仍按 owner（个人 / 公司）取。

    本月支出、分类构成、近 30 日按手头的公开中间价折成日元合计。
    折成日元时，月度预算和余量用同一张牌价、同一笔日元总支出，支出加余量等于预算。
    要哪张牌价，看支出、预算、订阅里实际出现的外币，不只看支出和订阅。
    本月只有日元支出时，预算里的外币只要有牌价，也折成日元再扣这笔支出。
    预算里有这张牌价盖不住的币时，同排支出、预算、余量一起退回原币；分类和近 30 日仍按支出币种折。
    取失败，或支出用到的币种没有牌价，支出和预算余量都退回按币种分开，不把 298 人民币当成 298 日元。
    写了下次扣款日的固定订阅，有牌价时折成已排期日元合计；牌价不够仍按原币分行。
    没写下次扣款日的在订项不进这笔合计，另列原币金额。订阅折成了日元，不代表本月支出也折成了日元。
    支出币种和预算对不上、又没折进日元时，不给一个能被当成日元余量的数。
    页面路径只读缓存，不等那次最多 4 秒的外部取数。
    """
    owner = "公司" if str(owner or "").strip() == "公司" else "个人"
    if books is None:
        books = ("合伙卡牌", "自营生意") if owner == "公司" else ("个人收支",)
    book_list = list(books)
    ref_kind = (
        _BOOK_SHEET_KIND.get(books[0], "personal_finance") if len(books) == 1 and books[0] != "个人收支"
        else ("company_finance" if owner == "公司" else "personal_finance")
    )
    month_start = today_d.replace(day=1)
    start_30d = today_d - timedelta(days=29)

    spent_bag: dict[str, float] = {}
    for r in await conn.fetch(
        """SELECT COALESCE(NULLIF(currency, ''), 'JPY') AS currency,
                  COALESCE(SUM(amount), 0) AS total
           FROM transactions
           WHERE book = ANY($1::text[])
             AND dup_of IS NULL
             AND void_reason = ''
             AND direction = '支出'
             AND on_date BETWEEN $2 AND $3
           GROUP BY 1""",
        book_list,
        month_start,
        today_d,
    ):
        _add_money(spent_bag, r["currency"], float(r["total"] or 0.0))
    spent = _prune_money(spent_bag)

    budget_bag: dict[str, float] = {}
    for r in await conn.fetch(
        """SELECT COALESCE(NULLIF(currency, ''), 'JPY') AS currency,
                  COALESCE(SUM(monthly_limit), 0) AS total
           FROM budgets
           WHERE owner = $1
           GROUP BY 1""",
        owner,
    ):
        _add_money(budget_bag, r["currency"], float(r["total"] or 0.0))
    budget = _prune_money(budget_bag)

    # 固定订阅：统一走全站单一真源 subscriptions.subscriptions()（含手记 + 邮箱自动识别，已处理 replaces_key 覆盖、静音与停订）。
    # 只有写了下次扣款日的活跃项才进已排期合计；没写日期的留原币归入 undated_subscriptions，不折进这一笔。
    resolved_sub_pack = sub_pack if sub_pack is not None else await _subscriptions.subscriptions(conn, today_d)
    subs_bag: dict[str, float] = {}
    subscriptions: list[dict[str, Any]] = []
    undated_subscriptions: list[dict[str, Any]] = []
    for s in resolved_sub_pack.get("subscriptions") or []:
        if s.get("lapsed"):
            continue
        s_owner = "公司" if str(s.get("owner") or "").strip() == "公司" else "个人"
        if s_owner != owner:
            continue
        amt = float(s.get("amount") or 0.0)
        cur = _currency_code(s.get("currency"))
        period = str(s.get("period") or "none")
        monthly_raw = s.get("monthly")
        monthly = round(float(monthly_raw), 2) if monthly_raw is not None else None
        nxt = s.get("next_renewal") or None
        is_manual = bool(s.get("manual"))
        manual_id = int(s["manual_id"]) if s.get("manual_id") is not None else None
        item = {
            "id": manual_id,
            "sub_key": str(s.get("sub_key") or ""),
            "source": "manual" if is_manual else "mail",
            "manual": is_manual,
            "kind": str(s.get("kind") or "fixed"),
            "category": str(s.get("category") or "通讯订阅"),
            "book": str(s.get("book") or ("合伙卡牌" if s_owner == "公司" else "个人收支")),
            "installment_current": s.get("installment_current"),
            "installment_total": s.get("installment_total"),
            "latest_mail_id": str(s.get("latest_mail_id") or ""),
            "bank_notice": s.get("bank_notice"),
            "service": str(s.get("merchant") or ""),
            "plan": str(s.get("product") or ""),
            "amount": amt,
            "currency": cur,
            "period": period,
            "monthly": monthly,
            "monthly_jpy": monthly if (cur == "JPY" and monthly is not None and nxt) else None,
            "next_renewal": nxt,
            "estimated": bool(s.get("estimated")),
            "last_charged": s.get("last_charged"),
            "via_store": str(s.get("via_store") or ""),
            "account": str(s.get("account") or ""),
            "replaces_key": str(s.get("replaces_key") or ""),
        }
        subscriptions.append(item)
        if nxt:
            if monthly:
                _add_money(subs_bag, cur, monthly)
        else:
            undated_subscriptions.append({
                "service": item["service"],
                "plan": item["plan"],
                "amount": amt,
                "currency": cur,
                "period": period,
                "monthly": monthly,
                "source": item["source"],
                "sub_key": item["sub_key"],
                "manual_id": manual_id,
            })
    subs = _prune_money(subs_bag)

    # 近 30 天每日支出。能折成日元时，折线和读数都用当天的日元合计。
    daily_rows = await conn.fetch(
        """SELECT on_date,
                  COALESCE(NULLIF(currency, ''), 'JPY') AS currency,
                  COALESCE(SUM(amount), 0) AS day_sum,
                  count(*) AS cnt
           FROM transactions
           WHERE book = ANY($1::text[])
             AND dup_of IS NULL
             AND void_reason = ''
             AND direction = '支出'
             AND on_date BETWEEN $2 AND $3
           GROUP BY on_date, 2
           ORDER BY on_date ASC""",
        book_list,
        start_30d,
        today_d,
    )
    by_day: dict[date, dict[str, float]] = {}
    by_day_cnt: dict[date, int] = {}
    present: set[str] = set()
    for r in daily_rows:
        amt = round(float(r["day_sum"] or 0.0), 2)
        if abs(amt) < 1e-9:
            continue
        cur = _currency_code(r["currency"])
        slot = by_day.setdefault(r["on_date"], {})
        _add_money(slot, cur, amt)
        by_day_cnt[r["on_date"]] = by_day_cnt.get(r["on_date"], 0) + int(r["cnt"] or 0)
        present.add(cur)

    cat_rows = await conn.fetch(
        """SELECT COALESCE(NULLIF(category, ''), '其他') AS cat,
                  COALESCE(NULLIF(currency, ''), 'JPY') AS currency,
                  COALESCE(SUM(amount), 0) AS cat_sum
           FROM transactions
           WHERE book = ANY($1::text[])
             AND dup_of IS NULL
             AND void_reason = ''
             AND direction = '支出'
             AND on_date BETWEEN $2 AND $3
           GROUP BY 1, 2""",
        book_list,
        month_start,
        today_d,
    )
    moment = now if (now is not None and now.tzinfo) else (
        now.replace(tzinfo=timezone.utc) if now is not None else datetime.now(timezone.utc)
    )
    foreign = fx.foreign_currencies(spent, *by_day.values())
    budget_foreign = fx.foreign_currencies(budget)
    if quote is _QUOTE_UNSET and (foreign or budget_foreign or fx.foreign_currencies(subs)):
        await fx.hydrate_persisted()
    resolved = _resolve_ledger_quote(foreign, quote, moment)
    if not budget_foreign:
        budget_quote: fx.FxQuote | None = resolved
    elif _quote_covers(resolved, budget_foreign):
        budget_quote = resolved
    else:
        # 支出没有外币时 resolved 是空的，预算币种仍要单独去对牌价。
        budget_quote = _resolve_ledger_quote(
            budget_foreign, quote if quote is not _QUOTE_UNSET else _QUOTE_UNSET, moment,
        )
    month_jpy = fx.fold_to_jpy(spent, resolved) if resolved is not None else None
    folded = month_jpy is not None and bool(foreign)
    yen_categories = _categories_in_yen(cat_rows, resolved, month_jpy) if folded else None
    if yen_categories is None:
        folded = False
        month_jpy = None
    days_axis = [start_30d + timedelta(days=i) for i in range(30)]
    if folded:
        raw_amounts = []
        for d in days_axis:
            yen = fx.fold_to_jpy(by_day.get(d, {}), resolved)
            if yen is None:
                folded = False
                month_jpy = None
                yen_categories = None
                break
            raw_amounts.append(yen)
    if not folded:
        chart_cur = _chart_currency(present)
        raw_amounts = [
            round(by_day.get(d, {}).get(chart_cur, 0.0), 2) if chart_cur else 0.0
            for d in days_axis
        ]
    ma7_list = _moving_avg(raw_amounts, 7)
    daily_series: list[dict[str, Any]] = []
    for d, amt, ma in zip(days_axis, raw_amounts, ma7_list):
        shown = ({"JPY": amt} if amt else {}) if folded else _prune_money(by_day.get(d, {}))
        cnt = by_day_cnt.get(d, 0)
        d_iso = d.isoformat()
        money = format_money_phrase(shown)
        daily_series.append({
            "date": d_iso,
            "amount": amt,
            "amounts": shown,
            "ma7": ma,
            "count": cnt,
            "label": f"{d.strftime('%m/%d')} · {money}" + (f"（{cnt}笔）" if cnt else ""),
            "ref": {"kind": ref_kind, "id": d_iso},
        })

    if folded and yen_categories is not None:
        categories = yen_categories
    else:
        categories = []
        for r in cat_rows:
            c_name = str(r["cat"] or "其他")
            cur = _currency_code(r["currency"])
            c_amt = round(float(r["cat_sum"] or 0.0), 2)
            if abs(c_amt) < 1e-9:
                continue
            denom = spent.get(cur, 0.0)
            categories.append({
                "name": c_name,
                "currency": cur,
                "amount": c_amt,
                "ratio": round(c_amt / denom, 4) if denom > 0 else 0.0,
                "ref": {"kind": ref_kind, "id": f"category:{c_name}"},
            })
        categories.sort(key=lambda c: (
            _CURRENCY_ORDER.index(c["currency"]) if c["currency"] in _CURRENCY_ORDER else len(_CURRENCY_ORDER),
            -c["amount"],
            c["name"],
        ))

    # 订阅单独折：牌价够就折成日元合计；不够仍按原币分行。不拿订阅缺的币挡住支出折算。
    sub_foreign = fx.foreign_currencies(subs)
    sub_quote = resolved if _quote_covers(resolved, sub_foreign) else _resolve_ledger_quote(
        sub_foreign, quote if quote is not _QUOTE_UNSET else _QUOTE_UNSET, moment
    )
    subs_jpy = fx.fold_to_jpy(subs, sub_quote) if sub_quote is not None else None
    subs_folded = subs_jpy is not None and bool(sub_foreign)
    if not sub_foreign:
        subs_jpy = _single_currency_total(subs)
        subs_folded = False
    if subs_folded and sub_quote is not None:
        for item in subscriptions:
            # 没写下次扣款日的不折进已排期日元，原币留在 undated_subscriptions。
            if item["next_renewal"] and item["monthly_jpy"] is None and item["monthly"]:
                yen = fx.fold_to_jpy({item["currency"]: item["monthly"]}, sub_quote)
                item["monthly_jpy"] = yen
    budget_total, budget_shown, budget_remaining, remaining_shown = _align_budget(
        budget,
        spent,
        folded=folded,
        month_jpy=month_jpy,
        quote=budget_quote,
    )
    # 预算折不成同一笔日元时，同排不再报折算支出。分类和近 30 日仍用上面的 folded。
    # 支出本来就是日元、预算外币折成了日元时，folded 仍是假，这一排也要算成日元。
    headline_yen = _row_uses_yen(folded, budget, budget_shown) or (
        bool(budget_foreign) and set(budget_shown) == {"JPY"}
    )
    # 说明里只列这一次实际折进日元的外币；有外币却一个都没折成时，仍要写「取不到、按币种分开」。
    # 预算币种折进去了也要写上。一个都没折成时，需求里仍带着预算币种，下一回才取得回牌价。
    noted: list[str] = []
    if folded:
        noted.extend(foreign)
    if budget_foreign and set(budget_shown) == {"JPY"}:
        for code in budget_foreign:
            if code not in noted:
                noted.append(code)
    if subs_folded:
        for code in sub_foreign:
            if code not in noted:
                noted.append(code)
    refreshing = bool(
        quote is _QUOTE_UNSET
        and fx.refresh_in_flight()
        and not fx.in_fail_cooldown(moment)
    )
    status_quote = None
    if noted:
        for cand in (resolved, budget_quote, sub_quote):
            if cand is not None and all(code in cand.rates_to_jpy for code in noted):
                status_quote = cand
                break
        status = fx.fx_status(noted, status_quote, now=moment, loading=refreshing and status_quote is None)
    elif foreign or sub_foreign or budget_foreign:
        needed = list(dict.fromkeys([*foreign, *sub_foreign, *budget_foreign]))
        status = fx.fx_status(needed, None, now=moment, loading=refreshing)
    else:
        status = fx.fx_status([], None, now=moment)
    sole_currency = next(iter(spent)) if len(spent) == 1 else ("JPY" if not spent else None)
    # 本月支出自己的标记。fx.ok 可以只来自成功折算的订阅，不能拿来当「支出已是日元」。
    # folded 表示支出币种折成了；headline_yen 才表示这一排的数字是日元。预算缺牌价时两者会分开。
    spent_foreign = [code for code in spent if code != "JPY"]
    month_spent_in_jpy = (not spent_foreign) or folded
    if headline_yen:
        # 纯日元支出没有走过外币折算，month_jpy 是空的，合计就是这笔日元本身。
        month_spent_value: float | None = month_jpy if month_jpy is not None else _single_currency_total(spent)
    elif not spent_foreign:
        month_spent_value = _single_currency_total(spent)
    else:
        month_spent_value = None
    spend_codes = set(spent)
    if (
        not month_spent_in_jpy
        and remaining_shown
        and spend_codes
        and spend_codes.isdisjoint(remaining_shown)
    ):
        # 支出币种和预算对不上，又没折进日元：不给一个能被当成日元余量的数。
        budget_remaining_value = None
    else:
        budget_remaining_value = budget_remaining
    if month_spent_in_jpy:
        expense_note = ""
    else:
        names = "、".join(_CURRENCY_NAMES.get(code, code) for code in spent_foreign)
        expense_note = f"{names}支出尚未折算，没有算进日元预算"
    return {
        "owner": owner,
        "currency": "JPY" if headline_yen else sole_currency,
        "month_spent": month_spent_value,
        # 只表示这一排的 month_spent 是折出来的日元。订阅折成了、支出没折成时为假，
        # 不能拿全局 fx.ok 代替：那时候 month_spent 仍是原币金额或空。
        "month_spent_folded": headline_yen,
        "month_spent_in_jpy": month_spent_in_jpy,
        "expense_note": expense_note,
        "month_spent_by_currency": spent,
        "budget_total": budget_total if budget else 0.0,
        "budget_by_currency": budget_shown,
        "budget_remaining": budget_remaining_value,
        "budget_remaining_by_currency": remaining_shown,
        "upcoming_subscriptions_total": (subs_jpy if (subs_folded or not sub_foreign) else None),
        "subscriptions_jpy": (subs_jpy if (subs_folded or not sub_foreign) else None),
        "upcoming_subscriptions_by_currency": ({"JPY": subs_jpy} if subs_folded and subs_jpy is not None else subs),
        "undated_subscriptions": undated_subscriptions,
        "subscriptions": subscriptions,
        "daily_series": daily_series,
        "categories": categories,
        "recent_items": await _build_recent_tx_items(
            conn,
            sealer,
            book_list,
            "company_finance" if owner == "公司" else "personal_finance",
            expenses_only=True,
        ),
        "fx": status,
        "books": book_list,
        "note": (
            "仅计公司经营流水 · 与个人生活账分轨"
            if owner == "公司"
            else "只算个人收支这本账 · 代购和煤炉生意另算 · 退货的不算"
        ),
    }


async def _build_daigou_book(conn: asyncpg.Connection, today_d: date) -> dict[str, Any]:
    """代购这本账：替别人垫出去多少、收回多少、还差多少（不分时段），和最近的几笔。
    垫钱多记成「转账」或「支出」，对方还钱记「收入」。不算进你自己的收支。"""
    month_start = today_d.replace(day=1)
    sums = await conn.fetch(
        """SELECT COALESCE(NULLIF(currency, ''), 'JPY') AS currency,
                  COALESCE(SUM(amount) FILTER (WHERE direction IN ('支出', '转账')), 0) AS paid,
                  COALESCE(SUM(amount) FILTER (WHERE direction = '收入'), 0) AS back,
                  COALESCE(SUM(amount) FILTER (WHERE direction IN ('支出', '转账') AND on_date >= $1), 0) AS paid_month,
                  count(*) AS cnt
           FROM transactions
           WHERE book = '代购' AND dup_of IS NULL AND void_reason = ''
           GROUP BY 1""",
        month_start,
    )
    paid: dict[str, float] = {}
    back: dict[str, float] = {}
    outstanding: dict[str, float] = {}
    paid_month: dict[str, float] = {}
    count = 0
    for r in sums:
        cur = _currency_code(r["currency"])
        _add_money(paid, cur, float(r["paid"] or 0))
        _add_money(back, cur, float(r["back"] or 0))
        _add_money(outstanding, cur, float(r["paid"] or 0) - float(r["back"] or 0))
        _add_money(paid_month, cur, float(r["paid_month"] or 0))
        count += int(r["cnt"] or 0)
    rows = await conn.fetch(
        """SELECT t.id, t.on_date, t.direction, t.amount, t.currency, t.merchant, p.name AS person
           FROM transactions t LEFT JOIN people p ON p.id = t.person_id
           WHERE t.book = '代购' AND t.dup_of IS NULL AND t.void_reason = ''
           ORDER BY t.on_date DESC, t.id DESC LIMIT 20""")
    items = [{
        "id": int(r["id"]),
        "date": r["on_date"].isoformat() if r["on_date"] else None,
        "direction": r["direction"],
        "amount": float(r["amount"] or 0),
        "currency": _currency_code(r["currency"]),
        "merchant": r["merchant"] or "",
        "person": r["person"] or "",
        "ref": {"kind": "book_daigou", "id": str(r["id"])},
    } for r in rows]
    return {
        "book": "代购",
        "count": count,
        "paid_by_currency": _prune_money(paid),
        "back_by_currency": _prune_money(back),
        "outstanding_by_currency": _prune_money(outstanding),
        "paid_month_by_currency": _prune_money(paid_month),
        "items": items,
        "note": "替别人垫的钱 · 不算你的收支 · 对方还钱记一笔代购收入就会扣掉",
    }


def _book_gaps(summary: dict[str, Any], membership: str) -> list[str]:
    """这本账自己的缺口：缺成本的只数这本的；看不出卡还是谷子、拿不准的支出、还没结算明细、Yahoo 在途是整店的，放在合伙那本说。"""
    mine = summary.get("mine") or {}
    part = mine.get("shared_half" if membership == "shared" else "own") or {}
    gaps: list[str] = []
    if part.get("cost_missing"):
        gaps.append(f"{part['cost_missing']} 笔没登记进货成本，先按 0 算，补上以后利润会变少")
    if membership == "shared":
        unassigned = (mine.get("unassigned") or {}).get("orders") or 0
        if unassigned:
            gaps.append(f"{unassigned} 笔卖出的看不出是卡牌还是周边，两边都没算")
        if summary.get("guess_spend"):
            gaps.append(f"{summary['guess_spend']} 笔支出拿不准是合伙还是自营，先算在合伙里")
        if summary.get("net_missing"):
            gaps.append(f"{summary['net_missing']} 笔还没取到平台结算明细，先按售价算")
        yp = summary.get("yahoo_pending") or {}
        if yp.get("orders"):
            gaps.append(f"Yahoo!フリマ 有 {yp['orders']} 笔在等买家确认收货")
    return gaps


def _open_tx_note(sealer: Any, raw: Any) -> str:
    text = str(raw or "").strip()
    if not text:
        return ""
    if text.startswith("enc:v1:"):
        if sealer is None or not getattr(sealer, "ready", False):
            return ""
        try:
            return str(sealer.open(text) or "").strip()
        except Exception:
            return ""
    return text


async def _build_recent_tx_items(
    conn: asyncpg.Connection,
    sealer: Any,
    books: list[str],
    ref_kind: str,
    *,
    limit: int = 25,
    expenses_only: bool = False,
) -> list[dict[str, Any]]:
    """近期有效收支明细（按日期和流水号倒序），供空间页直接查看与点击修改。"""
    dir_clause = "AND direction = '支出'" if expenses_only else ""
    rows = await conn.fetch(
        f"""SELECT id, on_date, direction, amount, currency, category, merchant, note, book, book_by, void_reason
           FROM transactions
           WHERE book = ANY($1::text[]) AND dup_of IS NULL AND void_reason = '' {dir_clause}
           ORDER BY on_date DESC, id DESC
           LIMIT $2""",
        list(books),
        int(limit),
    )
    items: list[dict[str, Any]] = []
    default_book = books[0] if books else "个人收支"
    for r in rows:
        d = r if isinstance(r, dict) else dict(r)
        tx_id = d.get("id")
        on_date = d.get("on_date")
        note = _open_tx_note(sealer, d.get("note"))
        items.append({
            "id": str(tx_id) if tx_id is not None else "",
            "ref": {"kind": ref_kind, "id": str(tx_id)} if tx_id is not None else None,
            "on_date": on_date.isoformat() if hasattr(on_date, "isoformat") else str(on_date or ""),
            "direction": str(d.get("direction") or "支出"),
            "amount": float(d.get("amount") or 0.0),
            "currency": _currency_code(d.get("currency")),
            "category": str(d.get("category") or "其他"),
            "merchant": str(d.get("merchant") or ""),
            "note": note[:80],
            "book": str(d.get("book") or default_book),
            "book_by": str(d.get("book_by") or ""),
            "void_reason": str(d.get("void_reason") or ""),
        })
    return items


async def _build_business_book(
    conn: asyncpg.Connection,
    today_d: date,
    book: str,
    summary: dict[str, Any],
    *,
    sealer: Any = None,
) -> dict[str, Any]:
    """合伙卡牌或自营生意这本账近 30 天：你的利润、实收、这本账里的支出，每日实收，支出去向，拿不准的几笔。
    利润和实收来自 shop.digest（summary 是同一时段算好的）：合伙的利润已经是你的一半，实收是两人合计。"""
    start_30d = today_d - timedelta(days=29)
    membership = "shared" if book == "合伙卡牌" else "own"
    mine = (summary or {}).get("mine") or {}
    part = mine.get("shared_half" if membership == "shared" else "own") or {}
    rev_rows = await shop.receipts_by_day(conn, membership, start_30d, today_d)
    rev_by_day = {r["sold_on"]: (float(r["rev"] or 0), int(r["cnt"] or 0)) for r in rev_rows}
    received = round(sum(v[0] for v in rev_by_day.values()), 2)
    orders = sum(v[1] for v in rev_by_day.values())
    sheet_kind = _BOOK_SHEET_KIND[book]
    series = []
    for i in range(30):
        d = start_30d + timedelta(days=i)
        rev, cnt = rev_by_day.get(d, (0.0, 0))
        series.append({
            "date": d.isoformat(),
            "revenue": round(rev, 2),
            "count": cnt,
            "label": f"{d.strftime('%m/%d')} · 实收 ¥{rev:,.0f}" + (f" · {cnt} 单" if cnt else ""),
            "ref": {"kind": sheet_kind, "id": d.isoformat()},
        })
    cat_rows = await conn.fetch(
        """SELECT COALESCE(NULLIF(category, ''), '其他') AS cat, COALESCE(SUM(amount), 0) AS total, count(*) AS cnt
           FROM transactions
           WHERE book = $1 AND dup_of IS NULL AND void_reason = '' AND direction = '支出' AND currency = 'JPY'
             AND on_date BETWEEN $2 AND $3
           GROUP BY 1 ORDER BY 2 DESC""",
        book, start_30d, today_d,
    )
    mail_refund_jpy = float(await conn.fetchval(
        """SELECT COALESCE(SUM(amount), 0) FROM transactions
           WHERE book = $1 AND dup_of IS NULL AND void_reason = '' AND direction = '收入' AND source = 'mail' AND currency = 'JPY'
             AND on_date BETWEEN $2 AND $3""",
        book, start_30d, today_d,
    ) or 0.0)
    non_jpy_rows = await conn.fetch(
        """SELECT currency, COALESCE(SUM(amount), 0) AS total, count(*) AS cnt
           FROM transactions
           WHERE book = $1 AND dup_of IS NULL AND void_reason = '' AND direction = '支出' AND currency <> 'JPY'
             AND on_date BETWEEN $2 AND $3
           GROUP BY currency ORDER BY currency""",
        book, start_30d, today_d,
    )
    gross_spent = round(sum(float(r["total"] or 0) for r in cat_rows), 2)
    spent = round(max(0.0, gross_spent - mail_refund_jpy), 2)
    categories = [{
        "name": r["cat"],
        "currency": "JPY",
        "amount": round(float(r["total"] or 0), 2),
        "count": int(r["cnt"] or 0),
        "ratio": round(float(r["total"] or 0) / gross_spent, 4) if gross_spent else 0.0,
        "ref": {"kind": sheet_kind, "id": f"category:{r['cat']}"},
    } for r in cat_rows]
    unsure = int(await conn.fetchval(
        """SELECT count(*) FROM transactions
           WHERE book = $1 AND book_by = 'guess' AND dup_of IS NULL AND void_reason = ''""", book) or 0)
    book_gaps = _book_gaps(summary or {}, membership)
    if non_jpy_rows:
        non_jpy_bag = {str(r["currency"] or ""): float(r["total"] or 0.0) for r in non_jpy_rows}
        non_jpy_cnt = sum(int(r["cnt"] or 0) for r in non_jpy_rows)
        phrase = format_money_phrase(non_jpy_bag)
        gap_msg = f"另有 {non_jpy_cnt} 笔非日元支出（{phrase}）未折算进日元汇总"
        if gap_msg not in book_gaps:
            book_gaps.append(gap_msg)
    return {
        "book": book,
        "currency": "JPY",
        "profit_jpy": part.get("profit_jpy", 0),
        "received_30d": received,
        "orders_30d": orders,
        "spent_30d": spent,
        "cost_missing": part.get("cost_missing", 0),
        "series": series,
        "categories": categories,
        "recent_items": await _build_recent_tx_items(conn, sealer, [book], sheet_kind),
        "unsure_count": unsure,
        "unsure_ref": {"kind": sheet_kind, "id": "guess"},
        "gaps": book_gaps,
        "note": ("和合伙人一起做的卡牌 · 利润是你的一半" if book == "合伙卡牌"
                 else "自己进货卖的周边和其他东西 · 利润全算你的"),
    }


async def _build_mercari_studio(conn: asyncpg.Connection, today_d: date) -> dict[str, Any]:
    """独立聚合煤炉/二手平台在途单（`escrow_orders`）与公司流水（`owner = '公司' AND dup_of IS NULL`）。
    主统计严格按日元（`currency = 'JPY'`）汇总，非日元单独在 `non_jpy` 列出，杜绝跨币种 1:1 混加；
    已结算订单按订单身份（`ext_id` / `item_id`）去重，杜绝跨日结算被 `transactions` 与 `escrow_orders` 双重计入。"""
    start_30d = today_d - timedelta(days=29)

    # 1. 在途与已结算订单漏斗（严格限定 owner = '公司' 且主汇总仅计 JPY）
    escrow_rows = await conn.fetch(
        """SELECT stage,
                  count(*) AS cnt,
                  COALESCE(SUM(COALESCE(est_net_amount, gross_amount)), 0) AS net_sum,
                  COALESCE(SUM(gross_amount), 0) AS gross_sum
           FROM escrow_orders
           WHERE owner = '公司'
             AND currency = 'JPY'
             AND stage <> 'cancelled'
           GROUP BY stage"""
    )
    stage_map = {
        r["stage"]: {
            "count": int(r["cnt"] or 0),
            "net": round(float(r["net_sum"] or 0.0), 2),
            "gross": round(float(r["gross_sum"] or 0.0), 2),
        }
        for r in escrow_rows
    }

    non_jpy_escrow_rows = await conn.fetch(
        """SELECT currency,
                  count(*) AS cnt,
                  COALESCE(SUM(COALESCE(est_net_amount, gross_amount)), 0) AS net_sum
           FROM escrow_orders
           WHERE owner = '公司'
             AND currency <> 'JPY'
             AND stage IN ('awaiting_payment', 'awaiting_shipment', 'awaiting_settlement')
           GROUP BY currency
           ORDER BY currency"""
    )

    in_transit_stages = ("awaiting_payment", "awaiting_shipment", "awaiting_settlement")
    in_transit_total = round(sum(stage_map.get(st, {}).get("net", 0.0) for st in in_transit_stages), 2)

    funnel: list[dict[str, Any]] = []
    for st_key, st_label in ESCROW_STAGE_LABELS:
        info = stage_map.get(st_key, {"count": 0, "net": 0.0, "gross": 0.0})
        funnel.append({
            "stage": st_key,
            "label": st_label,
            "count": info["count"],
            "amount": info["net"],
            "gross_amount": info["gross"],
            "ref": {"kind": "mercari", "id": f"stage:{st_key}"},
        })

    # 2. 近 30 天公司已结算收支流水（严格限定 owner = '公司' AND currency = 'JPY' AND dup_of IS NULL）
    comp_daily_rows = await conn.fetch(
        """SELECT on_date,
                  COALESCE(SUM(amount) FILTER (WHERE direction = '收入'), 0) AS rev,
                  COALESCE(SUM(amount) FILTER (WHERE direction = '支出'), 0) AS cost,
                  count(*) FILTER (WHERE direction = '收入') AS rev_cnt,
                  count(*) AS total_cnt
           FROM transactions
           WHERE owner = '公司'
             AND currency = 'JPY'
             AND dup_of IS NULL
             AND void_reason = ''
             AND on_date BETWEEN $1 AND $2
           GROUP BY on_date
           ORDER BY on_date ASC""",
        start_30d,
        today_d,
    )
    comp_by_day = {
        r["on_date"]: (
            float(r["rev"] or 0.0),
            float(r["cost"] or 0.0),
            int(r["rev_cnt"] or 0),
            int(r["total_cnt"] or 0),
        )
        for r in comp_daily_rows
    }

    non_jpy_tx_rows = await conn.fetch(
        """SELECT currency,
                  COALESCE(SUM(amount) FILTER (WHERE direction = '收入'), 0) AS rev,
                  COALESCE(SUM(amount) FILTER (WHERE direction = '支出'), 0) AS cost,
                  count(*) FILTER (WHERE direction = '收入') AS rev_cnt,
                  count(*) FILTER (WHERE direction = '支出') AS cost_cnt
           FROM transactions
           WHERE owner = '公司'
             AND currency <> 'JPY'
             AND dup_of IS NULL
             AND void_reason = ''
             AND on_date BETWEEN $1 AND $2
           GROUP BY currency
           ORDER BY currency""",
        start_30d,
        today_d,
    )

    # 仅补充「已在 escrow_orders 标为 settled、但尚未在任何日期落入公司收入 transactions」的订单（按订单 ext_id / item_id 身份去重）
    settled_escrow_rows = await conn.fetch(
        """SELECT e.ordered_on,
                  count(*) AS cnt,
                  COALESCE(SUM(COALESCE(e.est_net_amount, e.gross_amount)), 0) AS net_sum,
                  COALESCE(SUM(e.gross_amount), 0) AS gross_sum
           FROM escrow_orders e
           WHERE e.owner = '公司'
             AND e.currency = 'JPY'
             AND e.stage = 'settled'
             AND e.ordered_on BETWEEN $1 AND $2
             AND NOT EXISTS (
                 SELECT 1 FROM transactions t
                 WHERE t.owner = '公司'
                   AND t.dup_of IS NULL
                   AND t.void_reason = ''
                   AND t.direction = '收入'
                   AND t.ext_id <> ''
                   AND (
                       t.ext_id = e.ext_id
                       OR (e.item_id <> '' AND t.ext_id = ('mrm:item:' || e.item_id))
                   )
             )
           GROUP BY e.ordered_on""",
        start_30d,
        today_d,
    )
    escrow_settled_day = {
        r["ordered_on"]: (int(r["cnt"] or 0), float(r["net_sum"] or 0.0), float(r["gross_sum"] or 0.0))
        for r in settled_escrow_rows
    }

    days_axis = [start_30d + timedelta(days=i) for i in range(30)]
    daily_series: list[dict[str, Any]] = []
    tot_rev = 0.0
    tot_cost = 0.0
    settled_tx_cnt = 0
    unmatched_escrow_settled_cnt = 0

    for d in days_axis:
        rev, cost, r_cnt, t_cnt = comp_by_day.get(d, (0.0, 0.0, 0, 0))
        es_cnt, es_net, _ = escrow_settled_day.get(d, (0, 0.0, 0.0))
        eff_rev = rev + es_net
        cnt = r_cnt + es_cnt
        tot_rev += eff_rev
        tot_cost += cost
        settled_tx_cnt += r_cnt
        unmatched_escrow_settled_cnt += es_cnt
        d_iso = d.isoformat()
        daily_series.append({
            "date": d_iso,
            "revenue": round(eff_rev, 2),
            "purchases": round(cost, 2),
            "count": cnt,
            "label": f"{d.strftime('%m/%d')} · 实收 ¥{eff_rev:,.0f}" + (f" · {cnt} 单" if cnt else ""),
            "ref": {"kind": "mercari", "id": d_iso},
        })

    settled_count = settled_tx_cnt + unmatched_escrow_settled_cnt

    # 漏斗最后一格原来只数 escrow_orders 里走过在途再结算的单，和上面「已结算 N 单」对不上；改成同一个口径
    for f in funnel:
        if f["stage"] == "settled":
            f["count"] = settled_count
            f["amount"] = round(tot_rev, 2)
            f["gross_amount"] = round(tot_rev, 2)

    non_jpy: dict[str, dict[str, float]] = {
        "in_transit": {
            str(r["currency"] or ""): round(float(r["net_sum"] or 0.0), 2)
            for r in non_jpy_escrow_rows
            if float(r["net_sum"] or 0.0) > 0
        },
        "received_30d": {
            str(r["currency"] or ""): round(float(r["rev"] or 0.0), 2)
            for r in non_jpy_tx_rows
            if float(r["rev"] or 0.0) > 0
        },
        "purchases_30d": {
            str(r["currency"] or ""): round(float(r["cost"] or 0.0), 2)
            for r in non_jpy_tx_rows
            if float(r["cost"] or 0.0) > 0
        },
    }

    # 2026-11-12 需求：「大部分是我和合伙人的共同商品 然后大部分的成本也还没写进来」。
    # 原来这里把「实收 − 在日本买卡的支出」叫落袋净利、再除出一个净毛利率：共同商品的进货成本（合伙人垫的人民币）
    # 根本没进来，两人怎么分也没算，这两个数都不成立。现在只报实收，成本和归属登记到哪一步照实说（shop.digest）。
    summary = await shop.digest(conn, start_30d, today_d)

    return {
        "track": "mercari_company",
        "currency": "JPY",
        "received_30d": round(tot_rev, 2),
        "purchases_30d": round(tot_cost, 2),
        "in_transit_total": in_transit_total,
        "settled_count": settled_count,
        "daily_series": daily_series,
        "funnel": funnel,
        "non_jpy": non_jpy,
        "shop": summary,
    }


# ---------- 2. 身心与屏幕节律象限 ----------


def classify_app(app_name: str) -> str:
    if not app_name:
        return "rest"
    if _DEEP_APP_RE.search(app_name):
        return "deep_code"
    if _COMMS_APP_RE.search(app_name):
        return "comms"
    if _READ_APP_RE.search(app_name):
        return "reading"
    return "general"


_classify_app = classify_app


# 屏幕时长怎么算（解析摘要、去重、封顶、手机两路怎么取）只在 screen_time 里定（后端规范 4）；这里只管画光谱
_app_minutes = screen_time.app_minutes


def window_start_local(p: dict[str, Any], occurred_at: datetime) -> datetime:
    """这条小时摘要说的是哪个小时（东京时间）。见 screen_time.window_start。"""
    return screen_time.window_start(p, occurred_at, JST)


def spectrum_from_windows(windows: list[tuple[int, dict[str, Any]]], now_hour: int) -> tuple[list[dict[str, Any]], float, dict[str, float]]:
    """把每小时窗口汇成 24 小时光谱。windows 是 [(第几个小时, 摘要)]：可以是 screen_time.ScreenTime.mac_windows
    给的 {minutes, apps}，也可以是采集器原样的摘要（怎么读见 screen_time.mac_payload）。还没到的小时标 future。

    2026-11-12 修：采集器实际上报的是 {active_seconds, afk_seconds, apps: [...]}。原来的代码不认 active_seconds，
    apps 为空时把事件标题（封存的密文）当成应用名、把时长写成固定 15 分钟，于是线上每个小时都是
    「enc:v1:… 15分钟」。"""
    hour_minutes: dict[int, float] = {h: 0.0 for h in range(24)}
    hour_apps: dict[int, dict[str, float]] = {h: {} for h in range(24)}
    app_totals: dict[str, float] = {}
    for hour, p in windows:
        if not (0 <= hour <= 23) or not isinstance(p, dict):
            continue
        mins, named = screen_time.mac_payload(p)
        hour_minutes[hour] = min(60.0, hour_minutes[hour] + mins)
        for n, m in named:
            hour_apps[hour][n] = hour_apps[hour].get(n, 0.0) + m
            app_totals[n] = app_totals.get(n, 0.0) + m

    spectrum: list[dict[str, Any]] = []
    deep_focus_minutes = 0.0
    for h in range(24):
        future = h > now_hour
        mins = 0.0 if future else round(min(60.0, hour_minutes[h]), 1)
        apps_here = hour_apps[h]
        top_app = max(apps_here.items(), key=lambda kv: kv[1])[0] if apps_here and mins > 0 else ""
        if mins <= 0:
            knd = "rest"
        elif top_app:
            knd = _classify_app(top_app)
        else:
            knd = "general"
        if not future:
            deep_focus_minutes += deep_minutes(apps_here, mins)
        if future:
            label = "还没到"
        elif mins <= 0:
            label = "没有屏幕活动"
        elif top_app:
            label = f"{top_app} 等 {mins:.0f} 分钟"
        else:
            label = f"屏幕活跃 {mins:.0f} 分钟"
        spectrum.append({
            "hour": h,
            "minutes": mins,
            "kind": knd,
            "top_app": top_app,
            "label": label,
            "future": future,
            "ref": {"kind": "rhythm", "id": f"hour:{h:02d}"},
        })
    return spectrum, deep_focus_minutes, app_totals


async def _build_rhythm_telemetry(
    conn: asyncpg.Connection,
    sealer: Sealer,
    today_d: date,
    now_dt: datetime,
) -> dict[str, Any]:
    hlth = await domains.health_digest(conn, today_d)
    sleep_info = hlth.get("sleep") or {}
    latest_by_kind = {x["kind"]: x for x in hlth.get("latest") or []}

    def _day_of(entry: dict[str, Any] | None) -> dict[str, Any]:
        """这个数是哪天的：日期、是不是今天、页面上怎么说（今天 / 昨天 / 前天 / 11月12日）。没有数就都是空。
        2026-11-15 前步数取「最近一次有记录的那天」、睡眠缺 7 天均值时取「最近一晚」，都不看日期就标成今天。"""
        try:
            d = date.fromisoformat(str((entry or {}).get("on_date") or ""))
        except ValueError:
            return {"on_date": None, "is_today": None, "day_label": ""}
        return {"on_date": d.isoformat(), "is_today": d == today_d, "day_label": day_label(d, today_d)}

    # 睡眠环（目标 7.5h）：优先读统一生活态的真实跨午夜整觉（纯只读，与脉搏、复盘、日页同源）
    try:
        ls_sleep = await life_state.get_day_sleep(conn, sealer, today_d)
    except Exception:  # noqa: BLE001 — 测试假连接只支持基础查询时安全回落 health_digest
        ls_sleep = {}
    sleep_cur = ls_sleep.get("hours") if (ls_sleep.get("hours") is not None and not ls_sleep.get("is_partial")) else sleep_info.get("avg_7d")
    sleep_scope = "昨晚整觉" if (ls_sleep.get("hours") is not None and not ls_sleep.get("is_partial")) else "近 7 晚平均"
    sleep_day = {"on_date": today_d.isoformat(), "is_today": True, "day_label": "今天"} if sleep_scope == "昨晚整觉" else _day_of(None)
    if sleep_cur is None and "睡眠" in latest_by_kind:
        sleep_cur = latest_by_kind["睡眠"]["value"]
        sleep_day = _day_of(latest_by_kind["睡眠"])
        # 记在今天名下的那一觉就是昨晚睡的；更早的写明是哪天记的
        sleep_scope = "最近一晚" if sleep_day["is_today"] is not False else f"最近一晚（{sleep_day['day_label']}记的）"
    sleep_val = round(float(sleep_cur), 1) if sleep_cur is not None else 0.0
    sleep_target = domains.DAILY_SLEEP_TARGET_HOURS
    sleep_pct = min(100, int(round((sleep_val / sleep_target) * 100))) if sleep_val > 0 else 0

    # 步数/活动环（目标与复盘身心节律统一为 domains.DAILY_STEPS_TARGET = 8,000 步）
    walk_entry = latest_by_kind.get("步数") or latest_by_kind.get("运动")
    walk_day = _day_of(walk_entry)
    walk_val = float(walk_entry["value"]) if walk_entry else 0.0
    walk_unit = str(walk_entry["unit"] or "步") if walk_entry else "步"
    walk_target = float(domains.DAILY_STEPS_TARGET) if walk_unit == "步" else 30.0
    walk_pct = min(100, int(round((walk_val / walk_target) * 100))) if walk_val > 0 else 0

    # 屏幕时长按东京时间 0 点切日，读昨天和今天两天；怎么算（去重、封顶、手机两路怎么取）在 screen_time
    now_local = now_dt.astimezone(JST)
    day_start = now_local.replace(hour=0, minute=0, second=0, microsecond=0)
    day_end = day_start + timedelta(days=1)
    st = await screen_time.load(conn, sealer, day_start - timedelta(days=1), day_end, now=now_dt, tz=JST)
    mac_wins = st.mac_windows(day_start, day_end)
    mac_synced = bool(mac_wins)
    hourly_spectrum, deep_focus_minutes, app_totals = spectrum_from_windows(mac_wins, now_local.hour)

    # 手机的屏幕使用，两路来源：
    # 电脑读的那份（完整，但实测晚 6–17 小时）给昨天一整天和今天已经同步到的部分；
    # 手机自己实时报的（只含自动化里勾选的 App）补在它后面还没同步到的小时。两路都没有就是 None。
    phone: dict[str, Any] | None = None
    phone_last = st.phone_synced_until
    live_info: dict[str, Any] | None = None
    if st.live:
        live = st.live
        since = max(t for t in (phone_last, live["first"]) if t is not None)
        live_info = {"since": since.astimezone(JST).isoformat(), "last": live["last"].astimezone(JST).isoformat(),
                     "now": {"app": live["now"]["app"], "since": live["now"]["since"].astimezone(JST).isoformat()} if live["now"] else None}
    if phone_last is not None or live_info:
        phone = {
            "synced_until": phone_last.astimezone(JST).isoformat() if phone_last is not None else None,   # 电脑那份最新一个小时摘要的结束时刻
            "today": st.phone_day(day_start, day_end),
            "yesterday": st.phone_day(day_start - timedelta(days=1), day_start),
            "live": live_info,
        }

    # 当日无屏幕采集样本时严禁谎报 "0.0 小时"，诚实标记未同步（measured=False / current=None / 未同步）
    apps_known = bool(app_totals)
    if not mac_synced:
        focus_hours: float | None = None
        focus_target = domains.DAILY_DEEP_FOCUS_TARGET_HOURS
        focus_pct = 0
        focus_label = "未同步"
        focus_name = "深度专注"
    elif apps_known:
        focus_hours = round(deep_focus_minutes / 60.0, 1)
        focus_target = domains.DAILY_DEEP_FOCUS_TARGET_HOURS
        focus_pct = min(100, int(round((focus_hours / focus_target) * 100))) if focus_hours > 0 else 0
        focus_label = f"{focus_hours} / {focus_target:g} 小时"
        focus_name = "深度专注"
    else:
        focus_hours = round(sum(x["minutes"] for x in hourly_spectrum) / 60.0, 1)
        focus_target = 8.0
        focus_pct = min(100, int(round((focus_hours / focus_target) * 100))) if focus_hours > 0 else 0
        focus_label = f"{focus_hours} 小时"
        focus_name = "屏幕活跃"

    # 今日总分只纳入今日真实测量值（昨日或更早的旧步数/单晚睡眠不再冒充今日总分）
    today_ring_vals: list[int] = []
    if mac_synced and focus_pct > 0:
        today_ring_vals.append(focus_pct)
    if sleep_pct > 0 and sleep_day["is_today"] is True:
        today_ring_vals.append(sleep_pct)
    if walk_pct > 0 and walk_day["is_today"] is True:
        today_ring_vals.append(walk_pct)
    score_pct = int(round(sum(today_ring_vals) / len(today_ring_vals))) if today_ring_vals else None

    # 2026-11-23 解绑：删除写死假人设模板，观测台如实呈现数字，不拿 if/elif 冒充虹夏说话
    note = ""

    top_apps = [
        {"app": name, "minutes": round(m, 1), "kind": classify_app(name)}
        for name, m in sorted(app_totals.items(), key=lambda kv: -kv[1])[:6]
    ]

    return {
        "score_pct": score_pct,
        "rings": {
            "focus": {
                "measured": mac_synced,
                "current": focus_hours,
                "target": focus_target,
                "pct": focus_pct,
                "label": focus_label,
                "display": focus_label,
                "name": focus_name,
            },
            "sleep": {
                "measured": sleep_val > 0,
                "current": sleep_val,
                "target": sleep_target,
                "pct": sleep_pct,
                "label": f"{sleep_val} / {sleep_target} 小时" if sleep_val > 0 else "待同步",
                "display": f"{sleep_val} / {sleep_target} 小时" if sleep_val > 0 else "待同步",
                "name": "睡眠",
                # 睡得少就照实说：原来只看「数据新不新」，2.4 小时旁边写着「节律平稳」
                "detail": f"{sleep_scope}，偏少" if 0 < sleep_val < 6.0
                else (sleep_scope if sleep_val > 0 else str(sleep_info.get("state") or "unconfigured")),
                **sleep_day,   # on_date / is_today / day_label：取的是「最近一晚」时，那一晚是哪天记的
            },
            "walk": {
                "measured": walk_val > 0,
                "current": round(walk_val, 0),
                "target": walk_target,
                "unit": walk_unit,
                "pct": walk_pct,
                "label": f"{int(walk_val):,} / {int(walk_target):,} {walk_unit}" if walk_val > 0 else "待同步",
                "display": f"{int(walk_val):,} / {int(walk_target):,} {walk_unit}" if walk_val > 0 else "待同步",
                **walk_day,    # 这个步数是哪天的；不是今天的页面要写明，不冒充今天
            },
        },
        "hourly_spectrum": hourly_spectrum,
        "top_apps": top_apps,
        "phone": phone,
        "nijika_note": note,
    }


# ---------- 3. 主线推进脉络象限 ----------

PROJECT_ALIAS_GROUPS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("箱庭", ("箱庭", "人生", "hakoniwa", "alife")),
    ("音栖", ("音栖", "yinqi", "music-ios")),
    ("Mercari补货与经营系统", ("Mercari补货与经营系统", "煤炉管家", "mercari", "煤炉")),
    ("年轮", ("年轮", "nenrin")),
    ("日々", ("日々", "hibi")),
    ("Buyna", ("Buyna", "buyna", "example.com", "example.com")),
    ("中国代行网站", ("中国代行网站", "中国代行")),
    ("抽卡工坊", ("抽卡工坊", "gacha-framework", "gacha", "抽卡游戏")),
    ("日谷自拼盒", ("日谷自拼盒", "rigu-zipinhe", "rigu")),
    ("AstrBot", ("AstrBot", "astrbot", "爱丽丝", "alice")),
    ("卡牌套利", ("卡牌套利", "卡牌套利与价格数据", "ebay")),
    ("Agent中台", ("Agent中台", "agent-autoloop", "autoloop", "中台")),
)

_PULSE_ITEM_CAP = 8
_STALE_DIGEST_RE = re.compile(
    r"没有新进展|无新进展|暂无新进展|停在规划|无新变动|没有新变动|无实质进展|长期未动|暂无进展"
)

_PROJECT_STAGE_STATUS_WORDS: dict[str, str] = {
    "active": "在推进",
    "maintenance": "维护中",      # 年轮里项目的一种状态，原来没对照，页面上直接露出英文
    "paused": "暂缓",
    "done": "已收官",
    "archived": "已归档",
}


def _parse_progress_ts(raw: Any) -> datetime | None:
    if isinstance(raw, datetime):
        return raw if raw.tzinfo else raw.replace(tzinfo=timezone.utc)
    if isinstance(raw, date):
        return datetime(raw.year, raw.month, raw.day, tzinfo=JST)
    s = str(raw or "").strip()
    if not s:
        return None
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", s):
        try:
            d = date.fromisoformat(s)
            return datetime(d.year, d.month, d.day, tzinfo=JST)
        except ValueError:
            return None
    try:
        dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
        return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
    except ValueError:
        return None


def _open_sealed_text(sealer: Any, raw: Any) -> str:
    s = str(raw or "")
    if not s:
        return ""
    if s.startswith("enc:v1:"):
        if sealer is None or not getattr(sealer, "ready", True):
            return ""
        try:
            return str(sealer.open(s) or "")
        except Exception:  # noqa: BLE001
            return ""
    return s


def _relative_update_label(upd: datetime, today_d: date) -> str:
    upd_date = upd.astimezone(JST).date()
    delta = (today_d - upd_date).days
    if delta <= 0:
        return "今天更新"
    if delta == 1:
        return "昨天更新"
    if delta <= 14:
        return f"{delta} 天前更新"
    return f"{upd_date.strftime('%m/%d')} 更新"


def canonical_project_key(raw_name: str | None) -> str:
    s = (raw_name or "").strip()
    if not s:
        return ""
    low = s.lower()
    for canon, aliases in PROJECT_ALIAS_GROUPS:
        if any(low == a.lower() for a in aliases):
            return canon
    return s


def project_aliases_for(raw_name: str | None) -> list[str]:
    s = (raw_name or "").strip()
    if not s:
        return []
    canon = canonical_project_key(s)
    for grp_canon, aliases in PROJECT_ALIAS_GROUPS:
        if canon == grp_canon:
            return list(aliases)
    return [s]


def _machine_spec_summary(detail: dict[str, Any] | None) -> str:
    if not isinstance(detail, dict) or not detail:
        return ""
    parts: list[str] = []
    chip = str(detail.get("chip") or "").strip()
    cpus = detail.get("cpus")
    arch = str(detail.get("arch") or "").strip()
    if chip:
        short_chip = re.sub(r"\s+\d+-Core.*$", "", chip)
        short_chip = short_chip.replace("AMD ", "").replace("Processor", "").strip()
        parts.append(short_chip[:24])
    elif cpus:
        parts.append(f"{arch} {cpus}核".strip() if arch else f"{cpus}核")

    gpus = detail.get("gpus")
    if isinstance(gpus, list) and gpus:
        for g in gpus:
            gs = str(g or "").strip()
            if gs and "Radeon(TM) Graphics" not in gs:
                gs_short = gs.replace("NVIDIA GeForce ", "").strip()
                parts.append(gs_short[:22])
                break

    mem_gb = detail.get("mem_gb")
    if isinstance(mem_gb, (int, float)) and mem_gb > 0:
        parts.append(f"{int(round(float(mem_gb)))} GB")
    return " · ".join(parts)


def _fmt_quota_num(val: Any) -> str:
    try:
        f = float(val)
    except (TypeError, ValueError):
        return str(val)
    if abs(f - round(f)) < 0.005:
        return str(int(round(f)))
    if abs(f) >= 10:
        return f"{f:.1f}".rstrip("0").rstrip(".")
    return f"{f:.2f}".rstrip("0").rstrip(".")


async def _build_projects_momentum(
    conn: asyncpg.Connection,
    sealer: Sealer,
    today_d: date,
    *,
    nenrin_client: Any | None = None,
    pulse_meta_out: dict[str, Any] | None = None,
) -> list[dict[str, Any]]:
    """合并箱庭本地记录（project_digests / project_repos / dev_deliverables）与年轮全项目脉络（/v1/project-pulse），
    让全部活跃项目都在箱庭里体现，合并同一项目的别名，绝不塞弃置旧目标或假进度。"""
    days_7 = [today_d - timedelta(days=6 - i) for i in range(7)]
    start_7d = days_7[0]

    digest_rows = await conn.fetch(
        "SELECT project, status, stage_summary, updated_at FROM project_digests ORDER BY updated_at DESC NULLS LAST"
    )
    repo_rows = await conn.fetch(
        "SELECT project, repo_path, updated_at FROM project_repos ORDER BY project"
    )
    dev_daily_rows = await conn.fetch(
        """SELECT project, (created_at AT TIME ZONE 'Asia/Tokyo')::date AS d, count(*) AS cnt
           FROM dev_deliverables
           WHERE (created_at AT TIME ZONE 'Asia/Tokyo')::date BETWEEN $1 AND $2
           GROUP BY project, 2""",
        start_7d,
        today_d,
    )
    open_states = sorted(words.OPEN_STATES)
    dev_meta_rows = await conn.fetch(
        """SELECT project,
                  count(*) FILTER (WHERE state = ANY($1::text[])) AS open_cnt,
                  count(*) FILTER (WHERE state = 'deployed') AS deployed_cnt,
                  max(updated_at) AS last_dev_at
           FROM dev_deliverables
           GROUP BY project""",
        open_states,
    )
    goal_rows = await conn.fetch(
        """SELECT title, status, updated_at
           FROM goals
           WHERE coalesce(status, '') NOT IN ('已搁置', '已完成', '已取消')
           ORDER BY updated_at DESC NULLS LAST, id DESC"""
    )
    # 「N 份等你点头」和顶栏「等你定」是同一个口径：停着、并且真要本人定的（归虹夏定的不算）
    from . import t3_dispatch
    awaiting_owner_by_project = await t3_dispatch.awaiting_by_project(conn)
    pulse_raw = await project_pulse.fetch(nenrin_client, days=14, limit=30)
    if pulse_meta_out is not None:
        pulse_meta_out.update({
            "ok": bool(pulse_raw.get("ok")),
            "sampled_at": pulse_raw.get("sampled_at"),
            "unavailable": pulse_raw.get("unavailable") or "",
        })

    t3_rows: list[Any] = []
    try:
        has_t3 = await conn.fetchval("SELECT to_regclass('public.t3_threads') IS NOT NULL")
        if isinstance(has_t3, bool) and has_t3:
            t3_rows = await conn.fetch(
                """SELECT project, title_sealed, branch, worktree_path, status, updated_at
                   FROM t3_threads
                   WHERE archived = FALSE
                     AND is_dispatch = FALSE
                     AND (
                       status IN ('running', 'waiting', 'starting', 'queued')
                       OR (updated_at AT TIME ZONE 'Asia/Tokyo')::date BETWEEN $1 AND $2
                     )
                   ORDER BY updated_at DESC NULLS LAST
                   LIMIT 120""",
                start_7d,
                today_d,
            )
    except Exception:  # noqa: BLE001 — 兼容测试假连接
        t3_rows = []

    merged: dict[str, dict[str, Any]] = {}

    def _bucket(raw_proj: str | None) -> dict[str, Any] | None:
        canon = canonical_project_key(raw_proj)
        if not canon:
            return None
        b = merged.get(canon)
        if b is None:
            b = {
                "canon": canon,
                "digest": None,
                "repo_path": "",
                "daily": {d: 0 for d in days_7},
                "awaiting_cnt": 0,
                "open_cnt": 0,
                "deployed_cnt": 0,
                "t3_active_cnt": 0,
                "t3_7d_cnt": 0,
                "verified_7d": 0,
                "goal_title": "",
                "updated_at": None,
                "pulse": None,
            }
            merged[canon] = b
        return b

    def _bump_ts(b: dict[str, Any], ts: datetime | None) -> None:
        if ts is None:
            return
        t = ts if ts.tzinfo else ts.replace(tzinfo=timezone.utc)
        if b["updated_at"] is None or t > b["updated_at"]:
            b["updated_at"] = t

    for r in digest_rows:
        b = _bucket(r["project"])
        if b is None:
            continue
        # 定时摘要回写时间（project_digests.updated_at）不计入真实项目进展时间
        cur_d = b["digest"]
        if cur_d is None or (
            r["updated_at"] is not None
            and (cur_d["updated_at"] is None or r["updated_at"] > cur_d["updated_at"])
        ):
            b["digest"] = r
        elif cur_d is not None and not cur_d["stage_summary"] and r["stage_summary"]:
            b["digest"] = r

    for r in repo_rows:
        b = _bucket(r["project"])
        if b is None:
            continue
        if not b["repo_path"] and r["repo_path"]:
            b["repo_path"] = str(r["repo_path"])

    for r in dev_daily_rows:
        b = _bucket(r["project"])
        d_val = r["d"]
        if b is not None and d_val in b["daily"]:
            b["daily"][d_val] += int(r["cnt"] or 0)

    for raw_proj, aw_cnt in (awaiting_owner_by_project or {}).items():
        b = _bucket(raw_proj)
        if b is not None:
            b["awaiting_cnt"] += int(aw_cnt or 0)

    for r in dev_meta_rows:
        b = _bucket(r["project"])
        if b is None:
            continue
        b["open_cnt"] += int(r["open_cnt"] or 0)
        b["deployed_cnt"] += int(r["deployed_cnt"] or 0)
        _bump_ts(b, _parse_progress_ts(r["last_dev_at"]))

    for gr in goal_rows:
        g_title = _open_sealed_text(sealer, gr["title"])
        if not g_title:
            continue
        for canon_key, b in merged.items():
            if not b["goal_title"] and canon_key in g_title:
                b["goal_title"] = g_title
                break

    for p_entry in (pulse_raw.get("projects") or []):
        if not isinstance(p_entry, dict) or not project_pulse.is_display_project(p_entry):
            continue
        b = _bucket(p_entry.get("project"))
        if b is None:
            continue
        b["pulse"] = p_entry
        recent_ver = p_entry.get("recent_verified") or []
        recent_arcs = p_entry.get("recent_arcs") or []
        got_explicit_ts = False
        ver_had_ts = False
        for v in recent_ver:
            if not isinstance(v, dict):
                continue
            v_ts = _parse_progress_ts(v.get("evidence_date") or v.get("created_at") or v.get("updated_at"))
            if v_ts is not None:
                got_explicit_ts = True
                ver_had_ts = True
                _bump_ts(b, v_ts)
                if start_7d <= v_ts.astimezone(JST).date() <= today_d:
                    b["verified_7d"] += 1
        for a in recent_arcs:
            if not isinstance(a, dict):
                continue
            a_ts = _parse_progress_ts(a.get("at") or a.get("created_at"))
            if a_ts is not None:
                got_explicit_ts = True
                _bump_ts(b, a_ts)
        # 仅当存在真实 verified / arcs 但条目缺时间戳时，才参考 pulse 的 last_activity_at
        if (recent_ver or recent_arcs) and not got_explicit_ts:
            fallback_ts = _parse_progress_ts(p_entry.get("last_activity_at"))
            if fallback_ts is not None:
                _bump_ts(b, fallback_ts)
                if recent_ver and not ver_had_ts and start_7d <= fallback_ts.astimezone(JST).date() <= today_d:
                    b["verified_7d"] += len(recent_ver)

    for tr in t3_rows:
        t_title = _open_sealed_text(sealer, tr["title_sealed"])
        t_proj = workshop_rules.infer_project_from_thread(
            str(tr["project"] or ""),
            t_title,
            str(tr["branch"] or ""),
            str(tr["worktree_path"] or ""),
        )
        if not t_proj or t_proj in ("随手对话", "其他"):
            continue
        b = _bucket(t_proj)
        if b is None:
            continue
        t_upd = _parse_progress_ts(tr["updated_at"])
        _bump_ts(b, t_upd)
        is_live = str(tr["status"] or "").lower() in ("running", "waiting", "starting", "queued")
        in_window = False
        if t_upd is not None:
            d_jst = t_upd.astimezone(JST).date()
            if d_jst in b["daily"]:
                b["daily"][d_jst] += 1
                b["t3_7d_cnt"] += 1
                in_window = True
        if is_live:
            b["t3_active_cnt"] += 1
            if not in_window and today_d in b["daily"]:
                b["daily"][today_d] += 1

    items: list[tuple[tuple[int, int, int, int, int, float], dict[str, Any]]] = []
    for canon, b in merged.items():
        series = [int(b["daily"][d]) for d in days_7]
        deliverables_7d = sum(
            int(r["cnt"] or 0)
            for r in dev_daily_rows
            if canonical_project_key(r["project"]) == canon and r["d"] in b["daily"]
        )
        active_days = sum(1 for x in series if x > 0)
        awaiting_cnt = int(b["awaiting_cnt"])
        open_cnt = int(b["open_cnt"])
        t3_active_cnt = int(b["t3_active_cnt"])
        t3_7d_cnt = int(b["t3_7d_cnt"])
        verified_7d = int(b["verified_7d"])
        d_row = b["digest"]
        upd: datetime | None = b["updated_at"]
        p_entry = b["pulse"] if isinstance(b["pulse"], dict) else {}
        open_failures = p_entry.get("open_failures") or []
        open_next = p_entry.get("open_next") or []
        recent_arcs = p_entry.get("recent_arcs") or []
        fail_cnt = len(open_failures)
        next_cnt = len(open_next)
        arc_cnt = len(recent_arcs)
        deployed_cnt = int(b["deployed_cnt"])

        milestone_raw = str(d_row["stage_summary"] or "") if d_row else ""
        digest_says_stalled = bool(_STALE_DIGEST_RE.search(milestone_raw))
        has_real_7d = (deliverables_7d > 0) or (verified_7d > 0) or (t3_7d_cnt > 0) or (t3_active_cnt > 0)
        stalled_override = (not has_real_7d) and digest_says_stalled

        next_capped = next_cnt >= _PULSE_ITEM_CAP
        arc_capped = arc_cnt >= _PULSE_ITEM_CAP
        next_label = f"{_PULSE_ITEM_CAP}+ 项待推进" if next_capped else f"{next_cnt} 项待推进"
        arc_label = f"近期 {_PULSE_ITEM_CAP}+ 轮对话" if arc_capped else f"近期 {arc_cnt} 轮对话"

        if awaiting_cnt > 0:
            status_label = f"{awaiting_cnt} 份等你点头"
        elif open_cnt > 0:
            status_label = f"{open_cnt} 份处理中"
        elif t3_active_cnt > 0:
            status_label = f"{t3_active_cnt} 条工坊进行中"
        elif stalled_override:
            status_label = "待恢复" if next_cnt > 0 else "静置中"
        elif next_cnt > 0:
            status_label = next_label
        elif deliverables_7d > 0 or verified_7d > 0 or t3_7d_cnt > 0 or arc_cnt > 0:
            status_label = "近期在推进"
        elif deployed_cnt > 0:
            status_label = f"已上线 {deployed_cnt} 版"
        elif d_row is not None and d_row["status"]:
            raw_st = str(d_row["status"]).strip()
            status_label = _PROJECT_STAGE_STATUS_WORDS.get(raw_st.lower(), raw_st[:16])
        else:
            status_label = "暂无近期动态"

        if deliverables_7d > 0 and t3_7d_cnt > 0:
            activity_label = f"7日 {deliverables_7d} 次改动 · {t3_7d_cnt} 条会话"
        elif deliverables_7d > 0:
            activity_label = f"7日 {deliverables_7d} 次改动"
        elif t3_active_cnt > 0:
            activity_label = f"工坊 {t3_active_cnt} 条进行中 · 7日 {max(t3_7d_cnt, t3_active_cnt)} 条"
        elif t3_7d_cnt > 0:
            activity_label = f"7日 {t3_7d_cnt} 条工坊会话"
        elif arc_cnt > 0 and not stalled_override:
            activity_label = arc_label
        elif upd is not None:
            activity_label = _relative_update_label(upd, today_d)
        else:
            activity_label = "暂无近期记录"

        sort_key = (
            1 if awaiting_cnt > 0 else 0,
            1 if (open_cnt > 0 or t3_active_cnt > 0) else 0,
            1 if (has_real_7d or (not stalled_override and (next_cnt > 0 or arc_cnt > 0))) else 0,
            deliverables_7d + t3_7d_cnt,
            active_days + (0 if stalled_override else min(arc_cnt, 7)),
            upd.timestamp() if upd is not None else 0.0,
        )
        items.append((
            sort_key,
            {
                "id": f"project:{canon}",
                "slug": canon,
                "name": sanitize_plain_text(canon, max_len=48),
                "milestone": sanitize_plain_text(milestone_raw, max_len=96) if d_row else "",
                "progress_pct": None,
                "active_days_7d": active_days,
                "deliverables_7d": deliverables_7d,
                "t3_active_count": t3_active_cnt,
                "t3_sessions_7d": t3_7d_cnt,
                "awaiting_count": awaiting_cnt,
                "open_count": open_cnt,
                "open_failures_count": fail_cnt,
                "open_next_count": next_cnt,
                "open_next_capped": next_capped,
                "recent_arcs_count": arc_cnt,
                "recent_arcs_capped": arc_capped,
                "failures_preview": [sanitize_plain_text(str(x.get("text") or ""), max_len=80) for x in open_failures[:2]],
                "next_preview": sanitize_plain_text(str(open_next[0].get("text") or ""), max_len=80) if open_next else "",
                "series": series,
                "status_label": status_label,
                "activity_label": activity_label,
                "updated_at": upd.isoformat() if upd is not None else None,
                "ref": {"kind": "project", "id": canon},
            },
        ))

    items.sort(key=lambda pair: pair[0], reverse=True)
    return [row for _, row in items[:24]]


# ---------- 4. 算力舰队、编码手水位与静音护盾象限 ----------

# Beszel 机器名 → 舰队 sample_key。库里有 machine_samples 的仍优先用自己采的序列。
BESZEL_NAME_TO_KEY: dict[str, str] = {
    "home": "home",
    "OCI Tokyo A1": "oci",
    "MacBook Air": "macbook",
    "Mac mini": "macmini",
    "Mac Studio": "macstudio",
    "tx": "tx",
    "S10": "s10",
    "bili": "bili",
}

# 桥上报的 host（nijika_bridge_state.host）决定「虹夏书房」这一格读哪台机器。
# 空和 wsl-nijika 是原来的 Windows 主机；studio 是 Mac Studio。表外的不猜成 home。
NIJIKA_HOST_SAMPLE_KEY = {"": "home", "wsl-nijika": "home", "studio": "macstudio"}


def nijika_host_sample_key(host: str | None) -> str | None:
    """桥的 host 对应哪台机器的读数。认不出就返回 None，调用方不要拿别的机器来顶。"""
    key = "" if host is None else str(host).strip().lower()
    return NIJIKA_HOST_SAMPLE_KEY.get(key)


def nijika_room_name(sample_key: str | None) -> str:
    if sample_key == "macstudio":
        return "虹夏书房（Mac Studio）"
    if sample_key == "home":
        return "虹夏书房（WSL）"
    return "虹夏书房"


# 舰队格子的名字和角色。虹夏书房那一格另起名字，读数仍用这里的 sample_key。cellar 用同一张表。
FLEET_MACHINES: dict[str, tuple[str, str]] = {
    "home": ("Windows 主机（home）", "按需 GPU 算力"),
    "macstudio": ("开发主机（Mac Studio）", "开发主机"),
    "oci": ("云端中枢（OCI）", "数据库与静音护盾网关"),
    "macbook": ("随身工坊（MacBook）", "轻量随身机"),
    "macmini": ("家庭网关（Mac mini）", "模型配额巡检与音乐库"),
    "tx": ("腾讯云轻量（tx）", "上海轻量算力"),
    "s10": ("Galaxy S10", "随身安卓节点"),
    "bili": ("切片机（bili）", "朋友国内 Windows"),
}


def _parse_beszel_ts(raw: Any) -> datetime | None:
    if raw is None:
        return None
    try:
        return datetime.fromisoformat(str(raw).replace("Z", "+00:00").replace(" ", "T"))
    except ValueError:
        return None


def _downsample_rows(rows: list[Any], max_points: int) -> list[Any]:
    if max_points <= 0 or len(rows) <= max_points:
        return rows
    if max_points == 1:
        return [rows[-1]]
    out: list[Any] = []
    last_i = len(rows) - 1
    for i in range(max_points):
        idx = round(i * last_i / (max_points - 1))
        if not out or idx != out[-1][0]:
            out.append((idx, rows[idx]))
    return [row for _, row in out]


def _beszel_series_to_samples(system: dict[str, Any], *, now_dt: datetime, max_points: int = 36) -> list[dict[str, Any]]:
    """把 Beszel 近 24h（10 分钟点）折成与 machine_samples 同形的曲线点；没有的就不编。"""
    rows = list(system.get("day") or []) or list(system.get("hour") or [])
    rows = _downsample_rows(rows, max_points)
    samples: list[dict[str, Any]] = []
    for row in rows:
        if not isinstance(row, (list, tuple)) or len(row) < 3:
            continue
        dt = _parse_beszel_ts(row[0])
        if dt is None:
            continue
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        cpu = row[1]
        mp = row[2]
        samples.append({
            "at": dt.astimezone(timezone.utc).isoformat(),
            "hm": dt.astimezone(JST).strftime("%H:%M"),
            "cpu_pct": round(float(cpu), 1) if cpu is not None else None,
            "mem_pct": round(float(mp), 1) if mp is not None else None,
            "mem_used_gb": None,
            "mem_total_gb": None,
            "gpu_pct": None,
            "vram_pct": None,
            "vram_used_gb": None,
            "vram_total_gb": None,
            "gpu_temp_c": None,
            "disk_pct": None,
            "load_1m": None,
        })
    cpu_now, mem_now = system.get("cpu"), system.get("mem_pct")
    if cpu_now is not None or mem_now is not None:
        age = system.get("age_s")
        tip = now_dt if age is None else (now_dt - timedelta(seconds=float(age)))
        tip_iso = tip.astimezone(timezone.utc).isoformat()
        if not samples or samples[-1]["at"] != tip_iso:
            samples.append({
                "at": tip_iso,
                "hm": tip.astimezone(JST).strftime("%H:%M"),
                "cpu_pct": round(float(cpu_now), 1) if cpu_now is not None else None,
                "mem_pct": round(float(mem_now), 1) if mem_now is not None else None,
                "mem_used_gb": round(float(system["mem_used"]), 2) if system.get("mem_used") is not None else None,
                "mem_total_gb": round(float(system["mem_total"]), 2) if system.get("mem_total") is not None else None,
                "gpu_pct": None,
                "vram_pct": None,
                "vram_used_gb": None,
                "vram_total_gb": None,
                "gpu_temp_c": round(float(system["temp"]), 1) if system.get("temp") is not None else None,
                "disk_pct": round(float(system["disk_pct"]), 1) if system.get("disk_pct") is not None else None,
                "load_1m": (system.get("load") or [None])[0] if isinstance(system.get("load"), list) else None,
            })
    return samples


def _beszel_spec_summary(system: dict[str, Any]) -> str:
    parts: list[str] = []
    model = str(system.get("cpu_model") or "").strip()
    if model:
        short = re.sub(r"\s+\d+-Core.*$", "", model)
        short = short.replace("AMD ", "").replace("Processor", "").strip()
        parts.append(short[:24])
    elif system.get("cores"):
        parts.append(f"{system.get('arch') or ''} {system['cores']}核".strip())
    mem = system.get("mem_total")
    if mem is not None:
        try:
            parts.append(f"{round(float(mem))} GB")
        except (TypeError, ValueError):
            pass
    return " · ".join(parts)


def _sample_time(pt: dict[str, Any]) -> datetime | None:
    """曲线上一个点的采样时刻（样本里的 at 是带时区的 ISO 文本）。"""
    try:
        dt = datetime.fromisoformat(str(pt["at"]))
    except (KeyError, TypeError, ValueError):
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


async def _load_beszel_systems(live_reader: Any | None) -> list[dict[str, Any]]:
    if live_reader is None:
        return []
    try:
        snap = await live_reader.snapshot()
    except Exception:
        return []
    systems = snap.get("systems") if isinstance(snap, dict) else None
    return [s for s in systems if isinstance(s, dict)] if isinstance(systems, list) else []


# 手里记的数已经不作数时（quotas.judge 判的「过了重置点」，或和 HG 的同步停了）：页面照实说，不显示成「剩余 X%」。
# 2026-11-15 线上：12 条里 3 条早过了重置点，页面还写着「剩余 0.5%」（红）「剩余 99.2%」「剩余 100%」。
# HG 这次没再报的条目（judge 判成 gone）不在这里：HG 不显示的，额度条也不显示。
QUOTA_OUTDATED_WORDS = {"past_reset": "已重置 · 等下次采集"}
QUOTA_SYNC_STOPPED_WORD = "同步停了"


def _iso_or_none(v: Any) -> str | None:
    if v is None:
        return None
    return v.isoformat() if hasattr(v, "isoformat") else str(v)


async def _build_fleet_telemetry(
    conn: asyncpg.Connection,
    today_d: date,
    now_dt: datetime,
    *,
    live_reader: Any | None = None,
) -> dict[str, Any]:
    inv = await inventory.snapshot(conn)
    machine_specs: dict[str, dict[str, Any]] = {}
    inv_items = inv.get("items")
    if isinstance(inv_items, dict):
        for src_key, kinds_map in inv_items.items():
            if not isinstance(kinds_map, dict):
                continue
            mach_rows = kinds_map.get("machine") or []
            if mach_rows and isinstance(mach_rows[0], dict) and isinstance(mach_rows[0].get("detail"), dict):
                machine_specs[str(src_key)] = mach_rows[0]["detail"]

    series_map = await machine_metrics.recent_series_by_node(conn, hours=24, max_points=36, now=now_dt)
    last_sampled = await machine_metrics.last_sample_times(conn)
    q_digest = await quotas.digest(conn, today_d, now_dt)
    shield_today = await event_coalescer.shield_stats_today(conn, now=now_dt)
    beszel_systems = await _load_beszel_systems(live_reader)
    beszel_by_key: dict[str, dict[str, Any]] = {}
    for sys_row in beszel_systems:
        raw_name = str(sys_row.get("name") or "").strip()
        if not raw_name:
            continue
        key = BESZEL_NAME_TO_KEY.get(raw_name) or re.sub(r"[^a-z0-9]+", "-", raw_name.lower()).strip("-") or raw_name.lower()
        beszel_by_key[key] = sys_row

    def _reading(skey: str) -> tuple[list[dict[str, Any]], dict[str, Any]]:
        """这台机器给页面看的那组读数，和它现在作不作数（status.machine_state）。
        两路来源：MacBook 每 5 分钟采的样本（带显存、温度），和 Beszel 每分钟的读数。
        哪一路新鲜用哪一路；都新鲜时用自己采的（除非它连两个点都没有、画不出曲线）；都不新鲜就用时间更近的那一路。
        2026-11-15 前：24 小时内只要有 2 个以上样本就不看 Beszel，MacBook 合盖后页面一直显示合盖前那个数。"""
        own = list(series_map.get(skey) or [])
        own_at = _sample_time(own[-1]) if own else None
        own_fresh = own_at is not None and (now_dt - own_at) <= MACHINE_SAMPLE_STALE
        bz = beszel_by_key.get(skey)
        bz_pts = _beszel_series_to_samples(bz, now_dt=now_dt) if bz else []
        bz_up = bool(bz) and str(bz.get("status") or "") == "up"
        # Beszel 那组数的采样时刻取曲线上最后那个点（有当前读数时就是「现在减去它多久没更新」）；
        # Beszel 没说多久没更新（age_s）时不知道是什么时候的，不当成现在的数
        bz_at = _sample_time(bz_pts[-1]) if (bz_pts and bz.get("age_s") is not None) else None
        if own_fresh and (len(own) >= 2 or not bz_up or len(bz_pts) <= len(own)):
            use_bz = False
        elif bz_up and bz_pts:
            use_bz = True
        else:
            use_bz = bool(bz_pts) and (own_at is None or (bz_at is not None and bz_at > own_at))
        if use_bz:
            return bz_pts, machine_state(bz_at, now_dt, stale_after=BESZEL_READING_STALE, source_alive=bz_up)
        return own, machine_state(own_at, now_dt, last_ever=last_sampled.get(skey))

    def _spec(skey: str) -> str:
        return _machine_spec_summary(machine_specs.get(skey)) or (
            _beszel_spec_summary(beszel_by_key[skey]) if skey in beszel_by_key else "")

    def _node(node_id: str, name: str, role: str, *, sample_key: str | None = None, attach: bool = True) -> dict[str, Any]:
        """一台机器：在线灯、状态的字、读数是什么时候的，都按读数的采样时间算（OCI 也一样，不写死在线）。
        attach=False：这一格不挂任何机器的读数。桥报了认不出的 host 时用，不拿 Windows 的数来顶。"""
        if attach:
            skey = sample_key or node_id
            pts, state = _reading(skey)
            spec = _spec(skey)
        else:
            skey = None
            pts = []
            state = machine_state(None, now_dt)
            spec = ""
        return {
            "id": node_id,
            "sample_key": skey,
            "name": name,
            "role": role,
            "spec_summary": spec,
            "latency_ms": None,
            "online": state["online"],
            "status_label": state["status_label"],
            "sampled_at": state["sampled_at"],     # 页面上那组 CPU、内存是什么时候采的
            "stale": state["stale"],               # 过期（或没有读数）：页面淡显示，不亮绿灯
            "age_label": state["age_label"],
            "reading_note": state["reading_note"],  # 写在读数前面的字（「2 小时前」），没过期是空
            "latest": pts[-1] if pts else None,
            "samples": pts,
        }

    def _has_reading(skey: str) -> bool:
        return bool(series_map.get(skey)) or skey in last_sampled or skey in beszel_by_key

    # 虹夏书房：她在不在线只看桥，和对话路由用同一个函数（25 秒内有心跳）。
    # 读数跟着桥上报的 host 走。空 / wsl-nijika 仍是 Windows 主机；studio 是这台 Mac Studio。
    # 认不出的 host 这一格没有读数。她不在哪台，那台有读数才单独成格，同一台不出现两次。
    bridge_host = await conn.fetchval("SELECT host FROM nijika_bridge_state WHERE id = 1")
    room_key = nijika_host_sample_key(bridge_host)
    if room_key is None:
        room = _node("wsl-nijika", nijika_room_name(None), "唯一对话与策展主脑", attach=False)
    else:
        room_role = "对话与策展主脑 · 开发主机" if room_key == "macstudio" else "唯一对话与策展主脑"
        room = _node("wsl-nijika", nijika_room_name(room_key), room_role, sample_key=room_key)
    bridge_online = await nijika_bridge.bridge_is_online(conn)
    # 「思考中」的标记在一轮对话超时后可能留着：读它用 nijika_bridge 自己那个带时限的函数，并且桥得在线
    busy = bridge_online and (await nijika_bridge.get_busy_run_id(conn)) is not None
    room.update(nijika_state(bridge_online=bridge_online, busy=busy, host=room))
    nodes = [room]
    if room_key != "home":
        nodes.append(_node("home", *FLEET_MACHINES["home"]))
    nodes.extend([
        _node("oci", *FLEET_MACHINES["oci"]),
        _node("macbook", *FLEET_MACHINES["macbook"]),
        _node("macmini", *FLEET_MACHINES["macmini"]),
    ])
    if room_key != "macstudio" and _has_reading("macstudio"):
        nodes.append(_node("macstudio", *FLEET_MACHINES["macstudio"]))
    seen_keys = {str(n["sample_key"]) for n in nodes if n.get("sample_key")}
    extras: list[dict[str, Any]] = []
    for skey, bz in beszel_by_key.items():
        if skey in seen_keys:
            continue
        meta = FLEET_MACHINES.get(skey)
        extras.append(_node(
            skey,
            meta[0] if meta else str(bz.get("name") or skey),
            meta[1] if meta else (str(bz.get("os") or "").strip() or "监控节点"),
        ))
    extras.sort(key=lambda n: (not n["online"], str(n["name"])))
    nodes.extend(extras)

    # 额度条照抄 HG 管理台的额度页（用户 2026-11-15：「那个额度条 我觉得就是和HG上面的同步就可以 同步显示HG上面的那些东西」）：
    # 只显示来源是 HG 的条目，顺序和 HG 页面一样，不按「快用完」重排；HG 这次没再报的（gone）不显示。
    # Colab、Grok 命令行、手工登记的照旧在 quotas 表里（资源页、虹夏的早报在用），不进这一排。
    quota_sync = quotas.hg_sync((q_digest.get("runs") or {}).get("hg"), now_dt)
    raw_quotas = [it for it in (q_digest.get("items") or [])
                  if it.get("auto_source") == "hg" and not it.get("archived") and it.get("status") != "gone"]
    raw_quotas.sort(key=lambda it: (it["order"] if it.get("order") is not None else 10 ** 6, int(it.get("id") or 0)))

    hands_out: list[dict[str, Any]] = []
    for it in raw_quotas:
        rem = it.get("remaining")
        st = str(it.get("status") or "ok")
        rem_pct = max(0.0, min(100.0, round(float(rem), 1))) if rem is not None else None
        usage_pct = max(0, min(100, int(round(100.0 - rem_pct)))) if rem_pct is not None else None

        # 手里的数不作数的两种情况：和 HG 的同步停了（整排都是旧数）；过了重置点、HG 还没推新读数的那几分钟
        outdated = (not quota_sync["ok"]) or st in QUOTA_OUTDATED_WORDS
        if outdated:
            rem_pct, usage_pct = None, None
            q_label = QUOTA_SYNC_STOPPED_WORD if not quota_sync["ok"] else QUOTA_OUTDATED_WORDS[st]
            tone = "stale"
        else:
            q_label = f"剩余 {_fmt_quota_num(rem)}%" if rem is not None else "读不到"
            if st == "exhausted" or (rem_pct is not None and rem_pct < 10.0):
                tone = "danger"
            elif st in ("low", "low_soon_reset") or (rem_pct is not None and rem_pct < 25.0):
                tone = "warn"
            else:
                tone = "ok"

        svc = str(it.get("service") or "").strip()
        nm = str(it.get("name") or "").strip()
        hands_out.append({
            "id": f"quota:{it['id']}",
            "name": " · ".join(x for x in (svc, nm) if x)[:80],
            "quota_label": q_label,
            "has_ratio": rem_pct is not None,
            "remaining_pct": rem_pct,
            "usage_pct": usage_pct,
            "tone": tone,
            "healthy": (not outdated) and st in ("ok", "low_soon_reset") and tone != "danger",
            "outdated": outdated,
            "checked_at": _iso_or_none(it.get("checked_at")),   # 这个数是 HG 什么时候看到的
        })

    return {
        "nodes": nodes,
        "hands": hands_out,
        "quota_sync": quota_sync,
        "shield_today": {
            "muted": shield_today["muted"],
            "archived": shield_today["archived"],
        },
    }


async def get_observatory_snapshot(
    pool: asyncpg.Pool,
    sealer: Sealer,
    *,
    today_d: date,
    now_dt: datetime | None = None,
    force: bool = False,
    cache_namespace: str = "default",
    live_reader: Any | None = None,
    nenrin_client: Any | None = None,
) -> dict[str, Any]:
    """获取全景观测台四象限完整快照（默认命中 30 秒内存热缓存）。"""
    ts = now_dt if (now_dt is not None and now_dt.tzinfo) else (
        now_dt.replace(tzinfo=timezone.utc) if now_dt is not None else datetime.now(timezone.utc)
    )
    cache_key = f"{cache_namespace}:{today_d.isoformat()}"
    mono_now = monotonic()

    if not force:
        cached_entry = _SNAPSHOT_CACHE.get(cache_key)
        if cached_entry is not None and (mono_now - cached_entry[0]) < CACHE_TTL_SEC:
            return {**cached_entry[1], "cached": True}

    async with pool.acquire() as conn:
        if viewer.writes_allowed():
            has_due = await conn.fetchval(
                "SELECT 1 FROM manual_subscriptions WHERE active AND next_renewal IS NOT NULL AND next_renewal <= $1 LIMIT 1",
                today_d,
            )
            if has_due:
                await finance.settle_due_subscriptions(conn, sealer, today_d)
        sub_pack = await _subscriptions.subscriptions(conn, today_d)
        personal_fin = await _build_personal_finance(conn, sealer, today_d, owner="个人", now=ts, sub_pack=sub_pack)
        company_fin = await _build_personal_finance(conn, sealer, today_d, owner="公司", now=ts, sub_pack=sub_pack)
        mercari_fin = await _build_mercari_studio(conn, today_d)
        shop_30d = mercari_fin.get("shop") or {}
        books = {
            "daigou": await _build_daigou_book(conn, today_d),
            "partner": await _build_business_book(conn, today_d, "合伙卡牌", shop_30d, sealer=sealer),
            "own": await _build_business_book(conn, today_d, "自营生意", shop_30d, sealer=sealer),
        }
        rhythm = await _build_rhythm_telemetry(conn, sealer, today_d, ts)
        pulse_meta: dict[str, Any] = {}
        momentum = await _build_projects_momentum(conn, sealer, today_d, nenrin_client=nenrin_client, pulse_meta_out=pulse_meta)
        fleet = await _build_fleet_telemetry(conn, today_d, ts, live_reader=live_reader)

    payload = {
        "ok": True,
        "generated_at": ts.isoformat(),
        "today": today_d.isoformat(),
        "cached": False,
        "personal_finance": personal_fin,
        "company_finance": company_fin,
        "mercari_studio": mercari_fin,
        "books": books,
        "rhythm_telemetry": rhythm,
        "projects_momentum": momentum,
        "projects_pulse_meta": pulse_meta,
        "fleet_telemetry": fleet,
    }
    # 第一次还在取牌价：这一屏先按币种分开，并且不缓存。取完再打开就是日元合计。
    # 失败冷却里没有进行中的请求，分开的结果照常缓存。
    fx_info = personal_fin.get("fx") or {}
    rate_pending = bool(fx_info.get("loading")) or bool(
        fx_info.get("needed") and not fx_info.get("ok") and fx.refresh_in_flight()
    )
    if not rate_pending:
        _SNAPSHOT_CACHE[cache_key] = (mono_now, payload)
    return payload


def build_routes(
    *,
    api_wrap: Callable[..., Any],
    state: Any,
    json_fn: Callable[[int, Any], Response],
    today_fn: Callable[[], date],
    now_fn: Callable[[], datetime],
) -> list[Route]:
    @api_wrap("sealed")
    async def api_observatory_snapshot(request: Request, who: Principal) -> Response:
        del who
        force = request.query_params.get("force") in ("1", "true", "yes")
        ns = str(id(state.pool))
        snap = await get_observatory_snapshot(
            state.pool,
            state.sealer,
            today_d=today_fn(),
            now_dt=now_fn(),
            force=force,
            cache_namespace=ns,
            live_reader=getattr(state, "live", None),
            nenrin_client=getattr(state, "nenrin", None),
        )
        return json_fn(200, snap)

    return [
        Route("/api/observatory/snapshot", api_observatory_snapshot, methods=["GET"]),
    ]
