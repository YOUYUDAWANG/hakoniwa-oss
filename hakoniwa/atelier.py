"""画桌：用 GPT 生图的工作台（2026-11-16）。

设计约定：「我感觉这个生图工作台也很适合集成到我的箱庭里面来 只不过我用的是gpt」（指 NovelAI Prompt Studio）。
计划 docs/archive/atelier-20261116.md；计划末尾四件事用户答「都按建议」（年轮 ref）：叫画桌；他亲手点的不限量，
只显示今天画了几张；虹夏的画并进来；验收后进顶栏。

以下是 agent 定的做法，可以改：
- 一个作品是一棵版本树。改了提示词就在当前版本下新建一版；从旧版本出发就是在旧版本下新建一个孩子，自然分叉。
  画过图、排过队的版本不再改；还没画过的草稿可以原地改。
- 提示词按段写（主体 / 场景 / 画风 / 光影镜头 / 不要），拼成一段交给 gpt-image。不用 tag 和权重。
- 每一版存一句「相对父版本改了什么」，版本栏直接用。
- 生成排队，同时最多画 PARALLEL 张（2026-11-16 需求：「画画可以并行来画」；之前是 agent 定的一次画一张）。
  几个画手各自用 FOR UPDATE SKIP LOCKED 取活，不会两个画同一张。队列在库里，进程重启后接着处理尚未发出的任务；
  「在画」超过 RUNNING_LIMIT、「排队」超过 QUEUED_LIMIT 记成失败，按钮还给用户（规范 2：非终态都有期限）。
  没有常驻循环：有活时起一个任务把队列画空就退出。
- 调网关只经 space_wallpaper.py（规范 8），用途 image.atelier，记进 model_calls。
- 提示词、标题、改动摘要加密；图不加密。原图最多 ORIGINAL_MAX，另存一张 WebP 缩略图。
"""

from __future__ import annotations

import asyncio
import io
import json
import logging
import os
from pathlib import Path
import random
import re
from typing import Any

import asyncpg
import httpx
from PIL import Image, ImageChops, ImageEnhance, ImageFilter, UnidentifiedImageError
from starlette.requests import Request
from starlette.responses import Response
from starlette.routing import Route

from . import apns, blobstore, clock, domain_registry, gallery_runtime_adapter, http_core, space_wallpaper, viewer, wish_radar

from .auth import Principal
from .seal import SealError, Sealer, sealed_bytes_size

log = logging.getLogger(__name__)

SEGMENTS = ("subject", "scene", "style", "light", "avoid")
SEGMENT_LABELS = {"subject": "主体", "scene": "场景", "style": "画风", "light": "光影镜头", "avoid": "不要"}
# 对齐 OpenAI GPT-Image-2 官方手册顺序：先锁整幅画风与媒材 → 场景空间 → 主体与动作 → 光影镜头 → 约束项，防止参考图赛璐珞画风抢占头部渲染。
PROMPT_ORDER = ("style", "scene", "subject", "light", "avoid")
_PROMPT_PREFIX = {"style": "Style: ", "scene": "Scene: ", "subject": "", "light": "Lighting & camera: ", "avoid": "Avoid: "}
SIZES = {"1536x1024": "横", "852x1846": "手机竖", "1024x1824": "修长竖", "1024x1536": "竖", "1024x1024": "方", "auto": "自动"}
_UPSTREAM_PORTRAIT_FALLBACK_SIZES = frozenset({"852x1846", "1024x1824"})
QUALITIES = {"low": "低", "medium": "中", "high": "高", "auto": "自动"}
DEFAULT_PARAMS = {"size": "1536x1024", "quality": "high", "n": 1}
MAX_N = 4
MAX_INPUT_IMAGES = 16         # 底图 + 参考图（对齐 GPT Image 官方 16 张上限）
SEGMENT_MAX = 2000
TITLE_MAX = 80
ORIGINAL_MAX = 12 * 1024 * 1024
MAX_PIXELS = 40_000_000
THUMB_EDGE = 640
RUNNING_LIMIT = 300           # 秒：一张画超过 5 分钟没回来算失败
PARALLEL = 6                  # 同时画几张（2026-11-16 用户「画画可以并行来画」；2026-12-11 提至 6 避免连点两批互相堵槽位）
AWAITING_LIMIT = 7 * 86400    # 秒：别的 agent 起草的，一周没点就作废
AGENT_WAIT = 240.0            # 秒：虹夏调工具画图时最多等这么久
NIJIKA = "nijika"             # 她建的作品 author 写这个（按钥匙名分不清是不是她）
QUEUED_LIMIT = 1800           # 秒：排了 30 分钟还没轮到算失败
GATEWAY_TIMEOUT = 240.0
LIST_MAX = 100
PURPOSE = "image.atelier"
OPEN_STATES = ("queued", "running")
STATIC_DIR = Path(__file__).resolve().parent / "static"
_STATIC_WALL_EXTS = frozenset({".webp", ".jpg", ".jpeg", ".png", ".gif", ".avif"})


def list_present_static_wallpapers(static_root: Path | None = None) -> list[str]:
    """枚举当前磁盘 static/ 下实际可读的静态图片路径（followlinks=True 兼容 OCI 资产目录软链，忽略无权限挂载点）。"""
    root = (static_root or STATIC_DIR).resolve()
    if not root.is_dir():
        return []
    out: list[str] = []
    seen_dirs: set[tuple[int, int]] = set()
    for dirpath, dirnames, filenames in os.walk(root, followlinks=True, onerror=lambda _: None):
        try:
            st = os.stat(dirpath)
            ident = (st.st_dev, st.st_ino)
            if ident in seen_dirs:
                dirnames[:] = []
                continue
            seen_dirs.add(ident)
        except OSError:
            dirnames[:] = []
            continue
        dirnames[:] = [d for d in dirnames if d != "vendor" and not d.startswith(".")]
        rel_dir = Path(dirpath).relative_to(root)
        for fn in filenames:
            if Path(fn).suffix.lower() not in _STATIC_WALL_EXTS:
                continue
            full = Path(dirpath) / fn
            try:
                if not full.is_file() or not os.access(full, os.R_OK):
                    continue
            except OSError:
                continue
            rel_posix = (rel_dir / fn).as_posix() if rel_dir.parts else fn
            out.append(f"/static/{rel_posix}")
    out.sort()
    return out

# 网上的图（2026-11-16 需求：「修复一下这个对话无法导入外部图片的 它找的图片没法用于生图的这个bug」）。以下是 agent 定的做法：
# 只下公网 https/http，每一跳都按 wish_radar 的规矩查一遍不是内网；最多跟 3 次跳转、20 秒、ORIGINAL_MAX 字节。
FETCH_TIMEOUT = 20.0
FETCH_REDIRECTS = 3
_FETCH_UA = "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0 Safari/537.36"
_fetch_transport: httpx.AsyncBaseTransport | None = None   # 测试换成假的


class AtelierError(ValueError):
    def __init__(self, detail: str, status: int = 400):
        super().__init__(detail)
        self.status = status


# ---------- 提示词、参数、引用 ----------

def normalize_segments(raw: Any) -> dict[str, str]:
    bag = raw if isinstance(raw, dict) else {}
    return {k: str(bag.get(k) or "").strip()[:SEGMENT_MAX] for k in SEGMENTS}


POSTPROCESSES = ("", "film", "cool_film")
INPUT_FIDELITIES = ("", "high", "low")
REF_CROPS = ("", "head")


def normalize_params(raw: Any, base: dict[str, Any] | None = None) -> dict[str, Any]:
    bag = raw if isinstance(raw, dict) else {}
    out = dict(DEFAULT_PARAMS) | {k: v for k, v in (base or {}).items() if k in DEFAULT_PARAMS}
    size = str(bag.get("size") or out["size"]).strip()
    quality = str(bag.get("quality") or out["quality"]).strip()
    if size not in SIZES:
        raise AtelierError(f"尺寸只能是 {'、'.join(SIZES)}")
    if quality not in QUALITIES:
        raise AtelierError(f"质量只能是 {'、'.join(QUALITIES)}")
    try:
        n = int(bag.get("n") if bag.get("n") is not None else out["n"])
    except (TypeError, ValueError):
        raise AtelierError("张数要是数字")
    if not 1 <= n <= MAX_N:
        raise AtelierError(f"一次画 1 到 {MAX_N} 张")
    post = str(bag.get("postprocess") if "postprocess" in bag else (base or {}).get("postprocess") or "").strip()
    if post not in POSTPROCESSES:
        raise AtelierError("不支持的后处理类型")
    res: dict[str, Any] = {"size": size, "quality": quality, "n": n}
    if post:
        res["postprocess"] = post
    style_key = str(bag.get("style_key") if "style_key" in bag else (base or {}).get("style_key") or "").strip().lower()[:32]
    if style_key:
        res["style_key"] = style_key
    if bag.get("idea_cast"):
        hooks = domain_registry.get_atelier_song_art_hooks()
        norm_fn = hooks.normalize_idea_cast_fn if hooks else None
        if norm_fn is not None:
            try:
                res["idea_cast"] = norm_fn(bag["idea_cast"])
            except ValueError as exc:
                raise AtelierError(str(exc)) from exc
    raw_repair = bag.get("repair_of") if "repair_of" in bag else (base or {}).get("repair_of")
    if isinstance(raw_repair, int) and not isinstance(raw_repair, bool) and raw_repair > 0:
        res["repair_of"] = raw_repair
    fid = str(bag.get("input_fidelity") if "input_fidelity" in bag else (base or {}).get("input_fidelity") or "").strip().lower()
    if fid not in INPUT_FIDELITIES:
        raise AtelierError("不支持的参考图保真度")
    if fid:
        res["input_fidelity"] = fid
    rcrop = str(bag.get("ref_crop") if "ref_crop" in bag else (base or {}).get("ref_crop") or "").strip().lower()
    if rcrop not in REF_CROPS:
        raise AtelierError("不支持的参考图裁切模式")
    if rcrop:
        res["ref_crop"] = rcrop
    return res


def crop_head_portrait_ref(raw_bytes: bytes, mime: str = "image/png") -> tuple[bytes, str]:
    """智能弱参考换装时，将干净白底/透明底竖版立绘裁为头肩五官肖像（保留光环/呆毛/兽耳/脸与发型，去除下半身原版裙装与站桩双腿）。
    若输入本身是极小测试桩图、横幅图、方形图或带不透明复杂背景的卡片，原样返回不硬裁。"""
    try:
        with Image.open(io.BytesIO(raw_bytes)) as src:
            w, h = src.size
            if max(w, h) < 128 or h <= int(w * 1.15):
                return raw_bytes, mime
            im = src.convert("RGBA")
    except Exception:  # noqa: BLE001
        return raw_bytes, mime
    has_alpha = im.getchannel("A").getextrema()[0] < 250
    bg = Image.new("RGBA", (w, h), (255, 255, 255, 255))
    comp = Image.alpha_composite(bg, im).convert("RGB")
    corners = (comp.getpixel((2, 2)), comp.getpixel((w - 3, 2)), comp.getpixel((2, max(2, h // 3))))
    if not (has_alpha or all(min(px) >= 242 for px in corners)):
        return raw_bytes, mime
    mask = comp.convert("L").point(lambda p: 255 if p < 246 else 0)
    bbox = mask.getbbox()
    if not bbox:
        return raw_bytes, mime
    x0, y0, x1, y1 = bbox
    ch = y1 - y0
    if ch < 120:
        return raw_bytes, mime
    keep_frac = 0.48 if y1 >= h - 6 else 0.29
    head_y1 = min(h, y0 + int(ch * keep_frac))
    band_bb = mask.crop((0, y0, w, head_y1)).getbbox()
    hx0 = band_bb[0] if band_bb else x0
    hx1 = band_bb[2] if band_bb else x1
    pad = max(12, int((head_y1 - y0) * 0.10))
    crop = comp.crop((max(0, hx0 - pad), max(0, y0 - pad), min(w, hx1 + pad), head_y1))
    canvas = Image.new("RGB", (768, 768), (255, 255, 255))
    scale = min(480 / max(1, crop.width), 480 / max(1, crop.height))
    nw, nh = max(1, int(crop.width * scale)), max(1, int(crop.height * scale))
    canvas.paste(crop.resize((nw, nh), Image.Resampling.LANCZOS), ((768 - nw) // 2, (768 - nh) // 2))
    buf = io.BytesIO()
    canvas.save(buf, format="PNG")
    return buf.getvalue(), "image/png"


def normalize_refs(raw: Any) -> list[dict[str, Any]]:
    """[{image_id, role}]：底图最多一张，蒙版最多一张且要有底图，底图加参考图最多 MAX_INPUT_IMAGES 张。"""
    out: list[dict[str, Any]] = []
    for item in raw if isinstance(raw, list) else []:
        if not isinstance(item, dict):
            continue
        role = str(item.get("role") or "").strip()
        try:
            image_id = int(item.get("image_id"))
        except (TypeError, ValueError):
            raise AtelierError("引用的图要写编号")
        if role not in ("base", "ref", "mask"):
            raise AtelierError("引用的图只能是底图（base）、参考图（ref）或蒙版（mask）")
        out.append({"image_id": image_id, "role": role})
    roles = [r["role"] for r in out]
    if roles.count("base") > 1 or roles.count("mask") > 1:
        raise AtelierError("底图和蒙版各最多一张")
    if "mask" in roles and "base" not in roles:
        raise AtelierError("局部重绘要先有底图")
    if roles.count("base") + roles.count("ref") > MAX_INPUT_IMAGES:
        raise AtelierError(f"底图加参考图最多 {MAX_INPUT_IMAGES} 张")
    return out


def compose_prompt(segments: dict[str, str]) -> str:
    parts = [_PROMPT_PREFIX[k] + segments[k] for k in PROMPT_ORDER if segments.get(k)]
    return "\n\n".join(parts)


# 随机池：段落里写 {雨天|晴天|雪天}，每张图各抽一个（照 NovelAI Prompt Studio 的随机池）。只认里面带 | 的花括号。
_POOL_RE = re.compile(r"\{([^{}|]*(?:\|[^{}|]*)+)\}")


def _plain(text: str) -> str:
    """起名用：{雨天|晴天} 换成第一个选项。"""
    return _POOL_RE.sub(lambda m: m.group(1).split("|")[0].strip(), text or "")


def has_pool(segments: dict[str, str]) -> bool:
    return any(_POOL_RE.search(segments.get(k) or "") for k in SEGMENTS)


def roll_segments(segments: dict[str, str], rng: random.Random | None = None) -> tuple[dict[str, str], list[dict[str, str]]]:
    """把每个 {a|b|c} 换成随机抽到的一个；返回（抽完的段落，抽到了什么）。空选项（{雨天|}）表示可以什么都不加。"""
    pick = rng or random.SystemRandom()
    picks: list[dict[str, str]] = []
    out: dict[str, str] = {}
    for k in SEGMENTS:
        def sub(m: re.Match[str], key: str = k) -> str:
            options = [o.strip() for o in m.group(1).split("|")]
            chosen = pick.choice(options)
            picks.append({"segment": key, "label": SEGMENT_LABELS[key], "chosen": chosen, "from": m.group(0)})
            return chosen
        text = _POOL_RE.sub(sub, segments.get(k) or "")
        out[k] = re.sub(r"[ \t]*[，,][ \t]*([，,]|$)", r"\1", text).strip(" ，,")   # 抽到空选项时别留下孤零零的逗号
    return out, picks


def _brief(text: str, limit: int = 24) -> str:
    one = " ".join(text.split())
    return one if len(one) <= limit else one[: limit - 1] + "…"


def describe_change(parent: dict[str, Any] | None, segments: dict[str, str], params: dict[str, Any], refs: list[dict[str, Any]]) -> str:
    """相对父版本改了什么，一句给人看的话。根版本是「第一版」。"""
    if parent is None:
        return "第一版"
    bits: list[str] = []
    old_seg = parent.get("segments") or {}
    for k in SEGMENTS:
        before, after = (old_seg.get(k) or "").strip(), (segments.get(k) or "").strip()
        if before == after:
            continue
        label = SEGMENT_LABELS[k]
        if not before:
            bits.append(f"加了{label}：{_brief(after)}")
        elif not after:
            bits.append(f"去掉{label}")
        else:
            bits.append(f"{label} → {_brief(after)}")
    old_params = parent.get("params") or {}
    if old_params.get("size") != params.get("size"):
        bits.append(f"尺寸 {SIZES.get(old_params.get('size'), '?')}→{SIZES.get(params.get('size'), '?')}")
    if old_params.get("quality") != params.get("quality"):
        bits.append(f"质量 {QUALITIES.get(old_params.get('quality'), '?')}→{QUALITIES.get(params.get('quality'), '?')}")
    old_refs = {(r["role"], r["image_id"]) for r in parent.get("refs") or []}
    new_refs = {(r["role"], r["image_id"]) for r in refs}
    if old_refs != new_refs:
        roles_new = {role for role, _ in new_refs - old_refs}
        roles_gone = {role for role, _ in old_refs - new_refs}
        if "mask" in roles_new:
            bits.append("涂了要重画的地方")
        if "base" in roles_new:
            bits.append("换了底图" if "base" in roles_gone else "拿一张图当底")
        if "ref" in roles_new:
            bits.append("加了参考图")
        if roles_gone - roles_new:
            bits.append("去掉了" + "、".join({"base": "底图", "ref": "参考图", "mask": "蒙版"}[r] for r in sorted(roles_gone - roles_new)))
    return "；".join(bits) or "没改，再画一次"


# ---------- 图 ----------

def _flipped(size: str, raw: bytes) -> bool:
    """要横图却回了竖图或方图（或要竖图却回了横图或方图）。方图请求、auto、读不出尺寸都不算。"""
    m = re.fullmatch(r"(\d+)x(\d+)", str(size or ""))
    if not m or m.group(1) == m.group(2):
        return False
    try:
        with Image.open(io.BytesIO(raw)) as im:
            w, h = im.size
    except (UnidentifiedImageError, OSError, ValueError):
        return False
    if w <= 0 or h <= 0:
        return False
    if max(w, h) >= 64 and 0.92 <= (w / float(h)) <= 1.08:
        return True
    return (int(m.group(1)) > int(m.group(2))) != (w > h) and w != h


def _fit_narrow_portrait(size: str, raw: bytes) -> bytes:
    """请求手机全屏窄竖图（如 852x1846）而上游退回较宽竖图（如 2:3）时，按目标画幅等比居中裁切宽度，绝不拉伸。"""
    if size not in _UPSTREAM_PORTRAIT_FALLBACK_SIZES:
        return raw
    m = re.fullmatch(r"(\d+)x(\d+)", str(size))
    if not m:
        return raw
    req_ratio = int(m.group(1)) / float(m.group(2))
    try:
        with Image.open(io.BytesIO(raw)) as im:
            w, h = im.size
            if w <= 0 or h <= 0 or h <= w:
                return raw
            actual_ratio = w / float(h)
            if actual_ratio <= req_ratio * 1.15:
                return raw
            target_w = max(1, min(w, int(round(h * req_ratio))))
            left = (w - target_w) // 2
            cropped = im.crop((left, 0, left + target_w, h))
            fmt = (im.format or "PNG").upper()
            out = io.BytesIO()
            if fmt == "JPEG":
                cropped.convert("RGB").save(out, format="JPEG", quality=93)
            elif fmt == "WEBP":
                cropped.save(out, format="WEBP", quality=92)
            else:
                cropped.save(out, format="PNG")
            return out.getvalue()
    except (UnidentifiedImageError, OSError, ValueError):
        return raw


def inspect_image(raw: bytes) -> tuple[str, int, int]:
    if not raw:
        raise AtelierError("需要一张 jpg、png 或 webp")
    if len(raw) > ORIGINAL_MAX:
        raise AtelierError(f"图片要在 {ORIGINAL_MAX // (1024 * 1024)}MB 以内", status=413)
    mime = space_wallpaper.sniff_image(raw)
    if mime is None:
        raise AtelierError("只接受 jpg、png、webp")
    try:
        with Image.open(io.BytesIO(raw)) as im:
            width, height = im.size
            if width < 1 or height < 1 or width * height > MAX_PIXELS:
                raise AtelierError("这张图的尺寸不合适")
            im.verify()
    except AtelierError:
        raise
    except (UnidentifiedImageError, Image.DecompressionBombError, OSError, ValueError) as exc:
        raise AtelierError("这张图读不出来") from exc
    return mime, width, height


def apply_nostalgic_paper_film_pass(raw: bytes) -> bytes:
    """胶片水彩专属三步暗房后处理（年轮 ref / 产物记录）：
    1) 微反差锐化保住五官与眼神清晰度；
    2) 高光柔光漫射（Halation 记忆朦胧感）；
    3) 双尺度 35mm 银盐胶片与水彩纸颗粒（粗颗粒 sigma=14 + 细颗粒 sigma=10）。"""
    with Image.open(io.BytesIO(raw)) as src:
        src.load()
        im = src.convert("RGB")
    w, h = im.size
    im_base = im.filter(ImageFilter.UnsharpMask(radius=1.1, percent=50, threshold=2))
    blur = im_base.filter(ImageFilter.GaussianBlur(radius=15))
    bloom = ImageEnhance.Brightness(blur).enhance(0.23)
    bloom = ImageEnhance.Color(bloom).enhance(1.14)
    im_bloomed = ImageChops.screen(im_base, bloom)
    im_mid = Image.blend(im_base, im_bloomed, alpha=0.24)

    gw, gh = max(1, w // 2), max(1, h // 2)
    grain_coarse = Image.effect_noise((gw, gh), 14).resize((w, h), Image.Resampling.BILINEAR)
    grain_fine = Image.effect_noise((w, h), 10)
    grain_l = Image.blend(grain_coarse, grain_fine, alpha=0.55)
    grain_rgb = Image.merge("RGB", (grain_l, grain_l, grain_l))
    out = Image.blend(im_mid, ImageChops.overlay(im_mid, grain_rgb), alpha=0.27)

    buf = io.BytesIO()
    out.save(buf, format="PNG", compress_level=6)
    return buf.getvalue()


def apply_cool_paper_film_pass(raw: bytes) -> bytes:
    """清冽青蓝/夜色胶片水彩暗房后处理（Fujifilm Pro 400H / CineStill 冷调银盐与纸纹颗粒，告别单一暖黄滤镜）："""
    with Image.open(io.BytesIO(raw)) as src:
        src.load()
        im = src.convert("RGB")
    w, h = im.size
    im_base = im.filter(ImageFilter.UnsharpMask(radius=1.1, percent=50, threshold=2))
    blur = im_base.filter(ImageFilter.GaussianBlur(radius=14))
    bloom = ImageEnhance.Brightness(blur).enhance(0.20)
    bloom = ImageEnhance.Color(bloom).enhance(0.95)
    im_bloomed = ImageChops.screen(im_base, bloom)
    im_mid = Image.blend(im_base, im_bloomed, alpha=0.20)

    gw, gh = max(1, w // 2), max(1, h // 2)
    grain_coarse = Image.effect_noise((gw, gh), 13).resize((w, h), Image.Resampling.BILINEAR)
    grain_fine = Image.effect_noise((w, h), 9)
    grain_l = Image.blend(grain_coarse, grain_fine, alpha=0.55)
    grain_rgb = Image.merge("RGB", (grain_l, grain_l, grain_l))
    out = Image.blend(im_mid, ImageChops.overlay(im_mid, grain_rgb), alpha=0.25)

    buf = io.BytesIO()
    out.save(buf, format="PNG", compress_level=6)
    return buf.getvalue()


def make_thumb(raw: bytes) -> bytes:
    with Image.open(io.BytesIO(raw)) as im:
        im.load()
        has_alpha = im.mode in ("RGBA", "LA") or (im.mode == "P" and "transparency" in im.info)
        work = im.convert("RGBA" if has_alpha else "RGB")
    work.thumbnail((THUMB_EDGE, THUMB_EDGE))
    buf = io.BytesIO()
    work.save(buf, format="WEBP", quality=82, method=4)
    return buf.getvalue()


def image_url(image_id: int, thumb: bool = False) -> str:
    return f"/api/atelier/images/{int(image_id)}/image" + ("?thumb=1" if thumb else "")


async def store_image(conn: asyncpg.Connection, raw: bytes, *, actor: str, role: str = "upload", version_id: int | None = None,
                      model: str = "", sent_size: str = "", elapsed_ms: int | None = None, usage: dict[str, Any] | None = None,
                      prompt: str = "", picks: list[dict[str, str]] | None = None, sealer: Sealer | None = None,
                      blob_dir: str | None = None) -> dict[str, Any]:
    mime, width, height = inspect_image(raw)
    try:
        thumb = make_thumb(raw)
    except Exception:  # noqa: BLE001 — 缩略图做不出来不挡存原图，列表里退回原图
        thumb = None
    eff_blob_dir = blob_dir if blob_dir is not None else getattr(getattr(http_core.state, "settings", None), "blob_dir", None)
    bkey: str | None = None
    tkey: str | None = None
    img_col: bytes | None = raw
    thumb_col: bytes | None = thumb
    if sealer is not None and sealer.ready:
        bkey = await blobstore.put_async(raw, "atelier_images", sealer=sealer, blob_dir=eff_blob_dir)
        img_col = None
        if thumb:
            tkey = await blobstore.put_async(thumb, "atelier_thumbs", sealer=sealer, blob_dir=eff_blob_dir)
            thumb_col = None
    row = await conn.fetchrow(
        """INSERT INTO atelier_images (version_id, role, content_type, image, thumb, blob_key, thumb_blob_key, width, height, nbytes, model, sent_size, elapsed_ms, usage,
                                       created_by, prompt, picks)
           VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12, $13, $14::jsonb, $15, $16, $17)
           RETURNING id, version_id, role, width, height, nbytes, model, elapsed_ms, starred_at, created_at, picks""",
        version_id, role, mime, img_col, thumb_col, bkey, tkey, width, height, len(raw), model, sent_size, elapsed_ms,
        json.dumps(usage) if usage else None, actor[:200],
        sealer.seal(prompt) if sealer and prompt else "",
        sealer.seal(json.dumps(picks, ensure_ascii=False)) if sealer and picks else "",
    )
    return _image_out(row, sealer)


def _image_out(row: Any, sealer: Sealer | None = None) -> dict[str, Any]:
    picks: list[Any] = []
    stored = row["picks"] if "picks" in row.keys() else ""
    if sealer and stored:
        picks = _open_json(sealer, stored, [])
    return {
        "picks": picks,
        "id": int(row["id"]),
        "url": image_url(row["id"]),
        "thumb_url": image_url(row["id"], thumb=True),
        "width": int(row["width"] or 0),
        "height": int(row["height"] or 0),
        "bytes": int(row["nbytes"] or 0),
        "model": row["model"] or "",
        "elapsed_ms": row["elapsed_ms"],
        "starred": row["starred_at"] is not None,
        "created_at": row["created_at"].isoformat(),
    }


async def _fetch_gphotos_bytes(conn: asyncpg.Connection | None, gallery_media_id: int, state: Any) -> tuple[bytes, str] | None:
    """原图已迁至 Google Photos 时，经 gallery_runtime_adapter 取回。conn 为 None 时按需短借连接，外网回源不占连接池。"""
    if state is None or not gallery_media_id:
        return None
    return await gallery_runtime_adapter.fetch_media_bytes(conn, int(gallery_media_id), st=state)


async def local_original(row, *, sealer: Sealer | None, blob_dir) -> bytes | None:
    """打开和追问核对同一份本地原图；缺失才可回退，损坏不能拿缩略图或旧版顶替。"""
    try:
        size = row["nbytes"]
        if row["blob_key"] and size:
            try:
                stored = blobstore.size(row["blob_key"], "atelier_images", blob_dir=blob_dir)
            except FileNotFoundError:
                pass  # 仍允许旧列回退；只有缺失可以回退。
            else:
                if stored not in (size, sealed_bytes_size(size)):
                    raise blobstore.BlobCorruptError("原图密封长度不符")
        data = await blobstore.read_or_fallback(
            row["blob_key"], row["image"], "atelier_images",
            sealer=sealer, blob_dir=blob_dir, verify_fallback=True,
        )
        if data is not None and (not data or (size and len(data) != size)):
            raise blobstore.BlobCorruptError("原图长度不符")
        return data
    except (blobstore.BlobError, SealError, OSError, ValueError) as exc:
        raise blobstore.BlobError("原图暂时无法读取，请稍后重试") from exc


async def image_bytes(
    conn: asyncpg.Connection,
    image_id: int,
    thumb: bool = False,
    *,
    state: Any = None,
    sealer: Sealer | None = None,
    blob_dir: str | None = None,
) -> tuple[bytes, str] | None:
    row = await conn.fetchrow(
        "SELECT image, thumb, blob_key, thumb_blob_key, content_type, gallery_media_id FROM atelier_images WHERE id = $1",
        int(image_id),
    )
    if row is None:
        return None
    eff_sealer = sealer or getattr(state, "sealer", None)
    eff_blob_dir = blob_dir or getattr(getattr(state, "settings", None), "blob_dir", None)
    if thumb:
        tbytes = await blobstore.read_or_fallback(
            row["thumb_blob_key"], row["thumb"], "atelier_thumbs", sealer=eff_sealer, blob_dir=eff_blob_dir
        )
        if tbytes:
            return tbytes, "image/webp"
    ibytes = await blobstore.read_or_fallback(
        row["blob_key"], row["image"], "atelier_images", sealer=eff_sealer, blob_dir=eff_blob_dir
    )
    if ibytes is not None:
        return ibytes, row["content_type"]
    if row["gallery_media_id"] and state is not None:
        return await _fetch_gphotos_bytes(conn, int(row["gallery_media_id"]), state)
    return None


# ---------- 作品和版本 ----------

def _open_json(sealer: Sealer, stored: str, fallback: Any) -> Any:
    try:
        return json.loads(sealer.open(stored)) if stored else fallback
    except Exception:  # noqa: BLE001
        return fallback


def _version_out(row: Any, sealer: Sealer) -> dict[str, Any]:
    refs = row["refs"] if isinstance(row["refs"], list) else json.loads(row["refs"] or "[]")
    params = row["params"] if isinstance(row["params"], dict) else json.loads(row["params"] or "{}")
    return {
        "id": int(row["id"]),
        "work_id": int(row["work_id"]),
        "parent_id": int(row["parent_id"]) if row["parent_id"] is not None else None,
        "segments": normalize_segments(_open_json(sealer, row["segments"], {})),
        "params": params,
        "refs": [r | {"url": image_url(r["image_id"]), "thumb_url": image_url(r["image_id"], thumb=True)} for r in refs],
        "change": sealer.open(row["change"]) if row["change"] else "",
        "created_by": row["created_by"],
        "created_at": row["created_at"].isoformat(),
    }


async def _version_row(conn: asyncpg.Connection, version_id: int) -> Any:
    row = await conn.fetchrow("SELECT * FROM atelier_versions WHERE id = $1", int(version_id))
    if row is None:
        raise AtelierError("没有这一版", status=404)
    return row


async def _check_refs_exist(conn: asyncpg.Connection, refs: list[dict[str, Any]]) -> None:
    if not refs:
        return
    ids = sorted({r["image_id"] for r in refs})
    found = {int(r["id"]) for r in await conn.fetch("SELECT id FROM atelier_images WHERE id = ANY($1::bigint[])", ids)}
    if set(ids) - found:
        raise AtelierError("引用的图不存在", status=404)


async def create_work(conn: asyncpg.Connection, sealer: Sealer, *, title: str = "", segments: Any = None, params: Any = None,
                      refs: Any = None, actor: str) -> dict[str, Any]:
    segs = normalize_segments(segments)
    prm = normalize_params(params)
    rf = normalize_refs(refs)
    await _check_refs_exist(conn, rf)
    name = str(title or "").strip()[:TITLE_MAX] or _brief(_plain(segs["subject"]), 20) or "未命名"
    async with conn.transaction():
        work_id = await conn.fetchval(
            "INSERT INTO atelier_works (title, author) VALUES ($1, $2) RETURNING id", sealer.seal(name), actor[:200])
        version_id = await conn.fetchval(
            """INSERT INTO atelier_versions (work_id, parent_id, segments, params, refs, change, created_by)
               VALUES ($1, NULL, $2, $3::jsonb, $4::jsonb, $5, $6) RETURNING id""",
            work_id, sealer.seal(json.dumps(segs, ensure_ascii=False)), json.dumps(prm), json.dumps(rf),
            sealer.seal(describe_change(None, segs, prm, rf)), actor[:200])
    return {"work_id": int(work_id), "version_id": int(version_id)}


async def _version_locked(conn: asyncpg.Connection, version_id: int) -> bool:
    """画过图或排过队的版本不再原地改。"""
    return bool(await conn.fetchval(
        """SELECT EXISTS (SELECT 1 FROM atelier_images WHERE version_id = $1)
               OR EXISTS (SELECT 1 FROM atelier_jobs WHERE version_id = $1)""", int(version_id)))


async def _name_untitled(conn: asyncpg.Connection, sealer: Sealer, work_id: int, segs: dict[str, str]) -> None:
    """作品还叫「未命名」、主体写了东西：拿主体的开头当名字（新建时主体常是空的，写了再起名）。"""
    if not segs.get("subject"):
        return
    stored = await conn.fetchval("SELECT title FROM atelier_works WHERE id = $1", work_id)
    if (sealer.open(stored) if stored else "") in ("", "未命名"):
        await conn.execute("UPDATE atelier_works SET title = $2 WHERE id = $1", work_id, sealer.seal(_brief(_plain(segs["subject"]), 20)))


async def save_version(conn: asyncpg.Connection, sealer: Sealer, *, parent_id: int, segments: Any = None, params: Any = None,
                       refs: Any = None, actor: str, in_place: bool = False) -> dict[str, Any]:
    """在 parent_id 下面新建一版。in_place=True 且这版还没画过时原地改它（草稿还没生成就接着改，不堆出空版本）。

    segments / params / refs 没给的沿用父版本。"""
    base = await _version_row(conn, parent_id)
    base_out = _version_out(base, sealer)
    segs = normalize_segments(segments) if segments is not None else base_out["segments"]
    prm = normalize_params(params, base_out["params"])
    rf = normalize_refs(refs) if refs is not None else [{"image_id": r["image_id"], "role": r["role"]} for r in base_out["refs"]]
    await _check_refs_exist(conn, rf)
    await _name_untitled(conn, sealer, int(base["work_id"]), segs)
    if in_place and not await _version_locked(conn, parent_id):
        grand = await conn.fetchrow("SELECT * FROM atelier_versions WHERE id = $1", base["parent_id"]) if base["parent_id"] else None
        change = describe_change(_version_out(grand, sealer) if grand else None, segs, prm, rf)
        await conn.execute(
            "UPDATE atelier_versions SET segments = $2, params = $3::jsonb, refs = $4::jsonb, change = $5 WHERE id = $1",
            int(parent_id), sealer.seal(json.dumps(segs, ensure_ascii=False)), json.dumps(prm), json.dumps(rf), sealer.seal(change))
        await conn.execute("UPDATE atelier_works SET updated_at = now() WHERE id = $1", base["work_id"])
        return {"work_id": int(base["work_id"]), "version_id": int(parent_id), "in_place": True}
    change = describe_change(base_out, segs, prm, rf)
    version_id = await conn.fetchval(
        """INSERT INTO atelier_versions (work_id, parent_id, segments, params, refs, change, created_by)
           VALUES ($1, $2, $3, $4::jsonb, $5::jsonb, $6, $7) RETURNING id""",
        base["work_id"], int(parent_id), sealer.seal(json.dumps(segs, ensure_ascii=False)), json.dumps(prm), json.dumps(rf),
        sealer.seal(change), actor[:200])
    await conn.execute("UPDATE atelier_works SET updated_at = now() WHERE id = $1", base["work_id"])
    return {"work_id": int(base["work_id"]), "version_id": int(version_id), "in_place": False}


def _job_out(row: Any, sealer: Sealer | None = None) -> dict[str, Any]:
    raw_note = str(row["note"] or "") if "note" in row.keys() else ""
    if raw_note and sealer is not None:
        raw_note = sealer.open(raw_note)
    elif raw_note.startswith("enc:"):
        raw_note = ""
    return {
        "id": int(row["id"]),
        "version_id": int(row["version_id"]),
        "want": int(row["want"]),
        "done": int(row["done"]),
        "state": row["state"],
        "error": row["error"] or "",
        "note": raw_note,
        "by": row["created_by"] or "",
        "created_at": row["created_at"].isoformat(),
        "started_at": row["started_at"].isoformat() if row["started_at"] else None,
        "finished_at": row["finished_at"].isoformat() if row["finished_at"] else None,
    }


async def today_count(conn: asyncpg.Connection) -> int:
    """今天（用户时区）画出来的张数，画桌顶上显示。用户亲手点的不限量（ref），只给他看个数。"""
    start = clock.start_of_day(clock.today())
    return int(await conn.fetchval("SELECT count(*) FROM atelier_images WHERE role = 'result' AND created_at >= $1", start) or 0)


async def get_work(conn: asyncpg.Connection, sealer: Sealer, work_id: int) -> dict[str, Any]:
    if viewer.writes_allowed():
        await sweep(conn)
    work = await conn.fetchrow("SELECT * FROM atelier_works WHERE id = $1", int(work_id))
    if work is None:
        raise AtelierError("没有这个作品", status=404)
    versions = await conn.fetch("SELECT * FROM atelier_versions WHERE work_id = $1 ORDER BY id", int(work_id))
    ids = [int(v["id"]) for v in versions]
    images = await conn.fetch(
        """SELECT id, version_id, role, width, height, nbytes, model, elapsed_ms, starred_at, created_at, picks
             FROM atelier_images WHERE version_id = ANY($1::bigint[]) AND role = 'result' ORDER BY id""", ids)
    jobs = await conn.fetch(
        """SELECT DISTINCT ON (version_id) * FROM atelier_jobs WHERE version_id = ANY($1::bigint[])
            ORDER BY version_id, id DESC""", ids)
    by_version: dict[int, list[dict[str, Any]]] = {}
    for im in images:
        by_version.setdefault(int(im["version_id"]), []).append(_image_out(im, sealer))
    job_by = {int(j["version_id"]): _job_out(j) | {"note": sealer.open(j["note"]) if j["note"] else ""} for j in jobs}
    out_versions = []
    for v in versions:
        item = _version_out(v, sealer)
        item["images"] = by_version.get(item["id"], [])
        item["job"] = job_by.get(item["id"])
        item["prompt"] = compose_prompt(item["segments"])
        item["pool"] = has_pool(item["segments"])
        out_versions.append(item)
    return {"work": _work_out(work, sealer, len(versions)), "versions": out_versions, "today": await today_count(conn)}


def _work_out(row: Any, sealer: Sealer, version_count: int | None = None) -> dict[str, Any]:
    out = {
        "id": int(row["id"]),
        "title": sealer.open(row["title"]) if row["title"] else "",
        "author": row["author"],
        "cover_id": int(row["cover_id"]) if row["cover_id"] else None,
        "cover_url": image_url(row["cover_id"], thumb=True) if row["cover_id"] else None,
        "archived": row["archived_at"] is not None,
        "created_at": row["created_at"].isoformat(),
        "updated_at": row["updated_at"].isoformat(),
    }
    if version_count is not None:
        out["version_count"] = version_count
    return out


async def list_works(conn: asyncpg.Connection, sealer: Sealer, *, q: str = "", author: str = "", limit: int = 40,
                     archived: bool = False, starred: bool = False) -> dict[str, Any]:
    """作品列表，最近改过的在前；starred=True 时只看含已收藏结果图的作品，按最近收藏时间排并带出收藏版号。"""
    n = max(1, min(int(limit or 40), LIST_MAX))
    rows = await conn.fetch(
        """SELECT w.*,
                  (SELECT count(*) FROM atelier_versions v WHERE v.work_id = w.id) AS version_count,
                  (SELECT count(*) FROM atelier_jobs j JOIN atelier_versions v ON v.id = j.version_id
                    WHERE v.work_id = w.id AND j.state = 'awaiting') AS awaiting,
                  (SELECT count(*) FROM atelier_images i JOIN atelier_versions v ON v.id = i.version_id
                    WHERE v.work_id = w.id AND i.role = 'result' AND i.starred_at IS NOT NULL) AS starred_count,
                  (SELECT i.id FROM atelier_images i JOIN atelier_versions v ON v.id = i.version_id
                    WHERE v.work_id = w.id AND i.role = 'result' AND i.starred_at IS NOT NULL
                    ORDER BY i.starred_at DESC, i.id DESC LIMIT 1) AS starred_image_id,
                  (SELECT i.version_id FROM atelier_images i JOIN atelier_versions v ON v.id = i.version_id
                    WHERE v.work_id = w.id AND i.role = 'result' AND i.starred_at IS NOT NULL
                    ORDER BY i.starred_at DESC, i.id DESC LIMIT 1) AS starred_version_id,
                  (SELECT max(i.starred_at) FROM atelier_images i JOIN atelier_versions v ON v.id = i.version_id
                    WHERE v.work_id = w.id AND i.role = 'result' AND i.starred_at IS NOT NULL) AS last_starred_at
             FROM atelier_works w
            WHERE ($1 = '' OR ($1 = 'mine' AND w.author NOT IN ('nijika', 'song_art')) OR w.author = $1)
              AND ((w.archived_at IS NOT NULL) = $2)
              AND (NOT $3 OR EXISTS (
                    SELECT 1 FROM atelier_images i JOIN atelier_versions v ON v.id = i.version_id
                     WHERE v.work_id = w.id AND i.role = 'result' AND i.starred_at IS NOT NULL))
            ORDER BY CASE WHEN $3 THEN (
                       SELECT max(i.starred_at) FROM atelier_images i JOIN atelier_versions v ON v.id = i.version_id
                        WHERE v.work_id = w.id AND i.role = 'result' AND i.starred_at IS NOT NULL)
                     ELSE w.updated_at END DESC NULLS LAST,
                     w.id DESC
            LIMIT 2000""", author, archived, bool(starred))
    needle = " ".join(str(q or "").lower().split())
    out: list[dict[str, Any]] = []
    prompts: dict[int, str] = {}
    if needle:
        for v in await conn.fetch("SELECT work_id, segments FROM atelier_versions WHERE work_id = ANY($1::bigint[])", [r["id"] for r in rows]):
            segs = _open_json(sealer, v["segments"], {})
            prompts[int(v["work_id"])] = prompts.get(int(v["work_id"]), "") + " " + " ".join(str(x) for x in segs.values()).lower()
    for r in rows:
        item = _work_out(r, sealer, int(r["version_count"]))
        item["awaiting"] = int(r["awaiting"] or 0)
        item["starred_count"] = int(r["starred_count"] or 0)
        if r["starred_version_id"]:
            item["starred_version_id"] = int(r["starred_version_id"])
        if starred and r["starred_image_id"]:
            item["cover_id"] = int(r["starred_image_id"])
            item["cover_url"] = image_url(int(r["starred_image_id"]), thumb=True)
        if needle and needle not in item["title"].lower() and needle not in prompts.get(item["id"], ""):
            continue
        out.append(item)
        if len(out) >= n:
            break
    return {"works": out, "today": await today_count(conn)}


# ---------- 生成任务 ----------

async def enqueue_work_version(
    conn: asyncpg.Connection,
    sealer: Sealer,
    *,
    existing_work_id: int | None = None,
    title: str,
    author: str = "",
    segments: dict[str, str],
    params: dict[str, Any],
    refs: list[dict[str, Any]],
    actor: str,
    purpose: str = PURPOSE,
    awaiting: bool = False,
    note: str = "",
) -> tuple[int, int]:
    """统一入口：已有作品则追加新版本，否则新建作品并设置 author，然后统一入队返回 (work_id, version_id)。"""
    work_id, version_id = 0, 0
    if existing_work_id:
        parent_id = await conn.fetchval("SELECT max(id) FROM atelier_versions WHERE work_id = $1", int(existing_work_id))
        if parent_id:
            saved = await save_version(
                conn, sealer, parent_id=int(parent_id), segments=segments, params=params, refs=refs, actor=actor,
            )
            work_id, version_id = int(saved["work_id"]), int(saved["version_id"])
    if not work_id:
        made = await create_work(conn, sealer, title=title, segments=segments, params=params, refs=refs, actor=actor)
        work_id, version_id = int(made["work_id"]), int(made["version_id"])
        if author:
            await conn.execute("UPDATE atelier_works SET author = $2 WHERE id = $1", work_id, author)
    await enqueue(conn, version_id, actor=actor, purpose=purpose, awaiting=awaiting, note=note, sealer=sealer)
    return work_id, version_id


async def enqueue(conn: asyncpg.Connection, version_id: int, *, n: int | None = None, actor: str, purpose: str = PURPOSE,
                  awaiting: bool = False, note: str = "", sealer: Sealer | None = None) -> dict[str, Any]:
    row = await _version_row(conn, version_id)
    params = row["params"] if isinstance(row["params"], dict) else json.loads(row["params"] or "{}")
    want = int(n if n is not None else params.get("n") or 1)
    if not 1 <= want <= MAX_N:
        raise AtelierError(f"一次画 1 到 {MAX_N} 张")
    busy = await conn.fetchval("SELECT id FROM atelier_jobs WHERE version_id = $1 AND state = ANY($2::text[])", int(version_id),
                               [*OPEN_STATES, "awaiting"])
    if busy:
        raise AtelierError("这一版已经在排队或在画了", status=409)
    job = await conn.fetchrow(
        """INSERT INTO atelier_jobs (version_id, want, purpose, created_by, state, note) VALUES ($1, $2, $3, $4, $5, $6) RETURNING *""",
        int(version_id), want, purpose, actor[:200], "awaiting" if awaiting else "queued",
        sealer.seal(note[:500]) if sealer and note.strip() else "")
    await conn.execute("UPDATE atelier_works SET updated_at = now() WHERE id = $1", row["work_id"])
    return _job_out(job)


async def cancel(conn: asyncpg.Connection, job_id: int, *, sealer: Sealer | None = None) -> dict[str, Any]:
    """排队的直接取消；在画的那张画完照样存下（已经用了额度），后面的不再画。"""
    row = await conn.fetchrow(
        """UPDATE atelier_jobs SET state = 'canceled', finished_at = now()
            WHERE id = $1 AND state = ANY($2::text[]) RETURNING *""", int(job_id), [*OPEN_STATES, "awaiting"])
    if row is None:
        raise AtelierError("这个任务已经结束了", status=409)
    try:
        end_t = "曲绘已取消" if str(row["purpose"] or "") == "image.song_art" else "生图已取消"
        await apns.reconcile_atelier_live_conn(conn, sealer=sealer, end_title=end_t, fallback_job=row)
    except Exception:  # noqa: BLE001 — APNs 同步绝不阻断取消操作
        log.debug("atelier cancel live sync failed (job=%s)", job_id, exc_info=True)
    return {**_job_out(row), "in_flight": row["request_started_at"] is not None}


async def sweep(conn: asyncpg.Connection, *, sealer: Sealer | None = None) -> int:
    """过了期限的任务记成失败（规范 2）。返回改了几条。"""
    result = await conn.execute(
        f"""UPDATE atelier_jobs SET state = 'failed', finished_at = now(),
                   error = CASE WHEN state = 'running' THEN '画了超过 {RUNNING_LIMIT // 60} 分钟没回来，算没画成'
                                ELSE '排了 {QUEUED_LIMIT // 60} 分钟还没轮到，算没画成' END
             WHERE (state = 'running' AND started_at < now() - make_interval(secs => $1))
                OR (state = 'queued' AND created_at < now() - make_interval(secs => $2))""",
        RUNNING_LIMIT, QUEUED_LIMIT)
    await conn.execute(
        """UPDATE atelier_jobs SET state = 'canceled', finished_at = now(), error = '起草了一周没点，作废了'
            WHERE state = 'awaiting' AND created_at < now() - make_interval(secs => $1)""", AWAITING_LIMIT)
    try:
        swept = int(result.split()[-1])
    except (ValueError, IndexError):
        swept = 0
    if swept > 0:
        try:
            await apns.reconcile_atelier_live_conn(conn, sealer=sealer, end_title="生图超时未完成")
        except Exception:  # noqa: BLE001
            log.debug("atelier sweep live sync failed", exc_info=True)
    return swept


_worker: dict[str, Any] = {"loop": None, "tasks": set()}


def kick(st: Any) -> None:
    """有活了：画手不满 PARALLEL 个就补齐，每个画手把队列画空就退出。几个画手同时取活靠 SKIP LOCKED 错开。"""
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return
    if _worker["loop"] is not loop:
        _worker["loop"] = loop
        _worker["tasks"] = set()
    tasks: set[asyncio.Task[Any]] = _worker["tasks"]
    for t in [t for t in tasks if t.done()]:
        tasks.discard(t)
    while len(tasks) < PARALLEL:
        task = loop.create_task(drain(st))
        tasks.add(task)
        task.add_done_callback(tasks.discard)


async def startup(st: Any) -> None:
    """进程重启：续跑未发送的任务，对账已发出的任务和已落库的成图。"""
    sealer = getattr(st, "sealer", None)
    if sealer is not None:
        try:
            async with st.pool.acquire() as conn:
                merged = await backfill_nijika(conn, sealer)
            if merged:
                log.info("atelier: 她画的 %s 张并进了画桌", merged)
        except Exception:  # noqa: BLE001 — 并不进来不挡启动
            log.exception("atelier: 并她画的图出错")
    async with st.pool.acquire() as conn:
        await conn.execute("""UPDATE atelier_jobs SET
            state = CASE WHEN request_started_at IS NULL THEN 'queued' ELSE 'failed' END,
            started_at = CASE WHEN request_started_at IS NULL THEN NULL ELSE started_at END,
            finished_at = CASE WHEN request_started_at IS NOT NULL THEN now() END,
            error = CASE WHEN request_started_at IS NOT NULL THEN '绘图请求已发出，服务重启后未收到结果' ELSE error END
            WHERE state='running' OR (state='queued' AND request_started_at IS NOT NULL)""")
        hooks = domain_registry.get_atelier_song_art_hooks()
        fetch_unreconciled = hooks.fetch_unreconciled_jobs_fn if hooks else None
        unreconciled = await fetch_unreconciled(conn) if fetch_unreconciled is not None else []
        pending = await conn.fetchval("SELECT count(*) FROM atelier_jobs WHERE state = 'queued'")
    for job in unreconciled:
        if job["last_image_id"]:
            await _notify_song_art(st, job, image_id=job["last_image_id"])
        else:
            await _notify_song_art(st, job, error=job["error"] or "服务重启时这张曲绘未完成")
    if pending:
        kick(st)
    else:
        await apns.reconcile_atelier_live(
            getattr(st, "pool", None),
            sealer=sealer,
            end_title="曲绘已中断",
        )


def _changed(work_id: int | None = None) -> None:
    from .streams import publish_space_event
    publish_space_event("resource_changed", {"collection": "atelier", "work_id": work_id})


def _end_title_for_state(state: str, purpose: Any) -> str:
    is_song_art = str(purpose or "") == "image.song_art"
    if state == "canceled":
        return "曲绘已取消" if is_song_art else "生图已取消"
    if state == "failed":
        return "曲绘未画成" if is_song_art else "生图未完成"
    return ""


async def _sync_lost_owner_live(st: Any, job: Any, work_title: str) -> None:
    async with st.pool.acquire() as conn:
        cur_state = await conn.fetchval("SELECT state FROM atelier_jobs WHERE id = $1", job["id"])
    await _sync_atelier_live(
        st, active=False, job=job, work_title=work_title,
        end_title=_end_title_for_state(str(cur_state or ""), job["purpose"]),
    )


async def _sync_atelier_live(
    st: Any, *, active: bool, job: Any, work_title: str = "", done: int = 0, want: int = 1, end_title: str = "",
) -> None:
    await apns.sync_atelier_job(
        getattr(st, "pool", None), active=active, job=job, work_title=work_title, done=done, want=want,
        end_title=end_title, sealer=getattr(st, "sealer", None),
    )


async def _notify_song_art(st: Any, job: Any, *, image_id: int | None = None, error: str = "") -> None:
    if job.get("purpose") != "image.song_art":
        return
    hooks = domain_registry.get_atelier_song_art_hooks()
    cb = hooks.on_job_finished_fn if hooks else None
    if cb is None:
        return
    try:
        await cb(st, version_id=int(job["version_id"]), image_id=image_id, error=error)
    except Exception:  # noqa: BLE001 — 不挡画桌后续任务
        log.exception("atelier: 通知曲绘任务 %s 完成失败", job.get("id"))


DRAIN_FILE = Path(".draining")


def _is_draining(st: Any = None) -> bool:
    """部署脚本准备重启前写入 .draining：暂停认领新的排队单，只把手头在途生图画完落盘。"""
    path = getattr(st, "drain_file", None) or DRAIN_FILE
    try:
        return Path(path).exists()
    except OSError:
        return False


async def drain(st: Any) -> None:
    while True:
        if _is_draining(st):
            return
        async with st.pool.acquire() as conn:
            await sweep(conn, sealer=getattr(st, "sealer", None))
            job = await conn.fetchrow(
                """UPDATE atelier_jobs SET state = 'running', started_at = now()
                    WHERE id = (SELECT id FROM atelier_jobs WHERE state = 'queued' ORDER BY id FOR UPDATE SKIP LOCKED LIMIT 1)
                    RETURNING *""")
        if job is None:
            return
        try:
            await run_job(st, job)
        except Exception as exc:  # noqa: BLE001 — 一个任务出意外不能卡住后面的
            log.exception("atelier: 任务 %s 出错", job["id"])
            err = f"出错了：{type(exc).__name__}"
            async with st.pool.acquire() as conn:
                await conn.execute(
                    """UPDATE atelier_jobs SET state = 'failed', finished_at = now(), error = $2
                        WHERE id = $1 AND state = 'running'""", job["id"], err)
            await _sync_atelier_live(
                st, active=False, job=job,
                end_title="曲绘未画成" if str(job.get("purpose") or "") == "image.song_art" else "生图中断",
            )
            await _notify_song_art(st, job, error=err)


async def _inputs(conn: asyncpg.Connection, refs: list[dict[str, Any]], *, state: Any = None) -> tuple[list[tuple[bytes, str]], bytes | None]:
    """按引用取出底图、参考图（底图在前）和蒙版。蒙版要和底图一样大，并且是带透明的 PNG。"""
    eff_sealer = getattr(state, "sealer", None)
    blob_dir = getattr(getattr(state, "settings", None), "blob_dir", None)
    by_id = {int(r["id"]): r for r in await conn.fetch(
        "SELECT id, image, blob_key, content_type, width, height, gallery_media_id FROM atelier_images WHERE id = ANY($1::bigint[])",
        [r["image_id"] for r in refs])}
    ordered = [r for r in refs if r["role"] == "base"] + [r for r in refs if r["role"] == "ref"]
    images: list[tuple[bytes, str]] = []
    for r in ordered:
        found = by_id.get(int(r["image_id"]))
        if found is None:
            raise AtelierError("引用的图不在了")
        raw_img = await blobstore.read_or_fallback(
            found["blob_key"], found["image"], "atelier_images", sealer=eff_sealer, blob_dir=blob_dir
        )
        if raw_img is not None:
            images.append((raw_img, found["content_type"]))
        elif found["gallery_media_id"] and state is not None:
            fetched = await _fetch_gphotos_bytes(conn, int(found["gallery_media_id"]), state)
            if fetched is None:
                raise AtelierError("引用的图不在了")
            images.append(fetched)
        else:
            raise AtelierError("引用的图不在了")
    mask = None
    mask_ref = next((r for r in refs if r["role"] == "mask"), None)
    if mask_ref:
        found = by_id.get(int(mask_ref["image_id"]))
        base_ref = next(r for r in refs if r["role"] == "base")
        base = by_id.get(int(base_ref["image_id"]))
        if found is None or base is None:
            raise AtelierError("引用的图不在了")
        if found["content_type"] != "image/png":
            raise AtelierError("蒙版要是 PNG")
        if (found["width"], found["height"]) != (base["width"], base["height"]):
            raise AtelierError("蒙版和底图大小对不上")
        mask = await blobstore.read_or_fallback(
            found["blob_key"], found["image"], "atelier_images", sealer=eff_sealer, blob_dir=blob_dir
        )
        if mask is None:
            raise AtelierError("引用的图不在了")
    return images, mask


async def run_job(st: Any, job: Any) -> None:
    from .brain.llm import load_config

    if job["done"] >= job["want"] and job["last_image_id"] and job["purpose"] == "image.song_art":
        async with st.pool.acquire() as conn:
            finished = await conn.fetchval("""UPDATE atelier_jobs SET state='done',finished_at=now()
                WHERE id=$1 AND state='running' AND started_at=$2 RETURNING last_image_id""", job["id"], job["started_at"])
        await _sync_atelier_live(st, active=False, job=job)
        if finished:
            await _notify_song_art(st, job, image_id=finished)
        return
    async with st.pool.acquire() as conn:
        version = await conn.fetchrow("SELECT * FROM atelier_versions WHERE id = $1", job["version_id"])
        work_row = await conn.fetchrow("SELECT title FROM atelier_works WHERE id = $1", version["work_id"]) if version is not None else None
        cfg = await load_config(conn, st.sealer)
    if version is None:
        async with st.pool.acquire() as conn:
            await conn.execute("UPDATE atelier_jobs SET state='failed', finished_at=now(), error='版本已不存在' WHERE id=$1 AND state='running'", job["id"])
        await _sync_atelier_live(st, active=False, job=job, end_title="曲绘未画成" if job["purpose"] == "image.song_art" else "生图未完成")
        return
    work_title = st.sealer.open(work_row["title"]) if (work_row and work_row["title"]) else ""
    item = _version_out(version, st.sealer)
    prompt = compose_prompt(item["segments"])   # 带 {a|b} 的原样，只用来判断是不是空的；真正交出去的每张各抽一次
    model = space_wallpaper.resolve_image_model(cfg.model_image)
    error = ""
    if not prompt:
        error = "提示词是空的"
    elif not model:
        error = "请先在设置里选生图模型"
    elif not cfg.base_url or not cfg.api_key:
        error = "请先在设置里保存模型网关"
    refs = [{"image_id": r["image_id"], "role": r["role"]} for r in item["refs"]]
    images: list[tuple[bytes, str]] = []
    mask = None
    if not error and refs:
        try:
            async with st.pool.acquire() as conn:
                images, mask = await _inputs(conn, refs, state=st)
        except AtelierError as exc:
            error = str(exc)
    if error:
        async with st.pool.acquire() as conn:
            failed = await conn.fetchval("""UPDATE atelier_jobs SET state='failed',finished_at=now(),error=$2
                WHERE id=$1 AND state='running' AND started_at=$3 RETURNING id""", job["id"], error, job["started_at"])
        if not failed:
            await _sync_lost_owner_live(st, job, work_title)
            return
        _changed(int(version["work_id"]))
        await _sync_atelier_live(
            st, active=False, job=job, work_title=work_title,
            end_title="曲绘未画成" if job["purpose"] == "image.song_art" else "生图未完成",
        )
        await _notify_song_art(st, job, error=error)
        return
    await _sync_atelier_live(st, active=True, job=job, work_title=work_title, done=int(job["done"] or 0), want=int(job["want"] or 1))
    size = item["params"].get("size") or DEFAULT_PARAMS["size"]
    quality = item["params"].get("quality") or ""
    transport = getattr(st, "llm_transport", None)
    claimed = job["started_at"]   # 认领时写的时间就是这一次认领的记号：别的进程重新认领后它会变
    last_stored_id: int | None = job["last_image_id"]
    # 曲绘（image.song_art）最多带方向强化重画一次后显式失败（避免 3 次白等四分钟或把反方向图暗自入库）；手动画桌沿用最多重画两次
    redo_left = 1 if job["purpose"] == "image.song_art" else 2
    flipped_retry = False
    while True:
        async with st.pool.acquire() as conn:
            now_job = await conn.fetchrow("SELECT state, done, want, started_at, last_image_id FROM atelier_jobs WHERE id = $1", job["id"])
        if now_job is None or now_job["state"] != "running" or now_job["started_at"] != claimed:
            end_t = _end_title_for_state(str(now_job["state"]) if now_job is not None else "", job["purpose"])
            await _sync_atelier_live(st, active=False, job=job, work_title=work_title, end_title=end_t)
            return    # 被取消了、过了期限被清扫，或者别的进程重启后把它重新认领了（2026-11-16 线上出过一单画了两张）
        if now_job["done"] >= now_job["want"]:
            last_stored_id = now_job["last_image_id"]
            break
        async with st.pool.acquire() as conn:
            dispatched = await conn.fetchval("""UPDATE atelier_jobs SET request_started_at=clock_timestamp()
                WHERE id=$1 AND started_at=$2 AND state='running' AND request_started_at IS NULL
                  AND done=$3 RETURNING request_started_at""", job["id"], claimed, now_job["done"])
        if dispatched is None:
            await _sync_lost_owner_live(st, job, work_title)
            return
        rolled, picks = roll_segments(item["segments"])
        prompt_now = compose_prompt(rolled)
        if flipped_retry:
            m_sz = re.fullmatch(r"(\d+)x(\d+)", str(size or ""))
            if size == "852x1846":
                prompt_now = "严格采用 9:19.5 手机全屏竖屏构图（高远大于宽，高度约为宽度的 2.17 倍，严禁横屏、宽画幅或 9:16）。\n" + prompt_now
            elif m_sz and int(m_sz.group(2)) > int(m_sz.group(1)):
                prompt_now = "严格竖屏构图（高大于宽，严禁横屏或宽画幅）。\n" + prompt_now
            elif m_sz and int(m_sz.group(1)) > int(m_sz.group(2)):
                prompt_now = "严格横屏构图（宽大于高，严禁竖屏）。\n" + prompt_now
        # gpt-image-2.6 不认非标像素串（如 852x1846/1024x1824），直接传会退回默认横图；上游传标准竖屏 1024x1536 兜底方向，细粒度比例由提示词控制
        upstream_size = "1024x1536" if size in _UPSTREAM_PORTRAIT_FALLBACK_SIZES else size
        try:
            if images:
                fid_param = (item["params"].get("input_fidelity") or "") if mask is None else ""
                send_images = (
                    [crop_head_portrait_ref(raw_img, img_mime) for raw_img, img_mime in images]
                    if (mask is None and item["params"].get("ref_crop") == "head" and not any(r["role"] == "base" for r in refs))
                    else images
                )
                got = await space_wallpaper.edit_image(
                    base_url=cfg.base_url, api_key=cfg.api_key, model=model, prompt=prompt_now, images=send_images, mask=mask,
                    size=upstream_size, quality=quality, input_fidelity=fid_param, purpose=job["purpose"], transport=transport, timeout=GATEWAY_TIMEOUT)
            else:
                got = await space_wallpaper.generate_image(
                    base_url=cfg.base_url, api_key=cfg.api_key, model=model, prompt=prompt_now, size=upstream_size, quality=quality,
                    purpose=job["purpose"], transport=transport, timeout=GATEWAY_TIMEOUT)
            raw_bytes = got.raw
            if _flipped(size, raw_bytes):
                if redo_left > 0:
                    async with st.pool.acquire() as conn:
                        retry = await conn.fetchval("UPDATE atelier_jobs SET request_started_at=NULL WHERE id=$1 AND state='running' AND request_started_at=$2 RETURNING id", job["id"], dispatched)
                    if retry:
                        redo_left -= 1
                        flipped_retry = True
                        log.warning("atelier: 要 %s 却回了横竖相反的图，重画 job=%s", size, job["id"])
                        continue
                if job["purpose"] == "image.song_art":
                    log.warning("atelier: 要 %s 连续返回横竖相反的图，放弃保存 job=%s", size, job["id"])
                    raise space_wallpaper.WallpaperError("模型连续返回了横竖相反的图，未保存，请重试")
            flipped_retry = False
            if size in _UPSTREAM_PORTRAIT_FALLBACK_SIZES:
                raw_bytes = await asyncio.to_thread(_fit_narrow_portrait, size, raw_bytes)
            post_mode = item["params"].get("postprocess")
            if post_mode == "film":
                raw_bytes = await asyncio.to_thread(apply_nostalgic_paper_film_pass, raw_bytes)
            elif post_mode == "cool_film":
                raw_bytes = await asyncio.to_thread(apply_cool_paper_film_pass, raw_bytes)
            lost_owner = False
            async with st.pool.acquire() as conn, conn.transaction():
                owner = await conn.fetchrow("SELECT state FROM atelier_jobs WHERE id=$1 AND request_started_at=$2 FOR UPDATE", job["id"], dispatched)
                if owner is None:
                    lost_owner = True
                else:
                    stored = await store_image(conn, raw_bytes, actor=job["created_by"] or "", role="result", version_id=int(version["id"]),
                                               model=model, sent_size=got.sent_size, elapsed_ms=got.elapsed_ms, usage=got.usage,
                                               prompt=got.sent_prompt or prompt_now, picks=picks, sealer=st.sealer,
                                               blob_dir=getattr(getattr(st, "settings", None), "blob_dir", None))
                    last_stored_id = int(stored["id"])
                    await conn.execute("""UPDATE atelier_jobs SET done=done+1, last_image_id=$2, request_started_at=NULL,
                        state=CASE WHEN state='failed' AND done+1=want THEN 'done' ELSE state END,
                        error=CASE WHEN state='failed' AND done+1=want THEN '' ELSE error END WHERE id=$1""", job["id"], last_stored_id)
                    await conn.execute("UPDATE atelier_works SET cover_id = $2, updated_at = now() WHERE id = $1", version["work_id"], stored["id"])
            if lost_owner:
                await _sync_lost_owner_live(st, job, work_title)
                return
        except (space_wallpaper.WallpaperError, AtelierError) as exc:
            err = space_wallpaper._redact(str(exc), cfg.api_key)
            unresolved = isinstance(exc, (space_wallpaper.ImageOutcomeUnknown, AtelierError))
            async with st.pool.acquire() as conn:
                failed = await conn.fetchrow("""UPDATE atelier_jobs SET state=CASE WHEN state='canceled' THEN state ELSE 'failed' END,
                    finished_at=now(),error=CASE WHEN state='canceled' THEN error ELSE $2 END,
                    request_started_at=CASE WHEN $4 THEN request_started_at END
                    WHERE id=$1 AND request_started_at=$3 RETURNING state, last_image_id""", job["id"], err, dispatched, unresolved)
            if not failed:
                await _sync_lost_owner_live(st, job, work_title)
                return
            _changed(int(version["work_id"]))
            if failed["state"] == "canceled":
                await _sync_atelier_live(
                    st, active=False, job=job, work_title=work_title,
                    end_title=_end_title_for_state("canceled", job["purpose"]),
                )
                if failed["last_image_id"]:
                    await _notify_song_art(st, job, image_id=failed["last_image_id"])
                return
            await _sync_atelier_live(
                st, active=False, job=job, work_title=work_title,
                end_title="曲绘未画成" if job["purpose"] == "image.song_art" else "生图中断",
            )
            if failed["last_image_id"]:
                await _notify_song_art(st, job, image_id=failed["last_image_id"])
            else:
                await _notify_song_art(st, job, error=err)
            return
        _changed(int(version["work_id"]))
        next_done = int(now_job["done"] or 0) + 1
        if owner["state"] in ("canceled", "failed"):
            await _sync_atelier_live(
                st, active=False, job=job, work_title=work_title,
                end_title=_end_title_for_state(str(owner["state"]), job["purpose"]),
            )
            await _notify_song_art(st, job, image_id=last_stored_id)
            return
        if next_done < int(now_job["want"] or 1):
            await _sync_atelier_live(st, active=True, job=job, work_title=work_title, done=next_done, want=int(now_job["want"] or 1))
    async with st.pool.acquire() as conn:
        await conn.execute("UPDATE atelier_jobs SET state = 'done', finished_at = now() WHERE id = $1 AND state = 'running' AND started_at = $2",
                           job["id"], claimed)
        if job["purpose"] == "image.nijika" and last_stored_id is not None:
            imgs = await conn.fetch("SELECT id, prompt FROM atelier_images WHERE version_id = $1 AND role = 'result' ORDER BY id", version["id"])
            for im in imgs:
                await _as_drawing(conn, st.sealer, int(im["id"]),
                                  prompt=st.sealer.open(im["prompt"]) if im["prompt"] else "",
                                  actor=job["created_by"] or "")
    _changed(int(version["work_id"]))
    await _sync_atelier_live(st, active=False, job=job, work_title=work_title)
    await _notify_song_art(st, job, image_id=last_stored_id)


# ---------- 素材 ----------
# 预置的几套取自生图技能 media-gen 和年轮里用户点名喜欢的画风（ref 四位画师、ref/ref/ref XilmO × Rella × 35mm 胶片、
# ref 背景不要全糊）。文字是 agent 从那里摘的，可以改。只放在代码里，不进库，删不掉；用户自己存的进 atelier_materials。
PRESETS: list[dict[str, str]] = [
    {"id": "preset:film", "segment": "style", "name": "XilmO × Rella × 35mm 胶片",
     "body": "Mixed-media anime-in-real-life artbook illustration with tactile 35mm analog film grain (Fujifilm Natura 1600 / Kodak Portra 400), "
             "soft warm highlight halation, faded matte nostalgic shadows and matte watercolor-paper texture; XilmO (@xilmo1) tactile matte "
             "painterly brushstrokes, warm amber-gold light vs cool dusty-violet/slate shadows on rough art paper, Rella's glowing backlit "
             "hair translucency, NEVER glossy plastic shading"},
    {"id": "preset:hechima", "segment": "style", "name": "へちま",
     "body": "Hechima style: lively warm-brown fine lineart, crisp cel-shaded highlights, translucent warm skin tones, expressive eyes, "
             "fashionable youthful styling, vibrant sunlit bounce light"},
    {"id": "preset:xilmo", "segment": "style", "name": "XilmO（夕末）",
     "body": "XilmO (@xilmo1) style: expressive painterly-cel hybrid with rich visible tactile oil-brushstroke texture on clothing folds and "
             "hair strands, dramatic warm golden-amber sunlight against cool periwinkle-violet shadows, atmospheric wind-swept storytelling"},
    {"id": "preset:rella", "segment": "style", "name": "Rella",
     "body": "Rella style: ethereal dramatic backlighting and rim light, luminous light scattering through translucent hair strands, "
             "delicate refined linework, poetic cinematic light rays, emotional stillness"},
    {"id": "preset:mignon", "segment": "style", "name": "mignon（别和胶片那套混用）",
     "body": "mignon style: luminous dewy warm rosy skin, soft-focus cel-painterly shading, meticulously rendered fabric tension and "
             "creases on knit cardigans and crisp shirts, intimate close-up emotional presence"},
    {"id": "preset:slender", "segment": "subject", "name": "5.5 头身清瘦少女",
     "body": "compact cute 5.5-head anime girl proportion, petite slender delicate frame ('華奢で繊細なシルエット'), delicate collarbones, "
             "slender neck, narrow shoulders, thin wrists"},
    {"id": "preset:quiet", "segment": "light", "name": "安静的半身 · 窗光",
     "body": "intimate medium-full or seated composition, soft natural window light, clear layered background with depth (not blurred)"},
    {"id": "preset:ban-slop", "segment": "avoid", "name": "俗气和油腻",
     "body": "Masterpiece, glossy plastic shading, shiny skin, high-contrast commercial lighting, curvy, busty, glamorous adult model "
             "proportions, arching back, tiptoe stretch"},
    {"id": "preset:ban-blur", "segment": "avoid", "name": "背景全糊、文字水印",
     "body": "fully blurred background, heavy bokeh, text, logos, watermarks"},
]


def _material_out(row: Any, sealer: Sealer) -> dict[str, Any]:
    return {"id": str(row["id"]), "segment": row["segment"], "name": sealer.open(row["name"]), "body": sealer.open(row["body"]),
            "preset": False, "used_count": int(row["used_count"] or 0)}


async def list_materials(conn: asyncpg.Connection, sealer: Sealer) -> dict[str, Any]:
    rows = await conn.fetch("SELECT * FROM atelier_materials ORDER BY used_count DESC, id DESC LIMIT 200")
    hooks = domain_registry.get_atelier_song_art_hooks()
    raw_band = hooks.band_materials_fn() if (hooks and hooks.band_materials_fn) else []
    cast_materials = [
        {"id": f"preset:band-{entry['key']}", "segment": "subject", "name": entry["name"],
         "body": entry["body"], "preset": True}
        for entry in raw_band
    ]
    return {"materials": [dict(m, preset=True) for m in PRESETS] + cast_materials + [_material_out(r, sealer) for r in rows]}


async def save_material(conn: asyncpg.Connection, sealer: Sealer, *, segment: str, name: str, body: str, actor: str) -> dict[str, Any]:
    seg = str(segment or "").strip()
    if seg not in SEGMENTS:
        raise AtelierError("素材要说是哪一段的")
    text = str(body or "").strip()[:SEGMENT_MAX]
    if not text:
        raise AtelierError("素材是空的")
    label = str(name or "").strip()[:40] or _brief(text, 16)
    row = await conn.fetchrow(
        "INSERT INTO atelier_materials (segment, name, body, created_by) VALUES ($1, $2, $3, $4) RETURNING *",
        seg, sealer.seal(label), sealer.seal(text), actor[:200])
    return _material_out(row, sealer)


async def delete_material(conn: asyncpg.Connection, material_id: str) -> None:
    if not str(material_id).isdigit():
        raise AtelierError("预置的素材删不掉")
    done = await conn.execute("DELETE FROM atelier_materials WHERE id = $1", int(material_id))
    if done.endswith(" 0"):
        raise AtelierError("没有这条素材", status=404)


async def touch_material(conn: asyncpg.Connection, material_id: str) -> None:
    """插进段落一次就记一次，常用的排前面。预置的不记。"""
    if str(material_id).isdigit():
        await conn.execute("UPDATE atelier_materials SET used_count = used_count + 1, last_used_at = now() WHERE id = $1", int(material_id))


# ---------- 给看图页的图 ----------

async def list_results(
    conn: asyncpg.Connection,
    sealer: Sealer,
    *,
    limit: int = 300,
    scope: str = "all",
    before_id: int | None = None,
    q: str = "",
    featured: bool = False,
    direct: bool = False,
    state: Any = None,
) -> dict[str, Any]:
    """画桌画出来的图（归档的作品不算），新的在前。支持按 scope(all/song_art/works)、before_id 分页、标题搜索与谷歌直链批量换取。"""
    cap = max(1, min(int(limit or 300), 1000))
    sc = (scope or "all").strip().lower()
    clauses = ["i.role = 'result'", "w.archived_at IS NULL"]
    params: list[Any] = []
    if sc == "song_art":
        clauses.append("w.author = 'song_art'")
    elif sc == "works":
        clauses.append("w.author <> 'song_art'")
    base_where = " AND ".join(clauses)
    total = int(
        await conn.fetchval(
            f"""SELECT count(*)
                  FROM atelier_images i
                  JOIN atelier_versions v ON v.id = i.version_id
                  JOIN atelier_works w ON w.id = v.work_id
                 WHERE {base_where}""",
        )
        or 0
    )
    needle = (q or "").strip().lower()
    if before_id and int(before_id) > 0:
        params.append(int(before_id))
        clauses.append(f"i.id < ${len(params)}")
    where_sql = " AND ".join(clauses)
    order_sql = "ORDER BY (i.starred_at IS NOT NULL) DESC, i.id DESC" if (featured and not before_id and not needle) else "ORDER BY i.id DESC"
    fetch_limit = 4000 if needle else (cap + 1)
    params.append(fetch_limit)
    rows = await conn.fetch(
        f"""SELECT i.id, i.version_id, i.role, i.width, i.height, i.nbytes, i.model, i.elapsed_ms, i.starred_at, i.created_at,
                   i.gallery_media_id AS gm_id,
                   w.id AS work_id, w.title, w.author
              FROM atelier_images i
              JOIN atelier_versions v ON v.id = i.version_id
              JOIN atelier_works w ON w.id = v.work_id
             WHERE {where_sql}
             {order_sql} LIMIT ${len(params)}""",
        *params,
    )
    picked_rows: list[tuple[Any, str]] = []
    has_more = False
    if needle:
        for r in rows:
            title = sealer.open(r["title"]) if r["title"] else ""
            if needle not in title.lower():
                continue
            if len(picked_rows) >= cap:
                has_more = True
                break
            picked_rows.append((r, title))
    else:
        has_more = len(rows) > cap
        for r in rows[:cap]:
            picked_rows.append((r, sealer.open(r["title"]) if r["title"] else ""))

    direct_map: dict[int, str] = {}
    if direct and state is not None and picked_rows:
        media_ids = [int(r["gm_id"]) for r, _ in picked_rows if r["gm_id"]]
        if media_ids:
            direct_map = await gallery_runtime_adapter.batch_refresh_media_urls(conn, media_ids, st=state)

    out: list[dict[str, Any]] = []
    for r, title in picked_rows:
        item = _image_out(r)
        item.update({
            "work_id": int(r["work_id"]),
            "version_id": int(r["version_id"]),
            "title": title,
            "author": r["author"] or "",
        })
        if r["gm_id"]:
            dbase = direct_map.get(int(r["gm_id"]), "")
            if dbase:
                item["direct_base_url"] = dbase
        out.append(item)
    next_before_id = int(out[-1]["id"]) if (has_more and out and not featured) else None
    return {
        "images": out,
        "total": total,
        "has_more": has_more,
        "next_before_id": next_before_id,
    }


# ---------- 别的 agent 起草的：等用户点头 ----------

async def approve(conn: asyncpg.Connection, job_id: int) -> dict[str, Any]:
    row = await conn.fetchrow(
        "UPDATE atelier_jobs SET state = 'queued', created_at = now() WHERE id = $1 AND state = 'awaiting' RETURNING *", int(job_id))
    if row is None:
        raise AtelierError("这一单不在等你点头", status=409)
    return _job_out(row)


# ---------- 虹夏的画并进画桌 ----------

async def link_drawing(conn: asyncpg.Connection, sealer: Sealer, drawing_id: int) -> int | None:
    """把 nijika_drawings 的一张并进画桌：一个作品（author=nijika）、一版、一张图。已经并过的直接返回对应的图。"""
    d = await conn.fetchrow("SELECT * FROM nijika_drawings WHERE id = $1", int(drawing_id))
    if d is None:
        return None
    if d["atelier_image_id"]:
        return int(d["atelier_image_id"])
    prompt = sealer.open(d["prompt"]) if d["prompt"] else ""
    note = sealer.open(d["note"]) if d["note"] else ""
    segs = normalize_segments({"subject": prompt})
    size = d["size"] if d["size"] in SIZES else DEFAULT_PARAMS["size"]
    prm = {"size": size, "quality": DEFAULT_PARAMS["quality"], "n": 1}
    title = _brief(note or prompt, 20) or f"她画的 {d['id']}"
    async with conn.transaction():
        work_id = await conn.fetchval(
            "INSERT INTO atelier_works (title, author, created_at, updated_at) VALUES ($1, $2, $3, $3) RETURNING id",
            sealer.seal(title), NIJIKA, d["created_at"])
        version_id = await conn.fetchval(
            """INSERT INTO atelier_versions (work_id, parent_id, segments, params, refs, change, created_by, created_at)
               VALUES ($1, NULL, $2, $3::jsonb, '[]'::jsonb, $4, $5, $6) RETURNING id""",
            work_id, sealer.seal(json.dumps(segs, ensure_ascii=False)), json.dumps(prm), sealer.seal("她画的"), d["created_by"] or NIJIKA,
            d["created_at"])
        try:
            from . import nijika_drawings
            raw_drawing = await nijika_drawings.read_image_bytes(dict(d), sealer)
            if not raw_drawing:
                raise AtelierError("这张画的内容读不出来")
            img = await store_image(conn, raw_drawing, actor=d["created_by"] or NIJIKA, role="result", version_id=version_id,
                                    model=d["model"] or "", sent_size=d["size"] or "", prompt=prompt, sealer=sealer)
        except AtelierError:
            log.warning("atelier: 她画的 %s 读不出来，没并进画桌", d["id"])
            raise
        await conn.execute("UPDATE atelier_images SET created_at = $2 WHERE id = $1", img["id"], d["created_at"])
        await conn.execute("UPDATE atelier_works SET cover_id = $2 WHERE id = $1", work_id, img["id"])
        await conn.execute("UPDATE nijika_drawings SET atelier_image_id = $2 WHERE id = $1", d["id"], img["id"])
    return int(img["id"])


async def backfill_nijika(conn: asyncpg.Connection, sealer: Sealer) -> int:
    """她以前画的、还没并进来的，一张张并进来。启动时跑一次，没有要并的就什么都不做。"""
    if not sealer.ready:
        return 0
    n = 0
    for r in await conn.fetch("SELECT id FROM nijika_drawings WHERE atelier_image_id IS NULL ORDER BY id"):
        try:
            if await link_drawing(conn, sealer, int(r["id"])):
                n += 1
        except AtelierError:
            continue
    return n


async def _as_drawing(conn: asyncpg.Connection, sealer: Sealer, image_id: int, *, prompt: str, actor: str) -> dict[str, Any]:
    """她用画桌画出来的一张，在 nijika_drawings 记一条零拷贝外键引用（复用 atelier_images 字节，幂等去重）。"""
    from . import nijika_drawings

    existing = await conn.fetchval("SELECT id FROM nijika_drawings WHERE atelier_image_id = $1 ORDER BY id LIMIT 1", int(image_id))
    if existing is not None:
        return {"drawing_id": int(existing), "url": nijika_drawings.image_url(int(existing))}
    row = await conn.fetchrow(
        "SELECT content_type, model, sent_size, COALESCE(NULLIF(nbytes, 0), octet_length(image), 0) AS nbytes FROM atelier_images WHERE id = $1",
        int(image_id),
    )
    mime = str(row["content_type"] or "image/png")
    did = await conn.fetchval(
        """INSERT INTO nijika_drawings (prompt, note, model, size, content_type, image, blob_key, nbytes, created_by, atelier_image_id)
           VALUES ($1, '', $2, $3, $4, NULL, NULL, $5, $6, $7) RETURNING id""",
        sealer.seal(prompt[:4000] or "画桌"), row["model"] or "", row["sent_size"] or "", mime,
        int(row["nbytes"] or 0), actor[:200], int(image_id),
    )
    return {"drawing_id": int(did), "url": nijika_drawings.image_url(did)}


# ---------- 给 agent 用：起草、画、改 ----------

_IMG_URL_RE = re.compile(r"^/api/(?:(atelier)/images/(\d+)/image|nijika/(drawings)/(\d+)/image|chat/(files)/([\w-]+))(?:\?.*)?$")
_WEB_RE = re.compile(r"^https?://", re.I)
_LOCAL_RE = re.compile(r"^(?:file:|~|/(?!api/)|[A-Za-z]:[\\/]|\\\\)")


def _as_png(raw: bytes) -> bytes:
    """网上常见 gif、avif、bmp：能打开就转成 PNG（只取第一帧），打不开就算不是图。"""
    try:
        with Image.open(io.BytesIO(raw)) as im:
            if im.size[0] * im.size[1] > MAX_PIXELS:
                raise AtelierError("这张图的尺寸不合适")
            im.seek(0)
            im.load()
            has_alpha = im.mode in ("RGBA", "LA", "PA") or (im.mode == "P" and "transparency" in im.info)
            work = im.convert("RGBA" if has_alpha else "RGB")
    except AtelierError:
        raise
    except Exception as exc:  # noqa: BLE001 — Pillow 打不开的格式五花八门
        raise AtelierError("这个地址下回来的不是图片：要图片本身的地址（右键「复制图片地址」那种），不是网页地址") from exc
    buf = io.BytesIO()
    work.save(buf, format="PNG")
    return buf.getvalue()


async def fetch_web_image(url: str) -> bytes:
    """下一张网上的图。命中本地离线烘焙的纯净全身设定图时直接秒读；外网每一跳都查不是内网和本机；不是 jpg/png/webp 的转成 PNG。"""
    test_hosts = _fetch_transport is not None
    current = url.strip()
    if not test_hosts:
        hooks = domain_registry.get_atelier_song_art_hooks()
        local_canonical = hooks.canonical_sheet_bytes_fn(current) if (hooks and hooks.canonical_sheet_bytes_fn) else None
        if local_canonical is not None:
            return local_canonical
    parts = httpx.URL(current)
    headers = {"User-Agent": _FETCH_UA, "Accept": "image/avif,image/webp,image/png,image/jpeg,image/*;q=0.8,*/*;q=0.5",
               "Referer": f"{parts.scheme}://{parts.host}/"}
    async with httpx.AsyncClient(timeout=httpx.Timeout(FETCH_TIMEOUT, connect=8.0), follow_redirects=False, trust_env=False,
                                 headers=headers, transport=_fetch_transport) as client:
        for _ in range(FETCH_REDIRECTS + 1):
            try:
                await asyncio.to_thread(wish_radar.validate_public_url, current, allow_offline_test_host=test_hosts)
            except wish_radar.SSRFBlockedError as exc:
                raise AtelierError(f"这个地址不能下：{exc}") from exc
            try:
                async with client.stream("GET", current) as resp:
                    if resp.status_code in (301, 302, 303, 307, 308):
                        loc = resp.headers.get("location", "").strip()
                        if not loc:
                            raise AtelierError("这个地址跳转到了空地址")
                        current = str(httpx.URL(current).join(loc))
                        continue
                    if resp.status_code != 200:
                        raise AtelierError(f"这个地址下不来（HTTP {resp.status_code}），可能要登录或不让外站拿")
                    length = resp.headers.get("content-length", "")
                    if length.isdigit() and int(length) > ORIGINAL_MAX:
                        raise AtelierError(f"图片要在 {ORIGINAL_MAX // (1024 * 1024)}MB 以内", status=413)
                    buf = bytearray()
                    async for chunk in resp.aiter_bytes():
                        buf += chunk
                        if len(buf) > ORIGINAL_MAX:
                            raise AtelierError(f"图片要在 {ORIGINAL_MAX // (1024 * 1024)}MB 以内", status=413)
            except httpx.HTTPError as exc:
                raise AtelierError(f"这个地址下不来：{type(exc).__name__}") from exc
            raw = bytes(buf)
            return raw if space_wallpaper.sniff_image(raw) else _as_png(raw)
    raise AtelierError("这个地址跳转太多次了")


_IMAGE_HINT = ("认不出这是哪张图：给画桌图的编号、https:// 开头的网上图片地址，"
               "或者 /api/atelier/images/…、/api/nijika/drawings/…、/api/chat/files/… 的地址。"
               f"一次要放多张时，传一个列表（最多 {MAX_INPUT_IMAGES} 张），这几张会一起交给生图")
_TOO_MANY = f"一次最多放 {MAX_INPUT_IMAGES} 张。多出来的不会悄悄丢掉，请少放几张再试"
_REF_SPLIT = re.compile(r"[\s,，、]+")


async def prepare_image(conn: asyncpg.Connection, sealer: Sealer, ref: Any) -> dict[str, Any]:
    """认出「这张」是哪一张，先不写入画桌。网上的图在这里下完。

    返回 {"id": 已有的画桌图}、{"raw": 待存的字节}（网上的图、对话里他发的图），
    或 {"drawing_id": 她画过、还没并进画桌的那张}。好几张由调用方一次收齐，再在同一个事务里写入。"""
    if isinstance(ref, (list, tuple)):
        raise AtelierError(f"这是好几张图：传一个列表（最多 {MAX_INPUT_IMAGES} 张），不要只塞进一张里")
    if isinstance(ref, int) or (isinstance(ref, str) and str(ref).strip().isdigit()):
        image_id = int(ref)
        if not await conn.fetchval("SELECT 1 FROM atelier_images WHERE id = $1", image_id):
            raise AtelierError("画桌里没有这张图", status=404)
        return {"id": image_id}
    text = str(ref or "").strip()
    if _WEB_RE.match(text):
        return {"raw": await fetch_web_image(text)}
    m = _IMG_URL_RE.match(text)
    if not m:
        if _LOCAL_RE.match(text):
            raise AtelierError("这是你电脑上的文件路径，箱庭在云上读不到：给这张图在网上的 https 地址；"
                               "或者先在回复里用 Markdown 图片把它发进对话，下一轮用对话里的 /api/chat/files/<id>")
        raise AtelierError(_IMAGE_HINT)
    if m.group(1):
        return await prepare_image(conn, sealer, int(m.group(2)))
    if m.group(3):
        drawing_id = int(m.group(4))
        linked = await conn.fetchval("SELECT atelier_image_id FROM nijika_drawings WHERE id = $1", drawing_id)
        if linked:
            return {"id": int(linked)}
        if not await conn.fetchval("SELECT 1 FROM nijika_drawings WHERE id = $1", drawing_id):
            raise AtelierError("没有这张画", status=404)
        return {"drawing_id": drawing_id}
    row = await conn.fetchrow("SELECT mime, size, data, blob_key FROM chat_files WHERE id = $1", m.group(6))
    if row is None or not str(row["mime"] or "").startswith("image/"):
        raise AtelierError("对话里没有这张图", status=404)
    try:
        raw = await blobstore.read_chat_file(row, sealer=sealer)
    except blobstore.BlobError as exc:
        raise AtelierError(blobstore.CHAT_FILE_UNAVAILABLE, status=503) from exc
    if raw is None:
        raise AtelierError("对话里没有这张图", status=404)
    return {"raw": raw}


async def materialize_image(conn: asyncpg.Connection, sealer: Sealer, prepared: dict[str, Any], *, actor: str) -> int:
    """把 prepare_image 的结果收成画桌图编号。已有的直接用；新的写在调用方的事务里。"""
    if prepared.get("id"):
        return int(prepared["id"])
    if prepared.get("drawing_id"):
        linked = await link_drawing(conn, sealer, int(prepared["drawing_id"]))
        if not linked:
            raise AtelierError("没有这张画", status=404)
        return linked
    raw = prepared.get("raw")
    if not raw:
        raise AtelierError(_IMAGE_HINT)
    up = await store_image(conn, raw, actor=actor, role="upload", sealer=sealer)
    return int(up["id"])


async def resolve_image(conn: asyncpg.Connection, sealer: Sealer, ref: Any, *, actor: str) -> int:
    """agent 说「这张」时给的东西 → 画桌里的图编号。认：画桌图编号、/api/atelier/images/<id>/image、
    /api/nijika/drawings/<id>/image（她以前画的，没并过的现在并）、/api/chat/files/<id>（对话里他发的图，拷一份进画桌）、
    https://…（网上的图，下下来存一份进画桌）。多张不要走这里，走 agent_draw 的列表。"""
    return await materialize_image(conn, sealer, await prepare_image(conn, sealer, ref), actor=actor)


def _is_one_image(text: str) -> bool:
    """整段就是一张：编号、站内地址，或只有一个 https:// 的网上地址（问号里的逗号不拆开）。"""
    s = text.strip()
    if not s or re.search(r"[\s，、]", s):
        return False
    if s.isdigit() or _IMG_URL_RE.match(s):
        return True
    return bool(_WEB_RE.match(s) and len(re.findall(r"https?://", s, re.I)) == 1)


def _expand_image_token(item: Any) -> list[Any]:
    if not isinstance(item, str):
        return [] if item in (None, "", 0, False) else [item]
    text = item.strip()
    if len(text) >= 2 and text[0] == text[-1] and text[0] in "'\"":
        text = text[1:-1].strip()
    if not text:
        return []
    if _is_one_image(text):
        return [text]
    parts = [p.strip().strip("'\"") for p in _REF_SPLIT.split(text)]
    return [p for p in parts if p]


def _image_items(raw: Any) -> list[Any]:
    """image / refs：一个地址或编号，或最多 MAX_INPUT_IMAGES（16）张的一串。

    列表、JSON 数组字符串、逗号或空白隔开的一行都行。空的返回空列表。
    超过上限整单拒绝，不悄悄只留前面几张。单独一条 https 地址原样返回，不拆开。"""
    if raw in (None, "", 0, False):
        return []
    if isinstance(raw, str):
        text = raw.strip()
        if len(text) >= 2 and text[0] == "[" and text[-1] == "]":
            parsed: Any = None
            for candidate in (text, text.replace("'", '"')):
                try:
                    parsed = json.loads(candidate)
                    break
                except ValueError:
                    parsed = None
            if isinstance(parsed, list):
                raw = parsed
            elif _is_one_image(text):
                return [text]
        elif _is_one_image(text):
            return [text]
    items = list(raw) if isinstance(raw, (list, tuple)) else _expand_image_token(raw)
    out: list[Any] = []
    for item in items:
        out.extend(_expand_image_token(item) if isinstance(item, str) else ([] if item in (None, "", 0, False) else [item]))
    if len(out) > MAX_INPUT_IMAGES:
        raise AtelierError(_TOO_MANY)
    return out


async def store_named_images(conn: asyncpg.Connection, sealer: Sealer, raw: Any, *, actor: str) -> list[dict[str, Any]]:
    """把一张或几张地址收进画桌。先全部认出来（网上的图下完），再在同一个事务里写入：中途失败一张都不留。"""
    items = _image_items(raw)
    if not items:
        raise AtelierError(_IMAGE_HINT)
    prepared = [await prepare_image(conn, sealer, item) for item in items]
    async with conn.transaction():
        ids = [await materialize_image(conn, sealer, item, actor=actor) for item in prepared]
        rows = await conn.fetch(
            """SELECT id, version_id, role, width, height, nbytes, model, elapsed_ms, starred_at, created_at
                 FROM atelier_images WHERE id = ANY($1::bigint[])""", ids)
    by_id = {int(row["id"]): row for row in rows}
    missing = [i for i in ids if i not in by_id]
    if missing:
        raise AtelierError("引用的图不在了", status=404)
    return [_image_out(by_id[i]) for i in ids]


def caller_kind(who: Principal) -> str:
    """owner：本人；nijika：虹夏（按她每天的限额直接画）；agent：别的钥匙（起草的要等本人点头）。"""
    if who.kind == "owner":
        return "owner"
    if who.can("nijika"):
        return "nijika"
    return "agent"


async def agent_draw(st: Any, who: Principal, *, segments: Any = None, instruction: str = "", image: Any = None,
                     refs: Any = None, version_id: int = 0, work_id: int = 0, params: Any = None, title: str = "", note: str = "",
                     wait: bool = True) -> dict[str, Any]:
    """agent 画一张或改一张。
    - 给 image 一张（编号或地址）：拿那张当底图改；instruction 写改成什么（交给网关的就是这句话）。
    - 给 image 一个列表（2 到 16 张）：全部当参考图，按原顺序一起交给生图。不拼成一张，也不只取第一张。
      每张可以是 https 网上图片、画桌图编号，或 /api/atelier/images/…、/api/nijika/drawings/…、/api/chat/files/…。
    - 给 refs（一张或几张）：同样当参考图，和 image 合起来最多 16 张。多了会说一声，不会悄悄丢掉后面的。
    - 给 version_id：在那一版下面改提示词（segments 里给要换的段，没给的沿用）再画。
    - 都不给：新开一个作品（segments 或 instruction 当主体）。
    虹夏：直接排队并等画完（最多 AGENT_WAIT 秒），按她每天的限额；别的 agent：只起草，等本人在画桌上点「画」。
    几张新图、这一版和排队写在同一个事务里：有一张认不出来就整单都不留。"""
    from . import nijika_drawings

    kind = caller_kind(who)
    actor = NIJIKA if kind == "nijika" else who.actor
    image_list = _image_items(image)
    ref_srcs = (image_list if len(image_list) > 1 else []) + _image_items(refs)
    base_src = image_list[0] if len(image_list) == 1 else None
    if (1 if base_src is not None else 0) + len(ref_srcs) > MAX_INPUT_IMAGES:
        raise AtelierError(_TOO_MANY)
    async with st.pool.acquire() as conn:
        # 先下网上的图、认站内的图，再开事务写库。下载不放进事务里，免得占着连接干等。
        base_pending = await prepare_image(conn, st.sealer, base_src) if base_src is not None else None
        ref_pending = [await prepare_image(conn, st.sealer, item) for item in ref_srcs]
        async with conn.transaction():
            base_image = await materialize_image(conn, st.sealer, base_pending, actor=actor) if base_pending else 0
            ref_ids = [await materialize_image(conn, st.sealer, item, actor=actor) for item in ref_pending]
            parent = 0
            if base_image:
                parent = int(await conn.fetchval("SELECT coalesce(version_id, 0) FROM atelier_images WHERE id = $1", base_image) or 0)
            elif version_id:
                parent = int(version_id)
            elif work_id:
                parent = int(await conn.fetchval("SELECT max(id) FROM atelier_versions WHERE work_id = $1", int(work_id)) or 0)
                if not parent:
                    raise AtelierError("没有这个作品", status=404)
            text = str(instruction or "").strip()
            new_refs = [{"image_id": i, "role": "ref"} for i in ref_ids]
            if base_image:
                segs = normalize_segments({"subject": text} if text else (segments or {}))
                use_refs: list[dict[str, Any]] | None = [{"image_id": base_image, "role": "base"}] + new_refs
            else:
                segs = None if segments is None and not text else normalize_segments(segments or {"subject": text})
                use_refs = None
                if new_refs:   # 给了参考图：沿用那一版的底图和蒙版，参考图换成这次给的
                    kept = []
                    if parent:
                        kept = [r for r in _version_out(await _version_row(conn, parent), st.sealer)["refs"] if r["role"] in ("base", "mask")]
                    use_refs = [{"image_id": r["image_id"], "role": r["role"]} for r in kept] + new_refs
            if (sum(1 for r in (use_refs or []) if r["role"] in ("base", "ref"))) > MAX_INPUT_IMAGES:
                raise AtelierError(_TOO_MANY)
            if kind == "nijika":
                req_n = int((params or {}).get("n") or 1)
                if parent and not (params and params.get("n")):
                    p_row = await conn.fetchrow("SELECT params FROM atelier_versions WHERE id = $1", parent)
                    if p_row:
                        p_params = p_row["params"] if isinstance(p_row["params"], dict) else json.loads(p_row["params"])
                        req_n = int(p_params.get("n") or 1)
                used = await nijika_drawings.drawn_today(conn)
                if used + req_n > nijika_drawings.DAILY_LIMIT:
                    return {"ok": False, "error": f"今天已经画了 {used} 张，再画 {req_n} 张就超过每天 {nijika_drawings.DAILY_LIMIT} 张了"}
            if parent:
                saved = await save_version(conn, st.sealer, parent_id=parent, segments=segs, params=params, refs=use_refs, actor=actor)
            else:
                if not (segs and any(segs.values())):
                    raise AtelierError("要写画什么（segments 或 instruction）")
                saved = await create_work(conn, st.sealer, title=title, segments=segs, params=params, refs=use_refs, actor=actor)
                if kind == "nijika":
                    await conn.execute("UPDATE atelier_works SET author = $2 WHERE id = $1", saved["work_id"], NIJIKA)
            job = await enqueue(conn, saved["version_id"], actor=actor, purpose="image.nijika" if kind == "nijika" else PURPOSE,
                                awaiting=kind == "agent", note=note, sealer=st.sealer)
    out: dict[str, Any] = {"ok": True, "work_id": saved["work_id"], "version_id": saved["version_id"], "job": job,
                           "atelier_url": f"#/space/atelier?work={saved['work_id']}&v={saved['version_id']}"}
    _changed(saved["work_id"])
    if kind == "agent":
        out["awaiting"] = True
        out["message"] = "起草好了，等他在画桌上点「画」才会画"
        return out
    kick(st)
    if not wait:
        return out
    loop = asyncio.get_running_loop()
    deadline = loop.time() + AGENT_WAIT
    state = job["state"]
    while loop.time() < deadline:
        await asyncio.sleep(1.0)
        async with st.pool.acquire() as conn:
            state = await conn.fetchval("SELECT state FROM atelier_jobs WHERE id = $1", job["id"])
        if state not in OPEN_STATES:
            break
    async with st.pool.acquire() as conn:
        j = await conn.fetchrow("SELECT * FROM atelier_jobs WHERE id = $1", job["id"])
        imgs = await conn.fetch("SELECT id, prompt FROM atelier_images WHERE version_id = $1 AND role = 'result' ORDER BY id", saved["version_id"])
        images = []
        for im in imgs:
            item = {"image_id": int(im["id"]), "atelier_image_url": image_url(im["id"])}
            if kind == "nijika":
                item |= await _as_drawing(conn, st.sealer, int(im["id"]), prompt=st.sealer.open(im["prompt"]) if im["prompt"] else "",
                                          actor=who.actor)
            chat_src = item.get("url") or item["atelier_image_url"]
            item["markdown"] = f"![图片]({chat_src})"
            images.append(item)
    out.update({"job": _job_out(j), "images": images})
    if j["state"] in OPEN_STATES:
        out["message"] = "还在画，过一会儿用 op=get 看"
    elif j["state"] == "failed":
        out["ok"] = bool(images)
        out["error"] = j["error"]
    return out


async def agent_get(conn: asyncpg.Connection, sealer: Sealer, work_id: int) -> dict[str, Any]:
    """给 agent 看的作品：每版的改动、提示词、图的编号和地址（不带字节）。"""
    full = await get_work(conn, sealer, work_id)
    return {"work": full["work"], "today": full["today"], "versions": [
        {"id": v["id"], "parent_id": v["parent_id"], "change": v["change"], "segments": v["segments"], "params": v["params"],
         "job": v["job"], "images": [{"image_id": im["id"], "url": im["url"], "picks": im["picks"]} for im in v["images"]]}
        for v in full["versions"]]}


# ---------- 导出、导入：PNG 里带着提示词 ----------

PNG_KEY = "hakoniwa-atelier"


async def export_png(conn: asyncpg.Connection, sealer: Sealer, image_id: int, *, state: Any = None) -> tuple[bytes, str]:
    """导出一张：PNG，tEXt 里存这一版的分段、参数、抽到了什么。拖回画桌能还原（import_image）。"""
    from PIL import PngImagePlugin

    row = await conn.fetchrow(
        """SELECT i.image, i.blob_key, i.gallery_media_id, i.picks, i.model, v.segments, v.params, w.title FROM atelier_images i
             LEFT JOIN atelier_versions v ON v.id = i.version_id LEFT JOIN atelier_works w ON w.id = v.work_id WHERE i.id = $1""",
        int(image_id))
    if row is None:
        raise AtelierError("没有这张图", status=404)
    raw_bytes = await blobstore.read_or_fallback(
        row["blob_key"], row["image"], "atelier_images",
        sealer=sealer, blob_dir=getattr(getattr(state, "settings", None), "blob_dir", None),
    )
    if raw_bytes is None and row["gallery_media_id"] and state is not None:
        fetched = await _fetch_gphotos_bytes(conn, int(row["gallery_media_id"]), state)
        if fetched is not None:
            raw_bytes = fetched[0]
    if raw_bytes is None:
        raise AtelierError("没有这张图", status=404)
    meta = {
        "v": 1,
        "title": sealer.open(row["title"]) if row["title"] else "",
        "segments": normalize_segments(_open_json(sealer, row["segments"], {})) if row["segments"] else {},
        "params": (row["params"] if isinstance(row["params"], dict) else json.loads(row["params"] or "{}")) if row["params"] else {},
        "picks": _open_json(sealer, row["picks"], []) if row["picks"] else [],
        "model": row["model"] or "",
    }
    info = PngImagePlugin.PngInfo()
    info.add_itxt(PNG_KEY, json.dumps(meta, ensure_ascii=False))
    with Image.open(io.BytesIO(raw_bytes)) as im:
        im.load()
        out = io.BytesIO()
        im.save(out, format="PNG", pnginfo=info)
    return out.getvalue(), meta["title"] or f"画桌-{image_id}"


def read_png_meta(raw: bytes) -> dict[str, Any] | None:
    try:
        with Image.open(io.BytesIO(raw)) as im:
            text = (getattr(im, "text", None) or {}).get(PNG_KEY) or im.info.get(PNG_KEY)
    except Exception:  # noqa: BLE001
        return None
    if not text:
        return None
    try:
        meta = json.loads(text)
    except ValueError:
        return None
    return meta if isinstance(meta, dict) else None


async def import_image(conn: asyncpg.Connection, sealer: Sealer, raw: bytes, *, actor: str) -> dict[str, Any]:
    """导入一张图：带画桌提示词的（导出过的），还原成一个作品，图就是第一版画出来的那张；
    别的图开一个新作品，拿它当底图。"""
    meta = read_png_meta(raw)
    if meta:
        made = await create_work(conn, sealer, title=str(meta.get("title") or ""), segments=meta.get("segments") or {},
                                 params={k: v for k, v in (meta.get("params") or {}).items() if k in DEFAULT_PARAMS} or None, actor=actor)
        img = await store_image(conn, raw, actor=actor, role="result", version_id=made["version_id"], model=str(meta.get("model") or ""),
                                picks=meta.get("picks") or None, sealer=sealer)
        await conn.execute("UPDATE atelier_works SET cover_id = $2 WHERE id = $1", made["work_id"], img["id"])
        await conn.execute("UPDATE atelier_versions SET change = $2 WHERE id = $1", made["version_id"], sealer.seal("导入的"))
        return made | {"restored": True}
    up = await store_image(conn, raw, actor=actor, role="upload", sealer=sealer)
    made = await create_work(conn, sealer, title="导入的图", segments={}, refs=[{"image_id": up["id"], "role": "base"}], actor=actor)
    return made | {"restored": False}


# ---------- 别的动作 ----------

async def mount(conn: asyncpg.Connection, image_id: int, *, actor: str, state: Any = None) -> dict[str, Any]:
    """挂成新空间壁纸：走 space_wallpaper.put_image，上一张能回退。超过壁纸 4MB 上限的先转 WebP。"""
    from .nijika_drawings import shrink_if_needed

    found = await image_bytes(conn, image_id, state=state)
    if found is None:
        raise AtelierError("没有这张图", status=404)
    try:
        hung = await space_wallpaper.put_image(
            conn, shrink_if_needed(found[0]), actor=actor,
            sealer=getattr(state, "sealer", None),
            blob_dir=getattr(getattr(state, "settings", None), "blob_dir", None),
        )
    except space_wallpaper.WallpaperError as exc:
        raise AtelierError(str(exc), status=exc.status) from exc
    return hung | {"image_id": int(image_id)}


async def star(conn: asyncpg.Connection, image_id: int, on: bool) -> dict[str, Any]:
    row = await conn.fetchrow(
        """UPDATE atelier_images SET starred_at = CASE WHEN $2 THEN coalesce(starred_at, now()) ELSE NULL END WHERE id = $1
           RETURNING id, version_id, role, width, height, nbytes, model, elapsed_ms, starred_at, created_at""",
        int(image_id), bool(on))
    if row is None:
        raise AtelierError("没有这张图", status=404)
    return _image_out(row)


async def delete_result_image(conn: asyncpg.Connection, image_id: int, *, state: Any = None) -> dict[str, Any]:
    """永久删除一张画桌成图（含曲绘、虹夏画作与本人画桌图），并同步清理关联记录、本地 blob 与谷歌相册「箱庭」专辑项。"""
    iid = int(image_id)
    row = await conn.fetchrow(
        """SELECT i.id, i.version_id, i.blob_key, i.thumb_blob_key, i.gallery_media_id, v.work_id, w.author
             FROM atelier_images i
             JOIN atelier_versions v ON v.id = i.version_id
             JOIN atelier_works w ON w.id = v.work_id
            WHERE i.id = $1 AND i.role = 'result'""",
        iid,
    )
    if row is None:
        raise AtelierError("没有这张图", status=404)

    hooks = domain_registry.get_atelier_song_art_hooks()
    if str(row["author"] or "") == "song_art" and hooks and hooks.delete_song_art_image_fn:
        try:
            return await hooks.delete_song_art_image_fn(state, conn, iid)
        except ValueError as exc:
            raise AtelierError(str(exc), status=404) from exc

    vid = int(row["version_id"])
    wid = int(row["work_id"])
    bkey = str(row["blob_key"] or "")
    tkey = str(row["thumb_blob_key"] or "")
    gmid = int(row["gallery_media_id"] or 0)
    drawing_ids: list[int] = []
    drawing_bkeys: list[str] = []

    async with conn.transaction():
        await conn.execute("SELECT id FROM atelier_works WHERE id = $1 FOR UPDATE", wid)
        drows = await conn.fetch(
            "SELECT id, blob_key FROM nijika_drawings WHERE atelier_image_id = $1 FOR UPDATE",
            iid,
        )
        drawing_ids = [int(r["id"]) for r in drows]
        drawing_bkeys = [str(r["blob_key"]) for r in drows if r["blob_key"]]
        if drawing_ids:
            for did in drawing_ids:
                await gallery_runtime_adapter.clear_trash_entry(conn, kind="draw", local_key=str(did), st=state)
            await conn.execute("DELETE FROM nijika_drawings WHERE id = ANY($1::bigint[])", drawing_ids)
        if hooks and hooks.cleanup_image_refs_fn:
            await hooks.cleanup_image_refs_fn(conn, iid)
        await conn.execute("UPDATE atelier_works SET cover_id = NULL WHERE id = $1 AND cover_id = $2", wid, iid)
        await conn.execute("DELETE FROM atelier_images WHERE id = $1", iid)

        rem_in_ver = await conn.fetchval("SELECT count(*) FROM atelier_images WHERE version_id = $1", vid)
        open_jobs_ver = await conn.fetchval(
            "SELECT count(*) FROM atelier_jobs WHERE version_id = $1 AND state IN ('queued', 'running')",
            vid,
        )
        if not rem_in_ver and not open_jobs_ver:
            await conn.execute("DELETE FROM atelier_versions WHERE id = $1", vid)

        rem_vers = await conn.fetchval("SELECT count(*) FROM atelier_versions WHERE work_id = $1", wid)
        if not rem_vers:
            await conn.execute("DELETE FROM atelier_works WHERE id = $1", wid)
        else:
            next_cover = await conn.fetchval(
                """SELECT i.id FROM atelier_images i
                     JOIN atelier_versions v ON v.id = i.version_id
                    WHERE v.work_id = $1 AND i.role = 'result'
                    ORDER BY i.id DESC LIMIT 1""",
                wid,
            )
            await conn.execute(
                "UPDATE atelier_works SET cover_id = coalesce(cover_id, $2), updated_at = now() WHERE id = $1",
                wid, next_cover,
            )

    blob_dir = getattr(getattr(state, "settings", None), "blob_dir", None)
    for key, kind in ((bkey, "atelier_images"), (tkey, "atelier_thumbs")):
        if not key:
            continue
        try:
            still_used = await conn.fetchval(
                "SELECT 1 FROM atelier_images WHERE blob_key = $1 OR thumb_blob_key = $1 LIMIT 1",
                key,
            )
            if not still_used:
                p = blobstore.blob_path(key, kind, blob_dir=blob_dir)
                if p.exists():
                    p.unlink(missing_ok=True)
        except OSError:
            log.debug("atelier: 清理本地 blob %s 跳过", key, exc_info=True)
    for key in drawing_bkeys:
        try:
            still_used = await conn.fetchval("SELECT 1 FROM nijika_drawings WHERE blob_key = $1 LIMIT 1", key)
            if not still_used:
                p = blobstore.blob_path(key, "nijika_drawings", blob_dir=blob_dir)
                if p.exists():
                    p.unlink(missing_ok=True)
        except OSError:
            log.debug("atelier: 清理画作 blob %s 跳过", key, exc_info=True)

    gp_res: dict[str, Any] = {"purged": 0, "gphotos_removed": False, "gphotos_note": ""}
    if state is not None and getattr(state, "sealer", None) is not None:
        kind_keys = [("drawing", str(d)) for d in drawing_ids]
        gp_res = await gallery_runtime_adapter.purge_media(
            conn,
            state,
            gallery_media_ids=[gmid] if gmid else [],
            kind_keys=kind_keys,
        )

    _changed(wid)
    return {
        "ok": True,
        "image_id": iid,
        "deleted": True,
        "drawing_ids": drawing_ids,
        "gphotos_removed": bool(gp_res.get("gphotos_removed")),
        "gphotos_note": str(gp_res.get("gphotos_note") or ""),
    }


async def _read_upload(request: Request) -> bytes:
    ctype = (request.headers.get("content-type") or "").split(";")[0].strip().lower()
    length = request.headers.get("content-length")
    limit = ORIGINAL_MAX * 2 if ctype == "application/json" else ORIGINAL_MAX
    if length and length.isdigit() and int(length) > limit:
        raise AtelierError(f"图片要在 {ORIGINAL_MAX // (1024 * 1024)}MB 以内", status=413)
    if ctype == "application/json":
        try:
            payload = await request.json()
        except Exception as exc:
            raise AtelierError("需要一张 jpg、png 或 webp") from exc
        field = payload.get("image_base64") if isinstance(payload, dict) else None
        if not isinstance(field, str) or not field.strip():
            raise AtelierError("需要一张 jpg、png 或 webp")
        try:
            return space_wallpaper._decode_b64(field)
        except space_wallpaper.WallpaperError as exc:
            raise AtelierError(str(exc)) from exc
    return await request.body()


# ---------- 路由 ----------

def build_routes(*, api_wrap: Any, state: Any, json_fn: Any, body_fn: Any) -> list[Route]:
    def fail(exc: AtelierError) -> Response:
        return json_fn(exc.status, {"error": "atelier", "detail": str(exc)})

    def _int(value: Any, default: int = 0) -> int:
        try:
            return int(value)
        except (TypeError, ValueError):
            return default

    @api_wrap(("read", "nijika"))
    async def api_works(request: Request, who: Principal) -> Response:
        qp = request.query_params
        async with state.pool.acquire() as conn:
            out = await list_works(conn, state.sealer, q=qp.get("q") or "", author=qp.get("author") or "",
                                   limit=_int(qp.get("limit"), 40), archived=qp.get("archived") == "1",
                                   starred=qp.get("starred") == "1")
        return json_fn(200, out)

    @api_wrap("write")
    async def api_work_create(request: Request, who: Principal) -> Response:
        body = await body_fn(request)
        try:
            async with state.pool.acquire() as conn:
                made = await create_work(conn, state.sealer, title=body.get("title") or "", segments=body.get("segments"),
                                         params=body.get("params"), refs=body.get("refs"), actor=who.actor)
                out = await get_work(conn, state.sealer, made["work_id"])
        except AtelierError as exc:
            return fail(exc)
        _changed(made["work_id"])
        return json_fn(200, out | {"version_id": made["version_id"]})

    @api_wrap(("read", "nijika"))
    async def api_work_get(request: Request, who: Principal) -> Response:
        try:
            async with state.pool.acquire() as conn:
                out = await get_work(conn, state.sealer, _int(request.path_params["work_id"]))
        except AtelierError as exc:
            return fail(exc)
        return json_fn(200, out)

    @api_wrap("write")
    async def api_work_update(request: Request, who: Principal) -> Response:
        body = await body_fn(request)
        work_id = _int(request.path_params["work_id"])
        async with state.pool.acquire() as conn:
            row = await conn.fetchrow("SELECT id FROM atelier_works WHERE id = $1", work_id)
            if row is None:
                return fail(AtelierError("没有这个作品", status=404))
            if "title" in body:
                name = str(body.get("title") or "").strip()[:TITLE_MAX] or "未命名"
                await conn.execute("UPDATE atelier_works SET title = $2, updated_at = now() WHERE id = $1", work_id, state.sealer.seal(name))
            if "archived" in body:
                await conn.execute("UPDATE atelier_works SET archived_at = CASE WHEN $2 THEN now() ELSE NULL END WHERE id = $1",
                                   work_id, bool(body.get("archived")))
            out = await get_work(conn, state.sealer, work_id)
        _changed(work_id)
        return json_fn(200, out)

    @api_wrap("write")
    async def api_version_save(request: Request, who: Principal) -> Response:
        """在 parent_id 下面存一版；generate=true 时存完就排队画（画桌上点「生成」走这一条）。
        生成只有本人能点（外部 agent 发起的生成要等用户确认，阶段 3 再接）。"""
        body = await body_fn(request)
        generate = bool(body.get("generate"))
        if generate and who.kind != "owner" and not who.can("nijika"):
            return json_fn(403, {"error": "forbidden", "detail": "生成要本人或虹夏操作"})
        try:
            async with state.pool.acquire() as conn:
                saved = await save_version(conn, state.sealer, parent_id=_int(body.get("parent_id")),
                                           segments=body.get("segments"), params=body.get("params"),
                                           refs=body.get("refs"), actor=who.actor, in_place=bool(body.get("in_place")))
                job = await enqueue(conn, saved["version_id"], actor=who.actor) if generate else None
                out = await get_work(conn, state.sealer, saved["work_id"])
        except AtelierError as exc:
            return fail(exc)
        if job:
            kick(state)
        _changed(saved["work_id"])
        return json_fn(200, out | {"version_id": saved["version_id"], "job": job})

    @api_wrap("write", owner_only=True)
    async def api_version_generate(request: Request, who: Principal) -> Response:
        body = await body_fn(request)
        version_id = _int(request.path_params["version_id"])
        try:
            async with state.pool.acquire() as conn:
                job = await enqueue(conn, version_id, n=_int(body.get("n")) or None, actor=who.actor)
                work_id = await conn.fetchval("SELECT work_id FROM atelier_versions WHERE id = $1", version_id)
        except AtelierError as exc:
            return fail(exc)
        kick(state)
        _changed(int(work_id))
        return json_fn(200, {"job": job})

    @api_wrap("write")
    async def api_job_cancel(request: Request, who: Principal) -> Response:
        try:
            async with state.pool.acquire() as conn:
                job = await cancel(conn, _int(request.path_params["job_id"]), sealer=getattr(state, "sealer", None))
        except AtelierError as exc:
            return fail(exc)
        _changed()
        return json_fn(200, {"job": job})

    @api_wrap(("read", "nijika"))
    async def api_image(request: Request, who: Principal) -> Response:
        image_id = _int(request.path_params["image_id"])
        thumb = request.query_params.get("thumb") == "1"
        eff_sealer = getattr(state, "sealer", None)
        eff_blob_dir = getattr(getattr(state, "settings", None), "blob_dir", None)
        found: tuple[bytes, str] | None = None
        if thumb:
            async with state.pool.acquire() as conn:
                trow = await conn.fetchrow(
                    "SELECT thumb, thumb_blob_key FROM atelier_images WHERE id = $1",
                    image_id,
                )
            if trow is None:
                return json_fn(404, {"error": "not_found", "detail": "没有这张图"})
            tbytes = await blobstore.read_or_fallback(
                trow["thumb_blob_key"], trow["thumb"], "atelier_thumbs", sealer=eff_sealer, blob_dir=eff_blob_dir
            )
            if tbytes:
                return await http_core.private_media(request, tbytes, "image/webp")
        async with state.pool.acquire() as conn:
            row = await conn.fetchrow(
                "SELECT image, blob_key, nbytes, content_type, gallery_media_id FROM atelier_images WHERE id = $1",
                image_id,
            )
        if row is None:
            return json_fn(404, {"error": "not_found", "detail": "没有这张图"})
        try:
            ibytes = await local_original(row, sealer=eff_sealer, blob_dir=eff_blob_dir)
        except blobstore.BlobError as exc:
            return json_fn(503, {"error": "unavailable", "detail": str(exc)})
        if ibytes is not None:
            found = (ibytes, row["content_type"])
        if found is None and row["gallery_media_id"]:
            found = await _fetch_gphotos_bytes(None, int(row["gallery_media_id"]), state)
        if found is None:
            return json_fn(404, {"error": "not_found", "detail": "没有这张图"})
        return await http_core.private_media(request, found[0], found[1])

    @api_wrap("write")
    async def api_image_upload(request: Request, who: Principal) -> Response:
        """上传一张图，或按地址收 1 到 16 张（https 网上图片、画桌编号、站内 /api/atelier/images|nijika/drawings|chat/files）。
        多张在同一个事务里写入，返回 {"images": [...]}；一张时仍返回原来的那一条记录。"""
        ctype = (request.headers.get("content-type") or "").split(";")[0].strip().lower()
        try:
            if ctype == "application/json":
                length = request.headers.get("content-length")
                if length and length.isdigit() and int(length) > ORIGINAL_MAX * 2:
                    raise AtelierError(f"图片要在 {ORIGINAL_MAX // (1024 * 1024)}MB 以内", status=413)
                try:
                    payload = await request.json()
                except Exception as exc:
                    raise AtelierError("需要一张 jpg、png 或 webp") from exc
                if not isinstance(payload, dict):
                    raise AtelierError("需要一张 jpg、png 或 webp")
                if isinstance(payload.get("image_base64"), str) and payload["image_base64"].strip():
                    try:
                        raw = space_wallpaper._decode_b64(payload["image_base64"])
                    except space_wallpaper.WallpaperError as exc:
                        raise AtelierError(str(exc)) from exc
                    async with state.pool.acquire() as conn:
                        return json_fn(200, await store_image(conn, raw, actor=who.actor, role="upload", sealer=state.sealer))
                if any(key in payload for key in ("url", "urls", "image")):
                    named = payload["urls"] if "urls" in payload else payload["url"] if "url" in payload else payload.get("image")
                    async with state.pool.acquire() as conn:
                        images = await store_named_images(conn, state.sealer, named, actor=who.actor)
                    return json_fn(200, images[0] if len(images) == 1 else {"images": images})
                raise AtelierError("需要一张 jpg、png 或 webp，或图片地址")
            raw = await _read_upload(request)
            async with state.pool.acquire() as conn:
                out = await store_image(conn, raw, actor=who.actor, role="upload", sealer=state.sealer)
        except AtelierError as exc:
            return fail(exc)
        return json_fn(200, out)

    @api_wrap("write", owner_only=True)
    async def api_image_mount(request: Request, who: Principal) -> Response:
        try:
            async with state.pool.acquire() as conn:
                out = await mount(conn, _int(request.path_params["image_id"]), actor=who.actor, state=state)
        except AtelierError as exc:
            return fail(exc)
        return json_fn(200, out)

    @api_wrap("write")
    async def api_image_star(request: Request, who: Principal) -> Response:
        body = await body_fn(request)
        try:
            async with state.pool.acquire() as conn:
                out = await star(conn, _int(request.path_params["image_id"]), body.get("on", True) is not False)
        except AtelierError as exc:
            return fail(exc)
        _changed()
        return json_fn(200, out)

    @api_wrap("write", owner_only=True)
    async def api_image_delete(request: Request, who: Principal) -> Response:
        if who.via == "viewer" or not viewer.writes_allowed():
            return json_fn(403, {"ok": False, "error": "read_only", "detail": "只读旁观不能删图"})
        try:
            async with state.pool.acquire() as conn:
                out = await delete_result_image(conn, _int(request.path_params["image_id"]), state=state)
        except AtelierError as exc:
            return fail(exc)
        return json_fn(200, out)

    @api_wrap(("read", "nijika"))
    async def api_materials(request: Request, who: Principal) -> Response:
        async with state.pool.acquire() as conn:
            return json_fn(200, await list_materials(conn, state.sealer))

    @api_wrap("write")
    async def api_material_save(request: Request, who: Principal) -> Response:
        body = await body_fn(request)
        try:
            async with state.pool.acquire() as conn:
                out = await save_material(conn, state.sealer, segment=body.get("segment") or "", name=body.get("name") or "",
                                          body=body.get("body") or "", actor=who.actor)
        except AtelierError as exc:
            return fail(exc)
        return json_fn(200, out)

    @api_wrap("write")
    async def api_material_delete(request: Request, who: Principal) -> Response:
        try:
            async with state.pool.acquire() as conn:
                await delete_material(conn, request.path_params["material_id"])
        except AtelierError as exc:
            return fail(exc)
        return json_fn(200, {"ok": True})

    @api_wrap("write")
    async def api_material_used(request: Request, who: Principal) -> Response:
        async with state.pool.acquire() as conn:
            await touch_material(conn, request.path_params["material_id"])
        return json_fn(200, {"ok": True})

    @api_wrap(("read", "nijika"))
    async def api_results(request: Request, who: Principal) -> Response:
        qp = request.query_params
        before_raw = qp.get("before_id")
        before_id = _int(before_raw, 0) if before_raw else 0
        featured = str(qp.get("featured") or "").strip().lower() in ("1", "true", "yes")
        direct = str(qp.get("direct") or "").strip().lower() in ("1", "true", "yes")
        async with state.pool.acquire() as conn:
            out = await list_results(
                conn,
                state.sealer,
                limit=_int(qp.get("limit"), 300),
                scope=str(qp.get("scope") or "all"),
                before_id=before_id or None,
                q=str(qp.get("q") or ""),
                featured=featured,
                direct=direct,
                state=state,
            )
        return json_fn(200, out)

    @api_wrap("write", owner_only=True)
    async def api_job_approve(request: Request, who: Principal) -> Response:
        try:
            async with state.pool.acquire() as conn:
                job = await approve(conn, _int(request.path_params["job_id"]))
        except AtelierError as exc:
            return fail(exc)
        kick(state)
        _changed()
        return json_fn(200, {"job": job})

    @api_wrap(("read", "nijika"))
    async def api_image_export(request: Request, who: Principal) -> Response:
        try:
            async with state.pool.acquire() as conn:
                raw, title = await export_png(conn, state.sealer, _int(request.path_params["image_id"]), state=state)
        except AtelierError as exc:
            return fail(exc)
        from urllib.parse import quote
        return Response(raw, media_type="image/png", headers={
            "Content-Disposition": f"attachment; filename*=UTF-8''{quote(title[:60])}.png", "Cache-Control": "private, no-store"})

    @api_wrap("write")
    async def api_import(request: Request, who: Principal) -> Response:
        try:
            raw = await _read_upload(request)
            async with state.pool.acquire() as conn:
                made = await import_image(conn, state.sealer, raw, actor=who.actor)
                out = await get_work(conn, state.sealer, made["work_id"])
        except AtelierError as exc:
            return fail(exc)
        _changed(made["work_id"])
        return json_fn(200, out | {"version_id": made["version_id"], "restored": made["restored"]})

    @api_wrap(("read", "nijika"))
    async def api_static_walls(request: Request, who: Principal) -> Response:
        del request, who
        return json_fn(200, {"ok": True, "paths": list_present_static_wallpapers()})

    return [
        Route("/api/atelier/static-walls", api_static_walls, methods=["GET"]),
        Route("/api/atelier/jobs/{job_id:int}/approve", api_job_approve, methods=["POST"]),
        Route("/api/atelier/images/{image_id:int}/export", api_image_export, methods=["GET"]),
        Route("/api/atelier/import", api_import, methods=["POST"]),
        Route("/api/atelier/materials", api_materials, methods=["GET"]),
        Route("/api/atelier/materials", api_material_save, methods=["POST"]),
        Route("/api/atelier/materials/{material_id}", api_material_delete, methods=["DELETE"]),
        Route("/api/atelier/materials/{material_id}/used", api_material_used, methods=["POST"]),
        Route("/api/atelier/results", api_results, methods=["GET"]),
        Route("/api/atelier/works", api_works, methods=["GET"]),
        Route("/api/atelier/works", api_work_create, methods=["POST"]),
        Route("/api/atelier/works/{work_id:int}", api_work_get, methods=["GET"]),
        Route("/api/atelier/works/{work_id:int}", api_work_update, methods=["PATCH"]),
        Route("/api/atelier/versions", api_version_save, methods=["POST"]),
        Route("/api/atelier/versions/{version_id:int}/generate", api_version_generate, methods=["POST"]),
        Route("/api/atelier/jobs/{job_id:int}/cancel", api_job_cancel, methods=["POST"]),
        Route("/api/atelier/images", api_image_upload, methods=["POST"]),
        Route("/api/atelier/images/{image_id:int}/image", api_image, methods=["GET", "HEAD"]),
        Route("/api/atelier/images/{image_id:int}/mount", api_image_mount, methods=["POST"]),
        Route("/api/atelier/images/{image_id:int}/star", api_image_star, methods=["POST"]),
        Route("/api/atelier/images/{image_id:int}/delete", api_image_delete, methods=["POST"]),
        Route("/api/atelier/images/{image_id:int}", api_image_delete, methods=["DELETE"]),
    ]
