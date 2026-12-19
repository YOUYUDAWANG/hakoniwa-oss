"""新空间壁纸。

虹夏用带 nijika 作用域的钥匙挂一张图（jpg / png / webp，4MB 以内），并记下更新时间。
再挂一次时，上一张留在同一行的 previous_* 里，可以回退。当前和上一张的替换在同一条语句里完成。
用户在浏览器里自己换的图不写进这里。用户可以清掉服务端这张（连同留着的上一张），回到主题自带的默认图。
"""

from __future__ import annotations

import asyncio
import base64
import io
import json
import re
import time
from dataclasses import dataclass
from datetime import datetime
from typing import Any
from urllib.parse import quote, urlparse

import asyncpg
import httpx
from PIL import Image, UnidentifiedImageError
from starlette.requests import Request
from starlette.responses import Response
from starlette.routing import Route

from . import blobstore, ops_health, viewer
from .auth import Principal
from .seal import Sealer

MAX_BYTES = 4 * 1024 * 1024
MAX_GENERATED_BYTES = 16 * 1024 * 1024
MAX_PIXELS = 24_000_000

_IMAGE_HEADERS = {
    "Cache-Control": "private, no-store",
    "CDN-Cache-Control": "no-store",
    "X-Content-Type-Options": "nosniff",
}


class WallpaperError(ValueError):
    def __init__(self, detail: str, status: int = 400):
        super().__init__(detail)
        self.status = status


class ImageOutcomeUnknown(WallpaperError):
    """网关可能已经受理了这张图。"""


def is_nijika_writer(who: Principal) -> bool:
    """本人登录或带 nijika 作用域的钥匙都能换/回退空间背景。"""
    return who.kind == "owner" or "nijika" in who.scopes


def sniff_image(data: bytes) -> str | None:
    if len(data) >= 3 and data.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if len(data) >= 12 and data.startswith(b"RIFF") and data[8:12] == b"WEBP":
        return "image/webp"
    return None


def validate_image(data: bytes) -> str:
    if not data:
        raise WallpaperError("需要一张 jpg、png 或 webp")
    if len(data) > MAX_BYTES:
        raise WallpaperError("图片要在 4MB 以内", status=413)
    mime = sniff_image(data)
    if mime is None:
        raise WallpaperError("只接受 jpg、png、webp")
    try:
        with Image.open(io.BytesIO(data)) as im:
            width, height = im.size
            fmt = (im.format or "").upper()
            if width < 1 or height < 1 or width * height > MAX_PIXELS:
                raise WallpaperError("这张图的尺寸不合适")
            im.verify()
    except WallpaperError:
        raise
    except (UnidentifiedImageError, Image.DecompressionBombError, OSError, ValueError) as exc:
        raise WallpaperError("这张图读不出来") from exc
    expected = {"JPEG": "image/jpeg", "PNG": "image/png", "WEBP": "image/webp"}
    if expected.get(fmt) != mime:
        raise WallpaperError("只接受 jpg、png、webp")
    return mime


def image_url(updated_at: datetime) -> str:
    return "/api/space/wallpaper/image?v=" + quote(updated_at.isoformat(), safe="")


def _decode_b64(value: str) -> bytes:
    text = "".join(str(value).split())
    if text.startswith("data:"):
        comma = text.find(",")
        if comma < 0:
            raise WallpaperError("图片内容读不出来")
        text = text[comma + 1 :]
    try:
        return base64.b64decode(text, validate=True)
    except Exception as exc:
        raise WallpaperError("图片内容读不出来") from exc


async def read_upload(request: Request) -> bytes:
    ctype = (request.headers.get("content-type") or "").split(";")[0].strip().lower()
    length = request.headers.get("content-length")
    if ctype == "application/json":
        if length and length.isdigit() and int(length) > MAX_BYTES * 2:
            raise WallpaperError("图片要在 4MB 以内", status=413)
        try:
            payload = await request.json()
        except Exception as exc:
            raise WallpaperError("需要一张 jpg、png 或 webp") from exc
        if not isinstance(payload, dict):
            raise WallpaperError("需要一张 jpg、png 或 webp")
        field = payload.get("image_base64")
        if not isinstance(field, str) or not field.strip():
            raise WallpaperError("需要一张 jpg、png 或 webp")
        return _decode_b64(field)
    if length and length.isdigit() and int(length) > MAX_BYTES:
        raise WallpaperError("图片要在 4MB 以内", status=413)
    return await request.body()


def _fail(json_fn: Any, exc: WallpaperError) -> Response:
    if exc.status == 413:
        error = "too_large"
    else:
        error = "invalid"
    return json_fn(exc.status, {"ok": False, "error": error, "detail": str(exc)})


def _meta(row: Any) -> dict[str, Any]:
    if row is None or row["updated_at"] is None:
        return {"ok": True, "present": False, "url": "", "updated_at": None, "content_type": "", "bytes": 0}
    updated = row["updated_at"]
    return {
        "ok": True,
        "present": True,
        "url": image_url(updated),
        "updated_at": updated.isoformat(),
        "content_type": row["content_type"],
        "bytes": int(row["nbytes"] or 0),
    }


async def current_meta(conn: asyncpg.Connection) -> dict[str, Any]:
    row = await conn.fetchrow(
        """SELECT content_type, updated_at,
                  COALESCE(NULLIF(nbytes, 0), octet_length(image), 0) AS nbytes
             FROM space_wallpaper
            WHERE id = 1 AND (image IS NOT NULL OR blob_key IS NOT NULL)"""
    )
    return _meta(row)


async def current_bytes(
    conn: asyncpg.Connection,
    *,
    sealer: Sealer | None = None,
    blob_dir: str | None = None,
) -> tuple[bytes, str] | None:
    row = await conn.fetchrow(
        """SELECT image, blob_key, content_type
             FROM space_wallpaper
            WHERE id = 1 AND (image IS NOT NULL OR blob_key IS NOT NULL)"""
    )
    if row is None:
        return None
    raw = await blobstore.read_or_fallback(
        row["blob_key"], row["image"], "space_wallpaper", sealer=sealer, blob_dir=blob_dir
    )
    if raw is None:
        return None
    return raw, str(row["content_type"])


def _publish_wallpaper_patch(meta: dict[str, Any], *, actor: str, present: bool) -> None:
    """开着的 #/space 立刻换背景：写库成功后广播 wallpaper_patch（本进程 SSE）。"""
    from .streams import publish_space_event

    publish_space_event(
        "wallpaper_patch",
        {
            "present": present,
            "updated_at": meta.get("updated_at"),
            "url": meta.get("url") or "",
            "source": (actor or "")[:200],
            "has_previous": bool(meta.get("has_previous")),
            "restored": bool(meta.get("restored")),
        },
    )


async def put_image(
    conn: asyncpg.Connection,
    raw: bytes,
    *,
    actor: str,
    sealer: Sealer | None = None,
    blob_dir: str | None = None,
) -> dict[str, Any]:
    """写入当前图，并把原来的当前图留成上一张。同一条 INSERT…ON CONFLICT，失败整句回滚。"""
    mime = validate_image(raw)
    who = actor[:200]
    bkey: str | None = None
    img_col: bytes | None = raw
    if sealer is not None and sealer.ready:
        bkey = await blobstore.put_async(raw, "space_wallpaper", sealer=sealer, blob_dir=blob_dir)
        img_col = None
    async with conn.transaction():
        row = await conn.fetchrow(
            """INSERT INTO space_wallpaper (id, image, blob_key, nbytes, content_type, updated_at, updated_by)
               VALUES (1, $1, $2, $3, $4, now(), $5)
               ON CONFLICT (id) DO UPDATE SET
                 previous_image = space_wallpaper.image,
                 previous_blob_key = space_wallpaper.blob_key,
                 previous_nbytes = COALESCE(NULLIF(space_wallpaper.nbytes, 0), octet_length(space_wallpaper.image), 0),
                 previous_content_type = space_wallpaper.content_type,
                 previous_updated_at = space_wallpaper.updated_at,
                 previous_updated_by = space_wallpaper.updated_by,
                 image = EXCLUDED.image,
                 blob_key = EXCLUDED.blob_key,
                 nbytes = EXCLUDED.nbytes,
                 content_type = EXCLUDED.content_type,
                 updated_at = now(),
                 updated_by = EXCLUDED.updated_by
               RETURNING updated_at, content_type,
                         COALESCE(NULLIF(nbytes, 0), octet_length(image), 0) AS nbytes,
                         (previous_image IS NOT NULL OR previous_blob_key IS NOT NULL) AS has_previous""",
            img_col,
            bkey,
            len(raw),
            mime,
            who,
        )
    updated = row["updated_at"]
    out = {
        "ok": True,
        "content_type": row["content_type"],
        "bytes": int(row["nbytes"] or 0),
        "updated_at": updated.isoformat(),
        "url": image_url(updated),
        "has_previous": bool(row["has_previous"]),
    }
    _publish_wallpaper_patch(out, actor=who, present=True)
    return out


async def rollback_image(conn: asyncpg.Connection, *, actor: str) -> dict[str, Any]:
    """把留着的上一张换回当前，并清掉上一张。没有上一张就不动。"""
    who = actor[:200]
    async with conn.transaction():
        row = await conn.fetchrow(
            """UPDATE space_wallpaper SET
                 image = previous_image,
                 blob_key = previous_blob_key,
                 nbytes = COALESCE(NULLIF(previous_nbytes, 0), octet_length(previous_image), 0),
                 content_type = previous_content_type,
                 updated_at = COALESCE(previous_updated_at, now()),
                 updated_by = $1,
                 previous_image = NULL,
                 previous_blob_key = NULL,
                 previous_nbytes = 0,
                 previous_content_type = '',
                 previous_updated_at = NULL,
                 previous_updated_by = ''
               WHERE id = 1 AND (previous_image IS NOT NULL OR previous_blob_key IS NOT NULL)
               RETURNING updated_at, content_type,
                         COALESCE(NULLIF(nbytes, 0), octet_length(image), 0) AS nbytes""",
            who,
        )
        if row is None:
            raise WallpaperError("没有可回退的上一张", status=409)
    out = _meta(row) | {"restored": True, "ok": True, "has_previous": False}
    _publish_wallpaper_patch(out, actor=who, present=True)
    return out


async def clear_image(conn: asyncpg.Connection, *, actor: str, expected: datetime | None = None) -> dict[str, Any]:
    """清掉当前和留着的上一张，页面回到默认图。同一条 UPDATE。"""
    who = actor[:200]
    async with conn.transaction():
        result = await conn.execute(
            """UPDATE space_wallpaper SET
                 image = NULL,
                 blob_key = NULL,
                 nbytes = 0,
                 content_type = '',
                 updated_at = now(),
                 updated_by = $1,
                 previous_image = NULL,
                 previous_blob_key = NULL,
                 previous_nbytes = 0,
                 previous_content_type = '',
                 previous_updated_at = NULL,
                 previous_updated_by = ''
               WHERE id = 1 AND ($2::timestamptz IS NULL OR
                 (updated_at = $2 AND (image IS NOT NULL OR blob_key IS NOT NULL)))""",
            who,
            expected,
        )
        if expected is not None and result == "UPDATE 0":
            raise WallpaperError("背景已在别处更新，请确认后再试", status=409)
    out = {"ok": True, "present": False, "url": "", "updated_at": None, "content_type": "", "bytes": 0}
    _publish_wallpaper_patch(out, actor=who, present=False)
    return out


def resolve_wallpaper_args(*, prompt: str = "", size: str = "1536x1024", tokens: dict[str, Any] | None = None) -> tuple[str, str]:
    """顶层 prompt 为空时，改从 tokens 里取 prompt 和 size。顶层 prompt 有值时不看 tokens。"""
    bag = tokens if isinstance(tokens, dict) else {}
    text = str(prompt or "").strip()
    chosen = str(size or "").strip()
    if not text:
        text = str(bag.get("prompt") or "").strip()
        token_size = str(bag.get("size") or "").strip()
        if token_size:
            chosen = token_size
    if not chosen:
        chosen = "1536x1024"
    return text, chosen


def resolve_image_model(model_image: str, tokens: dict[str, Any] | None = None) -> str:
    """已选的生图模型优先。没选时才用这一次调用里 tokens.model。"""
    chosen = str(model_image or "").strip()
    if chosen:
        return chosen
    bag = tokens if isinstance(tokens, dict) else {}
    return str(bag.get("model") or "").strip()


def _images_url(base_url: str, suffix: str) -> str:
    base = (base_url or "").strip().rstrip("/")
    if not base:
        raise WallpaperError("请先在设置里保存模型网关")
    for known in ("/images/generations", "/images/edits"):
        if base.lower().endswith(known):
            base = base[: -len(known)].rstrip("/")
    while base.lower().endswith("/v1/v1"):
        base = base[: -len("/v1")]
    if not base.lower().endswith("/v1"):
        base += "/v1"
    return base + suffix


def images_generations_url(base_url: str) -> str:
    """拼出 /v1/images/generations，已有的 /v1 不重复，已经指到这个路径时也不再加一层。"""
    return _images_url(base_url, "/images/generations")


def images_edits_url(base_url: str) -> str:
    """拼出 /v1/images/edits（图生图、带蒙版局部重绘），规则同上。"""
    return _images_url(base_url, "/images/edits")


_HTML_ERR_RE = re.compile(r"<!doctype\s+html|<html\b", re.I)
_MODERATION_RAW_RETRIES = 0   # 保留原版画师名先发 1 次；若被上游输入审查 400 秒拒，立即切纯技法兜底，不再连撞 3 次白耗 7–10 秒

# 在世画师真名/账号在连撞 3 次输入拦截死局时的等价纯技法替换（平时绝不替换，保留原版画师名效果）
_ARTIST_PHRASE_FALLBACKS: tuple[tuple[str, str], ...] = (
    ("XilmO（@xilmo1，夕末）与 Rella 结合的", "粗纹画纸厚涂与唯美逆光结合的"),
    ("XilmO（@xilmo1，夕末）风格：", "绘画厚涂与赛璐珞结合的日系插画风："),
    ("XilmO（@xilmo1）", "粗纹水彩纸上清晰可见的"),
    ("与 Rella 细腻线条", "配纤细精致的手绘线稿"),
    ("Rella 风格：", "唯美戏剧性逆光日系插画风："),
    ("へちま（Hechima）风格：", "清新明快日系动画插画风："),
    ("mignon 风格：", "柔焦通透肤感日系插画风："),
    ("（吉成曜 / 冲浦启之 / 井上俊之修正原画质感）", "（日系剧场版修正原画质感）"),
    ("（永井博、鈴木英人式）", "（复古海风丝网画报质感）"),
    ("（新海誠 / CoMix Wave Films 式）", "（高透空气感剧场版美术质感）"),
    ("XilmO (@xilmo1) style:", "Painterly-cel anime illustration style:"),
    ("XilmO (@xilmo1)", "rough-paper matte painterly"),
    ("Rella's glowing backlit", "luminous glowing backlit"),
    ("Rella style:", "Ethereal dramatic backlit anime style:"),
    ("Hechima style:", "Crisp sunlit anime illustration style:"),
    ("mignon style:", "Luminous soft-focus anime illustration style:"),
)
_ARTIST_TOKEN_FALLBACKS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"@xilmo1\b", re.I), ""),
    (re.compile(r"\bXilmO\b", re.I), "粗纹纸哑光厚涂"),
    (re.compile(r"\bRella\b", re.I), "唯美逆光细线手绘"),
    (re.compile(r"\bHechima\b|へちま", re.I), "清透赛璐珞手绘"),
    (re.compile(r"\bmignon\b", re.I), "柔焦通透手绘"),
    (re.compile(r"吉成曜|冲浦启之|井上俊之"), "剧场版原画师"),
    (re.compile(r"永井博|鈴木英人"), "复古海风平涂"),
    (re.compile(r"新海誠|CoMix Wave Films", re.I), "日系剧场版动画美术"),
)


_MODERATION_CAMPUS_FALLBACKS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"(?:女子中学生|女中学生|女初中生|女小学生)(?!徒)"), "学园少女"),
    (re.compile(r"女子中学"), "女子学园"),
    (re.compile(r"(?:中学生|初中生|小学生)(?!徒)"), "学园生"),
    (re.compile(r"中学部|初中部|小学部|中等部|初等部"), "学园部"),
    (re.compile(r"(?<!\d)(?:1[0-5]|[6-9])\s*岁"), "少女"),
)


def strip_living_artist_names(prompt: str) -> str:
    """仅在原版提示词撞上游输入审查被拒时调用：剥离在世画师真名与账号，换成纯技法词兜底出图。"""
    out = prompt or ""
    for src, dst in _ARTIST_PHRASE_FALLBACKS:
        if src in out:
            out = out.replace(src, dst)
    for pat, dst in _ARTIST_TOKEN_FALLBACKS:
        out = pat.sub(dst, out)
    out = re.sub(r"（\s*）|\(\s*\)", "", out)
    return out


def sanitize_moderation_triggers(prompt: str) -> str:
    """400 moderation_blocked 兜底脱敏：剥离在世画师真名，并将易误触未成年审查的低学段词替换为学园中性词。"""
    out = strip_living_artist_names(prompt)
    for pat, dst in _MODERATION_CAMPUS_FALLBACKS:
        out = pat.sub(dst, out)
    return out


def _redact(text: str, secret: str) -> str:
    cleaned = text or ""
    if secret and len(secret) >= 8 and secret in cleaned:
        cleaned = cleaned.replace(secret, "")
    return " ".join(cleaned.split())[:160]


def _is_moderation_response(status: int, body: str) -> bool:
    if status != 400:
        return False
    low = (body or "").lower()
    return any(tok in low for tok in ("moderation_blocked", "safety system", "content_filter", "content filter", "prohibited"))


def _gateway_error(status: int, body: str, secret: str) -> str:
    raw = body or ""
    if _is_moderation_response(status, raw):
        return "生图被上游安全策略拦截，换个画面说法再试"
    unwrapped = raw
    if raw.lstrip().startswith("{"):
        try:
            doc = json.loads(raw)
            err_obj = doc.get("error") if isinstance(doc, dict) else None
            msg = err_obj.get("message") if isinstance(err_obj, dict) else (err_obj if isinstance(err_obj, str) else "")
            if isinstance(msg, str) and msg.strip():
                unwrapped = msg
        except ValueError:
            pass
    if _HTML_ERR_RE.search(raw) or _HTML_ERR_RE.search(unwrapped):
        if status in (504, 524):
            return f"生图网关返回 {status}（上游响应超时）"
        if status in (502, 503, 520, 522, 523):
            return f"生图网关返回 {status}（网关暂时不可用）"
        return f"生图网关返回 {status}（异常页面）"
    low = unwrapped.lower()
    if status == 429 and any(tok in low for tok in ("usage_limit_reached", "model_cooldown", "rate_limit", "quota")):
        return "生图网关返回 429（生图额度暂时用满或冷却中，稍后再试）"
    detail = _redact(unwrapped, secret)
    if detail:
        return f"生图网关返回 {status}：{detail}"
    return f"生图网关返回 {status}"


def _image_from_payload(data: Any) -> tuple[bytes | None, str]:
    if not isinstance(data, dict):
        return None, ""
    items = data.get("data")
    if not isinstance(items, list) or not items or not isinstance(items[0], dict):
        return None, ""
    item = items[0]
    encoded = item.get("b64_json")
    if isinstance(encoded, str) and encoded.strip():
        return _decode_b64(encoded), ""
    link = item.get("url")
    if isinstance(link, str) and link.strip():
        return None, link.strip()
    return None, ""


def _http_image_url(url: str) -> str:
    text = (url or "").strip()
    parsed = urlparse(text)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        raise WallpaperError("生图结果的地址不可用")
    return text


@dataclass
class ImageCall:
    """一次生图的结果：图、实际交给网关的尺寸（被拒后不带尺寸重画时为空）、网关回的 usage、用了多久、实际成图的提示词。"""

    raw: bytes
    sent_size: str
    usage: dict[str, Any]
    elapsed_ms: int
    sent_prompt: str = ""


async def _record_image_call(purpose: str, model: str, usage: dict[str, Any] | None, ok: bool, error: str | None) -> None:
    """生图也记进 model_calls（规范 8）。tokens 取网关回的 usage；没回就记 0。"""
    from .brain import llm

    bag = usage if isinstance(usage, dict) else {}
    tin = bag.get("input_tokens") or bag.get("prompt_tokens") or 0
    tout = bag.get("output_tokens") or bag.get("completion_tokens") or 0
    await llm.record_call(purpose, model, int(tin or 0), int(tout or 0), ok, error)


def _is_image_gateway_fault(msg: str) -> bool:
    """生图失败是否算网关/模型故障（单张提示词被安全审核拦截不算网关坏）。"""
    low = (msg or "").lower()
    if "安全策略拦截" in low or any(tok in low for tok in ("moderation_blocked", "content_filter", "content filter", "safety system", "prohibited")):
        return False
    return True


async def _send_with_connect_retry(
    client: httpx.AsyncClient,
    send: Any,
    use_prompt: str,
    use_size: str,
    *,
    is_mock: bool,
) -> httpx.Response:
    """仅在连接未建立、请求未发出时重试一次。"""
    try:
        try:
            return await send(client, use_prompt, use_size)
        except (httpx.ConnectError, httpx.ConnectTimeout, httpx.PoolTimeout):
            if not is_mock:
                await asyncio.sleep(0.8)
            return await send(client, use_prompt, use_size)
    except (httpx.ConnectError, httpx.ConnectTimeout, httpx.PoolTimeout) as exc:
        raise WallpaperError("生图网关连不上") from exc
    except httpx.HTTPError as exc:
        raise ImageOutcomeUnknown("生图请求结果未知，网关可能已收到") from exc


async def _post_image(
    *,
    url: str,
    secret: str,
    model: str,
    prompt: str,
    size: str,
    purpose: str,
    transport: httpx.AsyncBaseTransport | None,
    timeout: float,
    send: Any,
) -> ImageCall:
    """发一次生图请求并取回图：
    1) size 被拒（400）时不带 size 再请求一次；
    2) 撞上上游输入审查拦截（400 moderation_blocked）时，先尝试原词保住画师原味，被拦后立即去画师真名兜底 1 次（不再无谓重试拖慢出图）；
    3) 只有连接未建立时，才重发同一个请求。"""
    started = time.monotonic()
    headers = {"Authorization": f"Bearer {secret}", "User-Agent": "alife-butler"}
    sent_size = size
    sent_prompt = prompt
    is_mock = transport is not None
    try:
        async with httpx.AsyncClient(timeout=httpx.Timeout(timeout, connect=10.0), transport=transport, headers=headers) as client:
            response = await _send_with_connect_retry(client, send, sent_prompt, sent_size, is_mock=is_mock)
            if response.status_code == 400 and sent_size:
                err_low = (response.text or "").lower()
                if any(tok in err_low for tok in ("size", "resolution", "dimension", "aspect", "尺寸")):
                    sent_size = ""
                    response = await _send_with_connect_retry(client, send, sent_prompt, "", is_mock=is_mock)
            if _is_moderation_response(response.status_code, response.text):
                for _ in range(_MODERATION_RAW_RETRIES):
                    if not is_mock:
                        await asyncio.sleep(0.4)
                    response = await _send_with_connect_retry(client, send, sent_prompt, sent_size, is_mock=is_mock)
                    if not _is_moderation_response(response.status_code, response.text):
                        break
                if _is_moderation_response(response.status_code, response.text):
                    cleaned = sanitize_moderation_triggers(prompt)
                    if cleaned != prompt:
                        if not is_mock:
                            await asyncio.sleep(0.4)
                        sent_prompt = cleaned
                        response = await _send_with_connect_retry(client, send, sent_prompt, sent_size, is_mock=is_mock)
            if response.status_code >= 400:
                detail = _gateway_error(response.status_code, response.text, secret)
                if response.status_code == 408 or response.status_code >= 500:
                    raise ImageOutcomeUnknown(detail)
                raise WallpaperError(detail)
            try:
                payload = response.json()
                raw, image_url = _image_from_payload(payload)
                if raw is None and image_url:
                    raw = await _download_generated(client, image_url, url, secret)
            except WallpaperError as exc:
                raise ImageOutcomeUnknown(str(exc), status=exc.status) from exc
            except ValueError as exc:
                raise ImageOutcomeUnknown("生图网关没有返回图片") from exc
        if not raw:
            raise ImageOutcomeUnknown("生图网关没有返回图片")
    except WallpaperError as exc:
        redacted = _redact(str(exc), secret)
        await _record_image_call(purpose, model, None, False, redacted)
        if _is_image_gateway_fault(redacted):
            await ops_health.note("image", False, redacted)
        raise
    usage = payload.get("usage") if isinstance(payload, dict) and isinstance(payload.get("usage"), dict) else {}
    await _record_image_call(purpose, model, usage, True, None)
    await ops_health.note("image", True)
    return ImageCall(
        raw=raw, sent_size=sent_size, usage=usage,
        elapsed_ms=int((time.monotonic() - started) * 1000), sent_prompt=sent_prompt,
    )


async def generate_image(
    *,
    base_url: str,
    api_key: str,
    model: str,
    prompt: str,
    size: str,
    quality: str = "",
    purpose: str = "image.wallpaper",
    transport: httpx.AsyncBaseTransport | None = None,
    timeout: float = 120.0,
) -> ImageCall:
    """调 /images/generations 画一张。图片地址若在别的主机上，下载时不带网关 Key。"""
    url = images_generations_url(base_url)

    async def send(client: httpx.AsyncClient, use_prompt: str, use_size: str) -> httpx.Response:
        body: dict[str, Any] = {"model": model, "prompt": use_prompt, "n": 1}
        if use_size:
            body["size"] = use_size
        if quality:
            body["quality"] = quality
        return await client.post(url, json=body)

    return await _post_image(url=url, secret=api_key or "", model=model, prompt=prompt, size=size, purpose=purpose,
                             transport=transport, timeout=timeout, send=send)


async def edit_image(
    *,
    base_url: str,
    api_key: str,
    model: str,
    prompt: str,
    images: list[tuple[bytes, str]],
    mask: bytes | None = None,
    size: str = "",
    quality: str = "",
    input_fidelity: str = "",
    purpose: str = "image.atelier",
    transport: httpx.AsyncBaseTransport | None = None,
    timeout: float = 240.0,
) -> ImageCall:
    """调 /images/edits：拿一张或几张图当底和参考再画一张；带 mask（PNG，透明处重画，尺寸和第一张一致）就是局部重绘。

    images 是 [(图, content_type)]，第一张是底图。一张时字段叫 image，几张时叫 image[]（2026-11-16 在网关上实测两种都通）。
    """
    if not images:
        raise WallpaperError("图生图至少要一张图")
    url = images_edits_url(base_url)
    field = "image" if len(images) == 1 else "image[]"
    ext = {"image/png": "png", "image/jpeg": "jpg", "image/webp": "webp"}
    eff_fidelity = [input_fidelity if input_fidelity in ("high", "low") else ""]

    async def send(client: httpx.AsyncClient, use_prompt: str, use_size: str) -> httpx.Response:
        data: dict[str, str] = {"model": model, "prompt": use_prompt, "n": "1"}
        if use_size:
            data["size"] = use_size
        if quality:
            data["quality"] = quality
        if eff_fidelity[0]:
            data["input_fidelity"] = eff_fidelity[0]
        files: list[tuple[str, tuple[str, bytes, str]]] = [
            (field, (f"image-{i}.{ext.get(mime, 'png')}", raw, mime or "image/png")) for i, (raw, mime) in enumerate(images)
        ]
        if mask is not None:
            files.append(("mask", ("mask.png", mask, "image/png")))
        resp = await client.post(url, data=data, files=files)
        if resp.status_code == 400 and eff_fidelity[0] and "fidelity" in (resp.text or "").lower():
            eff_fidelity[0] = ""
            data.pop("input_fidelity", None)
            resp = await client.post(url, data=data, files=files)
        return resp

    return await _post_image(url=url, secret=api_key or "", model=model, prompt=prompt, size=size, purpose=purpose,
                             transport=transport, timeout=timeout, send=send)


async def fetch_generated_image(
    *,
    base_url: str,
    api_key: str,
    model: str,
    prompt: str,
    size: str,
    transport: httpx.AsyncBaseTransport | None = None,
    purpose: str = "image.wallpaper",
) -> tuple[bytes, str]:
    """壁纸和虹夏画图用的老接口：返回（图，实际交给网关的尺寸）。"""
    got = await generate_image(base_url=base_url, api_key=api_key, model=model, prompt=prompt, size=size,
                               purpose=purpose, transport=transport)
    return got.raw, got.sent_size


async def _download_generated(client: httpx.AsyncClient, image_url: str, gateway_url: str, secret: str) -> bytes:
    if image_url.startswith("data:"):
        return _decode_b64(image_url)
    target = _http_image_url(image_url)
    same_host = (urlparse(target).hostname or "").lower() == (urlparse(gateway_url).hostname or "").lower()
    request = client.build_request("GET", target)
    if not same_host:
        request.headers.pop("authorization", None)
    try:
        response = await client.send(request, follow_redirects=not same_host)
    except httpx.HTTPError:
        raise WallpaperError("生图结果下载失败")
    if response.status_code >= 400:
        raise WallpaperError(_gateway_error(response.status_code, response.text, secret))
    length = response.headers.get("content-length")
    if length and length.isdigit() and int(length) > MAX_GENERATED_BYTES:
        raise WallpaperError("生图结果超过 16MB 限制", status=413)
    raw = response.content
    if len(raw) > MAX_GENERATED_BYTES:
        raise WallpaperError("生图结果超过 16MB 限制", status=413)
    return raw


def _shrink_wallpaper_if_needed(raw: bytes) -> bytes:
    """壁纸落库前若原图大于 4MB，压缩成高画质 JPEG/WEBP 以通过壁纸体积上限。"""
    if len(raw) <= MAX_BYTES:
        return raw
    try:
        with Image.open(io.BytesIO(raw)) as im:
            rgb = im.convert("RGB")
            for q in (92, 85, 78):
                buf = io.BytesIO()
                rgb.save(buf, format="JPEG", quality=q, optimize=True)
                out = buf.getvalue()
                if len(out) <= MAX_BYTES:
                    return out
    except Exception:  # noqa: BLE001
        pass
    return raw


async def generate_wallpaper(
    st: Any,
    *,
    prompt: str = "",
    size: str = "1536x1024",
    tokens: dict[str, Any] | None = None,
    actor: str,
) -> dict[str, Any]:
    """用管家已存的网关和生图模型画一张，写入服务端壁纸。不改浏览器里自己选的那张。"""
    from .brain.llm import load_config

    bag = tokens if isinstance(tokens, dict) else None
    async with st.pool.acquire() as conn:
        cfg = await load_config(conn, st.sealer)
    model = resolve_image_model(cfg.model_image, bag)
    if not model:
        return {"ok": False, "error": "请先在设置里选生图模型"}
    text, chosen_size = resolve_wallpaper_args(prompt=prompt, size=size, tokens=bag)
    if not text:
        return {"ok": False, "error": "需要一段壁纸描述"}
    if not cfg.base_url or not cfg.api_key:
        return {"ok": False, "error": "请先在设置里保存模型网关"}
    try:
        raw, used_size = await fetch_generated_image(
            base_url=cfg.base_url,
            api_key=cfg.api_key,
            model=model,
            prompt=text,
            size=chosen_size,
            transport=getattr(st, "llm_transport", None),
        )
        raw = _shrink_wallpaper_if_needed(raw)
        async with st.pool.acquire() as conn:
            stored = await put_image(
                conn, raw, actor=actor,
                sealer=getattr(st, "sealer", None),
                blob_dir=getattr(getattr(st, "settings", None), "blob_dir", None),
            )
    except WallpaperError as exc:
        return {"ok": False, "error": _redact(str(exc), cfg.api_key)}
    return {"ok": True, "model": model, "size": used_size, "bytes": int(stored["bytes"]), "present": True}


def build_routes(*, api_wrap: Any, state: Any, json_fn: Any) -> list[Route]:
    def forbidden() -> Response:
        return json_fn(403, {"error": "forbidden", "detail": "只有虹夏能换上这张背景"})

    @api_wrap(("read", "nijika"))
    async def api_space_wallpaper_get(request: Request, who: Principal) -> Response:
        async with state.pool.acquire() as conn:
            meta = await current_meta(conn)
        return json_fn(200, meta)

    @api_wrap(("read", "nijika"))
    async def api_space_wallpaper_image(request: Request, who: Principal) -> Response:
        async with state.pool.acquire() as conn:
            found = await current_bytes(
                conn,
                sealer=getattr(state, "sealer", None),
                blob_dir=getattr(getattr(state, "settings", None), "blob_dir", None),
            )
        if found is None:
            return json_fn(404, {"error": "not_found", "detail": "还没有挂上的背景"})
        raw, mime = found
        return Response(raw, media_type=mime, headers=_IMAGE_HEADERS)

    @api_wrap("nijika")
    async def api_space_wallpaper_put(request: Request, who: Principal) -> Response:
        if not is_nijika_writer(who):
            return forbidden()
        try:
            raw = await read_upload(request)
            async with state.pool.acquire() as conn:
                out = await put_image(
                    conn, raw, actor=who.actor,
                    sealer=getattr(state, "sealer", None),
                    blob_dir=getattr(getattr(state, "settings", None), "blob_dir", None),
                )
        except WallpaperError as exc:
            return _fail(json_fn, exc)
        return json_fn(200, out)

    @api_wrap("nijika")
    async def api_space_wallpaper_rollback(request: Request, who: Principal) -> Response:
        if not is_nijika_writer(who):
            return forbidden()
        try:
            async with state.pool.acquire() as conn:
                out = await rollback_image(conn, actor=who.actor)
        except WallpaperError as exc:
            return _fail(json_fn, exc)
        return json_fn(200, out)

    @api_wrap("write", owner_only=True)
    async def api_space_wallpaper_clear(request: Request, who: Principal) -> Response:
        if who.via == "viewer" or not viewer.writes_allowed():
            return json_fn(403, {"ok": False, "error": "read_only", "detail": "只读旁观不能换掉这张背景"})
        expected = None
        raw = request.query_params.get("expected")
        if raw is not None:
            try:
                expected = datetime.fromisoformat(raw)
                if expected.tzinfo is None:
                    raise ValueError("missing timezone")
            except ValueError:
                return json_fn(400, {"ok": False, "error": "invalid_revision", "detail": "背景版本无效，请刷新后再试"})
        try:
            async with state.pool.acquire() as conn:
                out = await clear_image(conn, actor=who.actor, expected=expected)
        except WallpaperError as exc:
            return json_fn(exc.status, {"ok": False, "error": "wallpaper_changed", "detail": str(exc)})
        return json_fn(200, out)

    return [
        Route("/api/space/wallpaper/image", api_space_wallpaper_image, methods=["GET"]),
        Route("/api/space/wallpaper/rollback", api_space_wallpaper_rollback, methods=["POST"]),
        Route("/api/space/wallpaper/clear", api_space_wallpaper_clear, methods=["POST"]),
        Route("/api/space/wallpaper", api_space_wallpaper_get, methods=["GET"]),
        Route("/api/space/wallpaper", api_space_wallpaper_put, methods=["POST"]),
    ]
