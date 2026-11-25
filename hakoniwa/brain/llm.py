"""模型客户端。两种接口都转成同一种内部格式：

    reply = await client.chat(model, system, messages, tools)
    reply.text / reply.tool_calls [ToolCall(id, name, args)] / reply.tokens_in / reply.tokens_out

messages 用 OpenAI 的形状（role: user / assistant / tool），Anthropic 那边在这里翻译。
配置（地址、key、模型）存在 settings 表，key 用 seal.py 加密；网页设置页改，不用重启。
"""

from __future__ import annotations

import asyncio
import json
import logging
import random
import anyio
import re
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any

import asyncpg
import httpx

from .. import ops_health, viewer
from ..seal import Sealer

log = logging.getLogger("hakoniwa.llm")

KEYS = ("llm.kind", "llm.base_url", "llm.api_key", "llm.model_deep", "llm.model_fast", "llm.model_image", "llm.model_chat", "llm.model_review", "llm.enabled")
DEFAULTS = {"llm.kind": "openai", "llm.base_url": "", "llm.model_deep": "", "llm.model_fast": "", "llm.model_image": "", "llm.model_review": "", "llm.enabled": "false"}


def backoff(attempt: int) -> float:
    """重试间隔：0.5s、1.5s、4.5s 加一点抖动。"""
    return 0.5 * 3 ** attempt + random.random() * 0.3


MAX_THINKING_BUDGET = 64000


class LLMError(Exception):
    pass


def _payload_blob(data: Any) -> str:
    try:
        return json.dumps(data, ensure_ascii=False)[:200]
    except (TypeError, ValueError):
        return str(data)[:200]


def _model_json(response: httpx.Response) -> Any:
    """HTTP 200 但正文不是 JSON，和缺 choices 一样，是协议结构，不是内容拦截。"""
    try:
        return response.json()
    except ValueError as exc:
        snippet = (response.text or "")[:200]
        raise LLMError(f"网关回的不是模型回复（缺 choices 或 message）：{snippet}") from exc


def _payload_is_content_filter(data: Any) -> bool:
    """只看网关自己的 error / finish_reason，不看模型正文，避免正文里碰巧出现这些词被当成拦截。"""
    if not isinstance(data, dict):
        return False
    finish = ""
    choices = data.get("choices")
    if isinstance(choices, list) and choices and isinstance(choices[0], dict):
        finish = str(choices[0].get("finish_reason") or "")
    err = data.get("error")
    blob = " ".join(str(x).lower() for x in (err, finish, data.get("code"), data.get("type")))
    return any(h in blob for h in ("content_filter", "content filter", "prohibited"))


class RetryableStreamStatus(LLMError):
    """HTTP rejection before any response data; safe to retry."""


PUBLIC_REPLY_UNAVAILABLE = "这段回复混入了内部草稿，暂未展示。请让她重新回答。"


_CODE_BLOCK_RE = re.compile(r"```[^\n`]*\n.*?```|`[^`\n]+`", re.S)
_PAIRED_THINK_RE = re.compile(r"<(think|thinking|analysis)\b[^>]*>.*?</\1\s*>", re.I | re.S)
_OPEN_THINK_TAIL_RE = re.compile(r"<(?:think|thinking|analysis)\b[^>]*>.*$", re.I | re.S)


def _mask_code_spans(text: str) -> tuple[str, list[str]]:
    if "`" not in text:
        return text, []
    kept: list[str] = []

    def _hide(m: re.Match[str]) -> str:
        kept.append(m.group(0))
        return f"\ue010{len(kept) - 1}\ue011"

    return _CODE_BLOCK_RE.sub(_hide, text), kept


def _unmask_code_spans(text: str, kept: list[str]) -> str:
    for idx, orig in enumerate(kept):
        text = text.replace(f"\ue010{idx}\ue011", orig)
    return text


def visible_reply(text: str, *, streaming: bool = False) -> str:
    """公开回复展示边界：保护代码块、剥离成对思维标签；不再用前缀猜测吞掉正常英文回复，也不再因标签误判整篇毁稿。"""
    if not text:
        return ""
    if streaming:
        masked, kept = _mask_code_spans(text)
        cleaned = _PAIRED_THINK_RE.sub("", masked)
        cleaned = _OPEN_THINK_TAIL_RE.sub("", cleaned)
        if "<" in cleaned and cleaned.rfind("<") > cleaned.rfind(">"):
            tail = cleaned[cleaned.rfind("<"):].lower()
            if any(tag.startswith(tail) for tag in ("<think", "<thinking", "<analysis", "</think", "</thinking", "</analysis")):
                cleaned = cleaned[:cleaned.rfind("<")]
        return _unmask_code_spans(cleaned, kept).strip()
    return public_text(text)


def public_text(text: str) -> str:
    """屏蔽 Markdown 代码块后，剥离块外成对或未闭合的 <think>/<thinking>/<analysis> 思维标签，绝不抛异常整篇销毁合法回复。"""
    if not text:
        return ""
    masked, kept = _mask_code_spans(text)
    cleaned = _PAIRED_THINK_RE.sub("", masked)
    cleaned = _OPEN_THINK_TAIL_RE.sub("", cleaned)
    return _unmask_code_spans(cleaned, kept).strip()


def _check_tool_text(value: Any) -> None:
    """保留兼容钩子：不再因参数中含标签字符粗暴中止工具执行。"""
    del value


@dataclass
class ToolCall:
    id: str
    name: str
    args: dict[str, Any]


@dataclass
class Reply:
    text: str = ""
    tool_calls: list[ToolCall] = field(default_factory=list)
    tokens_in: int = 0
    tokens_out: int = 0
    raw_assistant: dict[str, Any] = field(default_factory=dict)  # 原样放回对话里的那条 assistant 消息
    finish: str = ""          # 为什么停：stop / tool_calls / length（被输出上限截断，推理模型常把额度花在思考上）

    @property
    def truncated(self) -> bool:
        return self.finish in ("length", "max_tokens")


@dataclass
class Config:
    kind: str
    base_url: str
    api_key: str
    model_deep: str
    model_fast: str
    enabled: bool
    model_image: str = ""
    model_chat: str = ""    # 助手在家里那台机器上跟他说话用的模型；空着就用她那边自己的挡位
    model_review: str = ""  # 录音清洗、切场与复盘剖析模型；空着就跟深想模型（2026-11-25 用户自选）

    @property
    def ready(self) -> bool:
        return self.enabled and bool(self.base_url and self.api_key and (self.model_deep or self.model_fast or self.model_review))

    def model(self, deep: bool) -> str:
        return (self.model_deep or self.model_fast) if deep else (self.model_fast or self.model_deep)

    def review_model(self) -> str:
        return self.model_review or self.model(deep=True)


async def load_config(conn: asyncpg.Connection, sealer: Sealer) -> Config:
    rows = {r["key"]: r["value"] for r in await conn.fetch("SELECT key, value FROM settings WHERE key = ANY($1::text[])", list(KEYS))}
    v = {k: rows.get(k, DEFAULTS.get(k, "")) for k in KEYS}
    return Config(kind=v["llm.kind"], base_url=v["llm.base_url"].rstrip("/"), api_key=sealer.open(v["llm.api_key"]) if v["llm.api_key"] else "",
                  model_deep=v["llm.model_deep"], model_fast=v["llm.model_fast"], model_image=v["llm.model_image"],
                  model_chat=v["llm.model_chat"], model_review=v["llm.model_review"], enabled=v["llm.enabled"] == "true")


async def save_config(conn: asyncpg.Connection, sealer: Sealer, data: dict[str, Any], who: str) -> None:
    for k, raw in data.items():
        key = f"llm.{k}"
        if key not in KEYS:
            raise LLMError(f"没有这个设置：{k}")
        val = str(raw).strip() if not isinstance(raw, bool) else ("true" if raw else "false")
        if key == "llm.kind" and val not in ("openai", "anthropic"):
            raise LLMError("接口只能是 openai 或 anthropic")
        if key == "llm.base_url" and val and not val.startswith(("https://", "http://127.0.0.1", "http://localhost")):
            raise LLMError("地址要是 https，或者本机地址")
        if key == "llm.api_key":
            if not val:
                continue  # 空的表示不改
            val = sealer.seal(val)
        await conn.execute("""INSERT INTO settings(key, value, updated_by) VALUES ($1, $2, $3)
                              ON CONFLICT (key) DO UPDATE SET value=EXCLUDED.value, updated_by=EXCLUDED.updated_by, updated_at=now()""", key, val, who)


def public_config(c: Config) -> dict[str, Any]:
    """给网页看的：key 只说有没有、尾巴四位。"""
    return {"kind": c.kind, "base_url": c.base_url, "has_key": bool(c.api_key), "key_tail": c.api_key[-4:] if c.api_key else "",
            "model_deep": c.model_deep, "model_fast": c.model_fast, "model_image": c.model_image, "model_chat": c.model_chat,
            "model_review": c.model_review, "enabled": c.enabled, "ready": c.ready}


_MODEL_CONFIG_FAULT_RE = re.compile(
    r"model_not_found|unknown provider|does not exist|invalid[_ ]model|unsupported model|"
    r"auth_unavailable|no auth available|model_cooldown",
    re.I,
)


def _is_gateway_fault(exc: LLMError) -> bool:
    """这次失败算不算「模型网关/模型配置坏了」。内容被拦截、请求太长或单条参数不对（400 / 413 / 422）不算；
    但 400 里明确报模型下线、找不到 provider 或账号不可用的必须计入故障。"""
    msg = str(exc)
    if "内容被网关拦截" in msg:
        return False
    m = re.match(r"网关返回 (\d+)", msg)
    if m and m.group(1) in ("400", "413", "422"):
        return bool(_MODEL_CONFIG_FAULT_RE.search(msg))
    return True


# ---------- 记账：每次调模型记一行，每日上限在这里查（docs/backend-standard.md 规范 8） ----------
# 记在 model_calls 表（迁移 095）。设置页的「用量」读这张表；助手在 agent_host_15 的对话不经这里，不算在内。
BUDGET_KEY = "butler.daily_tokens"   # 每日上限（输入加输出），设置页填，和 runner.get_prefs 读的是同一个设置
BACKGROUND_SHARE = 0.8               # 后台最多用到上限的八成，留两成给用户亲自发起的（和旧大脑 runner 的口径一样）
UNKNOWN = "unknown"
# 用户亲自发起、正在等结果的：到了上限照常调。其余（定时、自动、顺手）算后台，到了上限不再调。
INTERACTIVE_PURPOSES = frozenset({"nexts.draft", "plain.reword", "attachments.read", "image.atelier", "music.song_art", "music.lyrics_pick"})
# 生图（space_wallpaper.py 那一处出口）也记进 model_calls，但走的是网关另一份额度：不算进每日上限（over_budget 里排除）。
IMAGE_PREFIX = "image."
PURPOSE_LABELS = {
    "mail.extract": "收信抽取", "review.analyze": "复盘剖析", "review.mentor": "复盘点评", "review.clean": "录音清洗",
    "chat.title": "起标题", "handoff.notes": "交付说明", "nexts.draft": "改写待办", "plain.reword": "卡片改写",
    "attachments.read": "读附件", "insights.refresh": "App 洞察", "insights.offer": "顺手提议", "growth.judge": "评她提的规矩",
    "music.say": "音乐·说一句", "music.bring": "音乐·带歌", "music.picks": "音乐·挑歌", "backfill.extract": "回填抽取",
    "insight.propose": "洞察提炼", "brain.local": "旧大脑（云端跑的一轮）",
    "image.atelier": "画桌生图", "image.song_art": "曲绘生图", "music.song_art": "曲绘·读歌写分镜",
    "music.lyrics_check": "歌词·核对", "music.lyrics_pick": "歌词·换一份时核对", "image.nijika": "助手画图", "image.wallpaper": "壁纸生图",
    UNKNOWN: "没标来源的",
}
SCOPE_NOTE = "含收信抽取、复盘、起标题等箱庭这边每一次调模型；不含助手在家里那台机器上的对话（她那边不经箱庭的模型网关记账）"
OVER_BUDGET = "到了每日上限，没调"


class OverBudget(LLMError):
    """今天后台的额度用完了：这一次没调模型。"""


def _pool() -> Any:
    """记账用的连接池：和故障表同一个（ops_health.bind_pool，服务进程和收信、复盘这些定时命令起来时都绑了）。
    没绑（测试、一次性脚本）就不记、不查上限。

    池是绑在哪个事件循环上建的就只能在哪个循环里用（asyncpg）。调用方不在那个循环里时（测试里 TestClient
    的服务跑在另一个线程、测试自己的循环里直接调 LLM），这一次不记、不查，免得抛「attached to a different loop」
    把调用方也拖垮（2026-11-15 tests/test_upgrades.py 两条因此红）。线上服务和定时命令都是同一个循环，不受影响。"""
    pool = getattr(ops_health, "_pool", None)
    if pool is None:
        return None
    bound = getattr(pool, "_loop", None)
    try:
        running = asyncio.get_running_loop()
    except RuntimeError:
        return None
    return pool if bound is None or bound is running else None


async def daily_cap(conn: asyncpg.Connection) -> int | None:
    raw = await conn.fetchval("SELECT value FROM settings WHERE key=$1", BUDGET_KEY) or ""
    return int(raw) if raw.isdigit() and int(raw) > 0 else None


def _day_start() -> datetime:
    from .. import clock
    return clock.start_of_day(clock.today())


async def over_budget(conn: asyncpg.Connection) -> str | None:
    """2026-11-23 落实用户决定 （「token 完全不用省」）：保留 model_calls 记账观测，不再因每日上限阻断后台模型调用。"""
    del conn
    return None


async def _record(purpose: str, interactive: bool, model: str, tin: int, tout: int, ok: bool, error: str | None) -> None:
    pool = _pool()
    if pool is None:
        return
    if not viewer.writes_allowed():   # 只读旁观请求里的连接是只读的，记账写不进，只会在日志里留一条报错
        return
    try:
        async with pool.acquire() as conn:
            await conn.execute("""INSERT INTO model_calls(purpose, interactive, model, tokens_in, tokens_out, ok, error)
                                  VALUES ($1, $2, $3, $4, $5, $6, $7)""", purpose, interactive, model or "", int(tin or 0), int(tout or 0), ok,
                               (error or "")[:300] or None)
    except Exception:  # noqa: BLE001 — 记账写不进不该挡住调用方
        log.exception("model_calls: 记账没写进去")


async def record_call(purpose: str, model: str, tokens_in: int, tokens_out: int, ok: bool, error: str | None) -> None:
    """不经 LLM.chat 的模型调用（生图）在这里记一行。是否算用户亲自发起按 INTERACTIVE_PURPOSES 判。"""
    await _record(purpose or UNKNOWN, purpose in INTERACTIVE_PURPOSES, model, tokens_in, tokens_out, ok, error)


async def usage(conn: asyncpg.Connection, start: datetime | None = None) -> dict[str, Any]:
    """设置页的「用量」：今天（用户时区零点起）和近 7 天，按调用方分开，token 是输入加输出。
    by_purpose 的键是调用方标签（mail.extract……）；by_job 是同一份按给人看的叫法（旧设置页拿键直接显示）。
    runs 是真的调到模型的次数（到了上限没调的不算）。"""
    start = start or _day_start()
    rows = await conn.fetch(
        """SELECT purpose, interactive, at >= $1 AS today, count(*) FILTER (WHERE error IS DISTINCT FROM $3) AS calls,
                  coalesce(sum(tokens_in + tokens_out), 0) AS tokens
           FROM model_calls WHERE at >= $2 GROUP BY 1, 2, 3""", start, start - timedelta(days=6), OVER_BUDGET)
    out: dict[str, Any] = {span: {"tokens": 0, "runs": 0, "by_job": {}, "by_purpose": {}} for span in ("today", "week")}
    out["today"] |= {"interactive_tokens": 0, "background_tokens": 0}
    for r in rows:
        tokens, calls = int(r["tokens"]), int(r["calls"])
        for span in (["today", "week"] if r["today"] else ["week"]):
            s = out[span]
            s["tokens"] += tokens
            s["runs"] += calls
            for key, bucket in ((r["purpose"], "by_purpose"), (PURPOSE_LABELS.get(r["purpose"], r["purpose"]), "by_job")):
                j = s[bucket].setdefault(key, {"tokens": 0, "runs": 0})
                j["tokens"] += tokens
                j["runs"] += calls
        if r["today"]:
            out["today"]["interactive_tokens" if r["interactive"] else "background_tokens"] += tokens
    out["daily_tokens"] = await daily_cap(conn)
    out["scope_note"] = SCOPE_NOTE
    return out


class LLM:
    def __init__(self, cfg: Config, transport: httpx.AsyncBaseTransport | None = None, timeout: float = 180.0, *,
                 purpose: str = UNKNOWN, interactive: bool | None = None):
        """purpose 是记账用的调用方标签（见 PURPOSE_LABELS）；interactive 不传就按 INTERACTIVE_PURPOSES 判。"""
        self.cfg = cfg
        self.purpose = purpose or UNKNOWN
        self.interactive = interactive
        self._limit_key: str | None = "max_tokens"
        headers = {"Authorization": f"Bearer {cfg.api_key}"} if cfg.kind == "openai" else {"x-api-key": cfg.api_key, "anthropic-version": "2023-06-01"}
        self.http = httpx.AsyncClient(base_url=cfg.base_url, timeout=httpx.Timeout(timeout, connect=10.0), transport=transport, headers=headers | {"User-Agent": "hakoniwa-butler"})

    async def aclose(self) -> None:
        await self.http.aclose()

    async def models(self) -> list[str]:
        try:
            r = await self.http.get("/models")
        except httpx.HTTPError as exc:
            raise LLMError(f"网关连不上：{type(exc).__name__}") from exc
        if r.status_code >= 400:
            raise LLMError(f"网关返回 {r.status_code}：{r.text[:200]}")
        return sorted({m.get("id") for m in r.json().get("data", []) if m.get("id")})

    async def slots(self) -> dict[str, dict[str, Any]]:
        """只读拉取网关 /slots 槽位映射（不支持 /slots 的网关静默返回空字典）。"""
        try:
            r = await self.http.get("/slots", timeout=3.0)
        except httpx.HTTPError:
            return {}
        if r.status_code >= 400:
            return {}
        try:
            data = r.json().get("data", [])
        except Exception:
            return {}
        out: dict[str, dict[str, Any]] = {}
        for item in data if isinstance(data, list) else []:
            if not isinstance(item, dict):
                continue
            sid = str(item.get("id") or "").strip()
            if sid:
                out[sid] = {
                    "id": sid,
                    "system": str(item.get("system") or ""),
                    "label": str(item.get("label") or ""),
                    "kind": str(item.get("kind") or ""),
                    "model": str(item.get("model") or ""),
                    "fallbacks": [str(x) for x in (item.get("fallbacks") or []) if isinstance(x, str) and x.strip()],
                    "enabled": bool(item.get("enabled", True)),
                }
        return out

    async def chat(self, model: str, system: str, messages: list[dict[str, Any]], tools: list[dict[str, Any]], max_tokens: int = 8192, on_text=None,
                   *, purpose: str | None = None, interactive: bool | None = None) -> Reply:
        """调一次模型（可能内部重试）。每次记一行用量；不再因每日上限阻断调用。"""
        purpose = purpose or self.purpose
        if interactive is None:
            interactive = self.interactive if self.interactive is not None else purpose in INTERACTIVE_PURPOSES
        try:
            reply = await self._chat(model, system, messages, tools, max_tokens, on_text)
        except LLMError as exc:
            await _record(purpose, interactive, model, 0, 0, False, str(exc))
            raise
        await _record(purpose, interactive, model, reply.tokens_in, reply.tokens_out, True, None)
        return reply

    async def _chat(self, model: str, system: str, messages: list[dict[str, Any]], tools: list[dict[str, Any]], max_tokens: int, on_text) -> Reply:
        tin = tout = 0
        method = self._anthropic if self.cfg.kind == "anthropic" else self._openai
        self.on_text = on_text
        if on_text:
            await on_text("")
        reply = await self._gateway(method, model, system, messages, tools, max_tokens)
        tin += reply.tokens_in
        tout += reply.tokens_out
        if not tools and not reply.text.strip() and not reply.tool_calls and reply.finish == "length" and max_tokens < MAX_THINKING_BUDGET:
            # 网关上的模型先思考，思考也算输出额度：额度小时全被思考用掉，正文是空的。加大额度再要一次，免得调用方拿到空字符串。
            max_tokens = min(MAX_THINKING_BUDGET, max(max_tokens * 4, 16000))
            reply = await self._gateway(method, model, system, messages, tools, max_tokens)
            tin += reply.tokens_in
            tout += reply.tokens_out
        reply.text = public_text(reply.text)
        for call in reply.tool_calls:
            _check_tool_text(call.args)
        if on_text:
            await on_text(reply.text)
        reply.raw_assistant["content"] = reply.text
        reply.tokens_in, reply.tokens_out = tin, tout
        return reply

    async def _gateway(self, method, *args) -> Reply:
        """调一次网关，顺手把通不通记进故障表（ops_health 的「模型网关」）。
        失败每次都记；成功只在上一次是失败或隔了一段时间才写库（ops_health.note），不拖慢平时的调用。"""
        try:
            reply = await method(*args)
        except LLMError as exc:
            if _is_gateway_fault(exc):
                await ops_health.note("model", False, str(exc))
            raise
        await ops_health.note("model", True)
        return reply

    async def _post(self, path: str, body: dict[str, Any]) -> dict[str, Any]:
        last: Exception | None = None
        for attempt in range(3):
            try:
                if getattr(self, "on_text", None):
                    return await self._stream(path, body)
                r = await self.http.post(path, json=body)
            except RetryableStreamStatus:
                if attempt == 2:
                    raise
                await anyio.sleep(0.25 * 2**attempt)
                continue
            except httpx.HTTPError as exc:
                # 给人看的原因不带异常类名（原来是「模型流连接中断：ConnectError」）；类名留在异常链和日志里
                reason = "连不上模型网关，可能是网关没开或网络断了" if isinstance(exc, (httpx.ConnectError, httpx.ConnectTimeout)) else "模型回到一半连接断了"
                if getattr(self, "on_text", None):
                    raise LLMError(reason) from exc
                last = LLMError(reason)
                await anyio.sleep(backoff(attempt))
                continue
            if r.status_code in (429, 500, 502, 503, 504, 529) and attempt < 2:
                last = LLMError(f"网关忙：{r.status_code}")
                await anyio.sleep(backoff(attempt))   # 429 时三连击只会更忙：隔 0.5s、1.5s 再试
                continue
            if r.status_code >= 400:
                raise LLMError(f"网关返回 {r.status_code}：{r.text[:300]}")
            return _model_json(r)
        raise last or LLMError("网关没响应")

    async def _stream(self, path, body):
        """Read provider SSE as it arrives; never expose reasoning or partial tool arguments."""
        body = body | {"stream": True}
        if path == "/chat/completions":
            body["stream_options"] = {"include_usage": True}
        text, calls, blocks, usage, finish = "", {}, {}, {}, ""
        ended = False
        async with self.http.stream("POST", path, json=body) as r:
            if r.status_code >= 400:
                await r.aread()
                if r.status_code in (429, 500, 502, 503, 504, 529):
                    raise RetryableStreamStatus(f"网关忙：{r.status_code}")
                raise LLMError(f"网关返回 {r.status_code}：{r.text[:300]}")
            if "text/event-stream" not in r.headers.get("content-type", ""):
                await r.aread()
                return _model_json(r)  # Compatible gateways may ignore stream; no fake typing.
            async for line in r.aiter_lines():
                if not line.startswith("data:"):
                    continue
                raw = line[5:].strip()
                if raw == "[DONE]":
                    ended = True
                    break
                if not raw:
                    continue
                try:
                    event = json.loads(raw)
                except ValueError as exc:
                    raise LLMError("模型流返回了无效数据") from exc
                if event.get("error") or event.get("type") == "error":
                    raise LLMError("模型流中断，请查看本轮结果后再试")
                if path == "/chat/completions":
                    usage.update(event.get("usage") or {})
                    for choice in event.get("choices", []):
                        if choice.get("index", 0) != 0:
                            continue
                        delta = choice.get("delta") or {}
                        text += delta.get("content") or ""
                        for call in delta.get("tool_calls") or []:
                            entry = calls.setdefault(call["index"], {"id": "", "type": "function", "function": {"name": "", "arguments": ""}})
                            entry["id"] += call.get("id") or ""
                            for key in ("name", "arguments"):
                                entry["function"][key] += call.get("function", {}).get(key) or ""
                        if choice.get("finish_reason"):
                            finish = choice["finish_reason"]
                            ended = True
                else:
                    kind = event.get("type")
                    if kind == "message_start":
                        usage.update(event.get("message", {}).get("usage") or {})
                    elif kind == "content_block_start":
                        b = event["content_block"]
                        if b.get("type") in ("text", "tool_use"):
                            blocks[event["index"]] = dict(b)
                    elif kind == "content_block_delta":
                        d = event.get("delta", {})
                        b = blocks.get(event["index"])
                        if b is not None and d.get("type") == "text_delta":
                            b["text"] = b.get("text", "") + d.get("text", "")
                        elif b is not None and d.get("type") == "input_json_delta":
                            b["_json"] = b.get("_json", "") + d.get("partial_json", "")
                    elif kind == "message_delta":
                        usage.update(event.get("usage") or {})
                        finish = event.get("delta", {}).get("stop_reason") or finish
                    elif kind == "message_stop":
                        ended = True
                    text = "".join(b.get("text", "") for b in blocks.values() if b.get("type") == "text")
                # 仅剥离进行中的思维标签；正常中英文正文实时逐字流式推送，不再截留短英文开头。
                shown = visible_reply(text, streaming=True)
                if shown:
                    await self.on_text(shown)
            if not ended:
                raise LLMError("模型流意外断开，回复尚未完成")
        if path == "/chat/completions":
            return {"choices": [{"message": {"content": text, "tool_calls": list(calls.values())}, "finish_reason": finish}], "usage": usage}
        for b in blocks.values():
            if b.get("type") == "tool_use":
                try:
                    b["input"] = json.loads(b.pop("_json", "{}"))
                except ValueError:
                    b["input"] = {"_unparsed": b.pop("_json", "")}
        return {"content": list(blocks.values()), "usage": usage, "stop_reason": finish}

    async def _openai(self, model, system, messages, tools, max_tokens) -> Reply:
        body: dict[str, Any] = {"model": model, "messages": [{"role": "system", "content": system}, *messages]}
        if tools:
            body["tools"] = [{"type": "function", "function": t} for t in tools]
        # 有的模型（推理类）不认 max_tokens，要 max_completion_tokens；都不认就不传，用网关的默认
        for limit_key in (self._limit_key, "max_completion_tokens", None):
            try:
                data = await self._post("/chat/completions", body | ({limit_key: max_tokens} if limit_key else {}))
                self._limit_key = limit_key
                break
            except LLMError as exc:
                if not limit_key or "max_tokens" not in str(exc) and "max_completion_tokens" not in str(exc):
                    raise
        else:  # pragma: no cover — 上面最后一次不带限制，要么成功要么抛出
            raise LLMError("网关没响应")
        blob = _payload_blob(data)
        # 缺 choices / message 是协议结构，不是内容过滤。只有结构已经坏了、且载荷标明是内容过滤时，才记成拦截。
        try:
            if not isinstance(data, dict):
                raise TypeError("response")
            choice = data["choices"][0]
            if not isinstance(choice, dict):
                raise TypeError("choice")
            msg = choice["message"]
            if not isinstance(msg, dict):
                raise TypeError("message")
        except (KeyError, IndexError, TypeError) as exc:
            if _payload_is_content_filter(data):
                raise LLMError(f"内容被网关拦截：{blob}") from exc
            raise LLMError(f"网关回的不是模型回复（缺 choices 或 message）：{blob}") from exc
        calls = []
        for c in msg.get("tool_calls") or []:
            try:
                args = json.loads(c["function"].get("arguments") or "{}")
            except json.JSONDecodeError:
                args = {"_unparsed": c["function"].get("arguments", "")}
            calls.append(ToolCall(c.get("id") or f"call_{len(calls)}", c["function"]["name"], args if isinstance(args, dict) else {"_value": args}))
        usage = data.get("usage") or {}
        content = msg.get("content") or ""
        if isinstance(content, list):  # 有的网关把正文拆成几段
            content = "".join(p.get("text", "") for p in content if isinstance(p, dict) and p.get("type", "text") in ("text", "output_text"))
        raw = {"role": "assistant", "content": content}
        if msg.get("tool_calls"):
            raw["tool_calls"] = msg["tool_calls"]
        return Reply(text=content, tool_calls=calls, tokens_in=usage.get("prompt_tokens", 0), tokens_out=usage.get("completion_tokens", 0), raw_assistant=raw,
                     finish=str(choice.get("finish_reason") or ""))

    async def _anthropic(self, model, system, messages, tools, max_tokens) -> Reply:
        conv: list[dict[str, Any]] = []
        for m in messages:  # OpenAI 形状 → Anthropic 形状
            if m["role"] == "tool":
                block = {"type": "tool_result", "tool_use_id": m["tool_call_id"], "content": m["content"]}
                if conv and conv[-1]["role"] == "user" and isinstance(conv[-1]["content"], list):
                    conv[-1]["content"].append(block)
                else:
                    conv.append({"role": "user", "content": [block]})
            elif m["role"] == "assistant" and m.get("tool_calls"):
                blocks: list[dict[str, Any]] = [{"type": "text", "text": m["content"]}] if m.get("content") else []
                for c in m["tool_calls"]:
                    blocks.append({"type": "tool_use", "id": c["id"], "name": c["function"]["name"], "input": json.loads(c["function"]["arguments"] or "{}")})
                conv.append({"role": "assistant", "content": blocks})
            else:
                conv.append({"role": m["role"], "content": m["content"]})
        body: dict[str, Any] = {"model": model, "system": system, "messages": conv, "max_tokens": max_tokens}
        if tools:
            body["tools"] = [{"name": t["name"], "description": t["description"], "input_schema": t["parameters"]} for t in tools]
        data = await self._post("/messages", body)
        text, calls, oa_calls = "", [], []
        for b in data.get("content", []):
            if b.get("type") == "text":
                text += b.get("text", "")
            elif b.get("type") == "tool_use":
                calls.append(ToolCall(b["id"], b["name"], b.get("input") or {}))
                oa_calls.append({"id": b["id"], "type": "function", "function": {"name": b["name"], "arguments": json.dumps(b.get("input") or {}, ensure_ascii=False)}})
        usage = data.get("usage") or {}
        raw = {"role": "assistant", "content": text}
        if oa_calls:
            raw["tool_calls"] = oa_calls
        return Reply(text=text, tool_calls=calls, tokens_in=usage.get("input_tokens", 0), tokens_out=usage.get("output_tokens", 0), raw_assistant=raw,
                     finish=str(data.get("stop_reason") or ""))
