"""箱庭顶配广播剧自动化准备引擎（Irodori-TTS v5 40 步满血版）。

两项长期可复用的后台准备能力（新书导入或首次打开听书自动触发，推理阶段完全实时）：
1. 番剧原声自动提取：书名去卷号 → Grok 识别作品译名与主力声优表 → Emby 自动匹配番剧
   → OCI 本地抽前 2~3 集核心片段轻量 FLAC → 推家里 RTX 5070 Ti 提纯聚类
   → Grok 结合基频性别与代表台词自动认角 → 就地预编码 DACVAE .pt 入库并批量绑定全系列卷次。
2. 顶配广播剧剧本精标：Grok 多路并发按 Irodori-TTS v5 官方 Tier-1 标注规范，为全书正文正章
   生成角色归属、Delivery/Event/Scoped 细粒度演技标签与日语 Style Caption，落盘至
   `books.tts_prepared.<book_id>.<chapter_index>` 永久复用。
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import os
import re
import time
import urllib.parse
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import asyncpg
import httpx

from . import books, reading_compile, reading_tts_irodori, reading_tts_presets, reading_tts_script, viewer
from .brain.llm import LLM, LLMError, load_config
from .config import Settings
from .seal import Sealer

_EMBY_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")


@dataclass(frozen=True)
class _EmbyConf:
    """Books 域内独立 Emby 只读配置（不引入 cinema 领域模块）。"""

    url: str
    key: str
    user: str = ""
    public_hosts: tuple[str, ...] = ()

    @property
    def ready(self) -> bool:
        return bool(self.url and self.key)


def _load_emby_conf(settings: Any) -> _EmbyConf:
    if settings is None:
        return _EmbyConf("", "")
    key = ""
    path = getattr(settings, "emby_key_file", "") or ""
    if path:
        try:
            key = Path(path).read_text(encoding="utf-8").strip()
        except OSError:
            key = ""
    hosts = tuple(
        h.strip().lower()
        for h in str(getattr(settings, "emby_public_hosts", "") or "").split(",")
        if h.strip()
    )
    return _EmbyConf(
        url=str(getattr(settings, "emby_url", "") or "").rstrip("/"),
        key=key,
        user=str(getattr(settings, "emby_user", "") or ""),
        public_hosts=hosts,
    )


def _check_emby_id(value: str) -> str:
    v = str(value or "")
    if not _EMBY_ID_RE.match(v):
        raise ValueError(f"非法 Emby 条目编号：{v!r}")
    return v


class _EmbyAudioClient:
    """Books 域极简独立 Emby HTTP 客户端，仅用于番剧原声抽轨（零 cinema 跨领域导入）。"""

    def __init__(
        self,
        conf: _EmbyConf,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
        timeout: float = 20.0,
    ) -> None:
        if not conf.ready:
            raise RuntimeError("未配置 Emby 片库连接")
        self.conf = conf
        self.transport = transport
        self._timeout = timeout
        self._uid: str = ""
        self._http = httpx.AsyncClient(
            base_url=f"{conf.url}/emby",
            headers={"X-Emby-Token": conf.key},
            transport=transport,
            timeout=timeout,
        )

    async def __aenter__(self) -> "_EmbyAudioClient":
        return self

    async def __aexit__(self, *exc: Any) -> None:
        await self._http.aclose()

    async def _get_json(self, path: str, **params: Any) -> Any:
        clean = {k: v for k, v in params.items() if v is not None}
        r = await self._http.get(path, params=clean)
        r.raise_for_status()
        return r.json()

    async def user_id(self) -> str:
        if self._uid:
            return self._uid
        users = await self._get_json("/Users")
        if not users:
            raise RuntimeError("Emby 影视库里没有用户")
        if self.conf.user:
            pick = next((u for u in users if u.get("Name") == self.conf.user), None)
            if not pick:
                raise RuntimeError(f"Emby 影视库里没有用户 {self.conf.user}")
        else:
            pick = max(users, key=lambda u: str(u.get("LastActivityDate") or ""))
        self._uid = str(pick["Id"])
        return self._uid

    async def catalog(self, *, q: str = "", size: int = 10) -> dict[str, Any]:
        uid = await self.user_id()
        params: dict[str, Any] = {
            "Recursive": "true",
            "IncludeItemTypes": "Movie,Series",
            "SortBy": "DateCreated,SortName",
            "SortOrder": "Descending",
            "StartIndex": 0,
            "Limit": max(1, min(int(size or 10), 100)),
        }
        if q:
            params["SearchTerm"] = str(q).strip()[:80]
        data = await self._get_json(f"/Users/{uid}/Items", **params)
        items = [
            {"id": str(x["Id"]), "name": str(x.get("Name") or "")}
            for x in (data.get("Items") or [])
            if x.get("Id")
        ]
        return {"items": items}

    async def item(self, series_id: str) -> dict[str, Any]:
        uid = await self.user_id()
        iid = _check_emby_id(series_id)
        data = await self._get_json(f"/Shows/{iid}/Seasons", UserId=uid, Fields="UserData")
        seasons = [
            {"id": str(s["Id"]), "name": str(s.get("Name") or ""), "index": s.get("IndexNumber")}
            for s in (data.get("Items") or [])
            if s.get("Id")
        ]
        return {"id": iid, "seasons": seasons}

    async def episodes(self, series_id: str, season_id: str) -> list[dict[str, Any]]:
        uid = await self.user_id()
        iid, sid = _check_emby_id(series_id), _check_emby_id(season_id)
        data = await self._get_json(f"/Shows/{iid}/Episodes", UserId=uid, SeasonId=sid, Fields="MediaSources")
        return [
            {"id": str(e["Id"]), "name": str(e.get("Name") or "")}
            for e in (data.get("Items") or [])
            if e.get("Id")
        ]

    async def play_info(self, item_id: str) -> dict[str, Any]:
        uid = await self.user_id()
        iid = _check_emby_id(item_id)
        data = await self._get_json(f"/Users/{uid}/Items/{iid}", Fields="MediaSources")
        sources = data.get("MediaSources") or []
        src = sources[0] if isinstance(sources, list) and sources else None
        if not isinstance(src, dict):
            raise RuntimeError("该剧集没有可提取的媒体源")
        return {
            "source": str(src.get("Id") or ""),
            "container": str(src.get("Container") or "mkv").lower(),
        }

    async def resolve(self, item_id: str, source_id: str, container: str, user_agent: str) -> str:
        iid, sid = _check_emby_id(item_id), _check_emby_id(source_id)
        cont = container if container.isalnum() and len(container) <= 8 else "mkv"
        url = f"{self.conf.url}/emby/videos/{iid}/stream.{cont}"
        params: dict[str, Any] | None = {"Static": "true", "MediaSourceId": sid}
        emby_host = (urllib.parse.urlparse(self.conf.url).hostname or "").lower()
        own = {"127.0.0.1", "localhost", emby_host, *self.conf.public_hosts}
        headers = {"User-Agent": user_agent or "HakoniwaVoiceExtract/1.0"}
        async with httpx.AsyncClient(transport=self.transport, timeout=self._timeout) as raw:
            for _ in range(6):
                host = (urllib.parse.urlparse(url).hostname or "").lower()
                hdrs = headers | ({"X-Emby-Token": self.conf.key} if host == emby_host else {})
                req = raw.build_request("GET", url, params=params, headers=hdrs)
                r = await raw.send(req, stream=True, follow_redirects=False)
                await r.aclose()
                params = None
                if r.status_code in (301, 302, 303, 307, 308) and r.headers.get("location"):
                    nxt = urllib.parse.urljoin(str(r.request.url), r.headers["location"])
                    nhost = (urllib.parse.urlparse(nxt).hostname or "").lower()
                    if nhost in own:
                        url = nxt
                        continue
                    if not nxt.startswith("https://"):
                        raise RuntimeError("Emby 跳转到了非 HTTPS 地址")
                    return nxt
                if r.status_code in (200, 206):
                    raise RuntimeError("剧集未返回外链重定向")
                raise RuntimeError(f"Emby 音轨解析失败（HTTP {r.status_code}）")
        raise RuntimeError("Emby 音轨重定向次数过多")


log = logging.getLogger("hakoniwa.reading_tts_director")

DIRECTOR_VERSION = "irodori-v5-full"
DEFAULT_DIRECTOR_MODEL = os.environ.get("HAKONIWA_TTS_DIRECTOR_MODEL", "")
MIN_RICH_RATIO = 0.72
_PLACEHOLDER_ROLES = frozenset({"角色A", "角色B", "角色C", "角色", "说话人", "未知", "未知角色"})
_PREP_STALE_SECONDS = 2400

_SCOPED_TAGS = ("soft", "whisper", "slow", "fast", "forceful", "emphasis", "stress")
_LEGAL_BRACKET_RE = re.compile(r"\[[a-z][a-z0-9,\-\s]{1,56}\]")
_ANY_BRACKET_RE = re.compile(r"\[[^\]]{1,80}\]")
_SCOPED_TAG_RE = re.compile(r"</?(?:soft|whisper|slow|fast|forceful|emphasis|stress)>")
_ANY_XML_TAG_RE = re.compile(r"</?[a-zA-Z0-9_\-]{1,24}>")
_PAREN_STAGE_RE = re.compile(r"\([a-zA-Z,\-\s]{2,32}\)")
_KEEP_CORE_RE = re.compile(r"[ぁ-ヿ一-鿿A-Za-z0-9]")

_ACTIVE_TASKS: dict[int, asyncio.Task[Any]] = {}
_SERIES_VOICE_LOCKS: dict[str, asyncio.Lock] = {}
_PREP_STATE_LOCKS: dict[int, asyncio.Lock] = {}
_GLOBAL_LLM_SEM = asyncio.Semaphore(max(1, min(12, int(os.environ.get("HAKONIWA_TTS_DIRECTOR_CONCURRENCY", "6") or 6))))
_BOOK_SCRIPT_SEM = asyncio.Semaphore(max(1, min(4, int(os.environ.get("HAKONIWA_TTS_DIRECTOR_BOOK_CONCURRENCY", "2") or 2))))
_DEFAULT_FALLBACK_STYLES = frozenset({"", "自然で表現豊かな会話口調", "落ち着いた自然な朗読調"})


def _prep_key(book_id: int) -> str:
    return f"books.tts_prep.{int(book_id)}"


def _normalize_director_models(raw: Any) -> list[str]:
    """规整多模型标注池（支持列表或逗号分隔字符串，去重且最多 8 个）。"""
    items: list[str] = []
    if isinstance(raw, str):
        parts = [p.strip() for p in raw.split(",")]
    elif isinstance(raw, (list, tuple)):
        parts = [str(p or "").strip() for p in raw]
    else:
        return []
    for p in parts:
        if p and len(p) <= 80 and p not in items:
            items.append(p)
        if len(items) >= 8:
            break
    return items


def _director_model(cfg: Any, *, high_accuracy: bool = False) -> str:
    preferred = _normalize_director_models(os.environ.get("HAKONIWA_TTS_DIRECTOR_MODEL") or DEFAULT_DIRECTOR_MODEL or "")
    if preferred:
        return preferred[0]
    if high_accuracy:
        return str(getattr(cfg, "model_deep", "") or getattr(cfg, "model_fast", "") or "slot/hakoniwa-deep")
    return str(getattr(cfg, "model_fast", "") or getattr(cfg, "model_deep", "") or "slot/hakoniwa-fast")


def _director_model_pool(director_models: Any = None) -> list[str]:
    explicit = _normalize_director_models(director_models)
    if explicit:
        return explicit
    return _normalize_director_models(os.environ.get("HAKONIWA_TTS_DIRECTOR_MODEL") or DEFAULT_DIRECTOR_MODEL or "")


async def _chat_with_fallback(
    llm: LLM,
    cfg: Any,
    sys_prompt: str,
    user_msg: str,
    *,
    max_tokens: int = 4096,
    high_accuracy: bool = False,
    preferred_models: list[str] | None = None,
) -> str:
    primary = _director_model(cfg, high_accuracy=high_accuracy)
    deep = str(getattr(cfg, "model_deep", "") or "")
    fast = str(getattr(cfg, "model_fast", "") or "")
    models: list[str] = []
    cands = [*(preferred_models or []), *([primary, deep, fast] if high_accuracy else [primary, fast, deep])]
    for cand in cands:
        if cand and cand not in models:
            models.append(cand)
    max_attempts = 3 if high_accuracy else 2
    last_err: Exception | None = None
    async with _GLOBAL_LLM_SEM:
        for m in models:
            for attempt in range(max_attempts):
                try:
                    reply = await llm.chat(m, sys_prompt, [{"role": "user", "content": user_msg}], [], max_tokens=max_tokens)
                    if reply and str(reply.text or "").strip():
                        return str(reply.text)
                except LLMError as exc:
                    last_err = exc
                    transient = any(tok in str(exc) for tok in ("503", "429", "502", "504", "忙", "timeout"))
                    if attempt + 1 < max_attempts and transient:
                        await asyncio.sleep(1.5 * (attempt + 1))
                        continue
                    log.warning("tts_director model=%s failed (%s), trying fallback", m, exc)
                    break
    if last_err:
        raise last_err
    raise LLMError("没有可用的语言模型")


def _compute_rich_ratio(
    irodori_lines: list[str],
    style_captions: list[str] | None = None,
    roles: list[str] | None = None,
) -> float:
    """计算真实精细演技覆盖率：非占位符角色且带精细标签或 AI 定制日语 style_caption 的句子均计入有效精标。"""
    if not irodori_lines:
        return 0.0
    defaults = ("[calm, measured narration]", "[conversational, natural]")
    rich = 0
    for idx, line in enumerate(irodori_lines):
        if not line:
            continue
        if roles is not None and idx < len(roles) and str(roles[idx] or "").strip() in _PLACEHOLDER_ROLES:
            continue
        if not line.startswith(defaults):
            rich += 1
            continue
        if style_captions is not None and idx < len(style_captions):
            st = str(style_captions[idx] or "").strip()
            if st and st not in _DEFAULT_FALLBACK_STYLES:
                rich += 1
    return round(rich / len(irodori_lines), 3)


def _strip_all_tags(text: str) -> str:
    s = _SCOPED_TAG_RE.sub("", str(text or ""))
    s = _ANY_BRACKET_RE.sub("", s)
    return s.strip()


def _core_chars(text: str) -> str:
    return "".join(_KEEP_CORE_RE.findall(str(text or "")))


def sanitize_irodori_line(raw_tagged: str, original_text: str) -> str:
    """严格校验 Grok 产出的 Irodori v5 标注句：确保合法词表、闭合范围标签、绝不篡改原文台词。"""
    orig = str(original_text or "").strip()
    cand = str(raw_tagged or "").strip()
    if not orig:
        return ""
    if not cand:
        return orig

    # 1) 移除非法括号舞台指示（如 (laughs)）和非白名单 XML 标签
    cand = _PAREN_STAGE_RE.sub("", cand)
    cand = _ANY_XML_TAG_RE.sub(
        lambda m: m.group(0) if _SCOPED_TAG_RE.fullmatch(m.group(0)) else "",
        cand,
    )
    # 2) 移除非英文小写的非法方括号标签（如 [笑い] / [怒]）
    cand = _ANY_BRACKET_RE.sub(
        lambda m: m.group(0) if _LEGAL_BRACKET_RE.fullmatch(m.group(0)) else "",
        cand,
    )
    cand = re.sub(r"\s{2,}", " ", cand).strip()

    # 3) 校验并自动修复未闭合的 7 种官方 scoped tag
    for tag in _SCOPED_TAGS:
        opens = len(re.findall(rf"<{tag}>", cand))
        closes = len(re.findall(rf"</{tag}>", cand))
        if opens > closes:
            cand = cand + f"</{tag}>" * (opens - closes)
        elif closes > opens:
            cand = re.sub(rf"</{tag}>", "", cand, count=closes - opens)

    # 4) 严格核对正文文字未被模型改写/吞字
    orig_core = _core_chars(orig)
    cand_core = _core_chars(_strip_all_tags(cand))
    if orig_core and cand_core != orig_core:
        # 文本被意外改动时：只保留开头合法的 delivery/scoped 标签并安全贴回原句
        lead_tags = _LEGAL_BRACKET_RE.findall(cand[:120])[:2]
        prefix = "".join(lead_tags)
        wrap_tag = ""
        for t in ("whisper", "soft", "forceful", "fast", "slow"):
            if f"<{t}>" in cand[:40] and f"</{t}>" in cand[-20:]:
                wrap_tag = t
                break
        if wrap_tag:
            return f"<{wrap_tag}>{prefix}{orig}</{wrap_tag}>"
        return f"{prefix}{orig}" if prefix else orig

    return cand


async def _load_prep_state(conn: asyncpg.Connection, book_id: int) -> dict[str, Any]:
    row = await conn.fetchrow("SELECT value FROM settings WHERE key=$1", _prep_key(book_id))
    if not row or not row["value"]:
        return {}
    try:
        raw = json.loads(row["value"])
        return raw if isinstance(raw, dict) else {}
    except ValueError:
        return {}


async def _save_prep_state(
    conn: asyncpg.Connection,
    book_id: int,
    patch: dict[str, Any],
    *,
    actor: str = "owner",
) -> dict[str, Any]:
    if not viewer.writes_allowed():
        return patch
    lock = _PREP_STATE_LOCKS.setdefault(int(book_id), asyncio.Lock())
    async with lock:
        async with conn.transaction():
            row = await conn.fetchrow("SELECT value FROM settings WHERE key=$1 FOR UPDATE", _prep_key(book_id))
            cur: dict[str, Any] = {}
            if row and row["value"]:
                try:
                    raw = json.loads(row["value"])
                    if isinstance(raw, dict):
                        cur = raw
                except ValueError:
                    cur = {}
            cur.update(patch)
            cur["book_id"] = int(book_id)
            cur["updated_at"] = int(time.time())
            await conn.execute(
                """INSERT INTO settings(key, value, updated_by) VALUES ($1, $2, $3)
                   ON CONFLICT (key) DO UPDATE SET value=EXCLUDED.value, updated_by=EXCLUDED.updated_by, updated_at=now()""",
                _prep_key(book_id),
                json.dumps(cur, ensure_ascii=False),
                actor,
            )
            return cur


async def _list_book_content_chapters(
    conn: asyncpg.Connection,
    book_id: int,
    *,
    settings: Settings | None = None,
) -> list[dict[str, Any]]:
    """返回该书全部有实际正文内容的章节元数据列表。"""
    comp = await conn.fetchrow(
        "SELECT chapter_count, structure_json FROM book_compilations WHERE book_id=$1",
        int(book_id),
    )
    chapters: list[dict[str, Any]] = []
    if comp and comp["structure_json"]:
        try:
            meta = json.loads(comp["structure_json"])
            raw = meta.get("chapters") if isinstance(meta, dict) else []
            if isinstance(raw, list):
                chapters = [c for c in raw if isinstance(c, dict)]
        except ValueError:
            chapters = []
    if not chapters:
        await reading_compile.enqueue_book_compilation(conn, int(book_id), priority_chapter=0, settings=settings)
        comp = await conn.fetchrow(
            "SELECT chapter_count, structure_json FROM book_compilations WHERE book_id=$1",
            int(book_id),
        )
        if comp and comp["structure_json"]:
            try:
                meta = json.loads(comp["structure_json"])
                raw = meta.get("chapters") if isinstance(meta, dict) else []
                if isinstance(raw, list):
                    chapters = [c for c in raw if isinstance(c, dict)]
            except ValueError:
                chapters = []
    return [
        c
        for c in chapters
        if int(c.get("char_count") or 0) >= 80 and c.get("is_content", True) is not False
    ]


async def get_book_drama_prep_status(
    conn: asyncpg.Connection,
    book_id: int,
    *,
    settings: Settings | None = None,
    irodori_transport: httpx.AsyncBaseTransport | None = None,
) -> dict[str, Any]:
    """返回该书顶配广播剧准备的真实权威状态（带采样时间，不假报成功）。"""
    rec = await books.get_library_record(conn, int(book_id))
    if rec is None:
        raise books.BooksNotFound("找不到这本书")
    st = await _load_prep_state(conn, book_id)
    now_ts = int(time.time())
    task = _ACTIVE_TASKS.get(int(book_id))
    running = bool(task and not task.done())

    # 统计实际已按 Irodori v5 顶配精标的正文章节数与精细演技覆盖率
    content_chs = await _list_book_content_chapters(conn, book_id, settings=settings)
    total_chs = len(content_chs)
    ch_idxs = [int(c["chapter_index"]) for c in content_chs]
    keys = [reading_tts_script._prepared_key(book_id, idx) for idx in ch_idxs]
    directed_chs: list[int] = []
    weak_chs: list[int] = []
    ratios: list[float] = []
    if keys:
        rows = await conn.fetch("SELECT key, value FROM settings WHERE key = ANY($1::text[])", keys)
        for r in rows:
            try:
                obj = json.loads(r["value"] or "{}")
                if obj.get("director_version") != DIRECTOR_VERSION:
                    continue
                cidx = int(str(r["key"]).rsplit(".", 1)[-1])
                directed_chs.append(cidx)
                v0 = next(iter((obj.get("variants") or {}).values()), {})
                iro = v0.get("irodori_lines") or []
                styles_saved = v0.get("style_captions") if isinstance(v0.get("style_captions"), list) else None
                roles_saved = v0.get("roles") or []
                sent_n = len(iro)
                bad_roles = sum(1 for x in roles_saved if str(x or "").strip() in _PLACEHOLDER_ROLES)
                if iro and styles_saved is not None:
                    ratio = _compute_rich_ratio(iro, styles_saved, roles_saved)
                else:
                    ratio = obj.get("rich_ratio")
                    if not isinstance(ratio, (int, float)):
                        ratio = _compute_rich_ratio(iro) if iro else 0.0
                if sent_n >= 10:
                    ratios.append(float(ratio))
                    if bad_roles > 0 or (sent_n >= 20 and float(ratio) < MIN_RICH_RATIO):
                        weak_chs.append(cidx)
            except Exception:
                continue

    avg_rich = round(sum(ratios) / len(ratios), 3) if ratios else 0.0

    cast_store = await reading_tts_script.load_book_cast_store(conn, book_id)
    iro_cast = {
        k: v
        for k, v in (cast_store.get("fish-audio") or {}).items()
        if reading_tts_irodori.is_irodori_voice_id(v)
    }
    health = await reading_tts_irodori.get_irodori_health(transport=irodori_transport)

    # 若持久化状态显示 running 但进程内已无任务且超过阈值，诚实标为 interrupted
    status = str(st.get("status") or "idle")
    if not running and status == "running":
        age = now_ts - int(st.get("updated_at") or 0)
        status = "stale" if age > 120 else "interrupted"
    if not running and total_chs > 0 and len(directed_chs) >= total_chs and status not in ("failed", "running"):
        status = "needs_refine" if weak_chs else "ready"

    return {
        "ok": True,
        "book_id": int(book_id),
        "title": rec.get("title") or "",
        "language": rec.get("language") or "ja",
        "running": running,
        "status": status,
        "director_version": DIRECTOR_VERSION,
        "chapters_total": total_chs,
        "chapters_directed": len(directed_chs),
        "directed_chapter_indices": sorted(directed_chs),
        "weak_chapters": sorted(weak_chs),
        "avg_rich_ratio": avg_rich,
        "voices_status": str(st.get("voices_status") or ("ready" if iro_cast else "pending")),
        "voices_detail": str(st.get("voices_detail") or ""),
        "voices_bound_count": len(set(iro_cast.values())),
        "matched_anime": str(st.get("matched_anime") or ""),
        "extract_job_id": str(st.get("extract_job_id") or ""),
        "clusters_summary": st.get("clusters_summary") if isinstance(st.get("clusters_summary"), list) else [],
        "script_status": str(
            st.get("script_status")
            or ("needs_refine" if weak_chs else ("ready" if total_chs and len(directed_chs) >= total_chs else "pending"))
        ),
        "script_detail": str(st.get("script_detail") or ""),
        "error": str(st.get("error") or ""),
        "irodori_online": bool(health.get("ok")),
        "irodori_mode": str(health.get("model_mode") or ""),
        "irodori_steps": int(health.get("num_steps") or 0),
        "updated_at": int(st.get("updated_at") or 0),
        "sampled_at": now_ts,
    }


async def list_shelf_drama_prep_overview(
    conn: asyncpg.Connection,
    *,
    limit: int = 30,
    settings: Settings | None = None,
    irodori_transport: httpx.AsyncBaseTransport | None = None,
) -> dict[str, Any]:
    """巡检书架上所有可读日文书籍的顶配广播剧准备总览（供虹夏与前端统筹）。"""
    rows = await conn.fetch(
        """SELECT id, title, authors, language, extension
           FROM book_downloads
           WHERE lower(coalesce(language,'')) LIKE 'ja%' OR lower(coalesce(language,'')) LIKE 'jp%'
           ORDER BY id DESC LIMIT $1""",
        max(1, min(int(limit or 30), 80)),
    )
    health = await reading_tts_irodori.get_irodori_health(transport=irodori_transport)
    items: list[dict[str, Any]] = []
    for r in rows:
        if str(r["extension"] or "").lower() not in books.READABLE_EXTS:
            continue
        bid = int(r["id"])
        st = await _load_prep_state(conn, bid)
        cast_store = await reading_tts_script.load_book_cast_store(conn, bid)
        iro_voices = {
            v for v in (cast_store.get("fish-audio") or {}).values() if reading_tts_irodori.is_irodori_voice_id(v)
        }
        prep_rows = await conn.fetch(
            "SELECT key, value FROM settings WHERE key LIKE $1",
            f"books.tts_prepared.{bid}.%",
        )
        directed = 0
        weak = 0
        for pr in prep_rows:
            try:
                obj = json.loads(pr["value"] or "{}")
                if obj.get("director_version") == DIRECTOR_VERSION:
                    directed += 1
                    v0 = next(iter((obj.get("variants") or {}).values()), {})
                    iro = v0.get("irodori_lines") or []
                    styles_saved = v0.get("style_captions") if isinstance(v0.get("style_captions"), list) else None
                    roles_saved = v0.get("roles") or []
                    bad_roles = sum(1 for x in roles_saved if str(x or "").strip() in _PLACEHOLDER_ROLES)
                    if iro and styles_saved is not None:
                        ratio = _compute_rich_ratio(iro, styles_saved, roles_saved)
                    else:
                        ratio = obj.get("rich_ratio")
                        if not isinstance(ratio, (int, float)):
                            ratio = _compute_rich_ratio(iro) if iro else 0.0
                    if bad_roles > 0 or (len(iro) >= 20 and float(ratio) < MIN_RICH_RATIO):
                        weak += 1
            except Exception:
                continue
        task = _ACTIVE_TASKS.get(bid)
        running = bool(task and not task.done())
        items.append(
            {
                "book_id": bid,
                "title": r["title"],
                "authors": r["authors"] or "",
                "running": running,
                "status": "running" if running else str(st.get("status") or ("ready" if directed and not weak else "pending")),
                "voices_bound_count": len(iro_voices),
                "chapters_directed": directed,
                "weak_chapters_count": weak,
                "matched_anime": str(st.get("matched_anime") or ""),
                "updated_at": int(st.get("updated_at") or 0),
            }
        )
    return {
        "ok": True,
        "irodori_online": bool(health.get("ok")),
        "irodori_mode": str(health.get("model_mode") or ""),
        "irodori_steps": int(health.get("num_steps") or 0),
        "voices_in_gpu": int(health.get("voices_count") or 0),
        "books": items,
        "sampled_at": int(time.time()),
    }


def _series_base_title(rec: dict[str, Any]) -> str:
    return reading_tts_presets.series_base_title(rec)


def _series_meta_key(rec: dict[str, Any]) -> str:
    return reading_tts_presets.series_meta_key(rec)


async def _load_series_meta(conn: asyncpg.Connection, rec: dict[str, Any]) -> dict[str, Any]:
    row = await conn.fetchrow("SELECT value FROM settings WHERE key=$1", _series_meta_key(rec))
    if not row or not row["value"]:
        return {}
    try:
        raw = json.loads(row["value"])
        return raw if isinstance(raw, dict) else {}
    except ValueError:
        return {}


async def _save_series_meta(
    conn: asyncpg.Connection,
    rec: dict[str, Any],
    meta: dict[str, Any],
    *,
    actor: str = "owner",
) -> None:
    if not viewer.writes_allowed() or not isinstance(meta, dict) or not meta:
        return
    await conn.execute(
        """INSERT INTO settings(key, value, updated_by) VALUES ($1, $2, $3)
           ON CONFLICT (key) DO UPDATE SET value=EXCLUDED.value, updated_by=EXCLUDED.updated_by, updated_at=now()""",
        _series_meta_key(rec),
        json.dumps(meta, ensure_ascii=False),
        actor,
    )


def build_series_alias_map(
    series_title: str,
    *,
    series_meta: dict[str, Any] | None = None,
    cast_map: dict[str, str] | None = None,
) -> tuple[dict[str, str], list[str]]:
    return reading_tts_presets.build_series_alias_map(
        series_title,
        series_meta=series_meta,
        cast_map=cast_map,
        is_valid_name=reading_tts_script.is_valid_speaker_name,
    )


def normalize_chapter_roles_and_speakers(
    roles: list[str],
    speakers_meta: dict[str, dict[str, Any]] | list[dict[str, Any]],
    alias_map: dict[str, str],
) -> tuple[list[str], dict[str, dict[str, Any]]]:
    """落盘前将整章角色名统一折叠到规范名，合并重复人物画像并补全缺失的性别与音色原型。"""
    norm_roles = [
        "旁白" if str(r or "").strip() in ("", "旁白") else reading_tts_presets.canonicalize_speaker_name(str(r), alias_map)
        for r in roles
    ]
    raw_list = list(speakers_meta.values()) if isinstance(speakers_meta, dict) else list(speakers_meta or [])
    merged: dict[str, dict[str, Any]] = {}
    for sp in raw_list:
        if not isinstance(sp, dict):
            continue
        raw_nm = str(sp.get("name") or "").strip()
        if not raw_nm or raw_nm == "旁白":
            continue
        canon = reading_tts_presets.canonicalize_speaker_name(raw_nm, alias_map)
        cur = merged.get(canon) or {}
        g_in = str(sp.get("gender") or cur.get("gender") or "").strip().lower()
        arch_in = str(sp.get("archetype") or cur.get("archetype") or "").strip().lower()
        trait_in = str(sp.get("trait") or cur.get("trait") or "").strip()[:32]
        g, arch = reading_tts_presets.infer_speaker_profile(canon, gender=g_in, archetype=arch_in, trait=trait_in)
        merged[canon] = {
            "name": canon,
            "gender": g,
            "archetype": arch,
            "named": bool(sp.get("named") or cur.get("named", False)),
            "trait": trait_in,
        }
    for r in norm_roles:
        if r and r != "旁白" and r not in merged:
            g, arch = reading_tts_presets.infer_speaker_profile(r)
            merged[r] = {"name": r, "gender": g, "archetype": arch, "named": True, "trait": ""}
    # 只保留本章实际出现的角色画像
    active = {r for r in norm_roles if r and r != "旁白"}
    merged = {k: v for k, v in merged.items() if k in active}
    return norm_roles, merged


def clean_prepared_chapter_payload(obj: dict[str, Any], alias_map: dict[str, str]) -> tuple[dict[str, Any], bool]:
    """零成本原地清洗已落盘的精标章节：折叠别名分裂、补全角色画像、重算真实精标率。"""
    if not isinstance(obj, dict) or not isinstance(obj.get("variants"), dict):
        return obj, False
    out = json.loads(json.dumps(obj, ensure_ascii=False))
    changed = False
    raw_speakers = out.get("speakers") if isinstance(out.get("speakers"), list) else []
    merged_speakers: dict[str, dict[str, Any]] = {}
    best_ratio: float | None = None

    for var in out["variants"].values():
        if not isinstance(var, dict) or not isinstance(var.get("roles"), list):
            continue
        old_roles = list(var["roles"])
        new_roles, var_speakers = normalize_chapter_roles_and_speakers(old_roles, raw_speakers, alias_map)
        if new_roles != old_roles:
            var["roles"] = new_roles
            changed = True
        for k, v in var_speakers.items():
            merged_speakers.setdefault(k, v)
        iro = var.get("irodori_lines") if isinstance(var.get("irodori_lines"), list) else []
        styles = var.get("style_captions") if isinstance(var.get("style_captions"), list) else None
        if iro and best_ratio is None:
            best_ratio = _compute_rich_ratio(iro, styles, new_roles)

    new_sp_list = list(merged_speakers.values())
    if new_sp_list != raw_speakers:
        out["speakers"] = new_sp_list
        changed = True
    if best_ratio is not None and out.get("rich_ratio") != best_ratio:
        out["rich_ratio"] = best_ratio
        changed = True
    return out, changed


async def _find_series_book_ids(conn: asyncpg.Connection, rec: dict[str, Any]) -> list[int]:
    series = rec.get("series")
    lang = str(rec.get("language") or "ja")
    rows = await conn.fetch(
        "SELECT id, title, authors FROM book_downloads WHERE language=$1 ORDER BY id",
        lang,
    )
    if isinstance(series, dict) and series.get("key"):
        key = series["key"]
        ids = []
        for r in rows:
            hint = books._series_hint(r["title"], r["authors"])
            if hint and hint["key"] == key:
                ids.append(int(r["id"]))
        if ids:
            return ids
    base = _series_base_title(rec)
    if base:
        ids = [int(r["id"]) for r in rows if base in str(r["title"] or "")]
        if ids:
            return ids
    return [int(rec["id"])]


async def _identify_work_metadata(
    llm: LLM,
    cfg: Any,
    *,
    series_title: str,
    authors: str,
) -> dict[str, Any]:
    """用 Grok 1 秒提取作品的中文译名、第一人称旁白主角和主要动画声优表。"""
    sys_prompt = (
        "你是日本轻小说与动画情报专家。根据给定的日文书名和作者，给出其常见中文译名、"
        "是否有动画改编、小说是否以某位主角第一人称叙述，以及核心登场角色表与动画日本声优。\n"
        "只返回严格 JSON：\n"
        "{\"japanese_title\":\"日文规范原名\",\"chinese_titles\":[\"最常见中文译名\",\"简称\"],"
        "\"has_anime\":true,\"first_person_narrator\":\"第一人称主角规范日文全名，第三人称则留空\","
        "\"default_dialogue_lead\":\"最核心对手戏角色规范日文全名\","
        "\"characters\":[{\"name\":\"规范日文全名\",\"aliases\":[\"常用简称/姓/名/绰号\"],"
        "\"cv\":\"日本声优日文全名\",\"voice_id\":\"ascii_snake_case唯一ID\","
        "\"gender\":\"male|female\",\"archetype\":\"male_teen|male_young|male_calm|female_young|female_lively|female_gentle|female_calm|female_cool|female_mature\","
        "\"trait\":\"6字内性格与声线特点\"}]}\n"
        "要求：\n"
        "1. characters 列 5~8 位第 1 卷最主要登场角色即可，voice_id 用作品缩写+角色英文拼音如 hennek_yokodera_youto。\n"
        "2. aliases 一定要覆盖原文常出现的称呼（如姓、名、平假名昵称、称号，例如 筒隠つくし 的 鋼鉄の王）。"
    )
    user_msg = f"作品原名：{series_title}\n作者：{authors}"
    raw = await _chat_with_fallback(llm, cfg, sys_prompt, user_msg, max_tokens=1600, high_accuracy=True)
    parsed = reading_compile.parse_loose_json(raw)
    return parsed if isinstance(parsed, dict) else {}


def _norm_title_token(s: str) -> str:
    return re.sub(r"[\s　。、！？!?・\-_：:「」『』()（）【】\[\]]+", "", str(s or "")).lower()


async def _bind_voices_to_series(
    conn: asyncpg.Connection,
    rec: dict[str, Any],
    *,
    cast_map: dict[str, str],
    narrator_voice: str = "",
    dialogue_voice: str = "",
    actor: str = "owner",
) -> list[int]:
    """将提取/匹配到的原声优音色批量绑定到同系列全卷（保留用户 manual 覆盖）。"""
    book_ids = await _find_series_book_ids(conn, rec)
    if not cast_map and not narrator_voice:
        return book_ids

    for bid in book_ids:
        async with conn.transaction():
            await conn.fetchval("SELECT id FROM book_downloads WHERE id=$1 FOR UPDATE", bid)
            store = await reading_tts_script.load_book_cast_store(conn, bid)
            eng = "fish-audio"
            manual = set(store.get("manual", {}).get(eng) or [])
            cur_cast = dict(store.get(eng) or {})
            for name, vid in cast_map.items():
                if not name or not vid:
                    continue
                cur_v = str(cur_cast.get(name) or "")
                # 仅保护用户手动选定过的 irodori 原声；若是旧 Fish/Edge 手选，允许新提取的动画原配干声自动升级
                if name in manual and reading_tts_irodori.is_irodori_voice_id(cur_v):
                    continue
                cur_cast[name] = vid
                if name in manual and reading_tts_irodori.is_irodori_voice_id(vid):
                    store.setdefault("manual", {})[eng] = [x for x in (store.get("manual", {}).get(eng) or []) if x != name]
            store[eng] = cur_cast
            for name in cast_map:
                if name:
                    tr = dict(store.get("traits", {}).get(name) or {})
                    tr["named"] = True
                    store.setdefault("traits", {})[name] = tr
            await reading_tts_script._write_book_cast_store(conn, bid, store, actor=actor)

            # 同步更新单本默认阅读器偏好与各端独立偏好（仅当尚未绑定到本系列 irodori 声线且模型已是 irodori-v5 时保留）
            if narrator_voice or dialogue_voice:
                valid_series_iro = {
                    v for v in (*cast_map.values(), narrator_voice, dialogue_voice)
                    if reading_tts_irodori.is_irodori_voice_id(str(v or ""))
                }
                row = await conn.fetchrow(
                    "SELECT prefs_json, client_prefs_json FROM book_reading_state WHERE book_id=$1",
                    bid,
                )
                prefs: dict[str, Any] = {}
                if row and row["prefs_json"]:
                    try:
                        loaded = json.loads(row["prefs_json"])
                        if isinstance(loaded, dict):
                            prefs = loaded
                    except ValueError:
                        prefs = {}
                cur_v = str(prefs.get("ttsVoice") or "")
                cur_m = str(prefs.get("ttsModel") or "")
                already_bound = (
                    cur_m == "irodori-v5"
                    and reading_tts_irodori.is_irodori_voice_id(cur_v)
                    and (not valid_series_iro or cur_v in valid_series_iro)
                )
                if not already_bound:
                    prefs["ttsModel"] = "irodori-v5"
                    if narrator_voice:
                        prefs["ttsVoice"] = narrator_voice
                    if dialogue_voice:
                        prefs["ttsDialogueVoice"] = dialogue_voice
                    prefs["ttsDualVoice"] = True
                    prefs["ttsMultiVoice"] = True
                    prefs["ttsEmotionTags"] = True

                # 清理 web/ios 子端中残留的旧 s3-pro-free 或串作品 irodori:* 声线
                client_prefs: dict[str, Any] = {}
                if row and row.get("client_prefs_json"):
                    try:
                        cp_loaded = json.loads(row["client_prefs_json"])
                        if isinstance(cp_loaded, dict):
                            client_prefs = cp_loaded
                    except ValueError:
                        client_prefs = {}
                cp_changed = False
                for cname, sub in list(client_prefs.items()):
                    if not isinstance(sub, dict):
                        continue
                    sub_v = str(sub.get("ttsVoice") or "")
                    sub_m = str(sub.get("ttsModel") or "")
                    sub_ok = (
                        sub_m == "irodori-v5"
                        and reading_tts_irodori.is_irodori_voice_id(sub_v)
                        and (not valid_series_iro or sub_v in valid_series_iro)
                    )
                    if not sub_ok and (sub_v or sub_m):
                        sub = dict(sub)
                        sub["ttsModel"] = "irodori-v5"
                        if narrator_voice:
                            sub["ttsVoice"] = narrator_voice
                        if dialogue_voice:
                            sub["ttsDialogueVoice"] = dialogue_voice
                        client_prefs[cname] = sub
                        cp_changed = True

                if (not already_bound) or cp_changed:
                    await conn.execute(
                        """INSERT INTO book_reading_state(book_id, prefs_json, client_prefs_json, updated_at)
                           VALUES ($1, $2, $3, now())
                           ON CONFLICT (book_id) DO UPDATE SET
                             prefs_json=EXCLUDED.prefs_json,
                             client_prefs_json=EXCLUDED.client_prefs_json,
                             updated_at=now()""",
                        bid,
                        json.dumps(prefs, ensure_ascii=False),
                        json.dumps(client_prefs, ensure_ascii=False) if client_prefs else None,
                    )
    return book_ids


async def ensure_series_anime_voices(
    pool: asyncpg.Pool,
    sealer: Sealer | None,
    book_id: int,
    *,
    force: bool = False,
    settings: Settings | None = None,
    actor: str = "owner",
    llm_transport: Any = None,
    irodori_transport: httpx.AsyncBaseTransport | None = None,
) -> dict[str, Any]:
    """为指定书籍所属系列自动准备原声优干声（复用已有 → Emby 搜番 → 5070 Ti 提纯 → Grok 认角 → 全系列绑定）。"""
    async with pool.acquire() as conn:
        rec = await books.get_library_record(conn, int(book_id))
        if rec is None:
            raise books.BooksNotFound("找不到这本书")
        cfg = await load_config(conn, sealer) if sealer is not None else None

    series_title = _series_base_title(rec)
    lock = _SERIES_VOICE_LOCKS.setdefault(_norm_title_token(series_title) or str(book_id), asyncio.Lock())
    async with lock:
        health = await reading_tts_irodori.get_irodori_health(transport=irodori_transport)
        if not health.get("ok"):
            async with pool.acquire() as conn:
                await _save_prep_state(
                    conn,
                    book_id,
                    {"voices_status": "gpu_offline", "voices_detail": "家里 5070 Ti 暂不在线，跳过原声提取"},
                    actor=actor,
                )
            return {"ok": False, "status": "gpu_offline"}

        work_meta: dict[str, Any] = {}
        async with pool.acquire() as conn:
            work_meta = await _load_series_meta(conn, rec)
        if not work_meta.get("characters") and cfg is not None and getattr(cfg, "ready", False):
            llm = LLM(cfg, transport=llm_transport, purpose="books.tts_director_meta", interactive=False)
            try:
                fresh_meta = await _identify_work_metadata(
                    llm, cfg, series_title=series_title, authors=str(rec.get("authors") or "")
                )
                if isinstance(fresh_meta, dict) and fresh_meta:
                    work_meta = {**work_meta, **fresh_meta}
                    async with pool.acquire() as conn:
                        await _save_series_meta(conn, rec, work_meta, actor=actor)
            except Exception as exc:
                log.warning("work metadata lookup failed for %s: %s", series_title, exc)
            finally:
                await llm.aclose()

        jp_title = str(work_meta.get("japanese_title") or series_title).strip()
        zh_titles = [str(x).strip() for x in (work_meta.get("chinese_titles") or []) if str(x).strip()]
        chars_spec = [c for c in (work_meta.get("characters") or []) if isinstance(c, dict)]

        # 1) 先检查家里 5070 Ti 是否已经注册过这部作品的原声
        remote_voices = await reading_tts_irodori.list_remote_voices_raw(transport=irodori_transport)
        title_tokens = {_norm_title_token(t) for t in [series_title, jp_title, *zh_titles] if _norm_title_token(t)}
        matched_existing: list[dict[str, Any]] = []
        for rv in remote_voices:
            rv_work = _norm_title_token(rv.get("work") or "")
            if rv_work and any(tk in rv_work or rv_work in tk for tk in title_tokens):
                matched_existing.append(rv)

        if matched_existing and not force:
            cast_map: dict[str, str] = {}
            narr_name = str(work_meta.get("first_person_narrator") or "").strip()
            lead_name = str(work_meta.get("default_dialogue_lead") or "").strip()
            narr_voice = ""
            lead_voice = ""
            for rv in matched_existing:
                full_id = f"irodori:{rv['id']}"
                rv_name = str(rv.get("name") or "")
                rv_cv = str(rv.get("cv") or "")
                for ch in chars_spec:
                    cname = str(ch.get("name") or "").strip()
                    cv = str(ch.get("cv") or "").strip()
                    aliases = [cname, *[str(a).strip() for a in (ch.get("aliases") or []) if str(a).strip()]]
                    if (cv and cv in rv_cv) or any(a and a in rv_name for a in aliases):
                        for a in aliases:
                            if a:
                                cast_map[a] = full_id
                        if narr_name and cname == narr_name:
                            narr_voice = full_id
                        if lead_name and cname == lead_name:
                            lead_voice = full_id
                # 兜底用 "角色名 · 声优" 的前半段直接映射
                head = rv_name.split("·")[0].strip()
                if head and head not in cast_map:
                    cast_map[head] = full_id
            async with pool.acquire() as conn:
                bound_ids = await _bind_voices_to_series(
                    conn, rec, cast_map=cast_map, narrator_voice=narr_voice, dialogue_voice=lead_voice, actor=actor
                )
                await _save_prep_state(
                    conn,
                    book_id,
                    {
                        "voices_status": "ready",
                        "voices_detail": f"已复用 5070 Ti 库中 {len(matched_existing)} 位原声优并绑定全系列 {len(bound_ids)} 卷",
                        "matched_anime": jp_title,
                    },
                    actor=actor,
                )
            return {"ok": True, "status": "reused", "voices": [v["id"] for v in matched_existing], "bound_books": bound_ids}

        # 1.5) 断点续跑：若之前已有派给 5070 Ti 且尚未 commit 的 extract_job_id，直接接上轮询或认角，不重复拉流
        resumed_job_id = ""
        resumed_anime = ""
        if not force:
            async with pool.acquire() as conn:
                prev_st = await _load_prep_state(conn, book_id)
            prev_jid = str(prev_st.get("extract_job_id") or "").strip()
            if prev_jid:
                try:
                    jst_prev = await reading_tts_irodori.get_extract_job(prev_jid, transport=irodori_transport)
                    if jst_prev and jst_prev.get("status") in ("running", "done") and not jst_prev.get("committed_voices"):
                        resumed_job_id = prev_jid
                        resumed_anime = str(prev_st.get("matched_anime") or jp_title)
                        log.info("Resuming 5070 Ti extract job %s (status=%s) for book %s", prev_jid, jst_prev.get("status"), book_id)
                except Exception:
                    resumed_job_id = ""

        if resumed_job_id:
            job_id = resumed_job_id
            anime_name = resumed_anime
        else:
            # 2) 在 Emby 片库中检索对应动画（使用 Books 域内独立只读 Emby 客户端，不引入 cinema）
            emby_cfg = _load_emby_conf(settings)
            if not emby_cfg.ready:
                async with pool.acquire() as conn:
                    await _save_prep_state(
                        conn,
                        book_id,
                        {"voices_status": "no_emby", "voices_detail": "未配置 Emby 片库连接"},
                        actor=actor,
                    )
                return {"ok": False, "status": "no_emby"}

            async with pool.acquire() as conn:
                await _save_prep_state(
                    conn,
                    book_id,
                    {"voices_status": "searching_emby", "voices_detail": f"正在片库匹配《{zh_titles[0] if zh_titles else jp_title}》动画…"},
                    actor=actor,
                )

            matched_series: dict[str, Any] | None = None
            selected_eps: list[dict[str, Any]] = []
            async with _EmbyAudioClient(emby_cfg) as emby:
                queries = list(dict.fromkeys([*zh_titles, jp_title, series_title]))
                for q in queries:
                    if not q:
                        continue
                    try:
                        cat = await emby.catalog(q=q, size=10)
                        items = [x for x in (cat.get("items") or []) if x.get("id")]
                        if items:
                            matched_series = items[0]
                            break
                    except Exception:
                        continue
                if not matched_series:
                    async with pool.acquire() as conn:
                        await _save_prep_state(
                            conn,
                            book_id,
                            {"voices_status": "no_anime", "voices_detail": "片库中暂未找到对应动画，将使用通用日语精品声线"},
                            actor=actor,
                        )
                    return {"ok": False, "status": "no_anime"}

                series_id = str(matched_series["id"])
                detail = await emby.item(series_id)
                seasons = detail.get("seasons") or []

                async def _append_ep(ep_item: dict[str, Any], label: str, *, ss: int = 95, dur_s: int = 720) -> None:
                    ep_id = str(ep_item.get("id") or "")
                    if not ep_id:
                        return
                    try:
                        pinfo = await emby.play_info(ep_id)
                        src_id = str(pinfo.get("source") or pinfo.get("source_id") or "")
                        cont = str(pinfo.get("container") or "mkv")
                        url = ""
                        try:
                            url = await emby.resolve(ep_id, src_id, cont, "HakoniwaVoiceExtract/1.0")
                        except Exception as res_exc:
                            if src_id:
                                url = (
                                    f"{emby_cfg.url.rstrip('/')}/emby/videos/{ep_id}/stream.{cont}"
                                    f"?Static=true&MediaSourceId={src_id}&api_key={emby_cfg.key}"
                                )
                            else:
                                raise res_exc
                        if url:
                            selected_eps.append({"id": ep_id, "label": label, "url": url, "ss": ss, "duration_s": dur_s})
                    except Exception as exc:
                        log.warning("Emby resolve ep %s failed: %s", ep_id, exc)

                # 先扫描 Specials/Season 0 中的单人 Character PV（若有，单人干声纯度极高）
                sp_season = next((s for s in seasons if int(s.get("index") or -1) == 0), None)
                if sp_season:
                    try:
                        sp_eps = await emby.episodes(series_id, str(sp_season["id"]))
                        pv_eps = [
                            e for e in sp_eps
                            if any(tok in str(e.get("name") or "").lower() for tok in ("character pv", "キャラpv", "キャラクターpv"))
                        ][:2]
                        for idx_pv, ep in enumerate(pv_eps, 1):
                            await _append_ep(ep, f"PV{idx_pv:02d}", ss=0, dur_s=180)
                    except Exception:
                        pass

                # 挑第 1 季前 4 集里的关键 3 集（E01/E02/E04 往往比 E01~03 覆盖更多前期主要角色）
                first_season = next((s for s in seasons if int(s.get("index") or 0) == 1), None) or (seasons[0] if seasons else None)
                if first_season:
                    eps = await emby.episodes(series_id, str(first_season["id"]))
                    pick = [eps[0], eps[1], eps[3]] if len(eps) >= 4 else eps[:3]
                    for idx_ep, ep in enumerate(pick, 1):
                        await _append_ep(ep, f"E{idx_ep:02d}", ss=95, dur_s=720)

            if not selected_eps:
                async with pool.acquire() as conn:
                    await _save_prep_state(
                        conn,
                        book_id,
                        {
                            "voices_status": "failed",
                            "voices_detail": f"命中《{matched_series.get('name')}》但无法解析可抽音轨",
                            "matched_anime": str(matched_series.get("name") or ""),
                        },
                        actor=actor,
                    )
                return {"ok": False, "status": "no_streams"}

            # 3) 直接把 115 CDN 临时直链交给家里 5070 Ti 就地抽流并跑提纯聚类（零 OCI 流量中转、无需 OCI 装 ffmpeg）
            job_id = f"b{book_id}_{uuid.uuid4().hex[:8]}"
            anime_name = str(matched_series.get("name") or jp_title)
            ep_specs = [
                {
                    "label": ep["label"],
                    "url": ep["url"],
                    "user_agent": "HakoniwaVoiceExtract/1.0",
                    "ss": int(ep.get("ss", 95)),
                    "duration_s": int(ep.get("duration_s", 720)),
                }
                for ep in selected_eps
            ]
            async with pool.acquire() as conn:
                await _save_prep_state(
                    conn,
                    book_id,
                    {
                        "voices_status": "extracting",
                        "voices_detail": f"已将《{anime_name}》{len(ep_specs)} 条音轨派发给家里 5070 Ti 抽流提纯…",
                        "matched_anime": anime_name,
                        "extract_job_id": job_id,
                    },
                    actor=actor,
                )

            await reading_tts_irodori.start_extract_job(
                job_id, work=jp_title, episodes=ep_specs, dist_thresh=0.42, transport=irodori_transport
            )

        # 4) 轮询 5070 Ti 提取与聚类完成（最长等 30 分钟）
        stage_labels = {
            "downloading": f"家里 5070 Ti 正在直拉《{anime_name}》正片音轨…",
            "queued": "排队等待 5070 Ti 显存…",
            "separating": "5070 Ti 正在剥离 BGM 与去混响…",
            "slicing": "正在做 VAD 切句与信噪比筛优…",
            "clustering": "正在跑二次元声纹聚类与去串音校验…",
            "transcribing": "正在抽检各角色代表台词与基频特征…",
        }
        deadline = time.monotonic() + 1800.0
        report: dict[str, Any] | None = None
        while time.monotonic() < deadline:
            await asyncio.sleep(5.0)
            jst = await reading_tts_irodori.get_extract_job(job_id, transport=irodori_transport)
            if not jst:
                continue
            jstatus = str(jst.get("status") or "")
            jstage = str(jst.get("stage") or "")
            async with pool.acquire() as conn:
                await _save_prep_state(
                    conn,
                    book_id,
                    {
                        "voices_status": "extracting",
                        "voices_detail": stage_labels.get(jstage, f"5070 Ti 提取中 ({jstage})…"),
                        "matched_anime": anime_name,
                    },
                    actor=actor,
                )
            if jstatus == "done":
                report = jst.get("report") if isinstance(jst.get("report"), dict) else None
                break
            if jstatus == "failed":
                err = str(jst.get("error") or "5070 Ti 提取失败")
                async with pool.acquire() as conn:
                    await _save_prep_state(
                        conn, book_id, {"voices_status": "failed", "voices_detail": err[:180]}, actor=actor
                    )
                return {"ok": False, "status": "failed", "error": err}

        clusters = (report or {}).get("clusters") or []
        if not clusters:
            async with pool.acquire() as conn:
                await _save_prep_state(
                    conn, book_id, {"voices_status": "failed", "voices_detail": "未聚出有效干净角色簇"}, actor=actor
                )
            return {"ok": False, "status": "empty_clusters"}

        # 5) 用 Grok 根据每簇代表台词 + 基频性别 + 作品人物表自动认角
        async with pool.acquire() as conn:
            await _save_prep_state(
                conn,
                book_id,
                {"voices_status": "identifying", "voices_detail": f"Grok 正在识别 {len(clusters)} 组原声优角色归属…"},
                actor=actor,
            )

        mappings: list[dict[str, Any]] = []
        cast_map = {}
        narr_voice = ""
        lead_voice = ""
        if cfg is not None and getattr(cfg, "ready", False):
            llm = LLM(cfg, transport=llm_transport, purpose="books.tts_director_identify", interactive=False)
            try:
                sys_id = (
                    "你是日本动画声纹与台词归属专家。下面是从动画前几集剥离出的多个说话人簇，"
                    "包含每簇的累计时长、基频中位数(median_f0_hz，仅作软参考：日本少年男声优常达 180~260Hz，女低音可低至 170Hz)、"
                    "以及 Whisper 识别的日语代表台词（可能含少量同音字误识别）。\n"
                    "请**优先依据台词内容、自称词（僕/俺/私/あたし/～です調等）、互相称呼与剧情语境**，将高置信度的簇映射到具体角色。\n"
                    "严格要求：\n"
                    "1. 每个角色最多映射一个最纯净、语气最平稳自然、时长最足的簇（不要重复把两簇标给同一个人；同一主角若分出平稳叙述簇和喊叫簇，优先选平稳叙述簇）。\n"
                    "2. 无法确认的杂簇/路人簇直接跳过，不要硬猜。\n"
                    "只返回严格 JSON：\n"
                    "{\"mappings\":[{\"cluster_id\":\"cluster_01\",\"character_name\":\"规范日文全名\","
                    "\"aliases\":[\"简称/姓/名/绰号\"],\"cv\":\"声优日文全名\",\"voice_id\":\"ascii_snake_case\","
                    "\"gender\":\"male|female\",\"archetype\":\"male_teen|female_young|...\",\"is_narrator\":false,\"is_dialogue_lead\":false,\"confidence\":\"high|medium\"}]}"
                )
                slim_clusters = [
                    {
                        "cluster_id": c.get("cluster_id"),
                        "total_speech_s": c.get("total_speech_s"),
                        "ref_dur_s": c.get("ref_dur_s"),
                        "median_f0_hz": c.get("median_f0_hz"),
                        "gender_hint": c.get("gender_hint"),
                        "sample_lines": c.get("sample_lines") or [],
                    }
                    for c in clusters
                ]
                user_id = (
                    f"作品：{jp_title}（中文：{', '.join(zh_titles)}）\n"
                    f"第一人称旁白主角：{work_meta.get('first_person_narrator') or '无'}\n"
                    f"主要角色参考：{json.dumps(chars_spec, ensure_ascii=False)}\n"
                    f"提取到的说话人簇：{json.dumps(slim_clusters, ensure_ascii=False)}"
                )
                raw_map = await _chat_with_fallback(llm, cfg, sys_id, user_id, max_tokens=2200, high_accuracy=True)
                parsed_map = reading_compile.parse_loose_json(raw_map)
                if isinstance(parsed_map, dict) and isinstance(parsed_map.get("mappings"), list):
                    used_chars: set[str] = set()
                    used_cids: set[str] = set()
                    slug_prefix = re.sub(r"[^a-z0-9]+", "", hashlib.sha1(jp_title.encode()).hexdigest()[:6])
                    for item in parsed_map["mappings"]:
                        if not isinstance(item, dict):
                            continue
                        cid = str(item.get("cluster_id") or "").strip()
                        cname = str(item.get("character_name") or "").strip()
                        if not cid or not cname or cid in used_cids or cname in used_chars:
                            continue
                        cv = str(item.get("cv") or "").strip()
                        raw_vid = re.sub(r"[^a-zA-Z0-9_]+", "_", str(item.get("voice_id") or "").strip()).strip("_").lower()
                        if not raw_vid or len(raw_vid) < 3:
                            raw_vid = f"anime_{slug_prefix}_{cid}"
                        vid = raw_vid[:64]
                        used_cids.add(cid)
                        used_chars.add(cname)
                        disp_name = f"{cname} · {cv}" if cv else cname
                        mappings.append(
                            {
                                "cluster_id": cid,
                                "voice_id": vid,
                                "name": disp_name,
                                "work": jp_title,
                                "cv": cv,
                                "gender": str(item.get("gender") or "female").strip()[:12],
                                "archetype": str(item.get("archetype") or "").strip()[:32],
                            }
                        )
                        full_vid = f"irodori:{vid}"
                        aliases = [cname, *[str(a).strip() for a in (item.get("aliases") or []) if str(a).strip()]]
                        for a in aliases:
                            if a:
                                cast_map[a] = full_vid
                        if item.get("is_narrator") is True and not narr_voice:
                            narr_voice = full_vid
                        if item.get("is_dialogue_lead") is True and not lead_voice:
                            lead_voice = full_vid
            finally:
                await llm.aclose()

        if not mappings:
            async with pool.acquire() as conn:
                await _save_prep_state(
                    conn, book_id, {"voices_status": "failed", "voices_detail": "自动识别角色映射为空，请人工抽检"}, actor=actor
                )
            return {"ok": False, "status": "identify_empty"}

        # 6) 提交 5070 Ti 预编码 .pt 入库并全系列绑定
        commit_res = await reading_tts_irodori.commit_extract_job(
            job_id, mappings, cleanup=True, transport=irodori_transport
        )
        registered = commit_res.get("registered") or []
        async with pool.acquire() as conn:
            bound_ids = await _bind_voices_to_series(
                conn, rec, cast_map=cast_map, narrator_voice=narr_voice, dialogue_voice=lead_voice, actor=actor
            )
            names_preview = "、".join(m["name"].split("·")[0].strip() for m in mappings[:5])
            clusters_summary = [
                {
                    "cluster_id": m["cluster_id"],
                    "voice_id": m["voice_id"],
                    "name": m["name"],
                    "cv": m["cv"],
                }
                for m in mappings
            ]
            await _save_prep_state(
                conn,
                book_id,
                {
                    "voices_status": "ready",
                    "voices_detail": f"已自动提取并入库 {len(registered)} 位原声优（{names_preview}），绑定全系列 {len(bound_ids)} 卷",
                    "matched_anime": anime_name,
                    "extract_job_id": "",
                    "clusters_summary": clusters_summary,
                },
                actor=actor,
            )
        return {"ok": True, "status": "ready", "registered": registered, "bound_books": bound_ids}


_DIRECTOR_SYS_PROMPT = """你是日本轻小说顶配广播剧（Drama CD 级）总导演，专门为 Irodori-TTS v5（40 步完整版）编写高表现力朗读台本。

你的任务：给定连续的一段小说句表（每行格式：ID|D对话或N旁白|已有角色参考|文本），为**每一句**给出：
1. `role`：说话人或心声归属的**真实规范姓名**（**严禁输出「角色A」「角色B」「未知」等占位符！**）：
   - **对话句（D）**：必须结合前后文、自称词（わたし/私/僕/俺/わし）、称呼与双人交替规律给出真实角色名；无名路人用具体称谓（如「店員」「教師」「男子生徒」）。
   - **旁白与内心想法（N）**：在第一人称轻小说或多视角交替章节（如《安達としまむら》岛村/安达视角切换、《変態王子と笑わない猫。》横寺视角、《物語シリーズ》阿良良木历/羽川/神原/抚子视角）中，**凡是属于某位角色的第一人称内心独白、心理活动、想法、吐槽或该角色视角的叙述，必须直接填该角色的规范姓名**（例如「しまむら」「安達」「横寺陽人」「阿良々木暦」「羽川翼」），不要笼统填「旁白」！只有完全客观中立的章节标题、版权提示、后记或无特定视角的纯景物说明才填 `"旁白"`。
   - 同一角色全章必须前后使用完全一致的规范姓名（优先沿用已知规范角色名）。
2. `tagged`：在**绝对不改动原句任何日文汉字/假名/文字**的前提下，加入 Irodori-TTS v5 官方原生英文小写演技标签。
3. `style`：一句简短自然的**日语**朗读演出说明（只写情绪、能量、节奏，如「軽快で少し呆れたツッコミ調」「淡々と無表情で静かに話す」「落ち着いた一人称の語りで丁寧に」；绝不写音色/性别/年龄）。
4. `emo`：映射一个箱庭兼容基础情绪（`whispering|sighing|excited|nervous|sad|angry|laughing|soft` 或空串），供离线回落 Fish 时使用。

Irodori-TTS v5 官方标注铁律（必须严格遵守）：
- **Delivery Tag（语气/演技标签）**：英文小写 2~3 个词，用逗号或 and 连接，放在句首或情绪转折处：
  例如 `[calm, measured narration]`、`[dry, amused narration]`、`[playful, teasing]`、`[deadpan, flat, calm]`、`[flustered, sharp]`、`[shy, breathy]`、`[warm, gentle]`、`[weary, exasperated]`、`[cheerful, animated]`、`[hesitant, nervous]`、`[stern, forceful]`、`[melancholic, soft]`。
- **Event Tag（气口/呼吸/声音事件标签）**：按场景恰当放在句首或 `、` `…` `。` 处，切忌滥用：
  例如 `[soft inhalation]`、`[pause]`、`[soft breathy sigh]`、`[soft breathy chuckle]`、`[soft breathy giggle]`、`[sharp gasp]`、`[quick inhalation]`、`[breathy exhale]`。
- **Scoped Tag（7 个官方范围标签，必须成对闭合）**：仅允许 `<soft>...</soft>`、`<whisper>...</whisper>`、`<slow>...</slow>`、`<fast>...</fast>`、`<forceful>...</forceful>`、`<emphasis>...</emphasis>`、`<stress>...</stress>`。
  嵌套顺序规则：`<soft>` / `<whisper>` 包裹整句且 Delivery Tag 放里面（如 `<soft>[gentle, breathy]……ありがとう。</soft>`）；`<forceful>` / `<fast>` / `<slow>` 放在 Delivery Tag 之后（如 `[flustered, sharp]<forceful>変態さん！</forceful>`）。
- **严禁**：
  - 禁止输出 `角色A` / `角色B` / `角色C` 等占位符；
  - 禁止日文标签如 `[笑い]`、`[怒る]`；禁止圆括号 `(laughs)` 或星号 `*sigh*`；禁止自造 XML 标签如 `<angry>`；
  - **禁止增删或改写原句正文字符**！原句是什么字，剥离标签后必须一字不差。

只返回严格 JSON：
{
  "speakers": [{"name": "角色规范名", "gender": "male|female|neutral", "archetype": "child|female_young|female_gentle|female_mature|male_teen|male_calm|male_mature|male_elder", "named": true, "trait": "6字内气质"}],
  "items": [
    {"id": 0, "role": "しまむら", "tagged": "[calm, measured narration]原文...", "style": "落ち着いた一人称の語り口", "emo": ""}
  ]
}"""


async def _direct_single_chapter(
    pool: asyncpg.Pool,
    cfg: Any,
    *,
    book_id: int,
    book_title: str,
    chapter_index: int,
    known_speakers: list[str],
    narrator_hint: str = "",
    alias_map: dict[str, str] | None = None,
    force: bool = False,
    chunk_concurrency: int = 6,
    director_models: list[str] | None = None,
    settings: Settings | None = None,
    actor: str = "owner",
    llm_transport: Any = None,
) -> dict[str, Any]:
    """用多路并发精标单个正文章节，落盘至 books.tts_prepared.<book_id>.<chapter_index>。"""
    eff_aliases = alias_map or {}
    model_pool = _director_model_pool(director_models)
    async with pool.acquire() as conn:
        existing_raw = await conn.fetchval(
            "SELECT value FROM settings WHERE key=$1",
            reading_tts_script._prepared_key(book_id, chapter_index),
        )
        existing_obj = json.loads(existing_raw) if existing_raw else {}
        if not force and existing_obj.get("director_version") == DIRECTOR_VERSION:
            v0 = next(iter((existing_obj.get("variants") or {}).values()), {})
            iro_prev = v0.get("irodori_lines") or []
            styles_prev = v0.get("style_captions") if isinstance(v0.get("style_captions"), list) else None
            roles_prev = v0.get("roles") or []
            bad_prev = sum(1 for x in roles_prev if str(x or "").strip() in _PLACEHOLDER_ROLES)
            if iro_prev and styles_prev is not None:
                prev_ratio = _compute_rich_ratio(iro_prev, styles_prev, roles_prev)
            else:
                prev_ratio = existing_obj.get("rich_ratio")
                if not isinstance(prev_ratio, (int, float)):
                    prev_ratio = _compute_rich_ratio(iro_prev) if iro_prev else 0.0
            # 仅跳过“零占位符角色 + 达标精标率”的健康章节
            if bad_prev == 0 and (len(iro_prev) < 20 or float(prev_ratio) >= MIN_RICH_RATIO):
                return {
                    "ok": True,
                    "chapter_index": chapter_index,
                    "skipped": True,
                    "rich_ratio": float(prev_ratio),
                    "speakers": existing_obj.get("speakers") or [],
                }
            log.info(
                "Auto-refining chapter book=%s ch=%s (bad_roles=%d, prev rich_ratio=%.2f < %.2f)",
                book_id, chapter_index, bad_prev, float(prev_ratio), MIN_RICH_RATIO,
            )

        chapter = await reading_tts_script.get_chapter_tts_sentences(
            conn, book_id, chapter_index, settings=settings
        )

    lines = chapter.get("sentences") or []
    if not lines:
        return {"ok": True, "chapter_index": chapter_index, "skipped": True, "speakers": []}

    digest = reading_tts_script._script_digest(lines)
    # 复用已有基础分角作为强锚点（预先做规范别名归一，防止旧别名继续污染本轮提示词）
    prior_roles: list[str] = []
    if isinstance(existing_obj.get("variants"), dict):
        v = existing_obj["variants"].get(digest)
        if isinstance(v, dict) and isinstance(v.get("roles"), list) and len(v["roles"]) == len(lines):
            prior_roles = [
                reading_tts_presets.canonicalize_speaker_name(str(x or ""), eff_aliases) if eff_aliases else str(x or "")
                for x in v["roles"]
            ]

    # 按 24 句 / 1500 字精切小块，彻底杜绝长 JSON 截断；每块附带前 6 句上下文保持角色视角与情绪连续
    blocks: list[tuple[int, int]] = []
    i = 0
    n = len(lines)
    while i < n:
        end = i
        chars = 0
        while end < n and (end - i) < 24 and chars < 1500:
            chars += len(lines[end].get("spoken_text") or lines[end].get("text") or "") + 20
            end += 1
        if end == i:
            end = i + 1
        blocks.append((i, end))
        i = end

    sem = asyncio.Semaphore(max(1, min(chunk_concurrency, 8)))
    llm = LLM(cfg, transport=llm_transport, purpose="books.tts_director", interactive=False)
    block_results: list[dict[str, Any]] = [{} for _ in blocks]

    async def _call_range(lo: int, hi: int, label: str, *, slot_index: int = 0) -> dict[str, Any]:
        ctx_lo = max(0, lo - 6)
        ctx_lines = [
            f"(上文参考) {k}|{'D' if lines[k]['is_dialogue'] else 'N'}|{(prior_roles[k] if k < len(prior_roles) and prior_roles[k] not in _PLACEHOLDER_ROLES else '')}|{lines[k]['text'][:180]}"
            for k in range(ctx_lo, lo)
        ]
        target_lines = [
            f"{k}|{'D' if lines[k]['is_dialogue'] else 'N'}|{(prior_roles[k] if k < len(prior_roles) and prior_roles[k] not in _PLACEHOLDER_ROLES else '')}|{(lines[k].get('spoken_text') or lines[k]['text'])[:260]}"
            for k in range(lo, hi)
        ]
        hint_parts = [f"书名：《{book_title}》（第 {chapter_index} 节，{label}）"]
        if narrator_hint:
            hint_parts.append(f"主要第一人称视角参考：{narrator_hint}（若本段明显切换到另一位角色视角或心声，请直接标成那位角色的真实姓名）")
        if known_speakers:
            hint_parts.append(f"已知规范角色名（请严格沿用，严禁输出角色A/B）：{', '.join(known_speakers[:20])}")
        if ctx_lines:
            hint_parts.append("【前文衔接（不需要输出）】\n" + "\n".join(ctx_lines))
        hint_parts.append(f"【需要精标的句表（必须覆盖 ID {lo} 到 {hi - 1} 全部 {hi - lo} 句，绝不漏句）】\n" + "\n".join(target_lines))
        user_msg = "\n".join(hint_parts)
        pref: list[str] | None = None
        if model_pool:
            off = slot_index % len(model_pool)
            pref = model_pool[off:] + model_pool[:off]
        raw = await _chat_with_fallback(
            llm, cfg, _DIRECTOR_SYS_PROMPT, user_msg, max_tokens=6000, preferred_models=pref
        )
        parsed = reading_compile.parse_loose_json(raw)
        return parsed if isinstance(parsed, dict) else {}

    def _collect_valid_ids(parsed: dict[str, Any], lo: int, hi: int) -> set[int]:
        items = parsed.get("items") or []
        if not isinstance(items, list):
            return set()
        seen: set[int] = set()
        for it in items:
            if isinstance(it, dict):
                try:
                    sid = int(it.get("id"))
                    r = str(it.get("role") or "").strip()
                    if lo <= sid < hi and str(it.get("tagged") or "").strip() and r and r not in _PLACEHOLDER_ROLES:
                        seen.add(sid)
                except (TypeError, ValueError):
                    pass
        return seen

    async def _run_range_recursive(lo: int, hi: int, label: str, depth: int = 0, slot_index: int = 0) -> dict[str, Any]:
        parsed = await _call_range(lo, hi, label, slot_index=slot_index)
        span = hi - lo
        got = _collect_valid_ids(parsed, lo, hi)
        missing = [k for k in range(lo, hi) if k not in got]
        missing_dlg = [k for k in missing if lines[k]["is_dialogue"]]
        # 严守零漏标：只要缺失对话句或命中率 < 85%，就递归细分补跑（最多深 2 层，细到 ~6 句）
        if depth < 2 and (missing_dlg or len(missing) > max(2, int(span * 0.15))):
            if span >= 10:
                mid = lo + span // 2
                log.info(
                    "Refining %s book=%s ch=%s (missing=%d, missing_dlg=%d) -> splitting %d..%d & %d..%d",
                    label, book_id, chapter_index, len(missing), len(missing_dlg), lo, mid - 1, mid, hi - 1,
                )
                p1 = await _run_range_recursive(lo, mid, f"{label}a", depth + 1, slot_index=slot_index)
                p2 = await _run_range_recursive(mid, hi, f"{label}b", depth + 1, slot_index=slot_index + 1)
                return {
                    "speakers": [*(parsed.get("speakers") or []), *(p1.get("speakers") or []), *(p2.get("speakers") or [])],
                    "items": [*(parsed.get("items") or []), *(p1.get("items") or []), *(p2.get("items") or [])],
                }
            else:
                p_retry = await _call_range(lo, hi, f"{label}_retry", slot_index=slot_index + 1)
                return {
                    "speakers": [*(parsed.get("speakers") or []), *(p_retry.get("speakers") or [])],
                    "items": [*(parsed.get("items") or []), *(p_retry.get("items") or [])],
                }
        return parsed

    async def _run_block(b_idx: int, lo: int, hi: int) -> None:
        async with sem:
            block_results[b_idx] = await _run_range_recursive(
                lo, hi, f"片段 {b_idx + 1}/{len(blocks)}", depth=0, slot_index=chapter_index + b_idx
            )

    try:
        await asyncio.gather(*(_run_block(idx, lo, hi) for idx, (lo, hi) in enumerate(blocks)))
    finally:
        await llm.aclose()

    # 合并全部块结果，缺行自动按原角色+克制默认标签补齐，绝不失败崩溃
    roles_out: list[str] = [
        (prior_roles[k] if k < len(prior_roles) and prior_roles[k] else ("角色A" if lines[k]["is_dialogue"] else "旁白"))
        for k in range(n)
    ]
    irodori_out: list[str] = ["" for _ in range(n)]
    styles_out: list[str] = ["" for _ in range(n)]
    emos_out: list[str] = ["" for _ in range(n)]
    speakers_meta: dict[str, dict[str, Any]] = {}

    if isinstance(existing_obj.get("speakers"), list):
        for sp in existing_obj["speakers"]:
            if isinstance(sp, dict) and sp.get("name"):
                speakers_meta[str(sp["name"])] = dict(sp)

    for res in block_results:
        if not isinstance(res, dict):
            continue
        for sp in (res.get("speakers") or [])[:24]:
            if not isinstance(sp, dict):
                continue
            nm = str(sp.get("name") or "").strip()[:32]
            if not nm or nm == "旁白":
                continue
            cur = speakers_meta.get(nm) or {}
            speakers_meta[nm] = {
                "name": nm,
                "gender": str(sp.get("gender") or cur.get("gender") or "neutral").strip().lower()[:12],
                "archetype": str(sp.get("archetype") or cur.get("archetype") or "").strip().lower()[:24],
                "named": bool(sp.get("named", cur.get("named", True))),
                "trait": str(sp.get("trait") or cur.get("trait") or "").strip()[:32],
            }
        items = res.get("items") or []
        if not isinstance(items, list):
            continue
        for item in items:
            if not isinstance(item, dict):
                continue
            try:
                sid = int(item.get("id"))
            except (TypeError, ValueError):
                continue
            if not (0 <= sid < n):
                continue
            orig_spoken = str(lines[sid].get("spoken_text") or lines[sid].get("text") or "").strip()
            role = str(item.get("role") or "").strip()[:36]
            if role and role not in _PLACEHOLDER_ROLES:
                roles_out[sid] = role
                if role != "旁白" and role not in speakers_meta:
                    speakers_meta[role] = {"name": role, "gender": "neutral", "named": True, "trait": ""}
            tagged = sanitize_irodori_line(str(item.get("tagged") or ""), orig_spoken)
            if tagged:
                irodori_out[sid] = tagged
            st = str(item.get("style") or "").strip()[:180]
            if st:
                styles_out[sid] = st
            emo = reading_tts_script._normalize_emotion_tag(item.get("emo") or "")
            if emo:
                emos_out[sid] = emo

    # 二次兜底消除任何残留占位符角色：依据同段/相邻对话与前后旁白说话人线索补回真实角色
    for k in range(n):
        if roles_out[k] in _PLACEHOLDER_ROLES:
            resolved = ""
            # 1) 同段落前一句对话沿用同一说话人
            if k > 0 and lines[k].get("p_idx") == lines[k - 1].get("p_idx") and roles_out[k - 1] not in (*_PLACEHOLDER_ROLES, "旁白"):
                resolved = roles_out[k - 1]
            # 2) 前后 2 句内的旁白明确提到了已知角色名
            if not resolved:
                for nbr in (k - 1, k + 1, k - 2, k + 2):
                    if 0 <= nbr < n and not lines[nbr]["is_dialogue"]:
                        t_nbr = str(lines[nbr].get("text") or "")
                        for kn in known_speakers:
                            if kn and kn in t_nbr and kn not in _PLACEHOLDER_ROLES:
                                resolved = kn
                                break
                    if resolved:
                        break
            # 3) 最近一句已知非旁白说话人
            if not resolved:
                for back in range(k - 1, max(-1, k - 8), -1):
                    if roles_out[back] not in (*_PLACEHOLDER_ROLES, "旁白"):
                        resolved = roles_out[back]
                        break
            roles_out[k] = resolved or (narrator_hint if narrator_hint else "旁白")

    # 落盘前做规范别名归一与角色画像补全：根除同一角色分裂成两个名字（如 しまむら / 島村抱月、横寺陽人 / 横寺）
    roles_out, speakers_meta = normalize_chapter_roles_and_speakers(roles_out, speakers_meta, eff_aliases)

    # 为极少数漏标句补足自然默认标签
    for k in range(n):
        if not irodori_out[k]:
            orig_spoken = str(lines[k].get("spoken_text") or lines[k].get("text") or "").strip()
            irodori_out[k] = (
                f"[conversational, natural]{orig_spoken}"
                if lines[k]["is_dialogue"]
                else f"[calm, measured narration]{orig_spoken}"
            )
        if not styles_out[k]:
            styles_out[k] = "自然で表現豊かな会話口調" if lines[k]["is_dialogue"] else "落ち着いた自然な朗読調"

    rich_ratio = _compute_rich_ratio(irodori_out, styles_out, roles_out)
    async with pool.acquire() as conn:
        count = await reading_tts_script.save_prepared_script(
            conn,
            book_id,
            chapter_index,
            {
                "digest": digest,
                "roles": roles_out,
                "speakers": speakers_meta,
                "uncertain": [],
                "irodori_lines": irodori_out,
                "style_captions": styles_out,
                "emotions": emos_out,
                "director_version": DIRECTOR_VERSION,
                "rich_ratio": rich_ratio,
            },
            actor=actor,
            settings=settings,
        )
    return {
        "ok": True,
        "chapter_index": chapter_index,
        "skipped": False,
        "sentence_count": count,
        "rich_ratio": rich_ratio,
        "speakers": list(speakers_meta.values()),
    }


async def direct_book_chapters(
    pool: asyncpg.Pool,
    sealer: Sealer | None,
    book_id: int,
    *,
    priority_chapter: int | None = None,
    chapter_concurrency: int = 1,
    chunk_concurrency: int = 6,
    force: bool = False,
    director_models: list[str] | None = None,
    settings: Settings | None = None,
    actor: str = "owner",
    llm_transport: Any = None,
) -> dict[str, Any]:
    """用书级排队锁 + 多路块并发将整本书的正文章节逐章落盘精标为顶配广播剧台本。"""
    model_pool = _director_model_pool(director_models)
    model_label = " / ".join(model_pool) if model_pool else "Grok"
    if sealer is None:
        return {"ok": False, "error": "sealer unavailable"}
    if _BOOK_SCRIPT_SEM.locked():
        async with pool.acquire() as conn:
            await _save_prep_state(
                conn,
                book_id,
                {"script_status": "queued", "script_detail": f"排队等待 {model_label} 精标…"},
                actor=actor,
            )
    async with _BOOK_SCRIPT_SEM:
        return await _direct_book_chapters_locked(
            pool,
            sealer,
            book_id,
            priority_chapter=priority_chapter,
            chapter_concurrency=chapter_concurrency,
            chunk_concurrency=chunk_concurrency,
            force=force,
            model_pool=model_pool,
            model_label=model_label,
            settings=settings,
            actor=actor,
            llm_transport=llm_transport,
        )


async def _direct_book_chapters_locked(
    pool: asyncpg.Pool,
    sealer: Sealer,
    book_id: int,
    *,
    priority_chapter: int | None = None,
    chapter_concurrency: int = 1,
    chunk_concurrency: int = 6,
    force: bool = False,
    model_pool: list[str] | None = None,
    model_label: str = "Grok",
    settings: Settings | None = None,
    actor: str = "owner",
    llm_transport: Any = None,
) -> dict[str, Any]:
    async with pool.acquire() as conn:
        rec = await books.get_library_record(conn, int(book_id))
        if rec is None:
            raise books.BooksNotFound("找不到这本书")
        cfg = await load_config(conn, sealer)
        if not getattr(cfg, "ready", False):
            await _save_prep_state(conn, book_id, {"script_status": "failed", "script_detail": "未配置语言模型网关"}, actor=actor)
            return {"ok": False, "error": "llm_not_ready"}
        content_chs = await _list_book_content_chapters(conn, book_id, settings=settings)
        cast_store = await reading_tts_script.load_book_cast_store(conn, book_id)
        cached_series_meta = await _load_series_meta(conn, rec)

    if not content_chs:
        return {"ok": True, "chapters_total": 0, "chapters_done": 0}

    ch_indices = [int(c["chapter_index"]) for c in content_chs]
    # 优先把当前正在看的章节排在第一位
    if priority_chapter is not None and int(priority_chapter) in ch_indices:
        ch_indices.remove(int(priority_chapter))
        ch_indices.insert(0, int(priority_chapter))

    # 同系列自动继承前卷已沉淀的规范角色表与别名表，避免跨卷漂移与重复请求
    series_title = _series_base_title(rec)
    meta = dict(cached_series_meta) if isinstance(cached_series_meta, dict) else {}
    if not meta.get("characters"):
        llm_meta = LLM(cfg, transport=llm_transport, purpose="books.tts_director_meta", interactive=False)
        try:
            fresh_meta = await _identify_work_metadata(llm_meta, cfg, series_title=series_title, authors=str(rec.get("authors") or ""))
            if isinstance(fresh_meta, dict) and fresh_meta:
                meta = {**meta, **fresh_meta}
                async with pool.acquire() as conn:
                    await _save_series_meta(conn, rec, meta, actor=actor)
        except Exception:
            pass
        finally:
            await llm_meta.aclose()

    alias_map, known_speakers = build_series_alias_map(
        series_title,
        series_meta=meta,
        cast_map=cast_store.get("fish-audio") or {},
    )
    raw_narr = str(meta.get("first_person_narrator") or "").strip()
    narrator_hint = reading_tts_presets.canonicalize_speaker_name(raw_narr, alias_map) if raw_narr else ""

    done_count = 0
    failed_chapters: list[int] = []
    total = len(ch_indices)
    book_title = str(rec.get("title") or "")

    async def _process_ch(ch_idx: int) -> None:
        nonlocal done_count
        try:
            res = await _direct_single_chapter(
                pool,
                cfg,
                book_id=book_id,
                book_title=book_title,
                chapter_index=ch_idx,
                known_speakers=list(known_speakers),
                narrator_hint=narrator_hint,
                alias_map=alias_map,
                force=force,
                chunk_concurrency=chunk_concurrency,
                director_models=model_pool or None,
                settings=settings,
                actor=actor,
                llm_transport=llm_transport,
            )
            for sp in res.get("speakers") or []:
                raw_nm = str(sp.get("name") or "").strip()
                nm = reading_tts_presets.canonicalize_speaker_name(raw_nm, alias_map) if raw_nm else ""
                if nm and nm not in known_speakers and reading_tts_script.is_valid_speaker_name(nm):
                    known_speakers.append(nm)
            done_count += 1
            async with pool.acquire() as conn:
                await _save_prep_state(
                    conn,
                    book_id,
                    {
                        "script_status": "directing" if done_count < total else "ready",
                        "script_detail": f"{model_label} 顶配广播剧台本已精标 {done_count}/{total} 章",
                    },
                    actor=actor,
                )
        except Exception as exc:
            log.exception("direct chapter failed book=%s ch=%s: %s", book_id, ch_idx, exc)
            failed_chapters.append(ch_idx)

    # 先标优先章让用户第一时间开听，再多章并行扫完全书
    async with pool.acquire() as conn:
        await _save_prep_state(
            conn,
            book_id,
            {"script_status": "directing", "script_detail": f"{model_label} 正在优先精标首章（共 {total} 章）…"},
            actor=actor,
        )
    await _process_ch(ch_indices[0])

    if len(ch_indices) > 1:
        ch_sem = asyncio.Semaphore(max(1, min(chapter_concurrency, 3)))

        async def _guarded(idx: int) -> None:
            async with ch_sem:
                await _process_ch(idx)

        await asyncio.gather(*(_guarded(idx) for idx in ch_indices[1:]))

    # 把本卷新发现的规范人物沉淀回系列元数据，供同系列后续卷自动继承防别名漂移
    prev_disc = [str(x).strip() for x in (meta.get("discovered_speakers") or []) if str(x).strip()]
    merged_disc = list(dict.fromkeys([*prev_disc, *known_speakers]))[:48]
    if merged_disc != prev_disc:
        meta["discovered_speakers"] = merged_disc
        async with pool.acquire() as conn:
            await _save_series_meta(conn, rec, meta, actor=actor)

    final_script_status = "ready" if not failed_chapters else ("partial" if done_count > 0 else "failed")
    async with pool.acquire() as conn:
        await _save_prep_state(
            conn,
            book_id,
            {
                "script_status": final_script_status,
                "script_detail": (
                    f"全书 {done_count}/{total} 章顶配台本已就绪"
                    if not failed_chapters
                    else f"已精标 {done_count}/{total} 章（失败章节：{failed_chapters}）"
                ),
            },
            actor=actor,
        )
    return {
        "ok": not failed_chapters,
        "chapters_total": total,
        "chapters_done": done_count,
        "failed_chapters": failed_chapters,
    }


async def run_book_drama_prep(
    pool: asyncpg.Pool,
    sealer: Sealer | None,
    book_id: int,
    *,
    priority_chapter: int | None = None,
    force_voices: bool = False,
    force_script: bool = False,
    skip_voices: bool = False,
    skip_script: bool = False,
    director_models: list[str] | None = None,
    settings: Settings | None = None,
    actor: str = "owner",
    llm_transport: Any = None,
    irodori_transport: httpx.AsyncBaseTransport | None = None,
) -> dict[str, Any]:
    """并行推进：原声干声自动提取绑定 + 多模型并发全书顶配台本精标。"""
    async with pool.acquire() as conn:
        await _save_prep_state(
            conn,
            book_id,
            {"status": "running", "error": ""},
            actor=actor,
        )

    async def _v_task() -> dict[str, Any]:
        if skip_voices:
            return {"ok": True, "skipped": True}
        return await ensure_series_anime_voices(
            pool,
            sealer,
            book_id,
            force=force_voices,
            settings=settings,
            actor=actor,
            llm_transport=llm_transport,
            irodori_transport=irodori_transport,
        )

    async def _s_task() -> dict[str, Any]:
        if skip_script:
            return {"ok": True, "skipped": True}
        return await direct_book_chapters(
            pool,
            sealer,
            book_id,
            priority_chapter=priority_chapter,
            force=force_script,
            director_models=director_models,
            settings=settings,
            actor=actor,
            llm_transport=llm_transport,
        )

    v_res, s_res = await asyncio.gather(_v_task(), _s_task(), return_exceptions=True)
    err_parts: list[str] = []
    v_ok = True
    s_ok = True
    if isinstance(v_res, Exception):
        v_ok = False
        log.exception("drama prep voices error book=%s: %s", book_id, v_res)
        err_parts.append(f"原声提取失败: {v_res}")
    elif isinstance(v_res, dict) and v_res.get("ok") is False:
        v_ok = False
        err_parts.append(f"原声提取未完成: {v_res.get('error') or 'unavailable'}")

    if isinstance(s_res, Exception):
        s_ok = False
        log.exception("drama prep script error book=%s: %s", book_id, s_res)
        err_parts.append(f"台本精标失败: {s_res}")
    elif isinstance(s_res, dict) and s_res.get("ok") is False:
        s_ok = False
        err_parts.append(f"台本精标未完整完成: {s_res.get('error') or s_res.get('failed_chapters') or 'partial'}")

    if not v_ok and not s_ok:
        final_status = "failed"
    elif not err_parts:
        final_status = "ready"
    elif (not s_ok) and isinstance(s_res, dict) and int(s_res.get("chapters_done") or 0) > 0:
        final_status = "partial"
    elif not s_ok:
        final_status = "failed"
    else:
        final_status = "partial"
    async with pool.acquire() as conn:
        await _save_prep_state(
            conn,
            book_id,
            {"status": final_status, "error": "; ".join(err_parts)[:260]},
            actor=actor,
        )
    return {
        "ok": not err_parts,
        "status": final_status,
        "voices": v_res if not isinstance(v_res, Exception) else {"ok": False, "error": str(v_res)},
        "script": s_res if not isinstance(s_res, Exception) else {"ok": False, "error": str(s_res)},
    }


def kick_book_drama_prep(
    state_obj: Any,
    book_id: int,
    *,
    priority_chapter: int | None = None,
    force_voices: bool = False,
    force_script: bool = False,
    skip_voices: bool = False,
    skip_script: bool = False,
    director_models: list[str] | None = None,
    actor: str = "owner",
) -> bool:
    """在应用事件循环后台非阻塞拉起顶配广播剧准备任务（按 book_id 去重，不重复开跑）。"""
    bid = int(book_id)
    existing = _ACTIVE_TASKS.get(bid)
    if existing is not None and not existing.done():
        return False

    async def _runner() -> None:
        try:
            await run_book_drama_prep(
                state_obj.pool,
                getattr(state_obj, "sealer", None),
                bid,
                priority_chapter=priority_chapter,
                force_voices=force_voices,
                force_script=force_script,
                skip_voices=skip_voices,
                skip_script=skip_script,
                director_models=director_models,
                settings=getattr(state_obj, "settings", None),
                actor=actor,
                llm_transport=getattr(state_obj, "llm_transport", None),
            )
        except Exception as exc:
            log.exception("background drama prep crashed book=%s: %s", bid, exc)
        finally:
            if _ACTIVE_TASKS.get(bid) is task:
                _ACTIVE_TASKS.pop(bid, None)

    task = asyncio.create_task(_runner(), name=f"book-drama-prep-{bid}")
    _ACTIVE_TASKS[bid] = task
    return True
