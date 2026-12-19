"""思考层（2026-11-08 接入 Hindsight）：人生的记录、年轮里关于用户的事实、邮件摘要单向同步进同机的 Hindsight，
由它抽实体、连关系、合成观察（observations）和常驻洞察（mental models），给虹夏看「记录之间的联系」。

- 人生仍是唯一真相。Hindsight 只是可重建的派生层：库不进备份，坏了删掉重建再同步一遍就行。
- 封存列以明文进 Hindsight（2026-11-07 用户同意），所以它只监听 127.0.0.1、单独一个库。
- 同步不在人生里存状态：Hindsight 每篇文档的 content_hash 就是正文的 sha256，对不上才重新存（同一 document_id 会替换旧的），
  人生里已经没有的文档就删掉。每次存都要调一次模型，所以每轮有上限。
- 地址（HAKONIWA_INSIGHT_URL）没配就整个关掉。"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import json
import logging
import os
import re
import shutil
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import asyncpg
import httpx

from . import domains, mail_projection, native_memory, portrait
from .config import Settings
from .nenrin import NenrinClient
from .seal import Sealer

log = logging.getLogger("hakoniwa.insight")

LIFE = ("goals", "goal_logs", "people", "interactions", "promises", "life_events", "journal",
        "health_metrics", "health_records", "conclusions", "documents", "excerpts")
MAIL_KINDS = ("deadline", "appointment", "school", "bill", "order", "notice")  # 2026-11-26 阶段 1 减负：去掉高频流水账 receipt/shipping，立减半数无效抽取
NENRIN_CATS = ("decision", "background", "constraint", "failure", "next")
NENRIN_PROJECTS = ("用户画像与偏好", "箱庭", "人生")   # 这几个项目全收，其余项目只收 decision
PREFIXES = ("goal:", "goal_step:", "goal_log:", "person:", "interaction:", "promise:", "event:", "journal:",
            "health_metric:", "health_record:", "conclusion:", "document:", "excerpt:", "note:", "mail:", "nenrin:", "portrait:", "life_day:")
_SENSITIVE_LIFE_DIGEST_RE = re.compile(
    r"(?:专注达|择思达|利他林|阿托莫西汀|哌甲酯|concerta|ritalin|strattera|vyvanse|adderall|methylphenidate|atomoxetine|"
    r"\b-?\d{1,3}\.\d{4,}\s*,\s*-?\d{1,3}\.\d{4,}\b)",
    re.I,
)
CAT = {"decision": "决定", "background": "背景", "constraint": "约束", "failure": "失败经验", "next": "待办"}
EMAIL_RE = re.compile(r"[\w.+-]+@([\w-]+\.[\w.-]+)")

# 常驻洞察单一真源（直接复用 native_memory.MODEL_SPECS，消除双份重复定义；含 crosslinks 与 brief）
BRIEF_ID = native_memory.BRIEF_ID
MODELS = native_memory.MODEL_SPECS
BRIEF = native_memory.MODEL_BY_ID[BRIEF_ID]
BRIEF_MAX_TOKENS = 8192
BRIEF_LIMIT = 4000          # W3-8：放宽速写与常驻洞察生成和展示上限
BRIEF_CACHE = timedelta(minutes=10)
_brief_cache: dict[str, tuple[datetime, str]] = {}
MODEL_MAX_TOKENS = 16384
REFRESH_EVERY = timedelta(days=7)  # 2026-11-26 阶段 1 过渡减负：从 12h 改为周更，准备切换至阶段 2 原生周综合


class InsightError(Exception):
    pass


def uses_native(settings: Settings) -> bool:
    return (getattr(settings, "insight_backend", "hindsight") or "hindsight").strip().lower() == "native"


def runs_native_shadow(settings: Settings) -> bool:
    return (getattr(settings, "insight_backend", "hindsight") or "hindsight").strip().lower() in ("shadow", "native")


def enabled(settings: Settings) -> bool:
    return uses_native(settings) or bool(getattr(settings, "insight_url", ""))


def client(settings: Settings, transport: httpx.AsyncBaseTransport | None = None, timeout: float = 60.0) -> httpx.AsyncClient:
    base = settings.insight_url.rstrip("/") + f"/v1/default/banks/{settings.insight_bank}"
    return httpx.AsyncClient(base_url=base, timeout=httpx.Timeout(timeout, connect=5.0), transport=transport)


async def _call(http: httpx.AsyncClient, method: str, path: str, **kw: Any) -> Any:
    try:
        r = await http.request(method, path, **kw)
    except httpx.HTTPError as exc:
        raise InsightError(f"思考层连不上：{type(exc).__name__}") from exc
    if r.status_code >= 400:
        raise InsightError(f"思考层返回 {r.status_code}：{r.text[:200]}")
    return r.json() if r.content else {}


# ---------- 把人生的记录写成一段段中文 ----------

def _ts(*vals: Any) -> str | None:
    for v in vals:
        if v:
            s = v.isoformat() if isinstance(v, (date, datetime)) else str(v)
            return s if "T" in s else s[:10] + "T12:00:00+09:00"
    return None


def _d(v: Any) -> str:
    return v.isoformat()[:10] if isinstance(v, (date, datetime)) else (str(v)[:10] if v else "")


def _join(parts: list[str]) -> str:
    return "；".join(p for p in parts if p)


def _kv(label: str, v: Any, suffix: str = "") -> str:
    if v in (None, "", [], False):
        return ""
    return f"{label}：{_d(v) if isinstance(v, (date, datetime)) else v}{suffix}"


def _mask_mail(text: str) -> str:
    """别人的邮箱地址不进思考层，只留域名。"""
    return EMAIL_RE.sub(lambda m: f"（{m.group(1)} 的邮箱）", text or "")


def _doc(doc_id: str, content: str, when: str | None, tags: list[str], context: str) -> dict[str, Any]:
    return {"document_id": doc_id, "content": content, "timestamp": when, "tags": tags, "context": context}


class Documents(list):
    def __init__(self):
        super().__init__()
        self.closed_facts = set()


async def fact_snapshot(nenrin):
    """The facts endpoint is capped (500) and has no pagination. Replay its change feed."""
    active, closed, cursor = {}, set(), None
    for _ in range(1000):
        page = await nenrin.changes(after=cursor, limit=500)
        if page.get("reset_required"):
            raise InsightError("年轮变更游标需要重置，本轮停止同步")
        for event in page["changes"]:
            f = event["fact"]
            fid = f["id"]
            if event["kind"] in ("closed", "expired"):
                closed.add(fid)
                active.pop(fid, None)
            elif event["kind"] == "created" and fid not in closed:
                active[fid] = f
        if not page.get("more"):
            return list(active.values()), closed
        if not page.get("next") or page["next"] == cursor:
            raise InsightError("年轮分页未推进，本轮停止同步")
        cursor = page["next"]
    raise InsightError("年轮快照未完整读取，本轮停止同步")


async def collect(pool: asyncpg.Pool, nenrin: NenrinClient, sealer: Sealer) -> list[dict[str, Any]]:
    """要进思考层的全部文档（封存列已解开）。"""
    out = Documents()
    async with pool.acquire() as conn:
        R: dict[str, list[dict[str, Any]]] = {}
        for name in LIFE:
            c = domains.get_collection(name)
            R[name] = [domains._row(c, r, sealer) for r in await conn.fetch(f"SELECT * FROM {c.table} ORDER BY id")]
        steps = [dict(r) for r in await conn.fetch("SELECT * FROM goal_steps ORDER BY id")]
        mails = await mail_projection.fetch_mail_info_by_kinds(conn, list(MAIL_KINDS))
        mail_rows = [{**dict(m), "sender": sealer.open(m["sender"]), "summary": sealer.open(m["summary"]), "action": sealer.open(m["action"])}
                     for m in mails]
    goals = {g["id"]: g for g in R["goals"]}
    people = {p["id"]: p for p in R["people"]}
    A = ["src:alife"]

    for g in R["goals"]:
        out.append(_doc(f"goal:{g['id']}", "我的目标：" + _join([g["title"], _kv("领域", g.get("area")), _kv("状态", g.get("status")),
                        _kv("进度", g.get("progress"), "%"), _kv("截止", g.get("target_date")), _kv("为什么想做", g.get("why")), _kv("怎么算做到", g.get("measure"))]),
                        _ts(g.get("created_at")), [*A, "domain:目标"], "人生 · 目标"))
    for s in steps:
        gt = goals.get(s["goal_id"], {}).get("title", "")
        out.append(_doc(f"goal_step:{s['id']}", f"目标「{gt}」的子步骤：" + _join([s["title"], "已完成" if s.get("done") else "未完成",
                        _kv("完成于", _d(s.get("done_at"))), _kv("计划", s.get("due")), _kv("备注", s.get("note"))]),
                        _ts(s.get("done_at"), s.get("created_at")), [*A, "domain:目标"], "人生 · 目标步骤"))
    for lg in R["goal_logs"]:
        gt = goals.get(lg["goal_id"], {}).get("title", "")
        amt = f"{lg['amount']}{lg.get('unit') or ''}" if lg.get("amount") is not None else ""
        out.append(_doc(f"goal_log:{lg['id']}", f"{_d(lg.get('on_date'))} 我在目标「{gt}」上的进展：" + _join([amt, lg.get("note") or ""]),
                        _ts(lg.get("on_date"), lg.get("created_at")), [*A, "domain:目标"], "人生 · 目标进展"))
    for p in R["people"]:
        out.append(_doc(f"person:{p['id']}", "我生活里的人：" + _join([p["name"], _kv("别名", p.get("aka")), _kv("关系", p.get("relation")),
                        _kv("怎么认识的", p.get("how_met")), _kv("生日", p.get("birthday")), _kv("希望多久联系一次（天）", p.get("every_days")),
                        _kv("备注", p.get("note")), "不再跟进" if p.get("archived") else ""]),
                        _ts(p.get("created_at")), [*A, "domain:人"], "人生 · 人"))
    for i in R["interactions"]:
        who = people.get(i["person_id"], {}).get("name", "某人")
        out.append(_doc(f"interaction:{i['id']}", f"{_d(i.get('on_date'))} 我和{who}的一次往来（{i.get('kind') or ''}）：{i.get('summary') or ''}",
                        _ts(i.get("on_date"), i.get("created_at")), [*A, "domain:人"], "人生 · 往来"))
    for pr in R["promises"]:
        who = people.get(pr.get("person_id"), {}).get("name", "某人")
        head = f"{who}答应我的事" if pr.get("direction") == "对方答应的" else f"我答应{who}的事"
        out.append(_doc(f"promise:{pr['id']}", f"{head}：" + _join([pr.get("what") or "", _kv("什么时候", pr.get("due")), "已做到" if pr.get("done") else "还没做到"]),
                        _ts(pr.get("created_at")), [*A, "domain:人"], "人生 · 约定"))
    for e in R["life_events"]:
        span = _d(e.get("on_date")) + (f" 到 {_d(e['end_date'])}" if e.get("end_date") else "")
        out.append(_doc(f"event:{e['id']}", f"我的经历（{span}）：" + _join([e["title"], _kv("类别", e.get("kind")), _kv("地点", e.get("place")),
                        _kv("一起的人", e.get("people")), _kv("细节", e.get("detail"))]),
                        _ts(e.get("on_date"), e.get("created_at")), [*A, "domain:经历"], "人生 · 经历"))
    for j in R["journal"]:
        out.append(_doc(f"journal:{j['id']}", f"{_d(j.get('on_date'))} 我的日记" + (f"（心情 {j['mood']}/5）" if j.get("mood") else "") + f"：{j.get('body') or ''}"
                        + (f"（标签：{j['tags']}）" if j.get("tags") else ""),
                        _ts(j.get("on_date"), j.get("created_at")), [*A, "domain:日记"], "人生 · 日记"))
    for h in R["health_metrics"]:
        out.append(_doc(f"health_metric:{h['id']}", f"{_d(h.get('on_date'))} 我的身体数据：{h.get('kind')} {h.get('value')}{h.get('unit') or ''}" + (f"；{h['note']}" if h.get("note") else ""),
                        _ts(h.get("on_date"), h.get("created_at")), [*A, "domain:健康"], "人生 · 身体数据"))
    for h in R["health_records"]:
        out.append(_doc(f"health_record:{h['id']}", f"{_d(h.get('on_date'))} 我的体检或就医（{h.get('kind') or ''}）：" + _join([h["title"], _kv("细节", h.get("detail")), _kv("下次", h.get("next_due"))]),
                        _ts(h.get("on_date"), h.get("created_at")), [*A, "domain:健康"], "人生 · 体检就医"))
    for c in R["conclusions"]:
        out.append(_doc(f"conclusion:{c['id']}", f"我得出的认知结论（{_d(c.get('on_date'))}，领域 {c.get('domain') or ''}）：{c['title']}。" + _kv("依据与详情", c.get("body")),
                        _ts(c.get("on_date"), c.get("created_at")), [*A, "domain:认知"], "人生 · 认知结论"))
    for x in R["excerpts"]:
        out.append(_doc(f"excerpt:{x['id']}", f"我摘抄的句子（{_d(x.get('on_date'))}）：{x['text']}" + _kv("出处", x.get("source_ref")) + _kv("我的评注", x.get("comment"))
                        + (f"（标签：{x['tags']}）" if x.get("tags") else ""),
                        _ts(x.get("on_date"), x.get("created_at")), [*A, "domain:摘抄"], "人生 · 摘抄"))
    for doc in R["documents"]:   # 存放位置和备注不进
        out.append(_doc(f"document:{doc['id']}", "我的证件或合同：" + _join([doc["title"], _kv("类型", doc.get("kind")), _kv("持有人", doc.get("owner")),
                        _kv("签发", doc.get("issued_on")), _kv("到期", doc.get("expires_on"))]),
                        _ts(doc.get("created_at")), [*A, "domain:文档"], "人生 · 证件"))

    for m in mail_rows:
        if not m.get("summary"):
            continue
        name = re.sub(r"\s*<[^>]*>", "", m.get("sender") or "").strip().strip('"')
        name = m["sender_domain"] if (not name or "@" in name) else name
        when = _d(m["received_at"])
        out.append(_doc(f"mail:{m['message_id']}", _mask_mail(f"{when} 我收到一封邮件（{m['kind']}，来自 {name}，{m['sender_domain']}）：{m['summary']}"
                        + (f"。要我做：{m['action']}" if m.get("action") else "") + (f"，截止 {_d(m['due'])}" if m.get("due") else "")
                        + ("，我已处理" if m.get("done_at") else "")),
                        _ts(m["received_at"]), ["src:mail", "domain:邮件"], "人生 · 邮件摘要"))

    # 2026-11-26 记忆架构治本（阶段 1）：停止把 butler_notes 整表解密灌进思考层，
    # 彻底断绝「年轮镜像双份灌入 / 系统凭据抽乱码 / 未证实猜测回声链」。
    # 旧有 note:* 文档会在下轮同步时由对账删除逻辑自动从 Hindsight 清除。

    # 用户对「虹夏怎么理解他」表过态的那些（2026-11-10 用户：系统缺连接，各部分是孤立的）：确认过的、说不对并给了自己说法的。
    # 这样思考层重写洞察时知道哪些看法他认、哪些他否了。没确认的提议不进（只是猜测）；「别记这个」的不进（他不想留）。
    async with pool.acquire() as conn:
        for r in await conn.fetch(
            f"SELECT id, facet, text, prior_text, status, {portrait.CURRENT_CORRECTION_SQL}, decided_at, updated_at "
            "FROM portrait_with_source p WHERE status IN ('confirmed','corrected') ORDER BY id"
        ):
            label = portrait.FACETS[r["facet"]][0]
            if r["status"] == "confirmed":
                body = f"我确认过，这样理解我是对的（{label}）：{portrait.reading(r, sealer)}"
            else:
                body = f"有人这样理解我（{label}）：「{sealer.open(r['text'])}」。我说这不对"
                if r["correction"]:
                    body += f"，我自己的说法是：{sealer.open(r['correction'])}"
            out.append(_doc(f"portrait:{r['id']}", body, _ts(r["decided_at"], r["updated_at"]), ["src:alife", "domain:理解"], "人生 · 用户对「怎么理解我」的表态"))

    # 提纯白名单日摘要（Stage 3）：只进作息节律桶、粗粒度外出地名与活动汇总，严禁药名、经纬度、原始转写或 OCR 原文进 Hindsight
    async with pool.acquire() as conn:
        ld_rows = await conn.fetch(
            """SELECT local_day, features_sealed, computed_at FROM life_days
               WHERE local_day >= (SELECT coalesce(max(local_day), CURRENT_DATE) - 90 FROM life_days)
               ORDER BY local_day ASC"""
        )
        ep_rows = await conn.fetch(
            """SELECT local_day, kind, payload_sealed FROM life_episodes
               WHERE kind = 'outing'
                 AND local_day >= (SELECT coalesce(max(local_day), CURRENT_DATE) - 90 FROM life_days)
               ORDER BY start_at ASC"""
        )
    outings_by_day: dict[date, list[str]] = {}
    for er in ep_rows:
        try:
            ep_p = json.loads(sealer.open(er["payload_sealed"])) if er["payload_sealed"] else {}
        except Exception:  # noqa: BLE001
            ep_p = {}
        for pl in (ep_p.get("places") or [])[:4]:
            s_pl = str(pl or "").strip()
            if s_pl and not _SENSITIVE_LIFE_DIGEST_RE.search(s_pl):
                outings_by_day.setdefault(er["local_day"], []).append(s_pl)

    for lr in ld_rows:
        try:
            feat = json.loads(sealer.open(lr["features_sealed"])) if lr["features_sealed"] else {}
        except Exception:  # noqa: BLE001
            continue
        day_d: date = lr["local_day"]
        sl = feat.get("sleep") or {}
        metrics = feat.get("metrics") or {}
        parts: list[str] = []
        if sl.get("hours") is not None and not sl.get("is_partial"):
            bed_s = sl.get("bedtime_clock") or ""
            wake_s = sl.get("wake_clock") or ""
            span_s = f"（{bed_s}→{wake_s}）" if (bed_s and wake_s) else ""
            parts.append(f"睡眠 {sl['hours']} 小时{span_s}")
        steps_v = (metrics.get("steps") or {}).get("value")
        daylight_v = (metrics.get("daylight_min") or {}).get("value")
        ex_v = (metrics.get("exercise_min") or {}).get("value")
        if steps_v:
            parts.append(f"步数约 {int(round(float(steps_v)))} 步")
        if daylight_v:
            parts.append(f"日光下 {int(round(float(daylight_v)))} 分钟")
        if ex_v:
            parts.append(f"运动 {int(round(float(ex_v)))} 分钟")
        places_uniq = list(dict.fromkeys(outings_by_day.get(day_d) or []))[:4]
        if places_uniq:
            parts.append("外出经过：" + "、".join(places_uniq))
        if not parts:
            continue
        body = f"{day_d.isoformat()} 生活节律提纯摘要：" + "；".join(parts)
        if _SENSITIVE_LIFE_DIGEST_RE.search(body):
            body = _SENSITIVE_LIFE_DIGEST_RE.sub("", body)
        out.append(_doc(
            f"life_day:{day_d.isoformat()}",
            body,
            _ts(day_d, lr.get("computed_at")),
            [*A, "domain:生活节律"],
            "人生 · 每日节律提纯摘要",
        ))

    facts, closed = await fact_snapshot(nenrin)
    out.closed_facts = closed
    for f in facts:
        if f.get("category") not in NENRIN_CATS or not (f.get("project") in NENRIN_PROJECTS or f.get("category") == "decision"):
            continue
        out.append(_doc(f"nenrin:{f['id']}", f"（{f['project']} · {CAT.get(f['category'], f['category'])} · {f['evidence_date']}）{f['text']}",
                        _ts(f.get("evidence_date")), ["src:nenrin", f"project:{f['project']}"], "年轮 · 长期记忆事实"))
    unique = {d["document_id"]:d for d in out}
    out[:] = unique.values()
    return out


def content_hash(content: str) -> str:
    return hashlib.sha256(content.encode()).hexdigest()


# ---------- 同步 ----------

async def remote_docs(http: httpx.AsyncClient) -> dict[str, str]:
    """思考层里现有的文档：document_id → content_hash。"""
    out: dict[str, str] = {}
    offset = 0
    while True:
        page = await _call(http, "GET", "/documents", params={"limit": 500, "offset": offset})
        items = page.get("items") or []
        out.update({x["id"]: x.get("content_hash") or "" for x in items})
        if len(items) < 500:
            return out
        offset += 500


# ---------- 灌不进去的篇目：降级重试 ----------
# 2026-11-11 实测：journal:140、141、212 三篇日记每 30 分钟被重新提交一次，Hindsight 的抽取模型（经网关）对它们
# 一律返回「no choices」（内容被网关拦了），整篇存不进去：content_hash 永远对不上 → 每轮都「changed」→ 每轮都重提交 →
# 新材料进来的信号一直在刷，七份常驻洞察被反复标成 is_stale。原来的同步没有「这篇已经失败过」的概念，只会原样再试。
# 现在每次提交都在 settings 的 insight.attempts 里记一笔（文档编号 → 正文哈希、第几次、提交的是哪个版本）；
# 下一轮发现还没存进去（并且离上次提交已过 RETRY_AFTER，异步抽取要几分钟），就换更保守的版本重试，单独提交不拖累别的：
# 原文 → 前 1500 字 → 前 600 字 → 只留一句占位（编号、日期、「这一篇原文没能读取」）。占位也失败才认输（不再提交，报出来）。
# 降级后存进去的是降级版本的哈希，记在 attempt 里，对账时认它，循环就停了；原文改了（哈希变了）重新从头来。
ATTEMPTS_KEY = "insight.attempts"      # settings 里一行 JSON：{文档编号: {h, n, level, sent, at}}，只存「还没确认灌好」的
RETRY_AFTER = timedelta(minutes=20)
HEAD_CUTS = (1500, 600)
DEGRADED_NOTE = "（后面的部分思考层没读到，原文在人生里）"
RETAIN_OP_TYPES = frozenset({"retain", "batch_retain"})
CONSOLIDATION_OP_TYPES = frozenset({"consolidation"})
REFRESH_OP_TYPES = frozenset({"refresh_mental_model"})
MODEL_OVERDUE = timedelta(hours=24)

_CONTENT_FILTER_RE = re.compile(
    r"content[_ ]?filter|prohibited|safety|no choices|blocked by safety|responsibleaipolicyviolation",
    re.I,
)
_STRONG_UPSTREAM_RE = re.compile(
    r"model_not_found|unknown provider|invalid[_ ]api[_ ]key|unauthorized|forbidden|"
    r"insufficient_quota|rate[_ ]?limit|too many requests|model_cooldown|resource_exhausted|"
    r"auth_unavailable|no auth available|"
    r"(?:error code|status(?:_code)?|http)[_ :=]*(?:401|403|429|499|5\d\d)\b",
    re.I,
)
_UPSTREAM_SYSTEMIC_RE = re.compile(
    r"model[^.\n]{0,40}not found|does not exist|invalid[_ ]model|unsupported model|"
    r"no available (?:channel|provider|model)|"
    r"authenticationerror|permissiondeniederror|ratelimiterror|internalservererror|"
    r"apiconnectionerror|apitimeouterror|badrequesterror|timeouterror|sslwantreaderror|"
    r"connection error|context canceled|quota exceeded|service unavailable|bad gateway|gateway timeout|"
    r"internal server error|connection refused|connecterror|timed out|"
    r"(?:error code|status(?:_code)?|http)[_ :=]*400\b",
    re.I,
)


def is_upstream_error(message: str | None) -> bool:
    """判断 Hindsight /operations 的错误是否属于上游模型/鉴权/网关系统性故障（而非单篇内容拦截）。"""
    text = (message or "").strip()
    if not text:
        return False
    if _STRONG_UPSTREAM_RE.search(text):
        return True
    if _CONTENT_FILTER_RE.search(text):
        return False
    return bool(_UPSTREAM_SYSTEMIC_RE.search(text))


def _op_time(op: dict[str, Any]) -> datetime | None:
    return _when(op.get("updated_at")) or _when(op.get("created_at"))


async def _inspect_operations(http: httpx.AsyncClient) -> dict[str, Any]:
    """查看 Hindsight 近期后台操作，感知文档抽取与常驻洞察刷新是否遇到上游系统性失败。"""
    state: dict[str, Any] = {
        "retain_error": None,
        "retain_fail_at": None,
        "retain_last_sys_fail_at": None,
        "retain_busy": False,
        "refresh_error": None,
        "refresh_fail_at": None,
        "refresh_failed": False,
        "refresh_busy": False,
    }
    try:
        data = await _call(http, "GET", "/operations", params={"limit": 50})
    except InsightError as exc:
        if "返回 404" in str(exc):
            return state
        raise
    ops = list(data.get("operations") or [])
    if not ops:
        return state
    indexed = list(enumerate(ops))
    if any(_op_time(op) is not None for op in ops):
        epoch = datetime.min.replace(tzinfo=timezone.utc)
        indexed.sort(key=lambda pair: (_op_time(pair[1]) or epoch, -pair[0]), reverse=True)
    retain_settled = False
    consolidation_settled = False
    refresh_settled = False
    consolidation_error: str | None = None
    consolidation_fail_at: datetime | None = None
    for _, op in indexed:
        kind = str(op.get("operation_type") or op.get("task_type") or "")
        status = str(op.get("status") or "").lower()
        err = str(op.get("error_message") or op.get("error") or "").strip()
        ts = _op_time(op)
        if kind in RETAIN_OP_TYPES:
            if status in ("pending", "processing"):
                state["retain_busy"] = True
            elif status in ("completed", "failed"):
                if status == "failed" and is_upstream_error(err) and state["retain_last_sys_fail_at"] is None:
                    state["retain_last_sys_fail_at"] = ts
                if not retain_settled:
                    retain_settled = True
                    if status == "failed" and is_upstream_error(err):
                        state["retain_error"] = err[:360]
                        state["retain_fail_at"] = ts
        elif kind in CONSOLIDATION_OP_TYPES:
            if status in ("completed", "failed") and not consolidation_settled:
                consolidation_settled = True
                if status == "failed" and is_upstream_error(err):
                    consolidation_error = err[:360]
                    consolidation_fail_at = ts
        elif kind in REFRESH_OP_TYPES:
            if status in ("pending", "processing"):
                state["refresh_busy"] = True
            elif status in ("completed", "failed") and not refresh_settled:
                refresh_settled = True
                if status == "failed":
                    state["refresh_failed"] = True
                    state["refresh_fail_at"] = ts
                    if is_upstream_error(err):
                        state["refresh_error"] = err[:360]
    if not state["retain_error"] and consolidation_error:
        state["retain_error"] = consolidation_error
        state["retain_fail_at"] = consolidation_fail_at
    return state


def variants(doc: dict[str, Any]) -> list[dict[str, Any]]:
    """一篇文档从原文到最保守的几个版本。原文足够短的话，不出「截短」版本（截了等于没截）。"""
    out = [doc]
    full = doc["content"]
    for n in HEAD_CUTS:
        if len(full) > n + 80:
            out.append({**doc, "content": full[:n].rstrip() + DEGRADED_NOTE, "tags": [*doc["tags"], "degraded:head"]})
    when = (doc.get("timestamp") or "")[:10]
    stub = f"{when + ' ' if when else ''}{doc.get('context') or '一篇记录'}：这一篇的原文思考层没能读取（被模型网关拦了），只记下有这么一篇，原文在人生里。"
    out.append({**doc, "content": stub, "tags": [*doc["tags"], "degraded:stub"]})
    return out


async def load_attempts(pool: asyncpg.Pool) -> dict[str, dict[str, Any]]:
    async with pool.acquire() as conn:
        raw = await conn.fetchval("SELECT value FROM settings WHERE key=$1", ATTEMPTS_KEY)
    try:
        data = json.loads(raw) if raw else {}
    except ValueError:
        data = {}
    return data if isinstance(data, dict) else {}


async def save_attempts(pool: asyncpg.Pool, att: dict[str, dict[str, Any]]) -> None:
    async with pool.acquire() as conn:
        await conn.execute("""INSERT INTO settings(key, value, updated_by) VALUES ($1, $2, 'insight')
                              ON CONFLICT (key) DO UPDATE SET value=EXCLUDED.value, updated_at=now()""", ATTEMPTS_KEY, json.dumps(att, ensure_ascii=False))


def _accepts(doc: dict[str, Any], state: dict[str, Any] | None) -> set[str]:
    """思考层里这篇的哈希是哪些算「已经灌好了」：原文的；以及（原文没变时）上次降级提交的那个版本的。"""
    h = content_hash(doc["content"])
    return {h, state["sent"]} if state and state.get("h") == h and state.get("sent") else {h}


def _exhausted(doc: dict[str, Any], state: dict[str, Any]) -> bool:
    return state.get("h") == content_hash(doc["content"]) and int(state.get("level", 0)) >= len(variants(doc)) - 1


async def sync(pool: asyncpg.Pool, nenrin: NenrinClient, sealer: Sealer, settings: Settings, *, limit: int = 120, dry_run: bool = False,
               transport: httpx.AsyncBaseTransport | None = None, now: datetime | None = None) -> dict[str, Any]:
    """把变了的文档重新存进思考层，人生里已经没有的删掉。limit 是这一轮最多存几篇（每篇要调一次模型）。"""
    if not enabled(settings):
        return {"ok": False, "error": "没配 HAKONIWA_INSIGHT_URL，思考层没开"}
    async with pool.acquire() as lock_conn:   # 定时器和手动同时跑会把同一批各存一遍（每篇都调模型），库层面只放一轮
        if not await lock_conn.fetchval("SELECT pg_try_advisory_lock(hashtext('alife.insight.sync'))"):
            return {"ok": True, "skipped": "另一轮同步正在跑"}
        try:
            return await _sync(pool, nenrin, sealer, settings, limit, dry_run, transport, now or datetime.now(timezone.utc))
        finally:
            await lock_conn.execute("SELECT pg_advisory_unlock(hashtext('alife.insight.sync'))")


async def _sync(pool: asyncpg.Pool, nenrin: NenrinClient, sealer: Sealer, settings: Settings, limit: int, dry_run: bool,
                transport: httpx.AsyncBaseTransport | None, now: datetime) -> dict[str, Any]:
    docs = await collect(pool, nenrin, sealer)
    want = {d["document_id"]: d for d in docs}
    att = await load_attempts(pool)
    retried: list[str] = []
    pending: list[str] = []
    submitted = 0
    async with client(settings, transport) as http:
        ops = await _inspect_operations(http)
        have = await remote_docs(http)
        changed = [d for d in docs if have.get(d["document_id"]) not in _accepts(d, att.get(d["document_id"]))]
        removed = sorted(k for k in have if k.startswith(PREFIXES) and k not in want and
                         (not k.startswith("nenrin:") or k.removeprefix("nenrin:") in {str(i) for i in getattr(docs, "closed_facts", set())}))
        # 先把冷却中与已放弃文档踢出排队，再按 limit 切片，防止队首坏文档长期饿死后面新文档
        actionable: list[dict[str, Any]] = []
        for d in changed:
            did, h = d["document_id"], content_hash(d["content"])
            st = att.get(did)
            if st and st.get("h") == h:
                at = _when(st.get("at"))
                if at and now - at < RETRY_AFTER:
                    pending.append(did)   # 上次刚提交，异步抽取还没出结果，先别当失败
                    continue
                if _exhausted(d, st):
                    continue              # 占位版也没存进去：不再提交，留着等人看（返回里的 gave_up）
            actionable.append(d)
        gave_up = sorted(k for k, st in att.items() if k in want and _exhausted(want[k], st) and have.get(k) not in _accepts(want[k], st))
        if ops["retain_error"]:
            # 上游模型/鉴权/网关系统性故障：冻结降级阶梯与远端删除，绝不把正常记录误标成 gave_up；
            # 超过冷却且无在途抽取时仅发 1 篇原文探针（不写 insight.attempts），修好模型后下一轮自动自愈。
            probed: list[str] = []
            probe_doc = actionable[0] if actionable else (changed[0] if changed else None)
            fail_at = ops["retain_fail_at"]
            if not dry_run and probe_doc is not None and not ops["retain_busy"] and fail_at is not None and now - fail_at >= RETRY_AFTER:
                await _call(http, "POST", "/memories", json={"items": [probe_doc], "async": True})
                probed.append(probe_doc["document_id"])
                submitted = 1
            log.warning("思考层上游模型/网关异常，中止降级与同步：%s", ops["retain_error"])
            return {
                "ok": False,
                "error": f"思考层上游模型/网关异常，已暂停降级与同步：{ops['retain_error']}",
                "upstream_error": ops["retain_error"],
                "total": len(docs),
                "changed": len(changed),
                "submitted": submitted,
                "probed": probed,
                "left": len(actionable),
                "removed": 0,
                "would_remove": len(removed),
                "changed_ids": [d["document_id"] for d in actionable[:limit]][:50],
                "retried": [],
                "pending": pending,
                "gave_up": gave_up,
            }
        todo = actionable[:limit]
        last_sys_fail = ops["retain_last_sys_fail_at"]
        if not dry_run:
            fresh: list[dict[str, Any]] = []
            for d in todo:
                did, h = d["document_id"], content_hash(d["content"])
                st = att.get(did)
                at = _when(st.get("at")) if st else None
                # 刚从上游系统性故障恢复时，之前停在 level=0 的文档是被上游误伤，重新以原文提交而不降级
                retrying_after_upstream = bool(st and st.get("h") == h and int(st.get("level", 0)) == 0 and last_sys_fail and at and at <= last_sys_fail)
                if not st or st.get("h") != h or retrying_after_upstream:
                    fresh.append(d)
                    att[did] = {"h": h, "n": 1, "level": 0, "sent": h, "at": now.isoformat()}
                    continue
                vs = variants(d)
                level = min(int(st.get("level", 0)) + 1, len(vs) - 1)
                await _call(http, "POST", "/memories", json={"items": [vs[level]], "async": True})   # 确认提交成功后再推进降级阶梯，临时网关故障不砖化原文
                att[did] = {"h": h, "n": int(st.get("n", 1)) + 1, "level": level, "sent": content_hash(vs[level]["content"]), "at": now.isoformat()}
                retried.append(did)
                submitted += 1
            for i in range(0, len(fresh), 20):
                await _call(http, "POST", "/memories", json={"items": fresh[i:i + 20], "async": True})
                submitted += len(fresh[i:i + 20])
            for k in removed:
                await _call(http, "DELETE", f"/documents/{k}")
            # 按原文灌好了的、人生里已经没有的：记录不用留了（上面刚提交的不在 have 里，会留着到下一轮对账）
            att = {k: st for k, st in att.items() if k in want and have.get(k) != st.get("h")}
            await save_attempts(pool, att)
    gave_up = sorted(k for k, st in att.items() if k in want and _exhausted(want[k], st) and have.get(k) not in _accepts(want[k], st) and k not in retried)
    return {"ok": True, "total": len(docs), "changed": len(changed), "submitted": submitted,
            "left": max(0, len(actionable) - len(todo)), "removed": 0 if dry_run else len(removed), "would_remove": len(removed),
            "changed_ids": [d["document_id"] for d in todo][:50], "retried": retried, "pending": pending, "gave_up": gave_up}


def _when(v: Any) -> datetime | None:
    try:
        return datetime.fromisoformat(str(v).replace("Z", "+00:00")) if v else None
    except ValueError:
        return None


async def ensure_models(settings: Settings, *, refresh: bool = True, now: datetime | None = None, force: bool = False,
                        transport: httpx.AsyncBaseTransport | None = None) -> dict[str, Any]:
    """补建缺的常驻洞察；落后于新材料（is_stale）且上次重写超过 12 小时的，排队重写一次（每次重写都要调深度模型几分钟）。"""
    if not enabled(settings):
        return {"ok": False, "error": "没配 HAKONIWA_INSIGHT_URL，思考层没开"}
    now = now or datetime.now(timezone.utc)
    created, refreshed = [], []
    async with client(settings, transport) as http:
        ops = await _inspect_operations(http)
        have = {m["id"]: m for m in (await _call(http, "GET", "/mental-models")).get("items", [])}
        need_refresh: list[str] = []
        stale_ids: list[str] = []
        overdue_stale = 0
        existing = 0
        for mid, name, q in MODELS:
            if mid not in have:
                if not ops["refresh_error"]:
                    await _call(http, "POST", "/mental-models", json={"id": mid, "name": name, "source_query": q, "max_tokens": BRIEF_MAX_TOKENS if mid == BRIEF_ID else MODEL_MAX_TOKENS})
                    created.append(mid)
                continue
            existing += 1
            m = have[mid]
            last = _when(m.get("last_refreshed_at"))
            if m.get("is_stale"):
                stale_ids.append(mid)
                if last is None or now - last >= MODEL_OVERDUE:
                    overdue_stale += 1
            if refresh and m.get("is_stale") and (force or last is None or now - last >= REFRESH_EVERY):   # force：线上修复时绕过 12 小时间隔
                need_refresh.append(mid)
        if ops["refresh_error"]:
            fail_at = ops["refresh_fail_at"]
            if force:
                for mid in need_refresh:
                    await _call(http, "POST", f"/mental-models/{mid}/refresh", json={})
                    refreshed.append(mid)
            elif need_refresh and not ops["refresh_busy"] and fail_at is not None and now - fail_at >= RETRY_AFTER:
                probe_mid = BRIEF_ID if BRIEF_ID in need_refresh else need_refresh[0]
                await _call(http, "POST", f"/mental-models/{probe_mid}/refresh", json={})
                refreshed.append(probe_mid)
            return {
                "ok": False,
                "error": f"常驻洞察上游模型/网关异常：{ops['refresh_error']}",
                "upstream_error": ops["refresh_error"],
                "created": created,
                "refreshed": refreshed,
                "stale": stale_ids,
            }
        for mid in need_refresh:
            await _call(http, "POST", f"/mental-models/{mid}/refresh", json={})
            refreshed.append(mid)
        if existing == len(MODELS) and overdue_stale == len(MODELS) and ops["refresh_failed"]:
            return {
                "ok": False,
                "error": "全部常驻洞察持续刷新失败且已过时",
                "created": created,
                "refreshed": refreshed,
                "stale": stale_ids,
            }
    return {"ok": True, "created": created, "refreshed": refreshed}


async def _doc_status(http: httpx.AsyncClient, doc_id: str, op_id: str | None, *, timeout: float, sleep: Any) -> str:
    """提交一篇之后等结果：存进去了返回 "stored"，抽取失败返回 "failed"，等到超时返回 "timeout"。"""
    waited = 0.0
    while True:
        try:
            await _call(http, "GET", f"/documents/{doc_id}")
            return "stored"
        except InsightError as exc:
            if "404" not in str(exc):
                raise
        if op_id:
            try:
                op = await _call(http, "GET", f"/operations/{op_id}")
                if str(op.get("status") or "") == "failed":
                    err = str(op.get("error_message") or op.get("error") or "")
                    if is_upstream_error(err):
                        raise InsightError(f"思考层上游模型/网关异常：{err[:360]}")
                    return "failed"
            except InsightError as exc:
                if "上游模型/网关异常" in str(exc):
                    raise
                pass   # 查不到操作状态就只看文档在不在
        if waited >= timeout:
            return "timeout"
        await sleep(5.0)
        waited += 5.0


async def _wait_idle(http: httpx.AsyncClient, *, timeout: float, sleep: Any) -> bool:
    """等后台没有排队或进行中的操作（抽取、合成）。"""
    waited = 0.0
    while True:
        busy = 0
        for status in ("pending", "processing"):
            ops = (await _call(http, "GET", "/operations", params={"status": status, "limit": 100})).get("operations") or []
            busy += len(ops)
        if not busy:
            return True
        if waited >= timeout:
            return False
        await sleep(10.0)
        waited += 10.0


async def repair(pool: asyncpg.Pool, nenrin: NenrinClient, sealer: Sealer, settings: Settings, *, only: str = "journal:", attempt_timeout: float = 240.0,
                 settle_timeout: float = 1200.0, apply: bool = True, transport: httpx.AsyncBaseTransport | None = None, sleep: Any = asyncio.sleep) -> dict[str, Any]:
    """线上一次性修复（幂等）：思考层里缺的日记（按 only 前缀），一篇一篇走降级阶梯灌进去（等每篇出结果再决定下一级），
    灌完等后台安静，再把落后的常驻洞察全部立刻重写（绕过 12 小时间隔）并等到都不落后。已经齐了就什么都不做。
    返回里只有编号和数量，没有正文。"""
    if not enabled(settings):
        return {"ok": False, "error": "没配 HAKONIWA_INSIGHT_URL，思考层没开"}
    async with pool.acquire() as lock_conn:   # 和定时同步用同一把锁：修复期间定时器那一轮会跳过，不会两边各提交一遍
        if not await lock_conn.fetchval("SELECT pg_try_advisory_lock(hashtext('alife.insight.sync'))"):
            return {"ok": False, "error": "定时同步正在跑，几分钟后再试（或先 systemctl --user stop hakoniwa-insight.timer）"}
        try:
            return await _repair(pool, nenrin, sealer, settings, only, attempt_timeout, settle_timeout, apply, transport, sleep)
        finally:
            await lock_conn.execute("SELECT pg_advisory_unlock(hashtext('alife.insight.sync'))")


async def _repair(pool: asyncpg.Pool, nenrin: NenrinClient, sealer: Sealer, settings: Settings, only: str, attempt_timeout: float,
                  settle_timeout: float, apply: bool, transport: httpx.AsyncBaseTransport | None, sleep: Any) -> dict[str, Any]:
    docs = await collect(pool, nenrin, sealer)
    att = await load_attempts(pool)
    out: dict[str, Any] = {"ok": True, "missing": [], "stored": {}, "failed": [], "models_stale_before": [], "models_stale_after": [], "idle": None}
    async with client(settings, transport, timeout=60.0) as http:
        have = await remote_docs(http)
        todo = [d for d in docs if d["document_id"].startswith(only) and have.get(d["document_id"]) not in _accepts(d, att.get(d["document_id"]))]
        out["missing"] = [d["document_id"] for d in todo]
        gone = sorted(k for k in have if k.startswith(only) and k not in {d["document_id"] for d in docs})   # 人生里已经没有了（比如同日合并掉的日记）
        out["removed"] = gone
        if not apply:
            out["would_repair"] = out["missing"]
            return out
        for k in gone:
            await _call(http, "DELETE", f"/documents/{k}")
        for d in todo:
            did, h = d["document_id"], content_hash(d["content"])
            vs = variants(d)
            for level, v in enumerate(vs):
                r = await _call(http, "POST", "/memories", json={"items": [v], "async": True})
                status = await _doc_status(http, did, r.get("operation_id"), timeout=attempt_timeout, sleep=sleep)
                if status == "stored":
                    att[did] = {"h": h, "n": level + 1, "level": level, "sent": content_hash(v["content"]), "at": datetime.now(timezone.utc).isoformat()}
                    out["stored"][did] = ["full", *[f"head{n}" for n in HEAD_CUTS if len(d["content"]) > n + 80], "stub"][level]
                    break
            else:
                out["failed"].append(did)
                att[did] = {"h": h, "n": len(vs), "level": len(vs) - 1, "sent": content_hash(vs[-1]["content"]), "at": datetime.now(timezone.utc).isoformat()}
        for did, how in out["stored"].items():
            if how == "full":
                att.pop(did, None)   # 原文灌好了，不用留记录
        await save_attempts(pool, att)
        out["idle"] = await _wait_idle(http, timeout=settle_timeout, sleep=sleep)
    out["models_stale_before"] = [m["id"] for m in (await _models_state(settings, transport)) if m["stale"]]
    await ensure_models(settings, refresh=True, force=True, transport=transport)
    waited = 0.0
    while waited <= settle_timeout:
        stale = [m["id"] for m in (await _models_state(settings, transport)) if m["stale"]]
        if not stale:
            break
        await sleep(15.0)
        waited += 15.0
    out["models_stale_after"] = [m["id"] for m in (await _models_state(settings, transport)) if m["stale"]]
    return out


async def _models_state(settings: Settings, transport: httpx.AsyncBaseTransport | None) -> list[dict[str, Any]]:
    async with client(settings, transport) as http:
        items = (await _call(http, "GET", "/mental-models")).get("items", [])
    want = {m[0] for m in MODELS}
    return [{"id": m["id"], "stale": bool(m.get("is_stale"))} for m in items if m["id"] in want]


STUCK_AFTER = timedelta(minutes=30)
UNSTICK_TYPES = ("consolidation", "refresh_mental_model")   # 取消了不丢东西：没合成的下一轮重排，洞察下一轮重写。存储类的不碰（会留半截文档）


async def unstick(settings: Settings, *, now: datetime | None = None, dry_run: bool = False,
                  transport: httpx.AsyncBaseTransport | None = None) -> dict[str, Any]:
    """取消卡住的后台操作。Hindsight 重启时正在跑的那一轮会一直停在 processing，同一个库后面的合成就一直排队，
    而且什么都不报（2026-11-08 因此停了 18 小时，年轮 ref）。正常跑着的操作每几十秒更新一次进度，
    所以合成或重写洞察超过 30 分钟没有任何进度更新，就当它卡住了。"""
    if not enabled(settings):
        return {"ok": False, "error": "没配 HAKONIWA_INSIGHT_URL，思考层没开"}
    now = now or datetime.now(timezone.utc)
    cancelled = []
    async with client(settings, transport) as http:
        ops = (await _call(http, "GET", "/operations", params={"status": "processing", "limit": 100})).get("operations") or []
        for op in ops:
            kind = op.get("operation_type") or op.get("task_type")
            if kind not in UNSTICK_TYPES:
                continue
            seen = [t for t in (_when(op.get("updated_at")), _when((op.get("progress") or {}).get("at")), _when(op.get("created_at"))) if t]
            if not seen or now - max(seen) < STUCK_AFTER:
                continue
            if not dry_run:
                await _call(http, "DELETE", f"/operations/{op['id']}")
            cancelled.append({"id": op["id"], "type": kind, "idle_minutes": int((now - max(seen)).total_seconds() // 60)})
    if cancelled:
        log.warning("思考层：取消了卡住的后台操作 %s", cancelled)
    return {"ok": True, "cancelled": cancelled}


# ---------- 给虹夏读 ----------

async def brief(
    settings: Settings,
    *,
    now: datetime | None = None,
    transport: httpx.AsyncBaseTransport | None = None,
    pool: asyncpg.Pool | None = None,
    sealer: Sealer | None = None,
) -> str:
    """速写正文，给系统提示用。native 模式下直读箱庭加密表 native_insights；hindsight 模式下读 Hindsight 容器。"""
    if not enabled(settings):
        return ""
    if uses_native(settings) and pool is not None and sealer is not None:
        try:
            return await native_memory.read_brief(pool, sealer)
        except Exception as exc:  # noqa: BLE001
            log.info("原生速写取不到：%s", str(exc)[:120])
            return ""
    if not settings.insight_url:
        return ""
    now = now or datetime.now(timezone.utc)
    key = f"{settings.insight_url}|{settings.insight_bank}"
    hit = _brief_cache.get(key)
    if hit and now - hit[0] < BRIEF_CACHE:
        return hit[1]
    try:
        async with client(settings, transport, timeout=3.0) as http:
            text = str((await _call(http, "GET", f"/mental-models/{BRIEF_ID}")).get("content") or "").strip()
    except Exception as exc:  # noqa: BLE001 — 临时取不到不缓存空串，下次立刻重试
        log.info("思考层速写取不到：%s", str(exc)[:120])
        return ""
    text = text[:BRIEF_LIMIT] + ("…" if len(text) > BRIEF_LIMIT else "")
    _brief_cache[key] = (now, text)
    return text


async def models(
    settings: Settings,
    model_id: str | None = None,
    transport: httpx.AsyncBaseTransport | None = None,
    *,
    pool: asyncpg.Pool | None = None,
    sealer: Sealer | None = None,
    nenrin: Any = None,
    ask: native_memory.AskFn | None = None,
    today_d: date | None = None,
) -> dict[str, Any]:
    if not enabled(settings):
        return {"ok": False, "error": "思考层没开"}
    if uses_native(settings) and pool is not None and sealer is not None:
        return await native_memory.read_models(pool, sealer, model_id, nenrin=nenrin, ask=ask, today_d=today_d)
    if not settings.insight_url:
        return {"ok": False, "error": "思考层没开"}
    async with client(settings, transport) as http:
        if model_id:
            m = await _call(http, "GET", f"/mental-models/{model_id}")
            return {"id": m["id"], "name": m.get("name"), "question": m.get("source_query"), "content": m.get("content") or "",
                    "refreshed_at": m.get("last_refreshed_at"), "stale": bool(m.get("is_stale"))}
        items = (await _call(http, "GET", "/mental-models")).get("items", [])
    return {"models": [{"id": m["id"], "name": m.get("name"), "question": m.get("source_query"), "refreshed_at": m.get("last_refreshed_at"),
                        "stale": bool(m.get("is_stale"))} for m in items],
            "note": "给 id 才返回全文。内容是思考层根据记录综合出来的看法，带证据但不是用户亲口说的；用户问到时说清是「从记录里看出来的」。"}


async def recall(
    settings: Settings,
    query: str,
    limit: int = 10,
    transport: httpx.AsyncBaseTransport | None = None,
    *,
    pool: asyncpg.Pool | None = None,
    sealer: Sealer | None = None,
) -> dict[str, Any]:
    if not enabled(settings):
        return {"ok": False, "error": "思考层没开"}
    if uses_native(settings) and pool is not None and sealer is not None:
        async with pool.acquire() as conn:
            try:
                return await native_memory.recall(conn, sealer, settings, query, limit=limit, transport=transport)
            except native_memory.NativeMemoryError as exc:
                raise InsightError(str(exc)) from exc
    if not settings.insight_url:
        return {"ok": False, "error": "思考层没开"}
    async with client(settings, transport, timeout=90.0) as http:
        r = await _call(http, "POST", "/memories/recall", json={"query": query, "max_tokens": 8192})
    out = []
    for x in (r.get("results") or [])[:max(1, min(limit, 25))]:
        out.append({"type": x.get("type"), "text": x.get("text"), "when": x.get("occurred_start") or x.get("mentioned_at"),
                    "source": x.get("document_id")})
    return {"results": out,
            "note": "type=observation 是思考层合成的认识，world/experience 是从原始记录抽出的事实；source 是人生或年轮里的原记录（比如 journal:12、goal:2、nenrin:1080、mail:…），要核实时去原记录看。"}


# ---------- 思考层读出来的 → 待用户确认的理解 ----------
# 2026-11-10 连接：思考层能看全部封存材料，常驻洞察是它读完写好的；虹夏的理解要用户确认才算数。
# 这里把前者变成后者的候选，省掉每次重读全部日记（backfill understand 只在回填后手动跑一次用）。
# 把关还是 portrait.propose_from_history 那一套：只限不会过期的类别，至少两条依据出自相隔 30 天以上、真有日记的日子，只是提议。

PROPOSE_MODELS = ("desire", "patterns", "shaping", "people", "gaps", "mainline")
PROPOSE_BUDGET = 120_000
PROPOSE_KEY = "insight.proposed_on"
PROPOSE_SYSTEM = """下面是「思考层」读完一个人的全部记录后写的几份长期看法，里面引了他日记的日期和话。他的陪伴者想理解他，但只有他自己点头的才算数。
请从这些看法里挑出最值得拿去问他「是不是这样」的几条。输出 JSON，不输出别的。
{"items": [{"facet": "类别", "text": "一句话，不超过 80 字，一条只说一件事", "quotes": [{"date": "看法里引的那篇日记的日期 YYYY-MM-DD", "text": "那篇里的原话，或者那篇写的意思"}, {"date": "另一篇的日期", "text": "…"}]}]}
facet 只能是：drive（什么让他有劲、没劲）/ want（想要的）/ puzzle（一直没想清的事）/ people（重要的人）/ health（身体和精神）/ money（和钱的关系）/ intimate（亲密关系）。
规则：
- 每条至少两条依据，来自相隔一个月以上的不同日记，日期必须是看法里明确引到的；看法里没给日期的不要用。
- text 用他自己的词转述，不诊断、不贴标签、不给建议。
- 「已经有的」里说过的不要重复；「他说过不对或别记的」不要再提，换个说法也不行。
- 最多 {limit} 条，宁缺毋滥；没有合适的就给空数组。"""


async def propose(pool: asyncpg.Pool, sealer: Sealer, settings: Settings, ask: Any, today: date, *, limit: int = 3, force: bool = False,
                  transport: httpx.AsyncBaseTransport | None = None) -> dict[str, Any]:
    """从常驻洞察里挑候选，写成待用户确认的理解。一天最多跑一次；没确认的已经挂满就不跑（不白调模型）。"""
    if not enabled(settings):
        return {"ok": False, "error": "思考层没开"}
    async with pool.acquire() as conn:
        if not force and await conn.fetchval("SELECT value FROM settings WHERE key=$1", PROPOSE_KEY) == today.isoformat():
            return {"ok": True, "skipped": "今天跑过了"}
        room = min(max(1, limit), portrait.HISTORY_OPEN_MAX - await portrait.history_open(conn))
        if room <= 0:
            return {"ok": True, "skipped": f"还有 {portrait.HISTORY_OPEN_MAX} 条没确认，等用户看完"}
        have, declined = [], []
        for r in await conn.fetch("SELECT text, status FROM portrait_items WHERE status IN ('proposed','confirmed','corrected','dropped') ORDER BY id"):
            (declined if r["status"] in ("corrected", "dropped") else have).append(sealer.open(r["text"]))
    parts: list[str] = []
    if uses_native(settings):
        for mid in (*PROPOSE_MODELS, BRIEF_ID):
            try:
                m = await native_memory.read_models(pool, sealer, mid)
            except Exception:  # noqa: BLE001
                continue
            if (m.get("content") or "").strip():
                parts.append(f"## {m.get('name') or mid}\n{m['content'].strip()[: PROPOSE_BUDGET // len(PROPOSE_MODELS)]}")
    else:
        async with client(settings, transport) as http:
            for mid in PROPOSE_MODELS:
                try:
                    m = await _call(http, "GET", f"/mental-models/{mid}")
                except Exception:  # noqa: BLE001 — 哪份取不到就少看一份
                    continue
                if (m.get("content") or "").strip():
                    parts.append(f"## {m.get('name') or mid}\n{m['content'].strip()[: PROPOSE_BUDGET // len(PROPOSE_MODELS)]}")
    if not parts:
        return {"ok": True, "skipped": "常驻洞察还没写出来"}
    user = "\n\n".join(parts)
    if have:
        user += "\n\n已经有的（不要重复）：\n" + "\n".join(f"- {t}" for t in have)
    if declined:
        user += "\n\n他说过不对或别记的（不要再提）：\n" + "\n".join(f"- {t}" for t in declined)
    text, tin, tout = await ask(PROPOSE_SYSTEM.replace("{limit}", str(room)), user)
    start, end = text.find("{"), text.rfind("}")
    try:
        items = json.loads(text[start:end + 1]).get("items") if start >= 0 and end > start else None
    except (ValueError, AttributeError):
        items = None
    out: dict[str, Any] = {"ok": True, "models": len(parts), "proposed": [], "rejected": [], "tokens_in": tin, "tokens_out": tout}
    async with pool.acquire() as conn:
        for it in (items if isinstance(items, list) else [])[:room]:
            if not isinstance(it, dict):
                continue
            try:
                item = await portrait.propose_from_history(conn, sealer, str(it.get("facet") or ""), str(it.get("text") or ""),
                                                           it.get("quotes") if isinstance(it.get("quotes"), list) else [], today)
            except portrait.PortraitError as exc:
                out["rejected"].append({"facet": str(it.get("facet") or ""), "why": str(exc)[:80]})
                continue
            out["proposed"].append({"id": item["id"], "facet": item["facet"]})
        await conn.execute("""INSERT INTO settings(key, value, updated_by) VALUES ($1, $2, 'insight')
                              ON CONFLICT (key) DO UPDATE SET value=excluded.value, updated_by=excluded.updated_by, updated_at=now()""", PROPOSE_KEY, today.isoformat())
    return out


# ---------- 思考层模型配置单一真源同步（设置页 -> hindsight.env） ----------
# 思考层（Hindsight）的抽取走日常模型（留空跟深想）、反思与常驻洞察走深想模型，
# 与设置页保持同一份真源，避免独立 env 文件漂移或残留已下线模型。

_HINDSIGHT_ENV_KEYS = (
    "HINDSIGHT_API_LLM_PROVIDER",
    "HINDSIGHT_API_LLM_BASE_URL",
    "HINDSIGHT_API_LLM_API_KEY",
    "HINDSIGHT_API_LLM_MODEL",
    "HINDSIGHT_API_REFLECT_LLM_MODEL",
    "HINDSIGHT_API_MENTAL_MODEL_REFRESH_LLM_MODEL",
)


def hindsight_env_updates(cfg: Any) -> dict[str, str]:
    """根据箱庭模型配置计算思考层（Hindsight）应当生效的 6 个 LLM 环境变量。"""
    model_extract = str(cfg.model(False) or "").strip()
    model_reflect = str(cfg.model(True) or "").strip()
    provider = "anthropic" if str(getattr(cfg, "kind", "") or "").strip() == "anthropic" else "openai"
    return {
        "HINDSIGHT_API_LLM_PROVIDER": provider,
        "HINDSIGHT_API_LLM_BASE_URL": str(getattr(cfg, "base_url", "") or "").strip().rstrip("/"),
        "HINDSIGHT_API_LLM_API_KEY": str(getattr(cfg, "api_key", "") or "").strip(),
        "HINDSIGHT_API_LLM_MODEL": model_extract,
        "HINDSIGHT_API_REFLECT_LLM_MODEL": model_reflect,
        "HINDSIGHT_API_MENTAL_MODEL_REFRESH_LLM_MODEL": model_reflect,
    }


def _env_file_path(settings: Settings) -> Path | None:
    raw = str(getattr(settings, "insight_env_file", "") or "").strip()
    if not raw:
        return None
    return Path(raw).expanduser()


def _parse_env_file(path: Path) -> dict[str, str]:
    out: dict[str, str] = {}
    for ln in path.read_text(encoding="utf-8").splitlines():
        s = ln.strip()
        if not s or s.startswith("#") or "=" not in ln:
            continue
        k, v = ln.split("=", 1)
        out[k.strip()] = v.strip()
    return out


def read_runtime_status(settings: Settings, cfg: Any | None = None) -> dict[str, Any]:
    """只读读取思考层当前实际运行的非敏感模型配置，并与箱庭设置页核对是否一致（绝不返回 API Key）。"""
    on = enabled(settings)
    native = uses_native(settings)
    want = hindsight_env_updates(cfg) if (cfg is not None and not native) else None
    out: dict[str, Any] = {
        "enabled": on,
        "backend": "native" if native else ("hindsight" if on else "off"),
        "env_managed": False,
        "in_sync": True if (on and native) else None,
        "drifted": [],
        "configured": {
            "extract": want["HINDSIGHT_API_LLM_MODEL"],
            "reflect": want["HINDSIGHT_API_REFLECT_LLM_MODEL"],
        } if want else None,
        "runtime": None,
    }
    if not on or native:
        return out
    env_path = _env_file_path(settings)
    if env_path is None or not env_path.is_file():
        return out
    try:
        cur = _parse_env_file(env_path)
    except OSError as exc:
        out["error"] = f"读取思考层配置失败：{type(exc).__name__}"
        return out
    out["env_managed"] = True
    out["runtime"] = {
        "provider": cur.get("HINDSIGHT_API_LLM_PROVIDER", ""),
        "base_url": cur.get("HINDSIGHT_API_LLM_BASE_URL", ""),
        "extract": cur.get("HINDSIGHT_API_LLM_MODEL", ""),
        "reflect": cur.get("HINDSIGHT_API_REFLECT_LLM_MODEL", ""),
        "refresh": cur.get("HINDSIGHT_API_MENTAL_MODEL_REFRESH_LLM_MODEL", ""),
    }
    if want is not None:
        drifted: list[str] = []
        same_base = bool(want["HINDSIGHT_API_LLM_BASE_URL"]) and (
            cur.get("HINDSIGHT_API_LLM_BASE_URL", "").strip().rstrip("/") == want["HINDSIGHT_API_LLM_BASE_URL"]
        )
        for k, label in (
            ("HINDSIGHT_API_LLM_PROVIDER", "接口协议"),
            ("HINDSIGHT_API_LLM_BASE_URL", "网关地址"),
            ("HINDSIGHT_API_LLM_MODEL", "抽取模型"),
            ("HINDSIGHT_API_REFLECT_LLM_MODEL", "反思模型"),
            ("HINDSIGHT_API_MENTAL_MODEL_REFRESH_LLM_MODEL", "洞察模型"),
        ):
            if want[k] and cur.get(k, "") != want[k]:
                drifted.append(label)
        cur_key = cur.get("HINDSIGHT_API_LLM_API_KEY", "").strip()
        if want["HINDSIGHT_API_LLM_API_KEY"] and (not cur_key or (not same_base and cur_key != want["HINDSIGHT_API_LLM_API_KEY"])):
            drifted.append("API Key")
        out["drifted"] = drifted
        out["in_sync"] = len(drifted) == 0
    return out


def _atomic_update_env(path: Path, updates: dict[str, str]) -> list[str]:
    """原地保留其它行与注释，只更新指定键，以 0600 权限原子替换。返回实际变化的键名列表。"""
    lines = path.read_text(encoding="utf-8").splitlines()
    changed: list[str] = []
    seen: set[str] = set()
    out: list[str] = []
    for ln in lines:
        if "=" in ln and not ln.lstrip().startswith("#"):
            k, old_v = ln.split("=", 1)
            key = k.strip()
            if key in updates and key not in seen:
                seen.add(key)
                new_v = updates[key]
                if old_v.strip() != new_v:
                    changed.append(key)
                out.append(f"{key}={new_v}")
                continue
        out.append(ln)
    for k in _HINDSIGHT_ENV_KEYS:
        if k in updates and k not in seen:
            out.append(f"{k}={updates[k]}")
            changed.append(k)
    if not changed:
        return []
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    fd = os.open(str(tmp), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write("\n".join(out) + "\n")
        os.chmod(tmp, 0o600)
        os.replace(tmp, path)
    except Exception:
        with contextlib.suppress(OSError):
            tmp.unlink()
        raise
    return changed


async def _restart_hindsight_service(*, wait_ready: bool, settings: Settings, transport: httpx.AsyncBaseTransport | None = None) -> tuple[bool, str]:
    if not shutil.which("systemctl"):
        return False, "缺少 systemctl，无法自动重启思考层"
    args = ["systemctl", "--user", "restart"]
    if not wait_ready:
        args.append("--no-block")
    args.append("hindsight.service")
    proc: asyncio.subprocess.Process | None = None
    try:
        proc = await asyncio.create_subprocess_exec(
            *args,
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        _, stderr = await asyncio.wait_for(proc.communicate(), timeout=60.0 if wait_ready else 10.0)
    except asyncio.CancelledError:
        if proc is not None and proc.returncode is None:
            try:
                proc.kill()
            except ProcessLookupError:
                pass
            await proc.wait()
        raise
    except Exception as exc:  # noqa: BLE001
        if proc is not None and proc.returncode is None:
            try:
                proc.kill()
            except ProcessLookupError:
                pass
            await proc.wait()
        return False, f"重启思考层失败：{type(exc).__name__}"
    if proc.returncode != 0:
        err = (stderr or b"").decode("utf-8", errors="replace").strip()[:160]
        return False, f"重启思考层失败：{err or f'exit {proc.returncode}'}"
    if not wait_ready:
        return True, ""
    health_url = settings.insight_url.rstrip("/") + "/health"
    async with httpx.AsyncClient(timeout=httpx.Timeout(5.0, connect=3.0), transport=transport) as http:
        for _ in range(30):
            try:
                r = await http.get(health_url)
                if r.status_code == 200:
                    return True, ""
            except httpx.HTTPError:
                pass
            await asyncio.sleep(2.0)
    return False, "思考层重启后 60 秒内未就绪"


async def sync_runtime_config(
    settings: Settings,
    cfg: Any,
    *,
    restart: bool = True,
    wait_ready: bool = False,
    restart_fn: Any = None,
    transport: httpx.AsyncBaseTransport | None = None,
) -> dict[str, Any]:
    """把箱庭设置页的网关与模型同步到同机 Hindsight 的 env 文件，有变动时自动重启容器生效。"""
    if not enabled(settings):
        return {"ok": True, "synced": False, "skipped": "insight_off"}
    env_path = _env_file_path(settings)
    if env_path is None or not env_path.is_file():
        return {"ok": True, "synced": False, "skipped": "env_file_not_configured"}
    want = hindsight_env_updates(cfg)
    if not (want["HINDSIGHT_API_LLM_BASE_URL"] and want["HINDSIGHT_API_LLM_API_KEY"] and want["HINDSIGHT_API_LLM_MODEL"] and want["HINDSIGHT_API_REFLECT_LLM_MODEL"]):
        return {"ok": True, "synced": False, "skipped": "incomplete_llm_config"}
    try:
        cur = _parse_env_file(env_path)
        # 同一网关下保留思考层独立归因 Key（如 HG 网关上单独区分「箱庭 · 思考层」用量）；换网关或空 Key 时跟随设置页更新
        cur_key = cur.get("HINDSIGHT_API_LLM_API_KEY", "").strip()
        same_base = cur.get("HINDSIGHT_API_LLM_BASE_URL", "").strip().rstrip("/") == want["HINDSIGHT_API_LLM_BASE_URL"]
        effective = dict(want)
        if cur_key and same_base:
            effective["HINDSIGHT_API_LLM_API_KEY"] = cur_key
        changed = _atomic_update_env(env_path, effective)
    except OSError as exc:
        log.warning("同步思考层 env 失败：%s", exc)
        return {"ok": False, "synced": False, "error": f"写入思考层配置失败：{type(exc).__name__}"}
    if not changed:
        return {"ok": True, "synced": True, "changed": False, "restarted": False}
    changed_public = [k for k in changed if "KEY" not in k]
    if not restart:
        return {"ok": True, "synced": True, "changed": True, "changed_keys": changed_public, "restarted": False}
    if restart_fn is not None:
        restarted, err = await restart_fn(wait_ready=wait_ready)
    else:
        restarted, err = await _restart_hindsight_service(wait_ready=wait_ready, settings=settings, transport=transport)
    if not restarted:
        log.warning("思考层配置已更新但自动重启失败：%s", err)
        return {"ok": False, "synced": True, "changed": True, "changed_keys": changed_public, "restarted": False, "error": err}
    return {"ok": True, "synced": True, "changed": True, "changed_keys": changed_public, "restarted": True, "restarting": not wait_ready}
