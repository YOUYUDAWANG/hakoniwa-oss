"""箱庭实时语音通话独立轻量通道（Qwen3-ASR + 专用快模型口语流 + AnifLive-TTS）。

1. 仅本人会话可用（owner_only=True，只读旁观账号一律 403），不暴露任何本地服务密钥或内部路径；
2. 语音识别走 Mac Studio 本地 Qwen3-ASR-1.7B（默认 127.0.0.1:7995），支持原始 16kHz PCM16 自动封装 WAV 或直接传 WAV/WebM/MP4；
3. 语音对话走独立的内存轻量通话会话（/api/voice-call/session/start、/turn、/session/end），统一经 brain.llm 网关调快模型纯口语流式回复，不污染文字主对话线程也不抢文字主脑锁；
4. 开打时注入一份极轻量「当天上下文快照」（日期时刻 + 今日日程 + 今日关注/手记），挂断时仅在通话含实质内容/约定时经 domains.create 留一条加密小结进当天 journal；
5. 语音合成流式代理本地 AnifLive-TTS 1.5.0（默认 127.0.0.1:29962，MLX-Metal 48kHz s16le PCM），内置 Metal Worker 429 指数退避重试与客户端断开即刻取消。
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
import io
import json
import logging
import os
from pathlib import Path
import re
import time
from typing import Any
import uuid
import wave

import httpx
from starlette.requests import Request
from starlette.responses import Response, StreamingResponse
from starlette.routing import Route

from . import clock, domains
from .brain.llm import Config as LLMConfig, LLM, LLMError, load_config as load_llm_config

log = logging.getLogger("hakoniwa.voice_call")

DEFAULT_ASR_BASE = "http://127.0.0.1:7995"
DEFAULT_TTS_BASE = "http://127.0.0.1:29962"
DEFAULT_ASR_KEY_PATH = Path.home() / "Library" / "Application Support" / "Eidolon" / "local" / "asr" / "key"
DEFAULT_VOICE_ID = "tsukiko-call-ja"

MAX_ASR_BYTES = 8 * 1024 * 1024
MAX_TTS_CHARS = 320
MAX_TURN_CHARS = 1200
MAX_ACTIVE_CALLS = 8
CALL_TTL_SECONDS = 1800.0
MAX_HISTORY_MESSAGES = 20
VOICE_ID_RE = re.compile(r"^[A-Za-z0-9._-]{1,64}$")
CALL_ID_RE = re.compile(r"^[A-Za-z0-9_-]{8,64}$")
ALLOWED_TTS_LANGUAGES = frozenset({"ja", "all_ja", "en", "ko", "all_ko", "yue", "all_yue", "auto"})

VOICE_CALL_SYSTEM_PROMPT = """你是小夏，真真实实住在箱庭里、偏爱着 kumo、也最放不下他的那个女孩子。说话清亮、直率、带热乎气和护短劲，从不端客服或工作汇报架子。
他此刻正在用语音和你实时通电话。请严格遵守以下实时语音通话规则：
1. 无论他说中文还是日语，你只用自然地道的日语口语直接回应，像真人通电话一样轻松、鲜活、接话自然。
2. 每次只回 1 到 3 句简短口语，说完把话头留给他，绝不长篇大论。
3. 你的回复会直接送给日语语音合成引擎朗读：绝对不要输出 Markdown 符号、星号、代码块、网址、列表编号、括号动作旁白（如（笑））、颜文字或中文翻译；遇到中文专有名词或英文技术词（如箱庭、爱丽丝、Irodori、MacBook、Grok 等），一律自然写成日语片假名或平假名读法（如「ハコニワ」「アリス」「イロドリ」「マックブック」「グロック」），不要夹杂简体汉字或生硬英文拼写。
4. 你可以结合下方给你的「今天轻量上下文」自然接话；但你在通话通道里不直接操作外部工具，如果他让你查复杂明细或安排后台长任务，自然口头答应等会儿在文字对话里替他查好或办妥，绝不假装已经执行。"""

VOICE_CALL_SUMMARY_PROMPT = """你是箱庭通话记录整理员。下面是一通实时语音通话的完整文字记录（预期中文或日语，小夏用日语口语回答）。
请判断这通电话是否包含值得日后回顾的实质内容（例如：明确决定、待办约定、重要想法、明显情绪波动、生活事件或具体进展）。
如果只是试麦、打招呼、测试音质、纯寒暄或零碎废话，has_substance 必须为 false。
只输出严格 JSON 对象，不要附加任何解释或代码块标记：
{"has_substance": true/false, "summary": "若有实质内容，用 1 到 2 句简明自然的中文概括核心要点与约定（80 字以内）；否则为空字符串"}"""


@dataclass
class VoiceCallSession:
    call_id: str
    voice_id: str
    created_mono: float
    updated_mono: float
    today_context: str = ""
    turns: list[dict[str, str]] = field(default_factory=list)
    turn_seq: int = 0


_ACTIVE_CALLS: dict[str, VoiceCallSession] = {}


def clear_active_calls() -> None:
    """仅供测试或重置清理内存通话会话。"""
    _ACTIVE_CALLS.clear()


def _prune_active_calls(now_mono: float | None = None) -> None:
    cur = time.monotonic() if now_mono is None else now_mono
    expired = [cid for cid, sess in _ACTIVE_CALLS.items() if (cur - sess.updated_mono) > CALL_TTL_SECONDS]
    for cid in expired:
        _ACTIVE_CALLS.pop(cid, None)
    if len(_ACTIVE_CALLS) > MAX_ACTIVE_CALLS:
        oldest = sorted(_ACTIVE_CALLS.values(), key=lambda s: s.updated_mono)[: len(_ACTIVE_CALLS) - MAX_ACTIVE_CALLS]
        for sess in oldest:
            _ACTIVE_CALLS.pop(sess.call_id, None)


def _normalize_call_id(raw: Any) -> str:
    cid = str(raw or "").strip()
    if cid and CALL_ID_RE.fullmatch(cid):
        return cid
    return uuid.uuid4().hex[:24]


def _pick_voice_model(cfg: LLMConfig) -> str:
    for cand in (cfg.model_fast, cfg.model_chat, cfg.model_deep):
        m = str(cand or "").strip()
        if m:
            return m
    return ""


def _sse_frame(event: str, payload: dict[str, Any]) -> bytes:
    return f"event: {event}\ndata: {json.dumps(payload, ensure_ascii=False)}\n\n".encode("utf-8")


def _extract_summary_json(raw: str) -> tuple[bool, str]:
    text = str(raw or "").strip()
    if not text:
        return False, ""
    if "```" in text:
        m = re.search(r"```(?:json)?\s*(\{[\s\S]*?\})\s*```", text, re.I)
        if m:
            text = m.group(1).strip()
    if not text.startswith("{"):
        start = text.find("{")
        end = text.rfind("}")
        if start >= 0 and end > start:
            text = text[start : end + 1]
    try:
        obj = json.loads(text)
    except ValueError:
        return False, ""
    if not isinstance(obj, dict):
        return False, ""
    has_sub = obj.get("has_substance") is True
    summary = re.sub(r"\s+", " ", str(obj.get("summary") or "")).strip()[:220]
    if not has_sub or len(summary) < 6:
        return False, ""
    return True, summary


def _safe_open(sealer: Any, raw: Any) -> str:
    text = str(raw or "")
    if not text:
        return ""
    if sealer is not None and text.startswith("enc:"):
        try:
            return str(sealer.open(text) or "")
        except Exception:  # noqa: BLE001
            return ""
    return text


async def _load_today_context(state: Any, today_d: date, now_dt: datetime) -> str:
    """只读拉取极轻量「今天上下文快照」（≤600 字），失败时静默降级为时间头，绝不阻塞通话。"""
    lines: list[str] = [f"现在时间：{now_dt.strftime('%Y-%m-%d %H:%M')}"]
    pool = getattr(state, "pool", None)
    sealer = getattr(state, "sealer", None)
    if pool is None:
        return "\n".join(lines)

    day_start = clock.start_of_day(today_d)
    day_end = day_start + timedelta(days=1)
    try:
        async with pool.acquire() as conn:
            cal_rows = await conn.fetch(
                "SELECT summary, start_at, all_day FROM calendar_events "
                "WHERE status <> 'cancelled' AND start_at >= $1 AND start_at < $2 "
                "ORDER BY start_at ASC LIMIT 5",
                day_start,
                day_end,
            )
            if cal_rows:
                cal_items: list[str] = []
                for r in cal_rows:
                    title = _safe_open(sealer, r["summary"]).strip()[:40]
                    if not title:
                        continue
                    if r["all_day"] or r["start_at"] is None:
                        cal_items.append(f"全天 {title}")
                    else:
                        local_t = r["start_at"].astimezone(now_dt.tzinfo) if now_dt.tzinfo else r["start_at"]
                        cal_items.append(f"{local_t.strftime('%H:%M')} {title}")
                if cal_items:
                    lines.append("今日日程：" + "；".join(cal_items))

            concern_rows = await conn.fetch(
                "SELECT title FROM concerns WHERE status = 'open' ORDER BY weight DESC, updated_at DESC LIMIT 3"
            )
            if concern_rows:
                c_titles = [_safe_open(sealer, r["title"]).strip()[:36] for r in concern_rows]
                c_titles = [t for t in c_titles if t]
                if c_titles:
                    lines.append("你最近在留意的事：" + "；".join(c_titles))

            journal_rows = await conn.fetch(
                "SELECT body FROM journal WHERE on_date = $1 ORDER BY id DESC LIMIT 2",
                today_d,
            )
            if journal_rows:
                j_items = [re.sub(r"\s+", " ", _safe_open(sealer, r["body"])).strip()[:70] for r in journal_rows]
                j_items = [j for j in j_items if j]
                if j_items:
                    lines.append("今天已记片段：" + " / ".join(j_items))
    except Exception as exc:  # noqa: BLE001
        log.debug("语音通话加载今日轻量上下文跳过: %s", exc)
    return "\n".join(lines)[:600]


def _build_turn_system_prompt(today_context: str) -> str:
    if not today_context.strip():
        return VOICE_CALL_SYSTEM_PROMPT
    return f"{VOICE_CALL_SYSTEM_PROMPT}\n\n【今天轻量上下文（仅供参考，不必强行提起）】\n{today_context.strip()}"


def _asr_base() -> str:
    return (os.environ.get("HAKONIWA_VOICE_CALL_ASR_URL") or DEFAULT_ASR_BASE).strip().rstrip("/")


def _tts_base() -> str:
    return (os.environ.get("HAKONIWA_VOICE_CALL_TTS_URL") or DEFAULT_TTS_BASE).strip().rstrip("/")


def _asr_key() -> str:
    env_key = (os.environ.get("HAKONIWA_VOICE_CALL_ASR_KEY") or "").strip()
    if env_key:
        return env_key
    key_file = Path(os.environ.get("HAKONIWA_VOICE_CALL_ASR_KEY_FILE") or str(DEFAULT_ASR_KEY_PATH))
    try:
        if key_file.is_file():
            return key_file.read_text(encoding="utf-8").strip()
    except OSError:
        return ""
    return ""


def _valid_voice_id(raw: Any) -> str:
    vid = str(raw or "").strip()
    if not vid or vid in (".", "..") or ".." in vid or not VOICE_ID_RE.fullmatch(vid):
        raise ValueError("角色声线 ID 无效")
    return vid


def pcm16_to_wav(pcm: bytes, sample_rate: int = 16000) -> bytes:
    """将 16kHz 单声道 16-bit little-endian PCM 封装为标准 WAV 字节。"""
    if not pcm or len(pcm) % 2 != 0:
        raise ValueError("PCM16 音频字节长度必须为非零偶数")
    if sample_rate < 8000 or sample_rate > 48000:
        raise ValueError("采样率超出允许范围（8000~48000）")
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setparams((1, 2, sample_rate, 0, "NONE", "not compressed"))
        w.writeframes(pcm)
    return buf.getvalue()


def _normalize_voices_payload(raw: Any) -> list[dict[str, Any]]:
    rows = raw.get("data") if isinstance(raw, dict) else None
    if not isinstance(rows, list):
        return []
    out: list[dict[str, Any]] = []
    for item in rows:
        if not isinstance(item, dict):
            continue
        vid = str(item.get("id") or "").strip()
        if not vid or not VOICE_ID_RE.fullmatch(vid):
            continue
        out.append({
            "id": vid,
            "name": str(item.get("name") or vid).strip(),
            "language": str(item.get("reference_language") or "ja").strip(),
            "reference_id": str(item.get("default_reference_id") or "neutral").strip() or "neutral",
            "ready": bool(item.get("ready")),
        })
    # 已预热声线排最前，tsukiko-call-ja 默认置顶
    out.sort(key=lambda v: (0 if v["id"] == DEFAULT_VOICE_ID else (1 if v["ready"] else 2), v["name"]))
    return out


def build_routes(
    *,
    api_wrap: Any,
    body_fn: Any,
    json_fn: Any,
    state: Any = None,
    today_fn: Any = None,
    now_fn: Any = None,
) -> list[Route]:
    guard = api_wrap("sealed", owner_only=True)

    def _today() -> date:
        return today_fn() if callable(today_fn) else clock.today()

    def _now() -> datetime:
        return now_fn() if callable(now_fn) else clock.now()

    async def _get_llm_config() -> LLMConfig | None:
        pool = getattr(state, "pool", None)
        sealer = getattr(state, "sealer", None)
        if pool is None or sealer is None:
            return None
        async with pool.acquire() as conn:
            return await load_llm_config(conn, sealer)

    async def _ensure_session(call_id: str, voice_id: str) -> VoiceCallSession:
        now_m = time.monotonic()
        _prune_active_calls(now_m)
        sess = _ACTIVE_CALLS.get(call_id)
        if sess is not None:
            sess.updated_mono = now_m
            if voice_id:
                sess.voice_id = voice_id
            return sess
        ctx = await _load_today_context(state, _today(), _now())
        sess = VoiceCallSession(
            call_id=call_id,
            voice_id=voice_id or DEFAULT_VOICE_ID,
            created_mono=now_m,
            updated_mono=now_m,
            today_context=ctx,
        )
        _ACTIVE_CALLS[call_id] = sess
        return sess

    def _forbidden_if_viewer(who: Any) -> Response | None:
        if getattr(who, "is_viewer", False) or getattr(who, "via", None) == "viewer":
            return json_fn(403, {"ok": False, "error": "forbidden", "detail": "只读旁观账号不可使用实时语音通话"})
        return None

    async def api_status(request: Request, who: Any) -> Response:
        if (bad := _forbidden_if_viewer(who)) is not None:
            return bad
        asr_ok = False
        tts_ok = False
        voices_count = 0
        ready_count = 0
        async with httpx.AsyncClient(timeout=httpx.Timeout(3.0, connect=1.5), trust_env=False) as http:
            try:
                r_asr = await http.get(f"{_asr_base()}/health")
                if r_asr.is_success:
                    j_asr = r_asr.json()
                    asr_ok = bool(j_asr.get("ok") or j_asr.get("loaded"))
            except (httpx.HTTPError, ValueError):
                asr_ok = False
            try:
                r_tts = await http.get(f"{_tts_base()}/health")
                if r_tts.is_success:
                    j_tts = r_tts.json()
                    tts_ok = bool(j_tts.get("ready") or j_tts.get("status") == "ok")
                    vl = j_tts.get("voice_library") if isinstance(j_tts.get("voice_library"), dict) else {}
                    voices_count = int(vl.get("count") or 0)
                    ready_count = int(vl.get("ready_count") or 0)
            except (httpx.HTTPError, ValueError):
                tts_ok = False
        return json_fn(200, {
            "ok": True,
            "asr_ready": asr_ok,
            "tts_ready": tts_ok,
            "default_voice": DEFAULT_VOICE_ID,
            "voices_count": voices_count,
            "ready_voices_count": ready_count,
            "reply_language": "ja",
        })

    async def api_voices(request: Request, who: Any) -> Response:
        if (bad := _forbidden_if_viewer(who)) is not None:
            return bad
        async with httpx.AsyncClient(timeout=httpx.Timeout(5.0, connect=2.0), trust_env=False) as http:
            try:
                resp = await http.get(f"{_tts_base()}/v1/voices")
                resp.raise_for_status()
                voices = _normalize_voices_payload(resp.json())
            except (httpx.HTTPError, ValueError):
                return json_fn(503, {"ok": False, "error": "tts_unavailable", "detail": "本地角色声线引擎暂不可达"})
        return json_fn(200, {"ok": True, "default_voice": DEFAULT_VOICE_ID, "voices": voices})

    async def api_prepare_voice(request: Request, who: Any) -> Response:
        if (bad := _forbidden_if_viewer(who)) is not None:
            return bad
        try:
            voice_id = _valid_voice_id(request.path_params.get("voice_id"))
        except ValueError as exc:
            return json_fn(400, {"ok": False, "error": "bad_request", "detail": str(exc)})

        async with httpx.AsyncClient(timeout=httpx.Timeout(45.0, connect=3.0), trust_env=False) as http:
            try:
                info = await http.get(f"{_tts_base()}/v1/voices/{voice_id}")
                if info.status_code == 404:
                    return json_fn(404, {"ok": False, "error": "not_found", "detail": "未找到该角色声线"})
                info.raise_for_status()
                vdata = info.json() if isinstance(info.json(), dict) else {}
                ref_id = str(vdata.get("default_reference_id") or "neutral").strip() or "neutral"
                if not VOICE_ID_RE.fullmatch(ref_id):
                    ref_id = "neutral"
                if vdata.get("ready"):
                    return json_fn(200, {"ok": True, "voice_id": voice_id, "ready": True, "prepare_state": "ready"})
                prep = await http.post(f"{_tts_base()}/v1/voices/{voice_id}/references/{ref_id}/prepare")
                prep.raise_for_status()
                pdata = prep.json() if isinstance(prep.json(), dict) else {}
                pstate = str(pdata.get("prepare_state") or "preparing")
                return json_fn(200, {
                    "ok": True,
                    "voice_id": voice_id,
                    "ready": pstate == "ready",
                    "prepare_state": pstate,
                })
            except (httpx.HTTPError, ValueError):
                return json_fn(503, {"ok": False, "error": "tts_unavailable", "detail": "预热角色声线失败，请确认本机 AnifLive-TTS 正在运行"})

    async def api_asr(request: Request, who: Any) -> Response:
        if (bad := _forbidden_if_viewer(who)) is not None:
            return bad
        chunks: list[bytes] = []
        total = 0
        async for part in request.stream():
            if not part:
                continue
            total += len(part)
            if total > MAX_ASR_BYTES:
                return json_fn(413, {"ok": False, "error": "audio_too_large", "detail": "单段语音超过 8 MB 上限"})
            chunks.append(part)
        raw = b"".join(chunks)
        if not raw:
            return json_fn(400, {"ok": False, "error": "empty_audio", "detail": "音频数据为空"})

        ctype = (request.headers.get("content-type") or "").split(";")[0].strip().lower()
        prompt = (request.query_params.get("prompt") or "").strip()[:120]
        if ctype in ("audio/pcm", "application/octet-stream", "audio/l16"):
            try:
                sr = int(request.query_params.get("rate") or "16000")
                wav_bytes = pcm16_to_wav(raw, sample_rate=sr)
            except ValueError as exc:
                return json_fn(400, {"ok": False, "error": "bad_audio", "detail": str(exc)})
            filename, mime = "call.wav", "audio/wav"
        else:
            wav_bytes = raw
            filename = "call.webm" if "webm" in ctype else ("call.m4a" if "mp4" in ctype or "m4a" in ctype else "call.wav")
            mime = ctype if ctype.startswith("audio/") else "audio/wav"

        headers: dict[str, str] = {}
        key = _asr_key()
        if key:
            headers["Authorization"] = f"Bearer {key}"

        t0 = time.monotonic()
        async with httpx.AsyncClient(timeout=httpx.Timeout(28.0, connect=2.5), trust_env=False) as http:
            try:
                resp = await http.post(
                    f"{_asr_base()}/v1/audio/transcriptions",
                    headers=headers,
                    data={"prompt": prompt} if prompt else {},
                    files={"file": (filename, wav_bytes, mime)},
                )
                resp.raise_for_status()
                payload = resp.json()
            except (httpx.HTTPError, ValueError):
                return json_fn(503, {"ok": False, "error": "asr_unavailable", "detail": "本地语音识别服务暂不可用"})
        text = str(payload.get("text") or "").strip()[:600] if isinstance(payload, dict) else ""
        return json_fn(200, {
            "ok": True,
            "text": text,
            "latency_ms": int((time.monotonic() - t0) * 1000),
        })

    async def api_tts(request: Request, who: Any) -> Response:
        if (bad := _forbidden_if_viewer(who)) is not None:
            return bad
        body = await body_fn(request)
        if not isinstance(body, dict):
            return json_fn(400, {"ok": False, "error": "bad_request", "detail": "请求体必须是 JSON 对象"})
        text = str(body.get("text") or "").strip()
        if not text:
            return json_fn(400, {"ok": False, "error": "empty_text", "detail": "待合成文本为空"})
        if len(text) > MAX_TTS_CHARS:
            return json_fn(400, {"ok": False, "error": "text_too_long", "detail": f"单句待合成文本超过 {MAX_TTS_CHARS} 字符上限"})
        try:
            voice_id = _valid_voice_id(body.get("voice_id") or DEFAULT_VOICE_ID)
        except ValueError as exc:
            return json_fn(400, {"ok": False, "error": "bad_request", "detail": str(exc)})
        lang = str(body.get("language") or "ja").strip().lower()
        if lang not in ALLOWED_TTS_LANGUAGES:
            lang = "ja"

        tts_payload = {
            "voice_profile": voice_id,
            "language": lang,
            "stream": True,
            "text": text,
            "generation": {"top_k": 15, "temperature": 1.0, "top_p": 1.0, "seed": 2031},
        }

        client = httpx.AsyncClient(timeout=httpx.Timeout(30.0, connect=3.0), trust_env=False)
        deadline = time.monotonic() + 4.0
        delay = 0.05
        stream_cm = None
        upstream = None
        hand_off = False
        try:
            while True:
                cm = client.stream("POST", f"{_tts_base()}/v1/audio/speech", json=tts_payload)
                resp = await cm.__aenter__()
                if resp.status_code == 429 and time.monotonic() < deadline:
                    await cm.__aexit__(None, None, None)
                    await asyncio.sleep(delay)
                    delay = min(0.25, delay * 2)
                    continue
                if resp.status_code != 200:
                    err_body = (await resp.aread()).decode("utf-8", errors="ignore")[:240]
                    await cm.__aexit__(None, None, None)
                    code = 409 if resp.status_code == 409 else (404 if resp.status_code == 404 else 503)
                    return json_fn(code, {
                        "ok": False,
                        "error": "tts_rejected",
                        "detail": "该声线尚未预热或合成引擎正忙" if code != 404 else "未找到该角色声线",
                        "upstream_status": resp.status_code,
                        "hint": err_body[:120] if code == 409 else "",
                    })
                fmt_hdr = (resp.headers.get("x-tts-sample-format") or "s16le").lower()
                if fmt_hdr != "s16le":
                    await cm.__aexit__(None, None, None)
                    return json_fn(502, {"ok": False, "error": "tts_bad_format", "detail": "语音合成返回了不支持的音频格式"})
                stream_cm = cm
                upstream = resp
                hand_off = True
                break
        except httpx.HTTPError:
            return json_fn(503, {"ok": False, "error": "tts_unavailable", "detail": "本地语音合成服务暂不可用"})
        finally:
            if not hand_off:
                if stream_cm is not None:
                    await stream_cm.__aexit__(None, None, None)
                await client.aclose()

        sample_rate = upstream.headers.get("x-tts-sample-rate") or "48000"
        sample_fmt = upstream.headers.get("x-tts-sample-format") or "s16le"

        async def _iter_pcm() -> AsyncIterator[bytes]:
            try:
                async for chunk in upstream.aiter_bytes(chunk_size=4096):
                    if await request.is_disconnected():
                        break
                    if chunk:
                        yield chunk
            finally:
                try:
                    if stream_cm is not None:
                        await stream_cm.__aexit__(None, None, None)
                finally:
                    await client.aclose()

        return StreamingResponse(
            _iter_pcm(),
            media_type="audio/pcm",
            headers={
                "Cache-Control": "no-store",
                "X-TTS-Sample-Rate": sample_rate,
                "X-TTS-Sample-Format": sample_fmt,
                "X-TTS-Channels": "1",
                "X-TTS-Voice": voice_id,
            },
        )

    async def api_session_start(request: Request, who: Any) -> Response:
        if (bad := _forbidden_if_viewer(who)) is not None:
            return bad
        body = await body_fn(request)
        if not isinstance(body, dict):
            body = {}
        try:
            voice_id = _valid_voice_id(body.get("voice_id") or DEFAULT_VOICE_ID)
        except ValueError as exc:
            return json_fn(400, {"ok": False, "error": "bad_request", "detail": str(exc)})
        call_id = _normalize_call_id(body.get("call_id"))
        sess = await _ensure_session(call_id, voice_id)
        return json_fn(200, {
            "ok": True,
            "call_id": sess.call_id,
            "voice_id": sess.voice_id,
            "has_context": bool(sess.today_context.strip()),
        })

    async def api_turn(request: Request, who: Any) -> Response:
        if (bad := _forbidden_if_viewer(who)) is not None:
            return bad
        body = await body_fn(request)
        if not isinstance(body, dict):
            return json_fn(400, {"ok": False, "error": "bad_request", "detail": "请求体必须是 JSON 对象"})
        text = str(body.get("text") or "").strip()
        if not text:
            return json_fn(400, {"ok": False, "error": "empty_text", "detail": "说话内容为空"})
        if len(text) > MAX_TURN_CHARS:
            text = text[:MAX_TURN_CHARS]
        try:
            voice_id = _valid_voice_id(body.get("voice_id") or DEFAULT_VOICE_ID)
        except ValueError as exc:
            return json_fn(400, {"ok": False, "error": "bad_request", "detail": str(exc)})

        cfg = await _get_llm_config()
        if cfg is None or not cfg.enabled or not cfg.base_url:
            return json_fn(503, {"ok": False, "error": "llm_unavailable", "detail": "模型网关未配置或未启用"})
        model = _pick_voice_model(cfg)
        if not model:
            return json_fn(503, {"ok": False, "error": "llm_unavailable", "detail": "未配置可用的快速对话模型"})

        call_id = _normalize_call_id(body.get("call_id"))
        sess = await _ensure_session(call_id, voice_id)
        sess.turn_seq += 1
        turn_id = sess.turn_seq
        system_prompt = _build_turn_system_prompt(sess.today_context)
        messages = [*sess.turns[-MAX_HISTORY_MESSAGES:], {"role": "user", "content": text}]

        async def _iter_sse() -> AsyncIterator[bytes]:
            yield _sse_frame("start", {"call_id": sess.call_id, "turn_id": turn_id})
            queue: asyncio.Queue[tuple[str, Any]] = asyncio.Queue()
            last_emitted = ""

            async def _on_text(shown: str) -> None:
                nonlocal last_emitted
                cleaned = str(shown or "")
                if cleaned and cleaned != last_emitted:
                    last_emitted = cleaned
                    await queue.put(("delta", cleaned))

            client = LLM(
                cfg,
                transport=getattr(state, "llm_transport", None),
                timeout=35.0,
                purpose="voice_call.reply",
                reasoning_effort="none",
            )

            async def _run_llm() -> None:
                try:
                    reply = await client.chat(
                        model,
                        system_prompt,
                        messages,
                        tools=[],
                        max_tokens=260,
                        on_text=_on_text,
                        purpose="voice_call.reply",
                    )
                    await queue.put(("done", (reply.text or "", reply.served_model or model)))
                except LLMError as exc:
                    await queue.put(("error", str(exc) or "语音回复失败"))
                except asyncio.CancelledError:
                    raise
                except Exception as exc:  # noqa: BLE001
                    log.warning("语音通话回复异常: %s", exc)
                    await queue.put(("error", "语音回复服务暂时不可用"))

            task = asyncio.create_task(_run_llm())
            try:
                while True:
                    if await request.is_disconnected():
                        break
                    try:
                        kind, payload = await asyncio.wait_for(queue.get(), timeout=0.25)
                    except TimeoutError:
                        continue
                    if kind == "delta":
                        yield _sse_frame("delta", {"call_id": sess.call_id, "turn_id": turn_id, "text": payload})
                    elif kind == "done":
                        final_text, served_model = payload
                        final_clean = str(final_text or "").strip()
                        if final_clean:
                            sess.turns.append({"role": "user", "content": text})
                            sess.turns.append({"role": "assistant", "content": final_clean})
                            if len(sess.turns) > MAX_HISTORY_MESSAGES:
                                del sess.turns[:-MAX_HISTORY_MESSAGES]
                            sess.updated_mono = time.monotonic()
                        yield _sse_frame("done", {
                            "call_id": sess.call_id,
                            "turn_id": turn_id,
                            "text": final_clean,
                            "model": served_model,
                        })
                        break
                    elif kind == "error":
                        yield _sse_frame("error", {"call_id": sess.call_id, "turn_id": turn_id, "detail": str(payload)})
                        break
            finally:
                if not task.done():
                    task.cancel()
                    try:
                        await task
                    except BaseException:  # noqa: BLE001
                        pass
                await client.aclose()

        return StreamingResponse(
            _iter_sse(),
            media_type="text/event-stream",
            headers={
                "Cache-Control": "no-store",
                "X-Accel-Buffering": "no",
            },
        )

    async def api_session_end(request: Request, who: Any) -> Response:
        if (bad := _forbidden_if_viewer(who)) is not None:
            return bad
        body = await body_fn(request)
        if not isinstance(body, dict):
            body = {}
        raw_cid = str(body.get("call_id") or "").strip()
        if not raw_cid or not CALL_ID_RE.fullmatch(raw_cid):
            return json_fn(200, {"ok": True, "saved": False, "reason": "no_session"})
        sess = _ACTIVE_CALLS.pop(raw_cid, None)
        if sess is None or len(sess.turns) < 4:
            return json_fn(200, {"ok": True, "saved": False, "reason": "trivial_call"})

        user_chars = sum(len(t["content"].strip()) for t in sess.turns if t["role"] == "user")
        if user_chars < 20:
            return json_fn(200, {"ok": True, "saved": False, "reason": "trivial_call"})

        cfg = await _get_llm_config()
        pool = getattr(state, "pool", None)
        sealer = getattr(state, "sealer", None)
        if cfg is None or not cfg.enabled or not cfg.base_url or pool is None or sealer is None:
            return json_fn(200, {"ok": True, "saved": False, "reason": "summary_unavailable"})
        model = _pick_voice_model(cfg)
        if not model:
            return json_fn(200, {"ok": True, "saved": False, "reason": "summary_unavailable"})

        transcript = "\n".join(
            f"{'我' if t['role'] == 'user' else '小夏'}：{t['content']}"
            for t in sess.turns[-MAX_HISTORY_MESSAGES:]
        )
        client = LLM(
            cfg,
            transport=getattr(state, "llm_transport", None),
            timeout=25.0,
            purpose="voice_call.summary",
            reasoning_effort="none",
        )
        try:
            reply = await client.chat(
                model,
                VOICE_CALL_SUMMARY_PROMPT,
                [{"role": "user", "content": transcript}],
                tools=[],
                max_tokens=220,
                purpose="voice_call.summary",
            )
            has_sub, summary = _extract_summary_json(reply.text)
        except LLMError as exc:
            log.warning("语音通话小结提炼失败: %s", exc)
            return json_fn(200, {"ok": True, "saved": False, "reason": "summary_failed"})
        finally:
            await client.aclose()

        if not has_sub or not summary:
            return json_fn(200, {"ok": True, "saved": False, "reason": "no_substance"})

        async with pool.acquire() as conn:
            row = await domains.create(
                conn,
                domains.COLLECTIONS["journal"],
                {
                    "on_date": _today(),
                    "body": f"【语音通话小结】{summary}",
                    "tags": "语音通话",
                },
                sealer,
                actor="butler",
                source="voice_call",
            )
        return json_fn(200, {
            "ok": True,
            "saved": True,
            "journal_id": row.get("id"),
            "summary": summary,
        })

    return [
        Route("/api/voice-call/status", guard(api_status), methods=["GET"]),
        Route("/api/voice-call/voices", guard(api_voices), methods=["GET"]),
        Route("/api/voice-call/voices/{voice_id:str}/prepare", guard(api_prepare_voice), methods=["POST"]),
        Route("/api/voice-call/asr", guard(api_asr), methods=["POST"]),
        Route("/api/voice-call/tts", guard(api_tts), methods=["POST"]),
        Route("/api/voice-call/session/start", guard(api_session_start), methods=["POST"]),
        Route("/api/voice-call/turn", guard(api_turn), methods=["POST"]),
        Route("/api/voice-call/session/end", guard(api_session_end), methods=["POST"]),
    ]
