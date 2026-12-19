"""和 agent-autoloop 中台连起来。「人生」是它的一个卡片通道，也是一个事件源。（2026-11-06 从年轮搬来，年轮回到只管事实。）

通道：长轮询 /v1/cards/next，卡片存进 loop_cards，「今天」页的等你处理里显示；网页上的回答经 /v1/cards/<id>/answer 转回中台，
by 写本人的名字（要在中台通道的 answerers 里），ref 写送达时报告的那个。卡片内容由中台决定，「人生」只存、只转。

事件源：每隔 watch_interval 探一遍年轮里登记过的公网地址，连续几次连不上发一条提醒，恢复了再说一声；
订阅到期前 30、7、1 天和当天各提醒一次。提醒走 /v1/tell：中台把它当成生来就结案的通知推给各通道（爱丽丝、桌面），
同一个 key 只记一次；「人生」自己也记一份（told 表），换来源名时也不重复打扰。要你决定的事不走这里，由 agent 在回执里发提问卡片。
全部确定性，不调模型。中台或年轮连不上时只记日志，过一会儿再试，不影响「人生」本身。
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
import time
from datetime import date, datetime, timedelta, timezone
from typing import Any
from zoneinfo import ZoneInfo

import anyio
import asyncpg
import httpx

from . import probe as probing
from . import views
from .config import Settings
from .db import heartbeat
from .nenrin import NenrinClient, NenrinError

log = logging.getLogger("hakoniwa.loop")


class LoopError(Exception):
    """中台拒绝了请求或连不上。"""


def _short(text: str) -> str:
    return hashlib.sha1(text.encode()).hexdigest()[:12]


def down_key(url: str, since: datetime) -> str:
    return f"down-{_short(url)}-{since:%Y%m%d%H%M}"


def up_key(url: str, since: datetime) -> str:
    return f"up-{_short(url)}-{since:%Y%m%d%H%M}"


def renew_key(name: str, renews_on: str, threshold: int) -> str:
    return f"renew-{_short(name)}-{renews_on.replace('-', '')}-{threshold}"


def renew_threshold(days_left: int, thresholds: list[int]) -> int | None:
    """到期前该落在哪一档：最小的、还没过去的那档。没进任何一档返回 None。"""
    hits = [t for t in sorted(thresholds) if days_left <= t]
    return hits[0] if hits else None


def renew_text(account: dict[str, Any], threshold: int) -> str:
    d = account["days_left"]
    when = "今天到期" if d == 0 else f"已经过期 {-d} 天" if d < 0 else f"还有 {d} 天到期"
    plan = f"（{account['plan']}）" if account.get("plan") else ""
    lines = [f"{account['name']}{plan}{when}：{account['renews_on']}。"]
    if account.get("cost"):
        lines.append(f"费用 {account['cost']}。")
    if account.get("services"):
        lines.append(f"用到它的服务：{'、'.join(account['services'])}。")
    lines.append("续了或不续，在「人生」资源页改到期日，或者跟 agent 说一声。")
    return "".join(lines)


HUB_KEY_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{0,63}$")   # 中台 /v1/tell 对 key 的要求（agent-autoloop kernel/http.ts）


def hub_key(key: str) -> str:
    """把提醒的 key 变成中台肯收的样子。本来就合规的原样返回；带中文、冒号、大写的换成「能读的前缀 + 原 key 的短哈希」，同一个 key 每次变成同一个。
    回归（2026-11-10）：早报用 brief-早报-<日期>、提问用 inquire-<模型起的 key>-<日期>，中台一律 400，推送从来没发出去过，提问那处还把错误吞了。"""
    if HUB_KEY_RE.match(key):
        return key
    slug = re.sub(r"-{2,}", "-", re.sub(r"[^a-z0-9._-]+", "-", key.lower())).strip("-._")[:40].strip("-._") or "k"
    return f"{slug}-{hashlib.sha1(key.encode()).hexdigest()[:10]}"


class LoopClient:
    def __init__(self, settings: Settings, transport: httpx.AsyncBaseTransport | None = None):
        self.s = settings
        self.http = httpx.AsyncClient(base_url=settings.loop_url.rstrip("/"), timeout=httpx.Timeout(70.0, connect=10.0), transport=transport)

    async def aclose(self) -> None:
        await self.http.aclose()

    async def _call(self, method: str, path: str, key: str, body: dict[str, Any] | None = None, params: dict[str, Any] | None = None) -> dict[str, Any]:
        try:
            r = await self.http.request(method, path, json=body, params=params, headers={"Authorization": f"Bearer {key}"})
        except httpx.HTTPError as exc:
            raise LoopError(f"中台连不上：{type(exc).__name__}") from exc
        try:
            data = r.json()
        except ValueError:
            data = {}
        if r.status_code >= 400:
            raise LoopError(str(data.get("error") or data.get("detail") or f"HTTP {r.status_code}"))
        return data

    # 通道
    async def next_card(self, wait: int = 50) -> dict[str, Any] | None:
        return (await self._call("GET", "/v1/cards/next", self.s.loop_channel_key.get_secret_value(), params={"wait": wait})).get("card")

    async def delivered(self, card: dict[str, Any]) -> None:
        await self._call("POST", f"/v1/cards/{card['id']}/delivered", self.s.loop_channel_key.get_secret_value(),
                         {"version": card["version"], "ref": card_ref(card["id"])})

    async def answer(self, card_id: int, *, by: str, choice: int | None = None, text: str | None = None) -> dict[str, Any]:
        body: dict[str, Any] = {"by": by, "ref": card_ref(card_id)}
        if choice is not None:
            body["choice"] = choice
        if text:
            body["text"] = text
        return await self._call("POST", f"/v1/cards/{card_id}/answer", self.s.loop_channel_key.get_secret_value(), body)

    # 事件源
    async def tell(self, key: str, text: str) -> dict[str, Any]:
        return await self._call("POST", "/v1/tell", self.s.loop_source_key.get_secret_value(), {"key": hub_key(key), "text": text})

    async def event(self, *, id: str, type: str, subject: str, summary: str, detail: str) -> dict[str, Any]:
        """发一个事件给中台，规则决定交给谁、在哪个目录、给什么权限。summary 和 detail 只进资料文件，不进提示词。"""
        return await self._call("POST", "/v1/events", self.s.loop_source_key.get_secret_value(),
                                {"id": id, "type": type, "subject": subject, "summary": summary, "detail": detail})


def card_ref(card_id: int) -> str:
    return f"hakoniwa-{card_id}"


async def store_card(conn: asyncpg.Connection, card: dict[str, Any]) -> None:
    """同一张卡片只留最新版本；旧版本晚到不覆盖新的。"""
    await conn.execute(
        """INSERT INTO loop_cards(id, version, kind, state, title, body, options, recommend, choice, answer, result)
           VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11)
           ON CONFLICT (id) DO UPDATE SET version=EXCLUDED.version, kind=EXCLUDED.kind, state=EXCLUDED.state, title=EXCLUDED.title,
             body=EXCLUDED.body, options=EXCLUDED.options, recommend=EXCLUDED.recommend, choice=EXCLUDED.choice,
             answer=EXCLUDED.answer, result=EXCLUDED.result, updated_at=now()
           WHERE loop_cards.version <= EXCLUDED.version""",
        int(card["id"]), int(card["version"]), str(card.get("kind") or "notice"), str(card.get("state") or "open"),
        str(card.get("title") or ""), str(card.get("text") or ""), list(card.get("options") or []), card.get("recommend"),
        card.get("choice"), card.get("answer") if isinstance(card.get("answer"), str) or card.get("answer") is None else str(card.get("answer")),
        card.get("result") if isinstance(card.get("result"), str) or card.get("result") is None else str(card.get("result")),
    )


CHANNEL_BEAT_SECONDS = 30.0   # 通道心跳最多隔这么久写一次库
HER_ANSWERER = "虹夏"          # 箱庭替她关掉中台卡片时报的名字；要在中台 rules.json 箱庭通道的 answerers 里


def is_run_notice(card: dict[str, Any]) -> bool:
    """中台里一轮活自己出的、还开着的通知（连续没跑成、过一会再试、停了）：带着规则名。箱庭自己经 /v1/tell 发的提醒没有规则名。
    这类通知说的是派出去的活出了故障，归虹夏管；本人看不懂报错原文，也不该由他去查。
    已经关掉的不算：那是这张卡后来的版本（别人结了案、重试成了），或者生来就结案的完成说明，不用再交一遍。"""
    return (str(card.get("kind") or "") == "notice" and str(card.get("state") or "") == "open"
            and bool(str(card.get("rule") or "").strip()))


async def take_over_run_notice(pool: asyncpg.Pool, client: LoopClient, sealer: Any, card: dict[str, Any]) -> bool:
    """把中台里「派出去的活没跑成」的通知记成一条事件交给虹夏，再把中台那张卡关掉（不留在本人的「等你」里）。
    同一张卡只交一次（按卡号去重）。交了返回 True。关卡没成只记日志：事件已经在她那了。"""
    from . import events
    rule_name = str(card.get("rule") or "").strip()
    async with pool.acquire() as conn:
        got = await events.ingest(
            conn, sealer, source="loop", kind="run-notice", external_id=f"card-{int(card['id'])}",
            title=f"派出去的活没跑成 · {rule_name}"[:200], urgency="normal", actor="loop-channel",
            payload={"card": int(card["id"]), "rule": rule_name, "text": str(card.get("text") or "")[:6000]})
    if str(card.get("state") or "") == "open":
        try:
            await client.answer(int(card["id"]), by=HER_ANSWERER, text="箱庭接手了，交给虹夏处理。")
            async with pool.acquire() as conn:
                await conn.execute(
                    "UPDATE loop_cards SET state='closed', result='箱庭接手了，交给虹夏处理。', updated_at=now() WHERE id=$1 AND state='open'",
                    int(card["id"]))
        except LoopError as exc:
            log.warning("loop channel: 卡片 %s 交给虹夏了，但中台那张没关上：%s", card.get("id"), exc)
    return bool(got.get("created"))


async def run_channel(pool: asyncpg.Pool, client: LoopClient, sealer: Any = None) -> None:
    """一直领卡片。中台连不上就退避重试，最长五分钟一次。sealer 给了才会把活没跑成的通知交给虹夏（要封存事件正文）。"""
    backoff = 5.0
    last_beat: float | None = None
    while True:
        try:
            card = await client.next_card()
            if card:
                async with pool.acquire() as conn:
                    await store_card(conn, card)
                await client.delivered(card)
                if sealer is not None and is_run_notice(card):
                    try:
                        await take_over_run_notice(pool, client, sealer, card)
                    except Exception:  # noqa: BLE001 — 交不成不能拖住领卡片
                        log.exception("loop channel: 卡片 %s 没交给虹夏", card.get("id"))
            backoff = 5.0
            if last_beat is None or time.monotonic() - last_beat >= CHANNEL_BEAT_SECONDS:   # 中台应了这一次长轮询：通道是通的。卡片连着来时不每张都写库
                async with pool.acquire() as conn:
                    await heartbeat(conn, "channel")
                last_beat = time.monotonic()
        except LoopError as exc:
            log.warning("loop channel: %s", exc)
            await anyio.sleep(backoff)
            backoff = min(backoff * 2, 300.0)
        except Exception:  # noqa: BLE001 — 一张畸形卡片或库抖一下不能让网页、MCP、邮件一起挂（五个后台任务共用一个 task group）
            log.exception("loop channel: unexpected error")
            await anyio.sleep(backoff)
            backoff = min(backoff * 2, 300.0)


# ---------- 对外通知的预算（2026-11-11）----------
# 实测 told 近 7 日单日最高发过 19 条（早报、提问、事件、到期提醒挤在一起），爱丽丝那头变成噪音。
# 每天（按「人生」的时区算日子）最多发 TOLD_DAILY_BUDGET 条；其中留 URGENT_RESERVE 条给要紧的事（服务离线/恢复、
# 当天或次日到期、事件规则判成 urgent 的），不要紧的（早报、开场白、提问、较远的到期）只能用前 budget-reserve 条。
# 超了的不发、不记 told（记了会占预算），只在 settings 里记一笔 told.suppressed.<日期> 的条数，看得见被压了多少；
# 这些事在箱庭里本来就看得到，对外只是多一个通道。
TOLD_DAILY_BUDGET = 8
URGENT_RESERVE = 3
_BUDGET_LOCK = 0x70_6c_61_6e_74   # pg_advisory_xact_lock 的号：预算检查和占位要串行，免得并发的几条都看到「还有额度」
_URGENT_PREFIXES = ("down-", "up-", "event-", "urgent-", "unit-failed:")
# 不受每日额度管的：systemd 单元失败告警，以及服务离线/恢复告警（down-/up-，同一轮故障仍由 told.key 去重）。
# 2026-11-15 / 2026-11-23：不能因日常消息耗光 8 条额度就静默吞掉真正的服务宕机或恢复告警。
_UNCAPPED_PREFIXES = ("unit-failed:", "down-", "up-")


def is_urgent_key(key: str) -> bool:
    """按 key 判要不要紧：离线/恢复、urgent 事件、单元失败，以及到期当天/前一天（key 末尾是档位 0 或 1）的续费提醒。"""
    if key.startswith(_URGENT_PREFIXES):
        return True
    if key.startswith("renew-"):
        tail = key.rsplit("-", 1)[-1]
        return tail.lstrip("-").isdigit() and int(tail) <= 1
    return False


async def _reserve(pool: asyncpg.Pool, client: LoopClient, key: str, urgent: bool) -> str:
    """查重 + 查预算 + 占位（一个事务）。返回 "reserved"（可以发）/ "duplicate"（记过了）/ "budget"（今天额度用完）。"""
    tz = getattr(getattr(client, "s", None), "timezone", None) or "Asia/Tokyo"   # 测试里有只带 tell 的假客户端
    async with pool.acquire() as conn, conn.transaction():
        await conn.execute("SELECT pg_advisory_xact_lock($1)", _BUDGET_LOCK)
        if await conn.fetchval("SELECT 1 FROM told WHERE key=$1", key):
            return "duplicate"
        sent = int(await conn.fetchval("SELECT count(*) FROM told WHERE key NOT LIKE 'webpush:%' AND (at AT TIME ZONE $1)::date = (now() AT TIME ZONE $1)::date", tz) or 0)
        if not key.startswith(_UNCAPPED_PREFIXES) and sent >= (TOLD_DAILY_BUDGET if urgent else TOLD_DAILY_BUDGET - URGENT_RESERVE):
            day = (await conn.fetchval("SELECT (now() AT TIME ZONE $1)::date", tz)).strftime("%Y%m%d")
            await conn.execute(
                """INSERT INTO settings(key, value, updated_by) VALUES ($1, '1', 'loop')
                   ON CONFLICT (key) DO UPDATE SET value=(settings.value::int + 1)::text, updated_at=now()""", f"told.suppressed.{day}")
            return "budget"
        await conn.execute("INSERT INTO told(key) VALUES ($1)", key)
        return "reserved"


async def _release(pool: asyncpg.Pool, key: str) -> None:
    async with pool.acquire() as conn:
        await conn.execute("DELETE FROM told WHERE key=$1 AND card IS NULL", key)


async def notify_once(pool: asyncpg.Pool, client: LoopClient, key: str, text: str, *, urgent: bool | None = None) -> dict[str, Any] | None:
    """发一条单向提醒（中台生来结案的通知卡，不能在上面回答），「人生」记过的不再发，受每日预算管。
    返回中台的回答；记过的、被预算压下的返回 None。urgent 不给就按 key 判（is_urgent_key）。要用户回答的事别用它，用 ask_once。"""
    state = await _reserve(pool, client, key, is_urgent_key(key) if urgent is None else urgent)
    if state != "reserved":
        if state == "budget":
            log.info("loop notify %s skipped: daily budget %s used", key, TOLD_DAILY_BUDGET)
        return None
    try:
        told = await client.tell(key, text)
    except BaseException:
        await _release(pool, key)   # 没发出去就不占额度，下一遍还能试
        raise
    async with pool.acquire() as conn:
        await conn.execute("UPDATE told SET card=$2 WHERE key=$1", key, told.get("card"))
    return told


tell_once = notify_once   # 老名字：notify.py、schedule.py、命令行还在用


def ask_text(title: str, why: str, options: list[str]) -> str:
    """没有规则接 inquire.ask 事件时，退回成一条带编号选项的提醒：至少能在 QQ 里看到问的是什么、怎么答。"""
    lines = [f"【虹夏问你】{title}"]
    if why:
        lines.append(f"（{why[:200]}）")
    lines += [f"{i}. {o}" for i, o in enumerate(options, 1)]
    lines.append("直接回我这句就行。" if not options else "回编号或直接说你的想法都行。")
    return "\n".join(lines)


async def ask_once(pool: asyncpg.Pool, client: LoopClient, key: str, title: str, why: str, options: list[str], *, urgent: bool = False) -> dict[str, Any] | None:
    """向用户发一个要回答的问题。中台只有「agent 回执里交 ask」才会开可答的 open 卡，来源不能直接建；
    所以这里发一个 inquire.ask 事件，中台有规则接（routed 非空）就由规则开 open 卡，用户在爱丽丝/桌面上回答能核销；
    没有规则接，退回成 notify_once 的单向提醒（问题和选项在文字里，回答走箱庭那张叩问卡）。
    同一个 key 一天只发一次；受每日预算管。返回 {"mode": "ask"|"notice", ...}，记过的、被预算压下的返回 None。"""
    state = await _reserve(pool, client, key, urgent)
    if state != "reserved":
        if state == "budget":
            log.info("loop ask %s skipped: daily budget %s used", key, TOLD_DAILY_BUDGET)
        return None
    hk = hub_key(key)
    try:
        ev = await client.event(id=hk, type="inquire.ask", subject=hk, summary=title[:200],
                                detail=json.dumps({"title": title, "why": why, "options": options}, ensure_ascii=False))
        if ev.get("routed"):
            out: dict[str, Any] = {"mode": "ask", "event": ev.get("event"), "routed": ev["routed"]}
        else:
            told = await client.tell(key, ask_text(title, why, options))
            out = {"mode": "notice", "card": told.get("card")}
    except BaseException:
        await _release(pool, key)
        raise
    async with pool.acquire() as conn:
        await conn.execute("UPDATE told SET card=$2 WHERE key=$1", key, out.get("card"))
    return out


async def archive_noise(pool: asyncpg.Pool, *, days: int = 3) -> int:
    """收起攒着没人看的旧提醒：中台推来的提醒（notice）卡片，超过 days 天还开着的，在「人生」这边标成已收起，不再占「等你处理」。
    只动本地存的副本，不改中台；提问（ask）卡不动，那是在等人回答。返回收起了几张。"""
    async with pool.acquire() as conn:
        rows = await conn.fetch(
            """UPDATE loop_cards SET state='closed', result=CASE WHEN result IS NULL OR result='' THEN '已收起：超过 ' || $1::text || ' 天没处理的提醒' ELSE result END, updated_at=now()
               WHERE kind='notice' AND state='open' AND received_at < now() - make_interval(days => $1) RETURNING id""", days)
    return len(rows)


WATCH_TELL_OWNER_AFTER = timedelta(hours=2)   # 连不上先交给虹夏；连着坏了这么久还没好才告诉本人（短暂抖动、重启不再打扰他）
WATCH_FLAP_WINDOW = timedelta(hours=3)        # 同一目标 3 小时内反复上下线抖动时降为静默记录，避免每小时把虹夏叫醒空烧算力
HANDED_TO_HER = -2                            # watch_state.card_id：已经交给虹夏、还没告诉本人


async def _hand_watch_to_her(pool: asyncpg.Pool, sealer: Any, *, kind: str, value: str, since: datetime, title: str, text: str) -> None:
    from . import events
    short = _short(value)
    async with pool.acquire() as conn:
        recent_same = int(await conn.fetchval(
            """SELECT count(*) FROM events
               WHERE source = 'watch'
                 AND kind = $1
                 AND external_id LIKE $2
                 AND occurred_at >= now() - $3::interval""",
            kind,
            f"{kind}-{short}-%",
            WATCH_FLAP_WINDOW,
        ) or 0)
        # 外部测试/抖动地址（含 staging）或 3 小时内已反复上下线过：仍记进事件留痕，但标 quiet 不再每小时唤醒虹夏空转
        is_staging = "staging" in value.lower()
        urgency = "quiet" if (recent_same >= 1 or (is_staging and kind == "up")) else "normal"
        await events.ingest(conn, sealer, source="watch", kind=kind, external_id=f"{kind}-{short}-{since:%Y%m%d%H%M}",
                            title=title[:200], urgency=urgency, actor="watch",
                            payload={"target": value, "since": since.isoformat(), "text": text[:1000], "flapping_suppressed": urgency == "quiet"})


async def watch_once(pool: asyncpg.Pool, client: LoopClient, nenrin: NenrinClient, settings: Settings, today_: date, *,
                     probe=probing.probe, now: datetime | None = None, sealer: Any = None) -> dict[str, Any]:
    """探一遍、看一遍到期。返回这一遍发了什么，测试和日志用。
    sealer 给了：连不上先记成事件交给虹夏（handed），连着坏了 WATCH_TELL_OWNER_AFTER 还没好才告诉本人；没给就和以前一样当场告诉本人。"""
    now = now or datetime.now(timezone.utc)
    sent: dict[str, Any] = {"down": [], "recovered": [], "renew": []}
    if sealer is not None:
        sent["handed"] = []
    graph = await nenrin.graph(views.GRAPH_TYPES)
    targets = views.watch_targets(graph, quiet_hosts=settings.watch_quiet_hosts)
    active_targets = [t for t in targets if t["alert"]]
    accounts = views.resources(graph, today_)["accounts"]
    active_keys = [t["value"] for t in active_targets]
    # 已标记「不提醒 / 按需开」或已从年轮移除的地址：直接从 watch_state 清掉，也不再反复发探针污染 probe_history
    async with pool.acquire() as conn:
        if active_keys:
            await conn.execute("DELETE FROM watch_state WHERE NOT (key = ANY($1::text[]))", active_keys)
        else:
            await conn.execute("DELETE FROM watch_state")
    results = await probe(active_keys) if active_keys else {}
    if probe is probing.probe and results:
        await probing.record(pool, results)
    for t in active_targets:
        key = t["value"]
        r = results.get(t["value"]) or {"state": "skip"}
        if r["state"] == "skip":
            continue
        async with pool.acquire() as conn:
            row = await conn.fetchrow("SELECT fails, since, card_id FROM watch_state WHERE key=$1", t["value"])
            if r["state"] == "up":
                if row and row["card_id"] == HANDED_TO_HER:   # 只交给过虹夏、没告诉过本人：恢复也只告诉她
                    if sealer is not None:
                        minutes = int((now - row["since"]).total_seconds() // 60) if row["since"] else 0
                        await _hand_watch_to_her(pool, sealer, kind="up", value=t["value"], since=row["since"] or now,
                                                 title=f"{'、'.join(t['services'])} 恢复了",
                                                 text=f"{t['value']} 恢复了，前后断了约 {minutes} 分钟。")
                elif row and row["card_id"]:  # 发过离线提醒才报恢复；tell 发出的通知生来就是结案状态，不能改，只能再说一声
                    minutes = int((now - row["since"]).total_seconds() // 60) if row["since"] else 0
                    try:
                        await notify_once(pool, client, up_key(t["value"], row["since"] or now), f"{'、'.join(t['services'])} 恢复了：{t['value']}，前后断了约 {minutes} 分钟。", urgent=True)
                        sent["recovered"].append(t["value"])
                    except LoopError as exc:
                        log.warning("loop tell up %s: %s", t["value"], exc)
                await conn.execute("DELETE FROM watch_state WHERE key=$1", t["value"])
                continue
            fails = (row["fails"] if row else 0) + 1
            since = row["since"] if row and row["since"] else now
            card_id = row["card_id"] if row else None
            detail = r.get("detail") or ""
            status = f"HTTP {r['status']}" if r.get("status") else ""
            text = (f"{'、'.join(t['services'])} 连不上：{t['value']}。"
                    f"从 {since.astimezone(ZoneInfo(settings.timezone)):%m-%d %H:%M} 起连续 {fails} 次探测失败（{'，'.join(x for x in (status, detail) if x)}）。"
                    "恢复了会再说一声。按需开的服务不想收提醒，跟 agent 说一声「某某不提醒」。")
            if sealer is not None and fails >= settings.watch_fails_to_alert and card_id is None and t["alert"]:
                # 先交给虹夏：她去看是抖动、要重启，还是本来就是按需开的；本人先不打扰
                await _hand_watch_to_her(pool, sealer, kind="down", value=t["value"], since=since,
                                         title=f"{'、'.join(t['services'])} 连不上", text=text)
                card_id = HANDED_TO_HER
                sent["handed"].append(t["value"])
            elif fails >= settings.watch_fails_to_alert and t["alert"] and (
                    card_id is None or (card_id == HANDED_TO_HER and now - since >= WATCH_TELL_OWNER_AFTER)):
                dk = down_key(t["value"], since)
                try:
                    told = await notify_once(pool, client, dk, text, urgent=True)
                    if told is not None:
                        card_id = told.get("card") or -1
                        sent["down"].append(t["value"])
                    elif await conn.fetchval("SELECT 1 FROM told WHERE key=$1", dk):
                        # 确实已在 told 里发过（duplicate）才标已发；预算压下的绝不假标 -1
                        card_id = -1
                except LoopError as exc:
                    log.warning("loop tell down %s: %s", t["value"], exc)
            await conn.execute(
                """INSERT INTO watch_state(key, fails, since, card_id) VALUES ($1, $2, $3, $4)
                   ON CONFLICT (key) DO UPDATE SET fails=EXCLUDED.fails, since=EXCLUDED.since, card_id=EXCLUDED.card_id, updated_at=now()""",
                t["value"], fails, since, card_id,
            )
    thresholds = [int(x) for x in settings.renew_thresholds.split(",") if x.strip()]
    for a in accounts:
        if a["days_left"] is None:
            continue
        t = renew_threshold(a["days_left"], thresholds)
        if t is None:
            continue
        try:
            told = await notify_once(pool, client, renew_key(a["name"], a["renews_on"], t), renew_text(a, t))
            if told and not told.get("duplicate"):
                sent["renew"].append(a["name"])
        except LoopError as exc:
            log.warning("loop tell renew %s: %s", a["name"], exc)
    return sent


async def run_watch(pool: asyncpg.Pool, client: LoopClient, nenrin: NenrinClient, settings: Settings, today_fn, sealer: Any = None) -> None:
    await anyio.sleep(30)  # 等通道先连上
    while True:
        try:
            sent = await watch_once(pool, client, nenrin, settings, today_fn(), sealer=sealer)
            if any(sent.values()):
                log.info("loop watch sent %s", sent)
            async with pool.acquire() as conn:
                await heartbeat(conn, "watch")
        except NenrinError as exc:
            log.warning("loop watch: %s", exc)
        except Exception:  # noqa: BLE001 — 盯梢挂了不能拖垮服务
            log.exception("loop watch failed")
        await anyio.sleep(settings.watch_interval_seconds)
