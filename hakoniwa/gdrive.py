"""谷歌网盘（只读）：给声纹用的录音来源。

用户 2026-11-11 定了饭耳的录音放谷歌网盘（「录音就放到谷歌网盘」），箱庭一直拿不到音频。2026-11-15 声纹试验后用户选了「连谷歌网盘」。

- 授权：复用设置页里填的那个 Google OAuth 客户端（和 Gmail 同一个），只要 drive.readonly 一项，多给不收。
  回调地址也和 Gmail 共用（/api/connect/gmail/callback，按 state 记的 provider 分流），不用去 Google Cloud 再登记一个地址。
  要先在那个 Google Cloud 项目里启用 Google Drive API，否则连上以后第一步就报错。
- drive.readonly 是 Google 给的最小的「能读已有文件」的权限，范围是整个网盘，没有只读某个文件夹的档位。
  箱庭这边只在「饭耳」文件夹里逐层找录音（见 list_recordings），不做全盘搜索，不读别的；refresh token 加密存在 settings 里。
- 这里只管连接、列文件、下载。录音不落库：调用方拿到字节算完声纹就丢。
"""

from __future__ import annotations

import html
import json
import re
import secrets
from datetime import datetime, timezone
from typing import Any
from urllib.parse import urlencode

import asyncpg
import httpx
from starlette.responses import HTMLResponse, Response

from . import google_oauth
from .config import Settings
from .seal import Sealer

SCOPE_FULL = "https://www.googleapis.com/auth/drive"
SCOPE_READ = "https://www.googleapis.com/auth/drive.readonly"
SCOPE_FILE = "https://www.googleapis.com/auth/drive.file"
ALLOWED_SCOPES = frozenset({SCOPE_FULL, SCOPE_READ, SCOPE_FILE})
SCOPE = SCOPE_FULL
SHORTCUT = "application/vnd.google-apps.shortcut"
API = "https://www.googleapis.com/drive/v3"
UPLOAD_API = "https://www.googleapis.com/upload/drive/v3"
PROVIDER = "gdrive"
PROVIDER_ACCOUNT = "gdrive:account"
PROVIDERS = frozenset({PROVIDER, PROVIDER_ACCOUNT})
KEY_TOKEN, KEY_EMAIL, KEY_AT, KEY_SCOPES = (
    "gdrive.refresh_token", "gdrive.email", "gdrive.connected_at", "gdrive.scopes",
)
MAX_AUDIO = 64 * 1024 * 1024      # 一块 15 分钟的录音约 7MB；超过这个的不下
FILE_FIELDS = "id,name,mimeType,size,parents,createdTime,modifiedTime"
_FOLDER_CACHE: dict[tuple[str, str], str] = {}


class DriveError(Exception):
    pass


class ApiDisabled(DriveError):
    """那个 Google Cloud 项目没启用 Google Drive API：要用户去控制台点一下启用。"""


def enable_url(client_id: str) -> str:
    """启用 Drive API 的直达链接。OAuth 客户端 ID 开头那串数字就是项目编号。"""
    project = (client_id or "").split("-")[0]
    return "https://console.developers.google.com/apis/api/drive.googleapis.com/overview" + (f"?project={project}" if project.isdigit() else "")


def result_page(ok: bool, message: str, *, link: str = "", link_text: str = "") -> str:
    """连接结果页。原来失败后跳回设置页，设置页不认 gdrive_error，用户什么都看不到，以为连上了（2026-11-15 第一次授权就是这样）。"""
    extra = f'<p><a class="go" href="{html.escape(link, quote=True)}" target="_blank" rel="noopener">{html.escape(link_text)}</a></p>' if link else ""
    retry = "" if ok else '<p><a href="/api/connect/gdrive/start">启用好了，再连一次</a></p>'
    return f"""<!doctype html><html lang="zh"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>谷歌网盘 · 箱庭</title><style>
:root{{--bg:#fff;--ink:#1c1b19;--sub:#6f6a62;--accent:#315f91}}
@media (prefers-color-scheme:dark){{:root{{--bg:#121110;--ink:#f1eee8;--sub:#a39d93;--accent:#8fb4dc}}}}
body{{margin:0;background:var(--bg);color:var(--ink);font:15px/1.6 -apple-system,"PingFang SC",system-ui,sans-serif}}
main{{max-width:560px;margin:18vh auto 0;padding:0 20px}}h1{{font-size:22px;font-weight:650;letter-spacing:-.3px;margin:0 0 8px}}
p{{margin:0 0 14px}}a{{color:var(--accent)}}a.go{{display:inline-block;background:var(--accent);color:#fff;text-decoration:none;border-radius:999px;padding:7px 16px}}
.sub{{color:var(--sub)}}</style><main>
<h1>{"谷歌网盘连上了" if ok else "谷歌网盘没连上"}</h1>
<p>{html.escape(message)}</p>{extra}{retry}
<p class="sub"><a href="/">回箱庭</a></p></main></html>"""


async def start(
    conn: asyncpg.Connection,
    sealer: Sealer,
    settings: Settings,
    who: str,
    *,
    mode: str = "primary",
    login_hint: str = "",
) -> str:
    client = await google_oauth.load_client(conn, sealer)
    if client is None:
        raise DriveError("先在设置页填 Google OAuth 客户端的 ID 和密钥")
    provider = PROVIDER_ACCOUNT if str(mode or "").strip().lower() == "account" else PROVIDER
    state = secrets.token_urlsafe(24)
    await conn.execute("DELETE FROM oauth_states WHERE created_at < now() - interval '15 minutes'")
    await conn.execute("INSERT INTO oauth_states(state, provider, created_by) VALUES ($1, $2, $3)", state, provider, who)
    params = {
        "client_id": client.client_id, "redirect_uri": google_oauth.redirect_uri(settings), "response_type": "code", "scope": SCOPE,
        "access_type": "offline", "prompt": "consent select_account", "include_granted_scopes": "false", "state": state,
    }
    hint = str(login_hint or "").strip()
    if hint:
        params["login_hint"] = hint
    return google_oauth.AUTH_URL + "?" + urlencode(params)


async def is_ours(conn: asyncpg.Connection, state: str) -> bool:
    """这个 state 是不是网盘授权发起的（Gmail 和网盘共用一个回调地址，含主账号与多账号模式）。"""
    if not state:
        return False
    prov = await conn.fetchval("SELECT provider FROM oauth_states WHERE state = $1", state)
    return prov in PROVIDERS


async def _set(conn: asyncpg.Connection, key: str, value: str, who: str) -> None:
    await conn.execute("""INSERT INTO settings(key, value, updated_by) VALUES ($1, $2, $3)
                          ON CONFLICT (key) DO UPDATE SET value=EXCLUDED.value, updated_by=EXCLUDED.updated_by, updated_at=now()""", key, value, who)


def _api_error(r: httpx.Response) -> DriveError:
    try:
        err = r.json().get("error") or {}
    except ValueError:
        err = {}
    reasons = " ".join(str(e.get("reason") or "") for e in (err.get("errors") or [])) + " " + str(err.get("status") or "") + " " + str(err.get("message") or "")
    if "accessNotConfigured" in reasons or "SERVICE_DISABLED" in reasons or "has not been used in project" in reasons:
        return ApiDisabled("这个 Google Cloud 项目还没启用 Google Drive API：到 Google Cloud 控制台的「API 和服务」里启用它，过一两分钟再连一次")
    return DriveError(f"谷歌网盘拒绝了：{err.get('message') or r.status_code}")


async def finish(conn: asyncpg.Connection, sealer: Sealer, settings: Settings, http: httpx.AsyncClient, code: str, state: str, who: str) -> str:
    row = await conn.fetchrow(
        "DELETE FROM oauth_states WHERE state=$1 AND provider = ANY($2::text[]) AND created_at > now() - interval '15 minutes' RETURNING created_by, provider",
        state, list(PROVIDERS),
    )
    if row is None:
        raise DriveError("授权过期了或不是从箱庭发起的，再点一次连接")
    provider = str(row["provider"] or PROVIDER)
    client = await google_oauth.load_client(conn, sealer)
    if client is None:
        raise DriveError("客户端设置不见了")
    try:
        tok = await google_oauth.post_token(
            http,
            {
                "code": code,
                "client_id": client.client_id,
                "client_secret": client.client_secret,
                "redirect_uri": google_oauth.redirect_uri(settings),
                "grant_type": "authorization_code",
            },
        )
    except google_oauth.GoogleOAuthError as exc:
        raise DriveError(str(exc)) from exc
    granted = set(tok.get("scope", "").split())
    if not (granted & {SCOPE_FULL, SCOPE_READ}):
        raise DriveError("Google 没给查看网盘文件的权限（同意页里那一项要勾上）")
    if granted - ALLOWED_SCOPES:
        raise DriveError("拿到的权限比要的多（只要 Google Drive 网盘权限），不收；重新连接时别勾别的")
    if not tok.get("refresh_token"):
        raise DriveError("Google 没给长期授权；到 Google 账号的「第三方应用」里移除箱庭后再连一次")
    try:
        r = await http.get(f"{API}/about", params={"fields": "user(emailAddress)"}, headers={"Authorization": f"Bearer {tok['access_token']}"})
    except httpx.HTTPError as exc:
        raise DriveError(f"连不上谷歌网盘：{type(exc).__name__}") from exc
    if r.status_code >= 400:
        raise _api_error(r)
    email = str((r.json().get("user") or {}).get("emailAddress") or "").strip().lower()
    if not email:
        raise DriveError("没拿到 Google 账号邮箱")
    sealed_rt = sealer.seal(tok["refresh_token"])
    scopes_str = " ".join(sorted(granted))
    now_dt = datetime.now(timezone.utc)
    has_primary = bool(await conn.fetchval("SELECT value FROM settings WHERE key = $1", KEY_TOKEN))
    primary_email = str(await conn.fetchval("SELECT value FROM settings WHERE key = $1", KEY_EMAIL) or "").strip().lower()
    # 主账号走「附加账号」入口重连时也要换掉主副本：后台任务默认读主副本，不换就一直拿旧的失效授权
    make_primary = (provider == PROVIDER) or (not has_primary) or (email == primary_email)
    if make_primary:
        await _set(conn, KEY_TOKEN, sealed_rt, who)
        await _set(conn, KEY_EMAIL, email, who)
        await _set(conn, KEY_AT, now_dt.isoformat(), who)
        await _set(conn, KEY_SCOPES, scopes_str, who)
        await conn.execute("UPDATE gdrive_accounts SET is_primary = FALSE WHERE email <> $1", email)
    await conn.execute(
        """INSERT INTO gdrive_accounts(email, refresh_token, scopes, is_primary, connected_at, connected_by, updated_at)
           VALUES ($1, $2, $3, $4, $5, $6, now())
           ON CONFLICT (email) DO UPDATE SET
               refresh_token = EXCLUDED.refresh_token,
               scopes = EXCLUDED.scopes,
               is_primary = CASE WHEN EXCLUDED.is_primary THEN TRUE ELSE gdrive_accounts.is_primary END,
               connected_by = EXCLUDED.connected_by,
               updated_at = now()""",
        email, sealed_rt, scopes_str, make_primary, now_dt, who,
    )
    return email


def scope_flags(raw_scopes: str) -> tuple[bool, bool, str]:
    """解析账号已授予的 Google Drive 权限档位：(writable, can_share, 给人看的说明)。"""
    scopes = {s for s in re.split(r"[\s,]+", str(raw_scopes or "")) if s}
    can_share = SCOPE_FULL in scopes
    writable = can_share or (SCOPE_FILE in scopes)
    if can_share:
        label = "完整读写与共享（不删原件）"
    elif writable:
        label = "读写（自建归档/转存，共享需重连升权）"
    else:
        label = "只读"
    return writable, can_share, label


async def list_accounts(conn: asyncpg.Connection) -> list[dict[str, Any]]:
    """列出箱庭已绑定的全部谷歌网盘账号（兼容仅存在 settings 里的旧主账号）。"""
    rows = await conn.fetch(
        "SELECT email, scopes, is_primary, connected_at, updated_at FROM gdrive_accounts ORDER BY is_primary DESC, connected_at ASC"
    )
    out: list[dict[str, Any]] = []
    seen: set[str] = set()
    for r in rows:
        em = str(r["email"] or "").strip().lower()
        if not em or em in seen:
            continue
        seen.add(em)
        writable, can_share, label = scope_flags(str(r["scopes"] or ""))
        out.append({
            "email": em,
            "is_primary": bool(r["is_primary"]),
            "writable": writable,
            "can_share": can_share,
            "scope": label,
            "connected_at": r["connected_at"].isoformat() if r["connected_at"] else "",
        })
    # 平滑兜底：测试或旧库里只写了 settings['gdrive.refresh_token'] 未写 gdrive_accounts 时也可见
    srows = {r["key"]: r["value"] for r in await conn.fetch(
        "SELECT key, value FROM settings WHERE key = ANY($1::text[])", [KEY_TOKEN, KEY_EMAIL, KEY_AT, KEY_SCOPES],
    )}
    legacy_email = str(srows.get(KEY_EMAIL) or "").strip().lower()
    if srows.get(KEY_TOKEN) and legacy_email and legacy_email not in seen:
        writable, can_share, label = scope_flags(srows.get(KEY_SCOPES) or "")
        out.insert(0, {
            "email": legacy_email,
            "is_primary": True,
            "writable": writable,
            "can_share": can_share,
            "scope": label,
            "connected_at": srows.get(KEY_AT) or "",
        })
    return out


async def status(conn: asyncpg.Connection) -> dict[str, Any]:
    rows = {r["key"]: r["value"] for r in await conn.fetch(
        "SELECT key, value FROM settings WHERE key = ANY($1::text[])", [KEY_TOKEN, KEY_EMAIL, KEY_AT, KEY_SCOPES],
    )}
    connected = bool(rows.get(KEY_TOKEN))
    writable_raw, can_share_raw, label = scope_flags(rows.get(KEY_SCOPES) or "")
    writable = bool(connected and writable_raw)
    can_share = bool(connected and can_share_raw)
    scope_label = label if writable else "只读（重连一次可开启自动归档写入与共享）"
    accounts = await list_accounts(conn)
    return {
        "connected": connected,
        "email": rows.get(KEY_EMAIL) or "",
        "connected_at": rows.get(KEY_AT) or "",
        "scope": scope_label,
        "writable": writable,
        "can_share": can_share,
        "accounts": accounts,
    }


async def disconnect(conn: asyncpg.Connection, sealer: Sealer, http: httpx.AsyncClient, *, email: str = "") -> bool:
    target = str(email or "").strip().lower()
    if target:
        row = await conn.fetchrow("SELECT email, refresh_token, is_primary FROM gdrive_accounts WHERE lower(email) = $1", target)
        if row is None:
            return False
        try:
            await http.post(google_oauth.REVOKE_URL, data={"token": sealer.open(row["refresh_token"])})
        except httpx.HTTPError:
            pass
        await conn.execute("DELETE FROM gdrive_accounts WHERE lower(email) = $1", target)
        primary_email = str(await conn.fetchval("SELECT value FROM settings WHERE key = $1", KEY_EMAIL) or "").strip().lower()
        if row["is_primary"] or primary_email == target:
            await conn.execute("DELETE FROM settings WHERE key = ANY($1::text[])", [KEY_TOKEN, KEY_EMAIL, KEY_AT, KEY_SCOPES])
        _FOLDER_CACHE.clear()
        return True
    stored = await conn.fetchval("SELECT value FROM settings WHERE key = $1", KEY_TOKEN)
    primary_email = str(await conn.fetchval("SELECT value FROM settings WHERE key = $1", KEY_EMAIL) or "").strip().lower()
    if not stored:
        return False
    try:
        await http.post(google_oauth.REVOKE_URL, data={"token": sealer.open(stored)})      # Google 那边也收回
    except httpx.HTTPError:
        pass
    await conn.execute("DELETE FROM settings WHERE key = ANY($1::text[])", [KEY_TOKEN, KEY_EMAIL, KEY_AT, KEY_SCOPES])
    if primary_email:
        await conn.execute("DELETE FROM gdrive_accounts WHERE lower(email) = $1", primary_email)
    _FOLDER_CACHE.clear()
    return True


async def access_token(conn: asyncpg.Connection, sealer: Sealer, http: httpx.AsyncClient, *, email: str = "") -> str:
    target = str(email or "").strip().lower()
    stored: str | None = None
    if target:
        stored = await conn.fetchval("SELECT refresh_token FROM gdrive_accounts WHERE lower(email) = $1", target)
        if not stored:
            legacy_em = str(await conn.fetchval("SELECT value FROM settings WHERE key = $1", KEY_EMAIL) or "").strip().lower()
            if legacy_em == target:
                stored = await conn.fetchval("SELECT value FROM settings WHERE key = $1", KEY_TOKEN)
        if not stored:
            raise DriveError(f"还没连谷歌网盘账号 {target}")
    else:
        stored = await conn.fetchval("SELECT value FROM settings WHERE key = $1", KEY_TOKEN)
        if not stored:
            stored = await conn.fetchval("SELECT refresh_token FROM gdrive_accounts ORDER BY is_primary DESC, connected_at ASC LIMIT 1")
    client = await google_oauth.load_client(conn, sealer)
    if not stored or client is None:
        raise DriveError("还没连谷歌网盘")
    try:
        return await google_oauth.access_token(http, client, sealer.open(stored))
    except google_oauth.GoogleReauthError as exc:
        who_txt = f"（{target}）" if target else ""
        raise DriveError(f"谷歌网盘{who_txt}的授权失效了，要重新连接一次") from exc
    except google_oauth.GoogleOAuthError as exc:
        raise DriveError(str(exc)) from exc


FOLDER = "application/vnd.google-apps.folder"
ROOT_NAME = "饭耳"                # 饭耳在网盘里的保存位置：饭耳/记录/年/月/日/录音/15点09分32秒.m4a
AUDIO_EXT = (".m4a", ".aac", ".mp3", ".wav", ".caf")


async def _children(http: httpx.AsyncClient, token: str, parent: str, *, folders: bool) -> list[dict[str, Any]]:
    """一个文件夹的直接下级。只按「上级是谁」查，不做全盘搜索。"""
    q = f"'{parent}' in parents and trashed = false and mimeType {'=' if folders else '!='} '{FOLDER}'"
    out: list[dict[str, Any]] = []
    page = ""
    while True:
        params = {"q": q, "fields": f"nextPageToken,files({FILE_FIELDS})", "pageSize": "1000", "spaces": "drive"}
        if page:
            params["pageToken"] = page
        r = await http.get(f"{API}/files", params=params, headers={"Authorization": f"Bearer {token}"})
        if r.status_code >= 400:
            raise _api_error(r)
        j = r.json()
        out.extend(j.get("files") or [])
        page = j.get("nextPageToken") or ""
        if not page:
            return out


def _folder_cache(http: httpx.AsyncClient) -> dict[tuple[str, str], str]:
    transport = getattr(http, "_transport", None)
    if isinstance(transport, httpx.MockTransport):
        c = getattr(transport, "_gdrive_folder_cache", None)
        if c is None:
            c = {}
            setattr(transport, "_gdrive_folder_cache", c)
        return c
    if len(_FOLDER_CACHE) > 2048:
        _FOLDER_CACHE.clear()
    return _FOLDER_CACHE


async def _find_child_folder(http: httpx.AsyncClient, token: str, parent: str, name: str) -> str:
    for f in await _children(http, token, parent, folders=True):
        if f.get("name") == name:
            return str(f["id"])
    return ""


async def _ensure_folder(
    http: httpx.AsyncClient, token: str, parent: str, name: str, cache: dict[tuple[str, str], str],
) -> str:
    key = (parent, name)
    if key in cache and cache[key]:
        return cache[key]
    found = await _find_child_folder(http, token, parent, name)
    if found:
        cache[key] = found
        return found
    r = await http.post(
        f"{API}/files",
        params={"fields": "id,name,mimeType"},
        headers={"Authorization": f"Bearer {token}"},
        json={"name": name, "mimeType": FOLDER, "parents": [parent]},
    )
    if r.status_code >= 400:
        raise _api_error(r)
    fid = str(r.json()["id"])
    cache[key] = fid
    return fid


async def upload_recording(
    http: httpx.AsyncClient,
    token: str,
    *,
    day_str: str,
    filename: str,
    data: bytes,
    mime_type: str = "audio/mp4",
    root_name: str = "箱庭",
    replace_existing: bool = False,
) -> dict[str, Any]:
    """按根目录（默认「箱庭」）→ 记录 → 年 → 月 → 日 → 录音 查找或建目录并上传音频。

    同名默认幂等，不覆盖已有文件。replace_existing 只给「同一块坏录音重传了完好音频」用：覆盖那一个文件的内容。
    """
    if not data:
        raise DriveError("空录音不上传")
    if len(data) > MAX_AUDIO:
        raise DriveError("文件太大，不像一块录音")
    parts = str(day_str or "").split("-")
    if len(parts) != 3 or not all(p.isdigit() for p in parts):
        raise DriveError(f"日期格式不对：{day_str}")
    y, m, d = parts
    cache = _folder_cache(http)
    parent = "root"
    for seg in (root_name, "记录", y, m, d, "录音"):
        parent = await _ensure_folder(http, token, parent, seg, cache)
    for existing in await _children(http, token, parent, folders=False):
        if existing.get("name") != filename:
            continue
        fid = str(existing["id"])
        if not replace_existing:
            return {
                "id": fid,
                "name": str(existing["name"]),
                "size": int(existing.get("size") or len(data)),
            }
        r = await http.patch(
            f"{UPLOAD_API}/files/{fid}",
            params={"uploadType": "media", "fields": "id,name,size"},
            headers={"Authorization": f"Bearer {token}", "Content-Type": mime_type},
            content=bytes(data),
            timeout=120.0,
        )
        if r.status_code >= 400:
            raise _api_error(r)
        j = r.json()
        return {
            "id": str(j.get("id") or fid),
            "name": str(j.get("name") or filename),
            "size": int(j.get("size") or len(data)),
        }
    boundary = f"hkdrive_{secrets.token_hex(12)}"
    meta_bytes = json.dumps({"name": filename, "parents": [parent], "mimeType": mime_type}, ensure_ascii=False).encode("utf-8")
    body = (
        f"--{boundary}\r\nContent-Type: application/json; charset=UTF-8\r\n\r\n".encode("ascii")
        + meta_bytes
        + f"\r\n--{boundary}\r\nContent-Type: {mime_type}\r\n\r\n".encode("ascii")
        + bytes(data)
        + f"\r\n--{boundary}--\r\n".encode("ascii")
    )
    r = await http.post(
        f"{UPLOAD_API}/files",
        params={"uploadType": "multipart", "fields": "id,name,size"},
        headers={
            "Authorization": f"Bearer {token}",
            "Content-Type": f"multipart/related; boundary={boundary}",
        },
        content=body,
        timeout=120.0,
    )
    if r.status_code >= 400:
        raise _api_error(r)
    j = r.json()
    return {
        "id": str(j["id"]),
        "name": str(j.get("name") or filename),
        "size": int(j.get("size") or len(data)),
    }


async def list_recordings(
    http: httpx.AsyncClient,
    token: str,
    days: list[str],
    *,
    roots: tuple[str, ...] | list[str] = ("饭耳", "箱庭"),
) -> dict[str, list[dict[str, Any]]]:
    """这几天（YYYY-MM-DD）的录音文件：{日期: [{id, name, size, root}]}。

    只从网盘根下的指定文件夹（默认「饭耳」和「箱庭」）一层层往下走（记录/年/月/日/录音），每一步都只列指定文件夹的下级，
    别的文件夹和文件碰都不碰。2026-11-15 第一版按「类型是音频或名字带 .m4a」做全盘搜索，
    谷歌的 contains 匹配得很宽，把网盘根下一个文档的名字也列了出来：授权是整盘只读，查询不能也这么宽。
    """
    out: dict[str, list[dict[str, Any]]] = {}
    day_set = sorted(set(days))
    if not day_set:
        return out
    cache: dict[tuple[str, str], str] = {}

    async def step(parent: str, name: str) -> str:
        if not parent:
            return ""
        if (parent, name) not in cache:
            cache[(parent, name)] = await _find_child_folder(http, token, parent, name)
        return cache[(parent, name)]

    for root_name in roots:
        root_id = await step("root", root_name)
        base = await step(root_id, "记录") if root_id else ""
        if not base:
            continue
        for day in day_set:
            y, m, d = day.split("-")
            rec = await step(await step(await step(await step(base, y), m), d), "录音")
            if not rec:
                continue
            files = [f for f in await _children(http, token, rec, folders=False)
                     if str(f.get("mimeType") or "").startswith("audio/") or str(f.get("name") or "").lower().endswith(AUDIO_EXT)]
            if not files:
                continue
            items = [{"id": f["id"], "name": f["name"], "size": int(f.get("size") or 0), "root": root_name}
                     for f in sorted(files, key=lambda x: x["name"])]
            out.setdefault(day, []).extend(items)
    for day in out:
        out[day].sort(key=lambda x: (x["name"], x.get("root", "")))
    return out


async def download(http: httpx.AsyncClient, token: str, file_id: str, size: int | None = None) -> bytes:
    """下载一个文件的内容。只给录音用：超过 MAX_AUDIO 的不下。"""
    if size is not None and int(size) > MAX_AUDIO:
        raise DriveError("文件太大，不像一块录音")
    r = await http.get(f"{API}/files/{file_id}", params={"alt": "media"}, headers={"Authorization": f"Bearer {token}"}, timeout=120.0)
    if r.status_code >= 400:
        raise _api_error(r)
    if len(r.content) > MAX_AUDIO:
        raise DriveError("文件太大，不像一块录音")
    return r.content


async def handle_oauth_callback(
    q: Any,
    who: Any,
    *,
    state: Any,
    google_http: Any,
    audit_fn: Any,
) -> Response:
    """处理 Google Drive OAuth 回调（经 google_oauth 回调注册表由公共回调动态派发）。"""
    def page(ok: bool, msg: str, **kw: str) -> Response:
        return HTMLResponse(
            result_page(ok, msg, **kw),
            headers={"cache-control": "no-store", "referrer-policy": "no-referrer"},
        )

    if q.get("error"):
        async with state.pool.acquire() as conn:
            await conn.execute("DELETE FROM oauth_states WHERE state = $1", q.get("state", ""))
        return page(
            False,
            "在 Google 的同意页上取消了，什么都没存。" if q.get("error") == "access_denied" else f"Google 返回了：{q.get('error')}",
        )
    try:
        async with google_http() as http, state.pool.acquire() as conn:
            email = await finish(conn, state.sealer, state.settings, http, q.get("code", ""), q.get("state", ""), who.actor)
            gd_st = await status(conn)
    except ApiDisabled as exc:
        await audit_fn(who, "gdrive_connect", {}, {"error": str(exc)}, ok=False)
        async with state.pool.acquire() as conn:
            client = await google_oauth.load_client(conn, state.sealer)
        return page(
            False,
            "你在 Google 那边同意了，但这个 Google Cloud 项目还没启用 Google Drive API，箱庭读不了网盘，所以没存授权。点下面的按钮启用，等一两分钟再连一次。",
            link=enable_url(client.client_id if client else ""),
            link_text="去启用 Google Drive API",
        )
    except DriveError as exc:
        await audit_fn(who, "gdrive_connect", {}, {"error": str(exc)}, ok=False)
        return page(False, str(exc))
    await audit_fn(who, "gdrive_connect", {"account": email, "writable": gd_st["writable"]}, {"ok": True})
    acc = next((a for a in (gd_st.get("accounts") or []) if a.get("email") == email), None)
    acc_writable = bool(acc.get("writable")) if acc else bool(gd_st["writable"])
    mode_note = "已开启读取与自建文件夹写入，可以回到和虹夏的对话继续了。" if acc_writable else "只读权限已就绪。"
    return page(True, f"账号 {email} 已连上谷歌网盘，{mode_note}")


def register_oauth_callback() -> None:
    google_oauth.register_callback_handler(
        PROVIDER,
        is_ours_fn=is_ours,
        handle_callback_fn=handle_oauth_callback,
    )


def unregister_oauth_callback() -> None:
    google_oauth.unregister_callback_handler(PROVIDER)


register_oauth_callback()
