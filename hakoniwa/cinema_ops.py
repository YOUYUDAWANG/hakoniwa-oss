"""影音相关机器的安全只读操作面（2026-11-16）。

让虹夏能回答：哪些影音机器/服务在跑、读数是否新鲜、下载/入库相关状态如何。
复用已有出处，不另开采集、不跑任意 shell、不重启/部署：

- 清单：`inventory.snapshot`（只筛影音相关条目，不带密钥）
- 实时占用：`live.Live` + `live.brief`（Beszel）
- 读数是否过期：`status.machine_state`（与观测台同一口径）
- 周期任务：`jobs_registry.health` 里 inventory / music_webm
- 故障表：`ops_health.list_open`（已登记并真有信号的）
- 下载/入库：`cinema_media_jobs`、经 `domain_registry` 可选接入的音乐入库队列，以及 Alice `offline_status`（失败则标明读不到）

挂在 `hakoniwa_nijika_cinema` 的 `op=ops|machines`，不新增第二套 MCP 工具。
"""

from __future__ import annotations

import re
from datetime import datetime, timedelta, timezone
from typing import Any

import asyncpg

from . import cinema_media, domain_registry, inventory, jobs_registry, live, ops_health, status

# 清单 30 分钟一轮；漏约三轮算过期（与 jobs_registry inventory 阈值接近）
INVENTORY_STALE = timedelta(minutes=95)

# 影音栈相关机器（清单 source）与 Beszel 显示名
MEDIA_SOURCES = ("oci", "macmini")
BESZEL_MEDIA_NAMES = {
    "OCI Tokyo A1": "oci",
    "Mac mini": "macmini",
}
# 名称/key 命中才进 services 摘要（容器、服务、域名、launchd）
MEDIA_NAME_RX = re.compile(
    r"moviepilot|emby|openlist|emby2alist|navidrome|p115|115|strm|"
    r"music|yinqi|webm|pansou|prowlarr|alice.?media|nd-?cloud|cloud.?gateway|"
    r"emby\.hachi|music\.hachi|monitor\.hachi|navidrome",
    re.I,
)
MEDIA_KINDS = ("container", "service", "unit", "launchd", "route", "brew")
MEDIA_JOB_NAMES = ("inventory", "music_webm")


def _aware(now: datetime | None) -> datetime:
    current = now or datetime.now(timezone.utc)
    if current.tzinfo is None:
        current = current.replace(tzinfo=timezone.utc)
    return current


def _iso(v: Any) -> str | None:
    if v is None:
        return None
    if isinstance(v, datetime):
        return _aware(v).isoformat()
    return str(v)


def _live_reader(st: Any) -> Any | None:
    return getattr(st, "live", None) or getattr(getattr(st, "brain", None), "live", None)


def _name_hits(name: str, key: str = "") -> bool:
    blob = f"{name} {key}"
    return bool(MEDIA_NAME_RX.search(blob))


def _slim_item(src: str, kind: str, row: dict[str, Any]) -> dict[str, Any]:
    detail = row.get("detail") if isinstance(row.get("detail"), dict) else {}
    out: dict[str, Any] = {
        "machine": src,
        "machine_label": inventory.LABELS.get(src, src),
        "kind": kind,
        "name": row.get("name") or row.get("key"),
        "last_seen": row.get("last_seen"),
    }
    if row.get("missing_since"):
        out["missing_since"] = row["missing_since"]
    for k in ("state", "status", "image", "active", "sub", "ports", "service"):
        if detail.get(k) not in (None, ""):
            out[k] = detail[k]
    return out


def media_services(snap: dict[str, Any]) -> list[dict[str, Any]]:
    """从清单里抽出影音相关服务/容器/域名，不含密钥与端口全集。"""
    items = snap.get("items") if isinstance(snap.get("items"), dict) else {}
    out: list[dict[str, Any]] = []
    for src in MEDIA_SOURCES:
        kinds = items.get(src) if isinstance(items.get(src), dict) else {}
        if not isinstance(kinds, dict):
            continue
        for kind in MEDIA_KINDS:
            for row in kinds.get(kind) or []:
                if not isinstance(row, dict):
                    continue
                name = str(row.get("name") or "")
                key = str(row.get("key") or "")
                if not _name_hits(name, key):
                    continue
                out.append(_slim_item(src, kind, row))
    out.sort(key=lambda r: (r["machine"], r["kind"], str(r["name"])))
    return out


def inventory_runs_brief(snap: dict[str, Any], now: datetime) -> list[dict[str, Any]]:
    runs = snap.get("runs") if isinstance(snap.get("runs"), dict) else {}
    out = []
    for src in MEDIA_SOURCES:
        run = runs.get(src)
        if not isinstance(run, dict):
            out.append({
                "machine": src,
                "machine_label": inventory.LABELS.get(src, src),
                "ok": False,
                "stale": True,
                "status_label": "读不到",
                "collected_at": None,
                "error": "还没有采集记录",
            })
            continue
        collected = None
        raw_at = run.get("collected_at")
        if raw_at:
            try:
                collected = datetime.fromisoformat(str(raw_at).replace("Z", "+00:00"))
            except ValueError:
                collected = None
        state = status.machine_state(
            collected, now, stale_after=INVENTORY_STALE, source_alive=bool(run.get("ok")),
        )
        out.append({
            "machine": src,
            "machine_label": inventory.LABELS.get(src, src),
            "ok": bool(run.get("ok")),
            "stale": bool(state["stale"]),
            "status_label": state["status_label"],
            "collected_at": state["sampled_at"],
            "age_label": state["age_label"],
            "error": run.get("error") or "",
            "via": run.get("via") or "",
            "counts": run.get("counts") or {},
        })
    return out


def _beszel_machine_row(system: dict[str, Any], now: datetime) -> dict[str, Any]:
    name = str(system.get("name") or "")
    src = BESZEL_MEDIA_NAMES.get(name)
    updated = None
    if system.get("updated"):
        try:
            updated = datetime.fromisoformat(str(system["updated"]).replace("Z", "+00:00"))
        except ValueError:
            updated = None
    elif system.get("age_s") is not None:
        try:
            updated = now - timedelta(seconds=float(system["age_s"]))
        except (TypeError, ValueError):
            updated = None
    alive = str(system.get("status") or "") == "up"
    state = status.machine_state(
        updated, now, stale_after=status.BESZEL_READING_STALE, source_alive=alive,
    )
    brief_one = live.brief([system])[0] if system else {}
    return {
        "name": name,
        "machine": src or name,
        "machine_label": inventory.LABELS.get(src or "", name),
        "beszel_status": system.get("status"),
        "online": bool(state["online"]),
        "stale": bool(state["stale"]),
        "status_label": state["status_label"],
        "sampled_at": state["sampled_at"],
        "age_label": state["age_label"],
        "cpu": brief_one.get("cpu"),
        "mem_pct": brief_one.get("mem_pct"),
        "disk_pct": brief_one.get("disk_pct"),
        "load": brief_one.get("load"),
        "temp": brief_one.get("temp"),
        "container_count": brief_one.get("container_count"),
        "top_containers": [
            c for c in (brief_one.get("top_containers") or [])
            if _name_hits(str(c.get("name") or ""))
        ][:8] or (brief_one.get("top_containers") or [])[:5],
    }


async def beszel_machines(live_reader: Any | None, now: datetime) -> dict[str, Any]:
    if live_reader is None:
        return {"machines": [], "error": "这一轮没接上 Beszel", "fetched_at": None}
    try:
        snap = await live_reader.snapshot()
    except Exception as exc:  # noqa: BLE001 — 读不到就说读不到
        return {"machines": [], "error": f"现在读不到机器的实时占用：{inventory.plain_reason(str(exc))}", "fetched_at": None}
    systems = snap.get("systems") if isinstance(snap, dict) else None
    if not isinstance(systems, list):
        return {"machines": [], "error": snap.get("error") if isinstance(snap, dict) else "读不到", "fetched_at": None}
    wanted = []
    for s in systems:
        if not isinstance(s, dict):
            continue
        if str(s.get("name") or "") in BESZEL_MEDIA_NAMES:
            wanted.append(_beszel_machine_row(s, now))
    err = ""
    if isinstance(snap, dict) and snap.get("error"):
        err = str(snap["error"])
    if not wanted and not err:
        # Beszel 有机器但没有影音相关两台：仍给全部 brief，并标明不是影音筛选命中
        wanted = [_beszel_machine_row(s, now) for s in systems if isinstance(s, dict)]
        err = "Beszel 里没有 OCI / Mac mini 的标准名，已回全部机器" if wanted else "Beszel 里没有机器"
    return {
        "machines": wanted,
        "error": err,
        "fetched_at": snap.get("fetched_at") if isinstance(snap, dict) else None,
    }


def media_jobs_from_health(health: dict[str, Any]) -> list[dict[str, Any]]:
    jobs = health.get("jobs") if isinstance(health.get("jobs"), list) else []
    out = []
    for j in jobs:
        if not isinstance(j, dict):
            continue
        if j.get("name") in MEDIA_JOB_NAMES:
            out.append({
                "name": j.get("name"),
                "label": j.get("label"),
                "state": j.get("state"),
                "age": j.get("age"),
                "stale_after": j.get("stale_after"),
                "schedule": j.get("schedule"),
                "deep": j.get("deep"),
            })
    return out


async def download_queues(
    conn: asyncpg.Connection,
    owner: str,
    client: cinema_media.Client | None,
    *,
    limit: int = 12,
) -> dict[str, Any]:
    """点播任务、音乐入库、115 离线任务（后一项走 Alice，失败标明）。"""
    jobs = await cinema_media.list_jobs(conn, owner, limit=limit)
    subs = await cinema_media.list_subscriptions(conn, owner, limit=limit)
    music_loader = domain_registry.get_queue_provider("music_brought")
    music = await music_loader(conn, owner, max(1, min(int(limit), 30))) if music_loader is not None else []
    offline: dict[str, Any] = {"tasks": [], "error": ""}
    if client is not None:
        try:
            offline = await client.offline_status(limit=limit)
            if offline.get("error"):
                offline = {"tasks": offline.get("tasks") or [], "error": offline["error"]}
        except cinema_media.CinemaMediaOff as exc:
            offline = {"tasks": [], "error": str(exc), "unavailable": True}
        except cinema_media.CinemaMediaError as exc:
            offline = {"tasks": [], "error": str(exc)}
    else:
        offline = {"tasks": [], "error": "没接上 Alice 传输层", "unavailable": True}
    return {
        "cinema_jobs": jobs,
        "cinema_subscriptions": subs,
        "music_brought": music,
        "offline_tasks": offline.get("tasks") or [],
        "offline_error": offline.get("error") or "",
        "offline_unavailable": bool(offline.get("unavailable")),
    }


async def snapshot(
    conn: asyncpg.Connection,
    st: Any,
    *,
    owner: str,
    client: cinema_media.Client | None = None,
    now: datetime | None = None,
    limit: int = 12,
    include_offline: bool = True,
) -> dict[str, Any]:
    """影音机器只读总览。读不到的字段写 unavailable/error，不编造成功。"""
    moment = _aware(now or getattr(getattr(st, "brain", None), "now_fn", lambda: datetime.now(timezone.utc))())
    snap = inventory.without_secrets(await inventory.snapshot(conn), "ops 面不带密钥位置")
    services = media_services(snap)
    runs = inventory_runs_brief(snap, moment)
    beszel = await beszel_machines(_live_reader(st), moment)
    health = await jobs_registry.health(conn, {"watch": True, "loop": True, "nenrin": True})
    media_jobs = media_jobs_from_health(health)
    try:
        faults = await ops_health.list_open(conn, limit=10)
    except Exception as exc:  # noqa: BLE001
        faults = []
        faults_error = f"{type(exc).__name__}：这次没取到"
    else:
        faults_error = ""
    queues = await download_queues(
        conn, owner, client if include_offline else None, limit=limit,
    )
    missing = [
        m for m in (snap.get("missing") or [])
        if m.get("source") in MEDIA_SOURCES and _name_hits(str(m.get("name") or ""), "")
    ][:20]
    return {
        "ok": True,
        "readonly": True,
        "sampled_at": moment.isoformat(),
        "machines": beszel.get("machines") or [],
        "beszel_error": beszel.get("error") or "",
        "beszel_fetched_at": beszel.get("fetched_at"),
        "inventory_runs": runs,
        "services": services,
        "services_missing": missing,
        "jobs": media_jobs,
        "jobs_health_ok": bool(health.get("ok")),
        "download": queues,
        "faults": faults,
        "faults_error": faults_error,
        "authorization_boundary": {
            "allowed": ["read"],
            "denied_by_default": ["restart", "reboot", "deploy", "shell", "pause_download_without_confirm"],
        },
        "hint": (
            "只读：machines 来自 Beszel；inventory_runs/services 来自清单（MoviePilot/Emby/Navidrome/115 等命中项）；"
            "download 含点播任务、新番订阅、音乐入库与 115 离线（offline_error 有值时那一项读不到）。"
            "不要据此重启或改配置；改热门定时用 popular，追片用 status/subscriptions。"
            "oci_bridge diagnose / hands dispatch 是别的入口，本 op 不代发。"
        ),
    }
