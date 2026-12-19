"""统一额度只读对账视图（HG + Cockpit Tools + Magpie + T3 调度池 + 箱庭现有额度表）。

设计原则（后端规范 1 / 4 / 10）：
1. 严格区分三类独立语义，绝不混算或跨源重复累计：
   - upstream_quotas：上游剩余额度 / 余额（来自 HG、Cockpit Tools、Magpie、Colab、Grok CLI、API 余额、手工条目）；
   - dispatch_pool：WSL T3 调度池与冷却态（ready / cooling / disabled；ready 不等于上游有余额）；
   - local_metering：MacBook Magpie 今日端侧本地计量，明确拆出 direct 与 via_hg_cpa，严禁与 HG 汇总相加或推算余额。
2. 按 (provider, account_key, window) 对齐多源观测：
   - 优先使用 12 位不可逆邮箱哈希指纹（account_fp）精确对齐，避免同前缀打码邮箱（如两个 ha…@gmail.com）串号；
   - 缺少 account_fp 的旧 HG/CLI 条目仅在脱敏邮箱或单一账号重置点唯一匹配时合并，存在歧义时保持独立并标明原因。
3. 拿不到、过期、已过重置点、鉴权失效或断源的读数一律返回 remaining=None 与明确原因，不编数、不推算余额。
"""

from __future__ import annotations

import asyncio
import json
import os
import re
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from typing import Any
from zoneinfo import ZoneInfo

import asyncpg
import httpx
from starlette.requests import Request
from starlette.responses import Response
from starlette.routing import Route

from . import ai_resources, clock, http_core, jobs_registry, quotas, status
from .auth import Principal

SCHEMA_VERSION = "hakoniwa.quota.unified.v1"

# 各来源「同步本身是否过期」阈值（秒）
SOURCE_STALE_SEC: dict[str, int] = {
    "hg": jobs_registry.stale_after("hg_quota"),  # 与 /health/deep、观测台 HG 额度条同源（20 分钟）
    "cockpit": 30 * 60,                           # MacBook Cockpit Tools 推送（30 分钟）
    "magpie": 30 * 60,                            # MacBook Magpie 推送（30 分钟）
    "grok": 3 * 3600,                             # MacBook grok CLI 每小时采集
    "colab": 2 * 3600,                            # OCI colab CLI 每 30 分钟采集
    "openrouter": 2 * 3600,
    "deepseek": 2 * 3600,
    "moonshot": 2 * 3600,
    "manual": quotas.STALE_MANUAL_DAYS * 86400,
}

# 单条读数自身的陈旧上限（即便最近一次推送成功，如果某账号的缓存读数本身很久没刷新，也标过期）
SHORT_WINDOW_OBS_STALE_SEC = 6 * 3600   # 5 小时短窗：超过 6 小时未刷新视为过旧
WINDOW_OBS_STALE_SEC = 24 * 3600        # 每日/每周/月度周期窗：超过 24 小时视为过旧
BALANCE_OBS_STALE_SEC = 7 * 86400       # 非定期重置的余额/点数：超 7 天视为过旧
SAMPLE_TIME_DIVERGE_SEC = 600           # 跨源采样间隔 >= 10 分钟导致的差值标为 diverged_by_sample_time
SHORT_WINDOWS = frozenset({"five_hour", "gemini_5h", "third_party_5h"})

# 同等新鲜度下的来源优先级（数字越小越优先）
SOURCE_PRIORITY: dict[str, int] = {
    "hg": 1,
    "cockpit": 2,
    "magpie": 3,
    "grok": 4,
    "colab": 5,
    "openrouter": 6,
    "deepseek": 6,
    "moonshot": 6,
    "manual": 9,
}

PROVIDER_ALIASES: dict[str, tuple[str, str]] = {
    "antigravity": ("antigravity", "Antigravity"),
    "agy": ("antigravity", "Antigravity"),
    "claude": ("claude", "Claude"),
    "claude code": ("claude", "Claude"),
    "claude_code": ("claude", "Claude"),
    "codex": ("codex", "Codex (GPT)"),
    "codex (gpt)": ("codex", "Codex (GPT)"),
    "chatgpt": ("codex", "Codex (GPT)"),
    "cursor": ("cursor", "Cursor"),
    "grok": ("grok", "Grok"),
    "xai": ("grok", "Grok"),
    "grok_subscription": ("grok", "Grok"),
    "trae": ("trae", "TRAE"),
    "trae-cn": ("trae", "TRAE"),
    "trae cn": ("trae", "TRAE"),
    "trae_enterprise": ("trae", "TRAE"),
    "aistudio": ("aistudio", "AI Studio"),
    "aistudio2api": ("aistudio", "AI Studio"),
    "ai studio": ("aistudio", "AI Studio"),
    "openrouter": ("openrouter", "OpenRouter"),
    "colab": ("colab", "Colab"),
    "deepseek": ("deepseek", "DeepSeek"),
    "moonshot": ("moonshot", "Moonshot (Kimi)"),
    "moonshot（kimi）": ("moonshot", "Moonshot (Kimi)"),
    "kimi": ("moonshot", "Moonshot (Kimi)"),
    "sub2api-claude": ("sub2api-claude", "sub2api Claude"),
    "sub2api claude": ("sub2api-claude", "sub2api Claude"),
    "vertex": ("vertex", "Vertex AI"),
}

WINDOW_ALIASES: dict[str, tuple[str, str]] = {
    "five_hour": ("five_hour", "5 小时"),
    "5 hours": ("five_hour", "5 小时"),
    "5h": ("five_hour", "5 小时"),
    "5 小时": ("five_hour", "5 小时"),
    "5 小时窗口": ("five_hour", "5 小时"),
    "short": ("five_hour", "5 小时"),
    "daily": ("daily", "每日"),
    "每日": ("daily", "每日"),
    "weekly": ("weekly", "每周"),
    "seven_day": ("weekly", "每周"),
    "seven_day_overage_included": ("weekly_overage", "每周（含超额）"),
    "7 days": ("weekly", "每周"),
    "每周": ("weekly", "每周"),
    "每周额度": ("weekly", "每周"),
    "monthly": ("monthly", "每月"),
    "每月": ("monthly", "每月"),
    "billing": ("billing", "账单周期"),
    "账单周期": ("billing", "账单周期"),
    "本期额度": ("billing", "账单周期"),
    "primary": ("primary", "主窗口"),
    "主窗口": ("primary", "主窗口"),
    "secondary": ("secondary", "次窗口"),
    "次窗口": ("secondary", "次窗口"),
    "gemini-5h": ("gemini_5h", "Gemini 5 小时"),
    "gemini_5h": ("gemini_5h", "Gemini 5 小时"),
    "gemini-weekly": ("gemini_weekly", "Gemini 每周"),
    "gemini_weekly": ("gemini_weekly", "Gemini 每周"),
    "3p-5h": ("third_party_5h", "Claude/GPT 5 小时"),
    "third_party_5h": ("third_party_5h", "Claude/GPT 5 小时"),
    "3p-weekly": ("third_party_weekly", "Claude/GPT 每周"),
    "third_party_weekly": ("third_party_weekly", "Claude/GPT 每周"),
    "seat usage": ("seat_usage", "席位用量"),
    "seat_usage": ("seat_usage", "席位用量"),
    "credits": ("credits", "点数"),
    "cursor models": ("cursor_models", "Cursor 模型"),
    "cursor_models": ("cursor_models", "Cursor 模型"),
    "other models": ("other_models", "其他模型"),
    "other_models": ("other_models", "其他模型"),
    "grok bot": ("grok_bot", "Grok Bot"),
    "grok_bot": ("grok_bot", "Grok Bot"),
    "free usage": ("free_usage", "免费赠送"),
    "free_usage": ("free_usage", "免费赠送"),
    "total": ("total", "总预算"),
    "total_budget": ("total", "总预算"),
    "balance": ("balance", "账户余额"),
    "账户余额": ("balance", "账户余额"),
}

# T3 调度实例到上游账号的非敏感哈希绑定（只含 12 位不可逆 sha256 前缀，不含邮箱或凭据；可用环境变量覆盖）
DEFAULT_T3_QUOTA_LINKS: dict[str, dict[str, str]] = {
    "antigravity_hifumi": {"provider": "antigravity", "account_fp": "a8a8d41369a1", "alias": "hajimi"},
    "antigravity_jimi": {"provider": "antigravity", "account_fp": "a8a8d41369a1", "alias": "hajimi"},
    "antigravity_blue": {"provider": "antigravity", "account_fp": "088ebfe4eac8", "alias": "blue"},
    "antigravity": {"provider": "antigravity", "account_fp": "13031a42b1ec", "alias": "hiro"},
    "cursor-cli": {"provider": "cursor", "account_fp": "", "alias": "cursor"},
    "grok": {"provider": "grok", "account_fp": "", "alias": "grok"},
}

_MASKED_EMAIL_RE = re.compile(r"([A-Za-z0-9._%+-]{1,4}(?:\.\.\.|…)@[A-Za-z0-9.-]+\.[A-Za-z]{2,})")
_WORKSPACE_HEX_RE = re.compile(r"\b([0-9a-f]{8})\b", re.I)
_DEDUP_WARNING = (
    "Magpie 经 CPA/HG（127.0.0.1:8317 / service.example.com）转发的请求同时计入 HG 网关，"
    "且 hg-usage-sync 已上传并去重；严禁将本地计量与 HG 统计相加，也严禁由本地计量推算上游剩余额度。"
)


def _parse_iso(raw: Any) -> datetime | None:
    if isinstance(raw, datetime):
        return raw if raw.tzinfo else raw.replace(tzinfo=timezone.utc)
    if not isinstance(raw, str) or not raw.strip():
        return None
    try:
        dt = datetime.fromisoformat(raw.strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def _num_or_none(v: Any) -> float | None:
    if v is None or isinstance(v, bool):
        return None
    if isinstance(v, Decimal):
        return float(round(v, 4))
    try:
        n = float(v)
    except (TypeError, ValueError):
        return None
    return round(n, 4) if n == n and abs(n) != float("inf") else None


def normalize_provider(raw: str) -> tuple[str, str]:
    s = (raw or "").strip()
    hit = PROVIDER_ALIASES.get(s.lower())
    if hit:
        return hit
    canon = re.sub(r"[^a-z0-9_-]+", "_", s.lower()).strip("_") or "unknown"
    return canon, s or canon


def normalize_window(raw: str) -> tuple[str, str]:
    s = (raw or "").strip()
    hit = WINDOW_ALIASES.get(s.lower()) or WINDOW_ALIASES.get(s)
    if hit:
        return hit
    canon = re.sub(r"[^a-z0-9_-]+", "_", s.lower()).strip("_") or "default"
    return canon, s or canon


def normalize_masked_email(raw: str) -> str:
    m = _MASKED_EMAIL_RE.search(raw or "")
    if not m:
        return ""
    return m.group(1).replace("...", "…").lower()


def _extract_workspace(provider: str, raw_name: str, explicit_ws: str = "") -> str:
    if explicit_ws.strip():
        return explicit_ws.strip().lower()
    if provider == "codex":
        m = _WORKSPACE_HEX_RE.search(raw_name or "")
        if m:
            return m.group(1).lower()
        if "个人" in (raw_name or ""):
            return "personal"
    return ""


def _parse_hg_name(service: str, name: str, auto_key: str) -> tuple[str, str, str]:
    """从旧 quotas 表的 auto:hg 行拆出 (account_masked, workspace, window_raw)。"""
    parts = [p.strip() for p in (name or "").split("·") if p.strip()]
    masked = normalize_masked_email(name)
    window_raw = parts[-1] if parts else ""
    key_parts = (auto_key or "").split(":")
    if len(key_parts) >= 4 and key_parts[0] == "hg":
        window_raw = key_parts[3] or window_raw
    prov, _ = normalize_provider(service)
    ws = _extract_workspace(prov, name)
    return masked, ws, window_raw


def _load_t3_quota_links() -> dict[str, dict[str, str]]:
    links = {k: dict(v) for k, v in DEFAULT_T3_QUOTA_LINKS.items()}
    raw = (os.environ.get("HAKONIWA_T3_QUOTA_LINKS_JSON") or "").strip()
    if raw:
        try:
            parsed = json.loads(raw)
        except ValueError:
            parsed = None
        if isinstance(parsed, dict):
            for k, v in parsed.items():
                if isinstance(v, dict) and str(v.get("provider") or "").strip():
                    links[str(k).strip()] = {
                        "provider": normalize_provider(str(v["provider"]))[0],
                        "account_fp": str(v.get("account_fp") or "").strip().lower(),
                        "alias": str(v.get("alias") or k).strip(),
                    }
    return links


def _eval_source_health(
    runs: dict[str, dict[str, Any]],
    now_dt: datetime,
    *,
    t3_reachable: bool | None,
    t3_configured: bool,
    t3_sampled_at: str | None,
    t3_error: str,
) -> dict[str, dict[str, Any]]:
    out: dict[str, dict[str, Any]] = {}
    all_srcs = sorted(set(runs.keys()) | {"hg", "cockpit", "magpie", "grok", "colab"})
    for src in all_srcs:
        stale_sec = SOURCE_STALE_SEC.get(src, 3600)
        run = runs.get(src)
        if not run:
            out[src] = {
                "source": src,
                "label": quotas.SOURCE_LABELS.get(src, src),
                "state": "never_synced",
                "ok": False,
                "collected_at": None,
                "age_label": "",
                "stale_after_sec": stale_sec,
                "items": 0,
                "via": quotas.TELEMETRY_VIA.get(src, ""),
                "reason": "尚未收到该来源的同步数据",
            }
            continue
        col_at = _parse_iso(run.get("collected_at"))
        age_td = (now_dt - col_at) if col_at else None
        age_sec = max(0.0, age_td.total_seconds()) if age_td is not None else None
        age_lbl = status.ago(timedelta(seconds=age_sec)) if age_sec is not None else ""
        run_ok = bool(run.get("ok"))
        err = str(run.get("error") or "").strip()
        if not run_ok:
            st, reason = "error", err or "最近一次采集失败"
        elif age_sec is None or age_sec > stale_sec:
            st, reason = "stale", f"同步已过期（上次采集：{age_lbl or '未知'}，阈值 {stale_sec // 60} 分钟）"
        else:
            st, reason = "fresh", ""
        out[src] = {
            "source": src,
            "label": quotas.SOURCE_LABELS.get(src, src),
            "state": st,
            "ok": st == "fresh",
            "collected_at": col_at.isoformat() if col_at else None,
            "age_label": age_lbl,
            "stale_after_sec": stale_sec,
            "items": int(run.get("items") or 0),
            "via": str(run.get("via") or ""),
            "reason": reason,
        }
    if not t3_configured:
        t3_state, t3_reason = "not_configured", "未配置 WSL T3 网关地址或令牌"
    elif t3_reachable:
        t3_state, t3_reason = "fresh", ""
    else:
        t3_state, t3_reason = "unreachable", t3_error or "连不上 WSL T3 网关"
    out["t3"] = {
        "source": "t3",
        "label": "WSL T3 调度池（冷却与路由状态，非上游余额）",
        "state": t3_state,
        "ok": t3_state == "fresh",
        "collected_at": t3_sampled_at,
        "age_label": "",
        "stale_after_sec": 0,
        "items": 0,
        "via": "按需直连 /_hk/overview",
        "reason": t3_reason,
    }
    return out


def _evaluate_observation(
    obs: dict[str, Any],
    source_health: dict[str, dict[str, Any]],
    now_dt: datetime,
    tz: ZoneInfo,
) -> dict[str, Any]:
    """判定单条观测是否可用：绝不把过期、已过重置点、断源或鉴权失败的旧数当作当前余额。"""
    src = str(obs["source"])
    sh = source_health.get(src)
    obs_at = _parse_iso(obs.get("observed_at"))
    rst_at = _parse_iso(obs.get("resets_at"))
    if rst_at is None and obs.get("resets_on"):
        try:
            d = date.fromisoformat(str(obs["resets_on"]))
            rst_at = datetime.combine(d + timedelta(days=1), datetime.min.time(), tz).astimezone(timezone.utc)
        except ValueError:
            rst_at = None

    raw_rem = _num_or_none(obs.get("remaining"))
    raw_tot = _num_or_none(obs.get("total"))
    unit = str(obs.get("unit") or "").strip()
    display = str(obs.get("display") or "").strip()
    err = str(obs.get("error") or "").strip()
    raw_status = str(obs.get("status") or "").strip().lower()
    kind = str(obs.get("kind") or "window").strip().lower()
    reset_kind = str(obs.get("reset_kind") or ("定期重置" if rst_at else "不重置"))

    age_sec = max(0.0, (now_dt - obs_at).total_seconds()) if obs_at else None
    age_lbl = status.ago(timedelta(seconds=age_sec)) if age_sec is not None else ""
    win_norm = str(obs.get("window") or "")
    if src == "manual":
        max_obs_sec = quotas.STALE_MANUAL_DAYS * 86400
    elif kind in ("balance", "reset_cards"):
        max_obs_sec = BALANCE_OBS_STALE_SEC
    elif win_norm in SHORT_WINDOWS:
        max_obs_sec = SHORT_WINDOW_OBS_STALE_SEC
    else:
        max_obs_sec = WINDOW_OBS_STALE_SEC

    usable = True
    st = "ok"
    reason = ""

    if raw_status == "auth_error" or err:
        usable, st = False, "auth_error" if ("sign-in" in err.lower() or "auth" in err.lower() or "expired" in err.lower() or "401" in err or "403" in err or raw_status == "auth_error") else "error"
        reason = err or "上游鉴权或采集异常"
    elif raw_status == "unknown" or (raw_rem is None and not display):
        usable, st = False, "unknown"
        reason = "上游未提供可核实的余额或配额数值"
    elif sh is not None and sh["state"] == "error":
        usable, st = False, "source_error"
        reason = f"{src} 最近一次同步失败（{sh['reason']}），旧读数不作数"
    elif sh is not None and sh["state"] == "stale":
        usable, st = False, "stale"
        reason = f"{src} 同步已停更（{sh['reason']}），旧读数不作数"
    elif rst_at is not None and reset_kind == "定期重置" and rst_at <= now_dt:
        usable, st = False, "past_reset"
        reason = f"已过重置时间（{rst_at.astimezone(tz).isoformat(timespec='minutes')}），旧读数不再代表当前余量"
    elif age_sec is not None and age_sec > max_obs_sec:
        usable, st = False, "stale"
        reason = f"该条读数采样于 {age_lbl}，已超过有效期"
    elif raw_rem is not None:
        if raw_rem <= 0:
            st = "exhausted"
        elif raw_tot and raw_tot > 0 and (raw_rem / raw_tot) <= float(quotas.WARN_RATIO):
            st = "low"
        elif unit == "%" and raw_rem <= 20.0:
            st = "low"

    return {
        "source": src,
        "usable": usable,
        "status": st,
        "remaining": raw_rem if usable else None,
        "raw_remaining": raw_rem,
        "total": raw_tot,
        "unit": unit,
        "display": display if usable else "",
        "raw_display": display,
        "resets_at": rst_at.isoformat() if rst_at else None,
        "resets_on": rst_at.astimezone(tz).date().isoformat() if rst_at else (obs.get("resets_on") or None),
        "reset_kind": reset_kind,
        "observed_at": obs_at.isoformat() if obs_at else None,
        "age_label": age_lbl,
        "reason": reason,
        **({"extras": obs["extras"]} if obs.get("extras") else {}),
    }


def _extract_observations(
    quota_rows: list[dict[str, Any]],
    runs: dict[str, dict[str, Any]],
    *,
    include_stale: bool = False,
) -> list[dict[str, Any]]:
    """把 quotas 表与 quota_runs.snapshot 统一抽成标准化原始观测列表（绝不跨源重复计入）。"""
    obs_list: list[dict[str, Any]] = []
    hg_snap_keys: set[str] = set()

    # 1. HG 结构化快照（优先于旧 quotas 表里的同 auto_key 行，因快照保留了 account_fp 与原始窗口字段）
    hg_run = runs.get("hg") or {}
    hg_snap = hg_run.get("snapshot") if isinstance(hg_run.get("snapshot"), dict) else None
    if hg_snap and isinstance(hg_snap.get("items"), list):
        for it in hg_snap["items"]:
            if not isinstance(it, dict):
                continue
            ak = str(it.get("auto_key") or "").strip()
            if ak:
                hg_snap_keys.add(ak)
            prov, prov_lbl = normalize_provider(str(it.get("provider") or it.get("provider_name") or ""))
            win, win_lbl = normalize_window(str(it.get("window") or it.get("window_name") or ""))
            acct_disp = str(it.get("account") or "").strip()
            masked = normalize_masked_email(acct_disp)
            ws = _extract_workspace(prov, acct_disp, str(it.get("workspace") or ""))
            obs_list.append({
                "source": "hg",
                "provider": prov,
                "provider_label": prov_lbl,
                "account_fp": str(it.get("account_fp") or "").strip().lower(),
                "account_masked": masked,
                "account_id": str(it.get("account_id") or "").strip(),
                "account_label": acct_disp or masked or str(it.get("account_id") or "")[:16],
                "workspace": ws,
                "plan": str(it.get("plan") or "").strip(),
                "window": win,
                "window_label": win_lbl,
                "kind": "window",
                "remaining": it.get("remaining"),
                "total": it.get("total", 100.0),
                "unit": str(it.get("unit") or "%"),
                "display": str(it.get("display") or ""),
                "resets_at": it.get("resets_at"),
                "resets_on": None,
                "reset_kind": "定期重置" if it.get("resets_at") else "不重置",
                "observed_at": it.get("observed_at") or hg_run.get("collected_at"),
                "status": str(it.get("status") or ""),
                "error": str(it.get("error") or ""),
            })

    # 2. Cockpit Tools 与 Magpie 只读遥测快照
    for src in quotas.TELEMETRY_SOURCES:
        run = runs.get(src) or {}
        snap = run.get("snapshot") if isinstance(run.get("snapshot"), dict) else None
        if not snap or not isinstance(snap.get("upstream_quotas"), list):
            continue
        for it in snap["upstream_quotas"]:
            if not isinstance(it, dict):
                continue
            prov, prov_lbl = normalize_provider(str(it.get("provider") or it.get("provider_label") or ""))
            kind = str(it.get("kind") or "window").strip().lower()
            raw_win = str(it.get("window") or it.get("window_label") or ("balance" if kind == "balance" else "default"))
            win, win_lbl = normalize_window(raw_win)
            acct_disp = str(it.get("account") or "").strip()
            masked = normalize_masked_email(acct_disp)
            ws = _extract_workspace(prov, acct_disp, str(it.get("workspace") or ""))
            obs_list.append({
                "source": src,
                "provider": prov,
                "provider_label": prov_lbl,
                "account_fp": str(it.get("account_fp") or "").strip().lower(),
                "account_masked": masked,
                "account_id": str(it.get("account_id") or "").strip(),
                "account_label": acct_disp or masked or str(it.get("account_id") or "")[:16],
                "workspace": ws,
                "plan": str(it.get("plan") or "").strip(),
                "window": win,
                "window_label": str(it.get("window_label") or win_lbl),
                "kind": kind,
                "remaining": it.get("remaining"),
                "total": it.get("total"),
                "unit": str(it.get("unit") or ""),
                "display": str(it.get("display") or ""),
                "resets_at": it.get("resets_at"),
                "resets_on": None,
                "reset_kind": "定期重置" if it.get("resets_at") else "不重置",
                "observed_at": it.get("observed_at") or run.get("collected_at"),
                "status": str(it.get("status") or ""),
                "error": str(it.get("error") or ""),
                **({"extras": it["extras"]} if isinstance(it.get("extras"), dict) else {}),
            })

    # 3. 现有 quotas 表行（覆盖尚未推 snapshot 的旧 HG、Colab、Grok CLI、OpenRouter/DeepSeek/Moonshot API 与手工条目）
    for r in quota_rows:
        if r.get("archived"):
            continue
        auto_err = str(r.get("auto_error") or "").strip()
        if auto_err == quotas.GONE_NOTE and not include_stale:
            continue
        src_raw = str(r.get("source") or "")
        src = src_raw[5:] if src_raw.startswith("auto:") else "manual"
        ak = str(r.get("auto_key") or "").strip()
        if src == "hg" and ak and ak in hg_snap_keys:
            continue
        prov, prov_lbl = normalize_provider(str(r.get("service") or ""))
        name = str(r.get("name") or "").strip()
        unit = str(r.get("unit") or "").strip()
        if src == "hg":
            masked, ws, win_raw = _parse_hg_name(str(r.get("service") or ""), name, ak)
            win, win_lbl = normalize_window(win_raw)
            kind = "window"
            acct_lbl = masked or (name.split("·")[0].strip() if "·" in name else name)
            if ws and ws not in acct_lbl.lower():
                acct_lbl = f"{acct_lbl} · {ws}" if acct_lbl else ws
        elif src == "grok":
            masked = normalize_masked_email(name)
            ws = ""
            win_raw = name.split("·")[-1].strip() if "·" in name else "weekly"
            win, win_lbl = normalize_window(win_raw)
            kind = "window"
            acct_lbl = name.split("·")[0].strip() if "·" in name else "Grok CLI"
        elif src == "colab":
            masked = normalize_masked_email(name)
            ws = ak.split(":", 1)[1] if ":" in ak else (name.split("·")[0].strip() if "·" in name else "")
            win, win_lbl = "balance", "计算单元"
            kind = "balance"
            acct_lbl = name or ws
        else:
            masked = normalize_masked_email(name)
            ws = ak if src != "manual" else ""
            win, win_lbl = normalize_window(name or ("balance" if unit != "%" else "default"))
            kind = "balance" if unit and unit != "%" else "window"
            acct_lbl = name or prov_lbl

        obs_list.append({
            "source": src,
            "provider": prov,
            "provider_label": prov_lbl,
            "account_fp": "",
            "account_masked": masked,
            "account_id": ak,
            "account_label": acct_lbl or prov_lbl,
            "workspace": ws,
            "plan": name.split("·")[0].strip() if src == "grok" and "·" in name else "",
            "window": win,
            "window_label": win_lbl,
            "kind": kind,
            "remaining": r.get("remaining"),
            "total": r.get("total"),
            "unit": unit,
            "display": "",
            "resets_at": r.get("resets_at"),
            "resets_on": r.get("resets_on").isoformat() if hasattr(r.get("resets_on"), "isoformat") else r.get("resets_on"),
            "reset_kind": str(r.get("reset_kind") or "定期重置"),
            "observed_at": r.get("checked_at"),
            "status": "",
            "error": auto_err if auto_err and auto_err != quotas.GONE_NOTE else "",
        })

    return obs_list


def _align_accounts(
    raw_obs: list[dict[str, Any]],
    evaluated: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """把跨源观测按 (provider, account_fp/masked, workspace) 安全对齐，绝不误合并同前缀不同号。"""
    groups: dict[str, dict[str, Any]] = {}

    def _new_group(key: str, o: dict[str, Any], conf: str, note: str = "") -> dict[str, Any]:
        g = {
            "provider": o["provider"],
            "provider_label": o["provider_label"],
            "account_key": key,
            "account_fp": o["account_fp"],
            "account_masked": o["account_masked"],
            "workspace": o["workspace"],
            "account_label": o["account_label"],
            "plan": o["plan"],
            "match_confidence": conf,
            "reconciliation_note": note,
            "pairs": [],
        }
        groups[key] = g
        return g

    # Cockpit 的 Plus 采样不带工作区。仅在 HG 已确认同一指纹的个人席时归并，
    # 不用打码邮箱猜账号，也不把团队席的余量算进个人订阅。
    personal = {o["account_fp"] for o in raw_obs if o["provider"] == "codex" and o["source"] == "hg"
                and o["workspace"] == "personal" and o["account_fp"]}
    # Pass 1: 先建立带 account_fp 的精确账号组
    deferred: list[tuple[dict[str, Any], dict[str, Any]]] = []
    for o, ev in zip(raw_obs, evaluated):
        if o["account_fp"]:
            if (o["provider"] == "codex" and o["source"] == "cockpit" and not o["workspace"]
                    and o["plan"].casefold() == "plus" and o["account_fp"] in personal):
                o = dict(o, workspace="personal")
            ws_sfx = f":{o['workspace']}" if o["workspace"] else ""
            gkey = f"{o['provider']}:fp:{o['account_fp']}{ws_sfx}"
            g = groups.get(gkey) or _new_group(gkey, o, "exact_fp")
            if not g["plan"] and o["plan"]:
                g["plan"] = o["plan"]
            if not g["account_masked"] and o["account_masked"]:
                g["account_masked"] = o["account_masked"]
            g["pairs"].append((o, ev))
        else:
            deferred.append((o, ev))

    # Pass 2: 缺少 account_fp 的观测（如旧 HG、Grok CLI、API Key）仅在唯一匹配时并入
    for o, ev in deferred:
        prov = o["provider"]
        masked = o["account_masked"]
        ws = o["workspace"]
        matched_group: dict[str, Any] | None = None
        conf = "single_source"
        note = ""

        if masked:
            cands = [
                g for g in groups.values()
                if g["provider"] == prov and g["account_masked"] == masked and (g["workspace"] == ws or (not ws and not g["workspace"]))
            ]
            if len(cands) == 1:
                matched_group = cands[0]
                conf = "unique_masked_email"
            else:
                all_masked = [g for g in groups.values() if g["provider"] == prov and g["account_masked"] == masked]
                if len(all_masked) >= 2:
                    conf = "ambiguous_masked_unmerged"
                    note = f"同提供方下存在 {len(all_masked)} 个相同打码前缀（{masked}）且缺少账号指纹，已保持独立以防串号"
        elif prov == "grok" and ev.get("resets_on"):
            cands = [g for g in groups.values() if g["provider"] == prov]
            if len(cands) == 1:
                cand_resets = {pe[1].get("resets_on") for pe in cands[0]["pairs"] if pe[1].get("resets_on")}
                if not cand_resets or ev["resets_on"] in cand_resets:
                    matched_group = cands[0]
                    conf = "single_provider_reset_match"

        if matched_group is not None:
            if not matched_group["plan"] and o["plan"]:
                matched_group["plan"] = o["plan"]
            if matched_group["match_confidence"] == "exact_fp":
                matched_group["match_confidence"] = conf
            matched_group["pairs"].append((o, ev))
        else:
            ws_sfx = f":{ws}" if ws else ""
            id_part = masked or o["account_id"] or o["account_label"] or "default"
            gkey = f"{prov}:raw:{id_part.lower()}{ws_sfx}"
            g = groups.get(gkey) or _new_group(gkey, o, conf, note)
            if note and not g["reconciliation_note"]:
                g["reconciliation_note"] = note
            g["pairs"].append((o, ev))

    return list(groups.values())


def _reconcile_bucket(
    window: str,
    window_label: str,
    kind: str,
    obs_items: list[dict[str, Any]],
    tz: ZoneInfo,
) -> dict[str, Any]:
    """对同一账号同一窗口的多源观测做对账：绝不跨源相加，择最新有效读数并说明分歧原因。"""
    usable = [x for x in obs_items if x["usable"]]

    def _sort_key(x: dict[str, Any]) -> tuple[float, int]:
        dt = _parse_iso(x.get("observed_at"))
        ts = dt.timestamp() if dt else 0.0
        prio = SOURCE_PRIORITY.get(str(x.get("source") or ""), 50)
        return (-ts, prio)

    if not usable:
        # 没有任何新鲜有效读数：绝不编数，挑最有诊断价值的一条报原因
        rank = {"auth_error": 0, "past_reset": 1, "source_error": 2, "stale": 3, "unknown": 4, "error": 5}
        best_bad = sorted(obs_items, key=lambda x: (rank.get(x["status"], 9), _sort_key(x)[0]))[0]
        return {
            "window": window,
            "window_label": window_label,
            "kind": kind,
            "status": best_bad["status"],
            "remaining": None,
            "total": best_bad["total"],
            "unit": best_bad["unit"],
            "display": "",
            "resets_at": best_bad["resets_at"],
            "resets_on": best_bad["resets_on"],
            "reset_kind": best_bad["reset_kind"],
            "observed_at": best_bad["observed_at"],
            "age_label": best_bad["age_label"],
            "primary_source": None,
            "reconciliation": "no_valid_reading",
            "reconciliation_note": "",
            "unavailable_reason": best_bad["reason"] or "暂无可用的新鲜读数",
            "observations": obs_items,
        }

    usable.sort(key=_sort_key)
    primary = usable[0]
    distinct_sources = {x["source"] for x in usable}
    recon = "single_source"
    recon_note = ""

    if len(distinct_sources) >= 2:
        # 每个来源取其最新一条有效读数参与对比
        by_src: dict[str, dict[str, Any]] = {}
        for x in usable:
            by_src.setdefault(x["source"], x)
        peers = list(by_src.values())
        nums = [(p["source"], p["remaining"], _parse_iso(p.get("observed_at")), p["unit"]) for p in peers if p["remaining"] is not None]
        if len(nums) >= 2:
            vals = [n[1] for n in nums]
            same_units = len({n[3] for n in nums}) == 1
            tol = 2.0 if primary["unit"] == "%" else 0.01
            diff = max(vals) - min(vals)
            times = [n[2].timestamp() for n in nums if n[2] is not None]
            time_gap = (max(times) - min(times)) if len(times) >= 2 else 0.0
            if same_units and diff <= tol:
                recon = "consistent"
                recon_note = "多源读数一致（已按同账号同窗口对齐，未重复累计）"
            elif same_units and time_gap >= SAMPLE_TIME_DIVERGE_SEC:
                recon = "diverged_by_sample_time"
                parts = []
                for s_name, val, ts_dt, u in nums:
                    t_txt = ts_dt.astimezone(tz).strftime("%H:%M") if ts_dt else "?"
                    parts.append(f"{s_name}({t_txt})={val:g}{u}")
                gap_txt = status.ago(timedelta(seconds=time_gap)).replace("前", "")
                recon_note = f"{' vs '.join(parts)}（采样间隔约 {gap_txt}，采用更新的 {primary['source']}）"
            else:
                recon = "diverged"
                parts = [f"{s_name}={val:g}{u}" for s_name, val, _, u in nums]
                recon_note = f"相近采样时间存在分歧（{' vs '.join(parts)}），优先采用 {primary['source']}"
        else:
            recon = "consistent"

    return {
        "window": window,
        "window_label": window_label,
        "kind": kind,
        "status": primary["status"],
        "remaining": primary["remaining"],
        "total": primary["total"],
        "unit": primary["unit"],
        "display": primary["display"],
        "resets_at": primary["resets_at"],
        "resets_on": primary["resets_on"],
        "reset_kind": primary["reset_kind"],
        "observed_at": primary["observed_at"],
        "age_label": primary["age_label"],
        "primary_source": primary["source"],
        "reconciliation": recon,
        "reconciliation_note": recon_note,
        "unavailable_reason": "",
        "observations": obs_items,
    }


def _build_dispatch_pool_section(
    t3_overview: dict[str, Any] | None,
    *,
    t3_configured: bool,
    t3_error: str,
    upstream_accounts: list[dict[str, Any]],
) -> dict[str, Any]:
    if not t3_configured:
        return {
            "kind": "dispatch_pool",
            "reachable": False,
            "sampled_at": None,
            "error": "未配置 WSL T3 网关",
            "profile": "",
            "allowed_providers": [],
            "disabled": [],
            "providers": [],
            "note": "T3 调度池反映的是本地派活顺位与冷却态，不代表上游额度余额。",
        }
    if not isinstance(t3_overview, dict) or not t3_overview.get("reachable", True):
        return {
            "kind": "dispatch_pool",
            "reachable": False,
            "sampled_at": (t3_overview or {}).get("sampled_at") if isinstance(t3_overview, dict) else None,
            "error": t3_error or "连不上 WSL T3 网关",
            "profile": "",
            "allowed_providers": [],
            "disabled": [],
            "providers": [],
            "note": "当前无法读取 WSL T3 调度池；上游额度仍按其余已接通来源展示。",
        }

    pool = t3_overview.get("pool") if isinstance(t3_overview.get("pool"), dict) else {}
    links = _load_t3_quota_links()
    disabled_set = set(pool.get("disabled") or [])
    raw_providers = pool.get("providers") if isinstance(pool.get("providers"), list) else []

    out_providers: list[dict[str, Any]] = []
    seen_names: set[str] = set()

    def _link_upstream(pname: str) -> tuple[dict[str, Any] | None, list[dict[str, Any]], dict[str, str] | None]:
        link = links.get(pname)
        linked_acct: dict[str, Any] | None = None
        if link:
            lprov = link["provider"]
            lfp = link.get("account_fp") or ""
            if lfp:
                linked_acct = next(
                    (a for a in upstream_accounts if a["provider"] == lprov and a.get("account_fp") == lfp),
                    None,
                )
            else:
                same_prov = [a for a in upstream_accounts if a["provider"] == lprov]
                if len(same_prov) == 1:
                    linked_acct = same_prov[0]
        usable_wins: list[dict[str, Any]] = []
        if linked_acct:
            for w in linked_acct.get("windows") or []:
                if w.get("primary_source") and w.get("remaining") is not None:
                    usable_wins.append({
                        "window": w["window"],
                        "window_label": w["window_label"],
                        "remaining": w["remaining"],
                        "unit": w["unit"],
                        "resets_at": w["resets_at"],
                        "primary_source": w["primary_source"],
                        "observed_at": w["observed_at"],
                    })
        return linked_acct, usable_wins, link

    for p in raw_providers:
        if not isinstance(p, dict):
            continue
        pname = str(p.get("provider") or "").strip()
        if not pname:
            continue
        seen_names.add(pname)
        sched_state = str(p.get("state") or ("disabled" if pname in disabled_set else "unknown"))
        linked_acct, usable_wins, link = _link_upstream(pname)
        proven = bool(usable_wins)
        if sched_state == "ready" and not proven:
            note = "T3 调度池显示 ready 仅表示本地未冷却/未禁用，当前缺少该账号的新鲜上游额度读数，不能证明上游有余额"
        elif proven:
            note = "已关联上游新鲜额度（调度冷却态与上游余额为独立信号）"
        else:
            note = "调度池状态反映本地派活限制，与上游余额相互独立"

        out_providers.append({
            "rank": p.get("rank"),
            "provider": pname,
            "label": str(p.get("label") or pname),
            "model": str(p.get("model") or ""),
            "scheduler_state": sched_state,
            "cooldown_kind": str(p.get("cooldown_kind") or ""),
            "cooldown_remaining": str(p.get("cooldown_remaining") or ""),
            "cooldown_until": str(p.get("cooldown_until") or ""),
            "linked_account_key": linked_acct["account_key"] if linked_acct else "",
            "linked_account_label": linked_acct["account_label"] if linked_acct else (link.get("alias") if link else ""),
            "upstream_quota_proven": proven,
            "upstream_windows": usable_wins,
            "note": note,
        })

    for dname in sorted(disabled_set - seen_names):
        linked_acct, usable_wins, link = _link_upstream(dname)
        proven = bool(usable_wins)
        out_providers.append({
            "rank": None,
            "provider": dname,
            "label": dname,
            "model": "",
            "scheduler_state": "disabled",
            "cooldown_kind": "disabled",
            "cooldown_remaining": "",
            "cooldown_until": str((pool.get("disabled_until") or {}).get(dname) or ""),
            "linked_account_key": linked_acct["account_key"] if linked_acct else "",
            "linked_account_label": linked_acct["account_label"] if linked_acct else (link.get("alias") if link else ""),
            "upstream_quota_proven": proven,
            "upstream_windows": usable_wins,
            "note": "该实例在 T3 调度池中被禁用（禁用不等于上游额度耗尽）",
        })

    return {
        "kind": "dispatch_pool",
        "reachable": True,
        "sampled_at": t3_overview.get("sampled_at"),
        "error": "",
        "profile": str(pool.get("profile") or ""),
        "allowed_providers": list(pool.get("allowed_providers") or []),
        "disabled": list(pool.get("disabled") or []),
        "providers": out_providers,
        "note": "T3 调度池反映本地派活权限与冷却态，不等于上游额度余额。",
    }


def _build_local_metering_section(
    runs: dict[str, dict[str, Any]],
    source_health: dict[str, dict[str, Any]],
) -> dict[str, Any]:
    mag_run = runs.get("magpie") or {}
    mag_snap = mag_run.get("snapshot") if isinstance(mag_run.get("snapshot"), dict) else None
    mag_h = source_health.get("magpie") or {}
    raw_m = mag_snap.get("local_metering") if isinstance(mag_snap, dict) else None

    if not isinstance(raw_m, dict):
        return {
            "kind": "local_metering",
            "available": False,
            "stale": True,
            "source": "magpie",
            "date": "",
            "sampled_at": None,
            "direct": {},
            "via_hg_cpa": {},
            "reason": mag_h.get("reason") or "尚未收到 Magpie 本地计量快照",
            "not_upstream_balance": True,
            "dedup_warning": _DEDUP_WARNING,
        }

    stale = mag_h.get("state") != "fresh"
    return {
        "kind": "local_metering",
        "available": not bool(raw_m.get("error")),
        "stale": stale,
        "source": "magpie",
        "date": str(raw_m.get("date") or ""),
        "sampled_at": raw_m.get("sampled_at"),
        "via": str(raw_m.get("via") or ""),
        "direct": raw_m.get("direct") or {},
        "via_hg_cpa": raw_m.get("via_hg_cpa") or {},
        "truncated": bool(raw_m.get("truncated")),
        "reason": str(raw_m.get("error") or (mag_h.get("reason") if stale else "")),
        "not_upstream_balance": True,
        "dedup_warning": _DEDUP_WARNING,
    }


def reconcile_quota_view(
    *,
    quota_rows: list[dict[str, Any]],
    runs: dict[str, dict[str, Any]],
    t3_overview: dict[str, Any] | None = None,
    t3_configured: bool = False,
    t3_error: str = "",
    now_dt: datetime | None = None,
    tz_name: str = "Asia/Tokyo",
    provider_filter: str = "",
    include_stale: bool = False,
    include_metering: bool = True,
) -> dict[str, Any]:
    """纯函数核心对账器：输入各源原始数据，输出统一、诚实、零重复累计的额度视图。"""
    now_dt = now_dt or clock.now()
    if now_dt.tzinfo is None:
        now_dt = now_dt.replace(tzinfo=timezone.utc)
    tz = ZoneInfo(tz_name)

    t3_reachable = bool(isinstance(t3_overview, dict) and t3_overview.get("reachable", True)) if t3_configured else None
    t3_sampled_at = (t3_overview or {}).get("sampled_at") if isinstance(t3_overview, dict) else None
    source_health = _eval_source_health(
        runs,
        now_dt,
        t3_reachable=t3_reachable,
        t3_configured=t3_configured,
        t3_sampled_at=t3_sampled_at,
        t3_error=t3_error,
    )

    raw_obs = _extract_observations(quota_rows, runs, include_stale=include_stale)
    evaluated = [_evaluate_observation(o, source_health, now_dt, tz) for o in raw_obs]
    groups = _align_accounts(raw_obs, evaluated)

    pf = normalize_provider(provider_filter)[0] if provider_filter.strip() else ""
    accounts_out: list[dict[str, Any]] = []
    for g in groups:
        if pf and g["provider"] != pf:
            continue
        win_buckets: dict[tuple[str, str], list[dict[str, Any]]] = {}
        bal_buckets: dict[tuple[str, str], list[dict[str, Any]]] = {}
        win_labels: dict[tuple[str, str], str] = {}
        for o, ev in g["pairs"]:
            key = (o["window"], o["kind"])
            win_labels[key] = o["window_label"] or o["window"]
            if o["kind"] in ("balance", "reset_cards"):
                bal_buckets.setdefault(key, []).append(ev)
            else:
                win_buckets.setdefault(key, []).append(ev)

        windows_out = [
            _reconcile_bucket(w, win_labels[(w, k)], k, items, tz)
            for (w, k), items in sorted(win_buckets.items())
        ]
        balances_out = [
            _reconcile_bucket(w, win_labels[(w, k)], k, items, tz)
            for (w, k), items in sorted(bal_buckets.items())
        ]

        if not include_stale and not pf:
            # 保留：有任何可用窗口、或有鉴权错误/明确异常需要告知的账号；隐藏纯历史过期空壳
            has_live_or_diag = any(
                x["primary_source"] is not None or x["status"] in ("auth_error", "past_reset", "source_error")
                for x in (*windows_out, *balances_out)
            )
            if not has_live_or_diag:
                continue

        sources_present = sorted({ev["source"] for _, ev in g["pairs"]})
        accounts_out.append({
            "provider": g["provider"],
            "provider_label": g["provider_label"],
            "account_key": g["account_key"],
            "account_label": g["account_label"],
            "account_fp": g["account_fp"],
            "workspace": g["workspace"],
            "plan": g["plan"],
            "sources": sources_present,
            "match_confidence": g["match_confidence"],
            **({"reconciliation_note": g["reconciliation_note"]} if g["reconciliation_note"] else {}),
            "windows": windows_out,
            **({"balances": balances_out} if balances_out else {}),
        })

    accounts_out.sort(key=lambda a: (a["provider"], a["account_label"], a["account_key"]))
    dispatch_pool = _build_dispatch_pool_section(
        t3_overview,
        t3_configured=t3_configured,
        t3_error=t3_error,
        upstream_accounts=accounts_out,
    )
    local_metering = _build_local_metering_section(runs, source_health) if include_metering else None

    gaps: list[dict[str, str]] = []
    for src_name, sh in source_health.items():
        if sh["state"] != "fresh":
            gaps.append({
                "source": src_name,
                "state": sh["state"],
                "reason": sh["reason"] or f"{src_name} 当前不可用",
            })
    if runs.get("hg") and not (runs["hg"].get("snapshot") or {}).get("items"):
        gaps.append({
            "source": "hg",
            "state": "partial",
            "reason": "HG 当前沿用旧 hg-quota-push 字段（未含 account_fp 与 unknown 项）；Mac mini 更新推送脚本后自动升级为精确指纹对齐，HG /api/ingest/quotas（hg.quota.v1）因未配对令牌未直连",
        })

    return {
        "schema_version": SCHEMA_VERSION,
        "sampled_at": now_dt.astimezone(tz).isoformat(timespec="seconds"),
        "semantics": {
            "upstream_quotas": "真实上游剩余额度/余额，按账号与窗口多源对账，绝不跨源相加；拿不到/已过重置点/断源时 remaining 为 null。",
            "dispatch_pool": "T3 调度池与冷却态（ready/cooling/disabled），与上游余额相互独立，ready 不能证明上游仍有余额。",
            "local_metering": "端侧本地请求/Token/费用统计，独立于上游余额，且已拆出经 CPA/HG 路由部分以防与 HG 重复累计。",
        },
        "sources": source_health,
        "upstream_quotas": accounts_out,
        **({} if provider_filter else {"ai_resources": ai_resources.profiles()}),
        "dispatch_pool": dispatch_pool,
        **({"local_metering": local_metering} if local_metering is not None else {}),
        "gaps": gaps,
    }


async def fetch_t3_overview(
    t3_url: str,
    t3_token: str,
    *,
    timeout: float = 4.0,
    transport: httpx.AsyncBaseTransport | None = None,
) -> tuple[dict[str, Any] | None, str]:
    """按需只读查询 WSL T3 /_hk/overview；连不上时返回 (None, 原因)，不抛异常。"""
    url = (t3_url or "").strip().rstrip("/")
    tok = (t3_token or "").strip()
    if not url or not tok:
        return None, "未配置 WSL T3 网关"
    try:
        async with httpx.AsyncClient(
            base_url=url,
            timeout=httpx.Timeout(timeout, connect=min(timeout, 3.0)),
            headers={"Authorization": f"Bearer {tok}", "User-Agent": "hakoniwa-quota-unified"},
            transport=transport,
        ) as cli:
            r = await cli.get("/_hk/overview")
        if r.status_code != 200:
            return None, f"WSL T3 网关返回 HTTP {r.status_code}"
        data = r.json()
        if not isinstance(data, dict):
            return None, "WSL T3 网关返回格式异常"
        return data, ""
    except (httpx.HTTPError, ValueError) as exc:
        return None, f"连不上 WSL T3 网关：{type(exc).__name__}"


async def build_unified_quota_view(
    conn: asyncpg.Connection,
    *,
    now_dt: datetime | None = None,
    tz_name: str = "Asia/Tokyo",
    t3_url: str = "",
    t3_token: str = "",
    t3_overview: dict[str, Any] | None = None,
    provider_filter: str = "",
    include_stale: bool = False,
    include_metering: bool = True,
    transport: httpx.AsyncBaseTransport | None = None,
) -> dict[str, Any]:
    """按需汇总箱庭库（quotas + quota_runs.snapshot）与 WSL T3 调度池，生成统一额度视图。"""
    q_rows = [dict(r) for r in await conn.fetch("SELECT * FROM quotas ORDER BY archived, service, name, id")]
    has_snap_col = bool(await conn.fetchval(
        """SELECT EXISTS (
             SELECT 1 FROM information_schema.columns
             WHERE table_schema = 'public' AND table_name = 'quota_runs' AND column_name = 'snapshot'
           )"""
    ))
    run_sql = (
        "SELECT source, collected_at, ok, error, items, via, snapshot FROM quota_runs"
        if has_snap_col
        else "SELECT source, collected_at, ok, error, items, via, NULL::jsonb AS snapshot FROM quota_runs"
    )
    runs: dict[str, dict[str, Any]] = {}
    for r in await conn.fetch(run_sql):
        snap = r["snapshot"]
        if isinstance(snap, str):
            try:
                snap = json.loads(snap)
            except ValueError:
                snap = None
        runs[str(r["source"])] = {
            "collected_at": r["collected_at"].isoformat() if r["collected_at"] else None,
            "ok": bool(r["ok"]),
            "error": str(r["error"] or ""),
            "items": int(r["items"] or 0),
            "via": str(r["via"] or ""),
            "snapshot": snap if isinstance(snap, dict) else None,
        }

    t3_configured = bool((t3_url or "").strip() and (t3_token or "").strip()) or (t3_overview is not None)
    t3_err = ""
    eff_t3 = t3_overview
    if eff_t3 is None and t3_configured:
        eff_t3, t3_err = await fetch_t3_overview(t3_url, t3_token, transport=transport)
    if eff_t3 is None:
        relay = runs.get("t3_pool") or {}
        relay_snap = relay.get("snapshot") if isinstance(relay.get("snapshot"), dict) else None
        relay_col = _parse_iso(relay.get("collected_at"))
        ref_now = now_dt or datetime.now(timezone.utc)
        if relay.get("ok") and isinstance(relay_snap, dict) and isinstance(relay_snap.get("pool"), dict) and relay_col:
            age_s = max(0.0, (ref_now - relay_col).total_seconds())
            if age_s <= 1800:
                eff_t3 = {
                    "sampled_at": relay_col.isoformat(),
                    "pool": relay_snap["pool"],
                }
                t3_configured = True
                t3_err = ""
            elif not t3_err:
                t3_err = f"HG 中转 T3 调度池已停更（{int(age_s // 60)} 分钟前）"

    return reconcile_quota_view(
        quota_rows=q_rows,
        runs=runs,
        t3_overview=eff_t3,
        t3_configured=t3_configured,
        t3_error=t3_err,
        now_dt=now_dt,
        tz_name=tz_name,
        provider_filter=provider_filter,
        include_stale=include_stale,
        include_metering=include_metering,
    )


def compact_unified_view(view: dict[str, Any]) -> dict[str, Any]:
    """给小夏按需查用的紧凑版：保留全部对账结论、采样/重置时间、来源健康与断源原因，控制在 MCP 内联阈值内防截断。"""
    def _slim_bucket(b: dict[str, Any]) -> dict[str, Any]:
        out: dict[str, Any] = {
            "window": b["window"],
            "status": b["status"],
            "remaining": b.get("remaining"),
        }
        if b.get("unit"):
            out["unit"] = b["unit"]
        if b.get("total") is not None and b.get("unit") != "%":
            out["total"] = b["total"]
        if b.get("display"):
            out["display"] = b["display"]
        if b.get("resets_at"):
            out["resets_at"] = b["resets_at"]
        if b.get("observed_at"):
            out["observed_at"] = b["observed_at"]
        if b.get("primary_source"):
            out["source"] = b["primary_source"]
        if b.get("reconciliation") and b["reconciliation"] != "single_source":
            out["reconciliation"] = b["reconciliation"]
        if b.get("reconciliation_note"):
            out["note"] = b["reconciliation_note"]
        if b.get("unavailable_reason"):
            out["reason"] = b["unavailable_reason"]
        obs = b.get("observations") or []
        if len(obs) >= 2:
            out["sources_seen"] = [
                {
                    k: o[k]
                    for k in ("source", "usable", "status", "remaining", "observed_at", "reason")
                    if o.get(k) not in (None, "") or k in ("source", "usable")
                }
                for o in obs
            ]
        return out

    slim_accounts = []
    for a in view.get("upstream_quotas") or []:
        sa: dict[str, Any] = {
            "provider": a["provider"],
            "account": a["account_label"],
            "account_key": a["account_key"],
            "sources": a["sources"],
        }
        if a.get("plan"):
            sa["plan"] = a["plan"]
        if a.get("match_confidence") and a["match_confidence"] not in ("exact_fp", "single_source"):
            sa["match"] = a["match_confidence"]
        if a.get("reconciliation_note"):
            sa["note"] = a["reconciliation_note"]
        sa["windows"] = [_slim_bucket(w) for w in (a.get("windows") or [])]
        if a.get("balances"):
            sa["balances"] = [_slim_bucket(b) for b in a["balances"]]
        slim_accounts.append(sa)

    slim_sources = {
        k: {
            sk: sv for sk, sv in v.items()
            if sk in ("state", "ok", "collected_at", "age_label", "items", "reason") and (sv not in ("", None) or sk in ("state", "ok"))
        }
        for k, v in (view.get("sources") or {}).items()
    }

    return {
        "schema_version": view.get("schema_version"),
        "sampled_at": view.get("sampled_at"),
        "semantics": view.get("semantics"),
        "sources": slim_sources,
        "upstream_quotas": slim_accounts,
        **({"ai_resources": view["ai_resources"]} if "ai_resources" in view else {}),
        "dispatch_pool": view.get("dispatch_pool"),
        **({"local_metering": view["local_metering"]} if "local_metering" in view else {}),
        "gaps": view.get("gaps") or [],
        "more": "紧凑版已按账号与窗口对账；传 detail=true 查看完整原始观测、extras 与历史过期项。",
    }


@http_core.api("read")
async def api_quotas_unified(request: Request, who: Principal) -> Response:
    """统一额度只读对账接口：合并 HG、Cockpit Tools、Magpie、箱庭额度表与 WSL T3 调度池。"""
    q = request.query_params
    provider = str(q.get("provider") or "").strip()
    include_stale = q.get("include_stale") in ("1", "true", "yes")
    include_metering = q.get("include_metering") not in ("0", "false", "no")
    detail = q.get("detail") in ("1", "true", "yes")
    s_cfg = http_core.state.settings
    t3_tok = s_cfg.t3_token.get_secret_value() if hasattr(s_cfg.t3_token, "get_secret_value") else str(s_cfg.t3_token or "")
    async with http_core.state.pool.acquire() as conn:
        view = await build_unified_quota_view(
            conn,
            now_dt=clock.now(),
            tz_name=s_cfg.timezone,
            t3_url=str(s_cfg.t3_url or ""),
            t3_token=t3_tok,
            provider_filter=provider,
            include_stale=include_stale or detail,
            include_metering=include_metering,
        )
    out = view if detail else compact_unified_view(view)
    await http_core.audit(who, "quotas_unified", {"provider": provider, "detail": detail}, {"accounts": len(out["upstream_quotas"])})
    return http_core._json(200, out)


def resource_accounts(view, compact):
    """复用调度池已有的账号别名，不把 T3 的实例名当成 Kettu 账号。"""
    links = list(_load_t3_quota_links().values())
    accounts = []
    for account, raw in zip(compact["upstream_quotas"], view["upstream_quotas"], strict=True):
        aliases = sorted({link["alias"].casefold() for link in links
                          if link["provider"] == raw["provider"] and link["account_fp"]
                          and link["account_fp"] == raw["account_fp"] and link["alias"]})
        accounts.append(dict(account, aliases=aliases))
    return accounts


async def _resource_board(st, *, summary=False):
    async with st.pool.acquire() as conn:
        view = await build_unified_quota_view(conn, now_dt=clock.now(), tz_name=st.settings.timezone,
                                              include_stale=True, include_metering=False)
        return await ai_resources.board(conn, resource_accounts(view, compact_unified_view(view)),
                                        summary=summary, st=st)


async def shadow_advice(st, *, work=None):
    """Before dispatch, outside the reservation transaction. No live probes or model calls."""
    record = dict(version=2, sampled_at=clock.now().isoformat(), effort="日常", work=work,
                  environment="kettu-studio")
    try:
        async with asyncio.timeout(0.5):
            board = await _resource_board(st, summary=True)
            if not board["kettu_online"]:
                return dict(record, status="inventory_unavailable")
            # Direct launches lack a work label. Freeze alternatives, never guess from the prompt.
            picks = board["suggestions"]
            if work:
                picks = {work: picks[work]}
            result = dict(record, status="observed" if any(picks.values()) else "no_candidate",
                          workshop_at=board["kettu_sampled_at"], suggestions=picks)
            if work:
                result["available"] = board["available"][work]
                result["quota_gaps"] = board["quota_gaps"]
            # Never let malformed device data break watch or audit serialization.
            if len(json.dumps(result, allow_nan=False)) > 8192:
                return dict(record, status="unavailable")
            return result
    except TimeoutError:
        return dict(record, status="timeout")
    except Exception:
        return dict(record, status="unavailable")


@http_core.api("read", owner_only=True)
async def resource_board(request, who):
    if who.is_viewer:
        return http_core._json(403, {"error": "forbidden"})
    return http_core._json(200, await _resource_board(http_core.state))


def hands_quota_row(item: dict[str, Any], runs: dict[str, Any], now_utc: datetime) -> dict[str, Any]:
    """hands_status 展示单条额度：自动采集源超过 SOURCE_STALE_SEC 或上次失败时，不把过期缓存标为 ok。"""
    row = {
        k: item[k]
        for k in ("name", "remaining", "total", "unit", "resets_on", "status", "checked_at")
        if item.get(k) not in (None, "")
    }
    src = str(item.get("auto_source") or "").strip() if item.get("auto") else ""
    stale_sec = SOURCE_STALE_SEC.get(src) if src else None
    if not stale_sec:
        return row
    run = runs.get(src) if isinstance(runs, dict) else None
    if not isinstance(run, dict) or not run.get("ok"):
        row["status"] = "sync_error"
        row["remaining"] = None
        row["stale"] = True
        return row
    col_at = _parse_iso(run.get("collected_at"))
    if col_at is None or (now_utc - col_at).total_seconds() > stale_sec:
        row["status"] = "stale"
        row["remaining"] = None
        row["stale"] = True
    return row


def routes() -> list[Route]:
    return [Route("/api/quotas/unified", api_quotas_unified),
            Route("/api/ai-resources", resource_board),
            Route("/api/ai-resources/review", ai_resources.review, methods=["POST"]),
            Route("/api/ai-resources/letter", ai_resources.letter, methods=["POST"]),
            Route("/api/ai-resources/letter", ai_resources.receipt, methods=["GET"])]
