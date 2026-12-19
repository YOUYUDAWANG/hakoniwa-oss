"""属性测试族 3：音乐媒体容器、缓存+完整性联合状态机、fMP4 流代理、歌词与曲目匹配不变量。

覆盖历史 Bug 家族：
- 音频缓存覆写与完整性校验回执串台（music_remux.py + music_integrity_cache.py）
- fMP4 流代理 Range / skip_until 与补丁缓存竞态（music_online.py）
- Ogg 分片无关性与载荷内伪 OggS 抗干扰（music_remux.py + music_duration.py）
- 歌词时间轴排序/夹紧、NaN/Inf 免疫与偏移校准（music.py + music_media.py + music_lyrics_offset.py）
- 标题清洗正则分裂、歌手/专辑合并与参考图白名单（music_title_clean.py + music_artist.py + music_art_refs.py）
"""

from __future__ import annotations

import asyncio
import hashlib
import math
import tempfile
from pathlib import Path

import pytest
from hypothesis import given, settings as h_settings, strategies as st
from hypothesis.stateful import RuleBasedStateMachine, invariant, rule

from hakoniwa import (
    music,
    music_art_refs,
    music_artist,
    music_duration,
    music_integrity,
    music_integrity_cache,
    music_lyrics_offset,
    music_media,
    music_online,
    music_remux,
    music_title_clean,
)


# ---------- 1. Stateful Machine: VariantCache + music_integrity_cache 联合生命周期 ----------

class VariantCacheIntegrityMachine(RuleBasedStateMachine):
    """模型化验证：对同一路径反复覆写健康新档/坏档、执行 admit/reject/_inspect 时，
    绝不允许拿旧文件的 .verified.json 哈希把新写入的健康文件误杀成 invalid！"""

    def __init__(self) -> None:
        super().__init__()
        self._tmp = tempfile.TemporaryDirectory(prefix="hk-pbt-vcache-")
        self.root = Path(self._tmp.name)
        self.cache = music_remux.VariantCache(str(self.root), max_mb=4, variant="flac")
        self.key = "song-1"
        self.size = 12345
        self.expected_health: str | None = None  # "healthy" | "corrupt" | None
        self.last_payload: bytes = b""

    def teardown(self) -> None:
        self._tmp.cleanup()

    def _target(self) -> Path:
        return self.cache.path(self.key, self.size)

    def _run_validate_stub(self, path: Path, *, hash_only: bool = False):
        data = path.read_bytes()
        sig = music_integrity_cache._signature(path)
        sha = hashlib.sha256(data).hexdigest()
        if not hash_only and not data.startswith(b"GOOD:"):
            raise music_remux.RemuxError("corrupt payload")
        return {"signature": sig, "sha256": sha, "duration": 120.0}

    @rule(payload=st.binary(min_size=4, max_size=64))
    def put_healthy_file(self, payload: bytes) -> None:
        data = b"GOOD:" + payload
        self.cache.put(self.key, self.size, data)
        self.expected_health = "healthy"
        self.last_payload = data

    @rule(payload=st.binary(min_size=4, max_size=64))
    def put_corrupt_file(self, payload: bytes) -> None:
        data = b"BAD!:" + payload
        self.cache.put(self.key, self.size, data)
        self.expected_health = "corrupt"
        self.last_payload = data

    @rule()
    def admit_current_if_healthy(self) -> None:
        target = self._target()
        if not target.exists() or self.expected_health != "healthy":
            return
        orig = music_integrity.validate

        async def _fake_validate(path: Path, *, hash_only: bool = False):
            return self._run_validate_stub(path, hash_only=hash_only)

        music_integrity.validate = _fake_validate
        try:
            validated = self._run_validate_stub(target, hash_only=False)
            asyncio.run(music_integrity_cache.admit(target, validated))
        finally:
            music_integrity.validate = orig

    @rule()
    def background_inspect(self) -> None:
        target = self._target()
        if not target.exists():
            return
        orig = music_integrity.validate

        async def _fake_validate(path: Path, *, hash_only: bool = False):
            return self._run_validate_stub(path, hash_only=hash_only)

        music_integrity.validate = _fake_validate
        try:
            asyncio.run(music_integrity_cache._inspect(target))
        finally:
            music_integrity.validate = orig

    @invariant()
    def healthy_file_is_never_marked_invalid(self) -> None:
        target = self._target()
        if self.expected_health == "healthy" and target.exists():
            st_now = music_integrity_cache.state(target)
            assert st_now != "invalid", (
                f"健康音频文件被误标为 invalid！（旧文件 .verified.json 残留哈希毒杀了新覆写文件）"
            )
        if self.expected_health == "corrupt" and target.exists():
            st_now = music_integrity_cache.state(target)
            assert st_now != "ready", "坏档绝不能被标为 ready！"


TestVariantCacheIntegrity = VariantCacheIntegrityMachine.TestCase
TestVariantCacheIntegrity.settings = h_settings(max_examples=40, stateful_step_count=12, deadline=None)


# ---------- 2. fMP4 流代理并发补丁缓存与 skip_until 字节精确守恒 ----------

@given(
    total_len=st.integers(min_value=64, max_value=256),
    skip_until=st.integers(min_value=1, max_value=60),
    patch_offset=st.integers(min_value=4, max_value=40),
    patch_len=st.integers(min_value=4, max_value=16),
    chunk_sizes=st.lists(st.integers(min_value=1, max_value=32), min_size=1, max_size=20),
    cache_populated_concurrently=st.booleans(),
)
def test_fmp4_stream_body_preserves_exact_byte_slice_with_skip_until(
    total_len, skip_until, patch_offset, patch_len, chunk_sizes, cache_populated_concurrently
):
    """不变量：无论并发请求是否在进入流式读取前填充了 _FMP4_PATCHES，
    _fmp4_stream_body(resp_start=0, skip_until=k) 吐出的字节必严格等于 patched_raw[k:]，长度严格等于 total_len - k！"""
    skip_until = min(skip_until, total_len - 1)
    raw = bytes((i * 37 + 13) % 256 for i in range(total_len))
    patches = ((patch_offset, min(patch_len, total_len - patch_offset)),)
    expected = music_remux.apply_zero_ranges(raw, 0, patches)[skip_until:]

    # 切分 raw 为随机块
    chunks: list[bytes] = []
    pos = 0
    for sz in chunk_sizes:
        if pos >= total_len:
            break
        chunks.append(raw[pos : pos + sz])
        pos += sz
    if pos < total_len:
        chunks.append(raw[pos:])

    class _FakeResp:
        async def aiter_bytes(self):
            for c in chunks:
                yield c

    cleaned = False

    async def _cleanup():
        nonlocal cleaned
        cleaned = True

    ticket = "pbt-fmp4-race-ticket"
    music_online._FMP4_PATCHES.pop(ticket, None)
    if cache_populated_concurrently:
        music_online._put_fmp4_patch(ticket, patches)
    else:
        # 非缓存路径需真实 fMP4 头才会触发 patch；这里只测已有缓存竞态分支与通用长度守恒
        music_online._put_fmp4_patch(ticket, ())
        expected = raw[skip_until:]

    async def _collect() -> bytes:
        buf = bytearray()
        async for part in music_online._fmp4_stream_body(
            _FakeResp(), ticket, resp_start=0, skip_until=skip_until, cleanup=_cleanup
        ):
            buf.extend(part)
        return bytes(buf)

    try:
        out = asyncio.run(_collect())
    finally:
        music_online._FMP4_PATCHES.pop(ticket, None)

    assert cleaned is True
    assert len(out) == len(expected), (
        f"fMP4 流输出长度违约！期望 {len(expected)} (total={total_len}-skip={skip_until})，实际 {len(out)}"
    )
    assert out == expected


# ---------- 3. apply_zero_ranges 分片无关性 ----------

@given(
    raw=st.binary(min_size=1, max_size=200),
    ranges=st.lists(
        st.tuples(st.integers(min_value=0, max_value=220), st.integers(min_value=0, max_value=30)),
        max_size=6,
    ),
    split_points=st.lists(st.integers(min_value=0, max_value=200), max_size=10),
)
def test_apply_zero_ranges_chunking_invariance(raw, ranges, split_points):
    """不变量：对任意随机分片应用 apply_zero_ranges 后拼接，必须与整块应用逐字节等价。"""
    whole = music_remux.apply_zero_ranges(raw, 0, tuple(ranges))
    cuts = sorted(set([0, len(raw)] + [p for p in split_points if 0 < p < len(raw)]))
    rebuilt = b"".join(
        music_remux.apply_zero_ranges(raw[a:b], a, tuple(ranges))
        for a, b in zip(cuts, cuts[1:])
    )
    assert rebuilt == whole


# ---------- 4. 歌词解析、时间排序、NaN/Inf 免疫 ----------

@given(
    t1=st.integers(min_value=100, max_value=5000),
    t2=st.integers(min_value=100, max_value=5000),
    offset_ms=st.integers(min_value=5001, max_value=20000),
)
def test_lrc_clamped_lines_preserve_original_chronological_order(t1, t2, offset_ms):
    """不变量：多时间戳乱序歌词经正 offset 夹紧到 0ms 时，必须先按原始时间排好序再夹紧，不因逆序写法反转原序！"""
    if t1 == t2:
        t2 = t1 + 500
    lo, hi = sorted((t1, t2))
    # 刻意按高时间在前、低时间在后的 LRC 顺序写入
    def _fmt(ms: int) -> str:
        return f"[{ms // 60000:02d}:{(ms % 60000) // 1000:02d}.{ms % 1000:03d}]"

    lrc_lines = [f"[offset:{offset_ms}]", f"{_fmt(hi)}SECOND_LINE", f"{_fmt(lo)}FIRST_LINE"]
    parsed = music.parse_lrc_text(lrc_lines)
    texts = [ln["text"] for ln in parsed["lines"]]
    assert texts == ["FIRST_LINE", "SECOND_LINE"], (
        f"LRC 先夹紧再排序导致时间顺序反转: lo={lo}, hi={hi}, offset={offset_ms}, got={texts}"
    )


@given(
    bad_val=st.sampled_from([float("nan"), float("inf"), float("-inf")]),
)
def test_supplied_lyrics_and_auto_offset_reject_non_finite_numbers(bad_val):
    """不变量：歌词与自动偏移入参遇到 NaN/Inf 绝不可静默变成 1.0 置信度或抛出未预期 500 异常。"""
    # 1) parse_supplied_lyrics
    try:
        res = music_media.parse_supplied_lyrics([{"t": bad_val, "text": "hello"}])
        for ln in res.get("lines", []):
            if ln.get("t") is not None:
                assert math.isfinite(ln["t"]) and ln["t"] >= 0
    except ValueError:
        pass  # 显式 ValueError (400) 是合法拒绝

    # 2) save_auto_offset 对 NaN confidence 绝不可静默存成 1.0！
    captured_args = {}

    class _FakeConn:
        async def fetchval(self, _sql, *args):
            captured_args["args"] = args
            return 1

    class _FakeAcq:
        async def __aenter__(self):
            return _FakeConn()

        async def __aexit__(self, *a):
            return False

    class _FakePool:
        def acquire(self):
            return _FakeAcq()

    if math.isnan(bad_val):
        try:
            asyncio.run(
                music_lyrics_offset.save_auto_offset(
                    _FakePool(), "song-1", cid="cid1", offset_ms=0, confidence=bad_val
                )
            )
        except ValueError:
            pass
        else:
            stored_conf = captured_args["args"][4]
            assert math.isfinite(stored_conf) and stored_conf == 0.0, (
                f"confidence=NaN 竟被静默存为 {stored_conf!r}（满置信度 1.0 毒化）！"
            )


# ---------- 5. 曲名清洗、排序、合并与角色参考图白名单 ----------

@given(
    word=st.sampled_from(["Discover", "Recovery", "Uncover", "Discovery", "Undercover"]),
)
def test_format_cover_title_marks_cover_even_when_title_contains_cover_substring(word):
    """不变量：cover=True 时，歌名本身含 'cover' 子串（如 Discover/Recovery）仍必须带独立 (Cover) 标记。"""
    out = music_title_clean.format_cover_title(word, cover=True)
    assert "(Cover)" in out, f"歌名 {word!r} 在 cover=True 时丢失 (Cover) 标注，结果={out!r}"


@given(
    base=st.sampled_from(["邂逅", "夜駆ける", "水星記", "群青"]),
    tag=st.sampled_from(["MV", "LIVE", "Cover", "coverd"]),
)
def test_cjk_glued_tag_consistency_between_looks_dirty_and_work_form(base, tag):
    """不变量：CJK 粘连的 MV/LIVE/Cover 标记，在 work_form 与 looks_dirty 之间口径必须一致。"""
    title = f"{base}{tag}"
    form = music_title_clean.work_form(title)
    if form in ("mv", "live"):
        assert music_title_clean.looks_dirty(title), (
            f"口径分裂: work_form({title!r})={form!r}，但 looks_dirty({title!r}) 却为 False！"
        )


@given(
    s=st.text(min_size=0, max_size=20),
)
def test_music_artist_neg_date_never_crashes_on_arbitrary_unicode(s):
    """不变量：_neg_date 对任意 Unicode 字符串（含上标数字 '²'、全角数字等）永不崩溃。"""
    out = music_artist._neg_date(s)
    assert isinstance(out, str)


@given(
    punct_char=st.sampled_from(["—", "-", "?", "!", "…", "·", "/", "★", "「」"]),
)
def test_art_refs_dedupe_rejects_punctuation_only_character_bypass(punct_char):
    """不变量：当 required_names 非空时，纯标点/空归一化的 character 绝不可绕过白名单检查！"""
    refs = [
        {"url": "https://img.test/stranger.jpg", "character": punct_char, "role_note": "路人甲", "work": "other"},
    ]
    out = music_art_refs._dedupe_extra_refs(
        refs, official_urls=set(), official_names=[], limit=4, required_names=["伊地知虹夏"]
    )
    assert out == [], f"纯标点 character={punct_char!r} 绕过了 required_names 白名单放行了 {out!r}！"
