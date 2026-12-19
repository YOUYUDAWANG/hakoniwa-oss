"""声纹：滤掉不是人说话的声音，认出本人，把别人的声音跨录音块归成一个个「声纹 N」等用户认（设计见年轮产物记录，试验见事实 ref）。

流程：从谷歌网盘取一块录音 → 解码 → 按 recording_sentences 的逐句时间切片，每句算一个声纹向量和人声占比
→ 这一块里把向量聚成几个声槽 → 每个声槽和声纹库比：像非人声样本或几乎没有人声的标 nonspeech，像本人的标 self，其余 other
→ 写进 voice_marks，复盘按它决定哪句是本人、哪句不进清洗和剖析。

- 按整段判断，不按单句：试验里从长句截 1 秒只有 49% 归对，攒够 SLOT_MIN_S 秒的声槽才用宽的阈值。
- 饭耳的本人标注不参与判断：试验里它标成本人的 304 分钟只有 65 分钟是本人。
- 只存向量不存音频；向量加密；模型在本机算，不调外部接口。
- 阈值是 2026-11-15 用 11-08～11-10 的 52 段录音定的（22 段本人认出 20 段，59 段别人误认 1 段，18 段非人声认出 17 段），
  数据少，改阈值要加 RULE_VERSION 并重跑 redecide。
- 第二期（2026-11-15）：别人的声槽像声纹库里哪个声音就挂到它上面（voice_marks.voiceprint_id）；谁都不像、攒够一分钟的，
  跨录音块并成新声音，建一条还没名字的声纹。用户在确认页听三段、点一下是谁，声纹改了类别，涉及的录音块重判。
  试听的片段是用到时从谷歌网盘现取、现切的，不落盘。
- 依赖（numpy、scipy、sherpa-onnx、av）是可选的：`uv pip install -e '.[voice]'`。没装时只有同步报错，别的不受影响。
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import io
import json
import logging
import os
import re
import secrets
import time
import wave
from collections import OrderedDict
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import asyncpg
import httpx

from . import daylog, domains, fanear, gdrive
from .config import Settings, get_settings
from .seal import Sealer

log = logging.getLogger("hakoniwa.voice")

RULE_VERSION = 5      # 2（2026-11-15 回填后）：加「比最像的别人明显更像本人」一条；夹在两句本人中间的短句跟着算本人
                      # 3（同日，第二期）：别人的声槽挂到最像的声纹上
                      # 4（同日）：没挂上的短句按单句、按饭耳在这一块里的标签补挂；「夹在两句本人中间算本人」只在独处的块里用；
                      #    像非人声样本的，还要比最像的人高出一截才算；两条本人声纹互相印证的算本人（这一版上线时版本号忘了改，库里记的是 3）
                      # 5（同日，用户认完 16 个声音后复核）：分不清是本人还是某个认过的人的声槽，不挂人名
MODEL = "campplus_zh_common_16k"
SR = 16000
MODELS = {   # 文件名: (下载地址, sha256)
    "campplus_zh_common.onnx": (
        "https://github.com/k2-fsa/sherpa-onnx/releases/download/speaker-recongition-models/3dspeaker_speech_campplus_sv_zh-cn_16k-common.onnx",
        "f682b514c05d947ee3fa91cd6ec6c5c7543479a128373fa29b1faedccd21fd11"),
    "silero_vad.onnx": (
        "https://github.com/k2-fsa/sherpa-onnx/releases/download/asr-models/silero_vad.onnx",
        "9e2449e1087496d8d4caba907f23e0bd3f78d91fa552479bb9c23ac09cbb1fd6"),
}
MIN_EMB_S, MAX_EMB_S = 0.8, 20.0     # 短于 0.8 秒的句子算不出可用的向量；长句只取前 20 秒
SLOT_DIST = 0.6                      # 聚类：余弦距离不超过 0.6（相似度 ≥ 0.4）的并成一个声槽
SLOT_MIN_S = 20.0                    # 声槽攒够这么多秒才按「整段」的阈值判断
NS_T, NS_T_SHORT = 0.60, 0.75        # 像非人声样本
# 还要比最像的那个人高出这么多。用户在确认页上标成「环境声或广播」的可以是带人声的东西（店里的嘈杂、广播、视频），
# 同一间屋里的人和它都有六成像：2026-11-15 用户把声纹 21 标成环境声后，同场陈功等人的 346 句被一起收成了「不是人声」。
NS_MARGIN = 0.10
VAD_NS = 0.10                        # 整个声槽里人声占比不到一成：不是人声
SELF_NEAR_T, SELF_SHORT_T = 0.50, 0.60          # 像近处收的本人声纹
SELF_FAR_T, SELF_FAR_MARGIN = 0.60, 0.10        # 像聚会里收的本人声纹，且要比最像的别人高出这么多（远处收的声音带着房间的特征）
# 差一点没到 0.50，但比最像的别人和非人声样本都高出一截：也算本人。回填时 11-11、11-12 夜里独自口述的几段是 0.48、0.49，
# 最像的别人只有 0.25。下限不能再低：试验里别人的声槽对本人声纹最高到过 0.44。
SELF_REL_T, SELF_REL_MARGIN = 0.45, 0.15
# 两条本人声纹互相印证：近处那条有 0.45，确认页上认的那条有 0.70 而且比最像的别人高，也算本人，不要求高出 0.10。
# 2026-11-15：用户认了深夜口述的声音（声纹 12）是自己，它和「华总」的声纹有五六成像；11-12 03:49 那段对声纹 12 是 0.76、
# 对华总 0.69、对近处的本人 0.48，差 0.07 不到线，整段会被挂成华总。华总自己的声槽对近处的本人只有 0.28～0.43，过不了这条。
SELF_BOTH_T = 0.70
NEIGHBOR_S = 15.0                    # 没有向量的短句：前后 15 秒内最近的两句都是本人，它也算本人
FILE_TOLERANCE_S = 3
# 第二期的阈值是 2026-11-15 在线上回填的 134 个「别人」的长声槽上定的，没有逐句的真值，只有 11-08～11-10 用户标过的四个人可对。
VOICE_T, VOICE_T_SHORT = 0.65, 0.75  # 声槽像声纹库里某个人、某个还没名字的声音。11-14 有个新声音对「华哥」的声纹是 0.59，所以不能再低
GROUP_DIST = 0.4                     # 跨录音块并成同一个声音：比块内（0.6）严。放到 0.5 时 11-14 的两个人并成了一个
NEW_VOICE_MIN_S = 60.0               # 攒够一分钟才建新声纹，路过的一两句不建
SUGGEST_T = 0.50                     # 新声音和认过的人有这么像：确认页上提一句「像××」，不自动认
CLIP_MIN_S, CLIP_MAX_S = 3.0, 12.0   # 试听片段：挑 3 秒以上的句子，最多放 12 秒
# 没挂上的短句（进不了长声槽的一两秒）补挂，2026-11-15 在线上 2055 句上量的：
# - 按单句和这一块里出现过的声音比（闭集）：0.45 且比第二像的高 0.15，已挂上的句子上准 99%，和下面的标签投票 23 句里 22 句一致
# - 饭耳在这一块里给的标签：同一个标签的句子九成以上挂在同一个声音上，剩下那几句也跟着挂（留一法准 98.7%）。只在这一块里用，不跨块当身份
# - 「夹在同一个人前后两句之间」对别人不用：和上面两种只有 75% 一致，那些短句多半是对方的「嗯」「对」
SENT_T, SENT_MARGIN = 0.45, 0.15
LABEL_MIN_N, LABEL_PURITY = 5, 0.9
LABEL_PREFIX = "声纹"                # 页面上的代号「声纹 12」。不叫「声音 12」：饭耳自己会标「声音 28」
# 挂到一个认过的人名下，要比最像的本人声纹高出 0.10（和认本人要比别人高出的一样多），除非像到 0.90（基本就是建这条声纹的那批声音）。
# 2026-11-15 复核：11-14 那场挂在「华维」名下的 13.8 分钟里有 13.4 分钟对本人声纹一样像甚至更像（0.84 对 0.85、0.79 对 0.81），
# 只是本人这边没高出 0.10 就落到了人名上。这种段落现在两边都不挂，等跨块并成一个新声音让用户自己听。
# 只管认过的人：挂到还没名字的声纹上不算给谁安名字，不设这道线，否则新并出来的声音自己都挂不回去。
NAME_MARGIN, NAME_SURE_T = 0.10, 0.90
REGROUP_BY = "voice.regroup"


class VoiceError(Exception):
    pass


# ---------- 纯函数 ----------

def pack(vec: Any) -> str:
    import numpy as np
    return base64.b64encode(np.asarray(vec, dtype=np.float32).tobytes()).decode()


def unpack(s: str) -> Any:
    import numpy as np
    return np.frombuffer(base64.b64decode(s), dtype=np.float32)


def _unit(v: Any) -> Any:
    import numpy as np
    n = float(np.linalg.norm(v))
    return v / n if n > 0 else v


_FILE_RE = re.compile(r"^(\d{1,2})点(\d{1,2})分(\d{1,2})秒")


def parse_file_start(day_str: str, name: str, tz: ZoneInfo) -> datetime | None:
    """从日期字符串和网盘文件名（15点09分32秒.aac）解析出带时区的开始时间。"""
    m = _FILE_RE.match(str(name or ""))
    if not m:
        return None
    h, mi, s = (int(x) for x in m.groups())
    if h > 23 or mi > 59 or s > 59:
        return None
    try:
        y, mo, d = (int(x) for x in day_str.split("-"))
        return datetime(y, mo, d, h, mi, s, tzinfo=tz)
    except ValueError:
        return None


def match_file(chunk_start: datetime, tz: ZoneInfo, files: list[dict[str, Any]]) -> dict[str, Any] | None:
    """这一块录音对应网盘里哪个文件：文件名是开始时刻（15点09分32秒.m4a），和录音块的开始时间差不超过 3 秒。"""
    loc = chunk_start.astimezone(tz)
    best, best_d = None, FILE_TOLERANCE_S + 1.0
    for f in files:
        m = _FILE_RE.match(str(f.get("name") or ""))
        if not m:
            continue
        h, mi, s = (int(x) for x in m.groups())
        if h > 23 or mi > 59 or s > 59:
            continue
        d = abs((loc.replace(hour=h, minute=mi, second=s, microsecond=0) - loc).total_seconds())
        if d < best_d:
            best, best_d = f, d
    return best


def cluster_slots(vecs: Any, dist: float = SLOT_DIST) -> Any:
    """一块录音里的向量聚成声槽，返回每个向量的槽号（从 1 起）。跨录音块并声音时也用它，dist 传得更严。"""
    import numpy as np
    n = len(vecs)
    if n == 0:
        return np.zeros(0, dtype=int)
    if n == 1:
        return np.ones(1, dtype=int)
    from scipy.cluster.hierarchy import fcluster, linkage
    return fcluster(linkage(np.asarray(vecs), method="average", metric="cosine"), t=dist, criterion="distance")


def decide(sentences: list[dict[str, Any]], prints: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """一块录音的每句判成 self / nonspeech / other。

    sentences：[{seq, dur, ratio, vec 或 None, at（这一句从块开头算的秒数，可没有）, label（饭耳标的说话人，可没有）}]；
    prints：[{id, kind, scene, vec}]。
    """
    import numpy as np
    def best(kinds: tuple[str, ...], c: Any, scene: str | None = None) -> tuple[float, int | None]:
        top, top_id = 0.0, None
        for p in prints:
            if p["kind"] not in kinds or (scene == "far" and p.get("scene") != "far") or (scene == "near" and p.get("scene") == "far"):
                continue
            s = float(c @ p["vec"])
            if s > top:
                top, top_id = s, p["id"]
        return top, top_id

    out: list[dict[str, Any]] = []
    with_vec = [s for s in sentences if s.get("vec") is not None]
    labels = cluster_slots(np.stack([_unit(s["vec"]) for s in with_vec])) if with_vec else []
    slots: dict[int, list[dict[str, Any]]] = {}
    for s, lab in zip(with_vec, labels):
        slots.setdefault(int(lab), []).append(s)
    for lab, members in sorted(slots.items()):
        d = sum(float(m["dur"]) for m in members)
        c = _unit(np.mean(np.stack([_unit(m["vec"]) for m in members]), axis=0))
        ratio = sum(float(m["ratio"]) * float(m["dur"]) for m in members) / max(d, 1e-6)
        long = d >= SLOT_MIN_S
        s_ns, id_ns = best(("nonspeech",), c)
        s_near, id_near = best(("self",), c, "near")
        s_far, id_far = best(("self",), c, "far")
        s_oth, id_oth = best(("person", "unknown"), c)
        by_print = s_ns >= (NS_T if long else NS_T_SHORT) and s_ns > max(s_near, s_far) and s_ns - s_oth >= NS_MARGIN
        if by_print or (long and ratio < VAD_NS) or (not long and d >= 3.0 and ratio <= 0.01):
            kind, score, pid = "nonspeech", (s_ns if by_print else 1.0 - ratio), (id_ns if by_print else None)
        elif s_near >= (SELF_NEAR_T if long else SELF_SHORT_T):
            kind, score, pid = "self", s_near, id_near
        elif long and s_far >= SELF_FAR_T and s_far - s_oth >= SELF_FAR_MARGIN:
            kind, score, pid = "self", s_far, id_far
        elif long and s_near >= SELF_REL_T and s_near - max(s_oth, s_ns) >= SELF_REL_MARGIN:
            kind, score, pid = "self", s_near, id_near
        elif long and s_near >= SELF_REL_T and s_far >= SELF_BOTH_T and s_far > s_oth:
            kind, score, pid = "self", s_far, id_far
        else:
            kind, score, pid = "other", max(s_near, s_far), None
            if s_oth >= (VOICE_T if long else VOICE_T_SHORT):      # 别人：像声纹库里哪个声音就挂到它上面，是谁由用户在确认页上定
                named = any(p["id"] == id_oth and p["kind"] == "person" for p in prints)
                if not named or s_oth >= NAME_SURE_T or s_oth - max(s_near, s_far) >= NAME_MARGIN:
                    score, pid = s_oth, id_oth
        for m in members:
            out.append({"seq": int(m["seq"]), "kind": kind, "score": round(float(score), 4), "voiceprint_id": pid, "slot": lab})
    # 太短、没有向量的先记成 other / nonspeech，下面再补挂
    for s in sentences:
        if s.get("vec") is None:
            silent = float(s.get("ratio") or 0) <= 0.01 and float(s.get("dur") or 0) >= 1.0
            out.append({"seq": int(s["seq"]), "kind": "nonspeech" if silent else "other", "score": 0.0, "voiceprint_id": None, "slot": 0})
    by_seq = {m["seq"]: m for m in out}
    src = {int(s["seq"]): s for s in sentences}

    def ident(m: dict[str, Any]) -> Any:           # 这一句算谁的："self"、声纹号，或 None
        return "self" if m["kind"] == "self" else (m["voiceprint_id"] if m["kind"] == "other" else None)

    # 这一块里按整段认出来的声音（攒够 SLOT_MIN_S 秒的才算在场），和饭耳每个标签下的句子都挂在谁身上
    secs: dict[Any, float] = {}
    tab: dict[str, dict[Any, int]] = {}
    self_id = next((m["voiceprint_id"] for m in out if m["kind"] == "self" and m["voiceprint_id"]), None)
    for m in out:
        w = ident(m)
        if w is None or m["slot"] == 0:
            continue
        secs[w] = secs.get(w, 0.0) + float(src[m["seq"]]["dur"])
        lab = str(src[m["seq"]].get("label") or "")
        if lab:
            tab.setdefault(lab, {})[w] = tab.setdefault(lab, {}).get(w, 0) + 1
    present = [w for w, d in secs.items() if d >= SLOT_MIN_S]
    by_id = {p["id"]: p for p in prints}
    crowd = any(w != "self" for w in present) or any(
        sum(float(x["dur"]) for x in members) >= SLOT_MIN_S and by_seq[int(members[0]["seq"])]["kind"] == "other" for members in slots.values())

    def by_voice(s: dict[str, Any]) -> tuple[Any, float, int | None]:
        if s.get("vec") is None or not present:
            return None, 0.0, None
        v = _unit(s["vec"])
        sims: list[tuple[float, Any, int | None]] = []
        for w in present:
            if w == "self":
                top = max(((float(v @ p["vec"]), p["id"]) for p in prints if p["kind"] == "self"), default=(0.0, None))
                sims.append((top[0], "self", top[1]))
            elif w in by_id:
                sims.append((float(v @ by_id[w]["vec"]), w, w))
        if not sims:
            return None, 0.0, None
        sims.sort(key=lambda x: -x[0])
        top, second = sims[0], (sims[1][0] if len(sims) > 1 else 0.0)
        # 这一块里只认出一个声音时没有「第二像的」可比，按短声槽的线；认成本人的线也更高
        need = max(SENT_T, SELF_SHORT_T if top[1] == "self" else 0.0, VOICE_T if len(sims) == 1 else 0.0)
        return (top[1], top[0], top[2]) if top[0] >= need and top[0] - second >= SENT_MARGIN else (None, 0.0, None)

    def by_label(s: dict[str, Any]) -> tuple[Any, float]:
        cnt = tab.get(str(s.get("label") or "")) if s.get("label") else None
        n = sum(cnt.values()) if cnt else 0
        if n < LABEL_MIN_N:
            return None, 0.0
        w, k = max(cnt.items(), key=lambda kv: kv[1])
        return (w, k / n) if k / n >= LABEL_PURITY else (None, 0.0)

    # 整段都没挂上的长声槽不拆开补挂：它是一个完整的声音，留着等跨块并成新声音让用户认。
    # 拆开的话，其中的句子会被一句句挂到在场的别人身上（在场的人里没有它自己）
    whole = {lab for lab, members in slots.items() if sum(float(x["dur"]) for x in members) >= SLOT_MIN_S}
    for m in out:
        if m["kind"] != "other" or m["voiceprint_id"] is not None or m["slot"] in whole:
            continue
        s = src[m["seq"]]
        a, a_score, a_pid = by_voice(s)
        b, b_score = by_label(s)
        if (a is not None and b is not None and a != b) or (a is None and b is None):
            continue                                  # 两边说法不一样，或都没话说：不挂
        w, score = (a, a_score) if a is not None else (b, b_score)
        m.update({"kind": "self" if w == "self" else "other", "score": round(float(score), 4), "slot": 0,
                  "voiceprint_id": (a_pid if a is not None else self_id) if w == "self" else w})

    # 还没着落、没有向量的碎句：独处的块里，夹在两句本人中间的（口述里的「嗯」「对」）跟着算本人。
    # 有别人在场的块不这么办：那里夹在中间的短句多半是对方应的一声
    if not crowd:
        decided = {m["seq"]: m["kind"] for m in out if not (m["kind"] == "other" and m["voiceprint_id"] is None and m["slot"] == 0)}
        order = sorted(sentences, key=lambda x: int(x["seq"]))
        pos = {int(s["seq"]): i for i, s in enumerate(order)}

        def neighbor(s: dict[str, Any], step: int) -> str:
            i = pos[int(s["seq"])] + step
            while 0 <= i < len(order):
                o = order[i]
                if s.get("at") is not None and o.get("at") is not None:
                    if abs(float(o["at"]) - float(s["at"])) > NEIGHBOR_S:
                        return ""
                elif abs(i - pos[int(s["seq"])]) > 2:
                    return ""
                if int(o["seq"]) in decided:
                    return decided[int(o["seq"])]
                i += step
            return ""
        for m in out:
            s = src[m["seq"]]
            if m["kind"] == "other" and m["voiceprint_id"] is None and s.get("vec") is None and neighbor(s, -1) == "self" and neighbor(s, 1) == "self":
                m["kind"] = "self"
    return sorted(out, key=lambda x: x["seq"])


# ---------- 模型（重的依赖都在这里面才 import） ----------

def ensure_models(model_dir: Path) -> None:
    """模型文件不在就下载，校验 sha256 后才用。"""
    model_dir.mkdir(parents=True, exist_ok=True)
    for name, (url, sha) in MODELS.items():
        path = model_dir / name
        if path.exists() and hashlib.sha256(path.read_bytes()).hexdigest() == sha:
            continue
        with httpx.Client(timeout=httpx.Timeout(300.0, connect=20.0), follow_redirects=True) as http:
            data = http.get(url).raise_for_status().content
        if hashlib.sha256(data).hexdigest() != sha:
            raise VoiceError(f"模型 {name} 下载下来校验不对，不用")
        tmp = path.with_suffix(".part")
        tmp.write_bytes(data)
        tmp.replace(path)


class Engine:
    """解码、人声检测、声纹向量。"""

    def __init__(self, model_dir: Path, threads: int = 2):
        try:
            import numpy  # noqa: F401
            import sherpa_onnx
        except ImportError as exc:
            raise VoiceError("没装声纹的依赖：在箱庭目录跑 uv pip install -e '.[voice]'") from exc
        ensure_models(model_dir)
        self._so = sherpa_onnx
        self._ex = sherpa_onnx.SpeakerEmbeddingExtractor(
            sherpa_onnx.SpeakerEmbeddingExtractorConfig(model=str(model_dir / "campplus_zh_common.onnx"), num_threads=threads))
        self._vad_cfg = sherpa_onnx.VadModelConfig()
        self._vad_cfg.silero_vad.model = str(model_dir / "silero_vad.onnx")
        self._vad_cfg.silero_vad.min_silence_duration = 0.25
        self._vad_cfg.silero_vad.min_speech_duration = 0.25
        self._vad_cfg.sample_rate = SR

    def decode(self, data: bytes) -> Any:
        import av
        import numpy as np
        parts = []
        with av.open(io.BytesIO(data)) as c:
            rs = av.AudioResampler(format="flt", layout="mono", rate=SR)
            for frame in c.decode(c.streams.audio[0]):
                parts.extend(x.to_ndarray().reshape(-1) for x in rs.resample(frame))
            parts.extend(x.to_ndarray().reshape(-1) for x in rs.resample(None))
        return np.concatenate(parts).astype(np.float32) if parts else np.zeros(0, dtype=np.float32)

    def _speech(self, wav: Any) -> list[tuple[int, int]]:
        vad = self._so.VoiceActivityDetector(self._vad_cfg, buffer_size_in_seconds=60)
        w = self._vad_cfg.silero_vad.window_size
        segs: list[tuple[int, int]] = []

        def drain() -> None:
            while not vad.empty():
                segs.append((int(vad.front.start), int(vad.front.start) + len(vad.front.samples)))
                vad.pop()
        for k in range(0, len(wav) - w, w):
            vad.accept_waveform(wav[k:k + w])
            drain()
        vad.flush()
        drain()
        return segs

    def analyze(self, wav: Any, spans: list[tuple[float, float]]) -> list[tuple[Any, float]]:
        """每个 (起, 止) 秒 → (向量或 None, 人声占比)。"""
        import numpy as np
        speech = np.zeros(len(wav) + 1, dtype=np.int64)
        for a, b in self._speech(wav):
            speech[max(0, a):min(len(wav), b)] = 1
        cum = np.concatenate([[0], np.cumsum(speech[:len(wav)])])
        out: list[tuple[Any, float]] = []
        for a, b in spans:
            i, j = max(0, int(a * SR)), min(len(wav), int(b * SR))
            if j <= i:
                out.append((None, 0.0))
                continue
            ratio = float(cum[j] - cum[i]) / (j - i)
            vec = None
            if j - i >= int(MIN_EMB_S * SR):
                st = self._ex.create_stream()
                st.accept_waveform(SR, wav[i:min(j, i + int(MAX_EMB_S * SR))])
                st.input_finished()
                if self._ex.is_ready(st):
                    vec = np.asarray(self._ex.compute(st), dtype=np.float32)
            out.append((vec, ratio))
        return out


# ---------- 库 ----------

async def load_prints(conn: asyncpg.Connection, sealer: Sealer) -> list[dict[str, Any]]:
    return [{"id": int(r["id"]), "kind": r["kind"], "scene": r["scene"], "vec": _unit(unpack(sealer.open(r["vec"])))}
            for r in await conn.fetch("SELECT id, kind, scene, vec FROM voiceprints WHERE model = $1 ORDER BY id", MODEL)]


async def decide_chunk(conn: asyncpg.Connection, sealer: Sealer, chunk_id: str, prints: list[dict[str, Any]] | None = None) -> dict[str, int]:
    """按库里的向量和声纹库重新判这一块（不用音频）。声纹库或阈值变了就重跑这个。"""
    if prints is None:
        prints = await load_prints(conn, sealer)
    rows = await conn.fetch(
        """SELECT e.seq, e.dur, e.speech_ratio, e.vec, extract(epoch FROM s.started_at) AS at, s.speaker
           FROM voice_embeddings e JOIN recording_sentences s USING (chunk_id, seq) WHERE e.chunk_id = $1 ORDER BY e.seq""", chunk_id)
    marks = decide([{"seq": r["seq"], "dur": r["dur"], "ratio": r["speech_ratio"], "vec": unpack(sealer.open(r["vec"])) if r["vec"] else None,
                     "at": float(r["at"]) if r["at"] is not None else None,
                     "label": sealer.open(r["speaker"]) if r["speaker"] else ""} for r in rows], prints)
    async with conn.transaction():
        await conn.execute("DELETE FROM voice_marks WHERE chunk_id = $1", chunk_id)
        await conn.executemany(
            "INSERT INTO voice_marks(chunk_id, seq, kind, score, voiceprint_id, slot, rule_version) VALUES ($1, $2, $3, $4, $5, $6, $7)",
            [(chunk_id, m["seq"], m["kind"], m["score"], m["voiceprint_id"], m["slot"], RULE_VERSION) for m in marks])
    out = {"self": 0, "nonspeech": 0, "other": 0}
    for m in marks:
        out[m["kind"]] += 1
    return out


async def redecide(conn: asyncpg.Connection, sealer: Sealer, days: int = 30) -> dict[str, int]:
    prints = await load_prints(conn, sealer)
    out = {"chunks": 0, "self": 0, "nonspeech": 0, "other": 0}
    for r in await conn.fetch("""SELECT v.chunk_id FROM voice_chunks v JOIN day_recordings d ON d.client_id = v.chunk_id
                                 WHERE v.status = 'done' AND d.started_at >= now() - make_interval(days => $1) ORDER BY d.started_at""", days):
        got = await decide_chunk(conn, sealer, r["chunk_id"], prints)
        out["chunks"] += 1
        for k, v in got.items():
            out[k] += v
    return out


async def regroup(conn: asyncpg.Connection, sealer: Sealer, days: int = 14, now: datetime | None = None) -> dict[str, int]:
    """谁都不像的长声槽，跨录音块并成一个个声音；攒够一分钟的各建一条还没名字的声纹，再把涉及的录音块重判一遍。"""
    import numpy as np
    rows = await conn.fetch(
        """SELECT m.chunk_id, m.slot, e.dur, e.vec
           FROM voice_marks m JOIN voice_embeddings e USING (chunk_id, seq) JOIN day_recordings d ON d.client_id = m.chunk_id
           WHERE m.kind = 'other' AND m.voiceprint_id IS NULL AND m.slot > 0 AND e.vec <> ''
             AND d.started_at >= $2::timestamptz - make_interval(days => $1)
           ORDER BY d.started_at, m.chunk_id, m.seq""", days, now or datetime.now(timezone.utc))
    slots: dict[tuple[str, int], dict[str, Any]] = {}
    for r in rows:
        s = slots.setdefault((r["chunk_id"], int(r["slot"])), {"vecs": [], "dur": 0.0})
        s["vecs"].append(_unit(unpack(sealer.open(r["vec"]))))
        s["dur"] += float(r["dur"])
    keys = [k for k, s in slots.items() if s["dur"] >= SLOT_MIN_S]
    out = {"voices": 0, "chunks": 0}
    if not keys:
        return out
    cents = [_unit(np.mean(np.stack(slots[k]["vecs"]), axis=0)) for k in keys]
    labels = [int(x) for x in cluster_slots(np.stack(cents), GROUP_DIST)]
    for lab in sorted(set(labels)):
        ix = [i for i, x in enumerate(labels) if x == lab]
        sec = sum(slots[keys[i]]["dur"] for i in ix)
        source = f"auto:{keys[ix[0]][0]}:{keys[ix[0]][1]}"
        # 同一个起点建过就不再建：它的声槽没挂上去说明和自己的中心都不够像，再建一条也一样
        if sec < NEW_VOICE_MIN_S or await conn.fetchval("SELECT 1 FROM voiceprints WHERE source = $1 AND model = $2", source, MODEL):
            continue
        center = _unit(np.sum(np.stack([cents[i] * slots[keys[i]]["dur"] for i in ix]), axis=0))
        await conn.execute(
            "INSERT INTO voiceprints(kind, model, vec, sample_seconds, source, created_by) VALUES ('unknown', $1, $2, $3, $4, $5)",
            MODEL, sealer.seal(pack(center)), float(sec), source, REGROUP_BY)
        out["voices"] += 1
    if out["voices"]:
        prints = await load_prints(conn, sealer)
        for cid in sorted({r["chunk_id"] for r in rows}):
            await decide_chunk(conn, sealer, cid, prints)
            out["chunks"] += 1
    return out


AS_KINDS = ("self", "person", "noise", "mixed", "unknown", "pending")
# 多人混着说：好几个人同时说话、或两个人的对话被并成了一个「声音」（聚会里常见，2026-11-15 用户听声纹 26 时说的）。
# 不是哪一个人，话照旧留在复盘里，只是不安名字；留着这条声纹，以后同样混杂的段落挂到它上面，不会被错挂到某个人身上。
MIXED_LABEL = "多人混着说"


async def confirm(
    conn: asyncpg.Connection, sealer: Sealer, print_id: int, *,
    as_: str, person_id: int | None = None, name: str = "", who: str = "owner",
) -> dict[str, Any]:
    """用户在确认页上点了这个声音是谁，声纹跟着改类别，挂在它上面的录音块重判。

    as_：self 是我 / person 某个人（person_id 或只有名字）/ noise 环境声、视频、广播 / mixed 好几个人混着说 /
    unknown 不认识，别再问 / pending 放回待认。
    """
    if as_ not in AS_KINDS:
        raise VoiceError("不认识的选项")
    name = (name or "").strip()[:80]
    async with conn.transaction():
        row = await conn.fetchrow("SELECT id, kind, scene FROM voiceprints WHERE id = $1 AND model = $2 FOR UPDATE", print_id, MODEL)
        if row is None:
            raise VoiceError("找不到这个声音")
        kind, scene, pid, label = "unknown", "", None, name
        if as_ == "self":
            # 确认页上认出来的本人多半是聚会里远处收的声音，按 far 判（要比最像的别人高出一截）；原来就是近处那条的不动
            kind, scene, label = "self", ("near" if row["kind"] == "self" and row["scene"] != "far" else "far"), ""
        elif as_ == "person":
            if person_id is not None:
                pname = await conn.fetchval("SELECT name FROM people WHERE id = $1", int(person_id))
                if pname is None:
                    raise VoiceError("所选人物不存在")
                pid, label = int(person_id), str(pname)
            elif not name:
                raise VoiceError("要选一个人或写个名字")
            kind = "person"
        elif as_ == "noise":
            kind, label = "nonspeech", name or "环境声或广播"
        elif as_ == "mixed":
            label = MIXED_LABEL
        await conn.execute(
            """UPDATE voiceprints SET kind = $2, scene = $3, person_id = $4, label = $5,
                      reviewed_at = CASE WHEN $6 THEN NULL ELSE now() END, reviewed_by = $7 WHERE id = $1""",
            print_id, kind, scene, pid, sealer.seal(label) if label else "", as_ == "pending", who[:80])
        # 只有类别换了（别人 ↔ 本人 ↔ 不是人声）才要重判；认成某个人、不认识，句子挂的还是这条声纹。
        # 重判近 30 天的全部录音块，不只是挂着这条声纹的：别的块里和它有点像的声槽也可能跟着变，
        # 只判一部分的话，剩下的块和声纹库对不上（2026-11-15 出过：下一次全量重判时才冒出来一批改动）。102 块全判一遍约 2 秒。
        chunks: list[str] = []
        if (kind != row["kind"] or scene != row["scene"]) and {kind, row["kind"]} - {"person", "unknown"}:
            chunks = [r["chunk_id"] for r in await conn.fetch(
                """SELECT v.chunk_id FROM voice_chunks v JOIN day_recordings d ON d.client_id = v.chunk_id
                   WHERE v.status = 'done' AND (d.started_at >= now() - interval '30 days'
                         OR v.chunk_id IN (SELECT chunk_id FROM voice_marks WHERE voiceprint_id = $1))
                   ORDER BY d.started_at""", print_id)]
            prints = await load_prints(conn, sealer)
            for cid in chunks:
                await decide_chunk(conn, sealer, cid, prints)
            # 声纹归属类别变化后，把关联已有 LLM 剖析的复盘场次标上 stale_llm=True，触发下次重析
            if chunks:
                try:
                    s_rows = await conn.fetch(
                        """SELECT id, analysis_sealed FROM recording_sessions
                           WHERE analysis_sealed <> '' AND chunk_ids && $1::text[]""",
                        chunks,
                    )
                    for sr in s_rows:
                        try:
                            a_obj = json.loads(sealer.open(sr["analysis_sealed"]) or "{}")
                        except (ValueError, TypeError):
                            continue
                        if isinstance(a_obj, dict) and a_obj.get("source") == "llm_verified" and not a_obj.get("stale_llm"):
                            a_obj["stale_llm"] = True
                            await conn.execute(
                                "UPDATE recording_sessions SET analysis_sealed = $2, updated_at = now() WHERE id = $1",
                                sr["id"],
                                sealer.seal(json.dumps(a_obj, ensure_ascii=False)),
                            )
                except asyncpg.UndefinedTableError:
                    pass
    return {"id": print_id, "kind": kind, "chunks": len(chunks)}


def _pick_clips(cands: list[dict[str, Any]], n: int = 3) -> list[dict[str, Any]]:
    """试听的三段尽量来自不同的录音块（最早、中间、最晚），每块里挑最接近 7 秒的一句。cands 已按块的时间和合适程度排好。"""
    by_chunk: dict[str, list[dict[str, Any]]] = {}
    for c in cands:
        by_chunk.setdefault(c["chunk"], []).append(c)
    order = list(by_chunk)
    want = [order[0], order[len(order) // 2], order[-1]] if order else []
    picked: list[dict[str, Any]] = []
    for cid in dict.fromkeys(want):
        picked.append(by_chunk[cid].pop(0))
    rest = [c for cid in order for c in by_chunk[cid]]
    return sorted(picked + rest[:max(0, n - len(picked))], key=lambda c: c["started_at"])[:n]


async def list_voices(conn: asyncpg.Connection, sealer: Sealer, tz: ZoneInfo) -> dict[str, Any]:
    """确认页：还没认的声音（各带三段试听）和认过的。"""
    prints = await conn.fetch(
        """SELECT v.id, v.kind, v.scene, v.person_id, v.label, v.vec, v.reviewed_at, p.name AS person_name
           FROM voiceprints v LEFT JOIN people p ON p.id = v.person_id WHERE v.model = $1 ORDER BY v.id""", MODEL)
    stats = {r["id"]: r for r in await conn.fetch(
        """SELECT m.voiceprint_id AS id, count(*) AS n, coalesce(sum(e.dur), 0) AS sec,
                  array_agg(DISTINCT (d.started_at AT TIME ZONE $1)::date) AS days
           FROM voice_marks m JOIN voice_embeddings e USING (chunk_id, seq) JOIN day_recordings d ON d.client_id = m.chunk_id
           WHERE m.voiceprint_id IS NOT NULL GROUP BY 1""", str(tz))}
    cand_rows = await conn.fetch(
        """SELECT * FROM (
             SELECT m.voiceprint_id AS id, m.chunk_id, m.seq, e.dur, s.started_at, s.body,
                    row_number() OVER (PARTITION BY m.voiceprint_id, m.chunk_id ORDER BY abs(e.dur - 7), m.seq) AS rk
             FROM voice_marks m JOIN voice_embeddings e USING (chunk_id, seq) JOIN recording_sentences s USING (chunk_id, seq)
             WHERE m.voiceprint_id IS NOT NULL AND m.slot > 0 AND e.dur >= $1 AND e.speech_ratio >= 0.5 AND s.started_at IS NOT NULL
           ) x WHERE rk <= 3 ORDER BY id, started_at""", CLIP_MIN_S)
    # 只挑有人声的句子：不是人声的那几条（环境声、打呼）挑不出片段，页面上只列名字
    cands: dict[int, list[dict[str, Any]]] = {}
    for r in cand_rows:
        cands.setdefault(int(r["id"]), []).append({"chunk": r["chunk_id"], "seq": int(r["seq"]), "dur": float(r["dur"]), "started_at": r["started_at"], "body": r["body"]})
    for cs in cands.values():       # 块按时间先后，块里按离 7 秒远近
        chunks: dict[str, list[dict[str, Any]]] = {}
        for c in cs:
            chunks.setdefault(c["chunk"], []).append(c)
        cs[:] = [c for group in chunks.values() for c in sorted(group, key=lambda c: abs(c["dur"] - 7))]

    def name_of(r: Any) -> str:
        if r["kind"] == "self":
            return "我"
        return str(r["person_name"] or (sealer.open(r["label"]) if r["label"] else "") or "")

    known = [r for r in prints if r["reviewed_at"] is not None and r["kind"] in ("self", "person")]
    try:
        known_vecs = [(r, _unit(unpack(sealer.open(r["vec"])))) for r in known]
    except ImportError:          # 没装 numpy：不提「像谁」，别的照常
        known_vecs = []
    out: list[dict[str, Any]] = []
    for r in prints:
        st = stats.get(r["id"])
        pending = r["kind"] == "unknown" and r["reviewed_at"] is None
        if pending and st is None:
            continue                     # 建了声纹但现在没有句子挂在上面：没东西可听
        item: dict[str, Any] = {
            "id": int(r["id"]), "code": f"{LABEL_PREFIX} {r['id']}", "kind": r["kind"], "pending": pending, "name": name_of(r),
            "mixed": r["kind"] == "unknown" and name_of(r) == MIXED_LABEL,
            "person_id": r["person_id"], "seconds": round(float(st["sec"])) if st else 0, "sentences": int(st["n"]) if st else 0,
            "days": [d.strftime("%m-%d") for d in sorted(st["days"])] if st else [], "clips": [], "suggest": None,
        }
        for c in _pick_clips(cands.get(int(r["id"]), [])):
            item["clips"].append({
                "chunk": c["chunk"], "seq": c["seq"], "seconds": round(min(c["dur"], CLIP_MAX_S), 1),
                "at": c["started_at"].astimezone(tz).strftime("%m-%d %H:%M"), "text": sealer.open(c["body"])[:90],
            })
        if pending and known_vecs:
            mine = _unit(unpack(sealer.open(r["vec"])))
            best: dict[str, tuple[float, Any]] = {}          # 每个身份（本人、某个人）最像的那条
            for k, v in known_vecs:
                who = "self" if k["kind"] == "self" else f"p:{k['person_id'] or name_of(k)}"
                sim = float(mine @ v)
                if sim > best.get(who, (-1.0, None))[0]:
                    best[who] = (sim, k)
            ranked = sorted(best.values(), key=lambda x: -x[0])
            sim, hit = ranked[0]
            # 只在明显更像一个人时提「像××」。两个身份差不多像的（比如像华维 0.85、像本人 0.80）不提：提了等于替用户先选了一个
            if sim >= SUGGEST_T and (len(ranked) < 2 or sim - ranked[1][0] >= NAME_MARGIN):
                item["suggest"] = {"as": "self" if hit["kind"] == "self" else "person", "person_id": hit["person_id"], "name": name_of(hit), "score": round(sim, 2)}
        out.append(item)
    out.sort(key=lambda v: (not v["pending"], -v["seconds"]))
    return {"voices": out, "pending": sum(1 for v in out if v["pending"])}


async def pending_count(conn: asyncpg.Connection) -> int:
    """还有几个声音等着认（挂着句子的才算）。"""
    return int(await conn.fetchval(
        """SELECT count(*) FROM voiceprints v WHERE v.kind = 'unknown' AND v.reviewed_at IS NULL AND v.model = $1
             AND EXISTS (SELECT 1 FROM voice_marks m WHERE m.voiceprint_id = v.id)""", MODEL) or 0)


# 刚取过的录音文件只放在内存里，最多 3 个、10 分钟：同一个声音的三段常在同一块录音里，不用每段都去网盘取一次。不落盘。
_AUDIO: OrderedDict[str, tuple[float, bytes]] = OrderedDict()
_AUDIO_KEEP, _AUDIO_TTL = 3, 600.0


def _cut_wav_pcm(data: bytes, a: float, b: float) -> bytes:
    """没装 av 时切标准 16-bit PCM WAV。压缩格式仍然要声纹依赖。"""
    import array
    import sys

    try:
        with wave.open(io.BytesIO(data), "rb") as src:
            channels, width, rate = src.getnchannels(), src.getsampwidth(), src.getframerate()
            raw = src.readframes(src.getnframes())
    except (wave.Error, EOFError) as exc:
        raise VoiceError("没装声纹的依赖：在箱庭目录跑 uv pip install -e '.[voice]'") from exc
    if width != 2 or rate <= 0 or channels < 1:
        raise VoiceError("没装声纹的依赖：在箱庭目录跑 uv pip install -e '.[voice]'")
    if b <= a:
        raise VoiceError("这一段切不出声音")
    samples = array.array("h")
    samples.frombytes(raw[: len(raw) - len(raw) % (2 * channels)])
    if sys.byteorder != "little":
        samples.byteswap()
    if channels > 1:
        mono = array.array("h")
        for i in range(0, len(samples) - channels + 1, channels):
            mono.append(sum(samples[i:i + channels]) // channels)
        samples = mono
    start = max(0, int(a * rate))
    end = min(len(samples), int(b * rate))
    if start >= len(samples) or start >= end:
        raise VoiceError("这一段切不出声音")
    span = end - start
    out_n = span * SR // rate
    if out_n <= 0:
        raise VoiceError("这一段切不出声音")
    out = array.array("h", (samples[start + min(span - 1, i * span // out_n)] for i in range(out_n)))
    if sys.byteorder != "little":
        out.byteswap()
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(SR)
        w.writeframes(out.tobytes())
    return buf.getvalue()


def cut_wav(data: bytes, a: float, b: float) -> bytes:
    """从一个录音文件里切出 [a, b) 秒，转成 16k 单声道的 WAV。"""
    try:
        import av
    except ImportError:
        return _cut_wav_pcm(data, a, b)
    pcm = bytearray()
    first: float | None = None
    with av.open(io.BytesIO(data)) as c:
        stream = c.streams.audio[0]
        if a > 1.0:
            c.seek(int((a - 1.0) * 1_000_000))       # 不指定流时单位是微秒；落在目标之前最近的关键帧上
        rs = av.AudioResampler(format="s16", layout="mono", rate=SR)
        for frame in c.decode(stream):
            t = float(frame.time or 0.0)
            if t + frame.samples / max(1, frame.sample_rate) <= a:
                continue
            if t >= b:
                break
            if first is None:
                first = t
            for x in rs.resample(frame):
                pcm += bytes(x.planes[0])[: x.samples * 2]
        if first is not None:
            for x in rs.resample(None):
                pcm += bytes(x.planes[0])[: x.samples * 2]
    if first is None or not pcm:
        raise VoiceError("这一段切不出声音")
    skip = max(0, int((a - first) * SR)) * 2
    keep = max(0, int((b - max(a, first)) * SR)) * 2
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(SR)
        w.writeframes(bytes(pcm[skip: skip + keep]))
    return buf.getvalue()


async def clip(
    conn: asyncpg.Connection,
    sealer: Sealer,
    chunk_id: str,
    seq: int,
    *,
    http: httpx.AsyncClient,
    settings: Settings | None = None,
) -> bytes:
    """确认页试听：某一句的录音，从谷歌网盘（或尚未补传的本地加密缓冲池）现取、现切，最多 CLIP_MAX_S 秒。"""
    r = await conn.fetchrow(
        """SELECT v.drive_file_id, d.started_at AS chunk_start, s.started_at, s.ended_at
           FROM voice_chunks v JOIN day_recordings d ON d.client_id = v.chunk_id
           JOIN recording_sentences s ON s.chunk_id = v.chunk_id AND s.seq = $2
           WHERE v.chunk_id = $1 AND v.status = 'done' AND v.drive_file_id <> ''""", chunk_id, seq)
    if r is None or r["started_at"] is None or r["ended_at"] is None:
        raise VoiceError("找不到这一句的录音")
    a = max(0.0, (r["started_at"] - r["chunk_start"]).total_seconds() - 0.2)
    b = min((r["ended_at"] - r["chunk_start"]).total_seconds() + 0.2, a + CLIP_MAX_S)
    fid, now = str(r["drive_file_id"]), time.monotonic()
    for k in [k for k, (t, _) in _AUDIO.items() if now - t > _AUDIO_TTL]:
        _AUDIO.pop(k, None)
    if fid in _AUDIO:
        _AUDIO.move_to_end(fid)
        data = _AUDIO[fid][1]
    elif fid.startswith("spool:"):
        spool_cid = fid.removeprefix("spool:")
        _, bin_path = _spool_paths(spool_dir(settings), spool_cid)
        raw = _load_spool_audio(bin_path, sealer)
        if not raw:
            raise VoiceError("找不到这一句的本地缓冲录音")
        data = raw
        _AUDIO[fid] = (now, data)
        while len(_AUDIO) > _AUDIO_KEEP:
            _AUDIO.popitem(last=False)
    else:
        data = await gdrive.download(http, await gdrive.access_token(conn, sealer, http), fid, None)
        _AUDIO[fid] = (now, data)
        while len(_AUDIO) > _AUDIO_KEEP:
            _AUDIO.popitem(last=False)
    return await asyncio.to_thread(cut_wav, data, a, b)


async def import_seeds(conn: asyncpg.Connection, sealer: Sealer, items: list[dict[str, Any]], who: str) -> int:
    """把用户确认过的声音存进声纹库。items：[{kind, scene, label, vec, sample_seconds, source}]。同一来源的同一条不重复存。"""
    n = 0
    for it in items:
        source = str(it.get("source") or "")[:200]
        if source and await conn.fetchval("SELECT 1 FROM voiceprints WHERE source = $1 AND model = $2", source, MODEL):
            continue
        label = str(it.get("label") or "").strip()[:80]
        pid = None
        if it["kind"] == "person" and label:      # 名字或别名对得上已有的人就挂上
            pid = await domains.find_person(conn, label)
        await conn.execute(
            """INSERT INTO voiceprints(kind, person_id, label, scene, model, vec, sample_seconds, source, created_by, reviewed_at, reviewed_by)
               VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, now(), $9)""",
            it["kind"], pid, sealer.seal(label) if label else "", str(it.get("scene") or ""), MODEL, sealer.seal(pack(_unit(unpack(pack(it["vec"]))))),
            float(it.get("sample_seconds") or 0), source, who)
        n += 1
    return n


HAKONIWA_DEVICES = ("箱庭手表", "箱庭手机")
RECORDING_DEVICES = ("饭耳", *HAKONIWA_DEVICES)
FANEAR_DEDUP_OVERLAP = 0.5
_SAFE_CHUNK_ID_RE = re.compile(r"[^A-Za-z0-9:._-]+")
_AUDIO_MIME_BY_EXT = {
    ".m4a": "audio/mp4",
    ".aac": "audio/aac",
    ".mp3": "audio/mpeg",
    ".wav": "audio/wav",
    ".caf": "audio/x-caf",
}


def spool_dir(settings: Settings | None = None) -> Path:
    s = settings or get_settings()
    return Path(s.voice_model_dir).expanduser().parent / "voice_spool"


def _spool_paths(base: Path, chunk_id: str) -> tuple[Path, Path]:
    key = hashlib.sha256(chunk_id.encode("utf-8")).hexdigest()[:32]
    return base / f"{key}.json.enc", base / f"{key}.bin.enc"


def _atomic_write_bytes(path: Path, payload: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.{secrets.token_hex(4)}.tmp")
    tmp.write_bytes(payload)
    tmp.replace(path)


def _save_spool_meta(meta_path: Path, sealer: Sealer, meta: dict[str, Any]) -> None:
    _atomic_write_bytes(meta_path, sealer.seal(json.dumps(meta, ensure_ascii=False)).encode("utf-8"))


def _load_spool_meta(meta_path: Path, sealer: Sealer) -> dict[str, Any] | None:
    if not meta_path.is_file():
        return None
    try:
        return json.loads(sealer.open(meta_path.read_text(encoding="utf-8")))
    except (OSError, ValueError):
        return None


def _load_spool_audio(bin_path: Path, sealer: Sealer) -> bytes | None:
    if not bin_path.is_file():
        return None
    try:
        return sealer.open_bytes(bin_path.read_bytes())
    except OSError:
        return None


def _iter_spool_entries(base: Path, sealer: Sealer) -> list[tuple[Path, Path, dict[str, Any]]]:
    if not base.is_dir():
        return []
    out: list[tuple[Path, Path, dict[str, Any]]] = []
    for mp in sorted(base.glob("*.json.enc")):
        meta = _load_spool_meta(mp, sealer)
        if isinstance(meta, dict) and meta.get("chunk_id"):
            bp = mp.with_name(mp.name[:-len(".json.enc")] + ".bin.enc")
            out.append((mp, bp, meta))
    return out


async def ingest_audio(
    conn: asyncpg.Connection,
    sealer: Sealer,
    settings: Settings,
    *,
    http: httpx.AsyncClient,
    chunk_id: Any,
    device: Any,
    started_at: Any,
    ended_at: Any,
    flagged: Any = False,
    ext: Any = ".m4a",
    data: bytes,
) -> dict[str, Any]:
    """接收手机或手表上传的原音：校验参数 → 原子加密入本地 voice_spool → 网盘可写时立即分层归档。"""
    raw_cid = str(chunk_id or "").strip()
    if not raw_cid or len(raw_cid) > 120:
        raise domains.Invalid("chunk_id 不能为空且不超过 120 字")
    cid = _SAFE_CHUNK_ID_RE.sub("_", raw_cid).strip("._")
    if not cid or not any(ch.isalnum() for ch in cid):
        raise domains.Invalid("chunk_id 无效")
    dev = str(device or "").strip()
    if dev not in HAKONIWA_DEVICES:
        raise domains.Invalid("device 仅允许 箱庭手表 或 箱庭手机")
    t_start = daylog._ts(started_at, "started_at")
    t_end = daylog._ts(ended_at, "ended_at")
    assert t_start is not None and t_end is not None
    if t_end < t_start:
        raise domains.Invalid("ended_at 早于 started_at")
    flag = flagged if isinstance(flagged, bool) else str(flagged or "").strip().lower() in ("1", "true", "yes", "on")
    ext_s = str(ext or ".m4a").strip().lower() or ".m4a"
    if not ext_s.startswith("."):
        ext_s = "." + ext_s
    if ext_s not in gdrive.AUDIO_EXT:
        raise domains.Invalid(f"不支持的音频后缀：{ext_s}")
    if not data:
        raise domains.Invalid("音频内容不能为空")
    if len(data) > gdrive.MAX_AUDIO:
        raise domains.Invalid("音频文件超过上限")

    tz = ZoneInfo(settings.timezone or "Asia/Tokyo")
    start_local = t_start.astimezone(tz)
    day_str = start_local.date().isoformat()
    filename = start_local.strftime("%H点%M分%S秒") + ext_s
    mime_type = _AUDIO_MIME_BY_EXT.get(ext_s, "audio/mp4")

    base = spool_dir(settings)
    meta_path, bin_path = _spool_paths(base, cid)
    existing_meta = _load_spool_meta(meta_path, sealer)
    # 已经收过、而且不是「解不开」的：只补归档，不覆盖本地密文，也不再转写。
    if existing_meta is not None and existing_meta.get("transcribe_state") != "unreadable":
        if not existing_meta.get("archived"):
            gd = await gdrive.status(conn)
            if gd["connected"] and gd["writable"]:
                try:
                    token = await gdrive.access_token(conn, sealer, http)
                    up = await gdrive.upload_recording(
                        http, token, day_str=day_str, filename=filename, data=data, mime_type=mime_type, root_name="箱庭",
                    )
                    existing_meta["archived"] = True
                    existing_meta["drive_file_id"] = up["id"]
                    _save_spool_meta(meta_path, sealer, existing_meta)
                    if existing_meta.get("transcribe_state") in ("done", "deduped_with_fanear"):
                        bin_path.unlink(missing_ok=True)
                except (gdrive.DriveError, httpx.HTTPError) as exc:
                    log.warning("voice spool retry archive %s failed: %s", cid, str(exc)[:200])
        return {
            "ok": True,
            "chunk_id": cid,
            "archived": bool(existing_meta.get("archived")),
            "drive_file_id": str(existing_meta.get("drive_file_id") or ""),
            "spooled": bin_path.is_file(),
        }

    vc = await conn.fetchrow("SELECT status, drive_file_id FROM voice_chunks WHERE chunk_id = $1", cid)
    in_day = bool(await conn.fetchval("SELECT 1 FROM day_recordings WHERE client_id = $1", cid))
    # 上次标成解不开之后，客户端把完好音频又传了一次。早退会把新音频丢掉，这一块就永远转写不了。
    # 本地缓冲还在（transcribe_state），或缓冲已清、只剩 voice_chunks 行且还没入库，都要接着收。
    replacing = (
        (existing_meta is not None and existing_meta.get("transcribe_state") == "unreadable")
        or (existing_meta is None and vc is not None and vc["status"] == "unreadable" and not in_day)
    )
    if not replacing and (vc is not None or in_day):
        fid_s = str((vc["drive_file_id"] if vc else "") or "")
        real_fid = "" if fid_s.startswith("spool:") else fid_s
        return {"ok": True, "chunk_id": cid, "archived": bool(real_fid), "drive_file_id": real_fid, "spooled": False}

    if replacing:
        # 先清掉旧的 unreadable 行，再把缓冲改回 pending。顺序反了的话，下一趟会看见库里的标记，把 pending 又改回去。
        async with conn.transaction():
            await conn.execute("DELETE FROM voice_chunks WHERE chunk_id = $1 AND status = 'unreadable'", cid)

    _atomic_write_bytes(bin_path, sealer.seal_bytes(data))
    meta: dict[str, Any] = {
        "chunk_id": cid,
        "device": dev,
        "started_at": t_start.isoformat(),
        "ended_at": t_end.isoformat(),
        "day_str": day_str,
        "filename": filename,
        "ext": ext_s,
        "mime_type": mime_type,
        "flagged": flag,
        "size": len(data),
        "received_at": datetime.now(timezone.utc).isoformat(),
        "archived": False,
        "drive_file_id": "",
        "transcribe_state": "pending",
    }
    _save_spool_meta(meta_path, sealer, meta)

    gd = await gdrive.status(conn)
    if gd["connected"] and gd["writable"]:
        try:
            token = await gdrive.access_token(conn, sealer, http)
            up = await gdrive.upload_recording(
                http, token, day_str=day_str, filename=filename, data=data, mime_type=mime_type, root_name="箱庭",
                replace_existing=replacing,
            )
            meta["archived"] = True
            meta["drive_file_id"] = up["id"]
            _save_spool_meta(meta_path, sealer, meta)
        except (gdrive.DriveError, httpx.HTTPError) as exc:
            log.warning("voice archive %s failed, kept in local spool: %s", cid, str(exc)[:200])

    await _upsert_asr_job(
        conn,
        chunk_id=cid,
        source="spool",
        device=dev,
        day_str=day_str,
        filename=filename,
        drive_file_id=str(meta["drive_file_id"]),
        started_at=t_start,
        ended_at=t_end,
        flagged=flag,
        reset=replacing,
    )

    return {
        "ok": True,
        "chunk_id": cid,
        "archived": bool(meta["archived"]),
        "drive_file_id": str(meta["drive_file_id"]),
        "spooled": bin_path.is_file(),
    }


def _interval_overlap_ratio(
    h_start: datetime, h_end: datetime, fanear_spans: list[tuple[datetime, datetime]],
) -> float:
    dur_h = max((h_end - h_start).total_seconds(), 1e-6)
    best = 0.0
    clipped: list[tuple[datetime, datetime]] = []
    for f_start, f_end in fanear_spans:
        if f_start is None or f_end is None or f_end <= f_start:
            continue
        ov = (min(h_end, f_end) - max(h_start, f_start)).total_seconds()
        if ov <= 0:
            continue
        dur_f = max((f_end - f_start).total_seconds(), 1e-6)
        best = max(best, ov / min(dur_h, dur_f))
        clipped.append((max(h_start, f_start), min(h_end, f_end)))
    if clipped:
        clipped.sort(key=lambda x: x[0])
        merged: list[list[datetime]] = [[clipped[0][0], clipped[0][1]]]
        for a, b in clipped[1:]:
            if a <= merged[-1][1]:
                if b > merged[-1][1]:
                    merged[-1][1] = b
            else:
                merged.append([a, b])
        best = max(best, sum((b - a).total_seconds() for a, b in merged) / dur_h)
    return best


async def _fanear_overlap(conn: asyncpg.Connection, h_start: datetime, h_end: datetime) -> float:
    rows = await conn.fetch(
        "SELECT started_at, ended_at FROM day_recordings WHERE device = '饭耳' AND started_at < $2 AND ended_at > $1",
        h_start, h_end,
    )
    return _interval_overlap_ratio(h_start, h_end, [(r["started_at"], r["ended_at"]) for r in rows])


# PyAV 19 的 InvalidDataError：errno 是 AVERROR_INVALIDDATA（正数 1094995529，有的路径会带负号）。
# 同一段字节再送去解码还是这句。声纹计算和转写（本地缓冲、网盘补转）都认这一种：
# 错误只记在 voice_chunks 上，不往 day_recordings 插空转写（空壳会被复盘和饭耳去重当成同一时段的主源）。
# 不再排进下一小时，整趟也不因此以退出码 1 结束。
_INVALID_AUDIO_ERRNOS = frozenset({1094995529, -1094995529})
_INVALID_AUDIO_TEXT = "Invalid data found when processing input"


def _unreadable_audio(exc: BaseException) -> bool:
    """这段录音的输入无效、解不开。暂时的网络或文件错误不是这一种，那些仍按 error 一小时后再试。"""
    if getattr(exc, "errno", None) in _INVALID_AUDIO_ERRNOS:
        return True
    return _INVALID_AUDIO_TEXT in str(exc)


async def _mark_chunk(conn: asyncpg.Connection, chunk_id: str, status: str, **kw: Any) -> None:
    await conn.execute(
        """INSERT INTO voice_chunks(chunk_id, status, drive_file_id, model, sentences, audio_seconds, error, processed_at)
           VALUES ($1, $2, $3, $4, $5, $6, $7, now())
           ON CONFLICT (chunk_id) DO UPDATE SET status = EXCLUDED.status, drive_file_id = EXCLUDED.drive_file_id, model = EXCLUDED.model,
             sentences = EXCLUDED.sentences, audio_seconds = EXCLUDED.audio_seconds, error = EXCLUDED.error, processed_at = now()""",
        chunk_id, status, str(kw.get("file_id") or ""), MODEL, int(kw.get("sentences") or 0), float(kw.get("audio_seconds") or 0), str(kw.get("error") or "")[:300])


async def _record_unreadable(conn: asyncpg.Connection, chunk_id: str, file_id: str, error: str) -> None:
    """解不开的录音只记在 voice_chunks 上，并清掉按小时重试的记号。

    不写 day_recordings。空转写占位行会被复盘去重和饭耳入库当成同一时段的主源，把有完整文字的对话滤掉。
    标记和清掉重试记号在同一个事务里完成。
    """
    async with conn.transaction():
        await _mark_chunk(conn, chunk_id, "unreadable", file_id=file_id, error=error)
        # 内层是保存点：旧库没有这张表时，删失败只回滚这一步，上面的标记还在。
        try:
            async with conn.transaction():
                await conn.execute("DELETE FROM voice_asr_failures WHERE drive_file_id = $1", file_id)
        except asyncpg.UndefinedTableError:
            pass


ASR_MAX_INFLIGHT = 2
ASR_JOB_TTL_S = 2100.0
ASR_BACKOFF_MINUTES = (10, 30, 120, 360, 1440)


def _backoff_delta(attempts: int) -> timedelta:
    idx = min(max(0, attempts - 1), len(ASR_BACKOFF_MINUTES) - 1)
    return timedelta(minutes=ASR_BACKOFF_MINUTES[idx])


async def _upsert_asr_job(
    conn: asyncpg.Connection,
    *,
    chunk_id: str,
    source: str,
    device: str,
    day_str: str,
    filename: str,
    drive_file_id: str,
    started_at: datetime,
    ended_at: datetime,
    flagged: bool = False,
    status: str = "pending",
    reset: bool = False,
) -> None:
    try:
        if reset:
            await conn.execute(
                """INSERT INTO voice_asr_jobs
                       (chunk_id, source, device, day_str, filename, drive_file_id, started_at, ended_at, flagged, status,
                        asr_job_id, submitted_at, attempts, retry_after, last_error, updated_at)
                   VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, '', NULL, 0, NULL, '', now())
                   ON CONFLICT (chunk_id) DO UPDATE
                   SET source = EXCLUDED.source,
                       device = EXCLUDED.device,
                       day_str = EXCLUDED.day_str,
                       filename = EXCLUDED.filename,
                       drive_file_id = CASE WHEN EXCLUDED.drive_file_id <> '' THEN EXCLUDED.drive_file_id ELSE voice_asr_jobs.drive_file_id END,
                       started_at = EXCLUDED.started_at,
                       ended_at = EXCLUDED.ended_at,
                       flagged = EXCLUDED.flagged,
                       status = EXCLUDED.status,
                       asr_job_id = '',
                       submitted_at = NULL,
                       attempts = 0,
                       retry_after = NULL,
                       last_error = '',
                       updated_at = now()""",
                chunk_id, source, device, day_str, filename, drive_file_id, started_at, ended_at, flagged, status,
            )
        else:
            await conn.execute(
                """INSERT INTO voice_asr_jobs
                       (chunk_id, source, device, day_str, filename, drive_file_id, started_at, ended_at, flagged, status)
                   VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10)
                   ON CONFLICT (chunk_id) DO UPDATE
                   SET drive_file_id = CASE WHEN voice_asr_jobs.drive_file_id = '' AND EXCLUDED.drive_file_id <> ''
                                            THEN EXCLUDED.drive_file_id ELSE voice_asr_jobs.drive_file_id END,
                       updated_at = now()""",
                chunk_id, source, device, day_str, filename, drive_file_id, started_at, ended_at, flagged, status,
            )
    except asyncpg.UndefinedTableError:
        pass


async def _mark_asr_job_terminal(conn: asyncpg.Connection, chunk_id: str, status: str, *, error: str = "") -> None:
    try:
        await conn.execute(
            """UPDATE voice_asr_jobs
                  SET status = $2, asr_job_id = '', submitted_at = NULL, retry_after = NULL,
                      last_error = $3, updated_at = now()
                WHERE chunk_id = $1""",
            chunk_id, status, error[:300],
        )
    except asyncpg.UndefinedTableError:
        pass


async def _fail_asr_job(conn: asyncpg.Connection, chunk_id: str, error: str, now: datetime) -> None:
    try:
        prev = int(await conn.fetchval("SELECT attempts FROM voice_asr_jobs WHERE chunk_id = $1", chunk_id) or 0)
        attempts = prev + 1
        retry_after = now + _backoff_delta(attempts)
        await conn.execute(
            """UPDATE voice_asr_jobs
                  SET status = 'failed', asr_job_id = '', submitted_at = NULL,
                      attempts = $2, retry_after = $3, last_error = $4, updated_at = now()
                WHERE chunk_id = $1""",
            chunk_id, attempts, retry_after, error[:300],
        )
    except asyncpg.UndefinedTableError:
        pass


async def _submit_moss(
    http: httpx.AsyncClient, url: str, key: str, filename: str, data: bytes,
) -> tuple[str, Any]:
    """向自建 moss-asr 提交异步转写任务。返回 ('completed', segments) 或 ('submitted', job_id)。"""
    base = url.rstrip("/")
    headers: dict[str, str] = {"Prefer": "respond-async"}
    if key:
        headers["Authorization"] = f"Bearer {key}"
    r = await http.post(
        f"{base}/v1/audio/transcriptions", headers=headers,
        files={"file": (filename, data, "application/octet-stream")}, timeout=120.0,
    )
    if r.status_code >= 400:
        raise VoiceError(f"ASR {r.status_code}: {r.text[:200]}")
    body = r.json()
    if r.status_code == 202 or body.get("status") in ("queued", "processing"):
        jid = str(body.get("id") or "").strip()
        if not jid:
            raise VoiceError("ASR 返回 202 但没有任务号")
        return "submitted", jid
    if body.get("status") == "failed":
        raise VoiceError(f"ASR 失败：{body.get('error') or 'unknown'}")
    return "completed", list(body.get("segments") or [])


async def _poll_moss(
    http: httpx.AsyncClient, url: str, key: str, job_id: str,
) -> tuple[str, Any]:
    """单次查询 moss-asr 异步任务状态，绝不阻塞等待。返回 ('completed', segments) / ('running', '') / ('failed', err) / ('not_found', err)。"""
    base = url.rstrip("/")
    headers = {"Authorization": f"Bearer {key}"} if key else {}
    g = await http.get(f"{base}/v1/audio/transcriptions/{job_id}", headers=headers, timeout=30.0)
    if g.status_code == 404:
        return "not_found", "ASR 任务已不存在（可能已重启）"
    if g.status_code >= 400:
        raise VoiceError(f"ASR 轮询 {g.status_code}: {g.text[:200]}")
    body = g.json()
    st = str(body.get("status") or "")
    if st == "completed":
        return "completed", list(body.get("segments") or [])
    if st == "failed":
        return "failed", f"ASR 失败：{body.get('error') or 'unknown'}"
    return "running", ""


def _segments_to_sentences(start_at: datetime, segs: list[dict[str, Any]]) -> list[dict[str, Any]]:
    sentences: list[dict[str, Any]] = []
    for seg in segs:
        text = str(seg.get("text") or "").strip()
        if not text:
            continue
        s0 = max(0.0, float(seg.get("start") or 0.0))
        s1 = max(s0, float(seg.get("end") or s0))
        sentences.append({
            "id": f"moss:{len(sentences)}",
            "start": (start_at + timedelta(seconds=s0)).isoformat(),
            "end": (start_at + timedelta(seconds=s1)).isoformat(),
            "isMe": False,
            "speakerName": str(seg.get("speaker") or "").strip(),
            "text": text,
        })
    return sentences


async def _flush_spool_archives(
    conn: asyncpg.Connection, sealer: Sealer, settings: Settings, *, http: httpx.AsyncClient, token: str, writable: bool,
) -> int:
    if not token or not writable:
        return 0
    base = spool_dir(settings)
    archived_n = 0
    for meta_path, bin_path, meta in _iter_spool_entries(base, sealer):
        if meta.get("archived") or not bin_path.is_file():
            continue
        cid = str(meta["chunk_id"])
        raw = _load_spool_audio(bin_path, sealer)
        if not raw:
            continue
        try:
            up = await gdrive.upload_recording(
                http, token,
                day_str=str(meta["day_str"]),
                filename=str(meta["filename"]),
                data=raw,
                mime_type=str(meta.get("mime_type") or "audio/mp4"),
                root_name="箱庭",
            )
            meta["archived"] = True
            meta["drive_file_id"] = up["id"]
            _save_spool_meta(meta_path, sealer, meta)
            await conn.execute(
                "UPDATE voice_chunks SET drive_file_id = $2 WHERE chunk_id = $1 AND drive_file_id LIKE 'spool:%'",
                cid, up["id"],
            )
            try:
                await conn.execute(
                    "UPDATE voice_asr_jobs SET drive_file_id = $2, updated_at = now() WHERE chunk_id = $1 AND drive_file_id = ''",
                    cid, up["id"],
                )
            except asyncpg.UndefinedTableError:
                pass
            if meta.get("transcribe_state") in ("done", "deduped_with_fanear", "unreadable"):
                vs = await conn.fetchval("SELECT status FROM voice_chunks WHERE chunk_id = $1", cid)
                if meta.get("transcribe_state") in ("deduped_with_fanear", "unreadable") or vs == "done":
                    bin_path.unlink(missing_ok=True)
            archived_n += 1
        except (gdrive.DriveError, httpx.HTTPError, OSError) as exc:
            log.warning("spool archive %s failed: %s", cid, str(exc)[:200])
    return archived_n


async def _persist_asr_chunk(
    conn: asyncpg.Connection,
    sealer: Sealer,
    *,
    cid: str,
    device: str,
    t_start: datetime,
    t_end: datetime,
    day_str: str,
    flagged: bool,
    sentences: list[dict[str, Any]],
    eff_fid: str = "",
    audio_seconds: float = 0.0,
    clear_failure_fid: str = "",
) -> int:
    """统一将转写结果写入 day_recordings 与 day_recording_sentences（合并 spool 与 gdrive 双份转写落库逻辑）。"""
    rec = {
        "id": cid,
        "device": device,
        "started_at": t_start.isoformat(),
        "ended_at": t_end.isoformat(),
        "on_date": day_str,
        "flagged": flagged,
        "transcript": fanear.transcript_text(sentences),
    }
    async with conn.transaction():
        await daylog.ingest(conn, sealer, {"recordings": [rec]}, "asr:moss")
        n_sent = await fanear.store_sentences(conn, sealer, cid, sentences)
        if n_sent == 0 and eff_fid:
            await _mark_chunk(conn, cid, "done", file_id=eff_fid, sentences=0, audio_seconds=audio_seconds)
        if clear_failure_fid:
            try:
                async with conn.transaction():
                    await conn.execute("DELETE FROM voice_asr_failures WHERE drive_file_id = $1", clear_failure_fid)
            except asyncpg.UndefinedTableError:
                pass
    return n_sent


async def _discover_asr_jobs(
    conn: asyncpg.Connection, sealer: Sealer, settings: Settings, *,
    days: int, tz: ZoneInfo, now: datetime, files: dict[str, list[dict[str, Any]]],
) -> None:
    """将尚未登记的本地 voice_spool 音频与网盘近 days 天音频统一写入 voice_asr_jobs。"""
    base = spool_dir(settings)
    for mp, bp, meta in _iter_spool_entries(base, sealer):
        cid = str(meta.get("chunk_id") or "")
        if not cid or meta.get("from_gdrive_scan"):
            continue
        state_s = str(meta.get("transcribe_state") or "pending")
        vc_st = await conn.fetchval("SELECT status FROM voice_chunks WHERE chunk_id = $1", cid)
        if vc_st == "unreadable":
            if state_s != "unreadable":
                meta["transcribe_state"] = "unreadable"
                try:
                    _save_spool_meta(mp, sealer, meta)
                except OSError:
                    pass
            if meta.get("archived"):
                bp.unlink(missing_ok=True)
            await _mark_asr_job_terminal(conn, cid, "unreadable")
            continue
        if state_s != "pending":
            continue
        if await conn.fetchval("SELECT 1 FROM day_recordings WHERE client_id = $1", cid):
            meta["transcribe_state"] = "done"
            try:
                _save_spool_meta(mp, sealer, meta)
            except OSError:
                pass
            await _mark_asr_job_terminal(conn, cid, "done")
            continue
        try:
            t_start = daylog._ts(meta.get("started_at"), "started_at")
            t_end = daylog._ts(meta.get("ended_at"), "ended_at")
        except domains.Invalid:
            continue
        assert t_start is not None and t_end is not None
        await _upsert_asr_job(
            conn,
            chunk_id=cid,
            source="spool",
            device=str(meta.get("device") or "箱庭手机"),
            day_str=str(meta.get("day_str") or t_start.astimezone(tz).date().isoformat()),
            filename=str(meta.get("filename") or "audio.m4a"),
            drive_file_id=str(meta.get("drive_file_id") or ""),
            started_at=t_start,
            ended_at=t_end,
            flagged=bool(meta.get("flagged")),
        )

    if not files:
        return
    known_drive_ids = {
        str(m.get("drive_file_id")) for _, _, m in _iter_spool_entries(base, sealer) if m.get("drive_file_id")
    }
    known_drive_ids.update(
        r["drive_file_id"] for r in await conn.fetch("SELECT drive_file_id FROM voice_chunks WHERE drive_file_id <> ''")
    )
    known_drive_ids.update(
        r["drive_file_id"] for r in await conn.fetch("SELECT drive_file_id FROM voice_asr_jobs WHERE drive_file_id <> ''")
    )
    existing = await conn.fetch(
        "SELECT client_id, device, started_at FROM day_recordings WHERE device = ANY($1::text[]) AND started_at >= $2",
        list(RECORDING_DEVICES), now - timedelta(days=days + 1),
    )
    seen_ids = {r["client_id"] for r in existing}
    fanear_starts = [r["started_at"] for r in existing if r["device"] == "饭耳" and r["started_at"] is not None]
    hk_starts = [r["started_at"] for r in existing if r["device"] in HAKONIWA_DEVICES and r["started_at"] is not None]

    for day_str in sorted(files):
        for f in files[day_str]:
            fid = str(f["id"])
            cid = f"gdrive:{fid}"[:120]
            if fid in known_drive_ids or cid in seen_ids:
                continue
            start_at = parse_file_start(day_str, str(f.get("name") or ""), tz)
            if start_at is None:
                continue
            root = str(f.get("root") or "饭耳")
            same_source = hk_starts if root == "箱庭" else fanear_starts
            if any(abs((s - start_at).total_seconds()) <= FILE_TOLERANCE_S for s in same_source):
                continue
            await _upsert_asr_job(
                conn,
                chunk_id=cid,
                source="gdrive",
                device="箱庭手机" if root == "箱庭" else "饭耳",
                day_str=day_str,
                filename=str(f.get("name") or "audio.aac"),
                drive_file_id=fid,
                started_at=start_at,
                ended_at=start_at,
                flagged=False,
            )


async def _mark_job_unreadable(
    conn: asyncpg.Connection, sealer: Sealer, base: Path, job: Any, note: str,
) -> None:
    cid = str(job["chunk_id"])
    fid = str(job["drive_file_id"] or "") or f"spool:{cid}"
    await _record_unreadable(conn, cid, fid, note)
    await _mark_asr_job_terminal(conn, cid, "unreadable", error=note)
    mp, bp = _spool_paths(base, cid)
    meta = _load_spool_meta(mp, sealer)
    if meta is not None:
        meta["transcribe_state"] = "unreadable"
        meta["error"] = note[:300]
        try:
            _save_spool_meta(mp, sealer, meta)
        except OSError as exc:
            log.warning("spool meta %s unreadable not saved: %s", cid, exc)
        if meta.get("archived"):
            bp.unlink(missing_ok=True)
    elif str(job["source"]) == "gdrive":
        try:
            _save_spool_meta(mp, sealer, {
                "chunk_id": cid, "device": str(job["device"] or "饭耳"),
                "started_at": job["started_at"].isoformat(), "ended_at": job["started_at"].isoformat(),
                "day_str": str(job["day_str"] or ""), "filename": str(job["filename"] or ""),
                "flagged": False, "archived": True, "drive_file_id": fid,
                "transcribe_state": "unreadable", "error": note[:300], "from_gdrive_scan": True,
            })
        except OSError:
            pass


async def _sync_asr_jobs(
    conn: asyncpg.Connection, sealer: Sealer, settings: Settings, *,
    days: int, limit: int, engine: Any, http: httpx.AsyncClient, tz: ZoneInfo, now: datetime,
    token: str, files: dict[str, list[dict[str, Any]]],
) -> tuple[dict[str, int], dict[str, Any], dict[str, str]]:
    """统一异步转写状态机：1) 发现待办 2) 轮询收割在途单号 3) 投递新块（非阻塞、绝不重复提交、统一指数退避）。"""
    stats = {"transcribed": 0, "submitted": 0, "inflight": 0, "asr_error": 0, "deduped": 0, "unreadable": 0}
    asr_url = (settings.asr_url or "").strip()
    if not asr_url:
        return stats, {}, {}
    asr_key = settings.asr_key.get_secret_value().strip()
    base = spool_dir(settings)
    decoded_cache: dict[str, Any] = {}
    file_id_hint: dict[str, str] = {}
    file_by_id = {str(f["id"]): f for day_fs in files.values() for f in day_fs}

    await _discover_asr_jobs(conn, sealer, settings, days=days, tz=tz, now=now, files=files)

    # 1. 收割所有已在途（submitted）的转写任务
    inflight_rows = await conn.fetch(
        "SELECT * FROM voice_asr_jobs WHERE status = 'submitted' ORDER BY submitted_at ASC NULLS FIRST, started_at ASC"
    )
    for job in inflight_rows:
        cid = str(job["chunk_id"])
        jid = str(job["asr_job_id"] or "")
        if not jid:
            await _fail_asr_job(conn, cid, "缺少 ASR 任务号", now)
            stats["asr_error"] += 1
            continue
        try:
            st, res = await _poll_moss(http, asr_url, asr_key, jid)
        except (VoiceError, httpx.HTTPError) as exc:
            log.warning("poll asr job %s (%s) error: %s", jid, cid, str(exc)[:180])
            if job["submitted_at"] and (now - job["submitted_at"]).total_seconds() >= ASR_JOB_TTL_S:
                await _fail_asr_job(conn, cid, f"ASR 轮询持续失败：{str(exc)[:180]}", now)
                stats["asr_error"] += 1
            else:
                stats["inflight"] += 1
            continue
        if st == "running":
            if job["submitted_at"] and (now - job["submitted_at"]).total_seconds() >= ASR_JOB_TTL_S:
                log.warning("asr job %s (%s) exceeded TTL %.0fs, marking failed with backoff", jid, cid, ASR_JOB_TTL_S)
                await _fail_asr_job(conn, cid, "ASR 超过 35 分钟未完成", now)
                stats["asr_error"] += 1
            else:
                stats["inflight"] += 1
            continue
        if st in ("failed", "not_found"):
            log.warning("asr job %s (%s) %s: %s", jid, cid, st, str(res)[:180])
            await _fail_asr_job(conn, cid, str(res), now)
            stats["asr_error"] += 1
            continue
        # completed：立即落库
        t_start = job["started_at"]
        t_end = job["ended_at"] if job["ended_at"] and job["ended_at"] > t_start else t_start + timedelta(seconds=1)
        sentences = _segments_to_sentences(t_start, res)
        fid = str(job["drive_file_id"] or "")
        eff_fid = fid or (f"spool:{cid}" if job["source"] == "spool" else "")
        n_sent = await _persist_asr_chunk(
            conn, sealer, cid=cid, device=str(job["device"] or "箱庭手机"),
            t_start=t_start, t_end=t_end,
            day_str=str(job["day_str"] or t_start.astimezone(tz).date().isoformat()),
            flagged=bool(job["flagged"]), sentences=sentences, eff_fid=eff_fid,
            audio_seconds=max(1.0, (t_end - t_start).total_seconds()),
            clear_failure_fid=fid if job["source"] == "gdrive" else "",
        )
        await _mark_asr_job_terminal(conn, cid, "done")
        mp, bp = _spool_paths(base, cid)
        meta = _load_spool_meta(mp, sealer)
        if meta is not None:
            meta["transcribe_state"] = "done"
            try:
                _save_spool_meta(mp, sealer, meta)
            except OSError:
                pass
            if n_sent == 0 and meta.get("archived"):
                bp.unlink(missing_ok=True)
        if eff_fid:
            file_id_hint[cid] = eff_fid
        stats["transcribed"] += 1

    # 2. 投递待办（pending 或退避已到期的 failed）；遵守并发上限 ASR_MAX_INFLIGHT，不塞爆单卡 GPU 队列
    due_rows = await conn.fetch(
        """SELECT * FROM voice_asr_jobs
           WHERE status IN ('pending', 'failed')
             AND (retry_after IS NULL OR retry_after <= $1)
             AND started_at >= $2
           ORDER BY started_at ASC
           LIMIT $3""",
        now, now - timedelta(days=days + 1), max(1, limit),
    )
    for job in due_rows:
        if stats["inflight"] >= ASR_MAX_INFLIGHT:
            break
        cid = str(job["chunk_id"])
        fid = str(job["drive_file_id"] or "")
        if await conn.fetchval("SELECT status FROM voice_chunks WHERE chunk_id = $1", cid) == "unreadable":
            await _mark_asr_job_terminal(conn, cid, "unreadable")
            continue
        if await conn.fetchval("SELECT 1 FROM day_recordings WHERE client_id = $1", cid):
            await _mark_asr_job_terminal(conn, cid, "done")
            if fid:
                file_id_hint[cid] = fid
            continue
        mp, bp = _spool_paths(base, cid)
        meta = _load_spool_meta(mp, sealer)
        t_start = job["started_at"]
        t_end = job["ended_at"]
        try:
            if job["source"] == "spool":
                overlap = await _fanear_overlap(conn, t_start, t_end)
                if overlap >= FANEAR_DEDUP_OVERLAP and not job["flagged"]:
                    await _mark_asr_job_terminal(conn, cid, "deduped")
                    if meta is not None:
                        meta["transcribe_state"] = "deduped_with_fanear"
                        _save_spool_meta(mp, sealer, meta)
                        if meta.get("archived"):
                            bp.unlink(missing_ok=True)
                    stats["deduped"] += 1
                    continue
                raw = _load_spool_audio(bp, sealer)
                if raw is None and fid and token:
                    raw = await gdrive.download(http, token, fid)
                if not raw:
                    raise VoiceError("找不到待转写的录音内容")
            else:
                if not token or not fid:
                    continue
                f_info = file_by_id.get(fid)
                raw = await gdrive.download(http, token, fid, f_info.get("size") if f_info else None)

            wav = engine.decode(raw)
            dur_s = max(1.0, len(wav) / SR)
            if job["source"] == "gdrive" or t_end <= t_start:
                t_end = t_start + timedelta(seconds=dur_s)
                await conn.execute("UPDATE voice_asr_jobs SET ended_at = $2, updated_at = now() WHERE chunk_id = $1", cid, t_end)
            if job["source"] == "gdrive" and str(job["device"]) in HAKONIWA_DEVICES:
                overlap = await _fanear_overlap(conn, t_start, t_end)
                if overlap >= FANEAR_DEDUP_OVERLAP:
                    await _mark_asr_job_terminal(conn, cid, "deduped")
                    stats["deduped"] += 1
                    continue

            mode, res = await _submit_moss(http, asr_url, asr_key, str(job["filename"] or "audio.m4a"), raw)
            if mode == "submitted":
                await conn.execute(
                    """UPDATE voice_asr_jobs
                          SET status = 'submitted', asr_job_id = $2, submitted_at = $3,
                              retry_after = NULL, last_error = '', updated_at = now()
                        WHERE chunk_id = $1""",
                    cid, str(res), now,
                )
                stats["submitted"] += 1
                stats["inflight"] += 1
                continue

            # 同步直返 completed（例如测试或轻量段即时返回）
            sentences = _segments_to_sentences(t_start, res)
            eff_fid = fid or (f"spool:{cid}" if job["source"] == "spool" else "")
            n_sent = await _persist_asr_chunk(
                conn, sealer, cid=cid, device=str(job["device"] or "箱庭手机"),
                t_start=t_start, t_end=t_end,
                day_str=str(job["day_str"] or t_start.astimezone(tz).date().isoformat()),
                flagged=bool(job["flagged"]), sentences=sentences, eff_fid=eff_fid, audio_seconds=dur_s,
                clear_failure_fid=fid if job["source"] == "gdrive" else "",
            )
            await _mark_asr_job_terminal(conn, cid, "done")
            if meta is not None:
                meta["transcribe_state"] = "done"
                _save_spool_meta(mp, sealer, meta)
                if n_sent == 0 and meta.get("archived"):
                    bp.unlink(missing_ok=True)
            if n_sent > 0:
                decoded_cache[cid] = wav
            if eff_fid:
                file_id_hint[cid] = eff_fid
            stats["transcribed"] += 1
        except (gdrive.DriveError, VoiceError, httpx.HTTPError, domains.Invalid, OSError, ValueError) as exc:
            if _unreadable_audio(exc):
                note = f"{type(exc).__name__}: {exc}"
                log.warning("asr chunk %s unreadable, recorded and not retried: %s", cid, str(exc)[:200])
                await _mark_job_unreadable(conn, sealer, base, job, note)
                stats["unreadable"] += 1
            else:
                log.warning("asr chunk %s failed, backed off: %s", cid, str(exc)[:200])
                await _fail_asr_job(conn, cid, str(exc), now)
                stats["asr_error"] += 1
    return stats, decoded_cache, file_id_hint


async def sync(
    conn: asyncpg.Connection, sealer: Sealer, settings: Settings, *,
    days: int = 3, limit: int = 24, engine: Any = None, http: httpx.AsyncClient | None = None, now: datetime | None = None,
) -> dict[str, Any]:
    """把最近几天还没归档、没转写或还没算声纹的录音块处理掉：一次最多 limit 块。"""
    tz = ZoneInfo(settings.timezone or "Asia/Tokyo")
    now = now or datetime.now(timezone.utc)
    asr_enabled = bool((settings.asr_url or "").strip())
    base = spool_dir(settings)
    out: dict[str, Any] = {
        "archived": 0, "deduped": 0, "transcribed": 0, "submitted": 0, "inflight": 0, "asr_error": 0,
        "pending": 0, "done": 0, "missing": 0, "error": 0, "unreadable": 0, "self": 0, "nonspeech": 0, "other": 0,
    }

    async def _pending_rows() -> list[asyncpg.Record]:
        rows = await conn.fetch(
            """SELECT r.client_id, r.device, r.started_at,
                      (SELECT count(*) FROM recording_sentences s WHERE s.chunk_id = r.client_id) AS n_sent,
                      (SELECT count(*) FROM voice_marks m WHERE m.chunk_id = r.client_id) AS n_marks,
                      v.status, v.sentences, v.processed_at
               FROM day_recordings r LEFT JOIN voice_chunks v ON v.chunk_id = r.client_id
               WHERE r.device IN ('饭耳', '箱庭手表', '箱庭手机') AND r.started_at >= $1 ORDER BY r.started_at""",
            now - timedelta(days=days))
        return [r for r in rows if r["n_sent"] > 0 and (
            r["status"] is None
            or (r["status"] == "done" and (r["sentences"] != r["n_sent"] or r["n_marks"] == 0))
            # unreadable 不在这张名单里：输入无效的块记过错误就不再每小时重试。missing / error 仍是一小时后再试。
            or (r["status"] in ("missing", "error") and r["processed_at"] < now - timedelta(hours=1)))][:max(1, limit)]

    spool_entries = _iter_spool_entries(base, sealer) if sealer.ready else []
    has_unarchived_spool = any(not m.get("archived") and bp.is_file() for _, bp, m in spool_entries)
    if not asr_enabled and not has_unarchived_spool and not await _pending_rows():
        return out
    # 同一时刻只许一个同步在跑（定时任务和手动回填撞上时，后来的那个直接让开）
    if not await conn.fetchval("SELECT pg_try_advisory_lock(hashtext('hakoniwa.voice.sync'))"):
        return {**out, "skipped": "busy"}
    own_http = http is None
    http = http or httpx.AsyncClient(timeout=httpx.Timeout(60.0, connect=15.0))
    try:
        gd_st = await gdrive.status(conn)
        has_local_work = any(bp.is_file() for _, bp, _ in spool_entries)
        if gd_st["connected"] or not has_local_work:
            token = await gdrive.access_token(conn, sealer, http)
        else:
            token = ""
        if token and gd_st["writable"]:
            out["archived"] = await _flush_spool_archives(
                conn, sealer, settings, http=http, token=token, writable=True,
            )
        today_local = now.astimezone(tz).date()
        day_list = [(today_local - timedelta(days=i)).isoformat() for i in range(max(1, days))]
        files = await gdrive.list_recordings(http, token, sorted(day_list)) if token else {}

        def _ensure_engine() -> Any:
            nonlocal engine
            if engine is None:
                engine = Engine(Path(settings.voice_model_dir).expanduser())
            return engine

        class _LazyEngine:
            def decode(self, data: bytes) -> Any:
                return _ensure_engine().decode(data)

            def analyze(self, wav: Any, spans: list[tuple[float, float]]) -> Any:
                return _ensure_engine().analyze(wav, spans)

        lazy_eng = engine if engine is not None else _LazyEngine()
        decoded_cache: dict[str, Any] = {}
        file_id_hint: dict[str, str] = {}
        if asr_enabled:
            asr_stats, asr_cache, asr_fids = await _sync_asr_jobs(
                conn, sealer, settings, days=days, limit=limit, engine=lazy_eng, http=http, tz=tz, now=now, token=token, files=files,
            )
            decoded_cache.update(asr_cache)
            file_id_hint.update(asr_fids)
            out["transcribed"] = asr_stats["transcribed"]
            out["submitted"] = asr_stats["submitted"]
            out["inflight"] = asr_stats["inflight"]
            out["asr_error"] = asr_stats["asr_error"]
            out["deduped"] = asr_stats["deduped"]
            out["unreadable"] += asr_stats["unreadable"]
            out["error"] += asr_stats["asr_error"]

        todo = await _pending_rows()
        out["pending"] = len(todo)
        if not todo:
            return out
        day_of = {r["client_id"]: r["started_at"].astimezone(tz).date().isoformat() for r in todo}
        missing_days = sorted(set(day_of.values()) - set(files))
        if missing_days and token:
            files.update(await gdrive.list_recordings(http, token, missing_days))
        prints = await load_prints(conn, sealer)
        for r in todo:
            cid = r["client_id"]
            meta_p, bin_p = _spool_paths(base, cid)
            spool_meta = _load_spool_meta(meta_p, sealer) if sealer.ready else None
            fid = file_id_hint.get(cid) or (str(spool_meta.get("drive_file_id") or "") if spool_meta else "")
            f_obj: dict[str, Any] | None = None
            if not fid and spool_meta and bin_p.is_file():
                fid = f"spool:{cid}"
            if not fid:
                want_root = "箱庭" if r["device"] in HAKONIWA_DEVICES else "饭耳"
                day_files = files.get(day_of[cid], [])
                preferred = [x for x in day_files if (x.get("root") or "饭耳") == want_root]
                f_obj = match_file(r["started_at"], tz, preferred) or match_file(r["started_at"], tz, day_files)
                if f_obj is not None:
                    fid = str(f_obj["id"])
            if not fid:
                await _mark_chunk(conn, cid, "missing")
                out["missing"] += 1
                continue
            try:
                wav = decoded_cache.pop(cid, None)
                if wav is None:
                    if bin_p.is_file() and sealer.ready:
                        raw_local = _load_spool_audio(bin_p, sealer)
                        if raw_local:
                            wav = lazy_eng.decode(raw_local)
                    if wav is None:
                        if fid.startswith("spool:") or not token:
                            raise VoiceError("找不到这一块的录音文件")
                        wav = lazy_eng.decode(await gdrive.download(http, token, fid, f_obj.get("size") if f_obj else None))
                sents = await conn.fetch("SELECT seq, started_at, ended_at FROM recording_sentences WHERE chunk_id = $1 ORDER BY seq", cid)
                spans = [((s["started_at"] - r["started_at"]).total_seconds(), (s["ended_at"] - r["started_at"]).total_seconds())
                         if s["started_at"] and s["ended_at"] else (0.0, 0.0) for s in sents]
                got = lazy_eng.analyze(wav, spans)
                async with conn.transaction():
                    await conn.execute("DELETE FROM voice_embeddings WHERE chunk_id = $1", cid)
                    await conn.executemany(
                        "INSERT INTO voice_embeddings(chunk_id, seq, dur, speech_ratio, vec) VALUES ($1, $2, $3, $4, $5)",
                        [(cid, s["seq"], max(0.0, b - a), ratio, sealer.seal(pack(vec)) if vec is not None else "")
                         for s, (a, b), (vec, ratio) in zip(sents, spans, got)])
                    await _mark_chunk(conn, cid, "done", file_id=fid, sentences=len(sents), audio_seconds=len(wav) / SR)
                marks = await decide_chunk(conn, sealer, cid, prints)
                if spool_meta and spool_meta.get("archived"):
                    bin_p.unlink(missing_ok=True)
                out["done"] += 1
                for k, v in marks.items():
                    out[k] += v
            except (gdrive.DriveError, VoiceError, httpx.HTTPError, OSError, ValueError) as exc:
                # ValueError 留在这里：PyAV 19 的 InvalidDataError 是它的子类。别的 ValueError 仍算暂时失败。
                note = f"{type(exc).__name__}: {exc}"
                if _unreadable_audio(exc):
                    log.warning("voice chunk %s unreadable, recorded and not retried hourly: %s", cid, str(exc)[:200])
                    await _mark_chunk(conn, cid, "unreadable", file_id=fid, error=note)
                    out["unreadable"] += 1
                else:
                    log.warning("voice chunk %s failed: %s", cid, str(exc)[:200])
                    await _mark_chunk(conn, cid, "error", file_id=fid, error=note)
                    out["error"] += 1
        if out["done"]:
            out["new_voices"] = (await regroup(conn, sealer, now=now))["voices"]
    finally:
        await conn.execute("SELECT pg_advisory_unlock(hashtext('hakoniwa.voice.sync'))")
        if own_http:
            await http.aclose()
    return out


async def connector_status(
    conn: asyncpg.Connection, sealer: Sealer, settings: Settings, *, now: datetime | None = None,
) -> dict[str, Any]:
    """手机与手表自采录音健康度：今日及近 24h 段数、总时长、网盘归档段数、待归档缓冲段数及网盘可写标志。"""
    tz = ZoneInfo(settings.timezone or "Asia/Tokyo")
    now = now or datetime.now(tz)
    today_local = now.astimezone(tz).date()
    cutoff_24h = now - timedelta(hours=24)
    gd = await gdrive.status(conn)
    base = spool_dir(settings)
    spool_entries = _iter_spool_entries(base, sealer) if sealer.ready else []

    items: dict[str, dict[str, Any]] = {}
    spool_pending_chunks = 0
    for _, bin_p, meta in spool_entries:
        if not meta.get("archived") and bin_p.is_file():
            spool_pending_chunks += 1
        if meta.get("from_gdrive_scan") or meta.get("device") not in HAKONIWA_DEVICES:
            continue
        try:
            t_start = daylog._ts(meta.get("started_at"), "started_at")
            t_end = daylog._ts(meta.get("ended_at"), "ended_at")
        except domains.Invalid:
            continue
        if t_start is None or t_end is None:
            continue
        items[str(meta["chunk_id"])] = {
            "started_at": t_start,
            "ended_at": t_end,
            "archived": bool(meta.get("archived")),
        }

    db_rows = await conn.fetch(
        """SELECT r.client_id, r.started_at, r.ended_at, coalesce(v.drive_file_id, '') AS drive_file_id
           FROM day_recordings r LEFT JOIN voice_chunks v ON v.chunk_id = r.client_id
           WHERE r.device = ANY($1::text[]) AND r.started_at >= $2""",
        list(HAKONIWA_DEVICES), now - timedelta(days=2),
    )
    for r in db_rows:
        cid = str(r["client_id"])
        fid = str(r["drive_file_id"] or "")
        arch = bool(fid and not fid.startswith("spool:"))
        if cid in items:
            items[cid]["archived"] = items[cid]["archived"] or arch
        elif r["started_at"] is not None and r["ended_at"] is not None:
            items[cid] = {"started_at": r["started_at"], "ended_at": r["ended_at"], "archived": arch}

    today_items = [x for x in items.values() if x["started_at"].astimezone(tz).date() == today_local]
    h24_items = [x for x in items.values() if x["started_at"] >= cutoff_24h]
    return {
        "ok": True,
        "sampled_at": now.isoformat(),
        "today": today_local.isoformat(),
        "writable": bool(gd["writable"]),
        "gdrive": gd,
        "today_chunks": len(today_items),
        "today_seconds": round(sum(max(0.0, (x["ended_at"] - x["started_at"]).total_seconds()) for x in today_items), 1),
        "today_archived_chunks": sum(1 for x in today_items if x["archived"]),
        "last_24h_chunks": len(h24_items),
        "last_24h_seconds": round(sum(max(0.0, (x["ended_at"] - x["started_at"]).total_seconds()) for x in h24_items), 1),
        "last_24h_archived_chunks": sum(1 for x in h24_items if x["archived"]),
        "archived_chunks": sum(1 for x in items.values() if x["archived"]),
        "spool_pending_chunks": spool_pending_chunks,
    }


async def pipeline_status(
    conn: asyncpg.Connection,
    settings: Settings,
    on_d: Any,
    now: datetime,
    *,
    settle_minutes: int = 20,
) -> dict[str, Any]:
    """复盘页顶部轻量状态：实时统计选中日及近 2 天转写队列与待自动整理场次（规范 1 唯一出处）。"""
    tz = ZoneInfo(settings.timezone or "Asia/Tokyo")
    day_str = on_d.isoformat() if hasattr(on_d, "isoformat") else str(on_d)
    asr_active = asr_pending = asr_failed = 0
    try:
        rows = await conn.fetch(
            """SELECT status, count(*) AS n
                 FROM voice_asr_jobs
                WHERE status IN ('pending', 'submitted', 'failed')
                  AND (day_str = $1 OR started_at >= $2)
                GROUP BY status""",
            day_str,
            now - timedelta(days=2),
        )
        counts = {str(r["status"]): int(r["n"]) for r in rows}
        asr_active = counts.get("submitted", 0)
        asr_pending = counts.get("pending", 0)
        asr_failed = counts.get("failed", 0)
    except asyncpg.UndefinedTableError:
        pass
    pending_org = int(await conn.fetchval(
        """SELECT count(*) FROM recording_sessions
            WHERE on_date = $1 AND session_kind <> 'noise'
              AND ended_at <= $2 AND (clean_sealed IS NULL OR clean_sealed = '')""",
        on_d,
        now - timedelta(minutes=settle_minutes),
    ) or 0)
    return {
        "asr_active": asr_active,
        "asr_pending": asr_pending,
        "asr_failed": asr_failed,
        "pending_organize": pending_org,
        "sampled_at": now.astimezone(tz).isoformat(),
    }


async def status(conn: asyncpg.Connection) -> dict[str, Any]:
    return {
        "chunks": {r["status"]: r["n"] for r in await conn.fetch("SELECT status, count(*) n FROM voice_chunks GROUP BY 1")},
        "marks": {r["kind"]: r["n"] for r in await conn.fetch("SELECT kind, count(*) n FROM voice_marks GROUP BY 1")},
        "voiceprints": {r["kind"]: r["n"] for r in await conn.fetch("SELECT kind, count(*) n FROM voiceprints GROUP BY 1")},
        "pending": await pending_count(conn),
        "last": str(await conn.fetchval("SELECT max(processed_at) FROM voice_chunks") or ""),
    }

