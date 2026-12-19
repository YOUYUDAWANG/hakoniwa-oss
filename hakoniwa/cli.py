"""命令行：迁移、签发和吊销 key、把年轮里搬来的状态导入。"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
from datetime import date, datetime
from typing import Any

import asyncpg

from .auth import SCOPES, create_key, grant_scope
from .config import get_settings
from .db import migrate


async def _conn(dsn: str | None = None) -> asyncpg.Connection:
    """和连接池一样装上 jsonb 编解码：命令行读写 meta、applied 这类 jsonb 列时才是 dict（回归：backfill scan 第一条就 DataError）。"""
    from .db import _init_conn
    conn = await asyncpg.connect(dsn or get_settings().dsn)
    await _init_conn(conn)
    return conn


async def _require_writable_primary(cfg: Any, conn_or_pool: Any = None) -> None:
    """独立 timer / CLI 写入口统一护栏：只读模式、非 primary 角色、或 epoch/node_id 失权时立即拒绝执行（零发信、零写库、零心跳）。"""
    from . import cluster_epoch
    if cluster_epoch.is_read_only_config(cfg):
        reason = "read_only_mode" if getattr(cfg, "read_only_mode", False) else f"node_role={getattr(cfg, 'node_role', '')}"
        print(json.dumps({"error": "read_only_mode", "reason": reason, "detail": "当前节点处于只读/备库模式，拒绝执行 CLI 写入或定时任务"}, ensure_ascii=False), file=sys.stderr)
        raise SystemExit(3)
    node_id = cluster_epoch.resolve_node_id(None, cfg)
    expected = getattr(cfg, "expected_epoch", None)
    if not node_id and expected is None:
        return
    owned_conn = None
    try:
        if conn_or_pool is None:
            owned_conn = await _conn(cfg.dsn)
            await cluster_epoch.assert_writer_epoch(owned_conn, expected, node_id=node_id)
        elif hasattr(conn_or_pool, "acquire"):
            async with conn_or_pool.acquire() as conn:
                await cluster_epoch.assert_writer_epoch(conn, expected, node_id=node_id)
        else:
            await cluster_epoch.assert_writer_epoch(conn_or_pool, expected, node_id=node_id)
    except cluster_epoch.StaleEpochError as exc:
        print(json.dumps({"error": "stale_epoch", "detail": str(exc)}, ensure_ascii=False), file=sys.stderr)
        raise SystemExit(3) from exc
    finally:
        if owned_conn is not None:
            await owned_conn.close()


async def key_create(a: argparse.Namespace) -> None:
    scopes = [s.strip() for s in a.scopes.split(",") if s.strip()]
    conn = await _conn()
    try:
        print(await create_key(conn, a.name, scopes, a.note or ""))
    finally:
        await conn.close()


async def viewer_create(a: argparse.Namespace) -> None:
    """建一个只读旁观登录，打印登录链接（令牌在 # 后面）。只打印一次，丢了就吊销重建。"""
    from . import viewer
    conn = await _conn()
    try:
        token = await viewer.create(conn, a.name, a.days)
    finally:
        await conn.close()
    print(f"{get_settings().origin}/auth/view#{token}")


async def viewer_revoke(a: argparse.Namespace) -> None:
    from . import viewer
    conn = await _conn()
    try:
        print(f"吊销了 {await viewer.revoke(conn, a.name)} 个")
    finally:
        await conn.close()


async def key_grant(a: argparse.Namespace) -> None:
    """给一把已有的钥匙加上一个作用域。不替换它原有的，也不给别的钥匙。"""
    conn = await _conn()
    try:
        try:
            scopes = await grant_scope(conn, a.name, a.scope.strip())
        except LookupError as exc:
            print(str(exc))
            return
        print(f"{a.name}\t{','.join(scopes)}")
    finally:
        await conn.close()


async def key_list(a: argparse.Namespace) -> None:
    conn = await _conn()
    try:
        for r in await conn.fetch("SELECT name, scopes, note, created_at, revoked_at FROM api_keys ORDER BY id"):
            state = f"吊销于 {r['revoked_at']:%Y-%m-%d}" if r["revoked_at"] else "有效"
            print(f"{r['name']}\t{','.join(r['scopes'])}\t{state}\t{r['note']}")
    finally:
        await conn.close()


async def key_revoke(a: argparse.Namespace) -> None:
    conn = await _conn()
    try:
        done = await conn.execute("UPDATE api_keys SET revoked_at=now() WHERE name=$1 AND revoked_at IS NULL", a.name)
        print("已吊销" if done != "UPDATE 0" else "没有这把有效的 key")
    finally:
        await conn.close()


def _ts(value: str | None) -> datetime | None:
    return datetime.fromisoformat(value) if value else None


async def import_state(a: argparse.Namespace) -> None:
    """导入从年轮搬来的卡片、盯梢状态和已发提醒（JSON：{"cards": [...], "watch": [...], "told": [...]}），重复的跳过。"""
    await load_state(await _conn(), json.load(sys.stdin))


async def load_state(conn: asyncpg.Connection, data: dict) -> None:
    try:
        async with conn.transaction():
            for c in data.get("cards", []):
                await conn.execute(
                    """INSERT INTO loop_cards(id, version, kind, state, title, body, options, recommend, choice, answer, result, received_at, updated_at)
                       VALUES ($1,$2,$3,$4,$5,$6,$7::jsonb,$8,$9,$10,$11,$12,$13) ON CONFLICT (id) DO NOTHING""",
                    c["id"], c["version"], c["kind"], c["state"], c["title"], c["body"], json.dumps(c["options"]), c["recommend"],
                    c["choice"], c["answer"], c["result"], _ts(c["received_at"]), _ts(c["updated_at"]))
            for w in data.get("watch", []):
                await conn.execute("INSERT INTO watch_state(key, fails, since, card_id) VALUES ($1,$2,$3,$4) ON CONFLICT DO NOTHING",
                                   w["key"], w["fails"], _ts(w["since"]), w["card_id"])
            for k in data.get("told", []):
                await conn.execute("INSERT INTO told(key, card) VALUES ($1, $2) ON CONFLICT DO NOTHING", k["key"], k.get("card"))
        print(f"导入 卡片 {len(data.get('cards', []))}、盯梢 {len(data.get('watch', []))}、已发提醒 {len(data.get('told', []))}")
    finally:
        await conn.close()


async def invite(a: argparse.Namespace) -> None:
    """给第一台设备（或者丢了所有设备时）发一张一次性邀请码，15 分钟有效。"""
    from .passkeys import create_invite
    conn = await _conn()
    try:
        minutes = max(1, min(a.minutes, 1440))
        code = await create_invite(conn, "cli", minutes=minutes)
        print(f"邀请码 {code}（{minutes} 分钟内有效，用一次就失效）")
    finally:
        await conn.close()


async def _jconn() -> asyncpg.Connection:
    """带 jsonb 编解码的连接（清单的 detail 是 jsonb）。"""
    from .db import _init_conn
    c = await _conn()
    await _init_conn(c)
    await c.execute("SET timezone TO 'Asia/Tokyo'")
    return c


async def inventory_collect(a: argparse.Namespace) -> None:
    """采集几个来源。--ingest 直接写库（在 OCI 上跑）；不带就把结果打成 JSON，交给 OCI 上的 inventory ingest。"""
    import json as _json
    import sys
    from . import inventory
    if a.ingest:
        await _require_writable_primary(get_settings())
    local = set(a.local or [])
    models_fn = None
    conn = None
    if a.ingest or "cpa" in a.sources:
        conn = await _jconn()
    if "cpa" in a.sources:
        from .brain.llm import LLM, load_config
        from .seal import Sealer
        cfg = await load_config(conn, Sealer(get_settings().seal_key.get_secret_value()))

        async def models_fn():
            if not cfg.api_key:
                raise inventory.CollectError("管家还没配模型网关的 key")
            llm = LLM(cfg, timeout=20, purpose="cli.models")
            try:
                return await llm.models()
            finally:
                await llm.aclose()
    batches = await inventory.collect_many(a.sources, local, models_fn)
    if a.ingest:
        for b in batches:  # 连不上的也写库（记一笔失败），不然页面一直显示上次成功
            print(b["source"], await inventory.ingest(conn, b))
        from .db import heartbeat   # 这一轮采集跑到了（hakoniwa-inventory.timer）；哪个来源没采到记在备注里，清单页自己会显示
        missed = [b["source"] for b in batches if b.get("error")]
        await heartbeat(conn, "inventory", ("没采到：" + "、".join(missed)) if missed else "")
    else:
        sys.stdout.write(_json.dumps(batches, ensure_ascii=False))
    if conn is not None:
        await conn.close()


async def inventory_ingest(a: argparse.Namespace) -> None:
    import json as _json
    import sys
    from . import inventory
    await _require_writable_primary(get_settings())
    batches = _json.loads(sys.stdin.read())
    conn = await _jconn()
    try:
        for b in batches:
            if b.get("source") not in inventory.SOURCES:
                raise SystemExit(f"不认识的来源：{b.get('source')}")
            print(b["source"], await inventory.ingest(conn, b))
    finally:
        await conn.close()


async def resources_list(a: argparse.Namespace) -> None:
    import json as _json
    from . import resources as personal_resources
    conn = await _jconn()
    try:
        out = await personal_resources.list_resources(
            conn,
            category=a.category or "",
            status_filter=a.status or "active",
            query=a.query or "",
            include_retired=bool(a.include_retired),
            allow_secrets=True,
            compact=True,
        )
        print(_json.dumps(out, ensure_ascii=False, indent=2))
    finally:
        await conn.close()


async def resources_sync_index(a: argparse.Namespace) -> None:
    import json as _json
    from . import resources as personal_resources
    conn = await _jconn()
    try:
        out = await personal_resources.sync_local_index_file(conn, path=a.output or None, force=True)
        print(_json.dumps(out, ensure_ascii=False))
    finally:
        await conn.close()


async def resources_discover(a: argparse.Namespace) -> None:
    import json as _json
    from . import resources as personal_resources
    if a.save_pending:
        await _require_writable_primary(get_settings())
    conn = await _jconn()
    try:
        out = await personal_resources.discover_from_inventory(conn, actor="cli:discover", save_pending=bool(a.save_pending), allow_secrets=True)
        print(_json.dumps(out, ensure_ascii=False, indent=2))
    finally:
        await conn.close()


async def machine_collect(a: argparse.Namespace) -> None:
    """采集各台机器瞬时负载（CPU / 内存 / GPU / 显存 / 磁盘）。--ingest 直接写库；否则输出 JSON 供管道传给 machine ingest。"""
    import json as _json
    from . import machine_metrics
    local = set(a.local or [])
    batches = await machine_metrics.collect_many(a.sources, local)
    if a.ingest:
        conn = await _jconn()
        try:
            print(_json.dumps(await machine_metrics.ingest_samples(conn, batches), ensure_ascii=False))
        finally:
            await conn.close()
    else:
        sys.stdout.write(_json.dumps(batches, ensure_ascii=False))


async def machine_ingest(a: argparse.Namespace) -> None:
    del a
    import json as _json
    from . import machine_metrics
    batches = _json.loads(sys.stdin.read())
    if isinstance(batches, dict):
        batches = [batches]
    conn = await _jconn()
    try:
        print(_json.dumps(await machine_metrics.ingest_samples(conn, batches), ensure_ascii=False))
    finally:
        await conn.close()


async def quota_collect(a: argparse.Namespace) -> None:
    """采额度。Codex、Claude 这些账号的额度窗口不在这里采：Mac mini 把 HG 管理台显示的条目直接推来（2026-11-15 起，
    原来的 cpa 采集同日删掉）。
    grok：本机 grok 命令行的 SuperGrok 额度（MacBook 上跑，同样交给 OCI）；
    colab：本机 colab 命令行各账号的 CU 余额（OCI 上跑）；api：用设置页填的 key 查各家余额（OCI 上跑，要 --ingest）。"""
    import json as _json
    import sys
    from . import quotas
    from .seal import Sealer
    batches = []
    conn = None
    if a.ingest or "api" in a.sources:
        conn = await _jconn()
    try:
        if "grok" in a.sources:
            batches.append(await quotas.collect_grok(tz=get_settings().timezone))
        if "colab" in a.sources:
            batches.append(await quotas.collect_colab())
        if "api" in a.sources:
            batches += await quotas.collect_api(conn, Sealer(get_settings().seal_key.get_secret_value()))
        if a.ingest:
            for b in batches:  # 失败的也写库（记一笔失败和原因），不然页面一直显示上次成功
                print(b["source"], b.get("error") or "ok", await quotas.ingest(conn, b))
        else:
            sys.stdout.write(_json.dumps(batches, ensure_ascii=False))
    finally:
        if conn is not None:
            await conn.close()


async def quota_ingest(a: argparse.Namespace) -> None:
    import json as _json
    import sys
    from . import quotas
    batches = _json.loads(sys.stdin.read())
    conn = await _jconn()
    try:
        for b in batches:  # 失败的也写库（记一笔失败和原因）
            print(b["source"], b.get("error") or "ok", await quotas.ingest(conn, b))
    finally:
        await conn.close()


async def quota_retire_stale(a: argparse.Namespace) -> None:
    """把已退役的自动额度（来源采集成功却不再报，且一天没新数）标成「不再跟踪」；--dry-run 只列不改，--rollback 放回，--days N 再加「N 天没新数」。"""
    from . import quotas
    conn = await _jconn()
    try:
        if a.rollback:
            ids = await quotas.unretire(conn)
            print(f"已放回 {len(ids)} 条", *ids)
            return
        rows = await quotas.retire_stale(conn, a.days, a.dry_run)
        for r in rows:
            print(("将标记" if a.dry_run else "已标记"), r["id"], r["auto_key"], r["checked_at"].isoformat())
        print(f"{'可标记' if a.dry_run else '已标记'} {len(rows)} 条退役的自动额度")
    finally:
        await conn.close()


async def mercari_finance_upsert(a: argparse.Namespace) -> None:
    """煤炉财务同步写库：标准输入是 Mac mini 抽出的 JSON（deploy/hands/sync-mercari-finance.py 经提交闸门送来）。"""
    from . import mercari_finance_sync
    await mercari_finance_sync.main_stdin()


async def hand_report(a: argparse.Namespace) -> None:
    """能力表里的手做完活，把报告（标准输入）交回来，挂到那件派活上。MacBook 上的包装脚本经 ssh 调它。"""
    import sys
    from . import hands
    from .nenrin import NenrinClient
    from .seal import Sealer
    text = sys.stdin.read()
    s = get_settings()
    conn = await _jconn()
    nenrin = NenrinClient(s) if s.nenrin_key.get_secret_value() else None
    try:
        iid = await hands.save_report(conn, Sealer(s.seal_key.get_secret_value()), a.event_id, text, a.hand or "", a.mode or "", nenrin=nenrin)
        vby = await conn.fetchval("SELECT exec->>'verified_by' FROM butler_items WHERE id=$1", iid) if iid is not None else None
    finally:
        if nenrin is not None:
            await nenrin.aclose()
        await conn.close()
    if iid is None:
        raise SystemExit(f"找不到事件 {a.event_id} 对应的派活")
    if vby == "program":
        print(f"报告挂到派活 #{iid} 上了（{len(text.strip())} 字），确定性探针全部通过，已由程序自动验收结案")
    else:
        print(f"报告挂到派活 #{iid} 上了（{len(text.strip())} 字），等本人核验")


async def colab_compute(a: argparse.Namespace) -> None:
    """中台接到 colab 的 compute 派活后调（deploy/hands/colab-compute.sh）：读资料文件里的派活说明，
    开机、干活、关机，再把报告挂回那件派活。--dry-run 只做开机前的检查，不开机。"""
    import signal
    from . import hands
    from .seal import Sealer
    with open(a.context) as fh:
        ctx = json.load(fh)
    ev = next((e for e in ctx.get("events") or [] if str(e.get("type") or "").startswith("butler.dispatch")), None)
    if ev is None:
        raise SystemExit("资料文件里没有派活事件")
    event_id, detail = str(ev.get("id") or ""), str(ev.get("detail") or "")
    spec = hands.parse_colab_task(detail)
    conn = await _jconn()
    if a.dry_run:
        try:
            out = await hands.run_colab_dispatch(conn, detail, run_id=event_id, dry_run=True)
        except (hands.ColabLaunchError, ValueError) as exc:
            out = {"dry_run": True, "spec": spec, "refused": str(exc)}
        finally:
            await conn.close()
        out["spec"] = {k: v for k, v in out["spec"].items() if k != "task"}
        print(json.dumps(out, ensure_ascii=False, indent=2))
        return
    task = asyncio.current_task()
    assert task is not None
    for sig in (signal.SIGTERM, signal.SIGINT):     # 中台叫停时不直接死：走完关机再交报告
        asyncio.get_running_loop().add_signal_handler(sig, task.cancel)
    res, err = None, ""
    try:
        res = await hands.run_colab_dispatch(conn, detail, run_id=event_id)
    except (hands.ColabBudgetError, hands.ColabLaunchError, ValueError) as exc:
        err = str(exc)
    except asyncio.CancelledError:
        task.uncancel()
        err = "中途被叫停，已经走了关机。"
    finally:
        try:
            await conn.close()      # 开着机的这段时间连接一直闲着，可能已经断了
        except Exception:
            pass
    text = hands.colab_report(res, err, spec)
    conn = await _jconn()
    try:
        iid = await hands.save_report(conn, Sealer(get_settings().seal_key.get_secret_value()), event_id, text, "colab", "compute")
    finally:
        await conn.close()
    print(text)
    if iid is None:
        print(f"找不到事件 {event_id} 对应的派活，报告没挂上", file=sys.stderr)
    if res is None or not res["ok"]:
        raise SystemExit(1)


# dev-report 拒收（交付单或回执内容不合格、和交付单现在的状态冲突、找不到交付单、不是合法 JSON）时的退出码。
# 调用方（worktree-dev.sh、worktree-release.sh、watch 里的回报重放）据此区分：拒收的不存队列、不重试；
# 别的非零退出（连不上 OCI、库连不上、程序出错）才存队列等下次补传。2026-11-15 以前两者都是 1，拒收的单子每次派活都重传、永远失败。
# 两种再试也不会成的拒收不走这个退出码：改动已经不要了，或门禁拒收了没点名的把关脚本。
# 那两种在 dev_report 里写回原因、结案，并以 0 结束（见 nonretry_rejection）。直接入库仍抛原来的错。
DEV_REPORT_REJECTED = 3


async def apply_dev_report(
    conn: asyncpg.Connection,
    payload: dict,
    settings,
    *,
    loop_client=None,
    flush_queued: bool = False,
    actor: str = "cli:dev-report",
    trusted_coordinator: bool = False,
) -> dict:
    """收一份 T3 交付单、独立审查结果或上线/撤回结果。"""
    from . import nijika_bridge, t3_dispatch
    from .seal import Sealer

    sealer = Sealer(settings.seal_key.get_secret_value())
    return await t3_dispatch.handle_dev_report_payload(
        conn, payload, actor=actor, loop_client=loop_client, sealer=sealer, bridge=nijika_bridge,
        trusted_coordinator=trusted_coordinator,
    )


def dev_report_rejections() -> tuple[type[Exception], ...]:
    from . import t3_dispatch
    return (t3_dispatch.DeliverableError, t3_dispatch.DeliverableConflictError, t3_dispatch.DeliverableNotFoundError)


async def dev_report(a: argparse.Namespace) -> None:
    """独立副本开发/发布脚本交回交付单或上线/撤回结果（JSON 标准输入或 --file）。"""
    from pathlib import Path
    from . import loop

    raw = Path(a.file).read_text(encoding="utf-8") if getattr(a, "file", None) else sys.stdin.read()
    try:
        payload = json.loads(raw)
    except ValueError as exc:
        print(f"dev-report 拒绝入库：输入不是合法 JSON：{exc}", file=sys.stderr)
        raise SystemExit(DEV_REPORT_REJECTED) from exc
    if not isinstance(payload, dict):
        print("dev-report 拒绝入库：输入必须是 JSON 对象", file=sys.stderr)
        raise SystemExit(DEV_REPORT_REJECTED)

    s = get_settings()
    conn = await _jconn()
    lp = loop.LoopClient(s) if s.loop_url and s.loop_source_key.get_secret_value() else None
    try:
        out = await apply_dev_report(conn, payload, s, loop_client=lp, flush_queued=getattr(a, "flush_queued", False))
    except dev_report_rejections() as exc:
        print(f"dev-report 拒绝入库：{exc}", file=sys.stderr)
        raise SystemExit(DEV_REPORT_REJECTED) from exc
    finally:
        if lp is not None:
            await lp.aclose()
        await conn.close()
    print(json.dumps(out, ensure_ascii=False))


async def review_report(a: argparse.Namespace) -> None:
    """受信任审查通道交回独立审查/定向复核结果（JSON 标准输入或 --file，强制 kind=review_result）。"""
    from pathlib import Path

    raw = Path(a.file).read_text(encoding="utf-8") if getattr(a, "file", None) else sys.stdin.read()
    try:
        payload = json.loads(raw)
    except ValueError as exc:
        print(f"review-report 拒绝入库：输入不是合法 JSON：{exc}", file=sys.stderr)
        raise SystemExit(DEV_REPORT_REJECTED) from exc
    if not isinstance(payload, dict):
        print("review-report 拒绝入库：输入必须是 JSON 对象", file=sys.stderr)
        raise SystemExit(DEV_REPORT_REJECTED)
    payload = {**payload, "kind": "review_result"}
    s = get_settings()
    conn = await _jconn()
    try:
        out = await apply_dev_report(conn, payload, s, actor="cli:review-report", trusted_coordinator=True)
    except dev_report_rejections() as exc:
        print(f"review-report 拒绝入库：{exc}", file=sys.stderr)
        raise SystemExit(DEV_REPORT_REJECTED) from exc
    finally:
        await conn.close()
    print(json.dumps(out, ensure_ascii=False))


async def hands_check(a: argparse.Namespace) -> None:
    """探测能力表里每一只手的 host 连通性、中台路由、modes 分级与真实登录态，输出脱敏 JSON 诊断。"""
    from . import hands
    conn = await _jconn()
    try:
        rep = await hands.check_all_hands(conn, local_only=bool(getattr(a, "local_only", False)))
    finally:
        await conn.close()
    print(json.dumps(rep, ensure_ascii=False, indent=None if getattr(a, "compact", False) else 2))
    if not rep.get("ok"):
        sys.exit(1)


async def _insight_propose(pool, s, sealer, *, force: bool = False, limit: int = 3) -> dict:
    """组装深思模型，调 insight.propose。模型网关没配好就跳过。"""
    from datetime import datetime
    from zoneinfo import ZoneInfo

    from . import daytalk, insight
    from .brain import llm as butler_llm
    async with pool.acquire() as conn:
        cfg = await butler_llm.load_config(conn, sealer)
    if not (cfg.base_url and cfg.api_key and cfg.model(True)):
        return {"ok": True, "skipped": "模型网关没配好"}
    client = butler_llm.LLM(cfg, purpose="insight.propose")

    async def ask(system: str, user: str) -> tuple[str, int, int]:
        r = await client.chat(cfg.model(True), system, [{"role": "user", "content": user}], [], max_tokens=8192)
        return r.text, r.tokens_in, r.tokens_out
    try:
        return await insight.propose(pool, sealer, s, ask, daytalk.diary_date(datetime.now(ZoneInfo(s.timezone))), limit=limit, force=force)
    finally:
        await client.aclose()


async def insight_propose(a: argparse.Namespace) -> None:
    """手动跑一次：从常驻洞察里挑候选，写成待用户确认的理解。只打印条数和编号。"""
    from .db import create_pool
    from .seal import Sealer
    s = get_settings()
    await _require_writable_primary(s)
    pool = await create_pool(s.dsn, 1, 2)
    try:
        print(json.dumps(await _insight_propose(pool, s, Sealer(s.seal_key.get_secret_value()), force=a.force, limit=a.limit), ensure_ascii=False))
    finally:
        await pool.close()


async def insight_sync(a: argparse.Namespace) -> None:
    """把人生、年轮、邮件摘要里变了的文档同步进思考层（Hindsight），再补建或重写落后的常驻洞察。"""
    if not getattr(a, "dry_run", False):
        await _require_writable_primary(get_settings())
    from . import insight, ops_health
    from datetime import datetime
    from zoneinfo import ZoneInfo

    from . import daytalk, native_memory, portrait
    from .brain import llm as butler_llm
    from .db import create_pool, heartbeat
    from .nenrin import NenrinClient
    from .seal import Sealer
    s = get_settings()
    sealer = Sealer(s.seal_key.get_secret_value())
    pool = await create_pool(s.dsn, 1, 2)
    ops_health.bind_pool(pool)
    nenrin = NenrinClient(s)
    ok = False
    models_res: dict | None = None
    fail_reason = ""
    today_d = daytalk.diary_date(datetime.now(ZoneInfo(s.timezone)))
    try:
        if not a.dry_run:   # 共享给所有 agent 的理解：新确认的写进年轮，过期或关掉的收回。和思考层开没开无关，放在同一个定时器里跑
            async with pool.acquire() as conn:
                shared = await portrait.sync_shared(conn, sealer, nenrin, today_d)
            print(json.dumps({"portrait_to_nenrin": {k: (len(v) if k != "errors" else v) for k, v in shared.items()}}, ensure_ascii=False))

        # 2026-11-26 记忆架构治本（阶段 2/3）：shadow 或 native 模式下运行箱庭原生 pgvector 嵌入与周综合
        native_ok = True
        if insight.runs_native_shadow(s) and not a.dry_run:
            try:
                emb_r = await native_memory.sync_embeddings(pool, sealer, s)
            except native_memory.NativeMemoryError as exc:
                emb_r = {"ok": False, "degraded": True, "error": str(exc)[:200]}
            print(json.dumps({"native_embeddings": emb_r}, ensure_ascii=False))
            from . import cognition_retrieval
            if cognition_retrieval.retrieval_v2_enabled(s) and (s.rag_embed_url or "").strip():
                rag_key = cognition_retrieval._resolve_rag_api_key(s)
                rag_model = (s.rag_embed_model or "").strip() or cognition_retrieval.DEFAULT_RAG_MODEL
                try:
                    async with pool.acquire() as conn:
                        p_all = await cognition_retrieval.sync_portrait_embeddings(
                            conn, sealer, embed_url=s.rag_embed_url, model=rag_model, api_key=rag_key,
                            shared_only=False, timeout=15.0, allow_slow_backfill=True,
                        )
                        p_shared = await cognition_retrieval.sync_portrait_embeddings(
                            conn, sealer, embed_url=s.rag_embed_url, model=rag_model, api_key=rag_key,
                            shared_only=True, timeout=15.0, allow_slow_backfill=True,
                        )
                        j_rag = await cognition_retrieval.sync_journal_rag_embeddings(
                            conn, sealer, embed_url=s.rag_embed_url, model=rag_model, api_key=rag_key,
                            timeout=15.0, allow_slow_backfill=True,
                        )
                    rag_r = {"ok": True, "portrait": p_all, "portrait_shared": p_shared, "journal": j_rag}
                except Exception as exc:  # noqa: BLE001
                    rag_r = {"ok": False, "degraded": True, "error": f"{type(exc).__name__}: {str(exc)[:180]}"}
                print(json.dumps({"cognition_rag_embeddings": rag_r}, ensure_ascii=False))
            async with pool.acquire() as conn:
                llm_cfg = await butler_llm.load_config(conn, sealer)
            if llm_cfg.ready and not a.no_models:
                async def _ask_native(purpose: str, sys_p: str, usr_p: str) -> str:
                    use_deep = purpose != "native_memory.year_summary"
                    cli = butler_llm.LLM(llm_cfg, purpose=purpose, timeout=90.0)
                    try:
                        rep = await cli.chat(llm_cfg.model(deep=use_deep), sys_p, [{"role": "user", "content": usr_p}], [])
                        return rep.text or ""
                    finally:
                        await cli.aclose()
                try:
                    ys_r = await native_memory.ensure_year_summaries(pool, sealer, _ask_native, today_d=today_d)
                    br_r = await native_memory.synthesize(pool, sealer, nenrin, _ask_native, native_memory.BRIEF_ID, today_d=today_d)
                    print(json.dumps({"native_years": ys_r, "native_brief": br_r}, ensure_ascii=False))
                except Exception as exc:  # noqa: BLE001
                    native_ok = False
                    fail_reason = f"原生综合失败：{type(exc).__name__}: {str(exc)[:200]}"
                    print(json.dumps({"native_synthesis_error": fail_reason}, ensure_ascii=False))

        if insight.uses_native(s):
            r = {"ok": native_ok, "backend": "native"}
            if native_ok and not a.dry_run and not a.no_models:
                try:
                    print(json.dumps(await _insight_propose(pool, s, sealer), ensure_ascii=False))
                except Exception as exc:  # noqa: BLE001
                    print(json.dumps({"ok": False, "propose_error": str(exc)[:200]}, ensure_ascii=False))
            ok = native_ok and not fail_reason
        else:
            if insight.enabled(s) and not a.dry_run and s.insight_url:
                async with pool.acquire() as conn:
                    llm_cfg = await butler_llm.load_config(conn, sealer)
                cfg_sync = await insight.sync_runtime_config(s, llm_cfg, restart=True, wait_ready=True)
                if cfg_sync.get("changed") or not cfg_sync.get("ok"):
                    print(json.dumps({"insight_config_sync": cfg_sync}, ensure_ascii=False))
                if not cfg_sync.get("ok"):
                    fail_reason = str(cfg_sync.get("error") or "思考层配置同步失败")
            if insight.enabled(s) and s.insight_url:   # 先清掉卡住的合成，不然这一轮存进去的也一直合成不了
                print(json.dumps(await insight.unstick(s, dry_run=a.dry_run), ensure_ascii=False))
            r = await insight.sync(pool, nenrin, sealer, s, limit=a.limit, dry_run=a.dry_run)
            print(json.dumps(r, ensure_ascii=False))
            if r.get("ok") and not a.dry_run and not a.no_models:
                models_res = await insight.ensure_models(s)
                print(json.dumps(models_res, ensure_ascii=False))
                if models_res.get("ok"):
                    try:   # 思考层读出来的 → 待用户确认的理解。一天一次，挂满了不跑；出错不影响同步本身
                        print(json.dumps(await _insight_propose(pool, s, sealer), ensure_ascii=False))
                    except Exception as exc:  # noqa: BLE001
                        print(json.dumps({"ok": False, "propose_error": str(exc)[:200]}, ensure_ascii=False))
            ok = bool(r.get("ok")) and (models_res is None or bool(models_res.get("ok"))) and not fail_reason
            if not ok and not fail_reason:
                fail_reason = str((models_res or {}).get("error") or r.get("error") or "思考层同步异常")
        if not a.dry_run:
            async with pool.acquire() as conn:
                if ok:
                    await heartbeat(conn, "insight", str(r.get("skipped") or ""))
                    if insight.enabled(s):
                        await ops_health.record_ok(conn, "insight", detail={"submitted": int(r.get("submitted") or 0), "changed": int(r.get("changed") or 0)})
                elif insight.enabled(s):
                    await ops_health.record_fail(conn, "insight", fail_reason[:400], detail={"changed": int(r.get("changed") or 0), "gave_up": len(r.get("gave_up") or [])})
    except Exception as exc:
        if not a.dry_run and insight.enabled(s):
            try:
                async with pool.acquire() as conn:
                    await ops_health.record_fail(conn, "insight", f"{type(exc).__name__}: {str(exc)[:300]}")
            except Exception:  # noqa: BLE001
                pass
        raise
    finally:
        await nenrin.aclose()
        await pool.close()
    if not ok:
        sys.exit(1)


def alert_key(unit: str, on: date) -> str:
    """单元失败告警的去重 key：同一个单元一天只提醒一次，第二天再失败再提醒。"""
    return f"unit-failed:{unit}:{on.isoformat()}"


def unit_failed_text(unit: str) -> str:
    """单元连着两天失败时给本人的那一句：说清是哪件后台的事、虹夏还没修好，不让他自己去翻日志。"""
    return f"箱庭后台的定时任务 {unit.removesuffix('.service')} 连着两天没跑成，虹夏还没修好。"


async def unit_failed_yesterday(conn: asyncpg.Connection, unit: str, today_: date) -> bool:
    """这个单元昨天是不是也失败过：昨天交给虹夏的那条事件，或者昨天发过的那条提醒（改规则以前只有提醒、没有事件）。"""
    from datetime import timedelta
    y = today_ - timedelta(days=1)
    return bool(await conn.fetchval(
        """SELECT EXISTS(SELECT 1 FROM events WHERE source='ops' AND kind='unit-failed' AND external_id=$1)
               OR EXISTS(SELECT 1 FROM told WHERE key=$2)""",
        f"{unit}-{y.isoformat()}", alert_key(unit, y)))


def _unit_log_tail(unit: str, lines: int = 25) -> str:
    """这个单元最近的日志，给虹夏看的；取不到就空着。定时任务是系统单元（以 hakoniwa-svc 跑），服务账号读得到自己 UID 的那份日志。"""
    import subprocess
    try:
        out = subprocess.run(["journalctl", "-u", unit, "-n", str(lines), "--no-pager", "-o", "cat"],
                             capture_output=True, text=True, timeout=10).stdout
    except (OSError, subprocess.SubprocessError):
        return ""
    return out.strip()[-3000:]


async def alert_unit(a: argparse.Namespace) -> None:
    """systemd 单元失败：记成一条事件交给虹夏（带最近的日志）。本人那边只有连着两天失败才发一句人话
    （同一个单元一天一次，不受每日额度限制）：一次失败多半是抖动或她当天就能修好，不用惊动他。
    连库都查不了时不知道昨天怎样，照发：这种时候多半是整个服务出了事。"""
    await _require_writable_primary(get_settings())
    from .db import create_pool
    from .seal import Sealer
    from . import clock, events
    s = get_settings()
    today_ = clock.today(s.timezone)
    again = True
    try:
        pool = await create_pool(s.dsn, 1, 2)
        try:
            async with pool.acquire() as conn:
                again = await unit_failed_yesterday(conn, a.unit, today_)
                await events.ingest(conn, Sealer(s.seal_key.get_secret_value()), source="ops", kind="unit-failed",
                                    external_id=f"{a.unit}-{today_.isoformat()}", title=f"后台任务失败 · {a.unit}"[:200],
                                    urgency="normal", actor="alert-unit", payload={"unit": a.unit, "log": _unit_log_tail(a.unit)})
        finally:
            await pool.close()
    except Exception as exc:  # noqa: BLE001
        print(f"没交给虹夏：{type(exc).__name__}: {exc}", file=sys.stderr)
    if not again:
        print(json.dumps({"sent": False, "why": "昨天没失败，这次只交给虹夏"}, ensure_ascii=False))
        return
    await tell(argparse.Namespace(key=alert_key(a.unit, today_), text=unit_failed_text(a.unit)))


async def tell(a: argparse.Namespace) -> None:
    """经中台发一条提醒给用户（走爱丽丝等通道）。同一个 key 只发一次。没配中台就退出非零。"""
    from . import loop
    from .db import create_pool
    s = get_settings()
    await _require_writable_primary(s)
    if not s.loop_url or not s.loop_source_key.get_secret_value():
        sys.exit("没配中台（HAKONIWA_LOOP_URL / HAKONIWA_LOOP_SOURCE_KEY），发不了提醒")
    pool = await create_pool(s.dsn, 1, 2)
    client = loop.LoopClient(s)
    try:
        r = await loop.tell_once(pool, client, a.key, a.text)
        print(json.dumps({"sent": r is not None, "card": r}, ensure_ascii=False))
    finally:
        await client.aclose()
        await pool.close()


class _CfgOnly:
    """mail.extract 要的最小「大脑」：只给模型配置，不开管家轮。"""
    transport = None

    def __init__(self, pool, sealer):
        self.pool, self.sealer = pool, sealer

    async def config(self):
        from .brain.llm import load_config
        async with self.pool.acquire() as conn:
            return await load_config(conn, self.sealer)


async def sense_sync_once(a: argparse.Namespace) -> None:
    """跑一轮确定性 life/mail→concerns（不调 LLM、不碰 Heart v1）。"""
    await _require_writable_primary(get_settings())
    from datetime import datetime as _dt
    from zoneinfo import ZoneInfo
    from . import sense_sync
    from .db import create_pool
    from .seal import Sealer
    s = get_settings()
    pool = await create_pool(s.dsn, 1, 4, s.timezone)
    sealer = Sealer(s.seal_key.get_secret_value())
    try:
        now = _dt.now(ZoneInfo(s.timezone))
        out = await sense_sync.sync_once(pool, sealer, now.date(), now, force=True)
        print(json.dumps(out, ensure_ascii=False, default=str))
    finally:
        await pool.close()


async def sense_sync_status(a: argparse.Namespace) -> None:
    from . import sense_sync
    from .db import create_pool
    s = get_settings()
    pool = await create_pool(s.dsn, 1, 2, s.timezone)
    try:
        async with pool.acquire() as conn:
            print(json.dumps(await sense_sync.status(conn), ensure_ascii=False, default=str))
    finally:
        await pool.close()


async def sense_sync_set(a: argparse.Namespace) -> None:
    from . import sense_sync
    from .db import create_pool
    if bool(a.on) == bool(a.off):
        sys.exit("请指定 --on 或 --off")
    s = get_settings()
    pool = await create_pool(s.dsn, 1, 2, s.timezone)
    try:
        async with pool.acquire() as conn:
            await sense_sync.set_enabled(conn, bool(a.on), who="cli")
            print(json.dumps(await sense_sync.status(conn), ensure_ascii=False, default=str))
    finally:
        await pool.close()


async def _run_calendar_sync(pool: Any, sealer: Any) -> tuple[Any, Exception | None]:
    """执行一轮 Google 日历双向同步并更新心跳/ops_health（供 calendar sync 与 mail sync 复用）。"""
    import httpx

    from . import gcal, ops_health
    from .db import heartbeat

    try:
        async with httpx.AsyncClient() as http:
            cal = await gcal.sync(pool, sealer, http)
        # 心跳只说「日历这条管线在跑」：至少一个账号同步成了（或者根本没有要同步的账号）就记。
        # 个别账号没给日历权限这类要用户自己去重新连接的，记在 calendar_sync.last_error 里、设置页照实显示，
        # 不让整条管线算停了（2026-11-15 线上 3 个账号一直没给日历权限，按「有一个失败就不记」心跳永远写不上）。
        per_account = [v for k, v in cal.items() if k != "reminders"]
        if not per_account or any(isinstance(v, dict) for v in per_account):
            async with pool.acquire() as conn:
                await heartbeat(conn, "calendar")
                await ops_health.record_ok(conn, "calendar")
        return cal, None
    except Exception as exc:  # noqa: BLE001 — 日历坏了不吞掉，记故障并退出非零
        print(f"calendar sync failed: {type(exc).__name__}: {exc}", file=sys.stderr)
        err_text = f"{type(exc).__name__}: {str(exc)[:200]}"
        try:
            async with pool.acquire() as conn:
                await ops_health.record_fail(conn, "calendar", err_text)
        except Exception:  # noqa: BLE001
            pass
        return f"失败：{err_text}", exc


async def calendar_sync(a: argparse.Namespace) -> None:
    """独立双向同步 Google 日历、发「日程快开始」提醒并记录 heartbeat.calendar。"""
    del a
    from . import fx, ops_health
    from .db import create_pool
    from .seal import Sealer

    s = get_settings()
    await _require_writable_primary(s)
    pool = await create_pool(s.dsn, 1, 4, s.timezone)
    fx.bind_pool(pool)
    ops_health.bind_pool(pool)
    sealer = Sealer(s.seal_key.get_secret_value())
    try:
        cal, cal_error = await _run_calendar_sync(pool, sealer)
        print(json.dumps({"calendar": cal}, ensure_ascii=False, default=str))
        if cal_error is not None:
            raise cal_error
    finally:
        await pool.close()


async def mail_sync(a: argparse.Namespace) -> None:
    """收一轮信并抽取，默认兼跑日历同步（可用 --no-calendar 仅跑邮箱，兼容 hakoniwa-mail.timer）。

    收信和日历分开跑、各记各的心跳（2026-11-15 审查：日历挂在收信的尾巴上，收信一抛错日历就不跑）：
    - 收信：另一轮在跑（网页上点了立即同步、刚连上邮箱、手动脚本）就返回 busy，这一轮什么都没收，不记成功心跳也不算失败；
      那一轮一直不结束的话，心跳会过期，/health/deep 会看到。
    - 日历：若开启 with_calendar（默认 True）先跑，不看收信成没成、忙不忙、积压多久。有账号同步失败就不记心跳。
    收信抛了错，日历照跑，最后这条命令仍然退出非零（systemd 的 OnFailure 会提醒）。"""
    import httpx

    from . import fx, mail, mailbox, ops_health
    from .db import create_pool, heartbeat
    from .seal import Sealer
    s = get_settings()
    await _require_writable_primary(s)
    with_calendar = bool(getattr(a, "with_calendar", True))
    pool = await create_pool(s.dsn, 1, 4, s.timezone)
    fx.bind_pool(pool)
    ops_health.bind_pool(pool)   # 抽取时调模型，通不通记进故障表
    sealer = Sealer(s.seal_key.get_secret_value())
    try:
        # 日历先跑：几秒就完。收信抽取要逐封调模型，积压时一轮能跑满 600 秒被 systemd 杀掉，排在后面的日历整轮轮不到
        # （2026-12-04 迁回 OCI 后积压四千多封，日历 11 小时没同步）。
        out: dict = {}
        try:
            async with httpx.AsyncClient() as http, pool.acquire() as conn:
                flushed = await mailbox.flush_due_queued(http, conn, sealer)
                if flushed:
                    out["outbox_flushed"] = len(flushed)
        except Exception:  # noqa: BLE001 — 队列兜底失败不阻断日历与收信
            pass
        cal_error: Exception | None = None
        if with_calendar:
            cal, cal_error = await _run_calendar_sync(pool, sealer)
            out["calendar"] = cal
        mail_error: Exception | None = None
        try:
            out.update(await mail.sync_and_extract(pool, sealer, _CfgOnly(pool, sealer)))
            if not out.get("busy"):
                async with pool.acquire() as conn:
                    await heartbeat(conn, "mail")
        except Exception as exc:  # noqa: BLE001 — 记下来，打完结果再抛
            mail_error = exc
            print(f"mail sync failed: {type(exc).__name__}: {exc}", file=sys.stderr)
            out["mail_error"] = f"{type(exc).__name__}: {str(exc)[:200]}"
        print(json.dumps(out, ensure_ascii=False, default=str))
        if mail_error is not None:
            raise mail_error
        if cal_error is not None:
            raise cal_error
    finally:
        await pool.close()


async def watch_once(a: argparse.Namespace) -> None:
    """盯梢一轮：探测登记的服务、到期提醒，经中台发卡（systemd timer 每 10 分钟调）。"""
    from datetime import datetime as _dt
    from zoneinfo import ZoneInfo
    from . import loop
    from .db import create_pool, heartbeat
    from .nenrin import NenrinClient
    s = get_settings()
    await _require_writable_primary(s)
    if not (s.loop_url and s.loop_source_key.get_secret_value()):
        sys.exit("没配中台来源 key（HAKONIWA_LOOP_URL / HAKONIWA_LOOP_SOURCE_KEY），盯梢发不了提醒")
    pool = await create_pool(s.dsn, 1, 4, s.timezone)
    client, nenrin = loop.LoopClient(s), NenrinClient(s)
    try:
        # 盯梢这一步要先问年轮有哪些服务。2026-11-15 线上一天有十几次「年轮连不上：ConnectError」，每次连后面的清扫也一起没跑：
        # 卡住的交付和派活要多等一轮才有人管。现在盯梢没成只记下来，后面的清扫照常跑；这一轮最后仍然算没跑成
        # （不写 watch 心跳、退出码非 0，和以前一样会被发现）。
        watch_error: Exception | None = None
        try:
            from .seal import Sealer as _Sealer
            sent = {"watch": await loop.watch_once(pool, client, nenrin, s, _dt.now(ZoneInfo(s.timezone)).date(),
                                                   sealer=_Sealer(s.seal_key.get_secret_value()))}
        except Exception as exc:  # noqa: BLE001
            watch_error = exc
            print(f"watch failed: {type(exc).__name__}: {exc}", file=sys.stderr)
            sent = {"watch_error": f"{type(exc).__name__}: {str(exc)[:200]}"}
        sub_errors: list[tuple[str, Exception]] = []
        async with pool.acquire() as conn:
            from . import nijika_bridge, ops_health, release_watch, t3_dispatch
            from .seal import Sealer as _Sealer
            try:
                sent["stalled_cleaned"] = await t3_dispatch.sweep_stalled_dispatches(
                    conn, sealer=_Sealer(s.seal_key.get_secret_value()), loop_client=client, bridge=nijika_bridge,
                )
            except Exception as exc:  # noqa: BLE001
                print(f"devloop sweep failed: {type(exc).__name__}: {exc}", file=sys.stderr)
                sent["devloop_error"] = f"{type(exc).__name__}: {str(exc)[:200]}"
                sub_errors.append(("devloop", exc))

            async def _apply_report(payload: dict, _conn=conn) -> dict:
                return await apply_dev_report(_conn, payload, s, loop_client=client, actor="watch:replay")
            try:
                sent["release"] = await release_watch.run_once(conn, _apply_report, dev_report_rejections())
            except Exception as exc:  # noqa: BLE001
                print(f"release watch failed: {type(exc).__name__}: {exc}", file=sys.stderr)
                sent["release_error"] = f"{type(exc).__name__}: {str(exc)[:200]}"
                sub_errors.append(("release", exc))
            try:
                sent["s10_phone_guard"] = await ops_health.probe_s10_phone_guard(conn)
            except Exception as exc:  # noqa: BLE001
                print(f"s10 phone guard probe failed: {type(exc).__name__}: {exc}", file=sys.stderr)
                sent["s10_phone_guard_error"] = f"{type(exc).__name__}: {str(exc)[:200]}"
                sub_errors.append(("s10_phone_guard", exc))
            if sub_errors:
                summary = "；".join(f"{name}: {type(e).__name__}: {str(e)[:120]}" for name, e in sub_errors)
                await ops_health.record_fail(conn, "watch_sub", summary)
            else:
                await ops_health.record_ok(conn, "watch_sub")
            if watch_error is None:
                await heartbeat(conn, "watch")
        print(json.dumps(sent, ensure_ascii=False, default=str))
        if watch_error is not None:
            raise watch_error
        if sub_errors:
            raise sub_errors[0][1]
    finally:
        await client.aclose()
        await nenrin.aclose()
        await pool.close()


async def voice_sync(a: argparse.Namespace) -> None:
    from . import ops_health, voice
    from .db import heartbeat
    from .seal import Sealer
    s = get_settings()
    await _require_writable_primary(s)
    conn = await _conn()
    try:
        out = await voice.sync(conn, Sealer(s.seal_key.get_secret_value()), s, days=a.days, limit=a.limit)
        await heartbeat(conn, "voice",
                        f"done={out['done']} missing={out['missing']} error={out['error']} unreadable={out.get('unreadable', 0)}")
        if out["error"]:
            await ops_health.record_fail(
                conn, "voice",
                f"声纹与转写本轮有 {out['error']} 块出错（done={out['done']}, inflight={out.get('inflight', 0)}, missing={out['missing']}）",
                detail=out,
            )
        else:
            await ops_health.record_ok(conn, "voice", detail=out)
        print(json.dumps(out, ensure_ascii=False))
    finally:
        await conn.close()
    # 录音自动整理已独立至 hakoniwa-review.timer（每 5 分钟），不再寄生在 voice sync 尾部互相卡死。
    # 这一轮有真实错误时退出非零，触发 OnFailure 提醒；在途转写（submitted/inflight）与 unreadable 均不算错误。
    if out["error"]:
        sys.exit(f"声纹与转写：这一轮有 {out['error']} 块录音处理出错（已按指数退避，稍后自动重试）")


async def voice_redecide(a: argparse.Namespace) -> None:
    from . import voice
    from .seal import Sealer
    await _require_writable_primary(get_settings())
    conn = await _conn()
    try:
        print(json.dumps(await voice.redecide(conn, Sealer(get_settings().seal_key.get_secret_value()), a.days), ensure_ascii=False))
    finally:
        await conn.close()


async def voice_regroup(a: argparse.Namespace) -> None:
    from . import voice
    from .seal import Sealer
    await _require_writable_primary(get_settings())
    conn = await _conn()
    try:
        print(json.dumps(await voice.regroup(conn, Sealer(get_settings().seal_key.get_secret_value()), a.days), ensure_ascii=False))
    finally:
        await conn.close()


async def voice_import(a: argparse.Namespace) -> None:
    from pathlib import Path

    from . import voice
    from .seal import Sealer
    await _require_writable_primary(get_settings())
    items = json.loads(Path(a.file).read_text())
    conn = await _conn()
    try:
        print(json.dumps({"imported": await voice.import_seeds(conn, Sealer(get_settings().seal_key.get_secret_value()), items, "cli:voice")}, ensure_ascii=False))
    finally:
        await conn.close()


async def voice_status(a: argparse.Namespace) -> None:
    from . import voice
    conn = await _conn()
    try:
        print(json.dumps(await voice.status(conn), ensure_ascii=False))
    finally:
        await conn.close()


async def gdrive_status(a: argparse.Namespace) -> None:
    from . import gdrive
    conn = await _conn()
    try:
        print(json.dumps(await gdrive.status(conn), ensure_ascii=False))
    finally:
        await conn.close()


async def gdrive_ls(a: argparse.Namespace) -> None:
    """看「饭耳」文件夹里最近几天各有几段录音。只列目录，不下载。"""
    from datetime import datetime, timedelta
    from zoneinfo import ZoneInfo

    import httpx

    from . import gdrive
    from .seal import Sealer
    s = get_settings()
    sealer = Sealer(s.seal_key.get_secret_value())
    today = datetime.now(ZoneInfo(s.timezone or "Asia/Tokyo")).date()
    conn = await _conn()
    try:
        async with httpx.AsyncClient(timeout=httpx.Timeout(30.0, connect=10.0)) as http:
            token = await gdrive.access_token(conn, sealer, http)
            got = await gdrive.list_recordings(http, token, [(today - timedelta(days=i)).isoformat() for i in range(a.days)])
        print(json.dumps({d: {"files": len(v), "mb": round(sum(x["size"] for x in v) / 1e6, 1), "first": v[0]["name"] if v else "", "last": v[-1]["name"] if v else ""}
                          for d, v in got.items()}, ensure_ascii=False, indent=1))
    finally:
        await conn.close()


async def review_backfill_sentences(a: argparse.Namespace) -> None:
    """086 迁移之后跑一次：以前入库的录音块只有压扁的文字，从 fanear_deliveries 里的原始推送补出逐句转写。"""
    from . import fanear, review_hub
    from .seal import Sealer
    s = get_settings()
    if not getattr(a, "dry_run", False):
        await _require_writable_primary(s)
    sealer = Sealer(s.seal_key.get_secret_value())
    conn = await _conn()
    try:
        out = await fanear.backfill_sentences(conn, sealer, dry_run=a.dry_run)
        if not a.dry_run:
            out["archived"] = await review_hub.archive_current_runs(conn, sealer)
        print(json.dumps(out, ensure_ascii=False))
    finally:
        await conn.close()


async def day_page_freeze(a: argparse.Namespace) -> None:
    """手动定稿：补很久以前的日子，或者某一天的材料后来变了要再存一版。平时由服务里的定时循环自己做。"""
    await _require_writable_primary(get_settings())
    from datetime import date as _date, datetime as _dt, timedelta as _td
    from zoneinfo import ZoneInfo
    from . import day_page, daytalk
    from .db import create_pool
    from .nenrin import NenrinClient
    from .seal import Sealer
    s = get_settings()
    now = _dt.now(ZoneInfo(s.timezone))
    last = daytalk.diary_date(now) - _td(days=1)
    if a.date:
        first = last = _date.fromisoformat(a.date)
    elif a.since:
        first, last = _date.fromisoformat(a.since), (_date.fromisoformat(a.until) if a.until else last)
    else:
        first = last
    if (last - first).days > 4000:
        raise SystemExit("一次最多定 4000 天")
    pool = await create_pool(s.dsn, 1, 2, s.timezone)
    nenrin = NenrinClient(s)
    out, failed = [], []
    try:
        async with pool.acquire() as conn:
            day = first
            while day <= last:
                try:
                    out.append(await day_page.freeze(conn, Sealer(s.seal_key.get_secret_value()), s, day, now=now, nenrin=nenrin))
                except Exception as exc:  # noqa: BLE001 — 一天没定成接着定下一天，最后一起报
                    failed.append(f"{day.isoformat()} {type(exc).__name__}: {exc}"[:200])
                day += _td(days=1)
    finally:
        await nenrin.aclose()
        await pool.close()
    print(json.dumps({"days": len(out), "new_versions": sum(1 for o in out if o["changed"]), "failed": failed,
                      "last": out[-5:]}, ensure_ascii=False))
    if failed:
        raise SystemExit(1)


async def day_page_show(a: argparse.Namespace) -> None:
    from datetime import date as _date
    from . import day_page
    from .db import create_pool
    from .seal import Sealer
    s = get_settings()
    pool = await create_pool(s.dsn, 1, 2, s.timezone)
    try:
        async with pool.acquire() as conn:
            got = await day_page.latest(conn, Sealer(s.seal_key.get_secret_value()), _date.fromisoformat(a.date))
    finally:
        await pool.close()
    if got is None:
        print(json.dumps({"date": a.date, "frozen": False}, ensure_ascii=False))
        return
    print(json.dumps({"date": got["date"], "frozen": True, "version": got["version"], "versions": got["versions"], "frozen_at": got["frozen_at"],
                      "counts": got["counts"], "unavailable": sorted((got["page"].get("unavailable") or {}))}, ensure_ascii=False))


async def day_page_techo(a: argparse.Namespace) -> None:
    """按 24h 带钟点底片为某天或某段日子生成/重跑「那一天手账」（过去日子自动重新定稿日页封存）。"""
    await _require_writable_primary(get_settings())
    from datetime import date as _date, datetime as _dt, timedelta as _td
    from zoneinfo import ZoneInfo
    from . import day_techo, daytalk, ops_health
    from .db import create_pool
    from .nenrin import NenrinClient
    from .seal import Sealer
    s = get_settings()
    now = _dt.now(ZoneInfo(s.timezone))
    last = daytalk.diary_date(now) - _td(days=1)
    if a.date:
        first = last = _date.fromisoformat(a.date)
    elif a.since:
        first, last = _date.fromisoformat(a.since), (_date.fromisoformat(a.until) if a.until else last)
    else:
        first = last
    if (last - first).days > 30:
        raise SystemExit("一次最多生成 31 天手账")
    pool = await create_pool(s.dsn, 1, 2, s.timezone)
    ops_health.bind_pool(pool)
    nenrin = NenrinClient(s)
    sealer = Sealer(s.seal_key.get_secret_value())
    out, failed = [], []
    try:
        async with pool.acquire() as conn:
            day = first
            while day <= last:
                try:
                    t = await day_techo.generate_techo(conn, sealer, s, day, now=now, nenrin=nenrin, interactive=True)
                    out.append({"date": day.isoformat(), "chapters": len(t.get("chapters") or []), "lead": t.get("lead") or ""})
                except Exception as exc:  # noqa: BLE001
                    failed.append(f"{day.isoformat()} {type(exc).__name__}: {exc}"[:240])
                day += _td(days=1)
    finally:
        await nenrin.aclose()
        await pool.close()
    print(json.dumps({"days": len(out), "generated": out, "failed": failed}, ensure_ascii=False))
    if failed:
        raise SystemExit(1)


async def review_auto(a: argparse.Namespace) -> None:
    """独立高频复盘自动整理（hakoniwa-review.timer 每 5 分钟调）：切场、精洗、重要场次剖析与晚间导师短评。"""
    await _require_writable_primary(get_settings())
    from datetime import datetime as _dt
    from zoneinfo import ZoneInfo
    from . import ops_health, review_hub
    from .db import create_pool, heartbeat
    from .seal import Sealer
    s = get_settings()
    pool = await create_pool(s.dsn, 1, 2, s.timezone)
    ops_health.bind_pool(pool)   # 调模型，通不通记进故障表
    try:
        async with pool.acquire() as conn:
            out = await review_hub.auto_review_cycle(
                conn,
                Sealer(s.seal_key.get_secret_value()),
                s,
                _dt.now(ZoneInfo(s.timezone)),
                limit=a.limit,
                force_mentor=a.force,
            )
            failed = list(out.get("failed") or []) + list(out.get("analyze_failed") or [])
            note = (
                "busy"
                if out.get("skipped") == "busy"
                else f"cleaned={len(out.get('done') or [])} analyzed={len(out.get('analyzed') or [])} failed={len(failed)}"
            )
            await heartbeat(conn, "review-auto", note)
        print(json.dumps(out, ensure_ascii=False, default=str))
    finally:
        await pool.close()
    if failed:
        sys.exit(f"复盘自动整理：{len(failed)} 场未完成（场次 {failed}）")


async def _review_tidy(*, days: int, limit: int, settle: int) -> dict:
    from datetime import datetime as _dt
    from zoneinfo import ZoneInfo
    from . import ops_health, review_hub
    from .db import create_pool
    from .seal import Sealer
    s = get_settings()
    pool = await create_pool(s.dsn, 1, 2, s.timezone)
    ops_health.bind_pool(pool)   # 调模型：用量和每日上限都要它
    try:
        async with pool.acquire() as conn:
            return await review_hub.tidy_pending_sessions(
                conn, Sealer(s.seal_key.get_secret_value()), s, _dt.now(ZoneInfo(s.timezone)),
                days=days, limit=limit, settle_minutes=settle)
    finally:
        await pool.close()


async def review_tidy(a: argparse.Namespace) -> None:
    """最近几天还没清洗、或清洗了还没整理成能读文字的录音场次，补上（平时每小时取完新录音后自动跑；这条是手动补）。"""
    await _require_writable_primary(get_settings())
    print(json.dumps(await _review_tidy(days=a.days, limit=a.limit, settle=a.settle), ensure_ascii=False, default=str))


async def blobs_backfill_cmd(a: argparse.Namespace) -> None:
    from . import blobstore
    from .seal import Sealer
    s = get_settings()
    sealer = Sealer(s.seal_key.get_secret_value())
    tables = list(blobstore.BACKFILL_SPECS) if a.table == "all" else [a.table]
    conn = await _conn()
    try:
        out = {}
        for t in tables:
            out[t] = await blobstore.backfill_table(conn, sealer, t, blob_dir=s.blob_dir)
    finally:
        await conn.close()
    print(json.dumps(out, ensure_ascii=False, indent=2))


async def chat_timing_cmd(a: argparse.Namespace) -> None:
    from . import chat_timing
    conn = await _conn()
    try:
        report = await chat_timing.summarize_chat_timing(conn, days=a.days)
    finally:
        await conn.close()
    if a.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        print(chat_timing.format_chat_timing(report))


async def evolve_signals_cmd(a: argparse.Namespace) -> None:
    """导出 since 之后的自进化增量信号包（设计约定/标记/卡片/慢回合/故障/虹夏经验）。"""
    from datetime import datetime as _dt, timedelta as _td, timezone as _tz
    from zoneinfo import ZoneInfo
    from . import feedback
    from .seal import Sealer
    s = get_settings()
    sealer = Sealer(s.seal_key.get_secret_value())
    tz = ZoneInfo(s.timezone)
    now = _dt.now(_tz.utc)
    since = None
    if getattr(a, "since", None):
        raw = str(a.since).strip()
        if raw.endswith("Z"):
            raw = raw[:-1] + "+00:00"
        since = _dt.fromisoformat(raw)
    elif getattr(a, "hours", None):
        since = now - _td(hours=max(1, int(a.hours)))
    jobs_on = {
        "loop": bool(s.loop_url),
        "watch": bool(s.loop_url) and bool(s.loop_source_key.get_secret_value()),
        "nenrin": bool(s.nenrin_key.get_secret_value()),
    }
    conn = await _conn()
    try:
        report = await feedback.evolve_signals(conn, sealer, now, tz, since=since, jobs_on=jobs_on)
    finally:
        await conn.close()
    print(json.dumps(report, ensure_ascii=False, indent=2))


async def heartbeat_cmd(a: argparse.Namespace) -> None:
    """记一次心跳。给 shell 写的周期任务用（deploy/backup.sh、deploy/restore-drill.sh 成功后调）；名字只收登记表里有的。"""
    await _require_writable_primary(get_settings())
    from .db import heartbeat
    conn = await _conn()
    try:
        await heartbeat(conn, a.name, a.note)
    finally:
        await conn.close()


async def relink_events(a: argparse.Namespace) -> None:
    """给已有的经历按「一起的人」补 event_people 关联（迁移 029 之后跑一次）。"""
    from . import domains
    conn = await _conn()
    try:
        print(json.dumps({"linked": await domains.relink_all_events(conn)}))
    finally:
        await conn.close()


async def butler_run(a: argparse.Namespace) -> None:
    """在命令行跑一轮管家任务（跑完才返回），打印状态、步数、token 和回复开头。定时任务的「本期已跑」记号不受影响。"""
    await _require_writable_primary(get_settings())
    from datetime import datetime as _dt
    from zoneinfo import ZoneInfo
    from . import live, loop
    from .chat_bridge_runtime import Brain
    from .db import create_pool
    from .nenrin import NenrinClient
    from .seal import Sealer
    s = get_settings()
    tz = ZoneInfo(s.timezone)
    pool = await create_pool(s.dsn, 1, 4, s.timezone)
    nenrin = NenrinClient(s)
    lp = loop.LoopClient(s) if s.loop_url and s.loop_channel_key.get_secret_value() else None
    brain = Brain(pool, Sealer(s.seal_key.get_secret_value()), nenrin, lp, s, lambda: _dt.now(tz).date(), lambda: _dt.now(tz))
    brain.live = live.Live(s)
    try:
        run_id = await brain.run(a.job, "cli", a.text or "", depth=a.depth)
        r = await brain.result(run_id) or {}
        out = {k: r.get(k) for k in ("id", "job", "status", "steps", "tokens_in", "tokens_out", "model", "error")}
        out["answer"] = (r.get("answer") or "")[:400]
        out["items"] = [{"mode": i.get("mode"), "title": i.get("title")} for i in (r.get("items") or [])]
        print(json.dumps(out, ensure_ascii=False, indent=1))
    finally:
        await nenrin.aclose()
        if lp:
            await lp.aclose()
        await pool.close()
    if (r or {}).get("status") != "done":
        sys.exit(1)


async def butler_evals(a: argparse.Namespace) -> None:
    """导出评估集（JSONL 到标准输出，脱密）：每轮的任务原话、调过的工具、提了什么、用户怎么定的、最后回复。"""
    from . import confirm_cards as items
    from .seal import Sealer
    s = get_settings()
    conn = await _conn()
    try:
        for row in await items.evals(conn, Sealer(s.seal_key.get_secret_value()), days=a.days):
            print(json.dumps(row, ensure_ascii=False))
    finally:
        await conn.close()


async def backfill_scan(a: argparse.Namespace) -> None:
    """读一个来源的文件进暂存表（不碰业务表），打印统计。--dry-run 只扫不存。"""
    if not getattr(a, "dry_run", False):
        await _require_writable_primary(get_settings())
    from pathlib import Path
    from . import backfill
    from .seal import Sealer
    docs = backfill.SCANNERS[a.source](Path(a.path).expanduser())
    print(json.dumps(backfill.summarize(docs), ensure_ascii=False))
    if a.dry_run:
        for d in docs:
            if d.kind != "note" or a.verbose:
                print(f"{d.kind:7s} {d.on_date} {d.meta.get('date_from', ''):20s} {len(d.body):6d} {d.ref}")
        return
    s = get_settings()
    conn = await _conn()
    try:
        print(json.dumps(await backfill.stage(conn, Sealer(s.seal_key.get_secret_value()), docs, prune=a.prune), ensure_ascii=False))
    finally:
        await conn.close()


async def backfill_apply(a: argparse.Namespace) -> None:
    """直写日记、随笔、摘抄；再（除非 --no-extract）调日常模型逐篇抽人、经历、结论。"""
    from . import backfill
    from .brain import llm as butler_llm
    from .seal import Sealer
    s = get_settings()
    await _require_writable_primary(s)
    sealer = Sealer(s.seal_key.get_secret_value())
    conn = await _conn()
    try:
        out: dict = {"direct": await backfill.apply_direct(conn, sealer, a.source, "cli:backfill")}
        if not a.no_extract:
            cfg = await butler_llm.load_config(conn, sealer)
            if not (cfg.base_url and cfg.api_key and cfg.model(False)):
                sys.exit("管家的模型网关还没配好（地址、key、日常模型），先在设置页填好")
            client = butler_llm.LLM(cfg, purpose="backfill.extract")
            model = a.model or cfg.model(False)

            async def ask(system: str, user: str) -> tuple[str, int, int]:
                r = await client.chat(model, system, [{"role": "user", "content": user}], [], max_tokens=4096)
                return r.text, r.tokens_in, r.tokens_out
            try:
                out["extract"] = await backfill.extract(conn, sealer, ask, a.source, "cli:backfill", limit=a.limit, retry_failed=a.retry_failed)
                out["extract"]["model"] = model
            finally:
                await client.aclose()
        print(json.dumps(out, ensure_ascii=False))
    finally:
        await conn.close()


async def backfill_understand(a: argparse.Namespace) -> None:
    """让深思模型通读回填来的旧日记，给虹夏提几条对用户的理解（只是提议，用户确认前不当事实用）。只打印条数和编号，不打印内容。"""
    await _require_writable_primary(get_settings())
    from datetime import datetime
    from zoneinfo import ZoneInfo

    from . import backfill
    from .brain import llm as butler_llm
    from .seal import Sealer
    s = get_settings()
    sealer = Sealer(s.seal_key.get_secret_value())
    conn = await _conn()
    try:
        cfg = await butler_llm.load_config(conn, sealer)
        if not (cfg.base_url and cfg.api_key and cfg.model(True)):
            sys.exit("管家的模型网关还没配好（地址、key、模型），先在设置页填好")
        client = butler_llm.LLM(cfg, purpose="backfill.understand")
        model = a.model or cfg.model(True)

        async def ask(system: str, user: str) -> tuple[str, int, int]:
            r = await client.chat(model, system, [{"role": "user", "content": user}], [], max_tokens=8192)
            return r.text, r.tokens_in, r.tokens_out
        try:
            out = await backfill.understand(conn, sealer, ask, datetime.now(ZoneInfo(a.tz)).date(), limit=a.limit, budget=a.budget)
            out["model"] = model
        finally:
            await client.aclose()
        print(json.dumps(out, ensure_ascii=False))
    finally:
        await conn.close()


async def backfill_undo(a: argparse.Namespace) -> None:
    from . import backfill
    await _require_writable_primary(get_settings())
    conn = await _conn()
    try:
        print(json.dumps(await backfill.undo(conn, a.source, purge=a.purge, only_extract=a.only_extract), ensure_ascii=False))
    finally:
        await conn.close()


async def backfill_status(a: argparse.Namespace) -> None:
    from . import backfill
    conn = await _conn()
    try:
        print(json.dumps(await backfill.status(conn), ensure_ascii=False, indent=1))
    finally:
        await conn.close()


async def wechat_cmd(a: argparse.Namespace) -> None:
    from . import wechat_archive
    from .seal import Sealer
    s = get_settings()
    sealer = Sealer(s.seal_key.get_secret_value())
    conn = await _conn()
    try:
        if a.wc_op == "import":
            out = await wechat_archive.cli_import(conn, sealer, a.path, batch=a.batch, dry_run=a.dry_run, tz=a.tz)
        elif a.wc_op == "list":
            out = await wechat_archive.cli_list(conn, sealer, limit=a.limit)
        elif a.wc_op == "undo":
            out = await wechat_archive.cli_undo(conn, batch=a.batch, talker_id=a.talker)
        elif a.wc_op == "reindex":
            out = await wechat_archive.cli_reindex(conn, sealer, batch=a.batch)
        else:
            raise ValueError(f"未知 wechat 操作：{a.wc_op}")
        print(json.dumps(out, ensure_ascii=False, indent=1))
    finally:
        await conn.close()


async def events_route(a: argparse.Namespace) -> None:
    """跑一遍事件调度（平时服务进程里的调度器自己醒；这里给手动补跑和排错）。"""
    from . import events, growth, mail_threads, plain_chat, streams
    from .db import create_pool
    from .nenrin import NenrinClient
    from .seal import Sealer
    events.set_jimoty_deliver_hooks(chat_poster=plain_chat.post_from_her, reach_logger=growth.log_reach, resource_emitter=lambda c: streams.publish_space_event("resource_changed", {"collection": c}), thread_syncer=mail_threads.sync_threads)
    s = get_settings()
    await _require_writable_primary(s)
    pool = await create_pool(s.dsn, 1, 4, s.timezone)
    nenrin = NenrinClient(s) if s.nenrin_key.get_secret_value() else None
    try:
        env = events.Env(pool, Sealer(s.seal_key.get_secret_value()), s, nenrin, None, None)
        out = {"pull": await events.pull_nenrin(env)} if (nenrin and a.pull) else {}
        out["route"] = await events.route_pending(env, limit=a.limit)
        print(json.dumps(out, ensure_ascii=False))
    finally:
        if nenrin:
            await nenrin.aclose()
        await pool.close()


async def events_list(a: argparse.Namespace) -> None:
    from . import events
    from .seal import Sealer
    s = get_settings()
    conn = await _conn()
    try:
        if a.sources:
            print(json.dumps(await events.sources(conn), ensure_ascii=False, default=str))
        else:
            print(json.dumps(await events.recent(conn, Sealer(s.seal_key.get_secret_value()), can_sealed=True, source=a.source, status=a.status, limit=a.limit), ensure_ascii=False, default=str))
    finally:
        await conn.close()


async def push_vapid(a: argparse.Namespace) -> None:
    """生成一对 VAPID 密钥，打印成 .env 里的两行（私钥只打这一次，自己收好）。"""
    from . import notify
    k = notify.generate_vapid()
    print(f"HAKONIWA_VAPID_PRIVATE_KEY={k['private']}\nHAKONIWA_VAPID_PUBLIC_KEY={k['public']}")


async def life_backfill_cmd(a: argparse.Namespace) -> None:
    from . import life_state
    from .db import create_pool
    from .seal import Sealer
    s = get_settings()
    pool = await create_pool(s.dsn, 1, 2, s.timezone)
    try:
        out = await life_state.backfill_recent(pool, Sealer(s.seal_key.get_secret_value()), days=a.days, tz_id=s.timezone or "Asia/Tokyo")
        print(json.dumps(out, ensure_ascii=False))
    finally:
        await pool.close()


async def epoch_show(a: argparse.Namespace) -> None:
    """查看当前数据库持久化的主节点代际号（cluster_epoch）。"""
    del a
    from . import cluster_epoch
    conn = await _conn()
    try:
        print(json.dumps(await cluster_epoch.current_epoch(conn), ensure_ascii=False))
    finally:
        await conn.close()


async def epoch_advance(a: argparse.Namespace) -> None:
    """原子推进主节点代际号（防双主误切）：切主脚本可直接调用。"""
    from . import cluster_epoch
    conn = await _conn()
    try:
        out = await cluster_epoch.advance_epoch(conn, a.owner, expected_epoch=a.expected)
        print(json.dumps(out, ensure_ascii=False))
    except cluster_epoch.EpochConflictError as exc:
        print(json.dumps({"error": "epoch_conflict", "expected": exc.expected, "actual": exc.actual, "owner_node": exc.owner_node, "detail": str(exc)}, ensure_ascii=False), file=sys.stderr)
        raise SystemExit(2) from exc
    except (ValueError, cluster_epoch.EpochError) as exc:
        print(json.dumps({"error": "epoch_error", "detail": str(exc)}, ensure_ascii=False), file=sys.stderr)
        raise SystemExit(1) from exc
    finally:
        await conn.close()


async def proactivity_report_cmd(a: argparse.Namespace) -> None:
    """只读查看按来源分组的主动触达放行/拦截分布、2h/12h 真实接话率与低接话率告警。"""
    from . import proactivity_metrics
    conn = await _conn()
    try:
        report = await proactivity_metrics.build_proactivity_report(conn, days=a.days)
    finally:
        await conn.close()
    if a.json:
        print(json.dumps(report, ensure_ascii=False))
    else:
        print(proactivity_metrics.format_proactivity_report_text(report))


async def profile_show_cmd(a: argparse.Namespace) -> None:
    """只读查看分层 Core Profile 摘要（私人事实/偏好层 + 虹夏只读主观态层）。"""
    from . import core_profile
    from .seal import Sealer
    sealer = Sealer(get_settings().seal_key.get_secret_value())
    conn = await _conn()
    try:
        profile = await core_profile.build_core_profile(
            conn,
            sealer,
            include_subjective=not bool(getattr(a, "no_subjective", False)),
        )
    finally:
        await conn.close()
    if a.json:
        print(json.dumps(profile, ensure_ascii=False))
    else:
        print(core_profile.format_core_profile_text(profile))


async def push_test(a: argparse.Namespace) -> None:
    from . import notify
    from .db import create_pool
    s = get_settings()
    await _require_writable_primary(s)
    pool = await create_pool(s.dsn, 1, 2, s.timezone)
    try:
        print(json.dumps(await notify.push(pool, s, template="test", tag="cli-test"), ensure_ascii=False))
    finally:
        await pool.close()



class _ConfigChoices:
    """argparse 的 choices。建解析器时不读配置；解析到这个参数、或打印这条命令的帮助时才读。
    读失败就当没有可选项，migrate / heartbeat 这些用不到机器清单的子命令照常起来。"""

    def __init__(self, load):
        self._load = load

    def _values(self) -> list[str]:
        try:
            return [str(item) for item in self._load()]
        except Exception:
            return []

    def __contains__(self, item: object) -> bool:
        return str(item) in self._values()

    def __iter__(self):
        return iter(self._values())

    def __len__(self) -> int:
        return len(self._values())


def main() -> None:
    from . import inventory, machine_metrics
    p = argparse.ArgumentParser(prog="hakoniwa")
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("migrate").set_defaults(fn=lambda a: migrate(get_settings().dsn))
    ep = sub.add_parser("epoch", help="持久化主节点代际号（primary_epoch）查看与切主推进").add_subparsers(dest="epc", required=True)
    ep.add_parser("show", help="查看当前主节点代际号与 owner_node").set_defaults(fn=epoch_show)
    x = ep.add_parser("advance", help="原子递增主节点代际号并切换 owner_node（支持 --expected CAS 防错切）")
    x.add_argument("--owner", required=True, help="新主节点标识（如 macstudio / oci）")
    x.add_argument("--expected", type=int, default=None, help="期望的当前 epoch（不匹配则拒绝推进并退出码 2）")
    x.set_defaults(fn=epoch_advance)
    k = sub.add_parser("key").add_subparsers(dest="kc", required=True)
    x = k.add_parser("create"); x.add_argument("name"); x.add_argument("--scopes", default="read"); x.add_argument("--note"); x.set_defaults(fn=key_create)
    x = k.add_parser("grant", help="给一把已有的钥匙加上一个作用域，不替换其余的")
    x.add_argument("name"); x.add_argument("--scope", required=True); x.set_defaults(fn=key_grant)
    k.add_parser("list").set_defaults(fn=key_list)
    x = k.add_parser("revoke"); x.add_argument("name"); x.set_defaults(fn=key_revoke)
    vw = sub.add_parser("viewer", help="只读旁观登录（能看线上页面，不能改）").add_subparsers(dest="vc", required=True)
    x = vw.add_parser("create"); x.add_argument("name"); x.add_argument("--days", type=int, default=30); x.set_defaults(fn=viewer_create)
    x = vw.add_parser("revoke"); x.add_argument("name"); x.set_defaults(fn=viewer_revoke)
    sub.add_parser("import-state").set_defaults(fn=import_state)
    inv = sub.add_parser("inventory", help="采集各台机器上实际在跑的东西").add_subparsers(dest="ic", required=True)
    x = inv.add_parser("collect"); x.add_argument("sources", nargs="+", choices=_ConfigChoices(lambda: inventory.SOURCES))
    x.add_argument("--local", action="append", help="在本机直接跑的来源（其余走 ssh）"); x.add_argument("--ingest", action="store_true", help="直接写库")
    x.set_defaults(fn=inventory_collect)
    inv.add_parser("ingest", help="从标准输入读 collect 打出的 JSON 写库").set_defaults(fn=inventory_ingest)
    rc = sub.add_parser("resources", help="个人统一资源目录查询、镜像同步与自动发现").add_subparsers(dest="rcmd", required=True)
    x = rc.add_parser("list", help="列出个人资源目录"); x.add_argument("--category", default=""); x.add_argument("--status", default="active"); x.add_argument("--query", default=""); x.add_argument("--include-retired", action="store_true"); x.set_defaults(fn=resources_list)
    x = rc.add_parser("sync-index", help="从真源重新生成本机 ~/.config/hakoniwa/resources-index.md 镜像"); x.add_argument("--output", default=""); x.set_defaults(fn=resources_sync_index)
    x = rc.add_parser("discover", help="对照 inventory 发现尚未登记的新配置与域名"); x.add_argument("--save-pending", action="store_true"); x.set_defaults(fn=resources_discover)
    mm = sub.add_parser("machine", help="采集各台机器实时负载（CPU / 内存 / GPU / 显存）").add_subparsers(dest="mmc", required=True)
    x = mm.add_parser("collect"); x.add_argument("sources", nargs="+", choices=_ConfigChoices(lambda: machine_metrics.MACHINE_SOURCES))
    x.add_argument("--local", action="append", help="在本机直接跑的机器标识"); x.add_argument("--ingest", action="store_true", help="直接写库")
    x.set_defaults(fn=machine_collect)
    mm.add_parser("ingest", help="从标准输入读 machine collect 打出的 JSON 写库").set_defaults(fn=machine_ingest)
    qt = sub.add_parser("quota", help="采各家额度（Grok、Colab、填了 key 的模型 API 余额）").add_subparsers(dest="qc", required=True)
    x = qt.add_parser("collect"); x.add_argument("sources", nargs="+", choices=["grok", "colab", "api"])
    x.add_argument("--ingest", action="store_true", help="直接写库")
    x.set_defaults(fn=quota_collect)
    qt.add_parser("ingest", help="从标准输入读 quota collect 打出的 JSON 写库").set_defaults(fn=quota_ingest)
    x = qt.add_parser("retire-stale", help="已退役的自动额度（来源采集成功却不再报、且一天没新数）标成不再跟踪；改前存 row_history")
    x.add_argument("--days", type=int, default=None, help="再加：自动采的、N 天没新数的也归档（默认不开）")
    x.add_argument("--dry-run", action="store_true"); x.add_argument("--rollback", action="store_true", help="把之前归档的放回去")
    x.set_defaults(fn=quota_retire_stale)
    x = sub.add_parser("hand-report", help="能力表里的手交回报告（标准输入），挂到那件派活上")
    x.add_argument("event_id", help="派活时的事件编号（dispatch-…）"); x.add_argument("--hand"); x.add_argument("--mode"); x.set_defaults(fn=hand_report)
    sub.add_parser("mercari-finance-upsert", help="煤炉财务同步写库（标准输入 JSON，经提交闸门调用）").set_defaults(fn=mercari_finance_upsert)
    x = sub.add_parser("colab-compute", help="colab 的 compute 派活：开机、干活、关机、交报告（中台的接单脚本调）")
    x.add_argument("--context", required=True, help="中台给的资料文件 context.json")
    x.add_argument("--dry-run", action="store_true", help="只做开机前的检查，不开机、不花算力"); x.set_defaults(fn=colab_compute)
    x = sub.add_parser("dev-report", help="独立副本写代码/发布脚本回传交付单或上线/撤回结果（JSON 标准输入）")
    x.add_argument("--file", help="从 JSON 文件读取而非标准输入")
    x.add_argument("--flush-queued", action="store_true", help="顺带冲刷因 Mac 离线排队的待执行操作")
    x.set_defaults(fn=dev_report)
    x = sub.add_parser("review-report", help="独立审查通道交回审查/定向复核结论（JSON 标准输入）")
    x.add_argument("--file", help="从 JSON 文件读取而非标准输入")
    x.set_defaults(fn=review_report)
    hd = sub.add_parser("hands", help="能力表（各台机器上的执行手连通性与认证诊断）").add_subparsers(dest="hc", required=True)
    x = hd.add_parser("check", help="探测每只手的 host 连通性、中台路由与认证状态，输出脱敏 JSON 诊断")
    x.add_argument("--local-only", action="store_true", help="只探测本机与库表定义，不经 SSH 访问远端机器")
    x.add_argument("--compact", action="store_true", help="单行紧凑 JSON 输出")
    x.set_defaults(fn=hands_check)
    x = sub.add_parser("invite"); x.add_argument("--minutes", type=int, default=15, help="有效分钟数，最多 1440"); x.set_defaults(fn=invite)
    vo = sub.add_parser("voice", help="声纹：滤掉不是人声的、认出本人、把别人的声音归成一个个等用户认").add_subparsers(dest="vc", required=True)
    x = vo.add_parser("sync", help="处理最近几天还没处理的饭耳录音块（hakoniwa-voice.timer 调）")
    x.add_argument("--days", type=int, default=3); x.add_argument("--limit", type=int, default=24); x.set_defaults(fn=voice_sync)
    x = vo.add_parser("redecide", help="声纹库或阈值变了以后，按库里的向量重新判一遍（不用音频）"); x.add_argument("--days", type=int, default=30); x.set_defaults(fn=voice_redecide)
    x = vo.add_parser("regroup", help="谁都不像的声音跨录音块并成新声音，等用户在确认页上认（同步完会自动跑）"); x.add_argument("--days", type=int, default=14); x.set_defaults(fn=voice_regroup)
    x = vo.add_parser("import-seeds", help="把用户确认过的声音存进声纹库（JSON 文件）"); x.add_argument("file"); x.set_defaults(fn=voice_import)
    vo.add_parser("status").set_defaults(fn=voice_status)
    gd = sub.add_parser("gdrive", help="谷歌网盘（只读，给声纹取录音）").add_subparsers(dest="gc", required=True)
    gd.add_parser("status", help="连没连、连的是哪个账号").set_defaults(fn=gdrive_status)
    x = gd.add_parser("ls", help="列出「饭耳」文件夹里最近几天的录音：每天几段、多大；不下载内容")
    x.add_argument("--days", type=int, default=7); x.set_defaults(fn=gdrive_ls)
    dp = sub.add_parser("day-page", help="日页：把过去的一天定稿成不再重算的记录").add_subparsers(dest="dc", required=True)
    x = dp.add_parser("freeze", help="给一天或一段日子定稿；内容和上一版一样的不出新版。可重复跑")
    x.add_argument("--date", help="YYYY-MM-DD，只定这一天"); x.add_argument("--since", help="YYYY-MM-DD，从这天起"); x.add_argument("--until", help="YYYY-MM-DD，到这天止（默认昨天）")
    x.set_defaults(fn=day_page_freeze)
    x = dp.add_parser("show", help="看一天的日页有几版、每一块几条；不打印内容")
    x.add_argument("--date", required=True); x.set_defaults(fn=day_page_show)
    x = dp.add_parser("techo", help="按 24h 带钟点底片为某天或一段日子生成/重跑那一天手账")
    x.add_argument("--date", help="YYYY-MM-DD，只跑这一天"); x.add_argument("--since", help="YYYY-MM-DD，从这天起"); x.add_argument("--until", help="YYYY-MM-DD，到这天止")
    x.set_defaults(fn=day_page_techo)
    rv = sub.add_parser("review", help="复盘").add_subparsers(dest="rc", required=True)
    x = rv.add_parser("auto", help="自动切场、精洗与复盘剖析最近 2 天已沉淀录音（晚间顺带刷新导师短评；hakoniwa-review.timer 每 5 分钟调）")
    x.add_argument("--limit", type=int, default=1)
    x.add_argument("--force", action="store_true", help="请求今日导师短评；新鲜缓存直接复用")
    x.set_defaults(fn=review_auto)
    x = rv.add_parser("tidy", help="把最近几天录完的场次洗掉旁音、整理成能读的文字（已经整理过的跳过）；可重复跑")
    x.add_argument("--days", type=int, default=2); x.add_argument("--limit", type=int, default=6)
    x.add_argument("--settle", type=int, default=20, help="录完不到这么多分钟的先不动")
    x.set_defaults(fn=review_tidy)
    x = rv.add_parser("backfill-sentences", help="从存下的饭耳原始推送把逐句转写补进 recording_sentences，并给现存的模型清洗/剖析留档；可重复跑")
    x.add_argument("--dry-run", action="store_true", help="只数不写")
    x.set_defaults(fn=review_backfill_sentences)
    ins = sub.add_parser("insight", help="思考层（Hindsight）").add_subparsers(dest="nc", required=True)
    x = ins.add_parser("sync", help="同步变了的文档，补建或重写落后的常驻洞察")
    x.add_argument("--limit", type=int, default=120, help="这一轮最多存几篇（每篇调一次模型）"); x.add_argument("--dry-run", action="store_true", help="只算不存")
    x.add_argument("--no-models", action="store_true", help="不碰常驻洞察"); x.set_defaults(fn=insight_sync)
    x = ins.add_parser("propose", help="从常驻洞察里挑候选，写成待用户确认的理解（同步时每天自动跑一次）"); x.add_argument("--force", action="store_true", help="今天跑过也再跑")
    x.add_argument("--limit", type=int, default=3); x.set_defaults(fn=insight_propose)
    bf = sub.add_parser("backfill", help="历史回填：Obsidian、OneNote、Flomo、ChatGPT 这类旧材料").add_subparsers(dest="bc", required=True)
    x = bf.add_parser("scan", help="读文件进暂存表（不碰业务表）"); x.add_argument("source", choices=["obsidian", "onenote", "flomo"]); x.add_argument("path")
    x.add_argument("--dry-run", action="store_true", help="只扫描打印，不存"); x.add_argument("-v", "--verbose", action="store_true")
    x.add_argument("--prune", action="store_true", help="这次没扫到的材料连同它直写的行一起删掉（用户改过的留着）"); x.set_defaults(fn=backfill_scan)
    x = bf.add_parser("apply", help="直写日记、随笔、摘抄，再调模型抽人、经历、结论"); x.add_argument("source")
    x.add_argument("--no-extract", action="store_true", help="只直写，不调模型"); x.add_argument("--limit", type=int, default=50, help="这一轮最多抽几篇")
    x.add_argument("--retry-failed", action="store_true", help="上次抽失败的也重试"); x.add_argument("--model", help="指定模型，默认用管家的日常模型"); x.set_defaults(fn=backfill_apply)
    x = bf.add_parser("undo", help="按来源整批删掉回填写出去的行（用户改过的留着）"); x.add_argument("source")
    x.add_argument("--purge", action="store_true", help="连暂存表里这个来源的材料也删掉")
    x.add_argument("--only-extract", action="store_true", help="只撤模型抽出来的人、经历、结论，日记和摘抄不动"); x.set_defaults(fn=backfill_undo)
    bf.add_parser("status", help="每个来源回填到哪了").set_defaults(fn=backfill_status)
    x = bf.add_parser("understand", help="通读回填来的旧日记，给虹夏提几条对用户的理解（提议，等用户确认）"); x.add_argument("--limit", type=int, default=8, help="这一轮最多提几条")
    x.add_argument("--model", help="指定模型，默认用管家的深思模型"); x.add_argument("--budget", type=int, default=120_000, help="一次喂给模型多少字，超过就按时间分段")
    x.add_argument("--tz", default="Asia/Tokyo"); x.set_defaults(fn=backfill_understand)
    ss = sub.add_parser("sense-sync", help="生活感知→关注同步（独立于 Heart v1，不调 LLM）").add_subparsers(dest="ssc", required=True)
    ss.add_parser("once", help="跑一轮 life/mail 同步").set_defaults(fn=sense_sync_once)
    ss.add_parser("status", help="看启停、最近成功与来源计数").set_defaults(fn=sense_sync_status)
    x = ss.add_parser("set"); x.add_argument("--on", dest="on", action="store_true"); x.add_argument("--off", dest="off", action="store_true"); x.set_defaults(fn=sense_sync_set)
    x = sub.add_parser("life-backfill", help="按时间正序影子回填统一生活态（零通知、零唤醒副作用）")
    x.add_argument("--days", type=int, default=28); x.set_defaults(fn=life_backfill_cmd)
    cal = sub.add_parser("calendar", help="日历").add_subparsers(dest="cc", required=True)
    cal.add_parser("sync", help="双向同步 Google 日历并发日程开始前提醒").set_defaults(fn=calendar_sync)
    ml = sub.add_parser("mail", help="邮箱").add_subparsers(dest="mc", required=True)
    ms = ml.add_parser("sync", help="收一轮信并抽取（默认兼跑日历同步，可传 --no-calendar 仅跑邮箱）")
    ms.add_argument("--with-calendar", dest="with_calendar", action="store_true", default=True, help="同步邮箱前同时跑一轮日历同步（默认兼容行为）")
    ms.add_argument("--no-calendar", dest="with_calendar", action="store_false", help="仅跑发件箱兜底与收信抽取，不再兼跑日历同步")
    ms.set_defaults(fn=mail_sync)
    wt = sub.add_parser("watch", help="盯梢").add_subparsers(dest="wc", required=True)
    wt.add_parser("once", help="盯梢一轮（timer 每 10 分钟调）").set_defaults(fn=watch_once)
    from . import jobs_registry
    x = sub.add_parser("heartbeat", help="记一次心跳：shell 写的周期任务（备份、恢复演练）成功后调，/health/deep 看它判断任务停没停")
    x.add_argument("name", choices=sorted(jobs_registry.HEARTBEATS)); x.add_argument("--note", default=""); x.set_defaults(fn=heartbeat_cmd)
    x = sub.add_parser("chat-timing", help="统计近 N 天虹夏对话耗时分桶、首条进度、首字可见、模型来回与工具耗时")
    x.add_argument("--days", type=int, default=7); x.add_argument("--json", action="store_true"); x.set_defaults(fn=chat_timing_cmd)
    x = sub.add_parser("proactivity-report", help="按来源分组统计主动触达拦截分布、2h/12h 真实用户接话率与低接话率告警")
    x.add_argument("--days", type=int, default=14); x.add_argument("--json", action="store_true"); x.set_defaults(fn=proactivity_report_cmd)
    pf = sub.add_parser("profile", help="分层 Core Profile 摘要视图（真源分层不变）").add_subparsers(dest="pfc", required=True)
    x = pf.add_parser("show", help="只读查看私人事实/偏好层与虹夏只读主观态层")
    x.add_argument("--json", action="store_true", help="输出 JSON 格式")
    x.add_argument("--no-subjective", action="store_true", help="不包含虹夏主观态层")
    x.set_defaults(fn=profile_show_cmd)
    x = sub.add_parser("evolve-signals", help="导出上次之后新增的自进化增量信号包（设计约定/标记/慢回合/故障/虹夏经验）")
    x.add_argument("--since", default="", help="ISO8601 起始时间戳；缺省看最近 --hours 小时")
    x.add_argument("--hours", type=int, default=24, help="无 --since 时的回溯小时数")
    x.add_argument("--json", action="store_true", help="输出 JSON（默认即为 JSON）")
    x.set_defaults(fn=evolve_signals_cmd)
    bl = sub.add_parser("blobs", help="加密大对象磁盘存储回填与核对（阶段 4.3）").add_subparsers(dest="blc", required=True)
    x = bl.add_parser("backfill", help="逐行把旧 bytea 列加密落盘并写入 blob_key（不清空原列，可断点续跑）")
    x.add_argument("--table", default="all", help="all 或指定表名"); x.set_defaults(fn=blobs_backfill_cmd)
    sub.add_parser("relink-events", help="给已有的经历补「一起的人」关联（迁移 029 之后跑一次）").set_defaults(fn=relink_events)
    x = sub.add_parser("tell", help="经中台发一条提醒（同一个 key 只发一次）"); x.add_argument("key"); x.add_argument("text"); x.set_defaults(fn=tell)
    x = sub.add_parser("alert-unit", help="systemd 单元失败时由 OnFailure 调：交给虹夏查，并给本人发一句提醒，一天一次"); x.add_argument("unit")
    x.set_defaults(fn=alert_unit)
    ev = sub.add_parser("events", help="事件进料口").add_subparsers(dest="evc", required=True)
    x = ev.add_parser("route", help="跑一遍调度（可先拉一次年轮变更）"); x.add_argument("--pull", action="store_true"); x.add_argument("--limit", type=int, default=200); x.set_defaults(fn=events_route)
    x = ev.add_parser("list", help="最近的事件或各来源健康"); x.add_argument("--source"); x.add_argument("--status"); x.add_argument("--limit", type=int, default=30)
    x.add_argument("--sources", action="store_true", help="只看来源健康"); x.set_defaults(fn=events_list)
    ps = sub.add_parser("push", help="手机推送（Web Push）").add_subparsers(dest="psc", required=True)
    ps.add_parser("vapid", help="生成 VAPID 密钥对").set_defaults(fn=push_vapid)
    x = ps.add_parser("test", help="给所有订阅的设备推一条"); x.add_argument("--text", default="推送通了。"); x.set_defaults(fn=push_test)
    bt = sub.add_parser("butler", help="管家").add_subparsers(dest="btc", required=True)
    x = bt.add_parser("run", help="跑一轮任务（跑完才返回）"); x.add_argument("job", choices=sorted(__import__("hakoniwa.chat_bridge_runtime", fromlist=["JOBS"]).JOBS))
    x.add_argument("--text", default="", help="交给模型的话（ask、intake、inspect 用）"); x.add_argument("--depth", default="auto", choices=["auto", "fast", "deep"]); x.set_defaults(fn=butler_run)
    x = bt.add_parser("evals", help="导出评估集 JSONL（脱密，重定向到文件保管）"); x.add_argument("--days", type=int, default=30); x.set_defaults(fn=butler_evals)
    wc = sub.add_parser("wechat", help="微信历史聊天封存归档（白名单导入/查看/撤销）").add_subparsers(dest="wc_op", required=True)
    x = wc.add_parser("import", help="导入导出的微信聊天 JSON 文件或目录"); x.add_argument("path")
    x.add_argument("--batch", default="wechat"); x.add_argument("--dry-run", action="store_true"); x.add_argument("--tz", default="Asia/Tokyo")
    x.set_defaults(fn=wechat_cmd)
    x = wc.add_parser("list", help="列出已归档微信会话元信息"); x.add_argument("--limit", type=int, default=100); x.set_defaults(fn=wechat_cmd)
    x = wc.add_parser("undo", help="按批次或会话撤销微信归档"); x.add_argument("--batch"); x.add_argument("--talker"); x.set_defaults(fn=wechat_cmd)
    x = wc.add_parser("reindex", help="重建微信封存对话块的零明文 GIN 盲索引"); x.add_argument("--batch", type=int, default=500); x.set_defaults(fn=wechat_cmd)
    a = p.parse_args()
    if a.cmd == "key" and a.kc == "create" and not set(a.scopes.split(",")) <= set(SCOPES):
        p.error(f"作用域只能是 {SCOPES}")
    if a.cmd == "key" and a.kc == "grant" and a.scope.strip() not in SCOPES:
        p.error(f"作用域只能是 {SCOPES}")
    from . import domain_hooks
    domain_hooks.install_domain_hooks()
    asyncio.run(a.fn(a))


if __name__ == "__main__":
    main()
