"""Whole-file MP4 admission outside the playback path, with a killable decoder."""
from __future__ import annotations

import asyncio
import hashlib
import json
import os
import resource
import signal
import sys
import tempfile
from pathlib import Path
from weakref import WeakValueDictionary

import av

from . import music_remux

MAX_SECONDS = 30.0
WAIT_SECONDS = 1.0
MAX_VALIDATORS = 1
_slots: WeakValueDictionary = WeakValueDictionary()


class IntegrityBusy(music_remux.RemuxError):
    """No admission was made; a healthy file may be retried later."""


def _decode(source) -> dict:
    before = os.fstat(source.fileno())
    if not 0 < before.st_size <= music_remux.MAX_VARIANT_BYTES:
        raise music_remux.RemuxError("音频大小超出整曲校验预算")
    _, milliseconds = music_remux.mp4_info(source)
    expected = milliseconds / 1000
    if not 0 < expected <= 86400:
        raise music_remux.RemuxError("音频时长超出整曲校验预算")
    source.seek(0)
    seconds = 0.0
    with av.open(source, format="mp4", options={"err_detect": "explode+crccheck+bitstream+buffer"}) as container:
        audio = container.streams.audio[0]
        audio.codec_context.thread_count = 1
        audio.codec_context.options = {"err_detect": "explode+crccheck+bitstream+buffer"}
        for packet in container.demux(audio):
            if packet.is_corrupt:
                raise music_remux.RemuxError("音频包已损坏")
            for frame in packet.decode():
                if not 0 < frame.sample_rate <= 384000 or len(frame.layout.channels) > 32:
                    raise music_remux.RemuxError("音频采样参数超出校验范围")
                seconds += frame.samples / frame.sample_rate
                if seconds > 86401:
                    raise music_remux.RemuxError("音频解码超出时长预算")
    if abs(seconds - expected) > max(.12, expected * .005):
        raise music_remux.RemuxError("音频未完整解码到声明的结尾")
    source.seek(0)
    digest = hashlib.sha256()
    total = 0
    for chunk in iter(lambda: source.read(1024 * 1024), b""):
        total += len(chunk)
        if total > music_remux.MAX_VARIANT_BYTES:
            raise music_remux.RemuxError("音频大小超出校验预算")
        digest.update(chunk)
    after = os.fstat(source.fileno())
    if music_remux.VariantCache._signature(before) != music_remux.VariantCache._signature(after):
        raise music_remux.RemuxError("校验期间音频文件发生变化")
    return {"sha256": digest.hexdigest(), "seconds": seconds,
            "signature": list(music_remux.VariantCache._signature(after))}


def _fingerprint(source) -> dict:
    before = music_remux.VariantCache._signature(os.fstat(source.fileno()))
    if not 0 < before[2] <= music_remux.MAX_VARIANT_BYTES:
        raise music_remux.RemuxError("音频大小超出校验预算")
    digest = hashlib.sha256()
    total = 0
    for chunk in iter(lambda: source.read(1024 * 1024), b""):
        total += len(chunk)
        if total > music_remux.MAX_VARIANT_BYTES:
            raise music_remux.RemuxError("音频大小超出校验预算")
        digest.update(chunk)
    after = music_remux.VariantCache._signature(os.fstat(source.fileno()))
    if before != after:
        raise music_remux.RemuxError("校验期间音频文件发生变化")
    return {"sha256": digest.hexdigest(), "signature": list(after)}


async def validate(raw: bytes | bytearray | Path, *, hash_only: bool = False) -> dict:
    """Validate one uploaded/generated file before it can replace a healthy cache."""
    loop = asyncio.get_running_loop()
    slot = _slots.setdefault(loop, asyncio.Semaphore(MAX_VALIDATORS))
    try:
        async with asyncio.timeout(WAIT_SECONDS):
            await slot.acquire()
    except TimeoutError as exc:
        raise IntegrityBusy("整曲校验暂时繁忙，请稍后重试") from exc
    source = process = None
    try:
        if isinstance(raw, Path):
            source = raw.open("rb")
        else:
            if len(raw) > music_remux.MAX_VARIANT_BYTES:
                raise music_remux.RemuxError("音频大小超出整曲校验预算")
            source = tempfile.TemporaryFile()
            await asyncio.to_thread(source.write, raw)
            source.flush()
            source.seek(0)
        process = await asyncio.create_subprocess_exec(
            sys.executable, "-m", "hakoniwa.music_integrity", "--hash-fd" if hash_only else "--fd", str(source.fileno()),
            pass_fds=(source.fileno(),), cwd=str(Path(__file__).resolve().parent.parent),
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL)
        try:
            output, _ = await asyncio.wait_for(process.communicate(), timeout=MAX_SECONDS)
        except TimeoutError as exc:
            raise IntegrityBusy("整曲校验超过时间预算，请稍后重试") from exc
        if process.returncode in (3, -signal.SIGXCPU, -signal.SIGKILL):
            raise IntegrityBusy("整曲校验达到资源上限，请稍后重试")
        if process.returncode != 0:
            raise music_remux.RemuxError("整曲解码校验失败，音频可能已损坏")
        result = json.loads(output)
        if not isinstance(result.get("sha256"), str) or len(result["sha256"]) != 64:
            raise music_remux.RemuxError("整曲校验结果不完整")
        return result
    finally:
        try:
            if process is not None and process.returncode is None:
                try:
                    process.kill()
                except ProcessLookupError:
                    pass
                await process.wait()
        finally:
            if source is not None:
                source.close()
            slot.release()


def main() -> int:
    if len(sys.argv) != 3 or sys.argv[1] not in ("--fd", "--hash-fd"):
        return 2
    # Limits apply only to this disposable decoder, never to the application.
    _, hard_cpu = resource.getrlimit(resource.RLIMIT_CPU)
    cpu_ceiling = min(26, hard_cpu) if hard_cpu >= 0 else 26
    resource.setrlimit(resource.RLIMIT_CPU, (min(25, cpu_ceiling), cpu_ceiling))
    # OCI/Linux enforces an address-space ceiling. Darwin rejects finite DATA
    # limits here; local checks retain CPU/wall/size limits without claiming an
    # OS memory ceiling that that platform cannot enforce through this API.
    if sys.platform.startswith("linux"):
        _, hard_limit = resource.getrlimit(resource.RLIMIT_AS)
        ceiling = min(1024**3, hard_limit) if hard_limit >= 0 else 1024**3
        resource.setrlimit(resource.RLIMIT_AS, (ceiling, ceiling))
    try:
        with os.fdopen(os.dup(int(sys.argv[2])), "rb") as source:
            result = _fingerprint(source) if sys.argv[1] == "--hash-fd" else _decode(source)
        print(json.dumps(result))
        return 0
    except MemoryError:
        return 3
    except (ValueError, OSError, av.error.FFmpegError, IndexError):
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
