"""模型客户端。两种接口都转成同一种内部格式：

    reply = await client.chat(model, system, messages, tools)
    reply.text / reply.tool_calls [ToolCall(id, name, args)] / reply.tokens_in / reply.tokens_out

messages 用 OpenAI 的形状（role: user / assistant / tool），Anthropic 那边在这里翻译。
配置（地址、key、模型）存在 settings 表，key 用 seal.py 加密；网页设置页改，不用重启。
"""

from __future__ import annotations

import asyncio
import ipaddress
import json
import logging
import random
import anyio
import re
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from time import monotonic
from typing import Any
from urllib.parse import urlparse

import asyncpg
import httpx

from .. import ops_health, viewer
from ..seal import Sealer

log = logging.getLogger("hakoniwa.llm")

KEYS = (
    "llm.kind", "llm.base_url", "llm.api_key", "llm.model_deep", "llm.model_fast",
    "llm.model_image", "llm.model_chat", "llm.model_review", "llm.model_song_art",
    "llm.fallbacks", "llm.enabled",
)
DEFAULTS = {
    "llm.kind": "openai", "llm.base_url": "", "llm.model_deep": "", "llm.model_fast": "",
    "llm.model_image": "", "llm.model_review": "", "llm.model_song_art": "",
    "llm.fallbacks": "", "llm.enabled": "false",
}


def backoff(attempt: int) -> float:
    """重试间隔：0.5s、1.5s、4.5s 加一点抖动。"""
    return 0.5 * 3 ** attempt + random.random() * 0.3


MAX_THINKING_BUDGET = 64000


class LLMError(Exception):
    def __init__(self, message: str = "", *, emitted_visible_output: bool = False):
        super().__init__(message)
        self.emitted_visible_output = bool(emitted_visible_output)


def _payload_blob(data: Any) -> str:
    try:
        return json.dumps(data, ensure_ascii=False)[:200]
    except (TypeError, ValueError):
        return str(data)[:200]


_RETRYABLE_STATUSES = frozenset({429, 500, 502, 503, 504, 520, 522, 523, 529})
_HTML_ERR_RE = re.compile(r"<!doctype\s+html|<html\b", re.I)


def _status_error(status: int, body: str, *, limit: int = 300) -> str:
    """把网关 HTTP 错误收成可读文案；HTML 错误页（如 Cloudflare 524/502）不把整段标签写进故障表和日志。"""
    raw = body or ""
    if _HTML_ERR_RE.search(raw):
        if status in (504, 524):
            return f"网关返回 {status}（上游响应超时）"
        if status in (502, 503, 520, 522, 523):
            return f"网关返回 {status}（网关暂时不可用）"
        return f"网关返回 {status}（异常页面）"
    return f"网关返回 {status}：{raw[:limit]}"


def _model_json(response: httpx.Response) -> Any:
    """HTTP 200 但正文不是 JSON，和缺 choices 一样，是协议结构，不是内容拦截。"""
    try:
        return response.json()
    except ValueError as exc:
        raw = response.text or ""
        if _HTML_ERR_RE.search(raw):
            raise LLMError("网关回的不是模型回复（返回了异常页面）") from exc
        snippet = raw[:200]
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


@dataclass(frozen=True)
class OverflowClassification:
    is_overflow: bool
    kind: str = "none"  # none | explicit | payload_too_large | silent_stop | zero_output_length
    reason: str = ""


class ContextOverflowError(LLMError):
    """上下文窗口或请求体字节上限溢出：严禁走瞬断退避重试，应转单次有界压缩恢复。"""

    def __init__(self, message: str = "", *, classification: OverflowClassification | None = None, emitted_visible_output: bool = False):
        super().__init__(message, emitted_visible_output=emitted_visible_output)
        self.classification = classification or OverflowClassification(True, "explicit", message[:160])


# 先排除限流/节流（防止把 Bedrock "ThrottlingException: Too many tokens" 误判成上下文溢出）
_NON_OVERFLOW_RE = re.compile(
    r"throttling(?:exception|\s+error)?|rate[_ ]?limit|too\s+many\s+requests|"
    r"requests\s+per\s+minute|quota\s+exceeded|insufficient_quota|servicequotaexceeded",
    re.I,
)
_PAYLOAD_TOO_LARGE_RE = re.compile(
    r"request\s+entity\s+too\s+large|payload\s+too\s+large|content\s+too\s+large|"
    r"decoded\s+body\s+exceeds\s+\d+\s+bytes|exceeds\s+(?:the\s+)?(?:maximum\s+)?(?:request\s+)?size\s+limit|"
    r"(?<![a-z0-9_])request_too_large(?![a-z0-9_])|(?<![a-z0-9_])413(?![a-z0-9_])\s*(?:payload|entity|too\s+large)",
    re.I,
)
_EXPLICIT_OVERFLOW_RE = re.compile(
    r"context[_ ]length[_ ]exceeded|maximum\s+context\s+length|prompt\s+is\s+too\s+long|"
    r"input\s+is\s+too\s+long|exceeds\s+(?:the\s+)?(?:context|token)\s+(?:window|limit|length)|"
    r"too\s+many\s+tokens|token\s+limit\s+exceeded|max_tokens_exceeded|"
    r"context\s+window\s+exceeded|reduce\s+the\s+length\s+of\s+the\s+messages|"
    r"input\s+token\s+count.*exceeds|request\s+exceeds\s+the\s+maximum\s+number\s+of\s+tokens|"
    r"prompt\s+too\s+long|context\s+size\s+exceeded",
    re.I,
)


def classify_context_overflow(
    error_text: str = "",
    *,
    status_code: int | None = None,
    finish_reason: str = "",
    tokens_in: int = 0,
    tokens_out: int = 0,
    cache_read_tokens: int = 0,
    context_window: int = 0,
) -> OverflowClassification:
    """统一上下文溢出分类器（PI-4）：先排除限流 429，再判 HTTP 413/字节超限/显式溢出/静默溢出/零输出截断。

    注意：`cache_read_tokens` 仅用于未把缓存命中并入 `tokens_in` 的原始 usage；
    若传入的是经 `normalize_prompt_usage` 归一化后的总输入（如 `Reply.tokens_in`），调用方须传 `cache_read_tokens=0` 避免重复计数。
    """
    text = str(error_text or "")
    if status_code == 429 or (text and _NON_OVERFLOW_RE.search(text)):
        return OverflowClassification(False, "none", "rate_limit_or_throttle")
    if status_code == 413 or (text and _PAYLOAD_TOO_LARGE_RE.search(text)):
        return OverflowClassification(True, "payload_too_large", "payload_or_body_size_limit")
    if text and _EXPLICIT_OVERFLOW_RE.search(text):
        return OverflowClassification(True, "explicit", "context_length_exceeded")
    fin = str(finish_reason or "").strip().lower()
    total_in = max(0, int(tokens_in or 0)) + max(0, int(cache_read_tokens or 0))
    win = max(0, int(context_window or 0))
    if win > 0 and total_in > 0:
        if fin == "stop" and total_in > win:
            return OverflowClassification(True, "silent_stop", "silent_overflow_usage_exceeds_window")
        if fin in ("length", "max_tokens") and int(tokens_out or 0) == 0 and total_in >= int(win * 0.99):
            return OverflowClassification(True, "zero_output_length", "zero_output_length_overflow")
    return OverflowClassification(False, "none", "")


def should_attempt_overflow_compaction(
    attempts_done: int,
    *,
    silent_overflow: bool = False,
    allow_continue: bool = False,
) -> bool:
    """有界单次 compact-and-retry 守门（PI-4）：严格上限 1 次；静默溢出只压缩不自动续跑。"""
    if attempts_done >= 1:
        return False
    if silent_overflow and allow_continue:
        return False
    return True


PUBLIC_REPLY_UNAVAILABLE = "这段回复混入了内部草稿，暂未展示。请让她重新回答。"


_CODE_BLOCK_RE = re.compile(r"```[^\n`]*\n.*?```|`[^`\n]+`", re.S)
_PAIRED_THINK_RE = re.compile(r"<(think|thinking|thought|analysis)\b[^>]*>.*?</\1\s*>", re.I | re.S)
_OPEN_THINK_TAIL_RE = re.compile(r"<(?:think|thinking|thought|analysis)\b[^>]*>.*$", re.I | re.S)
_PAIRED_RAW_TOOL_RE = re.compile(
    r"<((?:[a-z0-9_.-]+:)?(?:tool_call|function_call)(?:_[a-z0-9_.-]+)?)\b[^>]*>.*?</\1\s*>"
    r"|<[｜|]+DSML[｜|]+\s*([a-z0-9_.-]+)[^>\n]*>.*?(?:</[｜|]+DSML[｜|]+\s*\2\s*>|<[｜|]+DSML[｜|]+\s*/\2\s*>)"
    r"|(?:</assistant\s*>\s*)?<tool_result\b[^>]*>.*?</tool_result\s*>",
    re.I | re.S,
)
_OPEN_RAW_TOOL_TAIL_RE = re.compile(
    r"(?:</assistant\s*>\s*)?<(?:(?:[a-z0-9_.-]+:)?(?:tool_call|function_call)(?:_[a-z0-9_.-]+)?\b|[｜|]+DSML[｜|]+)[^>]*>.*$"
    r"|</assistant\s*>\s*<tool_result\b[^>]*>.*$"
    r"|</?tool_result\b[^>]*>",
    re.I | re.S,
)
_STREAM_HIDDEN_TAG_PREFIXES = (
    "<think", "<thinking", "<thought", "<analysis", "</think", "</thinking", "</thought", "</analysis",
    "<tool_call", "</tool_call", "<function_call", "</function_call", "<｜dsml", "<|dsml", "<｜｜dsml", "<||dsml",
    "</assistant", "<tool_result", "</tool_result", "<seed:tool_call",
)


def _strip_hidden_markup(masked: str) -> str:
    cleaned = _PAIRED_THINK_RE.sub("", masked)
    cleaned = _PAIRED_RAW_TOOL_RE.sub("", cleaned)
    cleaned = _OPEN_THINK_TAIL_RE.sub("", cleaned)
    return _OPEN_RAW_TOOL_TAIL_RE.sub("", cleaned)


def inspect_and_clean_reply(
    text: str,
    *,
    finish: str = "",
    has_tool_calls: bool = False,
) -> tuple[str, tuple[str, ...]]:
    """保护 Markdown 代码块后检测原始协议/思维/截断异常并返回清洗后正文与异常标签（绝不用清洗掩盖原始缺陷）。"""
    raw = text or ""
    anomalies: list[str] = []
    if raw:
        masked, kept = _mask_code_spans(raw)
        if _PAIRED_THINK_RE.search(masked) or _OPEN_THINK_TAIL_RE.search(masked):
            anomalies.append("raw_think_markup")
        if _PAIRED_RAW_TOOL_RE.search(masked) or _OPEN_RAW_TOOL_TAIL_RE.search(masked):
            anomalies.append("raw_tool_markup")
        cleaned = _unmask_code_spans(_strip_hidden_markup(masked), kept).strip()
        if raw.strip() and not cleaned and not has_tool_calls:
            anomalies.append("stripped_to_empty")
    else:
        cleaned = ""
    if finish in ("length", "max_tokens"):
        anomalies.append("truncated_length")
    return cleaned, tuple(anomalies)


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
    """公开回复展示边界：保护代码块、剥离成对思维与裸工具调用标签；不再用前缀猜测吞掉正常英文回复，也不再因标签误判整篇毁稿。"""
    if not text:
        return ""
    if streaming:
        masked, kept = _mask_code_spans(text)
        cleaned = _strip_hidden_markup(masked)
        if "<" in cleaned and cleaned.rfind("<") > cleaned.rfind(">"):
            tail = cleaned[cleaned.rfind("<"):].lower()
            if any(tag.startswith(tail) for tag in _STREAM_HIDDEN_TAG_PREFIXES):
                cleaned = cleaned[:cleaned.rfind("<")]
        return _unmask_code_spans(cleaned, kept).strip()
    return public_text(text)


def public_text(text: str) -> str:
    """屏蔽 Markdown 代码块后，剥离块外成对或未闭合思维标签及偶发裸工具标签，绝不抛异常整篇销毁合法回复。"""
    return inspect_and_clean_reply(text)[0] if text else ""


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
    cache_read_tokens: int = 0
    cache_write_tokens: int = 0
    served_model: str = ""
    raw_assistant: dict[str, Any] = field(default_factory=dict)  # 原样放回对话里的那条 assistant 消息
    finish: str = ""          # 为什么停：stop / tool_calls / length（被输出上限截断，推理模型常把额度花在思考上）
    raw_anomalies: tuple[str, ...] = ()

    @property
    def truncated(self) -> bool:
        return self.finish in ("length", "max_tokens")


def normalize_prompt_usage(usage: dict[str, Any], tokens_in: int, *, split_cache: bool = False) -> tuple[int, int, int]:
    """返回总输入、缓存读、缓存写。Anthropic 的 input_tokens 单独报告未缓存输入。"""
    details = usage.get("prompt_tokens_details") or usage.get("input_tokens_details")
    details = details if isinstance(details, dict) else {}
    read_raw = (
        usage.get("cache_read_tokens")
        or usage.get("cache_read_input_tokens")
        or details.get("cached_tokens")
        or details.get("cache_read_tokens")
        or usage.get("cached_tokens")
        or 0
    )
    write_raw = (
        usage.get("cache_write_tokens")
        or usage.get("cache_creation_input_tokens")
        or details.get("cache_write_tokens")
        or details.get("cache_creation_tokens")
        or 0
    )
    try:
        read_n = max(0, int(read_raw or 0))
    except (TypeError, ValueError):
        read_n = 0
    try:
        write_n = max(0, int(write_raw or 0))
    except (TypeError, ValueError):
        write_n = 0
    total = int(tokens_in or 0) + (read_n + write_n if split_cache else 0)
    return total, read_n, write_n


@dataclass
class Config:
    kind: str
    base_url: str
    api_key: str
    model_deep: str
    model_fast: str
    enabled: bool
    model_image: str = ""
    model_chat: str = ""    # 虹夏在家里那台机器上跟他说话用的模型；空着就用她那边自己的挡位
    model_review: str = ""  # 录音清洗、切场与复盘剖析模型；空着就跟深想模型（2026-11-25 用户自选）
    model_song_art: str = ""  # 曲绘分镜模型；空着就跟深想模型（2026-11-26 用户自选）
    fallbacks: str = ""     # 可选备选模型链（逗号分隔或 JSON 映射），仅在可见输出前遇可重试故障时切备

    @property
    def ready(self) -> bool:
        return self.enabled and bool(self.base_url and self.api_key and (self.model_deep or self.model_fast or self.model_review or self.model_song_art))

    def model(self, deep: bool) -> str:
        return (self.model_deep or self.model_fast) if deep else (self.model_fast or self.model_deep)

    def review_model(self) -> str:
        return self.model_review or self.model(deep=True)

    def song_art_model(self) -> str:
        return self.model_song_art or self.model(deep=True)

    def fallback_chain(self, primary: str) -> list[str]:
        """解析 llm.fallbacks（支持逗号分隔列表或按主模型映射的 JSON），返回不含 primary 的有序备选列表。"""
        raw = str(self.fallbacks or "").strip()
        if not raw:
            return []
        cands: list[str] = []
        if raw.startswith("{"):
            try:
                parsed = json.loads(raw)
                if isinstance(parsed, dict):
                    bucket = parsed.get(primary) or parsed.get("default") or []
                    if isinstance(bucket, str):
                        cands = [x.strip() for x in bucket.split(",") if x.strip()]
                    elif isinstance(bucket, list):
                        cands = [str(x).strip() for x in bucket if str(x).strip()]
            except ValueError:
                cands = []
        elif raw.startswith("["):
            try:
                parsed = json.loads(raw)
                if isinstance(parsed, list):
                    cands = [str(x).strip() for x in parsed if str(x).strip()]
            except ValueError:
                cands = []
        else:
            cands = [x.strip() for x in raw.split(",") if x.strip()]
        seen = {primary}
        out: list[str] = []
        for m in cands:
            if m and m not in seen:
                seen.add(m)
                out.append(m)
        return out


async def load_config(conn: asyncpg.Connection, sealer: Sealer) -> Config:
    rows = {r["key"]: r["value"] for r in await conn.fetch("SELECT key, value FROM settings WHERE key = ANY($1::text[])", list(KEYS))}
    v = {k: rows.get(k, DEFAULTS.get(k, "")) for k in KEYS}
    return Config(kind=v["llm.kind"], base_url=v["llm.base_url"].rstrip("/"), api_key=sealer.open(v["llm.api_key"]) if v["llm.api_key"] else "",
                  model_deep=v["llm.model_deep"], model_fast=v["llm.model_fast"], model_image=v["llm.model_image"],
                  model_chat=v["llm.model_chat"], model_review=v["llm.model_review"], model_song_art=v["llm.model_song_art"],
                  fallbacks=v["llm.fallbacks"], enabled=v["llm.enabled"] == "true")


_TAILSCALE_NET = ipaddress.ip_network("100.64.0.0/10")


def _is_allowed_base_url(url: str) -> bool:
    if url.startswith(("https://", "http://127.0.0.1", "http://localhost")):
        return True
    if not url.startswith("http://"):
        return False
    host = (urlparse(url).hostname or "").strip()
    try:
        return ipaddress.ip_address(host) in _TAILSCALE_NET
    except ValueError:
        return False


async def save_config(conn: asyncpg.Connection, sealer: Sealer, data: dict[str, Any], who: str) -> None:
    for k, raw in data.items():
        key = f"llm.{k}"
        if key not in KEYS:
            raise LLMError(f"没有这个设置：{k}")
        val = str(raw).strip() if not isinstance(raw, bool) else ("true" if raw else "false")
        if key == "llm.kind" and val not in ("openai", "anthropic"):
            raise LLMError("接口只能是 openai 或 anthropic")
        if key == "llm.base_url" and val and not _is_allowed_base_url(val):
            raise LLMError("地址要是 https，或者本机/Tailscale 内网地址")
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
            "model_review": c.model_review, "model_song_art": c.model_song_art, "fallbacks": c.fallbacks,
            "enabled": c.enabled, "ready": c.ready}


_MODEL_CONFIG_FAULT_RE = re.compile(
    r"model_not_found|unknown provider|does not exist|invalid[_ ]model|unsupported model|"
    r"auth_unavailable|no auth available|model_cooldown",
    re.I,
)


def _is_gateway_fault(exc: LLMError) -> bool:
    """这次失败算不算「模型网关/模型配置坏了」。内容被拦截、上下文溢出、请求太长或单条参数不对（400 / 413 / 422）不算；
    但 400 里明确报模型下线、找不到 provider 或账号不可用的必须计入故障。"""
    if isinstance(exc, ContextOverflowError):
        return False
    msg = str(exc)
    if "内容被网关拦截" in msg:
        return False
    m = re.match(r"网关返回 (\d+)", msg)
    if m and m.group(1) in ("400", "413", "422"):
        return bool(_MODEL_CONFIG_FAULT_RE.search(msg))
    return True


# ---------- 记账：每次调模型记一行（docs/backend-standard.md 规范 8） ----------
# 记在 model_calls 表（迁移 095）。设置页的「用量」读这张表；已于 2026-12-01 按用户决定移除每日上限（tokens）。
UNKNOWN = "unknown"
INTERACTIVE_PURPOSES = frozenset({
    "nexts.draft", "plain.reword", "attachments.read", "finance.parse_receipt",
    "image.atelier", "music.song_art", "music.lyrics_pick", "review.techo", "nijika.chat",
    "books.explain", "voice_call.reply", "voice_call.summary",
})
IMAGE_PREFIX = "image."
PURPOSE_LABELS = {
    "chat.presentation": "聊天交互排版",
    "voice_call.reply": "实时语音通话", "voice_call.summary": "语音通话小结",
    "mail.extract": "收信抽取", "mail.triage": "收信初筛", "review.analyze": "复盘剖析", "review.mentor": "复盘点评", "review.clean": "录音清洗", "review.techo": "手账还原与猜想",
    "chat.title": "起标题", "handoff.notes": "交付说明", "nexts.draft": "改写待办", "plain.reword": "卡片改写",
    "attachments.read": "读附件", "finance.parse_receipt": "小票识图", "insights.refresh": "App 洞察", "insights.offer": "顺手提议", "growth.judge": "评她提的规矩",
    "music.say": "音乐·说一句", "music.bring": "音乐·带歌", "music.picks": "音乐·挑歌", "backfill.extract": "回填抽取",
    "insight.propose": "洞察提炼", "native_memory.year_summary": "年度日记摘要", "native_memory.synthesize": "原生洞察综合",
    "brain.local": "旧大脑（云端跑的一轮）",
    "image.atelier": "画桌生图", "image.song_art": "曲绘生图", "music.song_art": "曲绘·读歌写分镜", "music.song_art.side": "曲绘·判歌词位置",
    "music.lyrics_check": "歌词·核对", "music.lyrics_pick": "歌词·换一份时核对", "image.nijika": "虹夏画图", "image.wallpaper": "壁纸生图",
    "commitment.mine": "隐式承诺提炼", "growth.fermi_rewrite": "错题正例重写",
    "books.compile_fast": "阅读编译（章节速析）", "books.compile_deep": "阅读编译（深层句法与思想）", "books.explain": "阅读选段渐进解析",
    "nijika.chat": "虹夏对话", "nijika.subconscious": "虹夏潜意识", "nijika.bg": "虹夏后台巡检",
    UNKNOWN: "没标来源的",
}
SCOPE_NOTE = "含箱庭云端（收信、复盘、起标题等）与小夏（WSL 书房对话与后台）的全部模型调用与缓存命中统计"
OVER_BUDGET = "到了每日上限，没调"


class OverBudget(LLMError):
    """今天后台的额度用完了：这一次没调模型。"""


def _pool() -> Any:
    """记账用的连接池：和故障表同一个（ops_health.bind_pool，服务进程和收信、复盘这些定时命令起来时都绑了）。
    没绑（测试、一次性脚本）就不记、不查上限。

    池是绑在哪个事件循环上建的就只能在哪个循环里用（asyncpg）。调用方不在那个循环里时（测试里 TestClient
    的服务跑在另一个线程、测试自己的循环里直接调 LLM），这一次不记、不查，免得抛「attached to a different loop」
    把调用方也拖垮（2026-11-15 tests/test_upgrades.py 两条因此红）。线上服务和定时命令都是同一个循环，不受影响。"""
    pool = ops_health.get_pool()
    if pool is None:
        return None
    bound = getattr(pool, "_loop", None)
    try:
        running = asyncio.get_running_loop()
    except RuntimeError:
        return None
    return pool if bound is None or bound is running else None


def _day_start() -> datetime:
    from .. import clock
    return clock.start_of_day(clock.today())


async def _record(
    purpose: str,
    interactive: bool,
    model: str,
    tin: int,
    tout: int,
    ok: bool,
    error: str | None,
    *,
    cache_read_tokens: int = 0,
    cache_write_tokens: int = 0,
    source: str = "oci",
    duration_ms: int = 0,
) -> None:
    pool = _pool()
    if pool is None:
        return
    if not viewer.writes_allowed():   # 只读旁观请求里的连接是只读的，记账写不进，只会在日志里留一条报错
        return
    try:
        async with pool.acquire() as conn:
            await conn.execute(
                """INSERT INTO model_calls
                   (purpose, interactive, model, tokens_in, tokens_out, cache_read_tokens, cache_write_tokens, source, duration_ms, ok, error)
                   VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11)""",
                purpose,
                interactive,
                model or "",
                max(0, int(tin or 0)),
                max(0, int(tout or 0)),
                max(0, int(cache_read_tokens or 0)),
                max(0, int(cache_write_tokens or 0)),
                (source or "oci")[:16],
                max(0, int(duration_ms or 0)),
                ok,
                (error or "")[:300] or None,
            )
    except Exception:  # noqa: BLE001 — 记账写不进不该挡住调用方
        log.exception("model_calls: 记账没写进去")


async def record_call(purpose: str, model: str, tokens_in: int, tokens_out: int, ok: bool, error: str | None) -> None:
    """不经 LLM.chat 的模型调用（生图）在这里记一行。是否算用户亲自发起按 INTERACTIVE_PURPOSES 判。"""
    await _record(purpose or UNKNOWN, purpose in INTERACTIVE_PURPOSES, model, tokens_in, tokens_out, ok, error)


async def record_external_call(
    conn: asyncpg.Connection,
    *,
    purpose: str,
    model: str,
    tokens_in: int,
    tokens_out: int,
    ok: bool = True,
    error: str | None = None,
    interactive: bool | None = None,
    cache_read_tokens: int = 0,
    cache_write_tokens: int = 0,
    source: str = "wsl",
    duration_ms: int = 0,
) -> None:
    """在调用方事务内直接记一笔外部节点（如 WSL 虹夏书房）的模型调用，与云端共用 model_calls 总账。"""
    if not viewer.writes_allowed():
        return
    p = purpose or UNKNOWN
    inter = (p in INTERACTIVE_PURPOSES) if interactive is None else bool(interactive)
    await conn.execute(
        """INSERT INTO model_calls
           (purpose, interactive, model, tokens_in, tokens_out, cache_read_tokens, cache_write_tokens, source, duration_ms, ok, error)
           VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11)""",
        p,
        inter,
        (model or "")[:120],
        max(0, int(tokens_in or 0)),
        max(0, int(tokens_out or 0)),
        max(0, int(cache_read_tokens or 0)),
        max(0, int(cache_write_tokens or 0)),
        (source or "wsl")[:16],
        max(0, int(duration_ms or 0)),
        bool(ok),
        (error or "")[:300] or None,
    )


async def record_bridge_completion(
    conn: asyncpg.Connection,
    inbox_row: Any,
    *,
    raw_status: str,
    served_model: str,
    tokens_in: int,
    tokens_out: int,
    cache_read_tokens: int,
    cache_write_tokens: int,
    error: str = "",
) -> None:
    """把 WSL 虹夏书房的结案回合记入统一 model_calls 账本（含缓存命中与耗时）。"""
    if not (tokens_in > 0 or tokens_out > 0 or raw_status == "error"):
        return
    tk = str(inbox_row["task_kind"] or "")
    jb = str(inbox_row["job"] or "")
    purpose = "nijika.chat" if tk == "user_chat" else (
        "nijika.subconscious" if (jb == "subconscious" or str(inbox_row["sender"] or "") == "subconscious") else "nijika.bg"
    )
    created_ts = inbox_row["created_at"]
    dur_ms = 0
    if isinstance(created_ts, datetime):
        now_dt = datetime.now(created_ts.tzinfo) if created_ts.tzinfo else datetime.now()
        dur_ms = max(0, int((now_dt - created_ts).total_seconds() * 1000))
    await record_external_call(
        conn,
        purpose=purpose,
        model=served_model or "hermes-nijika",
        tokens_in=tokens_in,
        tokens_out=tokens_out,
        cache_read_tokens=cache_read_tokens,
        cache_write_tokens=cache_write_tokens,
        source="wsl",
        duration_ms=dur_ms,
        ok=(raw_status == "done"),
        error=(error or None) if raw_status != "done" else None,
    )


async def usage(conn: asyncpg.Connection, start: datetime | None = None) -> dict[str, Any]:
    """全生态模型用量：今天（用户时区零点起）和近 7 天，按调用方、来源（oci/wsl）与 Prompt 缓存命中分开统计。
    by_purpose 的键是调用方标签（mail.extract / nijika.chat……）；by_job 是同一份按给人看的叫法。"""
    start = start or _day_start()
    rows = await conn.fetch(
        """SELECT purpose, interactive, coalesce(nullif(source, ''), 'oci') AS source, at >= $1 AS today,
                  count(*) FILTER (WHERE error IS DISTINCT FROM $3) AS calls,
                  coalesce(sum(tokens_in), 0) AS tin,
                  coalesce(sum(tokens_out), 0) AS tout,
                  coalesce(sum(cache_read_tokens), 0) AS cread,
                  coalesce(sum(cache_write_tokens), 0) AS cwrite
           FROM model_calls WHERE at >= $2 GROUP BY 1, 2, 3, 4""",
        start,
        start - timedelta(days=6),
        OVER_BUDGET,
    )
    out: dict[str, Any] = {
        span: {
            "tokens": 0,
            "tokens_in": 0,
            "tokens_out": 0,
            "cache_read_tokens": 0,
            "cache_write_tokens": 0,
            "cache_hit_rate": 0.0,
            "runs": 0,
            "by_job": {},
            "by_purpose": {},
            "by_source": {},
        }
        for span in ("today", "week")
    }
    out["today"] |= {"interactive_tokens": 0, "background_tokens": 0}
    for r in rows:
        tin, tout = int(r["tin"]), int(r["tout"])
        cread, cwrite = int(r["cread"]), int(r["cwrite"])
        tokens, calls = tin + tout, int(r["calls"])
        src = str(r["source"] or "oci")
        for span in (["today", "week"] if r["today"] else ["week"]):
            s = out[span]
            s["tokens"] += tokens
            s["tokens_in"] += tin
            s["tokens_out"] += tout
            s["cache_read_tokens"] += cread
            s["cache_write_tokens"] += cwrite
            s["runs"] += calls
            for key, bucket in ((r["purpose"], "by_purpose"), (PURPOSE_LABELS.get(r["purpose"], r["purpose"]), "by_job")):
                j = s[bucket].setdefault(key, {"tokens": 0, "runs": 0})
                j["tokens"] += tokens
                j["runs"] += calls
            sb = s["by_source"].setdefault(src, {"tokens": 0, "runs": 0, "cache_read_tokens": 0})
            sb["tokens"] += tokens
            sb["runs"] += calls
            sb["cache_read_tokens"] += cread
        if r["today"]:
            out["today"]["interactive_tokens" if r["interactive"] else "background_tokens"] += tokens
    for span in ("today", "week"):
        s = out[span]
        s["cache_hit_rate"] = round(min(1.0, s["cache_read_tokens"] / s["tokens_in"]), 4) if s["tokens_in"] > 0 else 0.0
    out["scope_note"] = SCOPE_NOTE
    return out


class LLM:
    def __init__(self, cfg: Config, transport: httpx.AsyncBaseTransport | None = None, timeout: float = 180.0, *,
                 purpose: str = UNKNOWN, interactive: bool | None = None, reasoning_effort: str = ""):
        """purpose 是记账用的调用方标签（见 PURPOSE_LABELS）；interactive 不传就按 INTERACTIVE_PURPOSES 判。"""
        self.cfg = cfg
        self.purpose = purpose or UNKNOWN
        self.interactive = interactive
        self._timeout: float = float(timeout) if timeout is not None else 180.0
        self._limit_key: str | None = "max_tokens"
        self._reasoning_effort: str = str(reasoning_effort or "").strip()
        headers = {"Authorization": f"Bearer {cfg.api_key}"} if cfg.kind == "openai" else {"x-api-key": cfg.api_key, "anthropic-version": "2023-06-01"}
        self.http = httpx.AsyncClient(base_url=cfg.base_url, timeout=httpx.Timeout(timeout, connect=10.0), transport=transport, headers=headers | {"User-Agent": "alife-butler"})

    async def aclose(self) -> None:
        await self.http.aclose()

    async def models(self) -> list[str]:
        try:
            r = await self.http.get("/models")
        except httpx.HTTPError as exc:
            raise LLMError(f"网关连不上：{type(exc).__name__}") from exc
        if r.status_code >= 400:
            raise LLMError(_status_error(r.status_code, r.text, limit=200))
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

    async def chat(
        self,
        model: str,
        system: str,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
        max_tokens: int = 8192,
        on_text=None,
        *,
        purpose: str | None = None,
        interactive: bool | None = None,
        fallback_models: list[str] | tuple[str, ...] | None = None,
        context_window: int = 0,
    ) -> Reply:
        """调一次模型（可能内部重试或在未吐可见正文前切备选模型）。每次记一行用量与缓存命中。"""
        purpose = purpose or self.purpose
        if interactive is None:
            interactive = self.interactive if self.interactive is not None else purpose in INTERACTIVE_PURPOSES
        candidates: list[str] = []
        for m in (model, *(fallback_models or ()), *self.cfg.fallback_chain(model)):
            ms = str(m or "").strip()
            if ms and ms not in candidates:
                candidates.append(ms)
        if not candidates:
            candidates = [model]

        if on_text:
            await on_text("")

        t0 = monotonic()
        last_exc: LLMError | None = None
        for idx, cand in enumerate(candidates):
            try:
                reply = await self._chat(cand, system, messages, tools, max_tokens, on_text, context_window=context_window)
                reply.served_model = cand
                elapsed_ms = int((monotonic() - t0) * 1000)
                await _record(
                    purpose,
                    interactive,
                    cand,
                    reply.tokens_in,
                    reply.tokens_out,
                    True,
                    None,
                    cache_read_tokens=reply.cache_read_tokens,
                    cache_write_tokens=reply.cache_write_tokens,
                    source="oci",
                    duration_ms=elapsed_ms,
                )
                return reply
            except LLMError as exc:
                last_exc = exc
                has_next = idx + 1 < len(candidates)
                if has_next and not exc.emitted_visible_output and _is_gateway_fault(exc):
                    log.warning("LLM 切备选模型：%s -> %s（%s）", cand, candidates[idx + 1], str(exc)[:160])
                    continue
                elapsed_ms = int((monotonic() - t0) * 1000)
                await _record(purpose, interactive, cand, 0, 0, False, str(exc), source="oci", duration_ms=elapsed_ms)
                raise
        raise last_exc or LLMError("网关没响应")

    async def _chat(
        self,
        model: str,
        system: str,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
        max_tokens: int,
        on_text,
        *,
        context_window: int = 0,
    ) -> Reply:
        tin = tout = cread = cwrite = 0
        method = self._anthropic if self.cfg.kind == "anthropic" else self._openai
        reply = await self._gateway(method, model, system, messages, tools, max_tokens, on_text)
        tin += reply.tokens_in
        tout += reply.tokens_out
        cread += reply.cache_read_tokens
        cwrite += reply.cache_write_tokens
        if context_window > 0:
            ovf = classify_context_overflow(
                finish_reason=reply.finish,
                tokens_in=reply.tokens_in,
                tokens_out=reply.tokens_out,
                cache_read_tokens=0,  # reply.tokens_in 已经 normalize_prompt_usage 含缓存读，严禁重复相加
                context_window=context_window,
            )
            if ovf.is_overflow:
                raise ContextOverflowError(
                    f"模型响应命中上下文溢出（{ovf.kind}）",
                    classification=ovf,
                    emitted_visible_output=bool(on_text and reply.text.strip()),
                )
        if not tools and not reply.text.strip() and not reply.tool_calls and reply.finish == "length" and max_tokens < MAX_THINKING_BUDGET:
            # 网关上的模型先思考，思考也算输出额度：额度小时全被思考用掉，正文是空的。加大额度再要一次，免得调用方拿到空字符串。
            max_tokens = min(MAX_THINKING_BUDGET, max(max_tokens * 4, 16000))
            reply = await self._gateway(method, model, system, messages, tools, max_tokens, on_text)
            tin += reply.tokens_in
            tout += reply.tokens_out
            cread += reply.cache_read_tokens
            cwrite += reply.cache_write_tokens
        raw_before = reply.text or ""
        cleaned_text, anomalies = inspect_and_clean_reply(raw_before, finish=reply.finish, has_tool_calls=bool(reply.tool_calls))
        reply.text = cleaned_text
        reply.raw_anomalies = anomalies
        if anomalies:
            log.warning(
                "模型原始回复含协议异常: model=%s anomalies=%s finish=%s raw_len=%d vis_len=%d",
                model, anomalies, reply.finish, len(raw_before), len(cleaned_text),
            )
        for call in reply.tool_calls:
            _check_tool_text(call.args)
        if on_text:
            await on_text(reply.text)
        reply.raw_assistant["content"] = reply.text
        reply.tokens_in, reply.tokens_out = tin, tout
        reply.cache_read_tokens, reply.cache_write_tokens = cread, cwrite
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

    async def _post(self, path: str, body: dict[str, Any], on_text=None) -> dict[str, Any]:
        """统一走 SSE 流式通道（网关回非 SSE JSON 时透明解析），避免长思考请求触发代理 100 秒 524 超时。"""
        last: Exception | None = None
        for attempt in range(3):
            stream_state = {"emitted": False}
            try:
                with anyio.fail_after(self._timeout):
                    return await self._stream(path, body, on_text=on_text, stream_state=stream_state)
            except TimeoutError as exc:
                emitted = bool(stream_state["emitted"])
                raise LLMError("模型响应超时", emitted_visible_output=emitted) from exc
            except RetryableStreamStatus as exc:
                last = exc
                if attempt == 2:
                    raise
                await anyio.sleep(backoff(attempt))
                continue
            except httpx.ReadTimeout as exc:
                emitted = bool(stream_state["emitted"])
                raise LLMError("模型响应超时", emitted_visible_output=emitted) from exc
            except httpx.HTTPError as exc:
                # 给人看的原因不带异常类名（原来是「模型流连接中断：ConnectError」）；类名留在异常链和日志里
                reason = "连不上模型网关，可能是网关没开或网络断了" if isinstance(exc, (httpx.ConnectError, httpx.ConnectTimeout)) else "模型回到一半连接断了"
                emitted = bool(stream_state["emitted"])
                if emitted or on_text is not None:
                    raise LLMError(reason, emitted_visible_output=emitted) from exc
                last = LLMError(reason, emitted_visible_output=False)
                if attempt == 2:
                    raise last from exc
                await anyio.sleep(backoff(attempt))
                continue
        raise last or LLMError("网关没响应")

    async def _stream(self, path, body, on_text=None, stream_state: dict[str, bool] | None = None):
        """Read provider SSE as it arrives; never expose reasoning or partial tool arguments."""
        body = body | {"stream": True}
        if path == "/chat/completions":
            body["stream_options"] = {"include_usage": True}
        text, calls, blocks, usage, finish = "", {}, {}, {}, ""
        ended = False
        emitted = False

        def _mark_emitted() -> None:
            nonlocal emitted
            emitted = True
            if stream_state is not None:
                stream_state["emitted"] = True

        async with self.http.stream("POST", path, json=body) as r:
            if r.status_code >= 400:
                await r.aread()
                ovf = classify_context_overflow(r.text, status_code=r.status_code)
                if ovf.is_overflow:
                    raise ContextOverflowError(_status_error(r.status_code, r.text), classification=ovf)
                if r.status_code in _RETRYABLE_STATUSES:
                    raise RetryableStreamStatus(f"网关忙：{r.status_code}")
                raise LLMError(_status_error(r.status_code, r.text))
            if "text/event-stream" not in r.headers.get("content-type", ""):
                await r.aread()
                payload = _model_json(r)  # Compatible gateways may ignore stream; no fake typing.
                if isinstance(payload, dict) and (payload.get("error") or payload.get("type") == "error"):
                    err_blob = _payload_blob(payload.get("error") or payload)
                    ovf = classify_context_overflow(err_blob)
                    if ovf.is_overflow:
                        raise ContextOverflowError(f"上下文超出限制：{err_blob}", classification=ovf)
                return payload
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
                    raise LLMError("模型流返回了无效数据", emitted_visible_output=emitted) from exc
                if event.get("error") or event.get("type") == "error":
                    err_blob = _payload_blob(event.get("error") or event)
                    ovf = classify_context_overflow(err_blob)
                    if ovf.is_overflow:
                        raise ContextOverflowError(f"上下文超出限制：{err_blob}", classification=ovf, emitted_visible_output=emitted)
                    raise LLMError("模型流中断，请查看本轮结果后再试", emitted_visible_output=emitted)
                if path == "/chat/completions":
                    ev_usage = event.get("usage")
                    if isinstance(ev_usage, dict):
                        usage.update({k: v for k, v in ev_usage.items() if v is not None})
                    for choice in event.get("choices") or []:
                        if choice.get("index", 0) != 0:
                            continue
                        delta = choice.get("delta") or {}
                        part = delta.get("content")
                        if isinstance(part, str):
                            text += part
                        elif isinstance(part, list):
                            text += "".join(p.get("text", "") for p in part if isinstance(p, dict) and p.get("type", "text") in ("text", "output_text"))
                        for call in delta.get("tool_calls") or []:
                            entry = calls.setdefault(call.get("index", 0), {"id": "", "type": "function", "function": {"name": "", "arguments": ""}})
                            entry["id"] += call.get("id") or ""
                            fn = call.get("function") or {}
                            for key in ("name", "arguments"):
                                entry["function"][key] += fn.get(key) or ""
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
                if on_text is not None:
                    shown = visible_reply(text, streaming=True)
                    if shown:
                        _mark_emitted()
                        await on_text(shown)
                elif calls or any(b.get("type") == "tool_use" for b in blocks.values()):
                    _mark_emitted()
            if not ended:
                raise LLMError("模型流意外断开，回复尚未完成", emitted_visible_output=emitted)
        if path == "/chat/completions":
            return {"choices": [{"message": {"content": text, "tool_calls": list(calls.values())}, "finish_reason": finish}], "usage": usage}
        for b in blocks.values():
            if b.get("type") == "tool_use":
                try:
                    b["input"] = json.loads(b.pop("_json", "{}"))
                except ValueError:
                    b["input"] = {"_unparsed": b.pop("_json", "")}
        return {"content": list(blocks.values()), "usage": usage, "stop_reason": finish}

    async def _openai(self, model, system, messages, tools, max_tokens, on_text=None) -> Reply:
        body: dict[str, Any] = {"model": model, "messages": [{"role": "system", "content": system}, *messages]}
        if tools:
            body["tools"] = [{"type": "function", "function": t} for t in tools]
        # 有的模型（推理类）不认 max_tokens，要 max_completion_tokens；都不认就不传，用网关的默认
        for limit_key in (self._limit_key, "max_completion_tokens", None):
            eff = {"reasoning_effort": self._reasoning_effort} if self._reasoning_effort else {}
            lim = {limit_key: max_tokens} if limit_key else {}
            try:
                data = await self._post("/chat/completions", body | eff | lim, on_text=on_text)
                self._limit_key = limit_key
                break
            except ContextOverflowError:
                raise
            except LLMError as exc:
                err_s = str(exc)
                if self._reasoning_effort and "reasoning_effort" in err_s:
                    self._reasoning_effort = ""
                    data = await self._post("/chat/completions", body | lim, on_text=on_text)
                    self._limit_key = limit_key
                    break
                if not limit_key or "max_tokens" not in err_s and "max_completion_tokens" not in err_s:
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
        tin, cread, cwrite = normalize_prompt_usage(usage, usage.get("prompt_tokens", 0))
        content = msg.get("content") or ""
        if isinstance(content, list):  # 有的网关把正文拆成几段
            content = "".join(p.get("text", "") for p in content if isinstance(p, dict) and p.get("type", "text") in ("text", "output_text"))
        raw = {"role": "assistant", "content": content}
        if msg.get("tool_calls"):
            raw["tool_calls"] = msg["tool_calls"]
        return Reply(
            text=content,
            tool_calls=calls,
            tokens_in=tin,
            tokens_out=usage.get("completion_tokens", 0),
            cache_read_tokens=cread,
            cache_write_tokens=cwrite,
            served_model=model,
            raw_assistant=raw,
            finish=str(choice.get("finish_reason") or ""),
        )

    async def _anthropic(self, model, system, messages, tools, max_tokens, on_text=None) -> Reply:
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
        data = await self._post("/messages", body, on_text=on_text)
        text, calls, oa_calls = "", [], []
        for b in data.get("content", []):
            if b.get("type") == "text":
                text += b.get("text", "")
            elif b.get("type") == "tool_use":
                calls.append(ToolCall(b["id"], b["name"], b.get("input") or {}))
                oa_calls.append({"id": b["id"], "type": "function", "function": {"name": b["name"], "arguments": json.dumps(b.get("input") or {}, ensure_ascii=False)}})
        usage = data.get("usage") or {}
        tin, cread, cwrite = normalize_prompt_usage(usage, usage.get("input_tokens", 0), split_cache=True)
        raw = {"role": "assistant", "content": text}
        if oa_calls:
            raw["tool_calls"] = oa_calls
        return Reply(
            text=text,
            tool_calls=calls,
            tokens_in=tin,
            tokens_out=usage.get("output_tokens", 0),
            cache_read_tokens=cread,
            cache_write_tokens=cwrite,
            served_model=model,
            raw_assistant=raw,
            finish=str(data.get("stop_reason") or ""),
        )
