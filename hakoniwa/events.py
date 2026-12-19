"""统一事件进料口（2026-11-08）。

设计：
- 任何来源先 `ingest` 进 events 表：按 (source, external_id) 或 (source, 内容哈希) 去重，正文封存。
- 调度器 `route_pending` 把 status=new 的事件按 RULES 落到业务表：能确定性落库的直接落（交易、健康样本、到访、年轮偏好进笔记），
  要模型理解的交给管家 intake，落不进规则的进收件箱（status=inbox，「今天」页显示）。
- 落完按 urgency 走 notify：urgent 推手机 + 中台，normal 推手机，quiet 只进收件箱和实时流。
- 调度器靠 Postgres NOTIFY（alife_events 通道，events 表触发器）醒来，兜底每 30 秒扫一遍。
- 年轮是第一个源：`run_nenrin_feed` 订阅年轮的 /v1/changes/stream，收到信号就按游标拉 /v1/changes；没有流就每分钟拉一次。
  第一次跑只把游标推到末尾，不把历史全灌进来。
  年轮变更流全仓库只有这一个消费者、这一份游标（2026-11-15 规范 4）：拉到的每一页在同一个事务里先交给
  follow.take_changes（年轮待办跟进），再进事件表，最后存游标。

加一个源 = 调用方往 POST /api/ingest 送事件 + 这里加一条 @rule。来源名、类型用小写字母、数字、点、下划线、连字符。
"""

from __future__ import annotations

import base64
import hashlib
import json
import logging
import re
import time
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from typing import Any, AsyncIterator, Awaitable, Callable
from zoneinfo import ZoneInfo

import anyio
import asyncpg
import httpx

from . import apns, attention, backfill, clock, cluster_epoch, connectors, daylog, domains, github_hook, heart, jimoty, life_outing, life_state, machine_metrics, notify, photos, quotas, screen_time, task_events
from .config import Settings
from .db import heartbeat
from .nenrin import NenrinClient, NenrinError
from .seal import Sealer

log = logging.getLogger("hakoniwa.events")
NAME_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{0,39}$")
URGENCIES = ("urgent", "normal", "quiet")
MAX_PAYLOAD = 64 * 1024
SWEEP_SECONDS = 30.0
CURSOR_KEY = "cursor.nenrin_changes"
FOLLOW_CURSOR_KEY = "nenrin.changes_cursor"   # follow 以前自己存的那份游标；第一次拉时并进 CURSOR_KEY，原值改名留底
RESET_BACKUP_KEY = CURSOR_KEY + ".legacy_backup"
PROFILE_PROJECT = "用户画像与偏好"    # 和 brain.tools.SHARE_PROJECT 一致：别的 agent 写进去的，进管家笔记
GOALS_PROJECT = "学习和目标"          # goal_sync.PROJECT：人生自己同步目标用的项目


@dataclass
class Env:
    pool: asyncpg.Pool
    sealer: Sealer
    settings: Settings
    nenrin: NenrinClient | None = None
    brain: Any = None
    loop: Any = None
    today_fn: Callable[[], date] = clock.today
    pinned_epoch: int | None = None


async def _epoch_active(env: Env, conn: asyncpg.Connection | None = None) -> bool:
    """核对当前主节点代际号、node_id 主权与只读/备库状态；一旦落后于新主或处于只读/备库态立即停止路由与变更流消费。"""
    cfg = getattr(env, "settings", None)
    if cluster_epoch.is_read_only_config(cfg):
        return False
    pinned = cluster_epoch.resolve_pinned_epoch(env)
    nid = cluster_epoch.resolve_node_id(env)
    if pinned is None and not nid:
        return True
    if conn is not None:
        active = await cluster_epoch.is_writer_active(conn, pinned, node_id=nid)
    else:
        async with env.pool.acquire() as c:
            active = await cluster_epoch.is_writer_active(c, pinned, node_id=nid)
    if not active:
        log.warning("events fenced by stale_epoch (pinned=%s, node_id=%s); skipping execution", pinned, nid)
    return active


@dataclass
class Outcome:
    status: str                      # routed / inbox / ignored
    routed_to: str = ""
    note: str = ""
    title: str | None = None         # 覆盖事件标题（推送和收件箱用）
    urgency: str | None = None       # 覆盖紧急程度
    body: str | None = None          # 推送的正文：这件事具体是什么。不给就只推标题
    reconcile: dict[str, Any] | None = None   # 外部年轮变化静默核销在挂待定/心事的参数（不进收件箱、不推送）


Rule = Callable[[Env, asyncpg.Connection, dict[str, Any]], Awaitable[Outcome]]
RULES: dict[tuple[str, str], Rule] = {}


def rule(source: str, kind: str = "*") -> Callable[[Rule], Rule]:
    def deco(fn: Rule) -> Rule:
        RULES[(source, kind)] = fn
        return fn
    return deco


def digest(payload: dict[str, Any]) -> str:
    return hashlib.sha256(json.dumps(payload, ensure_ascii=False, sort_keys=True, default=str).encode()).hexdigest()[:32]


def parse_when(raw: Any) -> datetime:
    if isinstance(raw, datetime):
        return raw if raw.tzinfo else raw.replace(tzinfo=timezone.utc)
    if isinstance(raw, (int, float)):
        return datetime.fromtimestamp(raw, tz=timezone.utc)
    if isinstance(raw, str) and raw.strip():
        try:
            d = datetime.fromisoformat(raw.strip().replace("Z", "+00:00"))
            return d if d.tzinfo else d.replace(tzinfo=timezone.utc)
        except ValueError:
            pass
    return datetime.now(timezone.utc)


# ---------- 进料 ----------

_SENSITIVE_DETAIL_RE = re.compile(
    r"(password|密码|passkey|private\s*browsing|incognito|无痕|隐私模式|网银|验证码|1password|bitwarden|keychain\s*access|钥匙串访问|(?:api|secret)[_-]?key\s*=)",
    re.I,
)


def _sanitize_activity_detail(val: Any) -> dict[str, Any]:
    """细粒度电脑活动摘要：白名单保留窗口主题 Top 15 与网页域名 Top 12，二次拦截敏感词。"""
    src = val if isinstance(val, dict) else {}
    out: dict[str, Any] = {
        k: str(src[k])[:64] for k in ("host", "window_start", "window_end") if src.get(k) is not None
    }
    wins = []
    for w in (src.get("windows") or [])[:15] if isinstance(src.get("windows"), list) else []:
        if not isinstance(w, dict):
            continue
        app = str(w.get("app") or "").strip()[:60]
        label = str(w.get("label") or "").strip()[:96]
        try:
            sec = int(w.get("seconds") or 0)
        except (TypeError, ValueError):
            continue
        if app and label and sec > 0 and not _SENSITIVE_DETAIL_RE.search(app) and not _SENSITIVE_DETAIL_RE.search(label):
            wins.append({"app": app, "label": label, "seconds": sec})
    doms = []
    for d in (src.get("web_domains") or [])[:12] if isinstance(src.get("web_domains"), list) else []:
        if not isinstance(d, dict):
            continue
        domain = str(d.get("domain") or "").strip().lower()[:80]
        label = str(d.get("label") or "").strip()[:96]
        try:
            sec = int(d.get("seconds") or 0)
        except (TypeError, ValueError):
            continue
        if domain and sec > 0 and not _SENSITIVE_DETAIL_RE.search(domain) and not _SENSITIVE_DETAIL_RE.search(label):
            doms.append({"domain": domain, "label": label, "seconds": sec})
    out["windows"] = wins
    out["web_domains"] = doms
    return out


def _sanitize_git_commits(val: Any) -> dict[str, Any]:
    """本机 Git 当日提交摘要：只留仓库名、短 SHA、提交时间与标题。"""
    src = val if isinstance(val, dict) else {}
    commits = []
    for c in (src.get("commits") or [])[:50] if isinstance(src.get("commits"), list) else []:
        if not isinstance(c, dict):
            continue
        repo = str(c.get("repo") or "").strip()[:80]
        sha = str(c.get("sha") or "").strip()[:16]
        at = str(c.get("at") or "").strip()[:40]
        subj = str(c.get("subject") or "").strip()[:140]
        if repo and sha and subj:
            commits.append({"repo": repo, "sha": sha, "at": at, "subject": subj})
    return {"host": str(src.get("host") or "")[:64], "commits": commits}


def _sanitize_activitywatch(val: Any) -> Any:
    """ActivityWatch 隐私防御：递归剥离任何误带的窗口 title 与浏览器 url 字段，仅保留应用名与时长。"""
    if isinstance(val, dict):
        return {k: _sanitize_activitywatch(v) for k, v in val.items() if str(k).lower() not in ("title", "url")}
    if isinstance(val, list):
        return [_sanitize_activitywatch(x) for x in val]
    return val


_SCREENTIME_KEYS = ("host", "device", "model", "via", "window_start", "window_end", "active_seconds")


def _sanitize_screentime(val: Any) -> dict[str, Any]:
    """手机屏幕使用的小时摘要只留这几样：哪台设备、哪个小时、一共多久、每个 App 多久。别的键一律丢掉。"""
    src = val if isinstance(val, dict) else {}
    out: dict[str, Any] = {k: src[k] for k in _SCREENTIME_KEYS if k in src}
    apps = []
    for a in (src.get("apps") or [])[:20] if isinstance(src.get("apps"), list) else []:
        if not isinstance(a, dict):
            continue
        try:
            sec = int(a.get("seconds") or 0)
        except (TypeError, ValueError):
            continue
        if sec > 0 and a.get("app"):
            apps.append({"app": str(a["app"])[:60], "bundle": str(a.get("bundle") or "")[:120], "seconds": sec})
    out["apps"] = apps
    return out


def _sanitize_app_switch(val: Any) -> dict[str, Any]:
    """手机实时报的 App 切换只留三样：哪个 App、打开还是关闭（或锁屏）、什么时候。"""
    src = val if isinstance(val, dict) else {}
    event = str(src.get("event") or "")
    return {"app": str(src.get("app") or "").strip()[:120], "event": event if event in ("opened", "closed", "locked") else "",
            "at": str(src.get("at") or "")[:40]}


def _sanitize_phone_apps(val: Any) -> dict[str, Any]:
    """手机上装着的 App：只留「包名 → 名字」，最多 800 个。"""
    apps = (val if isinstance(val, dict) else {}).get("apps")
    out: dict[str, str] = {}
    if isinstance(apps, dict):
        for bundle, name in list(apps.items())[:800]:
            if isinstance(bundle, str) and isinstance(name, str) and bundle.strip() and name.strip():
                out[bundle.strip()[:120]] = name.strip()[:60]
    return {"apps": out}


async def ingest(conn: asyncpg.Connection, sealer: Sealer, *, source: str, kind: str, payload: dict[str, Any], actor: str,
                 external_id: str | None = None, occurred_at: Any = None, title: str = "", urgency: str = "normal") -> dict[str, Any]:
    """收一条事件。同一来源同一编号（或同样内容）再送返回原来的 id，created=False。"""
    if not NAME_RE.match(source or "") or not NAME_RE.match(kind or ""):
        raise domains.Invalid("source 和 kind 用小写字母、数字、点、下划线、连字符，最长 40")
    if not isinstance(payload, dict):
        raise domains.Invalid("payload 要是一个对象")
    if source == "mac-collector" and kind == "activitywatch":
        payload = _sanitize_activitywatch(payload)
        urgency = "quiet"
    elif source == "mac-collector" and kind == "activity.detail":
        payload = _sanitize_activity_detail(payload)
        urgency = "quiet"
    elif source == "mac-collector" and kind == "git.commits":
        payload = _sanitize_git_commits(payload)
        urgency = "quiet"
    elif source == "mac-collector" and kind == "screentime":
        payload = _sanitize_screentime(payload)
        urgency = "quiet"
    elif source == "mac-collector" and kind == "phone_apps":
        payload = _sanitize_phone_apps(payload)
        urgency = "quiet"
    elif source == "iphone" and kind == "app_switch":
        payload = _sanitize_app_switch(payload)
        urgency = "quiet"
    elif source == "iphone" and kind in (
        "battery_state", "audio_route", "motion_activity", "device_state",
        "photos", "network_state", "calendar_events", "reminders",
        "geofence_transition", "photo_ocr", "watch_bookmark",
    ):
        urgency = "quiet"
    elif source in ("shortcuts", "shortcut") and kind == "reading":
        urgency = "quiet"
    elif source in ("books", "music", "cinema", "gallery"):
        urgency = "quiet"
    if urgency not in URGENCIES:
        raise domains.Invalid(f"urgency 只能是 {', '.join(URGENCIES)}")
    raw = json.dumps(payload, ensure_ascii=False, default=str)
    if len(raw.encode()) > MAX_PAYLOAD:
        raise domains.Invalid("payload 超过 64KB")
    ext = str(external_id)[:200] if external_id not in (None, "") else None
    occ = parse_when(occurred_at)
    row = await conn.fetchrow(
        """INSERT INTO events(source, kind, external_id, hash, occurred_at, actor, title, payload, urgency)
           VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9) ON CONFLICT DO NOTHING RETURNING id""",
        source, kind, ext, digest(payload), occ, actor[:80], sealer.seal(title[:200]) if title else "", sealer.seal(raw), urgency)
    if row:
        if source == "mac-collector" and kind in (screen_time.MAC, screen_time.SYNCED_KIND):
            await screen_time.maybe_upsert_hourly_on_ingest(
                conn, sealer, kind=kind, payload=payload, occurred_at=occ, event_id=int(row["id"]),
            )
        return {"id": row["id"], "created": True}
    if ext is not None:
        old = await conn.fetchval("SELECT id FROM events WHERE source=$1 AND external_id=$2", source, ext)
    else:
        old = await conn.fetchval("SELECT id FROM events WHERE source=$1 AND external_id IS NULL AND hash=$2", source, digest(payload))
    return {"id": old, "created": False}


def _open(sealer: Sealer, r: asyncpg.Record) -> dict[str, Any]:
    ev = dict(r)
    ev["payload"] = json.loads(sealer.open(r["payload"])) if r["payload"] else {}
    ev["title"] = sealer.open(r["title"]) if r["title"] else ""
    return ev


def _public(ev: dict[str, Any], with_payload: bool) -> dict[str, Any]:
    out = {k: ev[k] for k in ("id", "source", "kind", "external_id", "status", "routed_to", "note", "urgency", "actor")}
    out["occurred_at"] = ev["occurred_at"].isoformat()
    out["received_at"] = ev["received_at"].isoformat()
    out["routed_at"] = ev["routed_at"].isoformat() if ev.get("routed_at") else None
    out["title"] = ev.get("title", "") if with_payload else ""
    if with_payload:
        out["payload"] = ev.get("payload", {})
    return out


# ---------- 规则 ----------

def _brief(text: str, n: int = 160) -> str:
    """推送正文：压成一行，太长截断。"""
    s = " ".join(str(text or "").split())
    return s if len(s) <= n else s[: n - 1] + "…"


def _text(v: Any, n: int = 200) -> str:
    return str(v or "").strip()[:n]


@rule("nenrin")
async def _nenrin(env: Env, conn: asyncpg.Connection, ev: dict[str, Any]) -> Outcome:
    """年轮变更：箱庭自身与虹夏本机（nijika-home）写的直接跳过防回流；关闭和到期不打扰；
    待办进收件箱（提到用户的算 normal 缓冲）；用户画像不再反向抄镜像笔记（直接读年轮身份层）；
    目标项目的决定进收件箱；其余决定、约束、失败经验和验证、背景只记不显（2026-11-16 起，用户同意）。
    外部新写入的 decision / verified 或关闭的 next 会静默触发对箱庭在挂「等你定」与「心事」的单向核销对账。"""
    p = ev["payload"]
    f = p.get("fact") or {}
    change_kind = str(p.get("kind") or "")
    cat, project, text = f.get("category"), f.get("project", ""), _text(f.get("text"), 900)
    self_clients = {env.settings.nenrin_client_name, "nijika-home"}
    if change_kind == "closed" and cat == "next":
        return Outcome("ignored", note=f"年轮 {change_kind}", reconcile={
            "fact_id": f.get("id"), "project": project, "category": str(cat or "next"), "text": text, "change_kind": "closed",
        })
    if change_kind != "created":
        return Outcome("ignored", note=f"年轮 {change_kind}")
    if f.get("created_by") in self_clients:
        return Outcome("ignored", note="箱庭/虹夏自己写的")
    title = f"年轮 · {project} · {cat}"
    reconcile = (
        {"fact_id": f.get("id"), "project": project, "category": str(cat), "text": text, "change_kind": "created"}
        if cat in ("decision", "verified")
        else None
    )
    if project == PROFILE_PROJECT:
        # 2026-11-26 记忆架构治本（阶段 1）：不再把年轮画像反向抄成 butler_notes(nenrin:*) 镜像，
        # 消除双份副本与思考层双灌；虹夏上下文直接按需读取年轮身份层。
        return Outcome("ignored", note="年轮画像事实：直读年轮身份层，不再抄镜像笔记", title=title, urgency="quiet", reconcile=reconcile)
    if cat == "next":
        # 只有明写了「待用户」的才进入 30 分钟静默缓冲并交给虹夏；其余年轮待办静默留存不打扰。
        # 2026-11-26：不再 0 秒标 urgent 惊动手机/QQ——在电脑会话当场定完并关掉的，30 分钟内自动消音不重问。
        at = text.find("待用户")
        return Outcome("inbox", title=f"年轮待办 · {project}", urgency="normal" if at >= 0 else "quiet", note="要人处理的待办",
                       body=_brief(text[at:] if at >= 0 else text))
    if project == GOALS_PROJECT and cat == "decision":
        return Outcome("inbox", title=f"目标相关决定 · {project}", urgency="normal", reconcile=reconcile)
    if cat in ("decision", "constraint", "failure"):
        # 2026-11-16 用户同意（原话「可以归档」，规则是「别的 agent 写进年轮的决定、约束、失败经验……以后这类不再进收件箱」）：
        # 年轮里都在，只记不显。以前静静进收件箱，压了五百多条没人看
        return Outcome("ignored", note=f"年轮的{ {'decision': '决定', 'constraint': '约束', 'failure': '失败经验'}[cat] }：只记不显", title=title, urgency="quiet", reconcile=reconcile)
    return Outcome("ignored", note=f"{cat} 只记不显", title=title, reconcile=reconcile)


@rule("hakoniwa", "nenrin.reset")
async def _nenrin_reset(env: Env, conn: asyncpg.Connection, ev: dict[str, Any]) -> Outcome:
    """年轮变更流要求重置游标（年轮升级了游标格式）：旧游标已备份、照常往下收。进收件箱让人知道，不推送。"""
    return Outcome("inbox", note="年轮变更流游标重置：旧游标已备份，继续接收", urgency="quiet", body=_brief(ev["payload"].get("note", "")))


@rule("shortcut", "note")
async def _shortcut_note(env: Env, conn: asyncpg.Connection, ev: dict[str, Any]) -> Outcome:
    """手机随口记的一句（语音、分享菜单）：交给管家一句话录入。"""
    text = _text(ev["payload"].get("text"), 4000)
    url = _text(ev["payload"].get("url"), 500)
    if url:
        text = f"{text}\n{url}".strip()
    if not text:
        return Outcome("ignored", note="空的")
    # 计划阶段 5.3：进整页对话那一份（新开一段），列表里看得到、能接着聊；箱庭正在重启时才走老的一句话录入
    from . import plain_chat
    try:
        got = await plain_chat.note_from_shortcut(text)
    except Exception:  # noqa: BLE001
        log.warning("随口记进对话没成，改走一句话录入", exc_info=True)
        got = None
    if got is not None:
        return Outcome("routed", routed_to=f"chat_thread:{got[0]}", title=text[:80], urgency="quiet")
    if env.brain is None:
        return Outcome("inbox", title=text[:80], note="管家不在，先放收件箱")
    run_id = await env.brain.start("intake", "shortcut", text)
    return Outcome("routed", routed_to=f"butler_run:{run_id}", title=text[:80], urgency="quiet")


@rule("shortcut", "visit")
async def _shortcut_visit(env: Env, conn: asyncpg.Connection, ev: dict[str, Any]) -> Outcome:
    """到家、离家、到公司：进当天的到访记录（按用户时区归日；离开时复用未关闭到达记录，绝不覆写到达时刻）。"""
    p = ev["payload"]
    tz = ZoneInfo(env.settings.timezone)
    when_loc = parse_when(p.get("at") or ev["occurred_at"]).astimezone(tz)
    place = _text(p.get("place"), 80)
    leaving = str(p.get("event") or "").lower() in ("leave", "left", "departed", "离开")
    cid = f"shortcut:{place}:{when_loc.strftime('%Y-%m-%dT%H:%M')}"
    arrived_iso = when_loc.isoformat()
    on_day = when_loc.date().isoformat()
    if leaving:
        if p.get("arrived_at"):
            arr_loc = parse_when(p.get("arrived_at")).astimezone(tz)
            arrived_iso = arr_loc.isoformat()
            on_day = arr_loc.date().isoformat()
            cid = f"shortcut:{place}:{arr_loc.strftime('%Y-%m-%dT%H:%M')}"
        else:
            # 查找最近 24 小时内同名未离开的到访记录，避免离开事件覆写 arrived_at 成 0 秒停留
            open_rows = await conn.fetch(
                """SELECT client_id, arrived_at, on_date, name FROM place_visits
                   WHERE departed_at IS NULL AND arrived_at >= $1 AND arrived_at <= $2
                   ORDER BY arrived_at DESC LIMIT 20""",
                when_loc - timedelta(hours=24),
                when_loc,
            )
            matched = next((r for r in open_rows if (env.sealer.open(r["name"]) if r["name"] else "") == place), None)
            if matched is not None:
                cid = str(matched["client_id"])
                arrived_iso = matched["arrived_at"].astimezone(tz).isoformat()
                on_day = matched["on_date"].isoformat()
    visit = {
        "id": cid,
        "on_date": on_day,
        "arrived_at": arrived_iso,
        "departed_at": when_loc.isoformat() if leaving else None,
        "name": place,
        "area": _text(p.get("area"), 80),
    }
    out = await daylog.ingest(conn, env.sealer, {"visits": [visit]}, ev["actor"])
    return Outcome("routed", routed_to="place_visits", note=json.dumps(out, ensure_ascii=False), title=f"{'离开' if leaving else '到达'} {visit['name']}", urgency="quiet")


@rule("wallet", "transaction")
async def _wallet(env: Env, conn: asyncpg.Connection, ev: dict[str, Any]) -> Outcome:
    """Apple Pay / Wallet 交易统一收口至 connectors.ingest_apple_pay，按用户时区记账并去重。"""
    p = dict(ev.get("payload") or {})
    tz = ZoneInfo(env.settings.timezone)
    when_loc = parse_when(p.get("at") or p.get("occurred_at") or ev["occurred_at"]).astimezone(tz)
    p.setdefault("occurred_at", when_loc.isoformat())
    if not p.get("ext_id") and ev.get("external_id"):
        p["ext_id"] = str(ev["external_id"])[:80]
    out = await connectors.ingest_apple_pay(conn, env.sealer, p, ev["actor"], when_loc)
    if out.get("imported", 0) == 0 and out.get("taps", 0) == 0:
        return Outcome("ignored", note=json.dumps(out, ensure_ascii=False), urgency="quiet")
    merchant = _text(p.get("merchant") or p.get("card"), 80) or "Apple Pay"
    return Outcome("routed", routed_to="transactions:apple-pay", note=json.dumps(out, ensure_ascii=False), title=f"{merchant} {p.get('amount') or ''}".strip(), urgency="quiet")


@rule("health", "samples")
async def _health(env: Env, conn: asyncpg.Connection, ev: dict[str, Any]) -> Outcome:
    out = await connectors.ingest_apple_health(conn, env.sealer, ev["payload"], ev["actor"], env.today_fn())
    return Outcome("routed", routed_to="health_samples", note=json.dumps(out, ensure_ascii=False), urgency="quiet")


@rule("hg", "quota")
async def _hg_quota(env: Env, conn: asyncpg.Connection, ev: dict[str, Any]) -> Outcome:
    """Mac mini 每 5 分钟推来的「HG 管理台额度页现在显示的条目」（deploy/mac/hg-quota-push.py）：照抄进 quotas 表，
    HG 这次没再报的由 quotas.ingest 标成「没再看到」。带 error 的是 HG 那边这次没采到，只记一笔失败，数不动。静默，不进收件箱、不推送。"""
    batch = quotas.hg_batch(ev["payload"], env.settings.timezone, ev["occurred_at"])
    out = await quotas.ingest(conn, batch)
    if batch.get("error"):
        return Outcome("routed", routed_to="quota_runs", note=f"这次没采到：{batch['error']}", urgency="quiet")
    hidden = ev["payload"].get("hidden")
    return Outcome("routed", routed_to="quotas", note=json.dumps(out | {"hidden": hidden}, ensure_ascii=False), urgency="quiet")


@rule("cockpit", "quota")
@rule("magpie", "quota")
@rule("t3_pool", "quota")
async def _telemetry_quota(env: Env, conn: asyncpg.Connection, ev: dict[str, Any]) -> Outcome:
    """MacBook 端侧只读推送的 Cockpit Tools / Magpie 额度与本地计量快照：静默入 quota_runs.snapshot，供按需统一视图对账，不进收件箱、不进日历、不推送。"""
    src = str(ev["source"])
    out = await quotas.store_telemetry_snapshot(conn, src, ev["payload"], ev["occurred_at"])
    if not out.get("ok"):
        return Outcome("routed", routed_to="quota_runs", note=f"{src} 这次没采到：{out.get('error') or ''}", urgency="quiet")
    return Outcome("routed", routed_to="quota_runs", note=json.dumps(out, ensure_ascii=False), urgency="quiet")


@rule("machine", "metrics")
async def _machine_metrics(env: Env, conn: asyncpg.Connection, ev: dict[str, Any]) -> Outcome:
    """常驻节点（如 Mac mini 的 launchd）推来的真实机器瞬时负载样本，直接落入 machine_samples，不依赖 MacBook 开盖。"""
    raw = ev["payload"]
    batches = raw.get("batches") if isinstance(raw, dict) else None
    if not isinstance(batches, list) or not batches:
        return Outcome("ignored", note="缺少有效机器样本 batches", urgency="quiet")
    out = await machine_metrics.ingest_samples(conn, [b for b in batches if isinstance(b, dict)])
    return Outcome("routed", routed_to="machine_samples", note=json.dumps(out, ensure_ascii=False), urgency="quiet")


@rule("daylog")
async def _daylog(env: Env, conn: asyncpg.Connection, ev: dict[str, Any]) -> Outcome:
    out = await daylog.ingest(conn, env.sealer, ev["payload"], ev["actor"])
    return Outcome("routed", routed_to="day_log", note=json.dumps(out, ensure_ascii=False), urgency="quiet")


@rule("mac", "obsidian.changed")
async def _obsidian_changed(env: Env, conn: asyncpg.Connection, ev: dict[str, Any]) -> Outcome:
    """Mac 采集器推来的 Obsidian 文件（新建或改了）：进回填暂存表，日记和随笔直写 journal；正文没变就跳过。模型抽取仍由命令行批量跑。"""
    p = ev["payload"]
    rel = str(p.get("path") or "").strip("/")
    raw = p.get("content")
    if not rel or not rel.endswith(".md") or not isinstance(raw, str):
        return Outcome("failed", note="要 path（库内相对路径，.md）和 content")
    if backfill.obsidian_skipped(tuple(rel.split("/"))):
        return Outcome("ignored", note="跳过的目录", urgency="quiet")
    tz = ZoneInfo(env.settings.timezone)
    born = parse_when(p.get("born") or ev["occurred_at"]).astimezone(tz).date()
    modified = parse_when(p.get("modified") or ev["occurred_at"]).astimezone(tz).date()
    doc = backfill.obsidian_doc(rel, raw, born, modified)
    if doc is None:
        return Outcome("ignored", note="太短或是整理稿", title=rel, urgency="quiet")
    staged = await backfill.stage(conn, env.sealer, [doc])
    applied = await backfill.apply_direct(conn, env.sealer, doc.source, ev["actor"]) if doc.kind in backfill.DIRECT_JOURNAL else {}
    return Outcome("routed", routed_to=f"backfill_docs:{doc.origin}", note=json.dumps({"staged": staged, "applied": applied}, ensure_ascii=False)[:400],
                   title=f"Obsidian · {rel}", urgency="quiet")


@rule("mac", "obsidian.deleted")
async def _obsidian_deleted(env: Env, conn: asyncpg.Connection, ev: dict[str, Any]) -> Outcome:
    """文件没了只做标记，不删任何记录（2026-11-08 事故：采集器读不到库时把全部文件报成删了，服务端跟着删光了回填的日记和抽出的人、经历、结论）。
    真要清理，人在命令行跑 hakoniwa backfill scan obsidian <库> --prune。"""
    rel = str(ev["payload"].get("path") or "").strip("/")
    n = await conn.execute("""UPDATE backfill_docs SET meta = meta || jsonb_build_object('missing_since', now()::text) WHERE source='obsidian' AND ref=$1""", rel) if rel else "UPDATE 0"
    known = n == "UPDATE 1"
    return Outcome("inbox" if known else "ignored", note="文件在库里消失了，记录保留；确认是真删了再在命令行 prune" if known else "暂存表里没有",
                   title=f"Obsidian 文件消失 · {rel}", urgency="quiet")


@rule("mac", "heartbeat")
async def _mac_heartbeat(env: Env, conn: asyncpg.Connection, ev: dict[str, Any]) -> Outcome:
    return Outcome("ignored", note="采集器心跳", urgency="quiet")


@rule("mac-collector", "activitywatch")
async def _mac_collector_activitywatch(env: Env, conn: asyncpg.Connection, ev: dict[str, Any]) -> Outcome:
    """电脑每小时应用时长摘要（已剥离 title/url）：静默存库供脉搏与虹夏日报汇总，不进收件箱、不推送打扰。"""
    p = _sanitize_activitywatch(ev.get("payload") or {})
    total_sec = p.get("total_active_sec") or p.get("active_seconds") or 0
    return Outcome("routed", routed_to="activitywatch", note=f"active_sec={total_sec}", urgency="quiet")


@rule("mac-collector", "activity.detail")
async def _mac_collector_activity_detail(env: Env, conn: asyncpg.Connection, ev: dict[str, Any]) -> Outcome:
    """电脑每小时窗口主题与网页域名摘要：静默存库供复盘与虹夏了解具体工作内容。"""
    p = _sanitize_activity_detail(ev.get("payload") or {})
    return Outcome("routed", routed_to="activity_detail", note=f"windows={len(p['windows'])} web={len(p['web_domains'])}", urgency="quiet")


@rule("mac-collector", "git.commits")
async def _mac_collector_git_commits(env: Env, conn: asyncpg.Connection, ev: dict[str, Any]) -> Outcome:
    """本机代码仓库提交摘要：静默存库供复盘与虹夏了解当日开发产出。"""
    p = _sanitize_git_commits(ev.get("payload") or {})
    return Outcome("routed", routed_to="git_commits", note=f"commits={len(p['commits'])}", urgency="quiet")


@rule("mac-collector", "screentime")
async def _mac_collector_screentime(env: Env, conn: asyncpg.Connection, ev: dict[str, Any]) -> Outcome:
    """手机每小时每个 App 用了多久（Mac 上的采集器从系统同步过来的记录里读的）：静默存库，不进收件箱、不推送。"""
    p = _sanitize_screentime(ev.get("payload") or {})
    return Outcome("routed", routed_to="screentime", note=f"active_sec={p.get('active_seconds') or 0}", urgency="quiet")


@rule("mac-collector", "phone_apps")
async def _mac_collector_phone_apps(env: Env, conn: asyncpg.Connection, ev: dict[str, Any]) -> Outcome:
    """手机上装着哪些 App（包名和名字，电脑从手机读来的）：只用来把包名显示成名字，静默存库。"""
    return Outcome("routed", routed_to="phone_apps", note=f"apps={len(_sanitize_phone_apps(ev.get('payload') or {})['apps'])}", urgency="quiet")


@rule("iphone", "app_switch")
async def _iphone_app_switch(env: Env, conn: asyncpg.Connection, ev: dict[str, Any]) -> Outcome:
    """手机实时报的 App 切换（箱庭手机应用的动作，由快捷指令自动化调用）：静默存库，不进收件箱、不推送。"""
    p = _sanitize_app_switch(ev.get("payload") or {})
    return Outcome("routed" if p["event"] else "ignored", routed_to="app_switch", note=p["event"] or "认不出的动作", urgency="quiet")


@rule("iphone", "battery_state")
@rule("iphone", "audio_route")
@rule("iphone", "motion_activity")
@rule("iphone", "device_state")
@rule("iphone", "network_state")
@rule("iphone", "geofence_transition")
async def _iphone_device_signal(env: Env, conn: asyncpg.Connection, ev: dict[str, Any]) -> Outcome:
    """手机端上报的充电插拔、耳机连接、运动状态、网络连接与围栏进出信号：静默留存并标脏当天生活态。"""
    tz = ZoneInfo(env.settings.timezone)
    local_day = parse_when(ev.get("occurred_at")).astimezone(tz).date()
    await life_state.mark_dirty(conn, {local_day}, reason=f"iphone:{ev.get('kind') or 'signal'}")
    return Outcome("routed", routed_to=f"iphone:{ev.get('kind') or 'signal'}", urgency="quiet")


@rule("iphone", "calendar_events")
@rule("iphone", "reminders")
async def _iphone_eventkit_snapshot(env: Env, conn: asyncpg.Connection, ev: dict[str, Any]) -> Outcome:
    """原生日历与提醒事项分代快照：按 (installation_id, kind) 收齐完整代才替换，缺块/截断不删旧项。"""
    kind = str(ev.get("kind") or "calendar_events")
    out = await life_outing.ingest_eventkit_snapshot(conn, env.sealer, kind=kind, payload=ev.get("payload") or {})
    # R6 P1-C：完整非截断多片快照生效后，取出全部合并后的 merged_items（从 note 中移除防明文外泄）扫描完整 24h 时间窗，绝不漏掉前片会议
    merged_items = out.pop("merged_items", None) if isinstance(out, dict) else None
    if (
        kind == "calendar_events"
        and isinstance(out, dict)
        and out.get("accepted") is True
        and out.get("complete") is True
        and not bool(out.get("truncated"))
    ):
        items = merged_items if isinstance(merged_items, list) else (ev.get("payload") or {}).get("items")
        if isinstance(items, list):
            now_utc = datetime.now(timezone.utc)
            for item in items:
                if not isinstance(item, dict) or item.get("all_day") or item.get("allDay"):
                    continue
                ev_id = str(item.get("event_id") or item.get("id") or item.get("uid") or "").strip()
                ev_title = str(item.get("title") or item.get("summary") or "").strip()
                raw_start = str(item.get("start_at") or item.get("startAt") or item.get("start") or "").strip()
                attendees = item.get("attendees")
                has_meeting = bool(attendees) or any(k in ev_title for k in ("会议", "面谈", "面试", "评审", "复盘", "Meeting", "Sync"))
                if not (ev_id and ev_title and raw_start and has_meeting):
                    continue
                try:
                    dt_s = parse_when(raw_start).astimezone(timezone.utc)
                    if now_utc <= dt_s <= now_utc + timedelta(hours=24):
                        async with conn.transaction():
                            await task_events.maybe_enqueue_schedule_prep_trigger(
                                conn,
                                env.sealer,
                                event_id=f"{ev_id}@{dt_s.strftime('%Y%m%dT%H%M')}",
                                title=ev_title,
                                start_iso=dt_s.isoformat(),
                                attendees=", ".join(str(a) for a in attendees[:6]) if isinstance(attendees, list) else str(attendees or ""),
                            )
                except Exception:  # noqa: BLE001
                    task_events.ENQUEUE_ERROR_COUNT += 1
                    log.warning("task_events: enqueue eventkit schedule candidate failed for %s", ev_id, exc_info=True)
    await life_state.mark_dirty(conn, {env.today_fn()}, reason=f"iphone:{kind}")
    return Outcome("routed", routed_to=f"iphone:{kind}", note=json.dumps(out, ensure_ascii=False), urgency="quiet")


@rule("iphone", "photo_ocr")
async def _iphone_photo_ocr(env: Env, conn: asyncpg.Connection, ev: dict[str, Any]) -> Outcome:
    """手机端侧 Apple Vision OCR 结构化摘记（零原图字节离机）：密文落 photo_ocr_notes 并标脏当天生活态。"""
    tz = ZoneInfo(env.settings.timezone)
    try:
        out = await life_outing.ingest_photo_ocr(conn, env.sealer, ev.get("payload") or {}, tz)
    except ValueError as exc:
        return Outcome("failed", note=str(exc), urgency="quiet")
    await life_state.mark_dirty(conn, {date.fromisoformat(out["local_day"])}, reason="iphone:photo_ocr")
    return Outcome("routed", routed_to=f"photo_ocr:{out['asset_id']}", note=json.dumps(out, ensure_ascii=False), urgency="quiet")


@rule("iphone", "watch_bookmark")
async def _iphone_watch_bookmark(env: Env, conn: asyncpg.Connection, ev: dict[str, Any]) -> Outcome:
    """Apple Watch 操作按钮/双指互点时间书签：落 watch_bookmarks 并优先切出 -45s..+30s 录音片段。"""
    tz = ZoneInfo(env.settings.timezone)
    out = await life_outing.ingest_watch_bookmark(conn, env.sealer, ev.get("payload") or {}, tz)
    await life_state.mark_dirty(conn, {date.fromisoformat(out["local_day"])}, reason="iphone:watch_bookmark")
    return Outcome("routed", routed_to=f"watch_bookmark:{out['id']}", note=json.dumps(out, ensure_ascii=False), urgency="quiet")


@rule("iphone", "watch_sensor")
@rule("watch", "watch_sensor")
async def _iphone_watch_sensor(env: Env, conn: asyncpg.Connection, ev: dict[str, Any]) -> Outcome:
    """Apple Watch 贴身感知实时快照（心率/HRV/步数/动静/环境分贝）：加密落 settings 并追踪连续静坐起点，供生活态与防打扰闸门使用。"""
    p = ev.get("payload") or {}
    tz = ZoneInfo(env.settings.timezone)
    when = parse_when(p.get("captured_at") or ev["occurred_at"]).astimezone(tz)
    prev_raw = await conn.fetchval("SELECT value FROM settings WHERE key = 'life.watch_sensor_latest' AND updated_by='watch_sensor'")
    prev: dict[str, Any] = {}
    if prev_raw:
        try:
            opened = env.sealer.open(prev_raw) if str(prev_raw).startswith("enc:") else str(prev_raw)
            parsed = json.loads(opened)
            if isinstance(parsed, dict):
                prev = parsed
        except Exception:  # noqa: BLE001
            prev = {}

    activity = _text(p.get("activity_state") or p.get("activityState"), 32)
    stationary_since = None
    if activity == "静坐":
        stationary_since = (life_state.stationary_start(prev, when) or when).isoformat()

    snap = {
        "heart_rate": p.get("heart_rate") if p.get("heart_rate") is not None else p.get("heartRate"),
        "hrv_ms": p.get("hrv_ms") if p.get("hrv_ms") is not None else p.get("hrvMs"),
        "steps_today": p.get("steps_today") if p.get("steps_today") is not None else p.get("stepsToday"),
        "activity_state": activity,
        "ambient_db": p.get("ambient_db") if p.get("ambient_db") is not None else p.get("ambientDb"),
        "captured_at": when.isoformat(),
        "stationary_since": stationary_since,
    }
    sealed = env.sealer.seal(json.dumps(snap, ensure_ascii=False))
    await conn.execute(
        """INSERT INTO settings (key, value, updated_at, updated_by)
           VALUES ('life.watch_sensor_latest', $1, $2, 'watch_sensor')
           ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value, updated_at = EXCLUDED.updated_at, updated_by = EXCLUDED.updated_by
           WHERE settings.updated_at <= EXCLUDED.updated_at""",
        sealed,
        when,
    )
    await life_state.mark_dirty(conn, {when.date()}, reason="iphone:watch_sensor")
    return Outcome("routed", routed_to="watch_sensor", urgency="quiet")


@rule("books", "reading.session")
async def _books_reading_session(env: Env, conn: asyncpg.Connection, ev: dict[str, Any]) -> Outcome:
    """书箱阅读时长增量影子事件：静默归档供日页对账，绝不进收件箱、不触发主动提醒。"""
    p = ev.get("payload") or {}
    sid = p.get("session_id")
    bid = p.get("book_id")
    target = f"books_shadow:session:{sid}" if sid is not None else f"books_shadow:book:{bid or ''}"
    return Outcome("routed", routed_to=target[:200], note=f"delta_seconds={p.get('delta_seconds') or 0}", urgency="quiet")


@rule("books", "reading.highlight")
async def _books_reading_highlight(env: Env, conn: asyncpg.Connection, ev: dict[str, Any]) -> Outcome:
    """书箱划线增删改影子事件：静默归档供日页对账，绝不进收件箱、不触发主动提醒。"""
    p = ev.get("payload") or {}
    hid = p.get("highlight_id")
    act = str(p.get("action") or "update").strip().lower()
    target = f"books_shadow:highlight:{hid}:{act}" if hid is not None else f"books_shadow:highlight:{act}"
    return Outcome("routed", routed_to=target[:200], note=f"action={act}", urgency="quiet")


@rule("music", "play.recorded")
async def _music_play_recorded(env: Env, conn: asyncpg.Connection, ev: dict[str, Any]) -> Outcome:
    """音乐有效播放影子事件：静默归档供日页对账，绝不进收件箱、不触发主动提醒。"""
    p = ev.get("payload") or {}
    pid = str(p.get("play_id") or "").strip()
    sid = str(p.get("song_id") or "").strip()
    target = f"media_shadow:music:play:{pid}" if pid else f"media_shadow:music:song:{sid}"
    return Outcome("routed", routed_to=target[:200], note=f"outcome={p.get('outcome') or ''}", urgency="quiet")


@rule("cinema", "watch.recorded")
async def _cinema_watch_recorded(env: Env, conn: asyncpg.Connection, ev: dict[str, Any]) -> Outcome:
    """放映厅观看记录/进度影子事件：静默归档供日页对账，绝不进收件箱、不触发主动提醒。"""
    p = ev.get("payload") or {}
    wid = str(p.get("watch_id") or "").strip()
    iid = str(p.get("item_id") or "").strip()
    target = f"media_shadow:cinema:watch:{wid}" if wid else f"media_shadow:cinema:item:{iid}"
    note = f"watched={round(float(p.get('watched') or 0))}s finished={bool(p.get('finished'))}"
    return Outcome("routed", routed_to=target[:200], note=note, urgency="quiet")


@rule("gallery", "photo.observed")
async def _gallery_photo_observed(env: Env, conn: asyncpg.Connection, ev: dict[str, Any]) -> Outcome:
    """Apple Photos 个人生活感知影子事件：静默归档供日页对账，绝不进收件箱、不触发主动提醒。"""
    p = ev.get("payload") or {}
    uid = str(p.get("uuid") or "").strip()
    target = f"media_shadow:photos:asset:{uid}" if uid else "media_shadow:photos:asset"
    note = f"on_date={p.get('on_date') or ''} trashed={bool(p.get('trashed'))}"
    return Outcome("routed", routed_to=target[:200], note=note, urgency="quiet")


@rule("gallery", "photo.curated")
async def _gallery_photo_curated(env: Env, conn: asyncpg.Connection, ev: dict[str, Any]) -> Outcome:
    """画廊鉴赏元数据影子事件（壁纸/画作/曲绘，与 Apple Photos 个人生活感知隔离）：静默归档，绝不进收件箱、不触发主动提醒。"""
    p = ev.get("payload") or {}
    gkind = str(p.get("kind") or "").strip()
    lkey = str(p.get("local_key") or p.get("media_id") or "").strip()
    target = f"media_shadow:gallery:curated:{gkind}:{lkey}" if (gkind or lkey) else "media_shadow:gallery:curated"
    return Outcome("routed", routed_to=target[:200], note=f"domain={p.get('domain') or 'gallery_curation'}", urgency="quiet")


@rule("shortcuts", "reading")
@rule("shortcut", "reading")
async def _shortcuts_reading(env: Env, conn: asyncpg.Connection, ev: dict[str, Any]) -> Outcome:
    """iOS 快捷指令分享阅读链接/摘录：静默归档入 excerpts 收藏阅读表，不触发骚扰通知。"""
    p = ev.get("payload") or {}
    url = _text(p.get("url"), 500)
    page_title = _text(p.get("title") or ev.get("title"), 200)
    excerpt_txt = _text(p.get("excerpt") or p.get("text") or p.get("selection"), 4000)
    comment = _text(p.get("note") or p.get("comment"), 1000)
    if not excerpt_txt and not url and not page_title:
        return Outcome("ignored", note="空的阅读分享", urgency="quiet")
    tz = ZoneInfo(env.settings.timezone)
    when = parse_when(p.get("at") or ev["occurred_at"]).astimezone(tz)
    source_ref = " · ".join(x for x in (page_title, url) if x)[:domains.MAX_TEXT]
    body_text = excerpt_txt or page_title or url
    data: dict[str, Any] = {
        "on_date": when.date().isoformat(),
        "text": body_text,
        "source_ref": source_ref,
        "tags": _text(p.get("tags") or "阅读收藏", 80),
    }
    if comment:
        data["comment"] = comment
    row = await domains.create(
        conn,
        domains.get_collection("excerpts"),
        data,
        env.sealer,
        ev["actor"],
        "connector:shortcuts-reading",
    )
    return Outcome(
        "routed",
        routed_to=f"excerpts:{row['id']}",
        title=(page_title or body_text[:60]),
        urgency="quiet",
    )


@rule("mac", "photos")
@rule("iphone", "photos")
async def _mac_photos(env: Env, conn: asyncpg.Connection, ev: dict[str, Any]) -> Outcome:
    """Mac 采集器或手机端从照片库读出来的一批照片元数据：按 uuid 落 photo_assets，再送同一张只更新收藏、废纸篓、地名。"""
    p = ev["payload"]
    items = p.get("items")
    if not isinstance(items, list) or not items:
        return Outcome("failed", note="要 items（照片元数据列表）")
    default_lib = "iphone" if ev.get("source") == "iphone" else ""
    lib = str(p.get("library") or default_lib)
    out = await photos.upsert(conn, env.sealer, lib, items, env.settings.timezone)
    tz = ZoneInfo(env.settings.timezone)
    ph_days: set[date] = set()
    for it in items:
        if isinstance(it, dict) and it.get("taken_at"):
            try:
                ph_days.add(parse_when(it["taken_at"]).astimezone(tz).date())
            except Exception:  # noqa: BLE001
                pass
    if ph_days:
        await life_state.mark_dirty(conn, ph_days, reason="photos")
    return Outcome("routed", routed_to="photo_assets", note=json.dumps(out, ensure_ascii=False), urgency="quiet")


@rule("qq", "said")
async def _qq_said(env: Env, conn: asyncpg.Connection, ev: dict[str, Any]) -> Outcome:
    """用户在 QQ 群里自己说的话（qqtalk 采的）：只记流水，不进收件箱、不推送；晚间整理时和箱庭里的对话一起写进日记。"""
    return Outcome("routed", routed_to="day_talk", note="群里自己说的话", urgency="quiet")


@rule("nijika-home", "brought")
async def _home_brought(env: Env, conn: asyncpg.Connection, ev: dict[str, Any]) -> Outcome:
    """虹夏在自己电脑上、自己的时间里想带给用户的东西（安静归档，2026-11-23 取消每天仅限 1 样的硬上限）。"""
    p = ev["payload"]
    text = str(p.get("text") or "").strip()
    day = str(p.get("date") or env.today_fn().isoformat())[:10]
    if not text:
        return Outcome("ignored", note="空的", urgency="quiet")
    base_key = f"brought:{day}"
    slug = str(p.get("slug") or "").strip()[:48]
    if slug:
        key = f"{base_key}:{slug}"
    else:
        exists_base = await conn.fetchval(
            "SELECT 1 FROM events WHERE source='nijika-home' AND kind='brought' AND routed_to=$1 AND status='routed'",
            base_key,
        )
        key = f"{base_key}:{ev['hash'][:8]}" if exists_base else base_key
    return Outcome("routed", routed_to=key, note="安静归档", urgency="quiet")


@rule("nijika-home", "making")
async def _home_making(env: Env, conn: asyncpg.Connection, ev: dict[str, Any]) -> Outcome:
    """虹夏书房自由时间制物（已由 /api/ingest 幂等同步进 briefs）：静默归档，不进收件箱。"""
    p = ev.get("payload") or {}
    slug = str(p.get("slug") or "").strip()[:80]
    return Outcome("routed", routed_to=f"making:{slug}" if slug else "making", note="自由时间制物已归档", urgency="quiet")


@rule("qq", "heard")
async def _qq_heard(env: Env, conn: asyncpg.Connection, ev: dict[str, Any]) -> Outcome:
    """同学在群里说的话：只记流水。只当背景和记往来的依据，不算预期的话。"""
    return Outcome("routed", routed_to="group_chat", note="群里同学说的话", urgency="quiet")


@rule("github")
async def _github(env: Env, conn: asyncpg.Connection, ev: dict[str, Any]) -> Outcome:
    """GitHub webhook（已由 github_hook.summarize 压成要点）：安全告警紧急进收件箱；别人开的 PR、issue、评论、review 进收件箱推手机；
    自己的提交和操作、常规 CI（workflow_run，含失败，2026-11-11 用户决定年轮 ref）只记流水不打扰，保留失败计数与历史。"""
    p = ev["payload"]
    event, action, me = str(p.get("event") or ""), str(p.get("action") or ""), bool(p.get("self"))
    if event == "ping":
        return Outcome("routed", routed_to="github", note="webhook 连接成功", urgency="quiet")
    if event in github_hook.SECURITY_EVENTS:
        return Outcome("inbox", note="安全告警", urgency="urgent")
    if event == "push":
        return Outcome("routed", routed_to="github", note=f"{p.get('commit_count', 0)} 次提交到 {p.get('branch', '')}", urgency="quiet")
    if event == "workflow_run":
        note = f"CI 红了：{p.get('conclusion', '')}" if p.get("bad") else f"CI {p.get('conclusion', '')}"
        return Outcome("routed", routed_to="github", note=note, urgency="quiet")
    if event in ("pull_request", "pull_request_review", "pull_request_review_comment", "issues", "issue_comment", "discussion", "discussion_comment"):
        if me:
            return Outcome("routed", routed_to="github", note="自己的操作", urgency="quiet")
        closing = event in ("pull_request", "issues") and action == "closed"
        return Outcome("inbox", note="别人在你的仓库里的动静", urgency="quiet" if closing else (ev.get("urgency") or "normal"))
    if event in ("star", "watch", "fork", "release", "repository"):
        return Outcome("inbox", note="仓库动态", urgency=ev.get("urgency") or "quiet")
    return Outcome("inbox", note="没见过的 GitHub 事件", urgency="quiet")


async def github_activity(conn: asyncpg.Connection, sealer: Sealer, start: datetime, end: datetime) -> dict[str, Any]:
    """一段时间里 GitHub 上的动静：每个仓库提交了几次、CI 红了几次（最近一次红在哪个分支）、还有几条别人的事等着看。
    「今天」页（github_today）和虹夏的项目材料（近 7 天，计划阶段 3.2）同一个出处。"""
    rows = await conn.fetch("SELECT * FROM events WHERE source='github' AND occurred_at >= $1 AND occurred_at < $2 ORDER BY occurred_at LIMIT 1000",
                            start, end)
    repos: dict[str, dict[str, Any]] = {}
    waiting = 0
    for r in rows:
        ev = _open(sealer, r)
        p = ev["payload"]
        repo = str(p.get("repo") or "")
        agg = repos.setdefault(repo, {"repo": repo, "commits": 0, "pushes": 0, "ci_failed": 0, "ci_passed": 0, "items": 0})
        if p.get("event") == "push":
            agg["pushes"] += 1
            agg["commits"] += int(p.get("commit_count") or 0)
        elif p.get("event") == "workflow_run":
            agg["ci_failed" if p.get("bad") else "ci_passed"] += 1
            if p.get("bad"):
                agg["last_ci_failed"] = {"at": r["occurred_at"].isoformat(), "branch": str(p.get("branch") or "")}
        else:
            agg["items"] += 1
        if ev["status"] == "inbox":
            waiting += 1
    return {"repos": sorted(repos.values(), key=lambda a: (-a["commits"], a["repo"])), "events": len(rows), "waiting": waiting}


async def github_today(conn: asyncpg.Connection, sealer: Sealer, on: date, tz: str) -> dict[str, Any]:
    """今天 GitHub 上的动静（「今天」页用）。"""
    from zoneinfo import ZoneInfo
    try:
        start = datetime.combine(on, datetime.min.time(), tzinfo=ZoneInfo(tz))
    except Exception:  # noqa: BLE001
        start = datetime.combine(on, datetime.min.time(), tzinfo=timezone.utc)
    out = await github_activity(conn, sealer, start, start.replace(hour=23, minute=59, second=59))
    for repo in out["repos"]:
        repo.pop("last_ci_failed", None)   # 「今天」页照旧的样子
    return {"on_date": on.isoformat(), **out}


@rule("gcal", "invite")
async def _gcal_invite(env: Env, conn: asyncpg.Connection, ev: dict[str, Any]) -> Outcome:
    return Outcome("inbox", note="别人发来的日历邀请", urgency="normal")


@rule("gcal", "starting")
async def _gcal_starting(env: Env, conn: asyncpg.Connection, ev: dict[str, Any]) -> Outcome:
    # 已排队的旧提醒只在 external_id 里带日程编号。
    rid = ev["payload"].get("calendar_event_id")
    ext = ev.get("external_id") or ""
    if not rid and ext.startswith("starting:"):
        rid = ext.removeprefix("starting:")
    if rid and await conn.fetchval(
        "SELECT EXISTS(SELECT 1 FROM calendar_events WHERE id=$1 AND status = 'cancelled')", rid
    ):
        return Outcome("ignored", note="日程已取消")
    return Outcome("inbox", note="日程快开始了", urgency="urgent")


# ---------- 运行上的故障：先交给她，不直接推给本人 ----------
# 都是 normal：进收件箱、攒一批叫她，不推手机也不进中台（只有 urgent 才推）。本人看不懂报错原文，也不该由他去查；
# 真拖久了没好的，由发事件的那一头按时间兜底告诉本人（盯梢两小时、单元连着两天失败）。

@rule("loop", "run-notice")
async def _loop_run_notice(env: Env, conn: asyncpg.Connection, ev: dict[str, Any]) -> Outcome:
    p = ev["payload"]
    return Outcome("inbox", title=f"派出去的活没跑成 · {_text(p.get('rule'), 60)}", urgency="normal",
                   note="中台里一轮活自己出的通知，归她处理", body=_brief(_text(p.get("text"), 600), 300))


@rule("watch", "down")
async def _watch_down(env: Env, conn: asyncpg.Connection, ev: dict[str, Any]) -> Outcome:
    return Outcome("inbox", urgency="normal", note="服务连不上，先交给她看", body=_brief(_text(ev["payload"].get("text"), 600), 300))


@rule("watch", "up")
async def _watch_up(env: Env, conn: asyncpg.Connection, ev: dict[str, Any]) -> Outcome:
    return Outcome("inbox", urgency="normal", note="之前交给她的那个服务恢复了", body=_brief(_text(ev["payload"].get("text"), 300), 200))


_JIMOTY_CHAT_POSTER: Callable[..., Awaitable[dict[str, Any] | None]] | None = None
_JIMOTY_REACH_LOGGER: Callable[..., Awaitable[Any]] | None = None
_JIMOTY_RESOURCE_EMITTER: Callable[[str], None] | None = None
_JIMOTY_THREAD_SYNCER: Callable[[asyncpg.Connection], Awaitable[Any]] | None = None
_MAIL_CACHE_INVALIDATOR: Callable[[], None] | None = None


def set_jimoty_deliver_hooks(
    *,
    chat_poster: Callable[..., Awaitable[dict[str, Any] | None]] | None = None,
    reach_logger: Callable[..., Awaitable[Any]] | None = None,
    resource_emitter: Callable[[str], None] | None = None,
    thread_syncer: Callable[[asyncpg.Connection], Awaitable[Any]] | None = None,
    mail_cache_invalidator: Callable[[], None] | None = None,
) -> None:
    """由上层（plain_chat / server）注册站内信直达主对话、留痕与刷新钩子，保持底层零向上引用。"""
    global _JIMOTY_CHAT_POSTER, _JIMOTY_REACH_LOGGER, _JIMOTY_RESOURCE_EMITTER, _JIMOTY_THREAD_SYNCER, _MAIL_CACHE_INVALIDATOR
    if chat_poster is not None:
        _JIMOTY_CHAT_POSTER = chat_poster
    if reach_logger is not None:
        _JIMOTY_REACH_LOGGER = reach_logger
    if resource_emitter is not None:
        _JIMOTY_RESOURCE_EMITTER = resource_emitter
    if thread_syncer is not None:
        _JIMOTY_THREAD_SYNCER = thread_syncer
    if mail_cache_invalidator is not None:
        _MAIL_CACHE_INVALIDATOR = mail_cache_invalidator


async def deliver_jimoty_notice(
    conn: asyncpg.Connection,
    sealer: Sealer,
    *,
    notice: dict[str, str],
    delivery_key: str,
    subject_key: str,
    state_hash: str,
    collapse_id: str,
) -> dict[str, Any] | None:
    """将ジモティー站内信直达正文（或首次阻塞提示）原子写入主对话并排入 APNs 告警队列。"""
    told: dict[str, Any] | None = None
    tid: int | None = None
    mid: int | None = None
    if _JIMOTY_CHAT_POSTER is not None:
        told = await _JIMOTY_CHAT_POSTER(conn, sealer, text=notice["chat_text"], allow_silence=False)
        if told is not None:
            tid, mid = int(told["thread_id"]), int(told["message_id"])
            if _JIMOTY_REACH_LOGGER is not None:
                await _JIMOTY_REACH_LOGGER(
                    conn,
                    sealer,
                    message_id=mid,
                    held="",
                    tell_class="event",
                    sources=["jimoty/message"],
                    text=notice["chat_text"],
                    delivery_key=delivery_key[:160],
                    subject_key=subject_key[:160],
                    state_hash=state_hash[:64],
                )
    await apns.enqueue_for_active_endpoints(
        conn,
        push_type="alert",
        dedupe_key=delivery_key[:160],
        template_key="her_message",
        title=notice["title"],
        subtitle=notice.get("subtitle") or "",
        body=notice["apns_body"] or notice["chat_text"],
        category="HAKONIWA_CHAT",
        thread_id=f"chat-{tid}" if tid is not None else "chat-main",
        collapse_id=collapse_id[:64],
        action_meta=({"chat_thread_id": tid, "message_id": mid} if tid is not None and mid is not None else None),
        url=f"hakoniwa://chat?thread={tid}" if tid is not None else "hakoniwa://chat",
    )
    return told


@rule("jimoty", "message")
async def _jimoty_message(env: Env, conn: asyncpg.Connection, ev: dict[str, Any]) -> Outcome:
    """ジモティー站内信新回复直达通知：按帖子/会话与回复 ID 去重，正文直带发送者和原话，联动结办同帖邮件待办与查看卡。"""
    if ev.get("_attention_effect") in ("mute", "quiet"):
        return Outcome("ignored", routed_to="jimoty:attention_muted", note="命中静默/静音规则，未标记已读亦未结办邮件待办", urgency="quiet")
    p = ev["payload"]
    raw_mids = p.get("mail_ids")
    mail_ids = [str(x).strip() for x in raw_mids if str(x).strip()] if isinstance(raw_mids, list) else []
    if p.get("mail_id") and str(p["mail_id"]).strip():
        mail_ids.append(str(p["mail_id"]).strip())
    res = await jimoty.record_message(
        conn,
        env.sealer,
        conversation_id=str(p.get("conversation_id") or p.get("thread_id") or ""),
        post_title=str(p.get("post_title") or p.get("title") or ""),
        poster=str(p.get("poster") or ""),
        sender=str(p.get("sender") or p.get("author") or p.get("poster") or ""),
        reply_id=str(p.get("reply_id") or ""),
        body=str(p.get("body") or p.get("text") or ""),
        sent_at=p.get("sent_at"),
        mail_ids=mail_ids,
        now=ev.get("occurred_at"),
    )
    if res.get("closed_mail_ids"):
        if _JIMOTY_THREAD_SYNCER is not None:
            await _JIMOTY_THREAD_SYNCER(conn)
        if _JIMOTY_RESOURCE_EMITTER is not None:
            _JIMOTY_RESOURCE_EMITTER("mail")
    if res.get("closed_dossiers") and _JIMOTY_RESOURCE_EMITTER is not None:
        _JIMOTY_RESOURCE_EMITTER("desk")
    if res.get("empty_body"):
        if res.get("suppressed"):
            return Outcome("routed", routed_to="jimoty:empty_suppressed", note="站内信正文为空且已提醒过，未标已读", urgency="quiet")
        dkey = f"jimoty:err:{res['conversation_key']}:{res['error_hash']}:{res['notified_ts']}"
        await deliver_jimoty_notice(
            conn,
            env.sealer,
            notice=res["notice"],
            delivery_key=dkey,
            subject_key=f"jimoty:{res['conversation_key']}",
            state_hash=str(res["error_key"]),
            collapse_id=f"jimoty-err-{res['conversation_key'][-16:]}",
        )
        return Outcome("routed", routed_to="jimoty:empty_error", note="站内信正文为空，已诚实告知阻塞且未标已读", urgency="quiet")
    if res["duplicate"]:
        return Outcome("routed", routed_to="jimoty:deduped", note="该条站内信回复已通知过，已幂等清理重复展示", urgency="quiet")
    dkey = f"jimoty:{res['conversation_key']}:{res['reply_id']}"
    await deliver_jimoty_notice(
        conn,
        env.sealer,
        notice=res["notice"],
        delivery_key=dkey,
        subject_key=f"jimoty:{res['conversation_key']}",
        state_hash=str(res["reply_id"]),
        collapse_id=f"jimoty-{res['conversation_key'][-16:]}",
    )
    return Outcome(
        "routed",
        routed_to=f"jimoty:{res['conversation_key']}:{res['reply_id']}"[:200],
        note="已直接通知站内信发送者与原话并联动结办同帖邮件",
        title=res["notice"]["title"],
        body=res["notice"]["apns_body"],
        urgency="quiet",
    )


@rule("jimoty", "read_error")
async def _jimoty_read_error(env: Env, conn: asyncpg.Connection, ev: dict[str, Any]) -> Outcome:
    """ジモティー站内信真实读取失败：绝不冒充已读或结办邮件，同阻塞不每隔一段时间重弹查看卡。"""
    if ev.get("_attention_effect") in ("mute", "quiet"):
        return Outcome("ignored", routed_to="jimoty:error_muted", note="命中静默/静音规则，未记阻塞亦未标已读", urgency="quiet")
    p = ev["payload"]
    res = await jimoty.record_read_error(
        conn,
        env.sealer,
        conversation_id=str(p.get("conversation_id") or p.get("thread_id") or ""),
        post_title=str(p.get("post_title") or p.get("title") or ""),
        poster=str(p.get("poster") or ""),
        reason=str(p.get("reason") or p.get("error") or ""),
        error_key=str(p.get("error_key") or ""),
        mail_id=str(p.get("mail_id") or ""),
        now=ev.get("occurred_at"),
    )
    if res["suppressed"]:
        return Outcome("routed", routed_to="jimoty:error_suppressed", note="同读取阻塞已提醒过，抑制重复弹卡", urgency="quiet")
    dkey = f"jimoty:err:{res['conversation_key']}:{res['error_key']}:{res['notified_ts']}"
    await deliver_jimoty_notice(
        conn,
        env.sealer,
        notice=res["notice"],
        delivery_key=dkey,
        subject_key=f"jimoty:{res['conversation_key']}",
        state_hash=str(res["error_key"]),
        collapse_id=f"jimoty-err-{res['conversation_key'][-16:]}",
    )
    return Outcome(
        "routed",
        routed_to=f"jimoty:err:{res['conversation_key']}"[:200],
        note="已记录真实读取失败并告知一次，未标已读",
        title=res["notice"]["title"],
        body=res["notice"]["apns_body"],
        urgency="quiet",
    )


@rule("ops", "unit-failed")
async def _unit_failed(env: Env, conn: asyncpg.Connection, ev: dict[str, Any]) -> Outcome:
    p = ev["payload"]
    return Outcome("inbox", title=f"后台任务失败 · {_text(p.get('unit'), 80)}", urgency="normal",
                   note="定时任务失败，交给她查（连着两天失败才另外告诉本人）", body=_brief(_text(p.get("log"), 1200), 600))


async def _default(env: Env, conn: asyncpg.Connection, ev: dict[str, Any]) -> Outcome:
    return Outcome("inbox", note="没有对应的规则，等人看")


# 落进收件箱但不用叫醒她的：日程快开始的提醒本身已经推给他了
NOT_FOR_HER = frozenset({("gcal", "starting")})


def find_rule(source: str, kind: str) -> Rule:
    return RULES.get((source, kind)) or RULES.get((source, "*")) or _default


# ---------- 调度 ----------

async def route_pending(env: Env, limit: int = 50) -> dict[str, int]:
    """把新事件按规则落地。每条单独一个事务；规则抛错记成 failed 不影响别的。"""
    from . import event_coalescer
    stats = {"routed": 0, "inbox": 0, "ignored": 0, "failed": 0, "notified": 0}
    async with env.pool.acquire() as conn:
        if not await _epoch_active(env, conn):
            return stats
        rows = await conn.fetch("SELECT * FROM events WHERE status='new' ORDER BY id LIMIT $1", limit)
        rules = await attention.list_rules(conn)
    for r in rows:
        ev: dict[str, Any] = {}

        async def mark(conn: asyncpg.Connection, out: Outcome) -> tuple[str, str]:
            title = out.title if out.title is not None else ev.get("title", "") if r["payload"] else ""
            urgency = out.urgency or r["urgency"]
            await conn.execute("""UPDATE events SET status=$2, routed_to=$3, note=$4, urgency=$5, title=$6, routed_at=now() WHERE id=$1""",
                               r["id"], out.status, out.routed_to[:200], out.note[:400], urgency, env.sealer.seal(title[:200]) if title else r["title"])
            return title, urgency

        async with env.pool.acquire() as conn:
            try:
                ev = _open(env.sealer, r)
                # 规则改的业务数据和事件状态在同一个事务里提交（2026-11-09 审查 ref：原来业务先提交、状态另写，
                # 回写失败时事件仍是 new，下一轮再跑一遍规则，一个事件记两笔账）。先锁住这条、确认还没被别人处理。
                async with conn.transaction():
                    if not await _epoch_active(env, conn):
                        return stats
                    if not await conn.fetchval("SELECT 1 FROM events WHERE id=$1 AND status='new' FOR UPDATE SKIP LOCKED", r["id"]):
                        continue
                    payload_txt = attention.payload_search_text(ev.get("payload"))
                    ev_title = ev.get("title") or ""
                    hifi_orders: set[str] = set()
                    if attention.maybe_needs_hifi_order_lookup(r["source"], ev_title, payload_txt):
                        hifi_orders = await attention.load_mercari_shops_hifi_orders(conn, env.sealer)
                    effect, matched = attention.evaluate_event(
                        rules, source=r["source"], kind=r["kind"], title=ev_title, urgency=r["urgency"] or "",
                        payload_text=payload_txt, known_hifi_orders=hifi_orders)
                    ev["_attention_effect"] = effect
                    handler = find_rule(r["source"], r["kind"])
                    if effect == "mute" and handler is _default:
                        out = Outcome("ignored", note="注意力规则静音", urgency="quiet")
                    else:
                        out = await handler(env, conn, ev)
                        if effect == "mute":
                            if out.status == "inbox":
                                out = Outcome("ignored", out.routed_to, "注意力规则静音", out.title, "quiet", out.body)
                            else:
                                out = Outcome(out.status, out.routed_to, out.note, out.title, "quiet", out.body)
                        elif effect == "quiet":
                            out = Outcome(out.status, out.routed_to, out.note, out.title, "quiet", out.body)
                    title, urgency = await mark(conn, out)
                    handed_to_her = False
                    # 要人看的事交给她（计划阶段 1.2）：普通的攒 15 分钟一批（年轮「待用户」缓冲 30 分钟），紧急的当场交；静音、收起的不叫她
                    if out.status == "inbox" and urgency in ("urgent", "normal") and effect not in ("mute", "quiet") \
                            and (r["source"], r["kind"]) not in NOT_FOR_HER:
                        from . import nijika_bridge
                        nfid = None
                        if r["source"] == "nenrin":
                            raw_fid = ((ev.get("payload") or {}).get("fact") or {}).get("id")
                            if isinstance(raw_fid, int) and not isinstance(raw_fid, bool):
                                nfid = raw_fid
                        await event_coalescer.wake_for_event(conn, env.sealer, event_id=r["id"], source=r["source"], kind=r["kind"],
                                                             title=title or ev.get("title") or r["source"], body=out.body or out.note,
                                                             urgency=urgency, nenrin_fact_id=nfid,
                                                             external_id=str(r["external_id"] or ""))
                        handed_to_her = await nijika_bridge.bridge_is_online(conn)
                    if out.reconcile:
                        await event_coalescer.enqueue_nenrin_reconcile(conn, env.sealer, **out.reconcile)
                    if effect in ("mute", "quiet"):   # 记一笔「这条被收起来了」，台面上的护盾计数才有依据
                        await event_coalescer.record_quiet(
                            conn, env.sealer, source=r["source"], kind=r["kind"], title=title or ev.get("title") or "",
                            tier=effect, rule_key=str((matched or {}).get("rule_key") or ""), dedupe_key=f"event:{r['id']}")
                    if effect in ("mute", "quiet") and matched and not matched.get("shadow"):
                        notice = await attention.record_first_hit_and_pop_notice(conn, matched.get("id"))
                        if notice:
                            await attention.stash_first_notice(conn, notice)
            except Exception as exc:  # noqa: BLE001 — 一条坏了别拖住整条流水线；业务改动已随事务回滚
                log.exception("route event %s failed", r["id"])
                out = Outcome("failed", note=f"{type(exc).__name__}: {str(exc)[:200]}")
                title, urgency = await mark(conn, out)
                handed_to_her = False
        stats[out.status if out.status in stats else "failed"] += 1
        # 已交由在线虹夏统筹（她看完要说的话会经 post_from_her 推手机）的 inbox 事件不再原地重复直推
        if out.status in ("inbox", "routed") and urgency != "quiet" and not (out.status == "inbox" and handed_to_her):
            if not await _epoch_active(env):
                return stats
            # 正文是这件事具体说了什么；规则没给就留空，不把标题再重复一遍（原来正文就是标题，推出去的是「标题：标题」）
            res = await notify.notify(env.pool, env.settings, env.loop, key=f"event-{r['id']}", title=title or f"人生 · {r['source']}",
                                      body=out.body or "", urgency=urgency)
            if res.get("push", {}).get("sent") or res.get("tell"):
                stats["notified"] += 1
    return stats


_ROUTER_PING_PREFIX = "__hk_router_ping__:"
_LISTENER_HEALTH_INTERVAL = 60.0
_LISTENER_PING_TIMEOUT = 5.0
_LISTENER_MAX_PING_MISSES = 2


def _conn_is_closed(conn: Any) -> bool:
    """安全探测 asyncpg 连接是否已关闭或已归还连接池。"""
    fn = getattr(conn, "is_closed", None)
    if not callable(fn):
        return False
    try:
        return bool(fn())
    except Exception:  # noqa: BLE001
        return True


async def _router_tick(env: Env) -> bool:
    """单轮事件路由、生活态处理与 APNs 冲刷；任一阶段检测到失权立即 return False，严禁继续执行后续 APNs 推送冲刷与心跳。"""
    if not await _epoch_active(env):
        return False
    await route_pending(env)
    if not await _epoch_active(env):
        return False
    done_days: set[date] = {env.today_fn()}
    try:   # 消费事务内登记的生活态脏窗（短事务 SKIP LOCKED + generation 防覆盖）
        batch_res = await life_state.process_dirty_batch(env.pool, env.sealer)
        done_days.update(batch_res.get("processed_days") or [])
    except Exception:  # noqa: BLE001
        log.warning("life_state dirty batch failed", exc_info=True)
    if not await _epoch_active(env):
        return False
    try:   # 攒满 15 分钟的那批交给她 + 实时生活态切换唤醒 + APNs 推送出箱（均经 shield_events/push_deliveries）
        from . import event_coalescer
        await event_coalescer.dispatch_life_transitions(env.pool, env.sealer, done_days, tz_id=env.settings.timezone)
        if not await _epoch_active(env):
            return False
        await event_coalescer.flush_apns_outbox(env.pool, env.sealer, env.settings)
        await event_coalescer.flush_due(env.pool, env.sealer)
    except Exception:  # noqa: BLE001
        log.warning("flush coalesced events failed", exc_info=True)
    if not await _epoch_active(env):
        return False
    async with env.pool.acquire() as c:
        await heartbeat(c, "router")
    return True


async def run_router(env: Env) -> None:
    """常驻：有新事件就醒，没有也每 30 秒扫一遍。"""
    while True:
        try:
            if not await _epoch_active(env):
                await anyio.sleep(SWEEP_SECONDS)
                continue
            await _router_session(env)
            await anyio.sleep(1)
        except Exception:  # noqa: BLE001
            log.exception("router session died; restarting")
            await anyio.sleep(5)


async def _router_session(
    env: Env,
    *,
    sweep_seconds: float = SWEEP_SECONDS,
    health_interval: float = _LISTENER_HEALTH_INTERVAL,
    ping_timeout: float = _LISTENER_PING_TIMEOUT,
    max_ping_misses: int = _LISTENER_MAX_PING_MISSES,
) -> None:
    wake = anyio.Event()
    expected_ping: str | None = None
    ping_ack = anyio.Event()
    last_listener_ok = anyio.current_time()
    ping_misses = 0
    ping_seq = 0

    def on_notify(*args: Any) -> None:
        nonlocal last_listener_ok, ping_misses
        payload = str(args[3]) if len(args) >= 4 and args[3] is not None else ""
        if payload.startswith(_ROUTER_PING_PREFIX):
            if expected_ping and payload == expected_ping:
                last_listener_ok = anyio.current_time()
                ping_misses = 0
                ping_ack.set()
            return
        if payload == "mail_changed" or payload.startswith("mail_changed:"):
            # 跨进程收信/实时推送通知：立刻清线程水印缓存并经 SSE 推给所有在线客户端（不空跑 events 路由）
            last_listener_ok = anyio.current_time()
            ping_misses = 0
            if _MAIL_CACHE_INVALIDATOR is not None:
                try:
                    _MAIL_CACHE_INVALIDATOR()
                except Exception:  # noqa: BLE001
                    pass
            if _JIMOTY_RESOURCE_EMITTER is not None:
                try:
                    _JIMOTY_RESOURCE_EMITTER("mail")
                except Exception:  # noqa: BLE001
                    pass
            return
        last_listener_ok = anyio.current_time()
        ping_misses = 0
        wake.set()

    conn = await env.pool.acquire()
    try:
        await conn.add_listener("alife_events", on_notify)
        while True:
            # 先重置 wake 再扫库：route_pending() 期间到达的任何 NOTIFY 都会打在本次 wake 上，
            # 循环末尾 await wake.wait() 立即返回，消除旧实现「扫完库才重建 wake」的漏唤醒窗口。
            wake = anyio.Event()
            try:
                if not await _router_tick(env):
                    return
            except Exception:  # noqa: BLE001
                log.exception("route_pending failed")

            if _conn_is_closed(conn):
                log.warning("router LISTEN connection closed; reconnecting")
                return

            with anyio.move_on_after(sweep_seconds):
                await wake.wait()

            if _conn_is_closed(conn):
                log.warning("router LISTEN connection closed after wait; reconnecting")
                return

            if not wake.is_set() and (anyio.current_time() - last_listener_ok) >= health_interval:
                exec_fn = getattr(conn, "execute", None)
                if callable(exec_fn):
                    ping_seq += 1
                    expected_ping = f"{_ROUTER_PING_PREFIX}{ping_seq}"
                    ping_ack = anyio.Event()
                    try:
                        await exec_fn("SELECT pg_notify('alife_events', $1)", expected_ping)
                    except Exception:  # noqa: BLE001
                        log.warning("router LISTEN probe query failed; reconnecting", exc_info=True)
                        return
                    with anyio.move_on_after(ping_timeout):
                        await ping_ack.wait()
                    expected_ping = None
                    if not ping_ack.is_set():
                        ping_misses += 1
                        log.warning("router LISTEN health probe timed out (%d/%d)", ping_misses, max_ping_misses)
                        if ping_misses >= max_ping_misses:
                            return
    finally:
        try:
            if not _conn_is_closed(conn):
                await conn.remove_listener("alife_events", on_notify)
        except Exception:  # noqa: BLE001
            log.debug("router remove_listener skipped on closed connection", exc_info=True)
        finally:
            await env.pool.release(conn)


# ---------- 年轮变更流 ----------

async def _cursor(conn: asyncpg.Connection) -> str | None:
    return await conn.fetchval("SELECT value FROM settings WHERE key=$1", CURSOR_KEY)


async def _save_cursor(conn: asyncpg.Connection, cursor: str) -> None:
    await conn.execute("""INSERT INTO settings(key, value, updated_by) VALUES ($1, $2, 'nenrin_feed')
                          ON CONFLICT (key) DO UPDATE SET value=EXCLUDED.value, updated_at=now()""", CURSOR_KEY, cursor)


def _cursor_rank(cursor: str) -> tuple[int, Any] | None:
    """年轮游标的先后（年轮的游标对外不透明，这里只为两份游标取较早的那个）：空串（从头）最早；
    旧的时间游标早于任何 v2 游标（年轮见到它会从头重放）；v2 比投递序号。认不出的返回 None。"""
    if cursor == "":
        return (0, 0)
    try:
        raw = base64.urlsafe_b64decode(cursor + "=" * (-len(cursor) % 4)).decode()
        if raw.startswith("v2|"):
            return (2, int(raw.split("|")[1]))
        at, kind, fact_id = raw.split("|")
        dt = datetime.fromisoformat(at)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return (1, (dt, int(kind), int(fact_id)))
    except (ValueError, UnicodeDecodeError):
        return None


def earlier_cursor(a: str | None, b: str | None) -> str | None:
    """两份游标取较早的那个：宁可两边各自已经处理过的再处理一遍（两边都可以重放），也不漏。认不出的不选。"""
    if a is None or b is None:
        return b if a is None else a
    ra, rb = _cursor_rank(a), _cursor_rank(b)
    if rb is None:
        return a
    if ra is None:
        return b
    return a if ra <= rb else b


async def _adopt_follow_cursor(conn: asyncpg.Connection) -> str | None:
    """follow 以前自己拉同一条流、存一份游标（nenrin.changes_cursor）。还在的话并进来：取两份里较早的那个，
    原来那份改名成 .merged 留底。返回并完以后的游标。调用方开事务。"""
    old = await conn.fetchval("SELECT value FROM settings WHERE key=$1 FOR UPDATE", FOLLOW_CURSOR_KEY)
    mine = await conn.fetchval("SELECT value FROM settings WHERE key=$1 FOR UPDATE", CURSOR_KEY)
    if old is None:
        return mine
    chosen = earlier_cursor(mine, old)
    if chosen != mine and chosen is not None:
        await _save_cursor(conn, chosen)
        log.warning("nenrin feed: follow 的游标比事件的早，从较早的那个接着收（会重放一段，两边都能重放）")
    await conn.execute("""INSERT INTO settings(key, value, updated_by) VALUES ($1, $2, 'nenrin_feed')
                          ON CONFLICT (key) DO UPDATE SET value=EXCLUDED.value, updated_at=now()""", FOLLOW_CURSOR_KEY + ".merged", old)
    await conn.execute("DELETE FROM settings WHERE key=$1", FOLLOW_CURSOR_KEY)
    return chosen


async def _record_reset(conn: asyncpg.Connection, env: Env, cursor: str | None, page: dict[str, Any]) -> None:
    """年轮要求重置游标：备份旧游标（只备第一次的），进收件箱记一笔让人看得见，照常往下收。"""
    await conn.execute("INSERT INTO settings(key,value,updated_by) VALUES ($1,$2,'nenrin-upgrade') ON CONFLICT (key) DO NOTHING",
                       RESET_BACKUP_KEY, cursor or "")
    policy = page.get("replay_policy") or ""
    note = ("年轮变更流要求重置游标（年轮升级了游标格式）。旧游标已备份在 settings 的 " + RESET_BACKUP_KEY + "，继续接收；"
            + ("重放的历史变更照常进年轮待办跟进，事件表里静默归档、不重发通知。" if policy == "archive_before_legacy_cursor"
               else "年轮这次没说哪些是历史，这一轮拉到的变更都静默归档、不发通知，可能漏掉期间新来的提醒，请到年轮核对。"))
    log.warning("nenrin feed reset_required (policy=%s): cursor backed up, continuing", policy or "none")
    await ingest(conn, env.sealer, source="hakoniwa", kind="nenrin.reset", payload={"note": note, "replay_policy": policy}, actor="nenrin_feed",
                 external_id=f"reset:{digest({'cursor': cursor or ''})}", title="年轮变更流游标重置", urgency="quiet")


async def pull_nenrin(env: Env, max_pages: int = 50) -> dict[str, int]:
    """按游标拉年轮变更，每页在一个事务里：先交给年轮待办跟进（follow.take_changes），再进 events，最后存游标。
    哪一步抛错整页回滚、游标不动，下次重拉（两边都能重放）。第一次（没有游标）跟进照常处理历史，事件表不灌历史。"""
    from . import follow
    assert env.nenrin is not None
    stats = {"pages": 0, "ingested": 0, "skipped": 0, "closed": 0, "expired": 0}
    async with env.pool.acquire() as conn, conn.transaction():
        if not await _epoch_active(env, conn):
            return stats
        cursor = await _adopt_follow_cursor(conn)
    bootstrap = cursor is None
    archive_all = False   # 年轮要求重置却没说哪些是历史：这一轮拉到的都不发通知
    for _ in range(max_pages):
        page = await env.nenrin.changes(after=cursor, limit=200)
        stats["pages"] += 1
        items = page.get("changes") or []
        nxt = page.get("next")
        async with env.pool.acquire() as conn, conn.transaction():
            if page.get("reset_required"):
                archive_all = archive_all or page.get("replay_policy") != "archive_before_legacy_cursor"
                await _record_reset(conn, env, cursor, page)
            took = await follow.take_changes(conn, items)
            stats["closed"] += took["closed"]
            stats["expired"] += took["expired"]
            if not bootstrap:
                for it in items:
                    f = it.get("fact") or {}
                    ext = f"{it.get('kind')}:{f.get('id')}:{it.get('at')}"
                    title = f"年轮 · {f.get('project', '')} · {f.get('category', '')}"
                    res = await ingest(conn, env.sealer, source="nenrin", kind=f"fact.{it.get('kind', 'created')}", payload=it, actor="nenrin_feed",
                                       external_id=ext, occurred_at=it.get("at"), title=title, urgency="normal")
                    if res["created"] and (it.get("historical_replay") or archive_all):
                        await conn.execute("UPDATE events SET status='ignored', note='年轮游标升级历史补收，不重发通知' WHERE id=$1", res["id"])
                    stats["ingested" if res["created"] else "skipped"] += 1
            if nxt and nxt != cursor:
                await _save_cursor(conn, nxt)
        if nxt and nxt != cursor:
            cursor = nxt
        if not page.get("more") or not nxt:
            break
    async with env.pool.acquire() as conn:
        if bootstrap and cursor is None:   # 年轮空的：记个空串表示已经对齐过，下次从头收
            await _save_cursor(conn, "")
        # 一轮拉完两边都处理过了，两个心跳都写（登记表里 nenrin_feed 和 follow 是同一个循环）
        await heartbeat(conn, "nenrin_feed", f"ingested={stats['ingested']}")
        await heartbeat(conn, "follow", f"closed={stats['closed']}")
    if stats["expired"] or stats["pages"] > 1:
        log.info("nenrin feed: %s", stats)
    return stats


async def follow_chores(env: Env) -> bool:
    """年轮待办跟进那一侧不靠变更的事（目标重试同步、卡在 running 的建议），跑完写 follow 心跳。出错只记日志，不拖垮变更流。"""
    from . import follow
    try:
        if not await _epoch_active(env):
            return False
        await follow.chores(env.pool, env.nenrin, env.today_fn().isoformat())
        async with env.pool.acquire() as conn:
            await heartbeat(conn, "follow", "chores")
        return True
    except NenrinError as exc:
        log.warning("follow chores: %s", exc)
    except Exception:  # noqa: BLE001
        log.exception("follow chores failed")
    return False


# 年轮每 15~30 秒在流上发一行 ": keepalive" 注释帧。流上安静（年轮没新写入）时既没有 change 事件也不会读超时，
# 以前只有 change 才记心跳，年轮静默 5 分钟 /health/deep 就把活着的 nenrin_feed 判成假死返回 503（2026-11-11）。
# 收到 keepalive 说明这根流还通着，节流记一次心跳：最多每 KEEPALIVE_BEAT_SECONDS 秒写一次库，不是每帧写。
KEEPALIVE_BEAT_SECONDS = 30.0


async def consume_nenrin_stream(env: Env, lines: AsyncIterator[str], *, clock: Callable[[], float] = time.monotonic) -> None:
    """吃一根年轮变更流：change 事件就拉；keepalive 注释帧节流刷新 nenrin_feed 心跳。流结束或抛错由调用方处理。
    年轮待办跟进那一侧不靠变更的事（follow_chores）也挂在这里：最多每 KEEPALIVE_BEAT_SECONDS 秒跑一次，跑完写 follow 心跳。"""
    last_beat = last_chores = clock()   # 刚拉完一遍（pull_nenrin 已记过心跳、调用方刚跑过 chores），从现在起算
    async for line in lines:
        if line.startswith("event:") and "change" in line:
            await pull_nenrin(env)
            last_beat = clock()
        elif line.startswith(":"):   # SSE 注释帧（": keepalive"）：流还通着
            now = clock()
            if now - last_beat >= KEEPALIVE_BEAT_SECONDS:
                async with env.pool.acquire() as conn:
                    await heartbeat(conn, "nenrin_feed", "keepalive")
                last_beat = now
        else:
            continue
        if clock() - last_chores >= KEEPALIVE_BEAT_SECONDS:
            await follow_chores(env)
            last_chores = clock()


async def run_nenrin_feed(env: Env) -> None:
    """常驻：先拉一遍，然后挂在年轮的变更推送上，收到信号就拉；流断了或年轮没有流就按 events_poll_seconds 轮询。
    这是年轮变更流唯一的循环：原来 follow.run_follow 另开一个循环、另存一份游标拉同一条流，2026-11-15 并进来。"""
    assert env.nenrin is not None
    await anyio.sleep(3)
    poll = env.settings.events_poll_seconds
    while True:
        try:
            await pull_nenrin(env)
        except (NenrinError, Exception):  # noqa: BLE001
            log.exception("nenrin pull failed")
            await anyio.sleep(poll)
            continue
        await follow_chores(env)
        try:
            async with env.nenrin.http.stream("GET", "/v1/changes/stream", timeout=httpx.Timeout(poll, connect=10.0), headers={"Accept": "text/event-stream"}) as r:
                if r.status_code != 200:
                    await anyio.sleep(poll)
                    continue
                await consume_nenrin_stream(env, r.aiter_lines())
        except httpx.ReadTimeout:
            continue   # 安静太久：回去拉一遍再重连，兼作轮询
        except (httpx.HTTPError, NenrinError, Exception):  # noqa: BLE001
            log.warning("nenrin stream unavailable; polling", exc_info=True)
            await anyio.sleep(poll)


# ---------- 读 ----------

async def inbox(conn: asyncpg.Connection, sealer: Sealer, limit: int = 30) -> list[dict[str, Any]]:
    rows = await conn.fetch("SELECT * FROM events WHERE status='inbox' ORDER BY CASE urgency WHEN 'urgent' THEN 0 WHEN 'normal' THEN 1 ELSE 2 END, received_at DESC LIMIT $1", limit)
    return [_public(_open(sealer, r), True) for r in rows]


async def recent(conn: asyncpg.Connection, sealer: Sealer, *, can_sealed: bool, source: str | None = None, status: str | None = None,
                 limit: int = 50) -> list[dict[str, Any]]:
    q, args = ["TRUE"], []
    if source:
        args.append(source); q.append(f"source=${len(args)}")
    if status:
        args.append(status); q.append(f"status=${len(args)}")
    args.append(max(1, min(limit, 200)))
    rows = await conn.fetch(f"SELECT * FROM events WHERE {' AND '.join(q)} ORDER BY id DESC LIMIT ${len(args)}", *args)
    return [_public(_open(sealer, r) if can_sealed else dict(r, payload={}, title=""), can_sealed) for r in rows]


async def mark_done(conn: asyncpg.Connection, event_id: int) -> bool:
    return (await conn.execute("UPDATE events SET status='done' WHERE id=$1 AND status='inbox'", event_id)) == "UPDATE 1"


async def data_sources(conn: asyncpg.Connection) -> list[dict[str, Any]]:
    """直接写进库的数据来源：最近一次进来是什么时候、算不算断了、没接的话怎么接（设置「信息流」用，2026-11-09）。
    出处是 data_sources.SOURCES（2026-11-16 计划阶段 3.1 并进去的，这里只换成旧页面认的字段名）。"""
    from . import data_sources as registry
    rows = await registry.status(conn, datetime.now(timezone.utc))
    return [{"key": r["key"], "label": r["label"], "last": r["latest_at"],
             "state": {"empty": "missing", "unknown": "missing"}.get(r["state"], r["state"]),
             "stale_hours": r["stale_after_hours"], "how": r["how"]} for r in rows]


async def sources(conn: asyncpg.Connection) -> list[dict[str, Any]]:
    """每个来源最后一条什么时候来的、24 小时来了多少、还有几条没处理。settings 里 source.expect.<name>=秒 的算过期。"""
    rows = await conn.fetch("""SELECT source, max(received_at) AS last_at, count(*) FILTER (WHERE received_at > now() - interval '24 hours') AS day,
                                      count(*) FILTER (WHERE status='new') AS pending, count(*) FILTER (WHERE status='failed') AS failed
                                 FROM events GROUP BY source ORDER BY source""")
    expect = {r["key"][len("source.expect."):]: r["value"] for r in await conn.fetch("SELECT key, value FROM settings WHERE key LIKE 'source.expect.%'")}
    now = datetime.now(timezone.utc)
    out = []
    for r in rows:
        age = (now - r["last_at"]).total_seconds() if r["last_at"] else None
        limit = int(expect[r["source"]]) if expect.get(r["source"], "").isdigit() else None
        out.append({"source": r["source"], "last_at": r["last_at"].isoformat() if r["last_at"] else None, "age": round(age) if age is not None else None,
                    "day": r["day"], "pending": r["pending"], "failed": r["failed"], "expect": limit, "stale": bool(limit and age is not None and age > limit)})
    for name, raw in expect.items():   # 配了期望却一条都没来过的也要显出来
        if raw.isdigit() and not any(o["source"] == name for o in out):
            out.append({"source": name, "last_at": None, "age": None, "day": 0, "pending": 0, "failed": 0, "expect": int(raw), "stale": True})
    return out
