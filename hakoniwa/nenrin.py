"""年轮的客户端。「人生」只经年轮的公开接口读写：HTTP 读（项目、图谱、事实、变更流），MCP 写（write_fact）。
不碰年轮的库，年轮也不知道「人生」存在。「人生」在年轮里是 local 类客户端 hakoniwa（读写，不带封存）。"""

from __future__ import annotations

import asyncio
import json
import re
import time
from typing import Any

import httpx

from .config import Settings

FACT_REF_RE = re.compile(r"#(\d{2,7})\b")
# 保持 native_memory.extract_explicit_crossrefs 原有词表 100% 兼容
LEGACY_OVERRIDE_CUE_RE = re.compile(r"推翻|取代|取消|覆盖|改为|改回|不再|收窄|放弃|替换|撤销|停掉|作废")
OVERRIDE_CUE_RE = re.compile(r"推翻|取代|取消|覆盖|改为|改回|不再|收窄|放弃|替换|撤销|停掉|作废|改口|缩窄")
NARROW_CUE_RE = re.compile(r"收窄|缩窄|仅允许|除外|例外|限制为|不再.{0,12}只|只允许|仅限")
_BG_REF_PREFIX_RE = re.compile(r"(?:讨论见|详见|参见|另见|见|来源|沿用|延续|参考|对应|基于|依据|同|附)\s*[：:（(]?\s*$")
_CLAUSE_SEP_RE = re.compile(r"[。！？；;\n]")
DEFAULT_EXCLUDED_PROJECTS: tuple[str, ...] = ("用户画像与偏好",)


def _reference_override_kind(text: str, match: re.Match[str]) -> str | None:
    """仅当 #id 所在同一子句的紧邻窗口内存在覆写/收窄动词且非背景参照前缀时，才判定为覆写或收窄。"""
    start, end = match.start(), match.end()
    left_sep = 0
    for m in _CLAUSE_SEP_RE.finditer(text, 0, start):
        left_sep = m.end()
    right_m = _CLAUSE_SEP_RE.search(text, end)
    right_sep = right_m.start() if right_m else len(text)
    before = text[left_sep:start]
    if _BG_REF_PREFIX_RE.search(before):
        return None
    local_before = before[-18:]
    local_after = text[end : min(right_sep, end + 20)]
    window = local_before + local_after
    if NARROW_CUE_RE.search(window):
        return "收窄边界"
    if OVERRIDE_CUE_RE.search(window):
        return "覆写点名"
    return None


def _clip(text: str, limit: int) -> str:
    s = re.sub(r"\s+", " ", str(text or "")).strip()
    return s if len(s) <= limit else s[: max(1, limit - 1)] + "…"


def _fact_id(f: dict[str, Any]) -> int:
    try:
        return int(f.get("id") or 0)
    except (TypeError, ValueError):
        return 0


def _fact_order_key(f: dict[str, Any]) -> tuple[str, int]:
    return (str(f.get("evidence_date") or ""), _fact_id(f))


def extract_explicit_crossrefs(facts: list[dict[str, Any]], *, limit: int = 12) -> list[str]:
    """从活跃年轮事实正文里提取显式点名互引（#编号），后写置前并列展示，不自动改取代关系。"""
    by_id: dict[int, dict[str, Any]] = {}
    for f in facts:
        if not isinstance(f, dict):
            continue
        fid = _fact_id(f)
        if fid > 0:
            by_id[fid] = f
    hits: list[tuple[int, int, str]] = []
    seen_pairs: set[tuple[int, int]] = set()
    for fid, cur in sorted(by_id.items(), key=lambda kv: _fact_order_key(kv[1]), reverse=True):
        txt = str(cur.get("text") or "")
        has_cue = bool(LEGACY_OVERRIDE_CUE_RE.search(txt))
        for m in FACT_REF_RE.finditer(txt):
            ref_id = int(m.group(1))
            if ref_id == fid or ref_id not in by_id:
                continue
            target = by_id[ref_id]
            cross_proj = str(cur.get("project") or "") != str(target.get("project") or "")
            if not (has_cue or cross_proj):
                continue
            pair = (fid, ref_id)
            if pair in seen_pairs:
                continue
            seen_pairs.add(pair)
            tag = "覆写/收窄点名" if has_cue else "跨项目点名"
            line = (
                f"- [{tag}] 后写 #{fid}（{cur.get('evidence_date', '')} · {cur.get('project', '')}）：{_clip(txt, 220)}\n"
                f"  ↳ 指向仍活跃的 #{ref_id}（{target.get('evidence_date', '')} · {target.get('project', '')}）：{_clip(str(target.get('text') or ''), 220)}"
            )
            hits.append((1 if has_cue else 0, fid, line))
    hits.sort(key=lambda x: (x[0], x[1]), reverse=True)
    return [x[2] for x in hits[:limit]]


def resolve_fact_crossrefs(
    facts: list[dict[str, Any]],
    reference_pool: list[dict[str, Any]] | None = None,
    *,
    inject_cross_project: bool = True,
    max_injected: int = 4,
    exclude_injected_projects: tuple[str, ...] = DEFAULT_EXCLUDED_PROJECTS,
) -> list[dict[str, Any]]:
    """实时标注跨项目/同项目显式 #id 覆写与更窄口径边界，后写置前、旧条降权留作对照，绝不自动改写年轮。"""
    base = [dict(f) for f in facts if isinstance(f, dict)]
    if not base:
        return []
    excluded = {p.strip() for p in exclude_injected_projects if p and p.strip()}
    by_id: dict[int, dict[str, Any]] = {}
    for src in (reference_pool or []):
        if isinstance(src, dict):
            if str(src.get("project") or "").strip() in excluded:
                continue
            sid = _fact_id(src)
            if sid > 0:
                by_id[sid] = dict(src)
    base_ids: set[int] = set()
    for f in base:
        fid = _fact_id(f)
        if fid > 0:
            base_ids.add(fid)
            prev = by_id.get(fid)
            if prev:
                merged = dict(prev)
                for k, v in f.items():
                    if v not in (None, ""):
                        merged[k] = v
                by_id[fid] = merged
            else:
                by_id[fid] = f

    overridden_by: dict[int, list[dict[str, Any]]] = {}
    overrides_of: dict[int, list[int]] = {}
    narrowed_ids: set[int] = set()

    for fid, cur in sorted(by_id.items(), key=lambda kv: _fact_order_key(kv[1]), reverse=True):
        txt = str(cur.get("text") or "")
        cur_key = _fact_order_key(cur)
        for m in FACT_REF_RE.finditer(txt):
            ref_id = int(m.group(1))
            if ref_id == fid or ref_id not in by_id:
                continue
            target = by_id[ref_id]
            # 只有较新（或同日更高编号）的事实才可视为对旧条的覆写/收窄
            if cur_key <= _fact_order_key(target):
                continue
            kind = _reference_override_kind(txt, m)
            if kind is None:
                continue
            is_narrow = kind == "收窄边界"
            entry = {
                "id": fid,
                "project": str(cur.get("project") or ""),
                "evidence_date": str(cur.get("evidence_date") or ""),
                "kind": kind,
                "snippet": _clip(txt, 140),
            }
            bucket = overridden_by.setdefault(ref_id, [])
            if not any(x["id"] == fid for x in bucket):
                bucket.append(entry)
            ov = overrides_of.setdefault(fid, [])
            if ref_id not in ov:
                ov.append(ref_id)
            if is_narrow:
                narrowed_ids.add(fid)

    injected: list[dict[str, Any]] = []
    injected_ids: set[int] = set()
    if inject_cross_project and max_injected > 0:
        cand_ids: list[int] = []
        for f in base:
            fid = _fact_id(f)
            for ov in overridden_by.get(fid, []):
                cid = ov["id"]
                if cid not in base_ids and cid not in injected_ids and cid in by_id:
                    if str(by_id[cid].get("project") or "").strip() in excluded:
                        continue
                    cand_ids.append(cid)
                    injected_ids.add(cid)
        cand_ids.sort(key=lambda cid: _fact_order_key(by_id[cid]), reverse=True)
        for cid in cand_ids[:max_injected]:
            item = dict(by_id[cid])
            item["crossref_injected"] = True
            item["overrides_ids"] = list(overrides_of.get(cid, []))
            if cid in narrowed_ids:
                item["scope_narrowed"] = True
            injected.append(item)

    prioritized: list[dict[str, Any]] = []
    normal: list[dict[str, Any]] = []
    demoted: list[dict[str, Any]] = []
    for f in base:
        fid = _fact_id(f)
        if fid in overrides_of:
            f["overrides_ids"] = list(overrides_of[fid])
            if fid in narrowed_ids:
                f["scope_narrowed"] = True
        ovs = overridden_by.get(fid)
        if ovs:
            f["overridden_by"] = ovs
            top = ovs[0]
            where = "·".join(x for x in (top["evidence_date"], top["project"]) if x)
            where_s = f"（{where}）" if where else ""
            f["crossref_note"] = (
                f"[注意：后写 #{top['id']}{where_s}已{top['kind']}本条：{top['snippet']}；请以较新/更窄边界为准]"
            )
            demoted.append(f)
        elif fid in overrides_of:
            prioritized.append(f)
        else:
            normal.append(f)
    return injected + prioritized + normal + demoted


def format_fact_with_crossref(f: dict[str, Any], *, clip: int = 280) -> str:
    """格式化单条年轮事实供模型实时阅读，优先保留跨项目覆写与更窄边界提示。"""
    proj = str(f.get("project") or "").strip()
    cat = str(f.get("category") or "").strip()
    head_bits = [x for x in (proj, cat) if x]
    tag = "·".join(head_bits)
    prefix = f"[{tag}] " if tag else ""
    if f.get("crossref_injected"):
        ov_ids = ",".join(f"#{i}" for i in (f.get("overrides_ids") or []))
        prefix = f"[跨项新边界{' 覆写' + ov_ids if ov_ids else ''}] " + prefix
    elif f.get("scope_narrowed"):
        prefix = "[更窄口径] " + prefix
    note = str(f.get("crossref_note") or "").strip()
    txt = str(f.get("text") or "").strip()
    if note:
        body_budget = max(80, clip - len(prefix) - len(note) - 1)
        return f"{prefix}{_clip(txt, body_budget)} {note}"
    return _clip(f"{prefix}{txt}", clip)


async def extract_capsule_lines(
    nenrin_cli: Any,
    payload: Any,
    *,
    limit: int = 4,
    timeout_seconds: float = 2.0,
) -> list[str]:
    """从 context_for_task 返回体提炼项目记忆胶囊要点，并跨项目注入显式覆写/收窄标注（排除个人画像）。"""
    if not isinstance(payload, dict):
        return []
    raw_facts: list[dict[str, Any]] = []
    seen_ids: set[int] = set()
    str_items: list[str] = []
    for key in ("state", "decisions", "facts", "items", "results"):
        val = payload.get(key)
        if not isinstance(val, list):
            continue
        for item in val:
            if isinstance(item, dict):
                txt = str(item.get("text") or item.get("summary") or item.get("title") or "").strip()
                if not txt:
                    continue
                fid = _fact_id(item)
                if fid > 0 and fid in seen_ids:
                    continue
                if fid > 0:
                    seen_ids.add(fid)
                raw_facts.append({**item, "text": txt})
            elif isinstance(item, str) and item.strip():
                str_items.append(_clip(item, 150))
    annotated = raw_facts
    if raw_facts and hasattr(nenrin_cli, "annotate_with_crossrefs"):
        try:
            annotated = await asyncio.wait_for(
                nenrin_cli.annotate_with_crossrefs(
                    raw_facts,
                    inject_cross_project=True,
                    max_injected=2,
                    exclude_injected_projects=DEFAULT_EXCLUDED_PROJECTS,
                ),
                timeout=timeout_seconds,
            )
        except Exception:  # noqa: BLE001
            annotated = raw_facts
    eff_limit = limit + 1 if any(x.get("crossref_injected") for x in annotated) else limit
    out: list[str] = []
    for item in annotated:
        fid = item.get("id")
        cat = str(item.get("category") or "").strip()
        prefix = f"[{cat}#{fid}] " if (cat and fid) else (f"[#{fid}] " if fid else "")
        line = format_fact_with_crossref(
            {**item, "project": item.get("project") if item.get("crossref_injected") else "", "category": ""},
            clip=180 if item.get("crossref_note") else 150,
        )
        out.append(_clip(prefix + line, 195 if item.get("crossref_note") else 155))
        if len(out) >= eff_limit:
            return out
    for s in str_items:
        out.append(s)
        if len(out) >= eff_limit:
            return out
    raw_txt = str(payload.get("text") or "").strip()
    if raw_txt and not out:
        for ln in raw_txt.splitlines():
            clean = _clip(ln.lstrip("-•* "), 150)
            if clean:
                out.append(clean)
            if len(out) >= eff_limit:
                break
    return out


class NenrinError(Exception):
    pass


class NenrinClient:
    def __init__(self, settings: Settings, transport: httpx.AsyncBaseTransport | None = None):
        self.http = httpx.AsyncClient(base_url=settings.nenrin_url.rstrip("/"), timeout=httpx.Timeout(20.0, connect=5.0), transport=transport,
                                      headers={"Authorization": f"Bearer {settings.nenrin_key.get_secret_value()}", "User-Agent": "alife"})
        self._identity_cache: tuple[float, list[dict[str, Any]]] | None = None
        self._decision_pool_cache: tuple[float, list[dict[str, Any]]] | None = None
        self._decision_pool_fail_until: float = 0.0
        self._decision_pool_inflight: asyncio.Task[list[dict[str, Any]]] | None = None

    async def aclose(self) -> None:
        await self.http.aclose()

    async def _get(self, path: str, **params: Any) -> dict[str, Any]:
        try:
            r = await self.http.get(path, params={k: v for k, v in params.items() if v is not None})
        except httpx.HTTPError as exc:
            raise NenrinError(f"年轮连不上：{type(exc).__name__}") from exc
        if r.status_code >= 400:
            raise NenrinError(f"年轮返回 {r.status_code}：{r.text[:200]}")
        return r.json()

    async def projects(self) -> list[dict[str, Any]]:
        return (await self._get("/v1/projects"))["projects"]

    async def facts(self, categories: list[str] | None = None, project: str | None = None, limit: int = 500) -> list[dict[str, Any]]:
        return (await self._get("/v1/facts", categories=",".join(categories) if categories else None, project=project, limit=limit))["facts"]

    async def graph(self, types: list[str] | None = None, slots: list[str] | None = None) -> list[dict[str, Any]]:
        return (await self._get("/v1/graph", types=",".join(types) if types else None, slots=",".join(slots) if slots else None))["entities"]

    async def changes(self, after: str | None = None, limit: int = 200) -> dict[str, Any]:
        return await self._get("/v1/changes", after=after, limit=limit)

    async def project_pulse(self, *, days: int = 14, limit: int = 30, include_pending: bool = True) -> dict[str, Any]:
        return await self._get(
            "/v1/project-pulse",
            days=int(days),
            limit=int(limit),
            include_pending="true" if include_pending else "false",
        )

    async def call_tool(self, tool: str, /, **arguments: Any) -> dict[str, Any]:
        """经 MCP 调年轮的一个工具（write_fact、search_facts、context_for_task、list_project、entity_view）。
        年轮拒绝时（查重、槽位冲突、格式、找不到项目）把它的原话抛出来，调用方决定怎么办。"""
        body = {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": tool, "arguments": {k: v for k, v in arguments.items() if v is not None}}}
        try:
            r = await self.http.post("/mcp", json=body, headers={"Accept": "application/json, text/event-stream"})
        except httpx.HTTPError as exc:
            raise NenrinError(f"年轮连不上：{type(exc).__name__}") from exc
        if r.status_code >= 400:
            raise NenrinError(f"年轮返回 {r.status_code}：{r.text[:200]}")
        data = r.json()
        res = data.get("result") or {}
        texts = [c.get("text", "") for c in res.get("content", []) if c.get("type") == "text"]
        if data.get("error") or res.get("isError"):
            raise NenrinError("\n".join(texts) or str(data.get("error")))
        if res.get("structuredContent") is not None:
            return res["structuredContent"]
        try:
            return json.loads(texts[0]) if texts else {}
        except ValueError:
            return {"text": "\n".join(texts)}

    async def write_fact(self, **arguments: Any) -> dict[str, Any]:
        return await self.call_tool("write_fact", **arguments)

    async def decision_reference_pool(
        self,
        *,
        ttl_seconds: float = 300.0,
        fail_cooldown_seconds: float = 30.0,
        timeout_seconds: float = 3.0,
    ) -> list[dict[str, Any]]:
        """进程内短缓存拉取非个人活跃决定与约束（并发合流 + 短超时 + 失败负缓存，绝不放大读路径延迟或泄露画像）。"""
        now = time.monotonic()
        cached = self._decision_pool_cache
        if cached is not None and (now - cached[0]) < ttl_seconds:
            return list(cached[1])
        if now < self._decision_pool_fail_until:
            return list(cached[1]) if cached is not None else []
        inflight = self._decision_pool_inflight
        if inflight is not None and not inflight.done():
            try:
                return list(await asyncio.shield(inflight))
            except Exception:  # noqa: BLE001
                return list(cached[1]) if cached is not None else []

        async def _fetch() -> list[dict[str, Any]]:
            t_start = time.monotonic()
            try:
                items = await asyncio.wait_for(
                    self.facts(categories=["decision", "constraint"], limit=400),
                    timeout=timeout_seconds,
                )
                clean = [
                    x for x in items
                    if isinstance(x, dict)
                    and _fact_id(x) > 0
                    and str(x.get("project") or "").strip() not in DEFAULT_EXCLUDED_PROJECTS
                ]
                self._decision_pool_cache = (time.monotonic(), clean)
                self._decision_pool_fail_until = 0.0
                return clean
            except Exception:  # noqa: BLE001
                self._decision_pool_fail_until = max(self._decision_pool_fail_until, t_start + fail_cooldown_seconds)
                return list(self._decision_pool_cache[1]) if self._decision_pool_cache is not None else []

        task = asyncio.create_task(_fetch())
        self._decision_pool_inflight = task
        try:
            return list(await asyncio.shield(task))
        finally:
            if self._decision_pool_inflight is task:
                self._decision_pool_inflight = None

    async def annotate_with_crossrefs(
        self,
        facts: list[dict[str, Any]],
        *,
        inject_cross_project: bool = True,
        max_injected: int = 4,
        exclude_injected_projects: tuple[str, ...] = DEFAULT_EXCLUDED_PROJECTS,
    ) -> list[dict[str, Any]]:
        """用活跃决定/约束参照池实时标注与重排事实列表，任何异常静默回退原列表。"""
        if not facts:
            return []
        try:
            pool = await self.decision_reference_pool()
            return resolve_fact_crossrefs(
                facts,
                reference_pool=pool,
                inject_cross_project=inject_cross_project,
                max_injected=max_injected,
                exclude_injected_projects=exclude_injected_projects,
            )
        except Exception:  # noqa: BLE001
            return list(facts)

    async def identity(self, *, ttl_seconds: float = 600.0) -> list[dict[str, Any]]:
        """读取年轮公共身份层（带进程内短缓存，零持久化副本，实时标注后写覆写/收窄）。"""
        now = time.monotonic()
        cached = self._identity_cache
        if cached is not None and (now - cached[0]) < ttl_seconds:
            return list(cached[1])
        try:
            pack = await self.call_tool("context_for_task", task="用户身份与通用偏好", budget_tokens=800)
            items = [
                {"id": x.get("id"), "version": x.get("version"), "text": x.get("text"), "evidence_date": x.get("evidence_date")}
                for x in (pack.get("identity") or [])
                if isinstance(x, dict) and x.get("text")
            ]
            items = resolve_fact_crossrefs(items, reference_pool=None, inject_cross_project=False, max_injected=0, exclude_injected_projects=())
            if self._identity_cache is None or self._identity_cache[0] <= now:
                self._identity_cache = (now, items)
            return list(self._identity_cache[1])
        except Exception:  # noqa: BLE001
            if self._identity_cache is cached:
                self._identity_cache = None
            return []
