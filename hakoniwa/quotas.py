"""额度：Colab 的 CU、Grok 的额度、各家模型 API 的余额或配额（2026-11-07 用户要加）。

数据在 quotas 表，集合声明在 domains.py（网页、管家、MCP 的增删改都走那里）。这里管三件事：
1. 自动采，按 auto_key 更新那一条，数是看到多少记多少：
   - hg：Mac mini 上的 HG（Hachimi Gateway）管理台额度页显示的那几条（2026-11-15 需求：「那个额度条 我觉得就是和HG上面的同步就可以
     同步显示HG上面的那些东西」）。Mac mini 每 5 分钟调 HG 自己的 snapshot 和显示规则，把页面上显示的条目推到 /api/ingest
     （deploy/mac/hg-quota-push.py，事件 hg/quota），这里只照抄，不再自己推导。HG 不显示的（停用账号、过期读数）这里也没有。
   - cpa（2026-11-15 起停用，采集代码同日删掉）：原来由 MacBook 每小时 ssh 到 Mac mini 只读打开 HG 的原始库自己推导，
     和 HG 页面对不上（MacBook 合盖就停更，HG 早已不显示的读数还留着）。旧条目迁移 093 已归档；旧采集器要是还交 cpa 批次，
     ingest 照收不写库（RETIRED_SOURCES）。
   - colab：OCI 上官方 colab 命令行（google-colab-cli）已登录的各个 Google 账号，`colab usage` 报的 CU 余额。
     账号是 H3 启动器（~/services/colab-h3/h3ctl）登录的，这里只读余额，不开运行时。OCI 每 30 分钟查一次。
   - grok：MacBook 上 grok 命令行（Grok Build）登录的 SuperGrok 账号，用它自带的 stdio 协议问 `_x.ai/billing`
     （和界面里 /usage 同一份数：本期用了百分之几、哪天重置）。不开会话、不花额度。MacBook 每小时采一次交给 OCI。
   - 有公开余额接口的模型 API（OpenRouter、DeepSeek、Moonshot）：key 由用户在设置页填，加密存在 settings 表，
     OCI 每 30 分钟查一次（hakoniwa-inventory.service），资源页也能点「立即刷新」。
2. 采不到的说清楚为什么（MANUAL），页面上请用户手工录，不编数。
   2026-11-07 用户指出 Colab、Grok 在自己的项目里都有现成接口，改成自动采（之前误判为采不到）。
3. 汇总和提醒（digest）：快用完、快到期、过了重置点所以数已经旧了、该更新了。早报经 overview 读，周回顾经 hk_quotas 读。
"""

from __future__ import annotations

import asyncio
import json
import os
import re
import shutil
import tempfile
from dataclasses import dataclass
from pathlib import Path
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
from typing import Any, Callable
from zoneinfo import ZoneInfo

import asyncpg
import httpx

from . import jobs_registry
from .inventory import CollectError
from .seal import Sealer
from .status import ago as _ago   # 「多久以前」的说法只有 status.py 那一种

WARN_RATIO = Decimal("0.2")        # 有总量、没填「剩到多少提醒」时，剩 20% 提醒
EXPIRE_DAYS = 14                   # 「到期作废」的，提前 14 天提醒
SOON_RESET = timedelta(hours=24)   # 一天内就重置的窗口（5 小时、每日），快用完也不提醒
STALE_MANUAL_DAYS = 30             # 手工录的，30 天没更新算旧
STALE_AUTO_DAYS = 7                # 自动采的，7 天没看到新数算旧
TZ = ZoneInfo("Asia/Tokyo")        # 只填了日期的重置/到期，按东京那天结束算

# ---------- 采不到的：为什么、去哪看 ----------

MANUAL: list[dict[str, str]] = [
    {"service": "OpenAI API", "match": "openai", "unit": "USD", "reset_kind": "到期作废",
     "why": "OpenAI 不提供用 API key 查余额的接口，只能在 platform.openai.com 的 Billing 页看。"},
    {"service": "Anthropic API", "match": "anthropic", "unit": "USD", "reset_kind": "到期作废",
     "why": "Anthropic 的 Admin API 能查用量和花费，查不到预付余额；在 console.anthropic.com 的 Billing 页看。"},
    {"service": "Gemini API", "match": "gemini api", "unit": "", "reset_kind": "定期重置",
     "why": "Gemini API 没有查剩余配额的接口，限额在 AI Studio 看，花费在 Google Cloud 的结算页看。"},
]


def why_manual(service: str) -> str | None:
    s = (service or "").lower()
    return next((m["why"] for m in MANUAL if m["match"] in s), None)


# ---------- 有公开余额接口的 API ----------

def _dec(v: Any) -> Decimal:
    if v is None or isinstance(v, bool):
        raise ValueError("缺数")
    d = Decimal(str(v).replace(",", "").strip())
    if not d.is_finite():
        raise ValueError("不是数")
    return d


def parse_openrouter(j: dict[str, Any]) -> list[dict[str, Any]]:
    d = j["data"]
    total, used = _dec(d["total_credits"]), _dec(d["total_usage"])
    return [{"key": "credits", "name": "账户余额", "unit": "USD", "remaining": total - used, "total": total}]


def parse_deepseek(j: dict[str, Any]) -> list[dict[str, Any]]:
    out = []
    for b in j["balance_infos"]:
        cur = str(b["currency"]).upper()[:8]
        out.append({"key": cur, "name": "账户余额" + ("" if j.get("is_available", True) else "（DeepSeek 说余额不够调用）"),
                    "unit": cur, "remaining": _dec(b["total_balance"]), "total": None})
    if not out:
        raise ValueError("没有余额条目")
    return out


def parse_moonshot(j: dict[str, Any]) -> list[dict[str, Any]]:
    return [{"key": "CNY", "name": "账户余额", "unit": "CNY", "remaining": _dec(j["data"]["available_balance"]), "total": None}]


@dataclass(frozen=True)
class Provider:
    key: str                     # 来源名，也是 settings 里存 key 的名字 quota.key.<key>
    service: str
    url: str
    where: str                   # key 去哪拿
    parse: Callable[[dict[str, Any]], list[dict[str, Any]]]


PROVIDERS: dict[str, Provider] = {p.key: p for p in [
    Provider("openrouter", "OpenRouter", "https://openrouter.ai/api/v1/credits", "openrouter.ai → Settings → API Keys", parse_openrouter),
    Provider("deepseek", "DeepSeek", "https://api.deepseek.com/user/balance", "platform.deepseek.com → API keys", parse_deepseek),
    Provider("moonshot", "Moonshot（Kimi）", "https://api.moonshot.cn/v1/users/me/balance", "platform.moonshot.cn → API Key 管理", parse_moonshot),
]}
AUTO_SOURCES = ("hg", "colab", "grok")   # 不用 key 的来源，auto_key 以 "<来源>:" 开头；模型 API 的是 "api:<来源>:"
TELEMETRY_SOURCES = ("cockpit", "magpie", "t3_pool")   # 端侧只读遥测快照来源：记在 quota_runs.snapshot，不污染 quotas 表与观测台 HG 额度条
SOURCE_LABELS = {"hg": "HG（Mac mini 上的 Hachimi Gateway 管理台）", "cpa": "CPA（Mac mini 上的 cpa-manager-plus，已停用）",
                 "colab": "Colab（OCI 上的 colab 命令行）",
                 "grok": "Grok（MacBook 上的 grok 命令行）",
                 "cockpit": "Cockpit Tools（MacBook 本地只读额度历史）",
                 "magpie": "Magpie（MacBook 本地只读额度与用量）",
                 "t3_pool": "T3 调度池（WSL 冷却与路由状态，经 HG 中转）"} | {k: p.service for k, p in PROVIDERS.items()}
TELEMETRY_VIA = {
    "cockpit": "MacBook Cockpit Tools 只读推送",
    "magpie": "MacBook Magpie 只读推送",
    "t3_pool": "HG 中转 · WSL T3 调度池",
}
_SAFE_FP_RE = re.compile(r"^[0-9a-f]{8,64}$")
_INLINE_EMAIL_RE = re.compile(r"([A-Za-z0-9._%+-]+)@([A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+)")
# 停用的来源：旧采集器还会交来批次（MacBook 上装着的旧版每小时交一次 cpa），收到不写库也不报错，免得把现在的条目标成「没再看到」
RETIRED_SOURCES = {"cpa": "2026-11-15 起额度改从 HG 同步，cpa 的批次不再写库"}
KEY_PREFIX = "quota.key."
GONE_NOTE = "这次采集没再看到它"   # 来源采集成功了、却不再报这一条（来源换了、账号停用）：ingest 写进 auto_error，retire_stale 认它


async def key_status(conn: asyncpg.Connection, sealer: Sealer) -> dict[str, dict[str, Any]]:
    rows = {r["key"][len(KEY_PREFIX):]: r for r in await conn.fetch("SELECT key, value, updated_at FROM settings WHERE key LIKE 'quota.key.%'")}
    out = {}
    for k in PROVIDERS:
        r = rows.get(k)
        key = sealer.open(r["value"]) if r else ""
        out[k] = {"has_key": bool(key), "key_tail": key[-4:] if key else "", "updated_at": r["updated_at"].isoformat() if r else None}
    return out


async def save_key(conn: asyncpg.Connection, sealer: Sealer, provider: str, api_key: str | None, who: str) -> None:
    """api_key 为 None 表示删掉这把 key。"""
    if provider not in PROVIDERS:
        raise ValueError(f"没有 {provider} 这个来源，可用：{'、'.join(PROVIDERS)}")
    if api_key is None:
        await conn.execute("DELETE FROM settings WHERE key = $1", KEY_PREFIX + provider)
        return
    api_key = api_key.strip()
    if not api_key or len(api_key) > 400 or re.search(r"\s", api_key):
        raise ValueError("key 不对：空的、太长或带空格")
    await conn.execute("""INSERT INTO settings(key, value, updated_by) VALUES ($1, $2, $3)
                          ON CONFLICT (key) DO UPDATE SET value=EXCLUDED.value, updated_by=EXCLUDED.updated_by, updated_at=now()""",
                       KEY_PREFIX + provider, sealer.seal(api_key), who)


async def load_keys(conn: asyncpg.Connection, sealer: Sealer) -> dict[str, str]:
    rows = await conn.fetch("SELECT key, value FROM settings WHERE key LIKE 'quota.key.%'")
    return {r["key"][len(KEY_PREFIX):]: sealer.open(r["value"]) for r in rows if r["key"][len(KEY_PREFIX):] in PROVIDERS}


def _now() -> datetime:
    return datetime.now(timezone.utc)


RETRY_STATUS = (429, 500, 502, 503, 504)   # 临时性的错：重试一次再放弃
RETRY_PAUSE = 1.5


async def fetch_provider(p: Provider, api_key: str, transport: httpx.AsyncBaseTransport | None = None) -> dict[str, Any]:
    at = _now().isoformat()
    base = {"source": p.key, "via": "OCI 直连", "collected_at": at, "items": []}
    r: httpx.Response | None = None
    err = ""
    for attempt in (1, 2):   # 超时、断线和 429/5xx 是临时的，隔一会儿再试一次；认证和格式错不重试
        try:
            async with httpx.AsyncClient(timeout=httpx.Timeout(15.0, connect=8.0), transport=transport,
                                         headers={"Authorization": f"Bearer {api_key}", "User-Agent": "alife-quota"}) as http:
                r = await http.get(p.url)
        except httpx.HTTPError as exc:
            r, err = None, f"连不上 {p.service}：{type(exc).__name__}"
        else:
            err = ""
            if r.status_code not in RETRY_STATUS:
                break
            err = f"{p.service} 返回 HTTP {r.status_code}"
        if attempt == 1:
            await asyncio.sleep(RETRY_PAUSE)
    if r is None or err:
        return base | {"error": err}
    if r.status_code in (401, 403):
        return base | {"error": f"{p.service} 不认这把 key，或它没有查余额的权限（HTTP {r.status_code}）"}
    if r.status_code >= 400:
        return base | {"error": f"{p.service} 返回 HTTP {r.status_code}"}
    try:
        rows = p.parse(r.json())
    except (KeyError, TypeError, ValueError, IndexError, InvalidOperation) as exc:
        return base | {"error": f"{p.service} 返回的格式不认识（{type(exc).__name__}），没记数"}
    items = [{"auto_key": f"api:{p.key}:{x['key']}", "service": p.service, "name": x["name"], "unit": x["unit"],
              "remaining": str(x["remaining"]), "total": str(x["total"]) if x.get("total") is not None else None,
              "resets_on": None, "resets_at": None, "reset_kind": "不重置", "checked_at": at} for x in rows]
    return base | {"items": items}


async def collect_api(conn: asyncpg.Connection, sealer: Sealer, transport: httpx.AsyncBaseTransport | None = None) -> list[dict[str, Any]]:
    """填了 key 的每个来源查一次（并发：一家慢不拖别家）。没填 key 的不查，页面上显示「没填 key」。"""
    keys = await load_keys(conn, sealer)
    return list(await asyncio.gather(*(fetch_provider(PROVIDERS[k], v, transport) for k, v in keys.items() if v)))


# ---------- HG：管理台额度页显示什么，这里就记什么 ----------

HG_VIA = "Mac mini 每 5 分钟推送"
HG_SYNC_STALE = timedelta(seconds=jobs_registry.stale_after("hg_quota"))   # 多久没新的算同步停了：和 /health/deep 用同一个数，记在登记表里


def hg_batch(payload: dict[str, Any], tz: str = "Asia/Tokyo", received_at: datetime | None = None) -> dict[str, Any]:
    """HG 推来的一条事件（deploy/mac/hg-quota-push.py 的 payload）变成 ingest 的批次。
    条目是 HG 页面显示的那几条，顺序（order）照页面；带 error 的是「这次没采到」，变成失败批次。
    有一条格式不对就整批算失败：宁可照实说同步出了问题，也不悄悄少显示一条。"""
    at = _ts_or_none(payload.get("collected_at")) or received_at or _now()
    base = {"source": "hg", "via": HG_VIA, "collected_at": at.isoformat(), "items": []}
    if payload.get("error"):
        return base | {"error": str(payload["error"])[:300]}
    raw = payload.get("items")
    if not isinstance(raw, list):
        return base | {"error": "HG 推来的内容里没有额度条目（items）"}
    zone = ZoneInfo(tz)
    items = []
    snap_items = []
    for i, it in enumerate(raw):
        try:
            provider, account_id, window = (str(it.get(k) or "").strip() for k in ("provider", "account_id", "window"))
            remaining = _dec(it.get("remaining"))
            if not provider or not account_id or not window or remaining < 0 or remaining > 100:
                raise ValueError("缺字段或余量不在 0–100")
            seen = _ms(it.get("observed_at")) or at
            order = int(it["order"]) if it.get("order") is not None else i
        except (AttributeError, TypeError, ValueError, InvalidOperation):
            return base | {"error": f"HG 推来的第 {i + 1} 条格式不对，这次没记"}
        scope = str(it.get("scope") or "").strip()
        reset = _ms(it.get("reset_at"))
        auto_key = (f"hg:{provider}:{account_id}:{window}" + (f":{scope}" if scope else ""))[:200]
        raw_fp = str(it.get("account_fp") or "").strip().lower()
        account_fp = raw_fp if _SAFE_FP_RE.fullmatch(raw_fp) else ""
        account_disp = _mask_emails_text(str(it.get("account") or "").strip())[:120]
        items.append({
            "auto_key": auto_key,
            "service": str(it.get("provider_name") or provider)[:80],
            "name": " · ".join(x for x in (account_disp, str(it.get("window_name") or window).strip()) if x)[:200],
            "unit": "%", "remaining": _fmt_pct(remaining), "total": "100",
            "resets_on": reset.astimezone(zone).date().isoformat() if reset else None,
            "resets_at": reset.isoformat() if reset else None,
            "reset_kind": "定期重置" if reset else "不重置",
            "checked_at": seen.isoformat(), "order": order,
        })
        snap_items.append({
            "auto_key": auto_key,
            "provider": provider[:60],
            "provider_name": str(it.get("provider_name") or provider)[:80],
            "account_id": account_id[:80],
            "account": account_disp,
            "account_fp": account_fp,
            "window": window[:60],
            "window_name": str(it.get("window_name") or window)[:80],
            "scope": scope[:80],
            "remaining": float(round(remaining, 4)),
            "total": 100.0,
            "unit": "%",
            "resets_at": reset.isoformat() if reset else None,
            "observed_at": seen.isoformat(),
            "order": order,
        })
    snapshot = {
        "schema": str(payload.get("schema") or "hg.push.v1")[:60],
        "collected_at": at.isoformat(),
        "hidden": int(payload.get("hidden") or 0),
        "items": snap_items,
    }
    return base | {"items": items, "snapshot": snapshot}


def hg_sync(run: dict[str, Any] | None, now_: datetime) -> dict[str, Any]:
    """和 HG 的同步现在怎么样（run 是 digest 里 runs["hg"]）：正常、停了（超过 20 分钟没新的）、最近一次没采到、还没同步过。
    页面拿 label 直接显示；ok 为假时手里的数不作数。"""
    if not run:
        return {"ok": False, "label": "还没和 HG 同步过", "collected_at": None, "error": ""}
    at = _ts(run["collected_at"])
    ago = _ago(now_ - at)
    out = {"collected_at": at.isoformat(), "error": run.get("error") or ""}
    if not run["ok"]:
        return out | {"ok": False, "label": f"和 HG 的同步停了 · {ago}那次没采到"}
    if now_ - at > HG_SYNC_STALE:
        return out | {"ok": False, "label": f"和 HG 的同步停了 · 上次是 {ago}"}
    return out | {"ok": True, "label": f"和 HG 同步 · {ago}"}


def _mask_email(s: str) -> str:
    local, _, domain = s.partition("@")
    return f"{local[:2]}…@{domain}"


def _mask_emails_text(s: str) -> str:
    """文本里的任何完整邮箱统一打码，确保原始邮箱不落入后端快照。"""
    return _INLINE_EMAIL_RE.sub(lambda m: f"{m.group(1)[:2]}…@{m.group(2)}", str(s or ""))


def _ms(v: Any) -> datetime | None:
    try:
        return datetime.fromtimestamp(int(v) / 1000, timezone.utc) if v else None
    except (TypeError, ValueError, OverflowError, OSError):
        return None


def _fmt_pct(d: Decimal) -> str:
    q = round(d, 2)
    return str(int(q)) if q == q.to_integral_value() else str(q.normalize())


async def _exec(argv: list[str], env: dict[str, str] | None = None, timeout: float = 40) -> str:
    proc = await asyncio.create_subprocess_exec(*argv, stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.PIPE,
                                                stderr=asyncio.subprocess.PIPE, env=env)
    try:
        out, err = await asyncio.wait_for(proc.communicate(), timeout)
    except asyncio.TimeoutError as exc:
        proc.kill()
        await proc.wait()
        raise CollectError(f"{timeout:.0f} 秒没回") from exc
    if proc.returncode != 0:
        lines = [ln.strip() for ln in (err or out).decode("utf-8", "replace").splitlines() if ln.strip()]
        raise CollectError((lines[-1] if lines else f"退出码 {proc.returncode}")[:200])
    return out.decode("utf-8", "replace")


# ---------- Colab：官方 colab 命令行登录的各个 Google 账号 ----------

COLAB_BIN = "~/.local/bin/colab"
COLAB_ACCOUNTS = "~/.config/colab-cli/accounts"   # 每个账号一个目录（OCI 上 h3ctl 建的），COLAB_ACCOUNT=<目录名> 选账号


def parse_colab_usage(text: str) -> Decimal:
    """`colab usage` 的输出：Current balance: 964.36 compute units / Usage rate / Active assignments。只认余额那一行。"""
    m = re.search(r"Current balance:\s*([0-9][0-9,]*(?:\.[0-9]+)?)\s*compute units", text)
    if not m:
        raise ValueError("没找到 Current balance 那一行")
    return _dec(m.group(1))


def _colab_label(acct: Path) -> str:
    try:
        email = str(json.loads((acct / "dfs_credentials.json").read_text()).get("email") or "")
    except (OSError, ValueError, AttributeError):
        email = ""
    return " · ".join(x for x in (acct.name, _mask_email(email) if "@" in email else "") if x)


async def collect_colab(colab_bin: str | None = None, accounts_dir: str | None = None) -> dict[str, Any]:
    """每个登录了的账号查一次余额。一个账号没查到只标那一个（数不动），全都没查到才算这次失败。"""
    base = {"source": "colab", "via": "本机 colab 命令行", "collected_at": _now().isoformat(), "items": [], "failed": []}
    exe = os.path.expanduser(colab_bin or COLAB_BIN)
    root = Path(os.path.expanduser(accounts_dir or COLAB_ACCOUNTS))
    if not os.access(exe, os.X_OK):
        return base | {"error": f"这台机器上没有 colab 命令行（{colab_bin or COLAB_BIN}）"}
    accts = sorted(d for d in root.iterdir() if d.is_dir() and (d / "token.json").exists()) if root.is_dir() else []
    if not accts:
        return base | {"error": f"colab 命令行还没有登录任何账号（{accounts_dir or COLAB_ACCOUNTS} 下没有带 token.json 的目录）"}

    async def one(acct: Path) -> dict[str, Any]:
        key = f"colab:{acct.name}"[:200]
        try:
            balance = parse_colab_usage(await _exec([exe, "usage"], env=os.environ | {"COLAB_ACCOUNT": acct.name}))
        except (CollectError, OSError, ValueError, InvalidOperation) as exc:
            return {"auto_key": key, "error": str(exc) or type(exc).__name__}
        return {"auto_key": key, "service": "Colab", "name": _colab_label(acct)[:200], "unit": "CU", "remaining": str(balance), "total": None,
                "resets_on": None, "resets_at": None, "reset_kind": "到期作废", "checked_at": _now().isoformat()}

    got = await asyncio.gather(*(one(a) for a in accts))
    items, failed = [g for g in got if "error" not in g], [g for g in got if "error" in g]
    if not items:
        return base | {"error": "；".join(f"{f['auto_key'][6:]}：{f['error']}" for f in failed)}
    return base | {"items": items, "failed": failed}


# ---------- Grok：本机 grok 命令行（Grok Build）登录的 SuperGrok 账号 ----------

GROK_BINS = ("~/.grok/bin/grok", "~/.local/bin/grok")
GROK_METHOD = "_x.ai/billing"                       # 界面里 /usage 弹窗用的同一个扩展方法
GROK_PERIODS = {"USAGE_PERIOD_TYPE_WEEKLY": "每周", "USAGE_PERIOD_TYPE_MONTHLY": "每月", "USAGE_PERIOD_TYPE_DAILY": "每日"}
_GROK_BILLING_MARKERS = ("isUnifiedBillingUser", "onDemandCap", "onDemandUsed", "prepaidBalance", "billingPeriodStart", "billingPeriodEnd")
_SAFE_KEY_RE = re.compile(r"^[A-Za-z0-9_.-]{1,32}$")


def _parse_grok_ts(v: Any) -> datetime | None:
    if v is None or v == "":
        return None
    if not isinstance(v, str):
        raise ValueError("周期时间不是字符串")
    s = v.strip()
    if not s:
        return None
    try:
        dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
    except ValueError as exc:
        raise ValueError("周期时间格式不对") from exc
    return dt if dt.tzinfo is not None else dt.replace(tzinfo=timezone.utc)


def _grok_billing_shape(res: Any) -> str:
    """脱敏结构摘要：只记字段是否存在、类型与已知周期枚举，不记原始值或账号文本。"""
    if not isinstance(res, dict):
        return f"res_type={type(res).__name__}"
    cfg = res.get("config")
    if not isinstance(cfg, dict):
        return f"config_type={type(cfg).__name__}"
    usage_type = type(cfg["creditUsagePercent"]).__name__ if "creditUsagePercent" in cfg else "missing"
    period = cfg.get("currentPeriod")
    if isinstance(period, dict):
        pt_raw = str(period.get("type") or "").strip()
        pt = pt_raw if pt_raw in GROK_PERIODS else ("unknown" if pt_raw else "empty")
        period_info = f"period={pt}(start={'yes' if period.get('start') else 'no'},end={'yes' if period.get('end') else 'no'})"
    else:
        period_info = f"period_type={type(period).__name__}"
    tier_flag = "yes" if str(res.get("subscription_tier") or "").strip() else "no"
    cfg_keys = sorted(k for k in cfg if isinstance(k, str) and _SAFE_KEY_RE.fullmatch(k))[:12]
    return f"usage={usage_type}, {period_info}, tier={tier_flag}, cfg_keys={','.join(cfg_keys) or 'none'}"


def parse_grok_billing(res: dict[str, Any], tz: str = "Asia/Tokyo") -> list[dict[str, Any]]:
    """{"config": {"creditUsagePercent": 2.0, "currentPeriod": {"type": ..., "end": ...}, ...}, "subscription_tier": "SuperGrok Heavy"}
    上游 xai-grok-shell BillingConfig 经 proto3/serde 序列化：周期刚重置、用量为 0% 时可能省略标量键 creditUsagePercent。
    仅在周期完整有效（已知周期枚举、start/end 齐全且 end > start）且具备账单契约标记时把缺键按 0% 处理；其余缺键或显式 null/非法类型仍报错。"""
    if not isinstance(res, dict):
        raise ValueError("返回结果不是对象")
    cfg = res.get("config")
    if not isinstance(cfg, dict):
        raise ValueError("缺少有效 config")
    raw_period = cfg.get("currentPeriod")
    if raw_period is not None and not isinstance(raw_period, dict):
        raise ValueError("currentPeriod 不是对象")
    period = raw_period or {}
    period_type = str(period.get("type") or "").strip()
    start = _parse_grok_ts(period.get("start"))
    period_end = _parse_grok_ts(period.get("end"))
    end = period_end or _parse_grok_ts(cfg.get("billingPeriodEnd"))
    tier = str(res.get("subscription_tier") or "").strip()
    if "creditUsagePercent" in cfg:
        used = _dec(cfg["creditUsagePercent"])
    else:
        has_contract = bool(tier) or any(k in cfg for k in _GROK_BILLING_MARKERS)
        if period_type in GROK_PERIODS and start is not None and period_end is not None and period_end > start and has_contract:
            used = Decimal(0)
        else:
            raise ValueError("缺少 creditUsagePercent")
    if used < 0 or used > 1000:
        raise ValueError("用量百分比不合理")
    window = GROK_PERIODS.get(period_type, "本期")
    return [{"auto_key": "grok:credits", "service": "Grok", "name": " · ".join(x for x in (tier, f"{window}额度") if x)[:200],
             "unit": "%", "remaining": str(max(Decimal(100) - used, Decimal(0))), "total": "100",
             "resets_on": end.astimezone(ZoneInfo(tz)).date().isoformat() if end else None,
             "resets_at": end.isoformat() if end else None, "reset_kind": "定期重置" if end else "不重置"}]


async def _acp_call(argv: list[str], method: str, timeout: float) -> dict[str, Any]:
    """起一个 `grok agent stdio`，握手后调一个扩展方法，拿到结果就关掉。不开会话，不发提示词。"""
    with tempfile.TemporaryDirectory() as cwd:
        proc = await asyncio.create_subprocess_exec(*argv, cwd=cwd, stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
                                                    stderr=asyncio.subprocess.DEVNULL, limit=8 * 1024 * 1024)
        assert proc.stdin is not None and proc.stdout is not None

        async def ask(i: int, m: str, params: dict[str, Any]) -> dict[str, Any]:
            try:
                proc.stdin.write((json.dumps({"jsonrpc": "2.0", "id": i, "method": m, "params": params}) + "\n").encode())
                await proc.stdin.drain()
            except (BrokenPipeError, ConnectionResetError) as exc:
                raise CollectError("grok 没回话就退出了") from exc
            while True:
                line = await proc.stdout.readline()
                if not line:
                    raise CollectError("grok 没回话就退出了")
                try:
                    msg = json.loads(line)
                except ValueError:
                    continue
                if isinstance(msg, dict) and msg.get("id") == i:
                    return msg

        try:
            async def talk() -> dict[str, Any]:
                init = await ask(1, "initialize", {"protocolVersion": 1, "clientCapabilities": {}})
                if "error" in init:
                    raise CollectError(f"grok 起不来：{str(init['error'].get('message'))[:150]}")
                return await ask(2, method, {})
            r = await asyncio.wait_for(talk(), timeout)
        except asyncio.TimeoutError as exc:
            raise CollectError(f"grok {timeout:.0f} 秒没回") from exc
        finally:
            if proc.returncode is None:
                proc.stdin.close()
                try:
                    await asyncio.wait_for(proc.wait(), 5)
                except asyncio.TimeoutError:
                    proc.kill()
                    await proc.wait()
    if "error" in r:
        e = r["error"] if isinstance(r["error"], dict) else {"message": r["error"]}
        if e.get("code") == -32601:
            raise CollectError(f"这版 grok 没有 {method}（可能升级后改了名），没记数")
        raise CollectError(f"grok 说：{str(e.get('message'))[:150]}（没登录的话在 MacBook 上跑一次 grok login）")
    if not isinstance(r.get("result"), dict):
        raise ValueError("结果不是对象")
    return r["result"]


async def collect_grok(grok_bin: str | None = None, tz: str = "Asia/Tokyo", timeout: float = 45) -> dict[str, Any]:
    base = {"source": "grok", "via": "本机 grok 命令行", "collected_at": _now().isoformat(), "items": []}
    exe = grok_bin or shutil.which("grok") or next((p for p in map(os.path.expanduser, GROK_BINS) if os.access(p, os.X_OK)), None)
    if not exe:
        return base | {"error": "这台机器上没有 grok 命令行"}
    res: Any = None
    try:
        res = await _acp_call([exe, "agent", "--no-leader", "stdio"], GROK_METHOD, timeout)
        return base | {"items": [it | {"checked_at": _now().isoformat()} for it in parse_grok_billing(res, tz)]}
    except (CollectError, OSError) as exc:
        return base | {"error": str(exc) or type(exc).__name__}
    except (KeyError, TypeError, ValueError, InvalidOperation, AttributeError) as exc:
        reason = f"{type(exc).__name__}：{exc}" if isinstance(exc, ValueError) and str(exc) else type(exc).__name__
        shape = _grok_billing_shape(res) if res is not None else ""
        detail = f"{reason}；{shape}" if shape else reason
        return base | {"error": f"grok 返回的格式不认识（{detail}），没记数"}


# ---------- 写库 ----------

def _d(v: Any) -> Decimal | None:
    return None if v is None else Decimal(str(v))


def _ts(v: Any) -> datetime | None:
    return datetime.fromisoformat(v) if isinstance(v, str) and v else v


def _ts_or_none(v: Any) -> datetime | None:
    """外面送来的时间：读得出就用（没带时区按 UTC），读不出返回 None，不抛错。"""
    try:
        d = datetime.fromisoformat(v.strip().replace("Z", "+00:00")) if isinstance(v, str) and v.strip() else None
    except ValueError:
        return None
    return d if d is None or d.tzinfo else d.replace(tzinfo=timezone.utc)


async def ingest(conn: asyncpg.Connection, batch: dict[str, Any]) -> dict[str, Any]:
    """一个来源的一次采集：按 auto_key 更新或加上；这次没看到的标一句，不删（用户可能在上面写了备注）。失败只记一笔，不动数。
    用户在网页上改过的「剩到多少提醒」「备注」「不再跟踪」不覆盖。
    failed 里是这次没查到的个别条目（比如 Colab 某个账号登录过期）：只标原因，数不动，也不算「没再看到」。
    条目带 order 的（HG）记进 sort_order：它在来源页面里排第几。停用的来源（cpa）什么都不写，返回 {"skipped": 原因}。"""
    src = str(batch["source"])
    if src in RETIRED_SOURCES:
        return {"skipped": RETIRED_SOURCES[src]}
    if src not in AUTO_SOURCES and src not in PROVIDERS:
        raise ValueError(f"不认识的来源：{src}")
    prefix = f"{src}:" if src in AUTO_SOURCES else f"api:{src}:"
    at = _ts(batch["collected_at"])
    if batch.get("error"):
        await conn.execute("""INSERT INTO quota_runs(source, collected_at, ok, error, items, via) VALUES ($1, $2, false, $3, 0, $4)
                              ON CONFLICT (source) DO UPDATE SET collected_at=EXCLUDED.collected_at, ok=false, error=EXCLUDED.error, via=EXCLUDED.via""",
                           src, at, str(batch["error"])[:500], str(batch.get("via") or ""))
        return {}
    keys = []
    async with conn.transaction():
        await conn.execute("SET LOCAL hakoniwa.collecting = 'on'")   # 让 checked_at 用采集给的时间，不被触发器改成现在
        for it in batch["items"]:
            key = str(it["auto_key"])[:200]
            if not key.startswith(prefix):
                raise ValueError(f"{src} 的条目 auto_key 不对：{key}")
            keys.append(key)
            resets_on = it.get("resets_on")
            await conn.execute(
                """INSERT INTO quotas(service, name, unit, remaining, total, resets_on, resets_at, reset_kind, checked_at, auto_key, auto_error, created_by, source, sort_order)
                   VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, '', 'collector', $11, $12)
                   ON CONFLICT (auto_key) DO UPDATE SET service=EXCLUDED.service, name=EXCLUDED.name, unit=EXCLUDED.unit, remaining=EXCLUDED.remaining,
                     total=EXCLUDED.total, resets_on=EXCLUDED.resets_on, resets_at=EXCLUDED.resets_at, reset_kind=EXCLUDED.reset_kind,
                     checked_at=EXCLUDED.checked_at, auto_error='', sort_order=EXCLUDED.sort_order, updated_at=now()""",
                str(it["service"])[:80], str(it.get("name") or "")[:200], str(it.get("unit") or "")[:20], _d(it.get("remaining")), _d(it.get("total")),
                date.fromisoformat(resets_on) if isinstance(resets_on, str) and resets_on else None, _ts(it.get("resets_at")),
                it.get("reset_kind") or "定期重置", _ts(it.get("checked_at")) or at, key, f"auto:{src}",
                int(it["order"]) if it.get("order") is not None else None)
        n_items, notes = len(keys), []
        for f in batch.get("failed") or []:
            key = str(f["auto_key"])[:200]
            if not key.startswith(prefix):
                raise ValueError(f"{src} 的条目 auto_key 不对：{key}")
            keys.append(key)
            notes.append(f"{key[len(prefix):]}：{f.get('error') or '没查到'}")
            await conn.execute("UPDATE quotas SET auto_error = $2, updated_at = now() WHERE auto_key = $1",
                               key, f"这次没查到（{f.get('error') or '原因不明'}）"[:300])
        gone = await conn.execute("UPDATE quotas SET auto_error = $3, updated_at = now() WHERE source = $1 AND auto_key <> ALL($2::text[]) AND auto_error = ''",
                                  f"auto:{src}", keys, GONE_NOTE)
        snap_json = json.dumps(batch["snapshot"], ensure_ascii=False) if isinstance(batch.get("snapshot"), dict) else None
        if snap_json is not None:
            await conn.execute("""INSERT INTO quota_runs(source, collected_at, ok, error, items, via, snapshot) VALUES ($1, $2, true, $3, $4, $5, $6::jsonb)
                                  ON CONFLICT (source) DO UPDATE SET collected_at=EXCLUDED.collected_at, ok=true, error=EXCLUDED.error,
                                    items=EXCLUDED.items, via=EXCLUDED.via, snapshot=EXCLUDED.snapshot""",
                               src, at, "；".join(notes)[:500], n_items, str(batch.get("via") or ""), snap_json)
        else:
            await conn.execute("""INSERT INTO quota_runs(source, collected_at, ok, error, items, via) VALUES ($1, $2, true, $3, $4, $5)
                                  ON CONFLICT (source) DO UPDATE SET collected_at=EXCLUDED.collected_at, ok=true, error=EXCLUDED.error, items=EXCLUDED.items, via=EXCLUDED.via""",
                               src, at, "；".join(notes)[:500], n_items, str(batch.get("via") or ""))
    return {"items": n_items, "gone": int(gone.split()[-1])} | ({"failed": len(notes)} if notes else {})


def _sanitize_telemetry_number(v: Any) -> float | None:
    if v is None or isinstance(v, bool):
        return None
    try:
        d = _dec(v)
    except (ValueError, InvalidOperation):
        return None
    return float(round(d, 4))


def sanitize_telemetry_payload(source: str, payload: dict[str, Any], received_at: datetime | None = None) -> dict[str, Any]:
    """清洗并校验来自 Cockpit Tools / Magpie 的只读额度遥测快照（不落原始邮箱、不存凭据）。"""
    if source not in TELEMETRY_SOURCES:
        raise ValueError(f"不支持的遥测来源：{source}")
    if not isinstance(payload, dict):
        raise ValueError("遥测载荷必须是 JSON 对象")
    at = _ts_or_none(payload.get("collected_at")) or received_at or _now()
    via = _mask_emails_text(str(payload.get("via") or TELEMETRY_VIA[source]).strip())[:200]
    err = _mask_emails_text(str(payload.get("error") or "").strip())[:500]
    if err:
        return {"source": source, "collected_at": at, "via": via, "ok": False, "error": err, "items": 0, "snapshot": None}

    if source == "t3_pool":
        raw_pool = payload.get("pool")
        if not isinstance(raw_pool, dict):
            return {"source": source, "collected_at": at, "via": via, "ok": False,
                    "error": "t3_pool 推送缺少 pool 对象", "items": 0, "snapshot": None}
        provs_out = []
        for p in (raw_pool.get("providers") or [])[:40]:
            if not isinstance(p, dict):
                continue
            pname = str(p.get("provider") or "").strip()[:80]
            if not pname:
                continue
            provs_out.append({
                "rank": p.get("rank"),
                "provider": pname,
                "label": _mask_emails_text(str(p.get("label") or pname).strip())[:80],
                "model": str(p.get("model") or "").strip()[:80],
                "state": str(p.get("state") or p.get("scheduler_state") or "unknown").strip()[:32],
                "cooldown_kind": str(p.get("cooldown_kind") or "").strip()[:32],
                "cooldown_remaining": str(p.get("cooldown_remaining") or "").strip()[:48],
                "cooldown_until": str(p.get("cooldown_until") or "").strip()[:48],
            })
        clean_pool = {
            "profile": str(raw_pool.get("profile") or "").strip()[:40],
            "allowed_providers": [str(x)[:80] for x in (raw_pool.get("allowed_providers") or [])[:20]],
            "disabled": [str(x)[:80] for x in (raw_pool.get("disabled") or [])[:20]],
            "disabled_until": {
                str(k)[:80]: str(v)[:48]
                for k, v in (raw_pool.get("disabled_until") or {}).items()
            } if isinstance(raw_pool.get("disabled_until"), dict) else {},
            "providers": provs_out,
        }
        snap = {"schema": "t3.pool.v1", "collected_at": at.isoformat(), "pool": clean_pool}
        return {"source": source, "collected_at": at, "via": via, "ok": True, "error": "",
                "items": len(provs_out) + len(clean_pool["disabled"]), "snapshot": snap}

    raw_items = payload.get("upstream_quotas")
    if not isinstance(raw_items, list):
        return {"source": source, "collected_at": at, "via": via, "ok": False,
                "error": f"{source} 推送缺少 upstream_quotas 列表", "items": 0, "snapshot": None}

    clean_items: list[dict[str, Any]] = []
    for raw in raw_items[:400]:
        if not isinstance(raw, dict):
            continue
        provider = str(raw.get("provider") or "").strip().lower()[:60]
        if not provider:
            continue
        raw_fp = str(raw.get("account_fp") or "").strip().lower()
        account_fp = raw_fp if _SAFE_FP_RE.fullmatch(raw_fp) else ""
        obs_dt = _ts_or_none(raw.get("observed_at"))
        rst_dt = _ts_or_none(raw.get("resets_at"))
        clean_extras: dict[str, Any] = {}
        if isinstance(raw.get("extras"), dict):
            for ek, ev in list(raw["extras"].items())[:20]:
                k = str(ek or "").strip()[:48]
                if not k or any(s in k.lower() for s in ("token", "secret", "key", "password", "cookie", "auth")):
                    continue
                if isinstance(ev, (int, float, bool)) or ev is None:
                    clean_extras[k] = ev
                elif isinstance(ev, str):
                    clean_extras[k] = _mask_emails_text(ev)[:160]
                elif isinstance(ev, dict):
                    clean_extras[k] = {
                        str(sk)[:32]: (_mask_emails_text(sv)[:120] if isinstance(sv, str) else sv)
                        for sk, sv in list(ev.items())[:10]
                        if not any(s in str(sk).lower() for s in ("token", "secret", "key", "password", "cookie", "auth"))
                        and isinstance(sv, (str, int, float, bool, type(None)))
                    }
        clean_items.append({
            "provider": provider,
            "provider_label": _mask_emails_text(str(raw.get("provider_label") or provider).strip())[:80],
            "account_id": _mask_emails_text(str(raw.get("account_id") or "").strip())[:80],
            "account": _mask_emails_text(str(raw.get("account") or "").strip())[:120],
            "account_fp": account_fp,
            "workspace": _mask_emails_text(str(raw.get("workspace") or "").strip())[:60],
            "plan": _mask_emails_text(str(raw.get("plan") or "").strip())[:60],
            "window": str(raw.get("window") or "").strip()[:60],
            "window_label": _mask_emails_text(str(raw.get("window_label") or raw.get("window") or "").strip())[:80],
            "kind": str(raw.get("kind") or "window").strip()[:32],
            "remaining": _sanitize_telemetry_number(raw.get("remaining")),
            "total": _sanitize_telemetry_number(raw.get("total")),
            "unit": str(raw.get("unit") or "").strip()[:24],
            "display": _mask_emails_text(str(raw.get("display") or "").strip())[:120],
            "resets_at": rst_dt.isoformat() if rst_dt else None,
            "observed_at": obs_dt.isoformat() if obs_dt else None,
            "status": str(raw.get("status") or "").strip()[:32],
            "error": _mask_emails_text(str(raw.get("error") or "").strip())[:240],
            **({"extras": clean_extras} if clean_extras else {}),
        })

    clean_metering: dict[str, Any] | None = None
    raw_m = payload.get("local_metering")
    if isinstance(raw_m, dict):
        def _clean_bucket(b: Any) -> dict[str, Any]:
            if not isinstance(b, dict):
                return {}
            out_b: dict[str, Any] = {}
            for pk, pv in list(b.items())[:40]:
                if not isinstance(pv, dict):
                    continue
                out_b[str(pk)[:60]] = {
                    "calls": int(pv.get("calls") or 0),
                    "input_tokens": int(pv.get("input_tokens") or 0),
                    "output_tokens": int(pv.get("output_tokens") or 0),
                    "cache_read_tokens": int(pv.get("cache_read_tokens") or 0),
                    "cache_write_tokens": int(pv.get("cache_write_tokens") or 0),
                    "cost_usd": _sanitize_telemetry_number(pv.get("cost_usd")) or 0.0,
                }
            return out_b

        m_obs = _ts_or_none(raw_m.get("sampled_at")) or at
        clean_metering = {
            "date": str(raw_m.get("date") or "")[:16],
            "sampled_at": m_obs.isoformat(),
            "via": _mask_emails_text(str(raw_m.get("via") or via))[:160],
            "direct": _clean_bucket(raw_m.get("direct")),
            "via_hg_cpa": _clean_bucket(raw_m.get("via_hg_cpa")),
            "truncated": bool(raw_m.get("truncated")),
            "error": _mask_emails_text(str(raw_m.get("error") or "").strip())[:240],
        }

    notes = [_mask_emails_text(str(n).strip())[:200] for n in (payload.get("notes") or [])[:10] if str(n or "").strip()]
    snapshot = {
        "schema": str(payload.get("schema") or f"{source}.quota.v1")[:60],
        "source": source,
        "collected_at": at.isoformat(),
        "via": via,
        "upstream_quotas": clean_items,
        **({"local_metering": clean_metering} if clean_metering is not None else {}),
        **({"notes": notes} if notes else {}),
    }
    return {"source": source, "collected_at": at, "via": via, "ok": True, "error": "", "items": len(clean_items), "snapshot": snapshot}


async def store_telemetry_snapshot(
    conn: asyncpg.Connection,
    source: str,
    payload: dict[str, Any],
    received_at: datetime | None = None,
) -> dict[str, Any]:
    """落库 Cockpit Tools / Magpie 只读额度快照到 quota_runs.snapshot。失败时保留旧快照但标 ok=false 与错误原因。"""
    clean = sanitize_telemetry_payload(source, payload, received_at)
    if not clean["ok"]:
        await conn.execute(
            """INSERT INTO quota_runs(source, collected_at, ok, error, items, via)
               VALUES ($1, $2, false, $3, 0, $4)
               ON CONFLICT (source) DO UPDATE
               SET collected_at=EXCLUDED.collected_at, ok=false, error=EXCLUDED.error, via=EXCLUDED.via""",
            clean["source"], clean["collected_at"], clean["error"], clean["via"],
        )
        return {"source": clean["source"], "ok": False, "error": clean["error"]}
    snap_json = json.dumps(clean["snapshot"], ensure_ascii=False)
    await conn.execute(
        """INSERT INTO quota_runs(source, collected_at, ok, error, items, via, snapshot)
           VALUES ($1, $2, true, '', $3, $4, $5::jsonb)
           ON CONFLICT (source) DO UPDATE
           SET collected_at=EXCLUDED.collected_at, ok=true, error='',
               items=EXCLUDED.items, via=EXCLUDED.via, snapshot=EXCLUDED.snapshot""",
        clean["source"], clean["collected_at"], clean["items"], clean["via"], snap_json,
    )
    return {"source": clean["source"], "ok": True, "items": clean["items"], "has_metering": "local_metering" in clean["snapshot"]}


RETIRE_ACTOR = "quota-retire"
RETIRED_NOTE = "来源不再报这一条，且已一天没有新数，自动标为不再跟踪"


def _snapshot(r: asyncpg.Record) -> dict[str, Any]:
    return {k: (str(v) if isinstance(v, Decimal) else v.isoformat() if hasattr(v, "isoformat") else v) for k, v in dict(r).items()}


async def retire_stale(conn: asyncpg.Connection, days: int | None = None, dry_run: bool = False) -> list[dict[str, Any]]:
    """把已经退役的自动额度标成「不再跟踪」（archived）：来源采集成功了，却不再报这一条（auto_error 是 GONE_NOTE），而且数已经一天没更新。
    典型：某个 Colab 账号不用了，colab 采集成功却不再报它。
    （刚看到过数的先留着：采集端和写库端版本错开的那一小时里会短暂「没再看到」，下一轮就回来了。）
    只动自动采的；手工录的归用户管；仍在报数的来源（colab、grok、已配 key 的 API）一概不碰——哪怕数旧了，也只在页面上标「过期」。
    HG 的条目也不碰：HG 页面上的条目本来就时有时无（读数超过一小时它就先不显示，账号再用起来又显示），归档了它再显示时这边就看不到了。
    days 给了才再加一条：自动采的、已经 days 天没新数的也归档（默认不开）。
    单事务，改前整行存进 row_history（actor=quota-retire），--rollback 能原样放回；幂等。返回被标的条目。"""
    where = """auto_key IS NOT NULL AND NOT archived AND source <> 'auto:hg' AND ((auto_error = $1 AND checked_at < now() - interval '1 day')
                 OR ($2::int IS NOT NULL AND checked_at < now() - make_interval(days => $2::int)))"""
    async with conn.transaction():
        rows = await conn.fetch(f"SELECT * FROM quotas WHERE {where} ORDER BY id FOR UPDATE", GONE_NOTE, days)
        if dry_run or not rows:
            return [{"id": r["id"], "auto_key": r["auto_key"], "name": r["name"], "checked_at": r["checked_at"]} for r in rows]
        today = _now().date().isoformat()
        for r in rows:
            await conn.execute("INSERT INTO row_history(tbl, row_id, op, actor, before) VALUES ('quotas', $1, 'update', $2, $3)", r["id"], RETIRE_ACTOR, _snapshot(r))
            note = f"{today} {RETIRED_NOTE}"
            await conn.execute("UPDATE quotas SET archived = true, note = CASE WHEN note = '' THEN $2 ELSE note || '；' || $2 END, updated_at = now() WHERE id = $1", r["id"], note)
    return [{"id": r["id"], "auto_key": r["auto_key"], "name": r["name"], "checked_at": r["checked_at"]} for r in rows]


async def unretire(conn: asyncpg.Connection) -> list[int]:
    """retire_stale 的反向：按 row_history 里改前的样子把 archived 和 note 放回去（只动现在还是被它归档的）。"""
    ids = []
    async with conn.transaction():
        for h in await conn.fetch("SELECT DISTINCT ON (row_id) row_id, before FROM row_history WHERE tbl = 'quotas' AND actor = $1 ORDER BY row_id, id ASC", RETIRE_ACTOR):
            before = h["before"] if isinstance(h["before"], dict) else json.loads(h["before"])
            got = await conn.fetchval("UPDATE quotas SET archived = $2, note = $3, updated_at = now() WHERE id = $1 AND archived RETURNING id", h["row_id"], bool(before.get("archived")), before.get("note") or "")
            if got:
                ids.append(got)
    return ids


# ---------- 汇总和提醒 ----------

def _num(v: Decimal | None) -> float | int | None:
    if v is None:
        return None
    return int(v) if v == v.to_integral_value() else float(round(v, 2))


def _fmt(v: Decimal | None, unit: str) -> str:
    if v is None:
        return "?"
    n = _num(v)
    return f"{n:,}{unit}" if unit in ("%",) else f"{n:,} {unit}".strip()


def judge(r: dict[str, Any], today_: date, now_: datetime, *, run: dict[str, Any] | None = None) -> dict[str, Any]:
    """一条额度现在算什么状态、要不要提醒、提醒说什么。"""
    remaining, total, warn = r["remaining"], r["total"], r["warn_below"]
    unit, kind = r["unit"] or "", r["reset_kind"]
    ratio = (remaining / total) if remaining is not None and total else None
    days_left = (r["resets_on"] - today_).days if r["resets_on"] else None
    reset_at = r["resets_at"] or (datetime.combine(r["resets_on"] + timedelta(days=1), datetime.min.time(), TZ) if r["resets_on"] else None)
    auto = r["auto_key"] is not None
    age_days = (now_ - r["checked_at"]).days
    label = " · ".join(x for x in (r["service"], r["name"]) if x)
    out = {"ratio": float(round(ratio, 3)) if ratio is not None else None, "days_left": days_left, "age_days": age_days,
           "status": "ok", "alert": None, "stale": None}
    if r["archived"]:
        return out | {"status": "archived"}
    if r["auto_error"]:
        return out | {"status": "gone", "stale": f"{label}：{r['auto_error']}，最后看到是 {age_days} 天前"}
    if auto and run is not None and run.get("ok") is False:
        err_txt = str(run.get("error") or "上次采集失败")[:120]
        return out | {"status": "sync_error", "stale": f"{label}：最近一次采集失败（{err_txt}），数值可能已过期"}
    if kind == "定期重置" and reset_at and reset_at <= now_:
        return out | {"status": "past_reset", "stale": f"{label}：已过重置点（{r['resets_on']}），记的数是重置前的，等下次采集或手工更新"}
    if age_days > (STALE_AUTO_DAYS if auto else STALE_MANUAL_DAYS):
        out["stale"] = f"{label}：数是 {age_days} 天前确认的，该更新了"
    soon_reset = kind == "定期重置" and reset_at is not None and reset_at - now_ <= SOON_RESET
    left_txt = f"还剩 {_fmt(remaining, unit)}" + (f" / {_fmt(total, unit)}" if total is not None and unit != "%" else "")
    if kind == "到期作废" and days_left is not None and days_left < 0:
        return out | {"status": "expired", "alert": f"{label}：已于 {r['resets_on']} 到期（{left_txt}），用完了就标「不再跟踪」"}
    low = remaining is not None and ((warn is not None and remaining <= warn) or (warn is None and ratio is not None and ratio <= WARN_RATIO))
    if remaining is not None and remaining <= 0 and not soon_reset:
        when = f"，{r['resets_on']} 重置" if kind == "定期重置" and r["resets_on"] else ""
        return out | {"status": "exhausted", "alert": f"{label}：用完了（{left_txt}）{when}"}
    # 到期作废的：快到期时要紧的是「还有没用完的」，剩得少也按快作废说
    if kind == "到期作废" and days_left is not None and days_left <= EXPIRE_DAYS and (remaining is None or remaining > 0):
        return out | {"status": "expiring", "alert": f"{label}：{days_left} 天后（{r['resets_on']}）到期作废，{left_txt}"}
    if low and not soon_reset:
        when = f"，{r['resets_on']} 重置（{days_left} 天后）" if kind == "定期重置" and days_left is not None else ""
        return out | {"status": "low", "alert": f"{label}：快用完了，{left_txt}{when}"}
    if low and soon_reset:
        out["status"] = "low_soon_reset"
    return out


async def digest(conn: asyncpg.Connection, today_: date, now_: datetime | None = None) -> dict[str, Any]:
    now_ = now_ or _now()
    rows = await conn.fetch("SELECT * FROM quotas ORDER BY archived, service, name, id")
    runs = {r["source"]: {"collected_at": r["collected_at"].isoformat(), "ok": r["ok"], "error": r["error"], "items": r["items"], "via": r["via"]}
            for r in await conn.fetch("SELECT * FROM quota_runs")}
    items, alerts, stale = [], [], []
    for r in rows:
        src = r["source"][5:] if r["source"].startswith("auto:") else None
        j = judge(dict(r), today_, now_, run=runs.get(src) if src else None)
        it = {"id": r["id"], "service": r["service"], "name": r["name"], "unit": r["unit"], "remaining": _num(r["remaining"]), "total": _num(r["total"]),
              "resets_on": r["resets_on"].isoformat() if r["resets_on"] else None, "resets_at": r["resets_at"].isoformat() if r["resets_at"] else None,
              "reset_kind": r["reset_kind"], "warn_below": _num(r["warn_below"]), "note": r["note"], "archived": r["archived"],
              "auto": r["auto_key"] is not None, "auto_source": src, "how": f"自动 · {SOURCE_LABELS.get(src, src)}" if src else "手工",
              "why_manual": None if src else why_manual(r["service"]), "checked_at": r["checked_at"].isoformat(), "order": r["sort_order"],
              "created_at": r["created_at"].isoformat(), "updated_at": r["updated_at"].isoformat(), **j}
        items.append(it)
        if j["alert"]:
            alerts.append({"id": r["id"], "service": r["service"], "name": r["name"], "status": j["status"], "text": j["alert"],
                           "resets_on": it["resets_on"], "days_left": j["days_left"], "checked_at": it["checked_at"], "how": it["how"]})
        if j["stale"] and not r["archived"]:
            stale.append({"id": r["id"], "status": j["status"], "text": j["stale"]})
    order = {"exhausted": 0, "expired": 1, "low": 2, "expiring": 3}
    alerts.sort(key=lambda a: (order.get(a["status"], 9), a["days_left"] if a["days_left"] is not None else 999))
    return {"today": today_.isoformat(), "items": items, "alerts": alerts, "stale": stale, "runs": runs,
            "rules": {"warn_ratio": float(WARN_RATIO), "expire_days": EXPIRE_DAYS, "soon_reset_hours": int(SOON_RESET.total_seconds() // 3600),
                      "stale_manual_days": STALE_MANUAL_DAYS, "stale_auto_days": STALE_AUTO_DAYS}}


async def sources(conn: asyncpg.Connection, sealer: Sealer) -> list[dict[str, Any]]:
    """自动来源各自的情况：怎么采、多久一次、填没填 key、上次成没成。"""
    runs = {r["source"]: r for r in await conn.fetch("SELECT * FROM quota_runs")}
    keys = await key_status(conn, sealer)

    def run(src: str) -> dict[str, Any] | None:
        r = runs.get(src)
        return {"collected_at": r["collected_at"].isoformat(), "ok": r["ok"], "error": r["error"], "items": r["items"], "via": r["via"]} if r else None

    out = [{"source": "hg", "label": SOURCE_LABELS["hg"], "how": "Mac mini 每 5 分钟把 HG 管理台额度页显示的条目推过来：HG 显示什么这里就记什么，HG 不显示的（停用账号、过期读数）这里也没有",
            "needs_key": False, "has_key": None, "run": run("hg")},
           {"source": "colab", "label": SOURCE_LABELS["colab"], "refreshable": True,
            "how": "OCI 每 30 分钟用已登录的官方 colab 命令行（colab usage）查每个账号的 CU 余额；命令行不给 CU 的到期日",
            "needs_key": False, "has_key": None, "run": run("colab")},
           {"source": "grok", "label": SOURCE_LABELS["grok"],
            "how": "MacBook 每小时用已登录的 grok 命令行问 SuperGrok 本期额度用了多少、哪天重置（和 grok 里 /usage 看到的一样），不开会话、不花额度",
            "needs_key": False, "has_key": None, "run": run("grok")}]
    for k, p in PROVIDERS.items():
        out.append({"source": k, "label": p.service, "how": f"OCI 每 30 分钟用你填的 key 查 {p.url}", "where": p.where,
                    "needs_key": True, "has_key": keys[k]["has_key"], "key_tail": keys[k]["key_tail"], "run": run(k)})
    return out
