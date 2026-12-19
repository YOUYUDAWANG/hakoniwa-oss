"""箱庭阅读多引擎听书服务（2026-12-10 升级整段连读 + 句级时间轴 + 微软极稳播音）。

支持两套零额外费用引擎：
1. Fish Audio（经 HG 网关 `s3-pro-free` / `s2.1-pro-free`）：二次元与角色声线，整段合成并用 PyAV 捕捉真实气口停顿对齐句级高亮；
2. 微软极稳播音（`edge-neural`，Edge Neural TTS）：情绪极其平稳、长听不累，直接产出精确句级时间戳；
全部走 `~/.hakoniwa/books/tts_cache/` 磁盘 LRU 缓存（MP3 + `.timings.json`），同段重听 <5ms 命中。
"""

from __future__ import annotations

import asyncio
import array
from dataclasses import dataclass
import hashlib
import io
import json
import logging
import math
import os
import re
import time
import uuid
import zlib
from pathlib import Path
from typing import Any, Callable, Awaitable
from urllib.parse import urlencode

import asyncpg
import httpx

from . import books, reading_dict, reading_nlp, reading_tts_irodori, reading_tts_presets, reading_tts_script, viewer
from .brain.llm import load_config
from .config import Settings, get_settings
from .seal import Sealer

log = logging.getLogger("hakoniwa.reading_tts")

FISH_ALLOWED_MODELS = ("s3-pro-free", "s2.1-pro-free")
EDGE_TTS_MODEL = reading_tts_presets.EDGE_TTS_MODEL
IRODORI_TTS_MODEL = reading_tts_presets.IRODORI_TTS_MODEL
ALLOWED_TTS_MODELS = (IRODORI_TTS_MODEL, "s3-pro-free", "s2.1-pro-free", EDGE_TTS_MODEL)
DEFAULT_TTS_MODEL = "s3-pro-free"
ALLOWED_FORMATS = ("mp3", "wav", "opus")
MAX_TTS_CHARS = 2500
TTS_CACHE_MAX_BYTES = 512 * 1024 * 1024
TTS_VOICES_SETTINGS_KEY = "books.tts_voices"
TTS_IRODORI_CATALOG_KEY = "books.tts_irodori_catalog"
TTS_PRONUNCIATIONS_SETTINGS_KEY = "books.tts_pronunciations"
_MP3_VALID_RATES = (16000, 22050, 24000, 32000, 44100, 48000)
_HAS_JA_KANA_RE = re.compile(r"[\u3041-\u3096\u309d-\u309f\u30a1-\u30fa\u30fd-\u30ff\uff66-\uff9f]")
_FISH_NATIVE_TAG_RE = re.compile(
    r"\[(?:whispering|sighing|excited|nervous|sad|angry|laughing|soft)\]",
    re.IGNORECASE,
)
_IRODORI_CONTROL_TAG_RE = re.compile(
    r"</?(?:soft|whisper|slow|fast|forceful|emphasis|stress)>|"
    r"\[(?:[a-z]{2,24}(?:(?:,\s*|\s+|-)[a-z]{2,24})+)\]|"
    r"\[(?:pause|sigh|gasp|chuckle|giggle|breath|inhale|exhale|murmur|mutter|sob|yawn|cough|hesitant|playful|teasing|calm|gentle|hushed|breathy|weary|solemn|stern|forceful|cheerful|animated|melancholic|tender)\]"
)
_TTS_CONTROL_TAG_RE = re.compile(
    r"(?:" + _FISH_NATIVE_TAG_RE.pattern + r"|" + _IRODORI_CONTROL_TAG_RE.pattern + r")"
)
_RECENT_IRODORI_AUDIO: dict[tuple[int | None, str, str], tuple[Path, str]] = {}
_RECENT_IRODORI_MAX = 128
_LAST_CACHE_PRUNE_AT = 0.0
_JA_PURE_KANA_RE = re.compile(r"^[\u3041-\u3096\u30A1-\u30FA\u30FC]+$")
# 上下文强依赖同形多音词：仅在极低假名防汉语漂移场景才转假名，常规日语句交由语音模型按语境判定
_JA_AMBIGUOUS_HETERONYMS = frozenset({
    "辛い", "人気", "生物", "市場", "開く", "大人", "上手", "下手",
    "一言", "風", "額", "角", "表", "裏", "仮名", "重箱", "工夫", "御飯", "明日",
})

FISH_CATALOG_URL = "https://api.fish.audio/model"
_FISH_URL_ID_RE = re.compile(r"(?:fish\.audio/(?:m|model)/|^)([0-9a-fA-F]{32})(?:[/?#]|$)")
_EDGE_VOICE_RE = re.compile(r"^[a-z]{2,3}-[A-Z]{2}(?:-[a-z]+)?-[A-Za-z0-9]+Neural$")

EDGE_VOICE_PRESETS = reading_tts_presets.EDGE_VOICE_PRESETS
DEFAULT_VOICE_PRESETS = reading_tts_presets.DEFAULT_VOICE_PRESETS

_EDGE_PREVIEW_TEXT: dict[str, str] = {
    "ja": "京都の秋は静かで、朝の光が杉の梢を通り抜けるとき、池の水面が静かに揺れた。",
    "zh": "窗外的秋风轻轻拂过书页，灯光安静而柔和，正适合慢慢听完这一章。",
    "en": "The autumn morning was quiet, and golden sunlight drifted softly across the open page.",
}


@dataclass(frozen=True)
class TTSResult:
    path: Path
    media_type: str
    cache_hit: bool
    provider: str
    duration_ms: int
    timings: list[list[int]]


def _extract_voice_id(raw: str) -> str:
    s = str(raw or "").strip()
    if not s:
        return ""
    m = _FISH_URL_ID_RE.search(s)
    if m:
        return m.group(1).lower()
    return s[:120]


class BookTTSError(books.BooksError):
    """听书合成输入或配置错误。"""


class BookTTSUnavailable(books.BooksUnavailable):
    """Fish Audio 上游暂不可用，客户端可平滑降级至离线系统朗读。"""


def tts_cache_dir(settings: Settings | None = None) -> Path:
    d = books.books_dir(settings) / "tts_cache"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _normalize_model(raw: str) -> str:
    m = str(raw or "").strip().lower()
    if m in ("irodori", "irodori-v5", "irodori_v5", "irodori-tts"):
        return IRODORI_TTS_MODEL
    if m in ("edge", "edge-tts", "edge_tts", "edge-neural", "microsoft", "ms-edge"):
        return EDGE_TTS_MODEL
    for prefix in ("fish/", "fish-audio/", "fishaudio/"):
        if m.startswith(prefix):
            m = m[len(prefix) :].strip()
            break
    if not m:
        return DEFAULT_TTS_MODEL
    if m not in ALLOWED_TTS_MODELS:
        raise BookTTSError(f"听书模型仅支持：{' / '.join(ALLOWED_TTS_MODELS)}")
    return m


def _normalize_format(raw: str) -> tuple[str, str]:
    fmt = str(raw or "mp3").strip().lower() or "mp3"
    if fmt not in ALLOWED_FORMATS:
        raise BookTTSError("音频格式仅支持 mp3 / wav / opus")
    media = {"mp3": "audio/mpeg", "wav": "audio/wav", "opus": "audio/ogg"}[fmt]
    return fmt, media


def _clean_tts_text(raw: str) -> str:
    """保留自然段落换行以产生呼吸停顿，同时折合行内多余空白。"""
    lines = [" ".join(line.split()) for line in str(raw or "").replace("\r\n", "\n").split("\n")]
    return "\n".join(ln for ln in lines if ln).strip()


def _clean_sentences(raw: list[Any] | None) -> list[str]:
    if not isinstance(raw, list):
        return []
    out: list[str] = []
    for item in raw[:24]:
        s = " ".join(str(item or "").split()).strip()
        if s:
            out.append(s)
    return out


def has_japanese_kana(text: str) -> bool:
    """判定文本是否包含真正的日文假名（排除译名中点 `・` U+30FB 与独立长音符 `ー` U+30FC）。"""
    return bool(_HAS_JA_KANA_RE.search(str(text or "")))


def _default_edge_voice_for_text(text: str) -> str:
    if has_japanese_kana(text):
        return "ja-JP-NanamiNeural"
    for ch in text:
        if 0x4E00 <= ord(ch) <= 0x9FFF:
            return "zh-CN-XiaoxiaoNeural"
    return "en-US-AvaMultilingualNeural"


def _normalize_edge_voice(raw: str, text: str) -> str:
    v = str(raw or "").strip()
    if v and _EDGE_VOICE_RE.match(v):
        return v
    return _default_edge_voice_for_text(text)


def _strip_tts_control_tags(text: str) -> str:
    return re.sub(r"\s{2,}", " ", _TTS_CONTROL_TAG_RE.sub("", str(text or ""))).strip()


def _cont_key(text: str) -> str:
    """按前一块去标签后的精确尾段哈希索引续写音频，杜绝并发错配与碰撞。"""
    plain = _strip_tts_control_tags(text)
    norm = "".join(ch for ch in plain if not ch.isspace())
    if not norm:
        return ""
    return hashlib.sha256(norm[-160:].encode("utf-8")).hexdigest()[:24]


def _remember_irodori_audio(book_id: int | None, voice: str, text: str, path: Path) -> None:
    ckey = _cont_key(text)
    if not ckey:
        return
    full_key = (book_id, voice, ckey)
    _RECENT_IRODORI_AUDIO.pop(full_key, None)
    while len(_RECENT_IRODORI_AUDIO) >= _RECENT_IRODORI_MAX:
        _RECENT_IRODORI_AUDIO.pop(next(iter(_RECENT_IRODORI_AUDIO)))
    _RECENT_IRODORI_AUDIO[full_key] = (path, _strip_tts_control_tags(text))


def _sentence_speech_weight(text: str) -> float:
    clean = _strip_tts_control_tags(text)
    w = 0.0
    in_latin = False
    for ch in clean:
        code = ord(ch)
        if 0x3040 <= code <= 0x30FF:
            w += 0.95
            in_latin = False
        elif 0x4E00 <= code <= 0x9FFF:
            w += 1.0
            in_latin = False
        elif ch.isascii() and ch.isalpha():
            if not in_latin:
                w += 2.2
                in_latin = True
        elif ch.isdigit():
            w += 1.0
            in_latin = False
        elif ch in "。！？!?…":
            w += 2.2
            in_latin = False
        elif ch in "、，,;；：:":
            w += 0.85
            in_latin = False
        else:
            in_latin = False
    return max(1.0, w)


def _weighted_timings(sentences: list[str], total_ms: int) -> list[list[int]]:
    if not sentences:
        return []
    dur = max(1, int(total_ms))
    if len(sentences) == 1:
        return [[0, dur]]
    weights = [_sentence_speech_weight(s) for s in sentences]
    total_w = sum(weights) or 1.0
    out: list[list[int]] = []
    acc = 0.0
    prev = 0
    for i, w in enumerate(weights):
        acc += w
        end = dur if i == len(weights) - 1 else min(dur, max(prev, int(round(dur * acc / total_w))))
        out.append([prev, end])
        prev = end
    return out


def _decode_audio_envelope_ms(audio_bytes: bytes) -> tuple[int, list[tuple[int, float]]]:
    """用 PyAV 快速解码 8kHz 单声道 20ms 帧能量包络，供 Fish Audio 句间停顿对齐。"""
    try:
        import av  # type: ignore
    except ImportError:
        return 0, []
    try:
        container = av.open(io.BytesIO(audio_bytes))
        stream = next((s for s in container.streams if s.type == "audio"), None)
        if stream is None:
            return 0, []
        resampler = av.AudioResampler(format="s16", layout="mono", rate=8000)
        pcm = bytearray()
        for frame in container.decode(stream):
            for out_f in resampler.resample(frame):
                pcm.extend(bytes(out_f.planes[0])[: out_f.samples * 2])
        for out_f in resampler.resample(None):
            pcm.extend(bytes(out_f.planes[0])[: out_f.samples * 2])
        container.close()
    except Exception:
        return 0, []
    samples = array.array("h")
    usable = (len(pcm) // 2) * 2
    if usable <= 0:
        return 0, []
    samples.frombytes(pcm[:usable])
    total_ms = int(round(len(samples) * 1000.0 / 8000.0))
    step = 160  # 20ms @ 8kHz
    env: list[tuple[int, float]] = []
    for off in range(0, len(samples), step):
        seg = samples[off : off + step]
        if not seg:
            break
        rms = math.sqrt(sum(v * v for v in seg) / len(seg))
        env.append((int(round((off + len(seg) * 0.5) * 1000.0 / 8000.0)), rms))
    return total_ms, env


def _envelope_from_samples(samples: array.array, sample_rate: int) -> tuple[int, list[tuple[int, float]]]:
    if not samples or sample_rate <= 0:
        return 0, []
    total_ms = int(round(len(samples) * 1000.0 / float(sample_rate)))
    step = max(1, int(round(sample_rate * 0.02)))  # 20ms
    env: list[tuple[int, float]] = []
    for off in range(0, len(samples), step):
        seg = samples[off : off + step]
        if not seg:
            break
        rms = math.sqrt(sum(v * v for v in seg) / len(seg))
        env.append((int(round((off + len(seg) * 0.5) * 1000.0 / float(sample_rate))), rms))
    return total_ms, env


def _master_tts_audio(
    audio_bytes: bytes,
    *,
    fmt: str = "mp3",
    target_rms_dbfs: float = -16.0,
) -> tuple[bytes, int, list[tuple[int, float]], int]:
    """同棚响度归一化（-16 dBFS + 软限幅防爆音）+ 头尾多余静音裁切，单趟产出句级对齐包络。

    返回 (处理后音频字节, 时长ms, 20ms能量包络, 头部裁去ms)。
    若字节非真实可解码音频（如单测 mock）或编码器缺失，原样安全回退。
    """
    if fmt != "mp3" or len(audio_bytes) <= 256:
        total_ms, env = _decode_audio_envelope_ms(audio_bytes)
        return audio_bytes, total_ms, env, 0
    try:
        import av  # type: ignore
    except ImportError:
        return audio_bytes, 0, [], 0

    try:
        ic = av.open(io.BytesIO(audio_bytes))
        ist = next((s for s in ic.streams if s.type == "audio"), None)
        if ist is None:
            ic.close()
            return audio_bytes, 0, [], 0
        raw_sr = int(getattr(ist, "rate", 0) or 24000)
        sr = raw_sr if raw_sr in _MP3_VALID_RATES else 24000
        resampler = av.AudioResampler(format="s16", layout="mono", rate=sr)
        pcm = bytearray()
        for frame in ic.decode(ist):
            for out_f in resampler.resample(frame):
                pcm.extend(bytes(out_f.planes[0])[: out_f.samples * 2])
        for out_f in resampler.resample(None):
            pcm.extend(bytes(out_f.planes[0])[: out_f.samples * 2])
        ic.close()
    except Exception:
        return audio_bytes, 0, [], 0

    usable = (len(pcm) // 2) * 2
    if usable <= 0:
        return audio_bytes, 0, [], 0
    samples = array.array("h")
    samples.frombytes(pcm[:usable])
    if len(samples) < int(sr * 0.08):
        total_ms, env = _envelope_from_samples(samples, sr)
        return audio_bytes, total_ms, env, 0

    step = max(1, int(round(sr * 0.02)))  # 20ms 帧
    frame_rms: list[float] = []
    for off in range(0, len(samples), step):
        seg = samples[off : off + step]
        if not seg:
            break
        frame_rms.append(math.sqrt(sum(v * v for v in seg) / len(seg)))
    pos_rms = sorted(r for r in frame_rms if r > 1.0)
    if not pos_rms:
        total_ms, env = _envelope_from_samples(samples, sr)
        return audio_bytes, total_ms, env, 0

    p80 = pos_rms[min(len(pos_rms) - 1, int(len(pos_rms) * 0.80))]
    sil_thresh = max(140.0, p80 * 0.07)
    active_indices = [idx for idx, r in enumerate(frame_rms) if r > sil_thresh]

    trim_start_sample = 0
    trim_end_sample = len(samples)
    if active_indices:
        head_pad = int(round(sr * 0.045))  # 45ms 自然呼吸起音保护
        tail_pad = int(round(sr * 0.070))  # 70ms 自然尾音余韵保护
        cand_start = max(0, active_indices[0] * step - head_pad)
        cand_end = min(len(samples), (active_indices[-1] + 1) * step + tail_pad)
        if cand_end - cand_start >= int(sr * 0.12):
            trim_start_sample = cand_start
            trim_end_sample = cand_end

    trim_head_ms = int(round(trim_start_sample * 1000.0 / float(sr)))
    trim_tail_ms = int(round((len(samples) - trim_end_sample) * 1000.0 / float(sr)))

    active_sq = [frame_rms[idx] * frame_rms[idx] for idx in active_indices] if active_indices else [r * r for r in pos_rms]
    active_rms = math.sqrt(sum(active_sq) / max(1, len(active_sq)))
    target_rms = 32768.0 * (10.0 ** (target_rms_dbfs / 20.0))
    gain = max(0.35, min(3.2, target_rms / max(active_rms, 1.0)))

    # 原音响度与头尾留白都已理想时，零重编码直出以保真省算力
    if trim_head_ms < 28 and trim_tail_ms < 35 and 0.88 <= gain <= 1.14:
        total_ms, env = _envelope_from_samples(samples, sr)
        return audio_bytes, total_ms, env, 0

    sliced = samples[trim_start_sample:trim_end_sample]
    if abs(gain - 1.0) > 0.03:
        knee = 29490.0  # 0.90 full-scale 软膝起点
        ceil_span = 2280.0
        lut = array.array("h", [0] * 65536)
        for idx_u in range(65536):
            scaled = (idx_u - 32768) * gain
            if -knee <= scaled <= knee:
                val = int(round(scaled))
            elif scaled > 0:
                val = int(round(knee + ceil_span * math.tanh((scaled - knee) / ceil_span)))
            else:
                val = int(round(-knee + ceil_span * math.tanh((scaled + knee) / ceil_span)))
            lut[idx_u] = max(-32767, min(32767, val))
        processed = array.array("h", (lut[v + 32768] for v in sliced))
    else:
        processed = array.array("h", sliced)

    # 极短防爆音边缘淡入(8ms)/淡出(12ms)，杜绝裁切点产生微弱咔哒声
    fade_in = min(int(round(sr * 0.008)), len(processed) // 4)
    for i in range(fade_in):
        processed[i] = int(round(processed[i] * (i / float(fade_in))))
    fade_out = min(int(round(sr * 0.012)), len(processed) // 4)
    if fade_out > 0:
        base_idx = len(processed) - fade_out
        for i in range(fade_out):
            processed[base_idx + i] = int(round(processed[base_idx + i] * ((fade_out - 1 - i) / float(fade_out))))

    try:
        out_buf = io.BytesIO()
        oc = av.open(out_buf, mode="w", format="mp3")
        ost = oc.add_stream("libmp3lame", rate=sr, layout="mono")
        ost.bit_rate = 128000
        enc_resampler = av.AudioResampler(format=ost.codec_context.format.name, layout="mono", rate=sr)
        frame_size = 1152
        raw_bytes = processed.tobytes()
        for off in range(0, len(processed), frame_size):
            cnt = min(frame_size, len(processed) - off)
            fr = av.AudioFrame(format="s16", layout="mono", samples=cnt)
            fr.sample_rate = sr
            fr.pts = off
            fr.planes[0].update(raw_bytes[off * 2 : (off + cnt) * 2])
            for rf in enc_resampler.resample(fr):
                for pkt in ost.encode(rf):
                    oc.mux(pkt)
        for rf in enc_resampler.resample(None):
            for pkt in ost.encode(rf):
                oc.mux(pkt)
        for pkt in ost.encode(None):
            oc.mux(pkt)
        oc.close()
        out_bytes = out_buf.getvalue()
        if len(out_bytes) > 128:
            total_ms, env = _envelope_from_samples(processed, sr)
            return out_bytes, total_ms, env, trim_head_ms
    except Exception as exc:
        log.warning("tts mastering re-encode fallback: %s", exc)

    total_ms, env = _envelope_from_samples(samples, sr)
    return audio_bytes, total_ms, env, 0


def _effective_spoken_units(text: str) -> float:
    clean = _strip_tts_control_tags(text)
    units = 0.0
    in_latin = False
    for ch in clean:
        code = ord(ch)
        if 0x3040 <= code <= 0x30FF or 0x4E00 <= code <= 0x9FFF:
            units += 1.0
            in_latin = False
        elif ch.isascii() and ch.isalpha():
            if not in_latin:
                units += 2.5
                in_latin = True
        elif ch.isdigit():
            units += 1.0
            in_latin = False
        else:
            in_latin = False
    return units


def _is_anomalous_tts_audio(text: str, dur_ms: int) -> bool:
    """检测截断吞字或模型复读拖尾等坏音频，防止坏音写入长期缓存。"""
    if dur_ms <= 0:
        return False
    units = _effective_spoken_units(text)
    if units >= 12.0 and dur_ms < int(units * 45):
        return True
    if units >= 6.0 and dur_ms > max(9000, int(units * 950)):
        return True
    return False


def _align_audio_timings(
    audio_bytes: bytes,
    sentences: list[str],
    *,
    predecoded: tuple[int, list[tuple[int, float]]] | None = None,
) -> tuple[int, list[list[int]]]:
    """依据真实音频时长与句间气口静音谷值，返回单调不重叠的 [start_ms, end_ms] 列表。"""
    total_ms, env = predecoded if predecoded is not None else _decode_audio_envelope_ms(audio_bytes)
    if total_ms <= 0:
        est = max(400, int(sum(_sentence_speech_weight(s) for s in (sentences or [""])) * 180))
        return est, _weighted_timings(sentences, est)
    if not sentences:
        return total_ms, []
    if len(sentences) == 1:
        return total_ms, [[0, total_ms]]
    base = _weighted_timings(sentences, total_ms)
    pos_rms = sorted(r for _, r in env if r > 1.0)
    if not pos_rms:
        return total_ms, base
    p75 = pos_rms[int(len(pos_rms) * 0.75)]
    thresh = max(120.0, p75 * 0.14)
    valleys: list[tuple[int, int]] = []  # (mid_ms, span_ms)
    run_start: int | None = None
    run_end = 0
    for ms, rms in env:
        if rms <= thresh:
            if run_start is None:
                run_start = ms
            run_end = ms + 20
        elif run_start is not None:
            if run_end - run_start >= 80:
                valleys.append(((run_start + run_end) // 2, run_end - run_start))
            run_start = None
    if run_start is not None and run_end - run_start >= 80:
        valleys.append(((run_start + run_end) // 2, run_end - run_start))
    if not valleys:
        return total_ms, base

    cuts = [0] + [seg[1] for seg in base[:-1]] + [total_ms]
    for k in range(1, len(cuts) - 1):
        ideal = cuts[k]
        local_span = min(ideal - cuts[k - 1], cuts[k + 1] - ideal)
        window = min(1800, max(450, int(local_span * 0.45)))
        lo = max(cuts[k - 1] + 150, ideal - window)
        hi = min(cuts[k + 1] - 150, ideal + window)
        if lo >= hi:
            continue
        best_ms = ideal
        best_score = -1e9
        for mid_ms, span_ms in valleys:
            if lo <= mid_ms <= hi:
                score = (min(span_ms, 600) / 120.0) - (abs(mid_ms - ideal) / max(1.0, float(window))) * 1.4
                if score > best_score:
                    best_score = score
                    best_ms = mid_ms
        cuts[k] = best_ms
    return total_ms, [[cuts[i], cuts[i + 1]] for i in range(len(sentences))]


def _norm_match_chars(s: str) -> str:
    clean = _strip_tts_control_tags(s)
    return "".join(ch.lower() for ch in clean if ch.isalnum() or 0x3040 <= ord(ch) <= 0x9FFF)


def _map_edge_boundaries_to_sentences(
    sentences: list[str],
    boundaries: list[tuple[int, int, str]],
    total_ms: int,
) -> list[list[int]]:
    """将 Edge TTS 返回的 SentenceBoundary/WordBoundary 精确映射到输入句列表。"""
    if not sentences:
        return []
    dur = max(1, int(total_ms))
    if len(sentences) == 1:
        return [[0, dur]]
    if not boundaries:
        return _weighted_timings(sentences, dur)

    sent_norms = [_norm_match_chars(s) for s in sentences]
    joined = "".join(sent_norms)
    total_chars = len(joined)
    if total_chars <= 0:
        return _weighted_timings(sentences, dur)

    anchors: list[tuple[int, int]] = [(0, 0)]
    cursor = 0
    for start_ms, end_ms, frag in sorted(boundaries, key=lambda x: x[0]):
        fnorm = _norm_match_chars(frag)
        if not fnorm:
            continue
        pos = joined.find(fnorm, cursor)
        if pos == -1 and len(fnorm) >= 4:
            pos = joined.find(fnorm[: min(8, len(fnorm))], cursor)
        if pos != -1:
            end_pos = min(total_chars, pos + len(fnorm))
            anchors.append((pos, max(0, min(dur, start_ms))))
            anchors.append((end_pos, max(0, min(dur, end_ms))))
            cursor = end_pos
    anchors.append((total_chars, dur))

    # 强制锚点对字符坐标与时间坐标双单调
    mono: list[tuple[int, int]] = []
    for cpos, tms in sorted(anchors, key=lambda x: (x[0], x[1])):
        if not mono:
            mono.append((cpos, tms))
        elif cpos == mono[-1][0]:
            mono[-1] = (cpos, max(mono[-1][1], tms))
        else:
            mono.append((cpos, max(mono[-1][1], tms)))

    def eval_ms(cpos: int) -> int:
        if cpos <= mono[0][0]:
            return mono[0][1]
        for i in range(1, len(mono)):
            c0, t0 = mono[i - 1]
            c1, t1 = mono[i]
            if cpos <= c1:
                if c1 == c0:
                    return t1
                ratio = (cpos - c0) / (c1 - c0)
                return int(round(t0 + (t1 - t0) * ratio))
        return mono[-1][1]

    out: list[list[int]] = []
    acc = 0
    prev_t = 0
    for i, sn in enumerate(sent_norms):
        acc += len(sn)
        end_t = dur if i == len(sent_norms) - 1 else max(prev_t, min(dur, eval_ms(acc)))
        out.append([prev_t, end_t])
        prev_t = end_t
    return out


def _cache_key(
    text: str,
    *,
    model: str,
    reference_id: str,
    fmt: str,
    lang: str = "",
    sentences: list[str] | None = None,
    style_caption: str = "",
    acting_level: int | None = None,
    role: str = "",
) -> str:
    h = hashlib.sha256()
    s_part = "\x1f".join(sentences or ())
    st_part = f"\nstyle:{style_caption}" if style_caption else ""
    act_part = f"\nact:{int(acting_level)}" if acting_level is not None else ""
    role_part = f"\nrole:{role}" if role else ""
    key_ver = "v8" if model == IRODORI_TTS_MODEL else "v7"
    h.update(f"{key_ver}\n{model}\n{reference_id}\n{fmt}\n{lang}\n{s_part}{st_part}{act_part}{role_part}\n{text}".encode("utf-8"))
    return h.hexdigest()[:32]


def _prune_cache_if_needed(cache_dir: Path, *, max_bytes: int = TTS_CACHE_MAX_BYTES, force: bool = False) -> None:
    global _LAST_CACHE_PRUNE_AT
    now = time.monotonic()
    if not force and (now - _LAST_CACHE_PRUNE_AT) < 60.0:
        return
    _LAST_CACHE_PRUNE_AT = now
    try:
        files = [p for p in cache_dir.iterdir() if p.is_file() and not p.name.endswith(".tmp")]
        total = sum(p.stat().st_size for p in files)
        if total <= max_bytes:
            return
        files.sort(key=lambda p: p.stat().st_mtime)
        target = int(max_bytes * 0.8)
        for p in files:
            if total <= target:
                break
            try:
                sz = p.stat().st_size
                p.unlink(missing_ok=True)
                total -= sz
            except OSError:
                continue
    except OSError:
        return


def _resolve_speech_endpoint(base_url: str) -> str:
    base = str(base_url or "").strip().rstrip("/")
    if not base:
        return ""
    if base.endswith("/audio/speech"):
        return base
    if base.endswith("/v1"):
        return f"{base}/audio/speech"
    return f"{base}/v1/audio/speech"


async def _load_gateway_creds(conn: asyncpg.Connection, sealer: Sealer | None) -> tuple[str, str]:
    env_url = os.environ.get("HAKONIWA_TTS_BASE_URL", "").strip()
    env_key = os.environ.get("HAKONIWA_TTS_API_KEY", "").strip()
    if env_url and env_key:
        return _resolve_speech_endpoint(env_url), env_key
    if sealer is None:
        return "", ""
    cfg = await load_config(conn, sealer)
    url = _resolve_speech_endpoint(env_url or cfg.base_url)
    key = env_key or cfg.api_key
    return url, key


async def _synthesize_edge_audio(
    text: str,
    voice: str,
) -> tuple[bytes, list[tuple[int, int, str]]]:
    """通过微软 Edge Neural TTS 生成 MP3 并返回精确的句/词时间戳边界（毫秒）。"""
    try:
        import edge_tts  # type: ignore
    except ImportError as exc:
        raise BookTTSUnavailable("服务端尚未安装微软神经朗读组件（edge-tts）") from exc

    async def _run(boundary_mode: str) -> tuple[bytes, list[tuple[int, int, str]]]:
        comm = edge_tts.Communicate(text, voice, boundary=boundary_mode)
        buf = bytearray()
        bounds: list[tuple[int, int, str]] = []
        async for chunk in comm.stream():
            ctype = chunk.get("type")
            if ctype == "audio":
                data = chunk.get("data")
                if data:
                    buf.extend(data)
            elif ctype in ("SentenceBoundary", "WordBoundary"):
                off = int(round(int(chunk.get("offset") or 0) / 10_000))
                dur = int(round(int(chunk.get("duration") or 0) / 10_000))
                txt = str(chunk.get("text") or "")
                bounds.append((off, off + max(1, dur), txt))
        return bytes(buf), bounds

    last_err = ""
    for attempt in range(2):
        try:
            audio, bounds = await _run("SentenceBoundary")
            if len(audio) > 128:
                return audio, bounds
            last_err = "微软神经朗读未返回音频数据"
        except Exception as exc:
            last_err = f"微软神经朗读请求失败：{exc}"
            log.warning("edge-tts error attempt=%s voice=%s: %s", attempt, voice, last_err[:160])
            if attempt == 0:
                continue
            raise BookTTSUnavailable(last_err) from exc
    raise BookTTSUnavailable(last_err or "微软神经朗读暂不可用")


def _read_cached_meta(meta_path: Path) -> tuple[int, list[list[int]]] | None:
    if not meta_path.is_file():
        return None
    try:
        obj = json.loads(meta_path.read_text(encoding="utf-8"))
        dur = int(obj.get("duration_ms") or 0)
        timings = obj.get("timings")
        if isinstance(timings, list):
            clean = [[int(p[0]), int(p[1])] for p in timings if isinstance(p, list) and len(p) == 2]
            return dur, clean
    except Exception:
        return None
    return None


def _write_cached_meta(meta_path: Path, *, duration_ms: int, timings: list[list[int]]) -> None:
    try:
        tmp = meta_path.with_suffix(f".{uuid.uuid4().hex[:6]}.tmp")
        tmp.write_text(
            json.dumps({"duration_ms": int(duration_ms), "timings": timings}, separators=(",", ":")),
            encoding="utf-8",
        )
        tmp.replace(meta_path)
    except OSError:
        return


def _infer_tts_language(text: str, hint: str = "") -> str:
    """结合文本字形与书目语种推断标准语言码（ja / zh / en），确保 Fish Audio 规范化与日语汉字读音走正确分支。"""
    clean = _strip_tts_control_tags(text)
    if has_japanese_kana(clean):
        return "ja"
    norm = str(hint or "").strip().lower()
    if norm.startswith("ja") or norm == "jp":
        return "ja"
    if norm.startswith("zh"):
        return "zh"
    if norm.startswith("en"):
        return "en"
    if any(0x4E00 <= ord(ch) <= 0x9FFF for ch in clean):
        return "zh"
    return "en"


def _disambiguate_ja_line(line: str, tokenizer: Any, split_mode: Any, *, allow_anti_zh: bool) -> str:
    if not line or not reading_nlp.has_kanji(line):
        return line
    kanji_cnt = sum(1 for ch in line if "\u4e00" <= ch <= "\u9fff")
    kana_cnt = len(_HAS_JA_KANA_RE.findall(line))
    # 纯汉字短台词（如「大丈夫」「本当？」「無理」）在多语种模型中易漂移为中文读音，强制展开平假名
    force_anti_zh = bool(allow_anti_zh and kanji_cnt >= 2 and kana_cnt == 0)

    try:
        morphemes = tokenizer.tokenize(line, split_mode)
    except Exception:
        return line

    out: list[str] = []
    prev_is_numeral = False
    for m in morphemes:
        surf = m.surface()
        pos = m.part_of_speech()
        pos0 = pos[0] if pos else ""
        pos1 = pos[1] if len(pos) > 1 else ""
        is_numeral = (pos1 == "数詞") or any(ch.isdigit() for ch in surf)

        replace_with = ""
        if (
            reading_nlp.has_kanji(surf)
            and len(surf) >= 2
            and not m.is_oov()
            and not is_numeral
            and not prev_is_numeral
            and pos0 not in ("代名詞", "補助記号", "記号", "助詞", "助動詞")
            and pos1 != "固有名詞"
        ):
            lemma = m.dictionary_form()
            rd = reading_nlp.kata_to_hira(m.reading_form())
            if rd and rd != "*" and rd != surf and _JA_PURE_KANA_RE.fullmatch(rd):
                if force_anti_zh:
                    replace_with = rd
                elif surf not in _JA_AMBIGUOUS_HETERONYMS and lemma not in _JA_AMBIGUOUS_HETERONYMS:
                    dinfo = reading_dict.lookup_ja(surf, lemma)
                    zipf = float(dinfo.get("zipf") or 0.0)
                    jlpt = str(dinfo.get("jlpt") or "").upper()
                    is_rare = not reading_nlp._is_ja_reading_common(dinfo, surf, zipf)
                    is_mid_compound = (
                        pos0 in ("名詞", "副詞", "形状詞")
                        and jlpt not in ("N5", "N4")
                        and zipf < 4.55
                    )
                    if is_rare or is_mid_compound:
                        replace_with = rd

        out.append(replace_with or surf)
        if pos0 in ("補助記号", "空白"):
            prev_is_numeral = False
        else:
            prev_is_numeral = is_numeral
    return "".join(out)


def apply_ja_kanji_readings(text: str, *, lang: str = "ja") -> str:
    """为日语 Fish Audio 合成文本自动注音生僻/文学/熟字训汉字词及纯汉字短台词，保护情绪控制标签与段落换行。"""
    if not text or not reading_nlp.has_kanji(text):
        return text
    is_ja_hint = str(lang or "").strip().lower().startswith("ja")
    has_kana = any(0x3040 <= ord(ch) <= 0x30FF for ch in text)
    if not is_ja_hint and not has_kana:
        return text

    tokenizer = reading_nlp._get_sudachi()
    split_mode = getattr(reading_nlp, "_SudachiSplitMode", None)
    if tokenizer is None or split_mode is None:
        return text

    def _transform_segment(seg: str) -> str:
        if "\n" not in seg:
            return _disambiguate_ja_line(seg, tokenizer, split_mode.C, allow_anti_zh=is_ja_hint)
        return "\n".join(
            _disambiguate_ja_line(ln, tokenizer, split_mode.C, allow_anti_zh=is_ja_hint)
            for ln in seg.split("\n")
        )

    parts: list[str] = []
    cursor = 0
    for m in _TTS_CONTROL_TAG_RE.finditer(text):
        if m.start() > cursor:
            parts.append(_transform_segment(text[cursor : m.start()]))
        parts.append(m.group(0))
        cursor = m.end()
    if cursor < len(text):
        parts.append(_transform_segment(text[cursor:]))
    return "".join(parts)


def apply_tts_pronunciations(text: str, rules: list[dict[str, Any]]) -> str:
    """将自定义发音词典单趟应用到朗读文本：本书优先、最长词优先、跳过 [whispering] 等控制标签、无连锁二次替换。"""
    if not text or not rules:
        return text
    mapping: dict[str, str] = {}
    ordered_keys: list[str] = []
    # 先本书规则、再全局规则；同层内按词长降序，确保复合词先于子词命中
    sorted_rules = sorted(
        rules,
        key=lambda r: (0 if str(r.get("scope") or "") == "book" else 1, -len(str(r.get("source") or ""))),
    )
    for r in sorted_rules:
        src = str(r.get("source") or "").strip()
        rd = str(r.get("reading") or "").strip()
        if not src or not rd or src in mapping:
            continue
        mapping[src] = rd
        ordered_keys.append(src)
    if not ordered_keys:
        return text
    ordered_keys.sort(key=len, reverse=True)
    pat = re.compile("|".join(re.escape(k) for k in ordered_keys))

    parts: list[str] = []
    cursor = 0
    for m in _TTS_CONTROL_TAG_RE.finditer(text):
        if m.start() > cursor:
            parts.append(pat.sub(lambda mm: mapping[mm.group(0)], text[cursor : m.start()]))
        parts.append(m.group(0))
        cursor = m.end()
    if cursor < len(text):
        parts.append(pat.sub(lambda mm: mapping[mm.group(0)], text[cursor:]))
    return "".join(parts)


async def load_tts_pronunciations(
    conn: asyncpg.Connection,
    *,
    book_id: int | None = None,
) -> list[dict[str, Any]]:
    row = await conn.fetchrow("SELECT value FROM settings WHERE key=$1", TTS_PRONUNCIATIONS_SETTINGS_KEY)
    if not row or not row["value"]:
        return []
    try:
        raw = json.loads(row["value"])
        if not isinstance(raw, list):
            return []
    except ValueError:
        return []
    out: list[dict[str, Any]] = []
    for item in raw:
        if not isinstance(item, dict):
            continue
        src = str(item.get("source") or "").strip()[:60]
        rd = str(item.get("reading") or "").strip()[:80]
        if not src or not rd:
            continue
        scope = "book" if str(item.get("scope") or "global") == "book" else "global"
        raw_bid = item.get("book_id")
        bid = int(raw_bid) if scope == "book" and raw_bid is not None and str(raw_bid).isdigit() else None
        if scope == "book" and bid is None:
            scope = "global"
        if book_id is not None and scope == "book" and bid != int(book_id):
            continue
        out.append({
            "id": str(item.get("id") or f"p_{hashlib.md5(f'{scope}:{bid}:{src}'.encode()).hexdigest()[:10]}"),
            "source": src,
            "reading": rd,
            "scope": scope,
            "book_id": bid,
            "lang": str(item.get("lang") or "auto").strip().lower()[:12] or "auto",
        })
    out.sort(key=lambda r: (0 if r["scope"] == "book" else 1, -len(r["source"]), r["source"]))
    return out


async def save_tts_pronunciation(
    conn: asyncpg.Connection,
    *,
    action: str = "add",
    rule_id: str = "",
    source: str = "",
    reading: str = "",
    scope: str = "book",
    book_id: int | None = None,
    lang: str = "auto",
    actor: str = "owner",
) -> dict[str, Any]:
    if not viewer.writes_allowed():
        raise BookTTSError("只读旁观模式不能修改发音词典")
    all_rules = await load_tts_pronunciations(conn, book_id=None)
    act = str(action or "add").strip().lower()
    norm_scope = "book" if (str(scope or "book").strip().lower() == "book" and book_id is not None) else "global"
    norm_bid = int(book_id) if norm_scope == "book" and book_id is not None else None

    if act == "delete":
        rid = str(rule_id or "").strip()
        clean_src = str(source or "").strip()
        if rid:
            all_rules = [r for r in all_rules if r["id"] != rid]
        elif clean_src:
            all_rules = [
                r for r in all_rules
                if not (r["source"] == clean_src and r["scope"] == norm_scope and r["book_id"] == norm_bid)
            ]
    else:
        clean_src = str(source or "").strip()[:60]
        clean_rd = str(reading or "").strip()[:80]
        if not clean_src or not clean_rd:
            raise BookTTSError("请填写原词与读音")
        if any(ch in clean_rd for ch in "[]<>"):
            raise BookTTSError("读音中不能包含方括号或尖括号")
        clean_lang = str(lang or "auto").strip().lower()[:12] or "auto"
        rid = str(rule_id or "").strip() or f"p_{uuid.uuid4().hex[:10]}"
        all_rules = [
            r for r in all_rules
            if r["id"] != rid and not (r["source"] == clean_src and r["scope"] == norm_scope and r["book_id"] == norm_bid)
        ]
        all_rules.insert(0, {
            "id": rid,
            "source": clean_src,
            "reading": clean_rd,
            "scope": norm_scope,
            "book_id": norm_bid,
            "lang": clean_lang,
        })
        all_rules = all_rules[:300]

    await conn.execute(
        """INSERT INTO settings(key, value, updated_by) VALUES ($1, $2, $3)
           ON CONFLICT (key) DO UPDATE SET value=EXCLUDED.value, updated_by=EXCLUDED.updated_by, updated_at=now()""",
        TTS_PRONUNCIATIONS_SETTINGS_KEY,
        json.dumps(all_rules, ensure_ascii=False),
        actor,
    )
    scoped = await load_tts_pronunciations(conn, book_id=book_id)
    return {"ok": True, "rules": scoped}


async def synthesize_book_tts_chunk(
    conn: asyncpg.Connection | None,
    sealer: Sealer | None,
    *,
    pool: asyncpg.Pool | None = None,
    text: str,
    sentences: list[Any] | None = None,
    book_id: int | None = None,
    lang: str = "",
    model: str = DEFAULT_TTS_MODEL,
    voice: str = "",
    style_caption: str = "",
    acting_level: int | None = None,
    role: str = "",
    continuation_text: str = "",
    response_format: str = "mp3",
    settings: Settings | None = None,
    transport: httpx.AsyncBaseTransport | None = None,
    edge_synthesizer: Callable[[str, str], Awaitable[tuple[bytes, list[tuple[int, int, str]]]]] | None = None,
    irodori_transport: httpx.AsyncBaseTransport | None = None,
) -> TTSResult:
    """整段合成听书音频并产出句级时间轴，支持本地 5070 Ti Irodori v5 日语优先 + Fish Audio 自动回落与磁盘缓存。"""
    clean_sents = _clean_sentences(sentences)
    clean_text = _clean_tts_text(text)
    if not clean_text and clean_sents:
        clean_text = "\n".join(clean_sents)
    if not clean_text:
        raise BookTTSError("朗读文本不能为空")
    if len(clean_text) > MAX_TTS_CHARS:
        clean_text = clean_text[:MAX_TTS_CHARS]

    resolved_lang = _infer_tts_language(clean_text, hint=lang)
    model_explicit = bool(str(model or "").strip())
    norm_model = _normalize_model(model)
    is_edge = norm_model == EDGE_TTS_MODEL
    raw_voice = str(voice or "").strip()[:120]

    # 短借 DB 连接一次性读出纠音、默认策略与网关凭据，绝不抱着 PG 连接等外部慢合成
    all_rules: list[dict[str, str]] = []
    default_ja_model = ""
    gw_endpoint = ""
    gw_api_key = ""
    irodori_gender = ""

    async def _load_db_context(c: asyncpg.Connection) -> None:
        nonlocal all_rules, default_ja_model, gw_endpoint, gw_api_key, irodori_gender
        all_rules = await load_tts_pronunciations(c, book_id=book_id)
        try:
            defs = await reading_tts_script.load_tts_defaults(c)
            default_ja_model = str((defs.get("ja") or {}).get("model") or "").strip().lower()
        except Exception:
            default_ja_model = ""
        if not is_edge and sealer is not None:
            try:
                gw_endpoint, gw_api_key = await _load_gateway_creds(c, sealer)
            except Exception:
                gw_endpoint, gw_api_key = "", ""
        if reading_tts_irodori.is_irodori_voice_id(raw_voice):
            try:
                cat_row = await c.fetchrow("SELECT value FROM settings WHERE key=$1", TTS_IRODORI_CATALOG_KEY)
                if cat_row and cat_row["value"]:
                    for item in json.loads(cat_row["value"]):
                        if isinstance(item, dict) and item.get("id") == raw_voice:
                            irodori_gender = str(item.get("gender") or "").strip().lower()
                            break
            except Exception:
                irodori_gender = ""

    if conn is not None:
        await _load_db_context(conn)
    elif pool is not None:
        async with pool.acquire() as temp_conn:
            await _load_db_context(temp_conn)
    elif not is_edge:
        env_url = os.environ.get("HAKONIWA_TTS_BASE_URL", "").strip()
        env_key = os.environ.get("HAKONIWA_TTS_API_KEY", "").strip()
        if env_url and env_key:
            gw_endpoint, gw_api_key = _resolve_speech_endpoint(env_url), env_key

    rules = [r for r in all_rules if r["lang"] == "auto" or r["lang"][:2] == resolved_lang]
    if rules:
        clean_text = apply_tts_pronunciations(clean_text, rules)
        if clean_sents:
            clean_sents = [apply_tts_pronunciations(s, rules) for s in clean_sents]

    # 日语听书路由：显式选 irodori-v5、选用 irodori:<id> 原声，或未显式指定模型且日语默认方案为 irodori-v5 时走 5070 Ti
    want_irodori = False
    if not is_edge and resolved_lang == "ja":
        if norm_model == IRODORI_TTS_MODEL or reading_tts_irodori.is_irodori_voice_id(raw_voice):
            want_irodori = True
        elif not model_explicit and reading_tts_irodori.irodori_base_url() and default_ja_model == IRODORI_TTS_MODEL:
            want_irodori = True

    fmt, media = _normalize_format("mp3" if is_edge else response_format)
    cdir = tts_cache_dir(settings)

    # 先尝试本地 5070 Ti Irodori v5（命中缓存直接返，未命中则在线合成；不可用或显存忙时无感回落 Fish Audio）
    clean_style = str(style_caption or "").strip()[:240]
    clean_cont_text = _clean_tts_text(continuation_text)[:500] if continuation_text else ""
    if clean_cont_text and rules:
        clean_cont_text = apply_tts_pronunciations(clean_cont_text, rules)
    norm_acting = max(0, min(3, int(acting_level))) if acting_level is not None else None
    norm_role = str(role or "").strip().lower()
    if norm_role not in ("narration", "dialogue"):
        # 未显式传 role 时，不含引号开头的日语长句按旁白朗读节奏兜底
        stripped_head = _strip_tts_control_tags(clean_text).lstrip()
        norm_role = "dialogue" if stripped_head[:1] in ("「", "『", "“") else "narration"
    if want_irodori:
        irodori_key = _cache_key(
            clean_text,
            model=IRODORI_TTS_MODEL,
            reference_id=raw_voice,
            fmt=fmt,
            lang=resolved_lang,
            sentences=clean_sents,
            style_caption=clean_style,
            acting_level=norm_acting,
            role=norm_role,
        )
        irodori_target = cdir / f"{irodori_key}.{fmt}"
        irodori_meta = cdir / f"{irodori_key}.timings.json"
        if irodori_target.is_file() and irodori_target.stat().st_size > 128:
            try:
                os.utime(irodori_target, None)
            except OSError:
                pass
            cached_meta = _read_cached_meta(irodori_meta)
            if cached_meta is not None:
                dur_ms, timings = cached_meta
            else:
                dur_ms, timings = _align_audio_timings(irodori_target.read_bytes(), clean_sents)
                _write_cached_meta(irodori_meta, duration_ms=dur_ms, timings=timings)
            _remember_irodori_audio(book_id, raw_voice, clean_text, irodori_target)
            return TTSResult(irodori_target, media, True, IRODORI_TTS_MODEL, dur_ms, timings)

        async def _load_fish_sample(fid: str) -> Path | None:
            try:
                res = await synthesize_voice_preview(model="fish-audio", voice=fid, settings=settings, transport=transport)
                return res.path
            except Exception:
                return None

        cont_audio_path: Path | None = None
        cont_orig_text = ""
        if clean_cont_text:
            ckey = _cont_key(clean_cont_text)
            full_ckey = (book_id, raw_voice, ckey)
            recent = _RECENT_IRODORI_AUDIO.get(full_ckey) if ckey else None
            if recent and recent[0].is_file():
                # 仅当上一段精确音频与对应完整原文均存在且长度在续写窗内时才启用 Continuation，确保音文 1:1 严丝合缝
                full_prev_txt = str(recent[1] or "").strip()
                if full_prev_txt and len(full_prev_txt) <= 480:
                    cont_audio_path = recent[0]
                    cont_orig_text = full_prev_txt
                    _RECENT_IRODORI_AUDIO.pop(full_ckey, None)
                    _RECENT_IRODORI_AUDIO[full_ckey] = recent

        irodori_res = await reading_tts_irodori.synthesize_via_irodori(
            clean_text,
            voice=raw_voice,
            fmt=fmt,
            style_caption=clean_style,
            acting_level=norm_acting,
            role=norm_role,
            continuation_audio=cont_audio_path,
            original_text=cont_orig_text,
            fish_sample_loader=_load_fish_sample,
            transport=irodori_transport,
        )
        if irodori_res is not None:
            raw_ir, ir_media = irodori_res
            ir_bytes, ir_ms, ir_env, _ = _master_tts_audio(raw_ir, fmt=fmt)
            if not _is_anomalous_tts_audio(clean_text, ir_ms):
                predecoded = (ir_ms, ir_env) if ir_ms > 0 else None
                dur_ms, timings = _align_audio_timings(ir_bytes, clean_sents, predecoded=predecoded)
                tmp = irodori_target.with_suffix(f".{fmt}.{uuid.uuid4().hex[:6]}.tmp")
                tmp.write_bytes(ir_bytes)
                tmp.replace(irodori_target)
                _write_cached_meta(irodori_meta, duration_ms=dur_ms, timings=timings)
                await asyncio.to_thread(_prune_cache_if_needed, cdir)
                _remember_irodori_audio(book_id, raw_voice, clean_text, irodori_target)
                return TTSResult(irodori_target, ir_media, False, IRODORI_TTS_MODEL, dur_ms, timings)
            log.warning("irodori-v5 anomalous duration (dur_ms=%s), falling back to fish", ir_ms)

    # 非日语或 Irodori 不可用时，按目标引擎清理控制标签（Edge 剥全部，Fish 保留 8 个原生标签，不动正文 [HP -500] 等）
    if is_edge:
        clean_text = _TTS_CONTROL_TAG_RE.sub("", clean_text).strip() or clean_text
        if clean_sents:
            clean_sents = [_TTS_CONTROL_TAG_RE.sub("", s).strip() or s for s in clean_sents]
    else:
        clean_text = _IRODORI_CONTROL_TAG_RE.sub("", clean_text).strip() or clean_text
        if clean_sents:
            clean_sents = [_IRODORI_CONTROL_TAG_RE.sub("", s).strip() or s for s in clean_sents]
    if norm_model == IRODORI_TTS_MODEL:
        norm_model = DEFAULT_TTS_MODEL

    if not is_edge and resolved_lang == "ja":
        clean_text = apply_ja_kanji_readings(clean_text, lang=resolved_lang)
        if clean_sents:
            clean_sents = [apply_ja_kanji_readings(s, lang=resolved_lang) for s in clean_sents]

    if is_edge:
        ref_id = _normalize_edge_voice(raw_voice, clean_text)
    else:
        if reading_tts_irodori.is_irodori_voice_id(raw_voice) and not irodori_gender:
            for iv in reading_tts_irodori._state.get("voices") or []:
                if isinstance(iv, dict) and iv.get("id") == raw_voice:
                    irodori_gender = str(iv.get("gender") or "").strip().lower()
                    break
        ref_id = reading_tts_presets.fallback_fish_voice(raw_voice, resolved_lang, gender=irodori_gender)
    provider = EDGE_TTS_MODEL if is_edge else "fish-audio"

    key = _cache_key(
        clean_text,
        model=norm_model,
        reference_id=ref_id,
        fmt=fmt,
        lang=resolved_lang,
        sentences=clean_sents,
    )
    target = cdir / f"{key}.{fmt}"
    meta_path = cdir / f"{key}.timings.json"
    if target.is_file() and target.stat().st_size > 128:
        try:
            os.utime(target, None)
        except OSError:
            pass
        cached_meta = _read_cached_meta(meta_path)
        if cached_meta is not None:
            dur_ms, timings = cached_meta
        else:
            dur_ms, timings = _align_audio_timings(target.read_bytes(), clean_sents)
            _write_cached_meta(meta_path, duration_ms=dur_ms, timings=timings)
        return TTSResult(target, media, True, provider, dur_ms, timings)

    out_media = media
    audio_bytes: bytes | None = None
    edge_bounds: list[tuple[int, int, str]] = []
    mastered_ms = 0
    mastered_env: list[tuple[int, float]] = []
    trim_head_ms = 0

    if is_edge:
        synth_fn = edge_synthesizer or _synthesize_edge_audio
        raw_audio, edge_bounds = await synth_fn(clean_text, ref_id)
        audio_bytes, mastered_ms, mastered_env, trim_head_ms = _master_tts_audio(raw_audio, fmt=fmt)
    else:
        endpoint, api_key = gw_endpoint, gw_api_key
        if (not endpoint or not api_key) and conn is not None:
            endpoint, api_key = await _load_gateway_creds(conn, sealer)
        if not endpoint or not api_key:
            raise BookTTSUnavailable("尚未配置 HG 网关地址或密钥，暂用本机朗读")

        headers = {
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
            "X-HG-App": "hakoniwa:books-tts",
        }
        client_kwargs: dict[str, Any] = {"timeout": httpx.Timeout(60.0, connect=10.0)}
        if transport is not None:
            client_kwargs["transport"] = transport

        async def _fetch_fish_audio(client: httpx.AsyncClient, temperature: float) -> tuple[bytes, str]:
            payload: dict[str, Any] = {
                "model": norm_model,
                "input": clean_text,
                "response_format": fmt,
                "language": resolved_lang,
                # 有声书长文稳定参数（HG 网关已透传至 Fish Audio /v1/tts）
                "temperature": temperature,
                "top_p": 0.7,
                "chunk_length": 300,
                "condition_on_previous_chunks": True,
                "normalize": True,
            }
            if ref_id:
                payload["reference_id"] = ref_id

            last_err = ""
            for attempt in range(2):
                try:
                    resp = await client.post(endpoint, headers=headers, json=payload)
                except httpx.HTTPError as exc:
                    last_err = f"Fish Audio 网关连接失败：{type(exc).__name__}: {exc}"
                    log.warning("fish-tts http error attempt=%s model=%s: %s", attempt, norm_model, last_err[:160])
                    if attempt == 0:
                        continue
                    raise BookTTSUnavailable(last_err) from exc

                if 200 <= resp.status_code < 300 and len(resp.content) > 128:
                    ctype = (resp.headers.get("content-type") or "").split(";")[0].strip().lower()
                    return resp.content, (ctype if ctype.startswith("audio/") else media)

                detail = ""
                try:
                    err_obj = resp.json()
                    detail = str((err_obj.get("error") or {}).get("message") or err_obj.get("message") or "")
                except ValueError:
                    detail = (resp.text or "")[:160]
                last_err = f"Fish Audio 返回 {resp.status_code}" + (f"：{detail}" if detail else "")
                if resp.status_code in (429, 500, 502, 503, 504) and attempt == 0:
                    log.warning("fish-tts retryable HTTP %s model=%s: %s", resp.status_code, norm_model, detail[:120])
                    continue
                log.warning("fish-tts failed HTTP %s model=%s voice=%s: %s", resp.status_code, norm_model, ref_id[:16], detail[:160])
                raise BookTTSUnavailable(last_err)

            log.warning("fish-tts empty audio model=%s voice=%s: %s", norm_model, ref_id[:16], last_err[:160])
            raise BookTTSUnavailable(last_err or "Fish Audio 未返回音频数据")

        async with httpx.AsyncClient(**client_kwargs) as client:
            raw_1, media_1 = await _fetch_fish_audio(client, temperature=0.45)
            cand_bytes, cand_ms, cand_env, _ = _master_tts_audio(raw_1, fmt=fmt)
            if _is_anomalous_tts_audio(clean_text, cand_ms):
                log.warning(
                    "fish-tts anomalous audio detected (dur_ms=%s units=%.1f voice=%s), retrying once with lower temp",
                    cand_ms, _effective_spoken_units(clean_text), ref_id[:16],
                )
                try:
                    raw_2, media_2 = await _fetch_fish_audio(client, temperature=0.32)
                    cand2_bytes, cand2_ms, cand2_env, _ = _master_tts_audio(raw_2, fmt=fmt)
                    ideal_ms = max(600.0, _effective_spoken_units(clean_text) * 185.0)
                    use_second = (
                        not _is_anomalous_tts_audio(clean_text, cand2_ms)
                        or abs(cand2_ms - ideal_ms) < abs(cand_ms - ideal_ms)
                    )
                    if use_second:
                        cand_bytes, cand_ms, cand_env, media_1 = cand2_bytes, cand2_ms, cand2_env, media_2
                except BookTTSUnavailable:
                    pass
            audio_bytes = cand_bytes
            out_media = media_1
            mastered_ms = cand_ms
            mastered_env = cand_env

    if is_edge:
        shifted_bounds = [
            (max(0, s - trim_head_ms), max(1, e - trim_head_ms), txt)
            for s, e, txt in edge_bounds
        ] if trim_head_ms > 0 else edge_bounds
        edge_end = max((b[1] for b in shifted_bounds), default=0)
        dur_ms = max(mastered_ms, edge_end, 400)
        timings = _map_edge_boundaries_to_sentences(clean_sents, shifted_bounds, dur_ms) if clean_sents else []
    else:
        predecoded = (mastered_ms, mastered_env) if mastered_ms > 0 else None
        dur_ms, timings = _align_audio_timings(audio_bytes, clean_sents, predecoded=predecoded)

    tmp = target.with_suffix(f".{fmt}.{uuid.uuid4().hex[:6]}.tmp")
    tmp.write_bytes(audio_bytes)
    tmp.replace(target)
    _write_cached_meta(meta_path, duration_ms=dur_ms, timings=timings)
    await asyncio.to_thread(_prune_cache_if_needed, cdir)
    return TTSResult(target, out_media, False, provider, dur_ms, timings)


async def synthesize_book_tts(
    conn: asyncpg.Connection,
    sealer: Sealer | None,
    *,
    text: str,
    model: str = DEFAULT_TTS_MODEL,
    voice: str = "",
    response_format: str = "mp3",
    settings: Settings | None = None,
    transport: httpx.AsyncBaseTransport | None = None,
) -> tuple[Path, str, bool]:
    """兼容旧签名的听书合成入口。返回 (本地音频路径, Content-Type, cache_hit)。"""
    res = await synthesize_book_tts_chunk(
        conn,
        sealer,
        text=text,
        model=model,
        voice=voice,
        response_format=response_format,
        settings=settings,
        transport=transport,
    )
    return res.path, res.media_type, res.cache_hit


async def synthesize_voice_preview(
    *,
    model: str = EDGE_TTS_MODEL,
    voice: str = "",
    settings: Settings | None = None,
    edge_synthesizer: Callable[[str, str], Awaitable[tuple[bytes, list[tuple[int, int, str]]]]] | None = None,
    transport: httpx.AsyncBaseTransport | None = None,
    irodori_transport: httpx.AsyncBaseTransport | None = None,
) -> TTSResult:
    """生成或直拉缓存的短样音预览（Edge 微软极稳 + Fish 公共模型样音 + 本地 5070 Ti Irodori 干声）。"""
    raw_model = str(model or "").strip().lower()
    if raw_model in ("irodori", "irodori-v5", "irodori-tts") or reading_tts_irodori.is_irodori_voice_id(voice):
        if not reading_tts_irodori.is_irodori_voice_id(voice):
            raise BookTTSError("Irodori 干声预览需要 irodori:<id> 声线标识")
        vid = reading_tts_irodori.strip_irodori_prefix(voice)
        cdir = tts_cache_dir(settings)
        target = cdir / f"preview_irodori_{vid}.mp3"
        if target.exists() and target.stat().st_size > 256:
            return TTSResult(target, "audio/mpeg", True, IRODORI_TTS_MODEL, 0, [])
        raw = await reading_tts_irodori.fetch_remote_preview(voice, transport=irodori_transport)
        if not raw:
            raise BookTTSUnavailable("家里 5070 Ti 暂未在线或该干声预览不存在")
        tmp = target.with_suffix(f".mp3.{uuid.uuid4().hex[:6]}.tmp")
        tmp.write_bytes(raw)
        tmp.replace(target)
        _prune_cache_if_needed(cdir)
        return TTSResult(target, "audio/mpeg", False, IRODORI_TTS_MODEL, 0, [])
    if raw_model in ("fish", "fish-audio", "fishaudio") or raw_model in FISH_ALLOWED_MODELS:
        vid = _extract_voice_id(voice)
        if not re.fullmatch(r"[0-9a-f]{32}", vid):
            raise BookTTSError("Fish 音色样音预览需要 32 位声线 ID")
        cdir = tts_cache_dir(settings)
        target = cdir / f"preview_fish_{vid}.mp3"
        if target.exists() and target.stat().st_size > 256:
            return TTSResult(target, "audio/mpeg", True, "fish-audio", 0, [])
        client_kwargs: dict[str, Any] = {"timeout": httpx.Timeout(18.0, connect=8.0), "follow_redirects": True}
        if transport is not None:
            client_kwargs["transport"] = transport
        try:
            async with httpx.AsyncClient(**client_kwargs) as client:
                meta = await client.get(
                    f"{FISH_CATALOG_URL}/{vid}",
                    headers={"Accept": "application/json", "User-Agent": "Hakoniwa-Books/1.0"},
                )
                if meta.status_code != 200:
                    raise BookTTSUnavailable(f"获取 Fish 音色样音元数据失败（HTTP {meta.status_code}）")
                data = meta.json()
                samples = data.get("samples") or []
                sample_url = ""
                if isinstance(samples, list):
                    for sp in samples:
                        if isinstance(sp, dict) and str(sp.get("audio") or "").startswith(("https://", "http://")):
                            sample_url = str(sp["audio"]).strip()
                            break
                if not sample_url:
                    raise BookTTSUnavailable("该 Fish 音色没有公开样音")
                audio_resp = await client.get(sample_url, headers={"User-Agent": "Hakoniwa-Books/1.0"})
        except BookTTSUnavailable:
            raise
        except (httpx.HTTPError, ValueError) as exc:
            raise BookTTSUnavailable(f"拉取 Fish 音色样音失败：{exc}") from exc
        if audio_resp.status_code != 200 or len(audio_resp.content) <= 256:
            raise BookTTSUnavailable(f"Fish 样音拉取返回 {audio_resp.status_code}")
        ctype = (audio_resp.headers.get("content-type") or "audio/mpeg").split(";")[0].strip().lower()
        if not ctype.startswith("audio/"):
            ctype = "audio/mpeg"
        tmp = target.with_suffix(f".mp3.{uuid.uuid4().hex[:6]}.tmp")
        tmp.write_bytes(audio_resp.content)
        tmp.replace(target)
        _prune_cache_if_needed(cdir)
        return TTSResult(target, ctype, False, "fish-audio", 0, [])

    norm_model = _normalize_model(model)
    if norm_model != EDGE_TTS_MODEL:
        raise BookTTSError("仅支持微软极稳或 Fish 音色的服务端样音预览")
    resolved_voice = _normalize_edge_voice(voice, "日本語")
    prefix = resolved_voice[:2].lower()
    sample_text = _EDGE_PREVIEW_TEXT.get(prefix, _EDGE_PREVIEW_TEXT["en"])
    return await synthesize_book_tts_chunk(
        None,
        None,
        text=sample_text,
        model=EDGE_TTS_MODEL,
        voice=resolved_voice,
        response_format="mp3",
        settings=settings,
        edge_synthesizer=edge_synthesizer,
    )


async def list_tts_voices(
    conn: asyncpg.Connection,
    *,
    irodori_transport: httpx.AsyncBaseTransport | None = None,
) -> dict[str, Any]:
    """返回内置精选、家里 5070 Ti 番剧干声与用户收藏的声线列表及可用模型。"""
    row = await conn.fetchrow("SELECT value FROM settings WHERE key=$1", TTS_VOICES_SETTINGS_KEY)
    preset_ids = {p["id"] for p in DEFAULT_VOICE_PRESETS if p["id"]}
    irodori_voices = await reading_tts_irodori.list_remote_voices(transport=irodori_transport)
    if irodori_voices:
        # 家里 5070 Ti 在线时，自动把自制原声干声档案持久化快照进箱庭 PG，防止离线看不到清单
        try:
            if viewer.writes_allowed():
                await conn.execute(
                    """INSERT INTO settings(key, value, updated_by) VALUES ($1, $2, 'system')
                       ON CONFLICT (key) DO UPDATE SET value=EXCLUDED.value, updated_at=now()""",
                    TTS_IRODORI_CATALOG_KEY,
                    json.dumps(irodori_voices, ensure_ascii=False),
                )
        except Exception:
            pass
    else:
        # 5070 Ti 暂时离线时回退读取已记录的自制声线档案，保留可见清单
        try:
            cat_row = await conn.fetchrow("SELECT value FROM settings WHERE key=$1", TTS_IRODORI_CATALOG_KEY)
            if cat_row and cat_row["value"]:
                raw_cat = json.loads(cat_row["value"])
                if isinstance(raw_cat, list):
                    irodori_voices = [
                        {
                            **dict(v),
                            "builtin": True,
                            "description": f"{v.get('description') or '自制原声干声'} · 5070 Ti 离线",
                        }
                        for v in raw_cat
                        if isinstance(v, dict) and v.get("id")
                    ]
        except Exception:
            pass
    irodori_ids = {v["id"] for v in irodori_voices}
    custom: list[dict[str, Any]] = []
    if row and row["value"]:
        try:
            raw = json.loads(row["value"])
            if isinstance(raw, list):
                for item in raw:
                    if not isinstance(item, dict):
                        continue
                    vid = _extract_voice_id(str(item.get("reference_id") or item.get("id") or ""))
                    name = str(item.get("name") or "").strip()[:60]
                    lang = str(item.get("lang") or "auto").strip()[:12]
                    desc = str(item.get("description") or "").strip()[:140]
                    sample = str(item.get("sample_audio") or "").strip()[:400]
                    if re.fullmatch(r"[0-9a-f]{32}", vid) and (not sample or "X-Amz-Expires=" in sample):
                        sample = f"/api/books/tts/preview?model=fish-audio&voice={vid}"
                    elif reading_tts_irodori.is_irodori_voice_id(vid) and not sample:
                        sample = f"/api/books/tts/preview?model=irodori-v5&voice={vid}"
                    if vid and name and vid not in preset_ids and vid not in irodori_ids and not reading_tts_irodori.is_irodori_voice_id(vid):
                        custom.append({
                            "id": vid,
                            "reference_id": vid,
                            "name": name,
                            "lang": lang,
                            "description": desc,
                            "sample_audio": sample,
                            "category": str(item.get("category") or "custom").strip()[:20],
                            "gender": str(item.get("gender") or "neutral").strip()[:12],
                            "archetype": str(item.get("archetype") or "").strip()[:24],
                            "provider": IRODORI_TTS_MODEL if reading_tts_irodori.is_irodori_voice_id(vid) else "fish-audio",
                            "builtin": False,
                        })
        except ValueError:
            custom = []
    # 本地 5070 Ti 番剧干声与用户自定义收藏排在默认声线之后、内置精选之前，方便优先点选
    presets = [{**dict(x), "provider": "fish-audio"} for x in DEFAULT_VOICE_PRESETS]
    edge_presets = [dict(x) for x in EDGE_VOICE_PRESETS]
    defaults = await reading_tts_script.load_tts_defaults(conn)
    return {
        "ok": True,
        "models": list(ALLOWED_TTS_MODELS),
        "default_model": DEFAULT_TTS_MODEL,
        "voices": [presets[0]] + irodori_voices + custom + presets[1:],
        "edge_voices": edge_presets,
        "defaults": defaults,
    }


async def save_tts_voice(
    conn: asyncpg.Connection,
    *,
    action: str,
    voice_id: str,
    name: str = "",
    lang: str = "auto",
    description: str = "",
    sample_audio: str = "",
    actor: str = "owner",
) -> dict[str, Any]:
    """收藏或删除一个 Fish Audio Reference ID（兼容粘贴完整 fish.audio 链接）。"""
    if not viewer.writes_allowed():
        raise BookTTSError("只读旁观模式不能修改声线列表")
    vid = _extract_voice_id(voice_id)
    if not vid:
        raise BookTTSError("请填写 Fish Audio 声线 ID 或模型页链接")
    act = str(action or "add").strip().lower()
    if reading_tts_irodori.is_irodori_voice_id(vid) and act != "delete":
        raise BookTTSError("本地 5070 Ti 原声干声已自动收录，无需手动添加收藏")

    # 仅读写 settings['books.tts_voices'] 本身，绝不把系统内置/5070 Ti 原声目录混入个人收藏池
    preset_ids = {p["id"] for p in DEFAULT_VOICE_PRESETS if p["id"]}
    row = await conn.fetchrow("SELECT value FROM settings WHERE key=$1", TTS_VOICES_SETTINGS_KEY)
    custom: list[dict[str, Any]] = []
    if row and row["value"]:
        try:
            raw = json.loads(row["value"])
            if isinstance(raw, list):
                for item in raw:
                    if not isinstance(item, dict):
                        continue
                    cid = _extract_voice_id(str(item.get("reference_id") or item.get("id") or ""))
                    if not cid or cid in preset_ids or reading_tts_irodori.is_irodori_voice_id(cid):
                        continue
                    custom.append({
                        "id": cid,
                        "reference_id": cid,
                        "name": str(item.get("name") or f"声线 {cid[:8]}").strip()[:60],
                        "lang": str(item.get("lang") or "auto").strip().lower()[:12] or "auto",
                        "description": str(item.get("description") or "").strip()[:140],
                        "sample_audio": str(item.get("sample_audio") or "").strip()[:400],
                    })
        except ValueError:
            custom = []

    if act == "delete":
        custom = [v for v in custom if v["id"] != vid]
    else:
        clean_name = str(name or "").strip()[:60] or f"声线 {vid[:8]}"
        clean_lang = str(lang or "auto").strip().lower()[:12] or "auto"
        clean_desc = str(description or "").strip()[:140]
        clean_sample = str(sample_audio or "").strip()[:400]
        custom = [v for v in custom if v["id"] != vid]
        custom.insert(0, {
            "id": vid,
            "reference_id": vid,
            "name": clean_name,
            "lang": clean_lang,
            "description": clean_desc,
            "sample_audio": clean_sample,
        })
        custom = custom[:80]
    payload = json.dumps(custom, ensure_ascii=False)
    await conn.execute(
        """INSERT INTO settings(key, value, updated_by) VALUES ($1, $2, $3)
           ON CONFLICT (key) DO UPDATE SET value=EXCLUDED.value, updated_by=EXCLUDED.updated_by, updated_at=now()""",
        TTS_VOICES_SETTINGS_KEY, payload, actor,
    )
    return await list_tts_voices(conn)


async def search_tts_catalog(
    *,
    query: str = "",
    lang: str = "ja",
    tag: str = "anime",
    limit: int = 20,
    transport: httpx.AsyncBaseTransport | None = None,
) -> dict[str, Any]:
    """在线浏览或搜索 Fish Audio 官方公共音色库（公开免鉴权，不耗任何 TTS 配额）。"""
    clean_q = str(query or "").strip()[:80]
    clean_lang = str(lang or "").strip().lower()
    if clean_lang not in ("ja", "zh", "en", ""):
        clean_lang = ""
    clean_tag = str(tag or "").strip().lower()
    if clean_tag not in ("anime", "narration", "character-voice", ""):
        clean_tag = "anime"
    page_size = max(1, min(int(limit or 20), 30))
    params: dict[str, Any] = {"page_size": page_size, "sort_by": "task_count"}
    if clean_lang:
        params["language"] = clean_lang
    if clean_q:
        params["title"] = clean_q
    elif clean_tag:
        params["tag"] = clean_tag

    url = f"{FISH_CATALOG_URL}?{urlencode(params)}"
    client_kwargs: dict[str, Any] = {"timeout": httpx.Timeout(12.0, connect=6.0)}
    if transport is not None:
        client_kwargs["transport"] = transport

    try:
        async with httpx.AsyncClient(**client_kwargs) as client:
            resp = await client.get(url, headers={"Accept": "application/json", "User-Agent": "Hakoniwa-Books/1.0"})
    except httpx.HTTPError as exc:
        raise BookTTSUnavailable(f"连接 Fish Audio 音色库失败：{exc}") from exc

    if resp.status_code != 200:
        raise BookTTSUnavailable(f"Fish Audio 音色库返回 {resp.status_code}")
    try:
        data = resp.json()
    except ValueError as exc:
        raise BookTTSUnavailable("Fish Audio 音色库返回格式异常") from exc

    voices: list[dict[str, Any]] = []
    for item in data.get("items") or []:
        if not isinstance(item, dict):
            continue
        vid = str(item.get("_id") or "").strip()
        title = str(item.get("title") or "").strip()[:60]
        if not vid or not title:
            continue
        samples = item.get("samples") or []
        sample_audio = ""
        if isinstance(samples, list) and samples and isinstance(samples[0], dict):
            raw_audio = str(samples[0].get("audio") or "").strip()
            if raw_audio.startswith(("https://", "http://")):
                sample_audio = raw_audio[:500]
        langs = item.get("languages") or []
        vlang = clean_lang or (str(langs[0]).lower() if isinstance(langs, list) and langs else "auto")
        desc = " ".join(str(item.get("description") or "").split())[:140]
        voices.append({
            "id": vid,
            "reference_id": vid,
            "name": title,
            "lang": vlang,
            "tags": [t.lower() for t in (item.get("tags") or []) if isinstance(t, str)][:30],
            "description": desc,
            "sample_audio": sample_audio,
            "builtin": False,
        })
    return {"ok": True, "voices": voices}
