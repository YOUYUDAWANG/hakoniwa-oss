"""家里 RTX 5070 Ti 上 Irodori-TTS v5-Small-MF 日语听书客户端与番剧干声声库桥接。"""

from __future__ import annotations

import base64
import logging
import os
import re
import time
from pathlib import Path
from typing import Any, Awaitable, Callable

import httpx

log = logging.getLogger("hakoniwa.reading_tts_irodori")

IRODORI_VOICE_PREFIX = "irodori:"
DEFAULT_IRODORI_URL = ""
SYNTHESIZE_TIMEOUT_SECONDS = 35.0
_COOLDOWN_SECONDS = 45.0
_VOICES_CACHE_TTL = 30.0
_VOICE_ID_RE = re.compile(r"^[a-zA-Z0-9._-]{1,80}$")
_FISH_HEX_RE = re.compile(r"^[0-9a-f]{32}$")
_ANY_IRODORI_TAG_RE = re.compile(r"\[[a-zA-Z0-9_,\-\s]{2,48}\]|<(?:soft|whisper|slow|fast|forceful|emphasis|stress)>")

_FISH_TO_IRODORI_TAGS: dict[str, tuple[str, str]] = {
    "whispering": ("<whisper>[hushed, breathy]", "</whisper>"),
    "soft": ("<soft>[gentle, soft]", "</soft>"),
    "sighing": ("[soft breathy sigh][weary, gentle]", ""),
    "laughing": ("[soft breathy chuckle][amused, smiling tone]", ""),
    "excited": ("[cheerful, animated]", ""),
    "nervous": ("[hesitant, nervous]", ""),
    "sad": ("[melancholic, gentle]", ""),
    "angry": ("[stern, forceful]", ""),
}
_BRACKET_TAG_RE = re.compile(r"^\s*\[([a-zA-Z_]{2,20})\]\s*")

_state: dict[str, Any] = {
    "down_until": 0.0,
    "voices_at": 0.0,
    "voices": [],
    "registered_fish": set(),
}


def reset_runtime_state() -> None:
    _state["down_until"] = 0.0
    _state["voices_at"] = 0.0
    _state["voices"] = []
    _state["registered_fish"] = set()


def irodori_base_url() -> str:
    env = os.environ.get("HAKONIWA_IRODORI_TTS_URL")
    if env is not None:
        raw = env.strip().rstrip("/")
        if raw.lower() in ("", "0", "off", "false", "disabled", "none"):
            return ""
        return raw
    if os.environ.get("PYTEST_CURRENT_TEST"):
        return ""
    return DEFAULT_IRODORI_URL


def is_irodori_voice_id(voice: str) -> bool:
    s = str(voice or "").strip()
    return s.startswith(IRODORI_VOICE_PREFIX) and bool(_VOICE_ID_RE.match(s[len(IRODORI_VOICE_PREFIX) :]))


def strip_irodori_prefix(voice: str) -> str:
    s = str(voice or "").strip()
    return s[len(IRODORI_VOICE_PREFIX) :] if s.startswith(IRODORI_VOICE_PREFIX) else s


_STRONG_SCOPED_RE = re.compile(r"</?(?:forceful|fast|emphasis|stress)>")
# 只过滤强烈戏剧爆发音效，永久保留 [pause] / [soft inhalation] / [soft breathy sigh] / [breathy exhale] 等自然朗读气口
_DRAMATIC_EVENT_RE = re.compile(r"\[(?:sharp gasp|quick inhalation|soft breathy giggle|soft breathy chuckle)\]")
_ALL_IRODORI_BRACKET_RE = re.compile(r"\[[a-zA-Z0-9_,\-\s]{1,64}\]")
_ALL_IRODORI_SCOPED_RE = re.compile(r"</?(?:soft|whisper|slow|fast|forceful|emphasis|stress)>")
_BREATH_TAG_RE = re.compile(r"\[(?:pause|soft inhalation|soft breathy sigh|breathy sigh|breathy exhale)\]")
_DELIVERY_ANY_RE = re.compile(r"\[([a-z][a-z,\-\s]{2,56})\]")
_EVENT_TAGS = frozenset({
    "pause",
    "soft inhalation",
    "quick inhalation",
    "sharp gasp",
    "soft breathy sigh",
    "breathy sigh",
    "breathy exhale",
    "soft breathy chuckle",
    "soft breathy giggle",
    "chuckle",
    "giggle",
    "sigh",
    "gasp",
    "breath",
    "inhale",
    "exhale",
    "cough",
    "yawn",
    "sob",
    "murmur",
    "mutter",
})


def _delivery_mood_bucket(inner: str) -> str:
    low = inner.lower()
    if any(k in low for k in ("whisper", "hushed", "secret")):
        return "whisper"
    if any(k in low for k in ("fluster", "sharp", "stern", "forceful", "angry", "annoy", "urgent", "frustrat", "exasperat", "nervous", "hesitant", "panic", "anxious")):
        return "tense"
    if any(k in low for k in ("playful", "teasing", "amused", "cheerful", "animated", "excited", "lively", "wry", "dry", "bright")):
        return "bright"
    if any(k in low for k in ("melanchol", "sad", "weary", "lonely", "somber", "wistful", "sorrow")):
        return "sad"
    if any(k in low for k in ("warm", "gentle", "tender", "soft", "affection", "fond", "relieved", "soothing")):
        return "warm"
    if any(k in low for k in ("calm", "measured", "flat", "deadpan", "neutral", "quiet", "reflective", "steady", "conversational", "natural", "narration")):
        return "calm"
    return "other"


def _dedup_delivery_tags(text: str, *, is_narration: bool) -> str:
    """去掉块内重复堆叠的各类 Delivery Tag（不限于 narration 结尾），保留全部呼吸/气口 Event Tag。

    - 旁白块（已按情绪转折切块）：每块只保留首处主 Delivery Tag，防止多句平铺标签互掐；
    - 对白块：去掉连续同情绪桶重复标签，整块最多保留 2 个不同情绪桶的 Delivery Tag。
    """
    seen_delivery = 0
    last_bucket = ""
    max_delivery = 1 if is_narration else 2

    def _sub(m: re.Match[str]) -> str:
        nonlocal seen_delivery, last_bucket
        inner = " ".join(m.group(1).strip().lower().split())
        if inner in _EVENT_TAGS:
            return m.group(0)
        bucket = _delivery_mood_bucket(inner)
        if seen_delivery == 0:
            seen_delivery = 1
            last_bucket = bucket
            return m.group(0)
        if seen_delivery >= max_delivery or bucket == last_bucket:
            return ""
        seen_delivery += 1
        last_bucket = bucket
        return m.group(0)

    return _DELIVERY_ANY_RE.sub(_sub, text)


def _pace_narration_text(text: str) -> str:
    """为多句旁白整理朗读节奏：去掉块内重复堆叠的各类 Delivery Tag，仅在长段落换气点与段间补温和气口。"""
    s = str(text or "").strip()
    if not s:
        return ""
    # 1) 去除所有重复堆叠的非事件 Delivery Tag（涵盖 [deadpan, flat, calm] / [melancholic, soft] 等）
    s = _dedup_delivery_tags(s, is_narration=True)
    # 2) 段内不逐句强插停顿（句号本身已有自然停顿），仅在连续无换气超过 ~95 字时补一次轻吸气；段间只补单个 [pause]
    paras = [p.strip() for p in s.splitlines() if p.strip()]
    paced_paras: list[str] = []
    for p in paras:
        parts = re.split(r"(?<=[。！？!?])(?![」』”’\"'）)》】\]])", p)
        parts = [pt.strip() for pt in parts if pt.strip()]
        if len(parts) <= 1:
            paced_paras.append(p)
            continue
        rebuilt: list[str] = []
        chars_since_breath = 0
        for idx, pt in enumerate(parts):
            rebuilt.append(pt)
            chars_since_breath += len(_ALL_IRODORI_BRACKET_RE.sub("", pt))
            if _BREATH_TAG_RE.search(pt):
                chars_since_breath = 0
            if idx + 1 < len(parts):
                nxt = parts[idx + 1]
                if chars_since_breath >= 95 and not _BREATH_TAG_RE.search(pt[-32:]) and not _BREATH_TAG_RE.search(nxt[:36]):
                    rebuilt.append("[soft inhalation]")
                    chars_since_breath = 0
        paced_paras.append("".join(rebuilt))
    if len(paced_paras) <= 1:
        return paced_paras[0] if paced_paras else ""
    out_parts = [paced_paras[0]]
    for nxt_p in paced_paras[1:]:
        prev_p = out_parts[-1]
        if _BREATH_TAG_RE.search(prev_p[-32:]) or _BREATH_TAG_RE.search(nxt_p[:36]):
            out_parts.append("\n" + nxt_p)
        else:
            out_parts.append("[pause]\n" + nxt_p)
    return "".join(out_parts)


def prepare_irodori_text(
    text: str,
    *,
    style_caption: str = "",
    acting_level: int | None = None,
    role: str = "",
) -> tuple[str, str]:
    """将箱庭克制版情绪标签映射为 Irodori v5 原生标注，并按 0~3 感情档位与旁白/对白节奏精细控制。"""
    raw = str(text or "").strip()
    if not raw:
        return "", ""
    is_narration = str(role or "").strip().lower() == "narration"
    lines = [ln.strip() for ln in raw.splitlines() if ln.strip()]
    out_lines: list[str] = []
    has_dialogue_tag = False
    for ln in lines:
        m = _BRACKET_TAG_RE.match(ln)
        if m:
            key = m.group(1).lower()
            rest = ln[m.end() :].strip()
            mapped = _FISH_TO_IRODORI_TAGS.get(key)
            if mapped and rest:
                prefix, suffix = mapped
                out_lines.append(f"{prefix}{rest}{suffix}")
                has_dialogue_tag = True
                continue
        out_lines.append(ln)
    joined = "\n".join(out_lines)
    custom_style = str(style_caption or "").strip()[:240]
    narr_pace_hint = "落ち着いたテンポで、滑らかな抑揚と自然な間合いで語る。"

    def _with_narr_style(base_style: str) -> str:
        if not is_narration:
            return base_style
        if not base_style:
            return f"落ち着いたオーディオブックの朗読調。{narr_pace_hint}"
        if "テンポ" in base_style or "間" in base_style or "ゆっくり" in base_style:
            return base_style
        return f"{base_style}。{narr_pace_hint}"[:240]

    # 显式感情档位控制：0=关闭素读，1=克制书卷，2=自然轻广播剧，3=鲜活顶配满血
    if acting_level is not None:
        lvl = max(0, min(3, int(acting_level)))
        if lvl == 0:
            plain = _ALL_IRODORI_SCOPED_RE.sub("", _ALL_IRODORI_BRACKET_RE.sub("", joined)).strip()
            body = _pace_narration_text(plain or joined) if is_narration else (plain or joined)
            return f"[calm, neutral reading]{body}", _with_narr_style("淡々と落ち着いたニュートラルな朗読、抑揚を抑えて明瞭に読む")
        if lvl == 1:
            plain = _ALL_IRODORI_SCOPED_RE.sub("", _ALL_IRODORI_BRACKET_RE.sub("", joined)).strip()
            body = _pace_narration_text(plain or joined) if is_narration else (plain or joined)
            return f"[calm, gentle, restrained narration]{body}", _with_narr_style("落ち着いた控えめな朗読調、感情を抑えつつ丁寧な間合いで語る")
        if lvl == 2:
            # 保留 Delivery Tag 与 <soft>/<whisper> 与全部自然呼吸气口，只柔化过度激烈的爆发音效
            toned = _STRONG_SCOPED_RE.sub("", joined)
            toned = _DRAMATIC_EVENT_RE.sub("", toned)
            toned = re.sub(r"\s{2,}", " ", toned).strip()
            if is_narration:
                toned = _pace_narration_text(toned)
            else:
                toned = _dedup_delivery_tags(toned, is_narration=False)
            if not _ANY_IRODORI_TAG_RE.search(toned):
                toned = f"[calm, measured narration]{toned}"
            style2 = _with_narr_style(custom_style or "自然で聴きやすい朗読表現、程よい抑揚で滑らかに語る")
            return toned, style2

    if is_narration:
        joined = _pace_narration_text(joined)
    else:
        joined = _dedup_delivery_tags(joined, is_narration=False)
    if not _ANY_IRODORI_TAG_RE.search(joined):
        joined = f"[calm, measured narration]{joined}"
        style = _with_narr_style(custom_style or "落ち着いた自然な朗読調、丁寧な間合いで明瞭に語る")
    elif custom_style:
        style = _with_narr_style(custom_style)
    elif has_dialogue_tag:
        style = "自然で表現豊かな会話口調、滑らかな抑揚"
    else:
        style = _with_narr_style("自然で聴きやすい朗読表現")
    return joined, style


def _in_cooldown(transport: httpx.AsyncBaseTransport | None) -> bool:
    if transport is not None:
        return False
    return time.monotonic() < float(_state["down_until"])


def _mark_down(transport: httpx.AsyncBaseTransport | None, reason: str) -> None:
    if transport is None:
        _state["down_until"] = time.monotonic() + _COOLDOWN_SECONDS
    log.warning("irodori-v5 unavailable (fallback to fish): %s", reason[:180])


async def list_remote_voices(
    *,
    transport: httpx.AsyncBaseTransport | None = None,
    force: bool = False,
) -> list[dict[str, Any]]:
    base = irodori_base_url()
    if not base or _in_cooldown(transport):
        return []
    now = time.monotonic()
    if not force and transport is None and _state["voices"] and (now - float(_state["voices_at"])) < _VOICES_CACHE_TTL:
        return list(_state["voices"])

    kwargs: dict[str, Any] = {"timeout": httpx.Timeout(2.0, connect=1.2)}
    if transport is not None:
        kwargs["transport"] = transport
    try:
        async with httpx.AsyncClient(**kwargs) as client:
            resp = await client.get(f"{base}/voices")
        if resp.status_code != 200:
            return []
        data = resp.json()
    except Exception as exc:
        log.debug("irodori-v5 list_remote_voices skipped: %s", exc)
        return []

    out: list[dict[str, Any]] = []
    for item in data.get("voices") or []:
        if not isinstance(item, dict):
            continue
        vid = str(item.get("id") or "").strip()
        if not vid or not _VOICE_ID_RE.match(vid) or vid.startswith("fish_"):
            continue
        full_id = f"{IRODORI_VOICE_PREFIX}{vid}"
        work = str(item.get("work") or "").strip()
        cv = str(item.get("cv") or "").strip()
        src = str(item.get("source") or "").strip()[:40]
        is_supporting = (src == "irodori-supporting-pool") or vid.startswith("sup_")
        dur = item.get("duration_s")
        desc_parts = ["本地 5070 Ti 通用配角池" if is_supporting else "本地 5070 Ti 原声干声"]
        if work and not is_supporting:
            desc_parts.append(work)
        if cv:
            desc_parts.append(f"CV: {cv}")
        if dur:
            desc_parts.append(f"{dur}s")
        out.append({
            "id": full_id,
            "reference_id": full_id,
            "name": str(item.get("name") or vid)[:60],
            "lang": "ja",
            "category": "supporting" if is_supporting else "anime",
            "gender": str(item.get("gender") or "female").strip()[:12],
            "archetype": str(item.get("archetype") or "female_gentle").strip()[:24],
            "description": " · ".join(desc_parts)[:140],
            "sample_audio": f"/api/books/tts/preview?model=irodori-v5&voice={full_id}",
            "provider": "irodori-v5",
            "source": src,
            "builtin": True,
        })
    out.sort(key=lambda v: (1 if v.get("category") == "supporting" else 0, str(v.get("id") or "")))
    if transport is None:
        _state["voices"] = out
        _state["voices_at"] = now
    return out


async def fetch_remote_preview(
    voice: str,
    *,
    transport: httpx.AsyncBaseTransport | None = None,
) -> bytes | None:
    base = irodori_base_url()
    vid = strip_irodori_prefix(voice)
    if not base or not _VOICE_ID_RE.match(vid):
        return None
    kwargs: dict[str, Any] = {"timeout": httpx.Timeout(8.0, connect=2.0)}
    if transport is not None:
        kwargs["transport"] = transport
    try:
        async with httpx.AsyncClient(**kwargs) as client:
            resp = await client.get(f"{base}/voices/{vid}/preview")
        if resp.status_code == 200 and len(resp.content) > 256:
            return resp.content
    except Exception as exc:
        log.warning("irodori-v5 preview fetch failed for %s: %s", vid, exc)
    return None


async def synthesize_via_irodori(
    text: str,
    *,
    voice: str = "",
    fmt: str = "mp3",
    seed: int = 42,
    style_caption: str = "",
    acting_level: int | None = None,
    role: str = "",
    continuation_audio: Path | bytes | None = None,
    original_text: str = "",
    num_steps: int | None = None,
    fish_sample_loader: Callable[[str], Awaitable[Path | None]] | None = None,
    transport: httpx.AsyncBaseTransport | None = None,
) -> tuple[bytes, str] | None:
    """调用家里 5070 Ti Irodori v5 合成日语音频；不可用/显存忙时返回 None 由调用方无感回落 Fish。"""
    base = irodori_base_url()
    if not base or _in_cooldown(transport):
        return None

    target_voice = ""
    raw_v = str(voice or "").strip()
    if is_irodori_voice_id(raw_v):
        target_voice = strip_irodori_prefix(raw_v)
    elif _FISH_HEX_RE.fullmatch(raw_v.lower()):
        fid = raw_v.lower()
        target_voice = f"fish_{fid}"
        if target_voice not in _state["registered_fish"] and fish_sample_loader is not None:
            sample_path = await fish_sample_loader(fid)
            if sample_path and sample_path.is_file():
                ok = await _register_sample(base, target_voice, sample_path, transport=transport)
                if not ok:
                    return None
                _state["registered_fish"].add(target_voice)
            else:
                return None
    elif not raw_v:
        # 未指定声线时优先选已注册的 shiori 或任意非 aris 日语干声，避免落到默认 aris
        remotes = await list_remote_voices(transport=transport)
        if remotes:
            target_voice = strip_irodori_prefix(remotes[0]["id"])
        else:
            return None
    else:
        return None

    is_narration = str(role or "").strip().lower() == "narration"
    tagged_text, resolved_style = prepare_irodori_text(
        text, style_caption=style_caption, acting_level=acting_level, role=role
    )
    req_fmt = "mp3" if fmt == "mp3" else "wav"
    payload: dict[str, Any] = {
        "text": tagged_text,
        "voice": target_voice,
        "style_caption": resolved_style,
        "format": req_fmt,
        "seed": seed,
    }
    if is_narration:
        # 旁白专属从容朗读参数：微松语速、解耦声线与演技引导，避免逐句生硬拉慢拖沓
        payload["duration_scale"] = 1.02
        payload["cfg_scale_speaker"] = 3.8
        payload["cfg_scale_style"] = 5.5
    if num_steps is not None:
        payload["num_steps"] = max(4, min(60, int(num_steps)))
    if continuation_audio is not None and str(original_text or "").strip():
        try:
            raw_c = continuation_audio.read_bytes() if isinstance(continuation_audio, Path) else bytes(continuation_audio)
            if 512 < len(raw_c) <= 8 * 1024 * 1024:
                payload["continuation_audio_b64"] = base64.b64encode(raw_c).decode("ascii")
                payload["original_text"] = str(original_text).strip()[:500]
        except OSError:
            pass
    kwargs: dict[str, Any] = {"timeout": httpx.Timeout(SYNTHESIZE_TIMEOUT_SECONDS, connect=2.5)}
    if transport is not None:
        kwargs["transport"] = transport

    try:
        async with httpx.AsyncClient(**kwargs) as client:
            resp = await client.post(f"{base}/synthesize", json=payload)
    except httpx.HTTPError as exc:
        _mark_down(transport, f"{type(exc).__name__}: {exc}")
        return None

    if resp.status_code == 200 and len(resp.content) > 256:
        ctype = (resp.headers.get("content-type") or f"audio/{'mpeg' if req_fmt == 'mp3' else 'wav'}").split(";")[0].strip()
        return resp.content, ctype

    if resp.status_code == 400 and target_voice.startswith("fish_"):
        # 家里服务重启或未注册该 fish 声线：清掉本地记忆、尝试补注册一次再合成
        _state["registered_fish"].discard(target_voice)
        fid = target_voice[5:]
        if fish_sample_loader is not None:
            sample_path = await fish_sample_loader(fid)
            if sample_path and sample_path.is_file() and await _register_sample(base, target_voice, sample_path, transport=transport):
                _state["registered_fish"].add(target_voice)
                try:
                    async with httpx.AsyncClient(**kwargs) as client:
                        resp2 = await client.post(f"{base}/synthesize", json=payload)
                    if resp2.status_code == 200 and len(resp2.content) > 256:
                        ctype = (resp2.headers.get("content-type") or "audio/mpeg").split(";")[0].strip()
                        return resp2.content, ctype
                except httpx.HTTPError:
                    pass

    if resp.status_code == 503 and "gpu_busy" in (resp.text or ""):
        # 单次 GPU 锁/显存瞬时忙时仅当次降级回落，绝不把整台 5070 Ti 熔断 45 秒
        log.info("irodori-v5 gpu_busy, single-chunk fallback to fish: %s", (resp.text or "")[:120])
    elif resp.status_code in (502, 503, 504):
        _mark_down(transport, f"HTTP {resp.status_code}: {(resp.text or '')[:120]}")
    else:
        log.warning("irodori-v5 HTTP %s voice=%s: %s", resp.status_code, target_voice, (resp.text or "")[:140])
    return None


async def _register_sample(
    base: str,
    voice_id: str,
    sample_path: Path,
    *,
    transport: httpx.AsyncBaseTransport | None = None,
) -> bool:
    kwargs: dict[str, Any] = {"timeout": httpx.Timeout(25.0, connect=2.5)}
    if transport is not None:
        kwargs["transport"] = transport
    try:
        b64 = base64.b64encode(sample_path.read_bytes()).decode("ascii")
        async with httpx.AsyncClient(**kwargs) as client:
            resp = await client.post(
                f"{base}/voices/register",
                json={"voice_id": voice_id, "name": voice_id, "source": "fish-bridge", "audio_b64": b64},
            )
        return 200 <= resp.status_code < 300
    except Exception as exc:
        # 单个 Fish 零样本注册失败/超时绝不连坐熔断全部 irodori 原声干声
        log.warning("irodori-v5 register %s skipped: %s", voice_id, exc)
        return False


async def get_irodori_health(*, transport: httpx.AsyncBaseTransport | None = None) -> dict[str, Any]:
    """探测家里 5070 Ti Irodori v5 服务在线状态与模型档位。"""
    base = irodori_base_url()
    if not base:
        return {"ok": False, "error": "irodori_disabled"}
    kwargs: dict[str, Any] = {"timeout": httpx.Timeout(3.0, connect=1.5)}
    if transport is not None:
        kwargs["transport"] = transport
    try:
        async with httpx.AsyncClient(**kwargs) as client:
            resp = await client.get(f"{base}/health")
        if resp.status_code == 200:
            return dict(resp.json())
        return {"ok": False, "error": f"HTTP {resp.status_code}"}
    except Exception as exc:
        return {"ok": False, "error": str(exc)[:140]}


async def list_remote_voices_raw(*, transport: httpx.AsyncBaseTransport | None = None) -> list[dict[str, Any]]:
    """读取家里 5070 Ti 原始声库元数据（含 work/cv/gender/duration_s）。"""
    base = irodori_base_url()
    if not base:
        return []
    kwargs: dict[str, Any] = {"timeout": httpx.Timeout(4.0, connect=1.5)}
    if transport is not None:
        kwargs["transport"] = transport
    try:
        async with httpx.AsyncClient(**kwargs) as client:
            resp = await client.get(f"{base}/voices")
        if resp.status_code == 200:
            data = resp.json()
            return [v for v in (data.get("voices") or []) if isinstance(v, dict)]
    except Exception as exc:
        log.warning("irodori-v5 list_remote_voices_raw failed: %s", exc)
    return []


async def upload_extract_audio(
    job_id: str,
    label: str,
    audio_path: Path,
    *,
    ext: str = "flac",
    transport: httpx.AsyncBaseTransport | None = None,
) -> dict[str, Any]:
    """将单集抽出的轻量音轨流式上传至家里 5070 Ti 干声提取服务。"""
    base = irodori_base_url()
    if not base:
        raise RuntimeError("Irodori 5070 Ti 地址未配置")
    kwargs: dict[str, Any] = {"timeout": httpx.Timeout(180.0, connect=5.0)}
    if transport is not None:
        kwargs["transport"] = transport
    raw = audio_path.read_bytes()
    async with httpx.AsyncClient(**kwargs) as client:
        resp = await client.post(
            f"{base}/extract/upload",
            params={"job_id": job_id, "label": label, "ext": ext},
            content=raw,
            headers={"Content-Type": "application/octet-stream"},
        )
    if resp.status_code != 200:
        raise RuntimeError(f"上传音轨到 5070 Ti 失败 (HTTP {resp.status_code}): {(resp.text or '')[:160]}")
    return dict(resp.json())


async def start_extract_job(
    job_id: str,
    *,
    work: str = "",
    episodes: list[dict[str, Any]] | None = None,
    dist_thresh: float = 0.42,
    clip_window: str = "",
    no_dereverb: bool = False,
    transport: httpx.AsyncBaseTransport | None = None,
) -> dict[str, Any]:
    """在家里 5070 Ti 启动异步番剧原声提取与聚类任务（支持直接传直链由 5070 Ti 拉流抽音轨）。"""
    base = irodori_base_url()
    if not base:
        raise RuntimeError("Irodori 5070 Ti 地址未配置")
    kwargs: dict[str, Any] = {"timeout": httpx.Timeout(20.0, connect=3.0)}
    if transport is not None:
        kwargs["transport"] = transport
    payload: dict[str, Any] = {
        "job_id": job_id,
        "work": work,
        "dist_thresh": dist_thresh,
        "clip_window": clip_window,
        "no_dereverb": no_dereverb,
    }
    if episodes:
        payload["episodes"] = episodes
    async with httpx.AsyncClient(**kwargs) as client:
        resp = await client.post(f"{base}/extract/jobs", json=payload)
    if resp.status_code != 200:
        raise RuntimeError(f"启动 5070 Ti 干声提取失败 (HTTP {resp.status_code}): {(resp.text or '')[:160]}")
    return dict(resp.json())


async def get_extract_job(
    job_id: str,
    *,
    transport: httpx.AsyncBaseTransport | None = None,
) -> dict[str, Any] | None:
    base = irodori_base_url()
    if not base:
        return None
    kwargs: dict[str, Any] = {"timeout": httpx.Timeout(10.0, connect=2.5)}
    if transport is not None:
        kwargs["transport"] = transport
    async with httpx.AsyncClient(**kwargs) as client:
        resp = await client.get(f"{base}/extract/jobs/{job_id}")
    if resp.status_code == 404:
        return None
    if resp.status_code != 200:
        raise RuntimeError(f"查询 5070 Ti 提取进度失败 (HTTP {resp.status_code})")
    return dict(resp.json()).get("job")


async def commit_extract_job(
    job_id: str,
    mappings: list[dict[str, Any]],
    *,
    cleanup: bool = True,
    transport: httpx.AsyncBaseTransport | None = None,
) -> dict[str, Any]:
    """把识别出的角色映射提交给 5070 Ti，就地预编码 DACVAE .pt 并入库声库。"""
    base = irodori_base_url()
    if not base:
        raise RuntimeError("Irodori 5070 Ti 地址未配置")
    kwargs: dict[str, Any] = {"timeout": httpx.Timeout(120.0, connect=3.0)}
    if transport is not None:
        kwargs["transport"] = transport
    async with httpx.AsyncClient(**kwargs) as client:
        resp = await client.post(
            f"{base}/extract/jobs/{job_id}/commit",
            json={"mappings": mappings, "cleanup": cleanup},
        )
    if resp.status_code != 200:
        raise RuntimeError(f"提交 5070 Ti 声纹入库失败 (HTTP {resp.status_code}): {(resp.text or '')[:160]}")
    # 刷新本地声库缓存，立即可见新原声
    _state["voices_at"] = 0.0
    return dict(resp.json())
