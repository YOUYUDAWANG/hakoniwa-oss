"""推送出口（2026-11-08）：事件按紧急程度决定走哪条路。
- urgent：Web Push 推到手机（主屏 PWA）+ 中台 tell（外部代理、桌面）。
- normal：只 Web Push。设置 push.min_urgency=urgent 可以把 normal 也关掉。
- quiet：哪条路都不走，只进收件箱和实时流。

Web Push 用 VAPID：密钥在环境变量（HAKONIWA_VAPID_PRIVATE_KEY / PUBLIC_KEY / SUBJECT），`hakoniwa push vapid` 生成。
订阅在 push_subscriptions：端点 404/410 说明设备取消了，直接删；连着失败 20 次也删。pywebpush 是同步库，放线程里跑。
"""

from __future__ import annotations

import json
import logging
from typing import Any

import anyio
import asyncpg
from pydantic import SecretStr

from .config import Settings

log = logging.getLogger("hakoniwa.notify")
MAX_FAILURES = 20
GONE = {404, 410}

VAPID_PUBLIC_KEY = "push.vapid.public"
VAPID_PRIVATE_KEY = "push.vapid.private"
VAPID_SUBJECT_KEY = "push.vapid.subject"
DEFAULT_VAPID_SUBJECT = ""   # 没配时由 vapid_subject() 退回到 https 的 origin；都没有就不推


def vapid_ready(settings: Settings) -> bool:
    return bool(settings.vapid_private_key.get_secret_value() and settings.vapid_public_key)


def vapid_subject(settings: Settings, stored: str = "") -> str:
    """VAPID 的 sub：库里存的、配置的，都没有时 origin 是 https 就用 origin（推送服务只认 mailto: 或 https: 开头的）。"""
    return stored or settings.vapid_subject or (settings.origin if settings.origin.startswith("https://") else "")


async def get_db_vapid(conn: asyncpg.Connection, sealer: Any | None = None) -> dict[str, str] | None:
    """读取 settings 表中持久化保存的 VAPID 密钥（私钥若加密存入则由 sealer 解密）。"""
    pub = await conn.fetchval("SELECT value FROM settings WHERE key=$1", VAPID_PUBLIC_KEY)
    priv = await conn.fetchval("SELECT value FROM settings WHERE key=$1", VAPID_PRIVATE_KEY)
    sub = await conn.fetchval("SELECT value FROM settings WHERE key=$1", VAPID_SUBJECT_KEY)
    if not pub or not priv:
        return None
    if sealer is not None and str(priv).startswith("enc:"):
        try:
            priv = sealer.open(priv)
        except Exception:
            log.warning("无法用当前 sealer 解密 settings 中的 VAPID 私钥（密钥不匹配）")
            return None
    return {"public": str(pub), "private": str(priv), "subject": str(sub or DEFAULT_VAPID_SUBJECT)}


async def ensure_vapid(
    conn: asyncpg.Connection,
    sealer: Any | None = None,
    subject: str = DEFAULT_VAPID_SUBJECT,
) -> dict[str, Any]:
    """幂等检查或生成 VAPID 密钥：若已存在则直接返回公钥；若缺失则安全生成并加密存入 settings 表。
    绝对不在日志或标准输出中打印私钥。
    """
    existing = await get_db_vapid(conn, sealer)
    if existing:
        return {
            "ready": True,
            "created": False,
            "public_key": existing["public"],
            "subject": existing["subject"],
        }

    keys = generate_vapid()
    stored_priv = sealer.seal(keys["private"]) if sealer is not None else keys["private"]

    async with conn.transaction():
        await conn.execute(
            """INSERT INTO settings(key, value, updated_by) VALUES ($1, $2, 'notify:vapid')
               ON CONFLICT (key) DO UPDATE SET value=EXCLUDED.value, updated_at=now(), updated_by='notify:vapid'""",
            VAPID_PUBLIC_KEY, keys["public"],
        )
        await conn.execute(
            """INSERT INTO settings(key, value, updated_by) VALUES ($1, $2, 'notify:vapid')
               ON CONFLICT (key) DO UPDATE SET value=EXCLUDED.value, updated_at=now(), updated_by='notify:vapid'""",
            VAPID_PRIVATE_KEY, stored_priv,
        )
        await conn.execute(
            """INSERT INTO settings(key, value, updated_by) VALUES ($1, $2, 'notify:vapid')
               ON CONFLICT (key) DO UPDATE SET value=EXCLUDED.value, updated_at=now(), updated_by='notify:vapid'""",
            VAPID_SUBJECT_KEY, subject,
        )

    log.info("VAPID 密钥已安全初始化并存入 settings（公钥: %s...%s）", keys["public"][:8], keys["public"][-8:])
    return {
        "ready": True,
        "created": True,
        "public_key": keys["public"],
        "subject": subject,
    }


def generate_vapid() -> dict[str, str]:
    """生成一对 VAPID 密钥（base64url 原始格式，pywebpush 和浏览器都认）。"""
    from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat
    from py_vapid import Vapid, b64urlencode

    v = Vapid()
    v.generate_keys()
    priv = b64urlencode(v.private_key.private_numbers().private_value.to_bytes(32, "big"))
    pub = b64urlencode(v.public_key.public_bytes(Encoding.X962, PublicFormat.UncompressedPoint))
    return {"private": priv, "public": pub}


async def subscribe(conn: asyncpg.Connection, sub: dict[str, Any], device: str, actor: str) -> dict[str, Any]:
    endpoint = str(sub.get("endpoint") or "")
    keys = sub.get("keys") or {}
    if not endpoint.startswith("https://") or not keys.get("p256dh") or not keys.get("auth"):
        raise ValueError("订阅缺 endpoint 或 keys（p256dh、auth）")
    row = await conn.fetchrow("""INSERT INTO push_subscriptions(endpoint, p256dh, auth, device, created_by) VALUES ($1, $2, $3, $4, $5)
                                 ON CONFLICT (endpoint) DO UPDATE SET p256dh=EXCLUDED.p256dh, auth=EXCLUDED.auth, device=EXCLUDED.device, failures=0
                                 RETURNING id, (xmax = 0) AS fresh""", endpoint, str(keys["p256dh"]), str(keys["auth"]), device[:80], actor)
    return {"id": row["id"], "created": bool(row["fresh"])}


async def unsubscribe(conn: asyncpg.Connection, endpoint: str) -> bool:
    return (await conn.execute("DELETE FROM push_subscriptions WHERE endpoint=$1", endpoint)) == "DELETE 1"


async def subscriptions(conn: asyncpg.Connection) -> list[dict[str, Any]]:
    """给页面看的订阅列表：时间转成 ISO 字符串，直接能放进 JSON（「推送测试」原样返回它）。"""
    rows = await conn.fetch("SELECT id, device, created_at, last_ok_at, failures FROM push_subscriptions ORDER BY id")
    return [{k: (v.isoformat() if hasattr(v, "isoformat") else v) for k, v in r.items()} for r in rows]


def _send(settings: Settings, sub: asyncpg.Record, body: str) -> int:
    """线程里跑：返回 HTTP 状态码；0 表示发出去了（pywebpush 对 2xx 直接返回响应）。"""
    from pywebpush import WebPushException, webpush

    try:
        r = webpush(
            subscription_info={"endpoint": sub["endpoint"], "keys": {"p256dh": sub["p256dh"], "auth": sub["auth"]}},
            data=body,
            vapid_private_key=settings.vapid_private_key.get_secret_value(),
            vapid_claims={"sub": settings.vapid_subject},
            ttl=3600,
            timeout=10,
        )
        return int(getattr(r, "status_code", 0) or 0)
    except WebPushException as exc:
        return int(getattr(exc.response, "status_code", 0) or 599)


async def push(
    pool: asyncpg.Pool,
    settings: Settings,
    *,
    title: str,
    body: str,
    url: str = "/#/today",
    tag: str = "",
    sealer: Any | None = None,
) -> dict[str, int]:
    """推给所有订阅的设备。返回发了几台、删了几条。
    自动检测环境变量或 settings 库表中的持久化 VAPID 密钥。
    """
    out = {"sent": 0, "failed": 0, "removed": 0}
    vapid_creds: dict[str, str] | None = None
    if vapid_ready(settings):
        vapid_creds = {
            "private": settings.vapid_private_key.get_secret_value(),
            "public": settings.vapid_public_key,
            "subject": vapid_subject(settings),
        }
    else:
        async with pool.acquire() as conn:
            vapid_creds = await get_db_vapid(conn, sealer)

    if not vapid_creds or not vapid_subject(settings, vapid_creds.get("subject", "")):
        return out | {"unconfigured": True}
    effective_settings = settings.model_copy(
        update={
            "vapid_public_key": vapid_creds["public"],
            "vapid_private_key": SecretStr(vapid_creds["private"]),
            "vapid_subject": vapid_subject(settings, vapid_creds.get("subject", "")),
        }
    )
    async with pool.acquire() as conn:
        subs = await conn.fetch("SELECT * FROM push_subscriptions ORDER BY id")
    if not subs:
        return out
    payload = json.dumps({"title": title[:120], "body": body[:400], "url": url, "tag": tag or None}, ensure_ascii=False)
    for sub in subs:
        code = await anyio.to_thread.run_sync(_send, effective_settings, sub, payload)
        async with pool.acquire() as conn:
            if code < 300:
                out["sent"] += 1
                await conn.execute("UPDATE push_subscriptions SET last_ok_at=now(), failures=0 WHERE id=$1", sub["id"])
            elif code in GONE or sub["failures"] + 1 >= MAX_FAILURES:
                out["removed"] += 1
                await conn.execute("DELETE FROM push_subscriptions WHERE id=$1", sub["id"])
            else:
                out["failed"] += 1
                await conn.execute("UPDATE push_subscriptions SET failures=failures+1 WHERE id=$1", sub["id"])
                log.warning("web push to %s failed: %s", sub["device"] or sub["id"], code)
    return out


async def min_urgency(conn: asyncpg.Connection) -> str:
    v = await conn.fetchval("SELECT value FROM settings WHERE key='push.min_urgency'")
    return v if v in ("urgent", "normal") else "normal"


async def notify(
    pool: asyncpg.Pool,
    settings: Settings,
    loop: Any,
    *,
    key: str,
    title: str,
    body: str,
    urgency: str,
    url: str = "/#/today",
    sealer: Any | None = None,
) -> dict[str, Any]:
    """按紧急程度分发。key 用来防重：同一个 key 的中台提醒只发一次（told 表）。
    铁律门禁（ACT-405）：仅 urgent 级别事件允许触发手机锁屏 Web Push，常规通知绝不打扰锁屏。
    """
    out: dict[str, Any] = {"urgency": urgency}
    if urgency == "quiet":
        return out
    async with pool.acquire() as conn:
        threshold = await min_urgency(conn)
    should_push = urgency == "urgent" or (urgency == "normal" and threshold == "normal")
    if should_push:
        try:
            out["push"] = await push(pool, settings, title=title, body=body, url=url, tag=key, sealer=sealer)
        except Exception as exc:  # noqa: BLE001 — 推不出去不能挡住落库
            log.exception("push failed")
            out["push_error"] = type(exc).__name__
    if urgency == "urgent" and loop is not None:
        from .loop import LoopError, tell_once

        try:
            told = await tell_once(pool, loop, key, (f"{title}：{body}" if body else title)[:600])
            out["tell"] = bool(told)
        except LoopError as exc:
            out["tell_error"] = str(exc)[:200]
    return out
