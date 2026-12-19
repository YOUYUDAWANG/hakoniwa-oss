"""实时收信守护引擎：IMAP RFC 2177 IDLE 秒级推送 + Gmail historyId 自适应脉搏。

层级约束：依赖 mail / streams / db.heartbeat，零循环导入、零函数内晚引入。
"""

from __future__ import annotations

import logging
import select
import threading
import time as _time

import anyio
import asyncpg
import httpx

from . import mail, streams
from .db import heartbeat
from .mail import Client, ReauthError
from .seal import Sealer

log = logging.getLogger("hakoniwa.mail_realtime")

_IMAP_IDLE_RENEW_SECONDS = 540.0    # 每 9 分钟续期一次 IDLE（符合 RFC 2177，远低于服务商 15-29m 超时）
_GMAIL_PULSE_ACTIVE_SECONDS = 12.0  # 有在线客户端时每 12 秒查 1 次（仅 2 配额单位）
_GMAIL_PULSE_IDLE_SECONDS = 55.0    # 无在线客户端时降频至 55 秒


def _imap_idle_wait_once(
    host: str,
    port: int,
    user: str,
    password: str,
    stop_event: threading.Event,
    renew_seconds: float = _IMAP_IDLE_RENEW_SECONDS,
) -> str:
    """在单条只读 INBOX 连接上等待 IMAP IDLE 推送。

    返回值：
    - `"activity"`: 服务端推送了 EXISTS / RECENT / EXPUNGE / FETCH，需要立刻增量收信
    - `"timeout"`: 正常到期续期（无新事件）
    - `"unsupported"`: 该服务器不支持 IDLE 扩展，退出长连改走轮询
    - `"stopped"`: 收到服务退出信号
    """
    M = mail._imap_login(host, port, user, password)  # noqa: SLF001
    try:
        caps = {str(c).upper() for c in (getattr(M, "capabilities", None) or ())}
        if "IDLE" not in caps:
            return "unsupported"
        typ, _ = M.select("INBOX", readonly=True)
        if typ != "OK":
            return "timeout"
        tag = M._new_tag()  # noqa: SLF001
        sock = M.socket()
        sock.settimeout(15.0)
        M.send(tag + b" IDLE\r\n")
        ack = M.readline()
        if not ack or not ack.startswith(b"+"):
            return "unsupported"

        deadline = _time.monotonic() + renew_seconds
        activity = False
        while not stop_event.is_set() and _time.monotonic() < deadline:
            remaining = max(0.2, min(2.0, deadline - _time.monotonic()))
            pending = getattr(sock, "pending", None)
            has_data = bool(pending and pending() > 0)
            if not has_data:
                ready, _, _ = select.select([sock], [], [], remaining)
                has_data = bool(ready)
            if not has_data:
                continue
            line = M.readline()
            if not line:
                raise ConnectionResetError("IMAP IDLE EOF")
            upper = line.upper()
            if upper.startswith(b"* ") and (
                b" EXISTS" in upper or b" RECENT" in upper or b" EXPUNGE" in upper or b" FETCH" in upper
            ):
                activity = True
                break
            if upper.startswith(b"* BYE"):
                raise ConnectionResetError("IMAP BYE")

        try:
            sock.settimeout(5.0)
            M.send(b"DONE\r\n")
            for _ in range(8):
                resp = M.readline()
                if not resp or resp.startswith(tag):
                    break
        except OSError:
            pass

        if stop_event.is_set():
            return "stopped"
        return "activity" if activity else "timeout"
    finally:
        try:
            M.logout()
        except Exception:  # noqa: BLE001
            pass


async def _check_gmail_account_has_delta(
    http: httpx.AsyncClient,
    client: Client,
    sealer: Sealer,
    acct: asyncpg.Record,
) -> bool:
    """极轻量探测单个 Gmail 账号是否有新变动（仅 2 quota、无变化时零写库、零加锁）。"""
    hid = str(acct["history_id"] or "").strip()
    if not hid:
        return True
    token = await mail.access_token(http, client, sealer.open(acct["refresh_token"]))
    h = {"Authorization": f"Bearer {token}"}
    r = await mail.gmail_get(http, f"{mail.API}/history", {"startHistoryId": hid, "maxResults": 1}, h)
    if r.status_code == 404:
        return True
    if r.status_code >= 400:
        return False
    j = r.json()
    if j.get("history"):
        return True
    newest = str(j.get("historyId") or "").strip()
    return bool(newest and newest != hid)


async def run_mail_realtime(pool: asyncpg.Pool, sealer: Sealer) -> None:
    """实时收信守护循环：IMAP 走 RFC 2177 IDLE 秒级推送，Gmail 走客户端在线自适应 12 秒 historyId 脉搏。"""
    await anyio.sleep(8)
    stop_event = threading.Event()
    unsupported_idle: set[str] = set()
    active_idle_accounts: set[str] = set()

    async def _watch_imap_account(email_addr: str) -> None:
        backoff = 10.0
        try:
            while not stop_event.is_set():
                async with pool.acquire() as conn:
                    row = await conn.fetchrow(
                        "SELECT email, imap_host, imap_port, refresh_token, needs_reauth FROM mail_accounts WHERE email=$1 AND kind='imap'",
                        email_addr,
                    )
                if row is None or row["needs_reauth"]:
                    return
                try:
                    password = sealer.open(row["refresh_token"])
                    status = await anyio.to_thread.run_sync(
                        _imap_idle_wait_once,
                        row["imap_host"],
                        int(row["imap_port"] or 993),
                        row["email"],
                        password,
                        stop_event,
                    )
                except Exception as exc:  # noqa: BLE001
                    log.debug("imap idle reconnect (%s): %s", email_addr, exc)
                    await anyio.sleep(backoff)
                    backoff = min(120.0, backoff * 1.8)
                    continue
                backoff = 10.0
                if status == "stopped":
                    return
                if status == "unsupported":
                    unsupported_idle.add(email_addr)
                    log.info("imap idle unsupported for %s; falling back to periodic sync", email_addr)
                    return
                if status == "activity":
                    try:
                        await mail.sync_now(pool, sealer, account_email=email_addr)
                    except Exception:  # noqa: BLE001
                        log.debug("imap idle sync_now failed (%s)", email_addr, exc_info=True)
        finally:
            active_idle_accounts.discard(email_addr)

    async def _pulse_loop(tg: anyio.abc.TaskGroup) -> None:
        last_hb = 0.0
        async with httpx.AsyncClient(
            timeout=httpx.Timeout(20.0, connect=8.0),
            headers={"User-Agent": "alife-mail-realtime"},
        ) as http:
            while not stop_event.is_set():
                try:
                    async with pool.acquire() as conn:
                        client = await mail.load_client(conn, sealer)
                        accts = await conn.fetch(
                            "SELECT * FROM mail_accounts WHERE NOT needs_reauth ORDER BY email"
                        )
                    for a in accts:
                        if a["kind"] == "imap" and a["email"] not in active_idle_accounts and a["email"] not in unsupported_idle:
                            active_idle_accounts.add(a["email"])
                            tg.start_soon(_watch_imap_account, a["email"])

                    if client is not None:
                        gmail_accts = [a for a in accts if a["kind"] == "gmail"]
                        changed_gmails: list[str] = []

                        async def _probe_gmail(acct: asyncpg.Record) -> None:
                            try:
                                if await _check_gmail_account_has_delta(http, client, sealer, acct):
                                    changed_gmails.append(acct["email"])
                            except ReauthError:
                                async with pool.acquire() as c2:
                                    await c2.execute(
                                        "UPDATE mail_accounts SET needs_reauth=true, last_error='授权已失效，请重新连接' WHERE email=$1",
                                        acct["email"],
                                    )
                            except Exception as exc:  # noqa: BLE001
                                log.debug("gmail pulse probe failed (%s): %s", acct["email"], exc)

                        if gmail_accts:
                            async with anyio.create_task_group() as probe_tg:
                                for ga in gmail_accts:
                                    probe_tg.start_soon(_probe_gmail, ga)
                        for email_addr in changed_gmails:
                            try:
                                await mail.sync_now(pool, sealer, account_email=email_addr)
                            except Exception:  # noqa: BLE001
                                log.debug("gmail realtime sync_now failed (%s)", email_addr, exc_info=True)

                    now_m = _time.monotonic()
                    if accts and (now_m - last_hb) >= 25.0:
                        async with pool.acquire() as conn:
                            await heartbeat(conn, "mail_realtime")
                        last_hb = now_m
                except Exception:  # noqa: BLE001
                    log.debug("mail realtime pulse tick failed", exc_info=True)

                delay = _GMAIL_PULSE_ACTIVE_SECONDS if streams.active_subscriber_count() > 0 else _GMAIL_PULSE_IDLE_SECONDS
                await anyio.sleep(delay)

    try:
        async with anyio.create_task_group() as tg:
            tg.start_soon(_pulse_loop, tg)
    finally:
        stop_event.set()
