"""个人统一资源目录（Single Source of Truth）。

职责：
1. 在箱庭 PostgreSQL 统一维护用户的机器/设备、云厂商、API 凭据位置、AI 网关与额度池、
   常驻服务与本机脚本，按「什么时候用（触发词）+ 怎么调 + 凭据位置 + 权限边界」组织；
2. 严守安全底线：所有写入入口强制拦截明文密钥/Token/私钥，只存路径、钥匙串条目名或环境变量名；
   无 sealed 权限的读取方自动脱敏隐藏 credential_ref（沿用 auth.py 的 secrets 闸门）；
3. 两级渐进披露与全端投喂：
   - L0 超薄地图（render_l0_standing_map）：常驻注入小夏首包 standing_notes，几乎零额外 Token；
   - L1 完整卡片（get_resource / search_resources）：按需拿可执行命令、端点、实时在线/额度态；
   - 本机自动镜像（~/.config/hakoniwa/resources-index.md，0600 原子写入）：供 Kettu 全部 Agent 与 CLI 秒读；
   - 自动发现（discover_from_inventory）：对照 inventory 与 devices 找出未登记的新配置/新路由/新机器。
"""

from __future__ import annotations

import json
import logging
import os
import re
import tempfile
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import asyncpg
from starlette.responses import PlainTextResponse
from starlette.routing import Route

from . import auth, clock, http_core, inventory, status

log = logging.getLogger("hakoniwa.resources")

CATEGORIES: tuple[str, ...] = ("cloud", "compute", "ai", "service", "tool", "credential")
CATEGORY_LABELS: dict[str, str] = {
    "cloud": "云与网络",
    "compute": "机器与设备",
    "ai": "AI 网关、模型与额度",
    "service": "个人服务与常驻登录",
    "tool": "本机脚本与工具",
    "credential": "凭据与配置位置",
}
PERMISSIONS: tuple[str, ...] = ("read_auto", "write_confirm", "confirm_always", "owner_only")
PERMISSION_LABELS: dict[str, str] = {
    "read_auto": "只读/常规直接用",
    "write_confirm": "变更前先确认",
    "confirm_always": "花钱/高危必先确认",
    "owner_only": "仅本人操作",
}
STATUSES: tuple[str, ...] = ("active", "pending_claim", "degraded", "retired")
SOURCES: tuple[str, ...] = ("manual", "seed", "auto_discover")

SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{0,79}$")
SECRET_WITHHELD_TEXT = "[需要 sealed 权限查看凭据位置]"
DEFAULT_INDEX_PATH = Path.home() / ".config" / "hakoniwa" / "resources-index.md"

_PLAINTEXT_SECRET_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("私钥块", re.compile(r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----")),
    ("API Key", re.compile(r"\b(?:sk-(?:proj-|ant-|live-|test-)?[A-Za-z0-9_-]{20,}|AIza[0-9A-Za-z_-]{30,}|AKIA[0-9A-Z]{16})\b")),
    ("GitHub Token", re.compile(r"\b(?:ghp_[A-Za-z0-9]{20,}|gho_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,})\b")),
    ("Hakoniwa Key", re.compile(r"\b(?:hk_[A-Za-z0-9_-]+_[A-Za-z0-9_-]{20,}|hka_[A-Za-z0-9_-]{24,}|hkr_[A-Za-z0-9_-]{24,})\b")),
    ("Slack Token", re.compile(r"\bxox[baprs]-[0-9A-Za-z-]{20,}\b")),
    ("原始 JWT", re.compile(r"\beyJ[A-Za-z0-9_-]{20,}\.[A-Za-z0-9_-]{20,}\.[A-Za-z0-9_-]{20,}\b")),
    ("明文 Bearer Token", re.compile(r"Bearer\s+(?!\$\{|<)[A-Za-z0-9._-]{32,}")),
)

_TOKEN_RE = re.compile(r"[a-z0-9][a-z0-9._-]*|[\u4e00-\u9fff]+", re.IGNORECASE)
_TEXT_FIELDS = ("slug", "name", "summary", "when_to_use", "how_to_use", "endpoint", "machine", "credential_ref", "live_ref", "notes")


def assert_no_plaintext_secret(fields: dict[str, Any]) -> None:
    """拦截任何明文密钥/Token/私钥写入资源目录。"""
    for key in _TEXT_FIELDS:
        val = str(fields.get(key) or "")
        if not val:
            continue
        for label, pat in _PLAINTEXT_SECRET_PATTERNS:
            if pat.search(val):
                raise ValueError(f"字段 {key} 疑似包含明文{label}：资源目录严禁保存密钥明文，请只填写文件路径、环境变量名或钥匙串条目名")
    for tag in fields.get("tags") or ():
        s = str(tag or "")
        for label, pat in _PLAINTEXT_SECRET_PATTERNS:
            if pat.search(s):
                raise ValueError(f"tags 疑似包含明文{label}：资源目录严禁保存密钥明文")


def normalize_slug(raw: str) -> str:
    slug = re.sub(r"[^a-z0-9._-]+", "-", (raw or "").strip().lower()).strip("-._")
    if not slug or not SLUG_RE.fullmatch(slug):
        raise ValueError("slug 需为 1–80 位小写字母/数字/点/短横线/下划线，且以字母或数字开头")
    return slug


def _normalize_tags(raw: Any) -> list[str]:
    if raw is None:
        return []
    if isinstance(raw, str):
        parts = re.split(r"[,，\s]+", raw.strip())
    elif isinstance(raw, (list, tuple, set)):
        parts = [str(x).strip() for x in raw]
    else:
        raise ValueError("tags 需为字符串列表或逗号分隔字符串")
    out: list[str] = []
    for p in parts:
        clean = p.strip()[:48]
        if clean and clean not in out:
            out.append(clean)
    return out[:20]


def _row_to_dict(row: Any, *, allow_secrets: bool = True) -> dict[str, Any]:
    cred = str(row["credential_ref"] or "")
    out: dict[str, Any] = {
        "id": int(row["id"]),
        "slug": str(row["slug"]),
        "name": str(row["name"]),
        "category": str(row["category"]),
        "category_label": CATEGORY_LABELS.get(str(row["category"]), str(row["category"])),
        "summary": str(row["summary"] or ""),
        "when_to_use": str(row["when_to_use"] or ""),
        "how_to_use": str(row["how_to_use"] or ""),
        "endpoint": str(row["endpoint"] or ""),
        "machine": str(row["machine"] or ""),
        "credential_ref": cred if (allow_secrets or not cred) else SECRET_WITHHELD_TEXT,
        "permission": str(row["permission"] or "read_auto"),
        "permission_label": PERMISSION_LABELS.get(str(row["permission"] or "read_auto"), str(row["permission"] or "read_auto")),
        "tags": list(row["tags"] or []),
        "live_ref": str(row["live_ref"] or ""),
        "status": str(row["status"] or "active"),
        "source": str(row["source"] or "manual"),
        "notes": str(row["notes"] or ""),
        "priority": int(row["priority"] if row["priority"] is not None else 50),
        "last_verified_at": row["last_verified_at"].isoformat() if row["last_verified_at"] else None,
        "created_by": str(row["created_by"] or ""),
        "updated_by": str(row["updated_by"] or ""),
        "created_at": row["created_at"].isoformat() if row["created_at"] else None,
        "updated_at": row["updated_at"].isoformat() if row["updated_at"] else None,
    }
    if not allow_secrets and cred:
        out["credential_ref_withheld"] = True
    return out


def _compact_card(item: dict[str, Any]) -> dict[str, Any]:
    out = {
        "slug": item["slug"],
        "name": item["name"],
        "category": item["category"],
        "category_label": item["category_label"],
        "when_to_use": item["when_to_use"],
        "summary": item["summary"],
        "endpoint": item["endpoint"],
        "machine": item["machine"],
        "credential_ref": item["credential_ref"],
        "permission": item["permission"],
        "status": item["status"],
        "tags": item["tags"],
        "live_ref": item["live_ref"],
        "priority": item["priority"],
    }
    if item.get("credential_ref_withheld"):
        out["credential_ref_withheld"] = True
    return out


def _query_tokens(query: str) -> list[str]:
    q = (query or "").strip().lower()
    if not q:
        return []
    tokens: list[str] = []
    for m in _TOKEN_RE.findall(q):
        if m not in tokens:
            tokens.append(m)
        if re.fullmatch(r"[\u4e00-\u9fff]{3,}", m):
            for i in range(len(m) - 1):
                bi = m[i : i + 2]
                if bi not in tokens:
                    tokens.append(bi)
    return tokens[:24]


def _score_item(item: dict[str, Any], raw_query: str, tokens: list[str]) -> int:
    q = raw_query.strip().lower()
    slug = item["slug"].lower()
    name = item["name"].lower()
    when = item["when_to_use"].lower()
    tags_s = " ".join(t.lower() for t in item["tags"])
    endpoint = item["endpoint"].lower()
    machine = item["machine"].lower()
    summary = item["summary"].lower()
    how = item["how_to_use"].lower()
    cred = "" if item.get("credential_ref_withheld") else item["credential_ref"].lower()
    notes = item["notes"].lower()

    score = 0
    if q == slug:
        score += 120
    elif q and slug.startswith(q):
        score += 70
    elif q and q in slug:
        score += 55
    if q and q in name:
        score += 55
    if q and q in when:
        score += 45

    for tok in tokens:
        if tok in slug:
            score += 32
        if tok in name:
            score += 30
        if tok in when:
            score += 28
        if tok in tags_s:
            score += 26
        if tok in endpoint or tok in machine:
            score += 18
        if tok in summary:
            score += 14
        if tok in how or tok in cred or tok in notes:
            score += 10
    return score


async def _live_status_for_ref(conn: asyncpg.Connection, live_ref: str) -> dict[str, Any] | None:
    ref = (live_ref or "").strip()
    if not ref or ":" not in ref:
        return None
    kind, _, ident = ref.partition(":")
    kind = kind.strip().lower()
    ident = ident.strip()
    if not ident:
        return None
    now = clock.now()
    if kind == "device":
        row = await conn.fetchrow(
            "SELECT sampled_at, cpu_pct, mem_pct, disk_pct, gpu_pct, vram_pct FROM machine_samples "
            "WHERE node_id=$1 ORDER BY sampled_at DESC LIMIT 1",
            ident,
        )
        if row is None:
            return {"kind": "device", "target": ident, "state": "unknown", "reason": "暂无负载采样"}
        st = status.machine_state(row["sampled_at"], now, stale_after=timedelta(minutes=15))
        return {
            "kind": "device",
            "target": ident,
            "online": st["online"],
            "stale": st["stale"],
            "sampled_at": row["sampled_at"].isoformat(),
            "age_label": st.get("age_label") or "",
            "cpu_pct": float(row["cpu_pct"]) if row["cpu_pct"] is not None else None,
            "mem_pct": float(row["mem_pct"]) if row["mem_pct"] is not None else None,
            "disk_pct": float(row["disk_pct"]) if row["disk_pct"] is not None else None,
            **(
                {
                    "gpu_pct": float(row["gpu_pct"]),
                    "vram_pct": float(row["vram_pct"]) if row["vram_pct"] is not None else None,
                }
                if row["gpu_pct"] is not None
                else {}
            ),
        }
    if kind == "quota":
        row = await conn.fetchrow(
            "SELECT collected_at, ok, error FROM quota_runs WHERE source=$1 ORDER BY collected_at DESC LIMIT 1",
            ident,
        )
        if row is None:
            return {"kind": "quota", "target": ident, "state": "unknown", "reason": "暂无额度同步记录"}
        age_sec = max(0.0, (now - row["collected_at"]).total_seconds())
        stale = age_sec > 7200
        return {
            "kind": "quota",
            "target": ident,
            "ok": bool(row["ok"]) and not stale,
            "stale": stale,
            "sampled_at": row["collected_at"].isoformat(),
            "error": str(row["error"] or "")[:120],
        }
    if kind == "inventory":
        row = await conn.fetchrow(
            "SELECT collected_at, ok, error FROM inventory_runs WHERE source=$1 ORDER BY collected_at DESC LIMIT 1",
            ident,
        )
        if row is None:
            return {"kind": "inventory", "target": ident, "state": "unknown", "reason": "暂无清单采集记录"}
        return {
            "kind": "inventory",
            "target": ident,
            "ok": bool(row["ok"]),
            "sampled_at": row["collected_at"].isoformat(),
            "error": str(row["error"] or "")[:120],
        }
    return None


async def list_resources(
    conn: asyncpg.Connection,
    *,
    category: str = "",
    status_filter: str = "active",
    machine: str = "",
    query: str = "",
    include_retired: bool = False,
    allow_secrets: bool = True,
    compact: bool = False,
) -> dict[str, Any]:
    clauses: list[str] = []
    args: list[Any] = []
    if category:
        cat = category.strip().lower()
        if cat not in CATEGORIES:
            raise ValueError(f"category 只能是 {', '.join(CATEGORIES)}")
        args.append(cat)
        clauses.append(f"category = ${len(args)}")
    if machine:
        args.append(machine.strip().lower())
        clauses.append(f"lower(machine) = ${len(args)}")
    st_f = (status_filter or "").strip().lower()
    if st_f and st_f != "all":
        if st_f not in STATUSES:
            raise ValueError(f"status 只能是 all 或 {', '.join(STATUSES)}")
        args.append(st_f)
        clauses.append(f"status = ${len(args)}")
    elif not include_retired:
        clauses.append("status <> 'retired'")

    where = ("WHERE " + " AND ".join(clauses)) if clauses else ""
    rows = await conn.fetch(
        f"SELECT * FROM personal_resources {where} ORDER BY priority ASC, category ASC, slug ASC",
        *args,
    )
    items = [_row_to_dict(r, allow_secrets=allow_secrets) for r in rows]
    if query and query.strip():
        toks = _query_tokens(query)
        scored = [(s, it) for it in items if (s := _score_item(it, query, toks)) > 0]
        scored.sort(key=lambda pair: (-pair[0], pair[1]["priority"], pair[1]["slug"]))
        items = [it for _, it in scored]

    pending_count = int(await conn.fetchval("SELECT count(*) FROM personal_resources WHERE status = 'pending_claim'") or 0)
    by_category: dict[str, int] = {}
    for it in items:
        by_category[it["category"]] = by_category.get(it["category"], 0) + 1
    out_items = [_compact_card(it) for it in items] if compact else items
    out: dict[str, Any] = {
        "total": len(out_items),
        "pending_claim_count": pending_count,
        "by_category": by_category,
        "items": out_items,
    }
    if not allow_secrets:
        out["withheld"] = {"credential_ref": auth.RESOURCE_HINTS["secrets"]}
    return out


async def search_resources(
    conn: asyncpg.Connection,
    query: str,
    *,
    category: str = "",
    machine: str = "",
    limit: int = 12,
    allow_secrets: bool = True,
) -> dict[str, Any]:
    q = (query or "").strip()
    if not q:
        return await list_resources(conn, category=category, machine=machine, status_filter="all", include_retired=False, allow_secrets=allow_secrets, compact=True)
    res = await list_resources(conn, category=category, machine=machine, status_filter="all", include_retired=False, allow_secrets=allow_secrets, compact=False)
    toks = _query_tokens(q)
    scored = [(s, it) for it in res["items"] if (s := _score_item(it, q, toks)) > 0]
    scored.sort(key=lambda pair: (-pair[0], pair[1]["priority"], pair[1]["slug"]))
    top = [it for _, it in scored[: max(1, min(limit, 50))]]
    out: dict[str, Any] = {
        "query": q,
        "total": len(top),
        "pending_claim_count": res["pending_claim_count"],
        "items": top,
    }
    if not allow_secrets:
        out["withheld"] = {"credential_ref": auth.RESOURCE_HINTS["secrets"]}
    return out


async def get_resource(
    conn: asyncpg.Connection,
    slug: str,
    *,
    allow_secrets: bool = True,
    include_live: bool = True,
) -> dict[str, Any] | None:
    norm = normalize_slug(slug)
    row = await conn.fetchrow("SELECT * FROM personal_resources WHERE slug = $1", norm)
    if row is None:
        return None
    item = _row_to_dict(row, allow_secrets=allow_secrets)
    if include_live and item["live_ref"]:
        item["live"] = await _live_status_for_ref(conn, item["live_ref"])
    return item


def resolve_index_path(explicit: Path | str | None = None, *, force: bool = False) -> Path | None:
    if explicit is not None and str(explicit).strip():
        return Path(explicit).expanduser()
    env_p = (os.environ.get("HAKONIWA_RESOURCES_INDEX_PATH") or "").strip()
    if env_p:
        if env_p.lower() in ("off", "none", "disabled"):
            return None
        return Path(env_p).expanduser()
    if os.environ.get("PYTEST_CURRENT_TEST") and not force:
        return None
    if force or DEFAULT_INDEX_PATH.parent.exists():
        return DEFAULT_INDEX_PATH
    return None


def _short_l0_hint(item: dict[str, Any]) -> str:
    parts: list[str] = []
    if item["endpoint"]:
        parts.append(item["endpoint"][:48])
    if item["credential_ref"] and not item.get("credential_ref_withheld"):
        parts.append(f"凭据:{item['credential_ref'][:52]}")
    elif not parts and item["how_to_use"]:
        parts.append(item["how_to_use"].splitlines()[0][:54])
    return " · ".join(parts)


def render_l0_standing_map(
    rows: list[dict[str, Any]],
    *,
    pending_count: int = 0,
    max_chars: int = 2800,
) -> str:
    """渲染给小夏首包 standing_notes 用的超薄 L0 资源地图（常驻脑门，零明文密钥）。"""
    active = [r for r in rows if r.get("status") in ("active", "degraded")]
    if not active and pending_count == 0:
        return ""
    footer = (
        '（以上为常用资源速查；详细调法/凭据路径/实时状态调 hakoniwa_resources(op="get", slug=...)，'
        '按意图搜调 op="search"；新配资源顺手 op="upsert"，严禁存明文密钥'
        + (f"；另有 {pending_count} 项自动发现待认领，调 op=\"list\", status=\"pending_claim\"" if pending_count else "")
        + "）"
    )
    budget = max(400, max_chars - len(footer) - 24)
    by_cat: dict[str, list[dict[str, Any]]] = {}
    for r in active:
        by_cat.setdefault(r["category"], []).append(r)

    lines: list[str] = []
    used = 0
    omitted = 0
    for cat in CATEGORIES:
        bucket = by_cat.get(cat) or []
        if not bucket:
            continue
        header = f"[{CATEGORY_LABELS.get(cat, cat)}]"
        if used + len(header) + 1 > budget:
            omitted += len(bucket)
            continue
        lines.append(header)
        used += len(header) + 1
        for it in bucket:
            trigger = (it["when_to_use"] or it["summary"] or it["name"]).strip().replace("\n", " ")[:60]
            hint = _short_l0_hint(it)
            status_tag = " [异常]" if it["status"] == "degraded" else ""
            line = f"- {it['name']} (`{it['slug']}`){status_tag}：{trigger}" + (f" → {hint}" if hint else "")
            if used + len(line) + 1 > budget:
                omitted += 1
                continue
            lines.append(line)
            used += len(line) + 1
    if omitted:
        lines.append(f"…另有 {omitted} 项资源未展开，调 hakoniwa_resources(op=\"list\") 或 op=\"search\" 查阅。")
    lines.append(footer)
    return "\n".join(lines)


def render_markdown_index(
    rows: list[dict[str, Any]],
    *,
    pending_rows: list[dict[str, Any]] = (),
    generated_at: str = "",
    allow_secrets: bool = True,
) -> str:
    """渲染本机只读镜像 ~/.config/hakoniwa/resources-index.md（L0 速查 + L1 详卡，零明文密钥）。"""
    stamp = generated_at or clock.now().isoformat(timespec="seconds")
    active = [r for r in rows if r.get("status") in ("active", "degraded")]
    lines = [
        "# 个人资源总目录（箱庭自动生成镜像）",
        "",
        f"> 生成时间：{stamp} ｜ 唯一真源：箱庭 `personal_resources`（MCP 工具 `hakoniwa_resources`）",
        "> 安全红线：本目录只记录凭据文件路径 / 环境变量名 / 钥匙串条目名，**绝不含任何明文密钥**。",
        "> 维护方式：新增或修改资源请调 `hakoniwa_resources(op=\"upsert\", data={...})`，本文件会自动刷新，勿手改。",
        "",
        "## L0 快速索引（按意图速查）",
        "",
    ]
    by_cat: dict[str, list[dict[str, Any]]] = {}
    for it in active:
        by_cat.setdefault(it["category"], []).append(it)
    for cat in CATEGORIES:
        bucket = by_cat.get(cat) or []
        if not bucket:
            continue
        lines.append(f"### {CATEGORY_LABELS.get(cat, cat)}")
        for it in bucket:
            trigger = (it["when_to_use"] or it["summary"]).replace("\n", " ")
            hint = _short_l0_hint(it)
            badge = " `[降级]`" if it["status"] == "degraded" else ""
            lines.append(f"- **{it['name']}** (`{it['slug']}`){badge}：{trigger}" + (f" ｜ `{hint}`" if hint else ""))
        lines.append("")

    lines.extend(["## L1 详细调用卡片", ""])
    for cat in CATEGORIES:
        bucket = by_cat.get(cat) or []
        if not bucket:
            continue
        lines.append(f"### {CATEGORY_LABELS.get(cat, cat)}")
        lines.append("")
        for it in bucket:
            lines.append(f"#### {it['name']} (`{it['slug']}`)")
            if it["summary"]:
                lines.append(f"- **概要**：{it['summary']}")
            if it["when_to_use"]:
                lines.append(f"- **何时使用**：{it['when_to_use']}")
            if it["endpoint"]:
                lines.append(f"- **入口/地址**：`{it['endpoint']}`")
            if it["machine"]:
                lines.append(f"- **所在机器**：`{it['machine']}`")
            if it["how_to_use"]:
                lines.append(f"- **调用方式**：{it['how_to_use']}")
            if it["credential_ref"]:
                cred_val = it["credential_ref"] if allow_secrets else SECRET_WITHHELD_TEXT
                lines.append(f"- **凭据位置**：`{cred_val}`")
            lines.append(f"- **权限边界**：{it['permission_label']} (`{it['permission']}`)")
            if it["live_ref"]:
                lines.append(f"- **状态探针**：`{it['live_ref']}`")
            if it["notes"]:
                lines.append(f"- **备注**：{it['notes']}")
            lines.append("")

    if pending_rows:
        lines.extend([
            f"## 待认领的新发现（{len(pending_rows)} 项）",
            "",
            "以下条目由 `hakoniwa_resources(op=\"discover\")` 自动扫出，尚未填写用途与调法；认领请调用 `upsert` 并设 `status=\"active\"`：",
            "",
        ])
        for it in pending_rows:
            cred = it["credential_ref"] if allow_secrets else SECRET_WITHHELD_TEXT
            lines.append(f"- `{it['slug']}` | {it['name']} | 机器:`{it['machine'] or '-'}` | 凭据/入口:`{cred or it['endpoint'] or '-'}`")
        lines.append("")

    return "\n".join(lines).rstrip() + "\n"


async def sync_local_index_file(
    conn: asyncpg.Connection,
    *,
    path: Path | str | None = None,
    force: bool = False,
) -> dict[str, Any]:
    target = resolve_index_path(path, force=force)
    if target is None:
        return {"synced": False, "reason": "index_path_disabled"}
    try:
        rows = await conn.fetch("SELECT * FROM personal_resources WHERE status <> 'retired' ORDER BY priority ASC, category ASC, slug ASC")
    except asyncpg.UndefinedTableError:
        return {"synced": False, "reason": "table_not_migrated"}
    all_items = [_row_to_dict(r, allow_secrets=True) for r in rows]
    active = [it for it in all_items if it["status"] in ("active", "degraded")]
    pending = [it for it in all_items if it["status"] == "pending_claim"]
    content = render_markdown_index(active, pending_rows=pending, allow_secrets=True)
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=".resources-index.", suffix=".tmp", dir=str(target.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(content)
        os.chmod(tmp_name, 0o600)
        os.replace(tmp_name, target)
    except Exception:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise
    return {"synced": True, "path": str(target), "active": len(active), "pending_claim": len(pending), "bytes": len(content.encode("utf-8"))}


async def standing_map_note(conn: asyncpg.Connection) -> dict[str, Any] | None:
    """供 nijika_mcp.standing_notes 挂载到小夏首包冻结前缀的 L0 资源目录条目。"""
    try:
        rows = await conn.fetch(
            "SELECT * FROM personal_resources WHERE status IN ('active', 'degraded') "
            "ORDER BY priority ASC, category ASC, slug ASC"
        )
        pending_count = int(await conn.fetchval("SELECT count(*) FROM personal_resources WHERE status = 'pending_claim'") or 0)
    except asyncpg.UndefinedTableError:
        return None
    items = [_row_to_dict(r, allow_secrets=True) for r in rows]
    body = render_l0_standing_map(items, pending_count=pending_count)
    if not body:
        return None
    return {"key": "resources:catalog", "body": body, "by_user": False, "must_keep": True}


async def upsert_resource(
    conn: asyncpg.Connection,
    data: dict[str, Any],
    *,
    actor: str,
    sync_index: bool = True,
    index_path: Path | str | None = None,
) -> dict[str, Any]:
    if not isinstance(data, dict):
        raise ValueError("data 必须是对象")
    slug = normalize_slug(str(data.get("slug") or ""))
    existing = await conn.fetchrow("SELECT * FROM personal_resources WHERE slug = $1", slug)

    def _pick(key: str, default: Any = "") -> Any:
        if key in data and data[key] is not None:
            return data[key]
        if existing is not None:
            return existing[key]
        return default

    name = str(_pick("name", "")).strip()
    if not name:
        raise ValueError("name 不能为空")
    category = str(_pick("category", "")).strip().lower()
    if category not in CATEGORIES:
        raise ValueError(f"category 只能是 {', '.join(CATEGORIES)}")
    permission = str(_pick("permission", "read_auto")).strip().lower()
    if permission not in PERMISSIONS:
        raise ValueError(f"permission 只能是 {', '.join(PERMISSIONS)}")
    st = str(_pick("status", "active")).strip().lower()
    if st not in STATUSES:
        raise ValueError(f"status 只能是 {', '.join(STATUSES)}")
    src = str(_pick("source", "manual")).strip().lower()
    if src not in SOURCES:
        src = "manual"
    try:
        priority = int(_pick("priority", 50))
    except (TypeError, ValueError) as exc:
        raise ValueError("priority 需为整数") from exc
    priority = max(1, min(999, priority))

    payload = {
        "slug": slug,
        "name": name[:120],
        "category": category,
        "summary": str(_pick("summary", "")).strip()[:400],
        "when_to_use": str(_pick("when_to_use", "")).strip()[:500],
        "how_to_use": str(_pick("how_to_use", "")).strip()[:1200],
        "endpoint": str(_pick("endpoint", "")).strip()[:300],
        "machine": str(_pick("machine", "")).strip()[:80],
        "credential_ref": str(_pick("credential_ref", "")).strip()[:400],
        "permission": permission,
        "tags": _normalize_tags(_pick("tags", [])),
        "live_ref": str(_pick("live_ref", "")).strip()[:120],
        "status": st,
        "source": src,
        "notes": str(_pick("notes", "")).strip()[:2000],
        "priority": priority,
    }
    assert_no_plaintext_secret(payload)

    verified_at: datetime | None = existing["last_verified_at"] if existing is not None else None
    if data.get("verified") is True:
        verified_at = clock.now()

    row = await conn.fetchrow(
        """INSERT INTO personal_resources (
               slug, name, category, summary, when_to_use, how_to_use,
               endpoint, machine, credential_ref, permission, tags,
               live_ref, status, source, notes, priority,
               last_verified_at, created_by, updated_by, created_at, updated_at
           ) VALUES (
               $1, $2, $3, $4, $5, $6,
               $7, $8, $9, $10, $11,
               $12, $13, $14, $15, $16,
               $17, $18, $18, now(), now()
           )
           ON CONFLICT (slug) DO UPDATE SET
               name = excluded.name,
               category = excluded.category,
               summary = excluded.summary,
               when_to_use = excluded.when_to_use,
               how_to_use = excluded.how_to_use,
               endpoint = excluded.endpoint,
               machine = excluded.machine,
               credential_ref = excluded.credential_ref,
               permission = excluded.permission,
               tags = excluded.tags,
               live_ref = excluded.live_ref,
               status = excluded.status,
               source = excluded.source,
               notes = excluded.notes,
               priority = excluded.priority,
               last_verified_at = excluded.last_verified_at,
               updated_by = excluded.updated_by,
               updated_at = now()
           RETURNING *""",
        payload["slug"], payload["name"], payload["category"], payload["summary"],
        payload["when_to_use"], payload["how_to_use"], payload["endpoint"],
        payload["machine"], payload["credential_ref"], payload["permission"],
        payload["tags"], payload["live_ref"], payload["status"], payload["source"],
        payload["notes"], payload["priority"], verified_at, actor,
    )
    out = _row_to_dict(row, allow_secrets=True)
    if sync_index:
        try:
            out["index_sync"] = await sync_local_index_file(conn, path=index_path)
        except OSError as exc:
            log.warning("同步本机资源镜像失败：%s", exc)
            out["index_sync"] = {"synced": False, "error": str(exc)[:160]}
    return out


async def retire_resource(
    conn: asyncpg.Connection,
    slug: str,
    *,
    actor: str,
    reason: str = "",
    sync_index: bool = True,
    index_path: Path | str | None = None,
) -> dict[str, Any]:
    norm = normalize_slug(slug)
    row = await conn.fetchrow("SELECT * FROM personal_resources WHERE slug = $1", norm)
    if row is None:
        raise LookupError(f"资源不存在：{norm}")
    notes = str(row["notes"] or "")
    clean_reason = (reason or "").strip()[:300]
    if clean_reason:
        assert_no_plaintext_secret({"notes": clean_reason})
        notes = f"{notes}\n[停用原因] {clean_reason}".strip()
    updated = await conn.fetchrow(
        "UPDATE personal_resources SET status='retired', notes=$2, updated_by=$3, updated_at=now() WHERE slug=$1 RETURNING *",
        norm, notes[:2000], actor,
    )
    out = _row_to_dict(updated, allow_secrets=True)
    if sync_index:
        try:
            out["index_sync"] = await sync_local_index_file(conn, path=index_path)
        except OSError as exc:
            log.warning("同步本机资源镜像失败：%s", exc)
            out["index_sync"] = {"synced": False, "error": str(exc)[:160]}
    return out


def _matches_existing_blob(existing_blob: str, *needles: str) -> bool:
    for n in needles:
        clean = (n or "").strip().lower()
        if len(clean) >= 4 and clean in existing_blob:
            return True
    return False


def _as_dict(raw: Any) -> dict[str, Any]:
    if isinstance(raw, dict):
        return raw
    if isinstance(raw, str) and raw.strip():
        try:
            parsed = json.loads(raw)
            return parsed if isinstance(parsed, dict) else {}
        except ValueError:
            return {}
    return {}


async def discover_from_inventory(
    conn: asyncpg.Connection,
    *,
    actor: str = "auto_discover",
    save_pending: bool = False,
    allow_secrets: bool = True,
    index_path: Path | str | None = None,
) -> dict[str, Any]:
    """对照 inventory（~/.config 密钥路径、对外路由）与 devices，找出尚未纳入个人资源目录的新配置。"""
    existing_rows = await conn.fetch("SELECT slug, name, endpoint, credential_ref, live_ref, notes FROM personal_resources")
    existing_slugs = {str(r["slug"]) for r in existing_rows}
    existing_blob = "\n".join(
        f"{r['slug']} {r['name']} {r['endpoint']} {r['credential_ref']} {r['live_ref']} {r['notes']}".lower()
        for r in existing_rows
    )
    snap = await inventory.snapshot(conn)
    candidates: list[dict[str, Any]] = []
    seen_slugs: set[str] = set()

    # 1) ~/.config/* 与独立凭据文件（跳过备份与通用 ssh/keychain 噪音）
    for src, kinds in snap.get("items", {}).items():
        for sec in kinds.get("secret", []):
            d = _as_dict(sec.get("detail"))
            path = str(d.get("path") or "")
            if not path or d.get("backup") or d.get("where") != "file":
                continue
            if not (path.startswith("~/.config/") or path.startswith("~/.hakoniwa/") or path.startswith("~/.aws/")):
                continue
            owner = str(d.get("owner") or "").strip().lower()
            base = path.rsplit("/", 1)[-1]
            slug = re.sub(r"[^a-z0-9._-]+", "-", f"cred-{owner or src}-{base.split('.')[0]}".lower()).strip("-._")[:75]
            if not slug or slug in existing_slugs or slug in seen_slugs:
                continue
            if _matches_existing_blob(existing_blob, path, f"~/.config/{owner}/" if owner else "", f"{src}:{path}"):
                continue
            seen_slugs.add(slug)
            candidates.append({
                "slug": slug,
                "name": f"{owner or base} 凭据配置",
                "category": "credential",
                "summary": f"自动发现于 {src} 的凭据/配置文件（待补充用途与调用方式）",
                "when_to_use": f"使用 {owner or base} 相关 API 或服务时",
                "how_to_use": "",
                "endpoint": "",
                "machine": src,
                "credential_ref": f"{src}:{path}" if allow_secrets else SECRET_WITHHELD_TEXT,
                "permission": "write_confirm",
                "tags": [t for t in (owner, src, "auto_discover") if t],
                "live_ref": f"inventory:{src}",
                "status": "pending_claim",
                "source": "auto_discover",
                "priority": 90,
            })

    # 2) 对外路由（Cloudflare Tunnel 等域名）
    for src, kinds in snap.get("items", {}).items():
        for rt in kinds.get("route", []):
            host = str(rt.get("name") or "").strip().lower()
            if not host or _matches_existing_blob(existing_blob, host):
                continue
            slug = re.sub(r"[^a-z0-9._-]+", "-", f"route-{host.split('.')[0]}").strip("-._")[:75]
            if not slug or slug in existing_slugs or slug in seen_slugs:
                continue
            seen_slugs.add(slug)
            svc = str(_as_dict(rt.get("detail")).get("service") or "")
            candidates.append({
                "slug": slug,
                "name": f"域名服务 {host}",
                "category": "service",
                "summary": f"经 {src} 隧道暴露的对外服务（上游 {svc or '未知'}）",
                "when_to_use": f"访问或排查 {host} 服务时",
                "how_to_use": f"https://{host}",
                "endpoint": f"https://{host}",
                "machine": src,
                "credential_ref": "",
                "permission": "read_auto",
                "tags": [host, src, "route", "auto_discover"],
                "live_ref": f"inventory:{src}",
                "status": "pending_claim",
                "source": "auto_discover",
                "priority": 88,
            })

    saved: list[str] = []
    if save_pending and candidates:
        for cand in candidates:
            if not allow_secrets and cand["credential_ref"] == SECRET_WITHHELD_TEXT:
                continue
            await upsert_resource(conn, cand, actor=actor, sync_index=False)
            saved.append(cand["slug"])
        if saved:
            await sync_local_index_file(conn, path=index_path)

    return {
        "discovered": len(candidates),
        "saved_pending": len(saved),
        "saved_slugs": saved,
        "candidates": candidates,
    }


async def mcp_resources_op(
    st: Any,
    who: auth.Principal,
    *,
    op: str = "list",
    slug: str = "",
    query: str = "",
    category: str = "",
    machine: str = "",
    status_filter: str = "active",
    data: dict[str, Any] | None = None,
    include_retired: bool = False,
    save_pending: bool = False,
) -> dict[str, Any]:
    act = (op or "list").strip().lower()
    if act in ("add", "set", "save", "update", "claim"):
        act = "upsert"
    allow_secrets = auth.allows(who, "secrets")

    if act in ("list", "search", "get", "index"):
        auth.require(who, "resources_read")
        async with st.pool.acquire() as conn:
            if act == "list":
                return await list_resources(
                    conn,
                    category=category,
                    status_filter=status_filter,
                    machine=machine,
                    query=query,
                    include_retired=include_retired,
                    allow_secrets=allow_secrets,
                    compact=True,
                )
            if act == "search":
                return await search_resources(conn, query, category=category, machine=machine, allow_secrets=allow_secrets)
            if act == "get":
                if not slug.strip():
                    raise ValueError("op='get' 需要传 slug")
                item = await get_resource(conn, slug, allow_secrets=allow_secrets, include_live=True)
                if item is None:
                    raise ValueError(f"未找到资源：{slug}")
                return {"item": item}
            rows = await conn.fetch("SELECT * FROM personal_resources WHERE status <> 'retired' ORDER BY priority ASC, category ASC, slug ASC")
            all_items = [_row_to_dict(r, allow_secrets=allow_secrets) for r in rows]
            active = [it for it in all_items if it["status"] in ("active", "degraded")]
            pending = [it for it in all_items if it["status"] == "pending_claim"]
            md = render_markdown_index(active, pending_rows=pending, allow_secrets=allow_secrets)
            out: dict[str, Any] = {
                "total": len(active),
                "pending_claim": len(pending),
                "markdown": md,
                "local_mirror_path": str(DEFAULT_INDEX_PATH),
            }
            if not allow_secrets:
                out["withheld"] = {"credential_ref": auth.RESOURCE_HINTS["secrets"]}
            return out

    if act == "discover":
        if save_pending:
            auth.require(who, "resources_write")
            if who.is_viewer:
                raise auth.ScopeError("只读旁观不可写入待认领资源")
        else:
            auth.require(who, "resources_read")
        async with st.pool.acquire() as conn:
            return await discover_from_inventory(conn, actor=who.actor, save_pending=save_pending, allow_secrets=allow_secrets)

    if act == "upsert":
        auth.require(who, "resources_write")
        if who.is_viewer:
            raise auth.ScopeError("只读旁观不可修改资源目录")
        payload = dict(data or {})
        if slug.strip() and not payload.get("slug"):
            payload["slug"] = slug.strip()
        async with st.pool.acquire() as conn:
            item = await upsert_resource(conn, payload, actor=who.actor, sync_index=True)
        return {"ok": True, "item": item}

    if act == "retire":
        auth.require(who, "resources_write")
        if who.is_viewer:
            raise auth.ScopeError("只读旁观不可停用资源")
        if not slug.strip():
            raise ValueError("op='retire' 需要传 slug")
        reason = str((data or {}).get("reason") or "")
        async with st.pool.acquire() as conn:
            try:
                item = await retire_resource(conn, slug, actor=who.actor, reason=reason, sync_index=True)
            except LookupError as exc:
                raise ValueError(str(exc)) from exc
        return {"ok": True, "item": item}

    raise ValueError("op 只能是 list、search、get、index、upsert、retire、discover")


def _can_read(who: auth.Principal) -> bool:
    return auth.allows(who, "resources_read")


def _can_write(who: auth.Principal) -> bool:
    return auth.allows(who, "resources_write") and not who.is_viewer


@http_core.api(("read", "sealed", "nijika"), allow=_can_read, allow_hint=auth.RESOURCE_HINTS["resources_read"])
async def api_list_resources(request, who):
    qp = request.query_params
    async with http_core.state.pool.acquire() as conn:
        out = await list_resources(
            conn,
            category=str(qp.get("category") or ""),
            status_filter=str(qp.get("status") or "active"),
            machine=str(qp.get("machine") or ""),
            query=str(qp.get("q") or ""),
            include_retired=str(qp.get("include_retired") or "").lower() in ("1", "true", "yes"),
            allow_secrets=auth.allows(who, "secrets"),
        )
    return http_core._json(200, out)


@http_core.api(("read", "sealed", "nijika"), allow=_can_read, allow_hint=auth.RESOURCE_HINTS["resources_read"])
async def api_resources_index_md(request, who):
    allow_secrets = auth.allows(who, "secrets")
    async with http_core.state.pool.acquire() as conn:
        rows = await conn.fetch("SELECT * FROM personal_resources WHERE status <> 'retired' ORDER BY priority ASC, category ASC, slug ASC")
    all_items = [_row_to_dict(r, allow_secrets=allow_secrets) for r in rows]
    active = [it for it in all_items if it["status"] in ("active", "degraded")]
    pending = [it for it in all_items if it["status"] == "pending_claim"]
    md = render_markdown_index(active, pending_rows=pending, allow_secrets=allow_secrets)
    return PlainTextResponse(md, media_type="text/markdown; charset=utf-8")


@http_core.api(("read", "sealed", "nijika"), allow=_can_read, allow_hint=auth.RESOURCE_HINTS["resources_read"])
async def api_get_resource(request, who):
    slug = str(request.path_params.get("slug") or "")
    async with http_core.state.pool.acquire() as conn:
        item = await get_resource(conn, slug, allow_secrets=auth.allows(who, "secrets"), include_live=True)
    if item is None:
        return http_core._json(404, {"error": "not_found", "detail": f"资源不存在：{slug}"})
    return http_core._json(200, {"item": item})


@http_core.api(("write", "nijika"), allow=_can_write, allow_hint=auth.RESOURCE_HINTS["resources_write"])
async def api_upsert_resource(request, who):
    body = await http_core._body(request)
    async with http_core.state.pool.acquire() as conn:
        item = await upsert_resource(conn, body, actor=who.actor, sync_index=True)
    return http_core._json(200, {"ok": True, "item": item})


@http_core.api(("write", "nijika"), allow=_can_write, allow_hint=auth.RESOURCE_HINTS["resources_write"])
async def api_retire_resource(request, who):
    slug = str(request.path_params.get("slug") or "")
    body = await http_core._body(request)
    async with http_core.state.pool.acquire() as conn:
        try:
            item = await retire_resource(conn, slug, actor=who.actor, reason=str(body.get("reason") or ""), sync_index=True)
        except LookupError as exc:
            return http_core._json(404, {"error": "not_found", "detail": str(exc)})
    return http_core._json(200, {"ok": True, "item": item})


@http_core.api(("write", "nijika"), allow=_can_write, allow_hint=auth.RESOURCE_HINTS["resources_write"])
async def api_discover_resources(request, who):
    body = await http_core._body(request)
    save_pending = bool(body.get("save_pending"))
    async with http_core.state.pool.acquire() as conn:
        out = await discover_from_inventory(conn, actor=who.actor, save_pending=save_pending, allow_secrets=auth.allows(who, "secrets"))
    return http_core._json(200, out)


def routes() -> list[Route]:
    return [
        Route("/api/resource-catalog", api_list_resources, methods=["GET"]),
        Route("/api/resource-catalog", api_upsert_resource, methods=["POST"]),
        Route("/api/resource-catalog/index.md", api_resources_index_md, methods=["GET"]),
        Route("/api/resource-catalog/discover", api_discover_resources, methods=["POST"]),
        Route("/api/resource-catalog/{slug}", api_get_resource, methods=["GET"]),
        Route("/api/resource-catalog/{slug}/retire", api_retire_resource, methods=["POST"]),
    ]
