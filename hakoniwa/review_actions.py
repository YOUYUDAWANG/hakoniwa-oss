"""复盘一键核准入库、撤销与 HTTP 路由（由 review_hub.py 外拆，Wave C）。"""
from __future__ import annotations

import asyncio
import hashlib
import json
import re
from datetime import date, datetime, timedelta, timezone
from typing import Any, Callable
from zoneinfo import ZoneInfo

import asyncpg
from starlette.requests import Request
from starlette.responses import Response
from starlette.routing import Route

from . import (
    card_actions as actions,
    confirm_cards as butler_items,
    domain_action,
    domains,
    gdrive,
    recording_text,
    review_analysis,
    review_footprints,
    review_hub,
    viewer,
    voice,
)
from .brain import llm as brain_llm
from .auth import Principal
from .review_hub import (
    DATE_RE,
    ReviewError,
    _WEEKDAY_ZH,
    _build_signal_ribbon,
    _json_dict,
    _load_people_maps,
    _resolve_applied_status,
    _safe_open,
    analyze_recording_session,
    bind_session_speaker,
    build_audio_trends,
    build_daily_review,
    build_footprints_review,
    build_rhythm_review,
    clean_recording_session,
    get_session_detail,
    log,
    organize_recording_session,
    parse_target_date,
    sync_recording_sessions,
)


# ============================================================================
# 一键核准入库与一键撤销（单事务落 butler_items）
# ============================================================================


_SPEAKER_CODE_RE = re.compile(r"^(?:说话人|声音|Speaker|原声记录)\s*\S{0,4}$", re.I)


def _split_person_name(raw: str) -> tuple[str, str]:
    """「赵薇（薇姐）」→ (赵薇, 薇姐)；「说话人 0」「声音 29」这种代号不算名字。"""
    s_ = (raw or "").strip()
    if not s_ or _SPEAKER_CODE_RE.match(s_):
        return "", ""
    m = re.match(r"^(.+?)\s*[（(]\s*(.+?)\s*[)）]$", s_)
    return (m.group(1).strip(), m.group(2).strip()) if m else (s_, "")


def _build_butler_action_from_review_payload(
    payload: dict[str, Any],
    today_d: date,
) -> tuple[dict[str, Any], str, str, str]:
    """将复盘页面的入库请求映射为标准 actions.parse 动作，返回 (raw_action, item_kind, title, why)。"""
    kind = str(payload.get("kind") or "").strip()
    on_date_str = str(payload.get("on_date_val") or payload.get("on_date") or today_d.isoformat()).strip()
    if not DATE_RE.match(on_date_str):
        on_date_str = today_d.isoformat()

    if kind == "promise":
        direction = str(payload.get("direction") or "我答应的").strip()
        if direction not in ("我答应的", "对方答应的"):
            direction = "我答应的"
        what = str(payload.get("what") or "").strip()[:300]
        if not what:
            raise ReviewError("约定内容不能为空")
        data: dict[str, Any] = {"direction": direction, "what": what}
        due = str(payload.get("due") or "").strip()
        if due and DATE_RE.match(due):
            data["due"] = due
        if payload.get("person_id"):
            data["person_id"] = int(payload["person_id"])
        return (
            {"type": "add", "collection": "promises", "data": data},
            "待办",
            f"复盘记下{direction}：{what[:40]}",
            str(payload.get("quote_anchor") or "来自录音复盘核准")[:240],
        )

    if kind == "batch_promises":
        rows = payload.get("rows")
        if not isinstance(rows, list) or not rows:
            raise ReviewError("没有可批量入库的约定")
        return (
            {"type": "batch_add", "collection": "promises", "rows": rows[:20]},
            "待办",
            str(payload.get("title") or f"批量记下 {len(rows)} 项约定")[:80],
            "来自一日复盘 30 秒收口核准",
        )

    if kind == "postpone_promise":
        pid = int(payload.get("promise_id") or 0)
        due = str(payload.get("due") or "").strip()
        if pid <= 0 or not DATE_RE.match(due):
            raise ReviewError("缺少有效的约定编号或顺延日期")
        return (
            {"type": "update", "collection": "promises", "id": pid, "data": {"due": due}},
            "整理",
            str(payload.get("title") or f"顺延约定 #{pid} 至 {due}")[:80],
            "来自一日复盘顺延收口",
        )

    if kind == "schedule":
        title = str(payload.get("title") or payload.get("what") or "").strip()[:200]
        if not title:
            raise ReviewError("日程标题不能为空")
        sched_date = str(payload.get("date") or payload.get("due") or on_date_str).strip()
        if not DATE_RE.match(sched_date):
            sched_date = today_d.isoformat()
        raw_act: dict[str, Any] = {
            "type": "schedule_add",
            "title": title,
            "date": sched_date,
            "note": str(payload.get("note") or payload.get("quote_anchor") or "")[:400],
        }
        if payload.get("time"):
            raw_act["time"] = str(payload["time"]).strip()
        return raw_act, "提醒", f"复盘排入日程：{title[:40]}", "来自复盘核准"

    if kind == "interaction":
        pid = int(payload.get("person_id") or 0)
        summary = str(payload.get("summary") or "").strip()[:500]
        if not summary:
            raise ReviewError("往来摘要不能为空")
        if pid <= 0:
            name, aka = _split_person_name(str(payload.get("person_name") or ""))
            if not name:
                raise ReviewError("先在右边认出是谁，才能记进往来")
            # 新认识的人：建一个人物，这次在哪认识、聊了什么写进「怎么认识的」；撤销就是删掉这个人
            return (
                {
                    "type": "add",
                    "collection": "people",
                    "data": {"name": name[:60], **({"aka": aka[:60]} if aka else {}),
                             "how_met": f"{on_date_str} {summary}"[:600]},
                },
                "联系",
                f"复盘记下新认识的人：{name[:20]}",
                str(payload.get("quote_anchor") or "来自录音复盘")[:240],
            )
        ikind = str(payload.get("interaction_kind") or "见面").strip()
        if ikind not in ("见面", "聊天", "电话", "消息", "帮忙", "礼物", "其他"):
            ikind = "见面"
        return (
            {
                "type": "add",
                "collection": "interactions",
                "data": {"person_id": pid, "on_date": on_date_str, "kind": ikind, "summary": summary},
            },
            "联系",
            f"复盘记录往来：{summary[:36]}",
            str(payload.get("quote_anchor") or "来自录音复盘核准")[:240],
        )

    if kind == "ja_excerpt":
        # 严格落入 sealed 集合 journal(tags='日语表达')：body 全程 Sealer 密文（enc:v1:），且受 sealed 权限保护
        natural_ja = str(payload.get("natural_ja") or payload.get("text") or "").strip()
        if not natural_ja:
            raise ReviewError("缺少要摘录的日语表达")
        orig = str(payload.get("original") or "").strip()
        why = str(payload.get("why") or "").strip()
        ja_lines = [f"地道表达：{natural_ja[:600]}"]
        if orig:
            ja_lines.append(f"原句：{orig[:400]}")
        if why:
            ja_lines.append(f"说明：{why[:400]}")
        ja_body = "\n".join(ja_lines)
        return (
            {
                "type": "add",
                "collection": "journal",
                "data": {
                    "on_date": on_date_str,
                    "body": ja_body[:2000],
                    "tags": "日语表达",
                },
            },
            "记录",
            f"收藏地道日语（{on_date_str}）",
            why[:200] or "来自录音复盘日语表达订正",
        )

    if kind == "conclusion":
        text = str(payload.get("text") or "").strip()
        if not text:
            raise ReviewError("结论内容不能为空")
        dom = str(payload.get("domain") or "综合").strip()
        if dom not in ("目标", "人", "经历", "健康", "钱", "综合"):
            dom = "综合"
        # conclusions.title 为非加密索引列，严禁塞入私密原话；正文与原话锚点一律写入加密列 body（enc:v1:）
        safe_title = f"{dom}复盘核准事实（{on_date_str}）"
        q_anc = str(payload.get("quote_anchor") or "").strip()
        conc_body = f"{text[:1100]}\n原话锚点：{q_anc[:300]}" if q_anc else text[:1200]
        return (
            {
                "type": "add",
                "collection": "conclusions",
                "data": {"domain": dom, "on_date": on_date_str, "title": safe_title, "body": conc_body},
            },
            "记录",
            f"沉淀结论：{safe_title}",
            q_anc[:240] or "来自录音复盘情报分析",
        )

    if kind == "journal":
        body = str(payload.get("body") or "").strip()
        if not body:
            raise ReviewError("日记正文不能为空")
        return (
            {
                "type": "add",
                "collection": "journal",
                "data": {"on_date": on_date_str, "body": body[:3000], "tags": str(payload.get("tags") or "一日复盘")[:60]},
            },
            "记录",
            str(payload.get("title") or f"保存 {on_date_str} 复盘日记")[:60],
            "来自一日复盘核准",
        )

    raise ReviewError(f"不支持的复盘入库类型：{kind or '空'}")


async def apply_review_item(
    conn: asyncpg.Connection,
    env: actions.Env,
    who: Principal,
    payload: dict[str, Any],
) -> dict[str, Any]:
    """在单个数据库事务内完成业务集合写入、butler_items 撤销快照落库与复盘条目已入库标记。"""
    item_key = str(payload.get("item_key") or "").strip()[:120]
    if not item_key:
        raise ReviewError("缺少条目幂等键 item_key")

    scope = str(payload.get("scope") or "session").strip()
    session_id = int(payload["session_id"]) if payload.get("session_id") else None
    on_date_raw = str(payload.get("on_date") or env.today.isoformat()).strip()
    target_date = parse_target_date(on_date_raw, env.today)
    kind = str(payload.get("kind") or "").strip()

    owner_like = Principal(
        kind="owner" if who.kind == "owner" else "key",
        name=who.name,
        scopes=who.scopes,
        via="web",
    )

    async with domain_action.flush_events_after_commit(conn), conn.transaction():
        # 1. 锁定复盘宿主行，防并发重复点击产生两份记录
        if scope == "session" and session_id is not None:
            host_row = await conn.fetchrow(
                "SELECT id, applied_items, review_state FROM recording_sessions WHERE id = $1 FOR UPDATE",
                session_id,
            )
            if host_row is None:
                raise ReviewError("找不到对应的对话场次", 404, "not_found")
            live_map = await _resolve_applied_status(conn, env.sealer, host_row["applied_items"])
            if live_map.get(item_key, {}).get("active"):
                cur = live_map[item_key]
                return {
                    "ok": True,
                    "already_applied": True,
                    "item_key": item_key,
                    "butler_item_id": cur["butler_item_id"],
                    "can_undo": cur["can_undo"],
                    "result": cur["result"] or "已在库中",
                }
        else:
            await conn.execute(
                """INSERT INTO daily_reviews (on_date) VALUES ($1)
                   ON CONFLICT (on_date) DO NOTHING""",
                target_date,
            )
            host_row = await conn.fetchrow(
                "SELECT on_date, applied_items, action_item_ids FROM daily_reviews WHERE on_date = $1 FOR UPDATE",
                target_date,
            )
            live_map = await _resolve_applied_status(conn, env.sealer, host_row["applied_items"]) if host_row else {}
            if live_map.get(item_key, {}).get("active"):
                cur = live_map[item_key]
                return {
                    "ok": True,
                    "already_applied": True,
                    "item_key": item_key,
                    "butler_item_id": cur["butler_item_id"],
                    "can_undo": cur["can_undo"],
                    "result": cur["result"] or "已在库中",
                }

        # 1.5 往来：复用 domains.find_person 统一按姓名与别名匹配，不再手写 SQL 硬拆 aka 逗号
        if kind == "interaction" and int(payload.get("person_id") or 0) <= 0:
            name, aka = _split_person_name(str(payload.get("person_name") or ""))
            hit = None
            for cand in (name, aka):
                if cand:
                    found = await domains.find_person(conn, cand)
                    if found is not None:
                        hit = int(found)
                        break
            if hit:
                payload = {**payload, "person_id": hit}

        # 2. 人物档案追加备注：先在同一事务内 FOR UPDATE 读取旧备注再拼合，防丢失并发更新
        if kind == "person_note":
            pid = int(payload.get("person_id") or 0)
            note_append = str(payload.get("note_append") or payload.get("point") or "").strip()[:500]
            if pid <= 0 or not note_append:
                raise ReviewError("请先关联人物档案并提供要记入的备注内容")
            await conn.fetchrow("SELECT id FROM people WHERE id = $1 FOR UPDATE", pid)
            before_p = await domains.get(conn, domains.COLLECTIONS["people"], pid, env.sealer)
            if before_p is None:
                raise ReviewError("关联的人物不存在", 404, "person_not_found")
            old_note = str(before_p.get("note") or "").strip()
            stamp = f"[{target_date.isoformat()} 复盘] {note_append}"
            merged_note = f"{old_note}\n{stamp}".strip()[:3500] if old_note and stamp not in old_note else (old_note or stamp)
            raw_act = {"type": "update", "collection": "people", "id": pid, "data": {"note": merged_note}}
            item_kind, title, why = (
                "联系",
                f"补充「{before_p['name']}」档案备注",
                str(payload.get("quote_anchor") or "来自录音复盘核准")[:240],
            )
        else:
            raw_act, item_kind, title, why = _build_butler_action_from_review_payload(payload, env.today)

        try:
            parsed_act = actions.parse(raw_act)
            result_msg, undo_snap, exec_dict = await actions.execute(
                conn, env, parsed_act, owner_like, ref=f"review:{item_key}", said=True
            )
        except (actions.ActionError, domains.Invalid) as exc:
            raise ReviewError(str(exc), 400, "action_invalid") from exc

        clean_bkey = re.sub(r"\s+", "_", f"review:{item_key}".lower())
        if len(clean_bkey) > 80:
            clean_bkey = f"{clean_bkey[:66]}:{hashlib.sha1(clean_bkey.encode('utf-8')).hexdigest()[:12]}"

        butler_item_id = await butler_items.create(
            conn,
            env.sealer,
            run_id=None,
            key=clean_bkey,
            mode="done",
            kind=item_kind,
            title=title,
            why=why,
            action=parsed_act,
            undo=undo_snap,
            status="done",
            result=result_msg,
            exec_=exec_dict,
            did=result_msg,
        )

        # 3. 回写 applied_items 映射
        entry = {"butler_item_id": int(butler_item_id), "applied_at": datetime.now(timezone.utc).isoformat()}
        if scope == "session" and session_id is not None:
            await conn.execute(
                """UPDATE recording_sessions
                   SET applied_items = coalesce(applied_items, '{}'::jsonb) || jsonb_build_object($2::text, $3::jsonb),
                       review_state = 'reviewed',
                       updated_at = now()
                   WHERE id = $1""",
                session_id,
                item_key,
                entry,
            )
        else:
            await conn.execute(
                """UPDATE daily_reviews
                   SET applied_items = coalesce(applied_items, '{}'::jsonb) || jsonb_build_object($2::text, $3::jsonb),
                       action_item_ids = array_append(action_item_ids, $4::bigint),
                       updated_at = now()
                   WHERE on_date = $1""",
                target_date,
                item_key,
                entry,
                int(butler_item_id),
            )

    return {
        "ok": True,
        "item_key": item_key,
        "butler_item_id": int(butler_item_id),
        "can_undo": bool(undo_snap),
        "result": result_msg,
    }


async def undo_review_item(
    conn: asyncpg.Connection,
    env: actions.Env,
    who: Principal,
    butler_item_id: int,
) -> dict[str, Any]:
    bid = int(butler_item_id)
    b_row = await conn.fetchrow("SELECT id, key FROM butler_items WHERE id = $1", bid)
    if b_row is None:
        raise ReviewError("找不到这条入库记录", 404, "not_found")
    if not str(b_row["key"] or "").startswith("review:"):
        raise ReviewError("仅允许撤销由复盘模块入库的记录", 403, "forbidden_item")

    try:
        undone = await butler_items.undo(conn, env, bid, who)
    except butler_items.ItemError as exc:
        raise ReviewError(str(exc), 409, "undo_failed") from exc

    # 若撤销后某场对话已无任何有效已入库条目，将 review_state 还原为 ready/pending；同时清掉 daily_reviews.action_item_ids
    session_review_state: str | None = None
    sess_rows = await conn.fetch(
        """SELECT id, applied_items, analysis_sealed, review_state
           FROM recording_sessions
           WHERE EXISTS (
               SELECT 1 FROM jsonb_each(coalesce(applied_items, '{}'::jsonb)) kv
               WHERE (kv.value->>'butler_item_id') = $1
           )""",
        str(bid),
    )
    for srow in sess_rows:
        s_app = _json_dict(srow["applied_items"])
        if not any(isinstance(v, dict) and v.get("butler_item_id") == bid for v in s_app.values()):
            continue
        live_map = await _resolve_applied_status(conn, env.sealer, s_app)
        if not any(v.get("active") for v in live_map.values()):
            is_llm = False
            if srow["analysis_sealed"]:
                try:
                    a_obj = json.loads(_safe_open(env.sealer, srow["analysis_sealed"]) or "{}")
                    is_llm = a_obj.get("source") == "llm_verified"
                except ValueError:
                    is_llm = False
            next_st = "ready" if is_llm else "pending"
            await conn.execute(
                "UPDATE recording_sessions SET review_state = $2, updated_at = now() WHERE id = $1",
                int(srow["id"]),
                next_st,
            )
            session_review_state = next_st
        else:
            session_review_state = str(srow["review_state"])

    await conn.execute(
        """UPDATE daily_reviews
           SET action_item_ids = array_remove(action_item_ids, $1::bigint),
               updated_at = now()
           WHERE $1::bigint = ANY(action_item_ids)""",
        bid,
    )

    return {
        "ok": True,
        "butler_item_id": bid,
        "status": undone["status"],
        "result": undone["result"],
        "session_review_state": session_review_state,
    }


# ============================================================================
# 手动合并 / 拆分场次与自定义重命名（R2-2 / R2-3）
# ============================================================================


async def merge_recording_sessions(
    conn: asyncpg.Connection,
    sealer: Any,
    settings: Any,
    session_ids: list[int],
    *,
    actor: str = "owner",
) -> dict[str, Any]:
    """R2-2：把同一天的两场或多场录音手动合并为一场（写入 manual=True 切点，永久生效）。"""
    uniq_ids = list(dict.fromkeys(int(x) for x in session_ids if isinstance(x, int) or str(x).strip().isdigit()))
    if len(uniq_ids) < 2:
        raise ReviewError("请至少选择两场要合并的录音")
    rows = await conn.fetch(
        "SELECT id, on_date, chunk_ids FROM recording_sessions WHERE id = ANY($1::bigint[]) ORDER BY started_at ASC, id ASC",
        uniq_ids,
    )
    if len(rows) != len(uniq_ids):
        raise ReviewError("所选录音场次不存在或已变化", 404, "not_found")
    dates = {r["on_date"] for r in rows}
    if len(dates) != 1:
        raise ReviewError("只能合并同一天的录音场次")
    on_d = next(iter(dates))
    tz = ZoneInfo(settings.timezone or "Asia/Tokyo")
    chunks = await review_hub._load_day_chunks(conn, sealer, on_d, tz)  # noqa: SLF001
    cid_to_pos = {str(ch["client_id"]): idx for idx, ch in enumerate(chunks)}
    hit_pos = sorted({cid_to_pos[str(c)] for r in rows for c in (r["chunk_ids"] or []) if str(c) in cid_to_pos})
    if len(hit_pos) < 2:
        raise ReviewError("所选场次对应的录音切片已变化，请刷新后再试")
    lo, hi = hit_pos[0], hit_pos[-1]

    cuts = await review_hub._load_cuts(conn, on_d)  # noqa: SLF001
    stamp = datetime.now(timezone.utc).isoformat()
    new_entries: dict[str, Any] = {}
    for i in range(lo + 1, hi + 1):
        cid = str(chunks[i]["client_id"])
        prev_cid = str(chunks[i - 1]["client_id"])
        ent = {"after": prev_cid, "same": True, "manual": True, "at": stamp}
        cuts[cid] = ent
        new_entries[cid] = ent
    await review_hub.save_session_cuts(conn, on_d, new_entries, cuts, actor=actor)

    all_sessions = await sync_recording_sessions(conn, sealer, settings, on_d)
    anchor_cid = str(chunks[lo]["client_id"])
    merged = next((s for s in all_sessions if anchor_cid in (s.get("chunk_ids") or [])), None)
    if merged is None:
        raise ReviewError("合并后未定位到目标场次，请刷新重试", 500, "merge_failed")
    active = [s for s in all_sessions if s["session_kind"] != "noise"]
    noise = [s for s in all_sessions if s["session_kind"] == "noise"]
    return {
        "ok": True,
        "on_date": on_d.isoformat(),
        "merged_session_id": int(merged["id"]),
        "session": merged,
        "sessions": active,
        "noise_sessions": noise,
    }


async def split_recording_session(
    conn: asyncpg.Connection,
    sealer: Any,
    settings: Any,
    session_id: int,
    split_chunk_id: str,
    *,
    actor: str = "owner",
) -> dict[str, Any]:
    """R2-2：按切片边界把一场多段录音永久拆分为两场（写入 manual=True, same=False 切点并继承说话人映射）。"""
    srow = await conn.fetchrow("SELECT * FROM recording_sessions WHERE id = $1", session_id)
    if srow is None:
        raise ReviewError("找不到这场对话记录", 404, "not_found")
    cids = [str(c) for c in (srow["chunk_ids"] or [])]
    if len(cids) < 2:
        raise ReviewError("这场只有一段录音，无法再拆分")
    target_cid = (split_chunk_id or "").strip()
    if target_cid not in cids[1:]:
        raise ReviewError("请从第 2 段起选择拆分边界")
    on_d = srow["on_date"]
    tz = ZoneInfo(settings.timezone or "Asia/Tokyo")
    chunks = await review_hub._load_day_chunks(conn, sealer, on_d, tz)  # noqa: SLF001
    cid_to_pos = {str(ch["client_id"]): idx for idx, ch in enumerate(chunks)}
    pos = cid_to_pos.get(target_cid)
    if pos is None or pos <= 0:
        raise ReviewError("找不到对应的拆分切片位置")

    prev_cid = str(chunks[pos - 1]["client_id"])
    cuts = await review_hub._load_cuts(conn, on_d)  # noqa: SLF001
    ent = {"after": prev_cid, "same": False, "manual": True, "at": datetime.now(timezone.utc).isoformat()}
    cuts[target_cid] = ent
    await review_hub.save_session_cuts(conn, on_d, {target_cid: ent}, cuts, actor=actor)

    orig_smap = _json_dict(srow["speaker_map"])
    all_sessions = await sync_recording_sessions(conn, sealer, settings, on_d)
    left = next((s for s in all_sessions if cids[0] in (s.get("chunk_ids") or [])), None)
    right = next((s for s in all_sessions if target_cid in (s.get("chunk_ids") or [])), None)
    if orig_smap and right is not None and not right.get("speaker_map"):
        await conn.execute(
            "UPDATE recording_sessions SET speaker_map = $2, updated_at = now() WHERE id = $1",
            int(right["id"]), orig_smap,
        )
        all_sessions = await sync_recording_sessions(conn, sealer, settings, on_d)
        left = next((s for s in all_sessions if cids[0] in (s.get("chunk_ids") or [])), left)
        right = next((s for s in all_sessions if target_cid in (s.get("chunk_ids") or [])), right)
    active = [s for s in all_sessions if s["session_kind"] != "noise"]
    noise = [s for s in all_sessions if s["session_kind"] == "noise"]
    return {
        "ok": True,
        "on_date": on_d.isoformat(),
        "session_ids": [int(x["id"]) for x in (left, right) if x is not None],
        "sessions": active,
        "noise_sessions": noise,
    }


async def rename_recording_session(
    conn: asyncpg.Connection,
    sealer: Any,
    settings: Any,
    session_id: int,
    title: str,
    *,
    can_mail: bool = False,
) -> dict[str, Any]:
    """R2-3：用户手动重命名场次并置 title_manual=TRUE（传空串则解锁并恢复自动标题）。"""
    srow = await conn.fetchrow("SELECT * FROM recording_sessions WHERE id = $1", session_id)
    if srow is None:
        raise ReviewError("找不到这场对话记录", 404, "not_found")
    clean_title = (title or "").strip()[:80]
    if clean_title:
        await conn.execute(
            "UPDATE recording_sessions SET title = $2, title_manual = TRUE, updated_at = now() WHERE id = $1",
            session_id, sealer.seal(clean_title),
        )
    else:
        tz = ZoneInfo(settings.timezone or "Asia/Tokyo")
        an_obj = review_hub._load_clean_obj(sealer, srow["analysis_sealed"])  # noqa: SLF001
        cl_obj = review_hub._load_clean_obj(sealer, review_hub._row_clean_sealed(srow))  # noqa: SLF001
        chunks = await recording_text.load_chunks(conn, sealer, srow["chunk_ids"] or [])
        people_by_id, people_by_name, aliases, people_by_aka = await _load_people_maps(conn, sealer)
        turns, _ = review_hub.parse_transcript_turns(
            chunks, tz, speaker_map=_json_dict(srow["speaker_map"]),
            aliases=aliases, people_by_id=people_by_id, people_by_name=people_by_name, people_by_aka=people_by_aka,
        )
        dur_m = max(1, int((srow["ended_at"] - srow["started_at"]).total_seconds() // 60))
        fb = review_hub._default_session_title(  # noqa: SLF001
            turns, srow["session_kind"], srow["started_at"].astimezone(tz),
            _safe_open(sealer, srow["place_label"]), [], duration_minutes=dur_m, clean=cl_obj or None,
        )
        restored, _ = review_analysis.resolve_session_title_and_summary(
            session_kind=str(srow["session_kind"] or ""),
            existing_title="",
            title_manual=False,
            analysis_obj=an_obj,
            clean_obj=cl_obj,
            fallback_title=fb,
            start_clock=srow["started_at"].astimezone(tz).strftime("%H:%M"),
        )
        await conn.execute(
            "UPDATE recording_sessions SET title = $2, title_manual = FALSE, updated_at = now() WHERE id = $1",
            session_id, sealer.seal(restored),
        )
    return await get_session_detail(conn, sealer, settings, session_id, can_mail=can_mail)


# ============================================================================
# 路由装配（挂载到 hakoniwa/server.py）
# ============================================================================


_ANALYZING: dict[int, "asyncio.Task[dict[str, Any]]"] = {}
_CLEANING: dict[int, "asyncio.Task[dict[str, Any]]"] = {}
_ORGANIZING: dict[int, "asyncio.Task[dict[str, Any]]"] = {}
_ORGANIZING_STAGE: dict[int, str] = {}
ANALYZE_WAIT_S = 80.0
CLEAN_WAIT_S = 60.0


def build_routes(
    *,
    api_wrap: Callable[..., Any],
    state: Any,
    body_fn: Callable[[Request], Any],
    json_fn: Callable[[int, Any], Response],
    today_fn: Callable[[], date],
    now_fn: Callable[[], datetime],
) -> list[Route]:
    def _today() -> date:
        return today_fn()

    @api_wrap("sealed")
    async def api_review_daily(request: Request, who: Principal) -> Response:
        t_today = _today()
        on_d = parse_target_date(request.query_params.get("date"), t_today)
        # 仅在调用方具备写权限且非只读旁观时才允许 ?refresh=1 触发模型重算，防止旁观链接刷消耗配额
        refresh = (
            request.query_params.get("refresh") == "1"
            and viewer.writes_allowed()
            and who.can("write")
        )
        async with state.pool.acquire() as conn:
            out = await build_daily_review(
                conn,
                state.sealer,
                state.settings,
                on_d=on_d,
                today_d=t_today,
                now_dt=now_fn(),
                refresh_mentor=refresh,
                llm_transport=getattr(state, "llm_transport", None),
            )
        return json_fn(200, out)

    @api_wrap("sealed")
    async def api_review_rhythm(request: Request, who: Principal) -> Response:
        del who
        t_today = _today()
        on_d = parse_target_date(request.query_params.get("date"), t_today)
        try:
            days_n = int(request.query_params.get("days") or 14)
        except (TypeError, ValueError):
            days_n = 14
        async with state.pool.acquire() as conn:
            out = await build_rhythm_review(
                conn,
                state.sealer,
                state.settings,
                on_d=on_d,
                today_d=t_today,
                now_dt=now_fn(),
                days=days_n,
            )
        return json_fn(200, out)

    @api_wrap("sealed")
    async def api_review_footprints(request: Request, who: Principal) -> Response:
        del who
        t_today = _today()
        on_d = parse_target_date(request.query_params.get("date"), t_today)
        try:
            days_n = int(request.query_params.get("days") or 1)
        except (TypeError, ValueError):
            days_n = 1
        async with state.pool.acquire() as conn:
            out = await build_footprints_review(
                conn,
                state.sealer,
                state.settings,
                on_d=on_d,
                today_d=t_today,
                days=days_n,
                bg_pool=state.pool,
            )
        return json_fn(200, out)

    @api_wrap("sealed")
    async def api_review_sessions_list(request: Request, who: Principal) -> Response:
        del who
        t_today = _today()
        on_d = parse_target_date(request.query_params.get("date"), t_today)
        tz = ZoneInfo(state.settings.timezone or "Asia/Tokyo")
        async with state.pool.acquire() as conn:
            all_sessions = await sync_recording_sessions(conn, state.sealer, state.settings, on_d)
            ribbon_14d = await _build_signal_ribbon(conn, state.sealer, on_d=on_d, today_d=t_today, tz=tz, days=14)
            people_by_id, _, _, _ = await _load_people_maps(conn, state.sealer)
            cfg = await brain_llm.load_config(conn, state.sealer)
            voices_pending = await voice.pending_count(conn)
            pipeline = await voice.pipeline_status(conn, state.settings, on_d, now_fn())
        active = [s for s in all_sessions if s["session_kind"] != "noise"]
        noise = [s for s in all_sessions if s["session_kind"] == "noise"]
        return json_fn(200, {
            "ok": True,
            "date": on_d.isoformat(),
            "weekday": _WEEKDAY_ZH[on_d.weekday()],
            "today": t_today.isoformat(),
            "llm_ready": cfg.ready,
            "ribbon_14d": ribbon_14d,
            "day_notes": [],  # 2026-11-15：饭耳整理弃掉
            "voices_pending": voices_pending,      # 还有几个声音等着认（声纹确认页）
            "pipeline": pipeline,
            "sessions": active,
            "noise_sessions": noise,
            "people": [
                {"id": p["id"], "name": p["name"], "relation": p["relation"]}
                for p in people_by_id.values()
                if not p["archived"]
            ],
        })

    @api_wrap("sealed")
    async def api_review_session_get(request: Request, who: Principal) -> Response:
        sref = request.path_params["session_ref"]
        raw_d = (request.query_params.get("date") or "").strip()
        d_hint = parse_target_date(raw_d, _today()) if DATE_RE.match(raw_d) else None
        skey_hint = (request.query_params.get("session_key") or "").strip()
        async with state.pool.acquire() as conn:
            try:
                out = await get_session_detail(
                    conn,
                    state.sealer,
                    state.settings,
                    sref,
                    on_d_hint=d_hint,
                    session_key_hint=skey_hint,
                    can_mail=who.can("mail"),
                )
            except ReviewError as exc:
                return json_fn(exc.status_code, {"error": exc.code, "detail": exc.detail})
        try:
            sid_num = int((out.get("session") or {}).get("id") or 0)
            t = _ANALYZING.get(sid_num)
            ct = _CLEANING.get(sid_num)
            ot = _ORGANIZING.get(sid_num)
            ostage = _ORGANIZING_STAGE.get(sid_num, "") if (ot is not None and not ot.done()) else ""
        except (TypeError, ValueError):
            t = None
            ct = None
            ot = None
            ostage = ""
        is_org = bool(ot is not None and not ot.done())
        out["organizing"] = is_org
        out["organize_stage"] = ostage
        out["analyzing"] = bool((t is not None and not t.done()) or (is_org and ostage == "analyzing"))
        out["cleaning"] = bool((ct is not None and not ct.done()) or (is_org and ostage == "cleaning"))
        return json_fn(200, out)

    @api_wrap("sealed")
    async def api_review_audio_trends(request: Request, who: Principal) -> Response:
        del who
        t_today = _today()
        try:
            days_n = int(request.query_params.get("days") or 30)
        except (TypeError, ValueError):
            days_n = 30
        async with state.pool.acquire() as conn:
            out = await build_audio_trends(conn, state.sealer, today_d=t_today, days=days_n)
        return json_fn(200, out)

    async def _run_organize_task(
        sid: int,
        *,
        force_clean: bool,
        note: str,
        rescue: bool,
        can_mail: bool,
    ) -> Response:
        async def _job() -> dict[str, Any]:
            def _set_stage(st: str) -> None:
                _ORGANIZING_STAGE[sid] = st
            try:
                async with state.pool.acquire() as conn:
                    return await organize_recording_session(
                        conn,
                        state.sealer,
                        state.settings,
                        sid,
                        force_clean=force_clean,
                        note=note,
                        rescue=rescue,
                        can_mail=can_mail,
                        llm_transport=getattr(state, "llm_transport", None),
                        on_stage=_set_stage,
                    )
            finally:
                _ORGANIZING_STAGE.pop(sid, None)

        task = _ORGANIZING.get(sid)
        if task is not None and not task.done() and (force_clean or note or rescue):
            task.cancel()
            task = None
        if task is None or task.done():
            _ORGANIZING_STAGE[sid] = "cleaning"
            task = asyncio.create_task(_job())
            _ORGANIZING[sid] = task
            task.add_done_callback(lambda t, k=sid: _ORGANIZING.pop(k, None) if _ORGANIZING.get(k) is t else None)
        done, _ = await asyncio.wait({task}, timeout=CLEAN_WAIT_S)
        if not done:
            return json_fn(202, {
                "ok": True,
                "status": "organizing",
                "stage": _ORGANIZING_STAGE.get(sid, "cleaning"),
                "session_id": sid,
            })
        try:
            out = task.result()
        except ReviewError as exc:
            return json_fn(exc.status_code, {"error": exc.code, "detail": exc.detail})
        return json_fn(200, out)

    @api_wrap("write")
    async def api_review_session_organize(request: Request, who: Principal) -> Response:
        if not who.can("sealed"):
            return json_fn(403, {"error": "forbidden", "detail": "需要本人或封存权限"})
        sid = int(request.path_params["session_id"])
        force = False
        note = ""
        rescue = False
        try:
            b = await body_fn(request)
            if isinstance(b, dict):
                force = bool(b.get("force"))
                note = str(b.get("note") or "").strip()[:300]
                rescue = bool(b.get("rescue"))
        except Exception:  # noqa: BLE001
            force = False
            note = ""
            rescue = False
        return await _run_organize_task(
            sid, force_clean=force, note=note, rescue=rescue, can_mail=who.can("mail"),
        )

    @api_wrap("write")
    async def api_review_session_clean(request: Request, who: Principal) -> Response:
        if not who.can("sealed"):
            return json_fn(403, {"error": "forbidden", "detail": "需要本人或封存权限"})
        sid = int(request.path_params["session_id"])
        force = False
        note = ""
        rescue = False
        and_analyze: bool | None = None
        try:
            b = await body_fn(request)
            if isinstance(b, dict):
                force = bool(b.get("force"))
                note = str(b.get("note") or "").strip()[:300]
                rescue = bool(b.get("rescue"))
                if "and_analyze" in b:
                    and_analyze = bool(b.get("and_analyze"))
        except Exception:  # noqa: BLE001
            force = False
            note = ""
            rescue = False
            and_analyze = None
        can_mail = who.can("mail")
        # R1-4：提交补充背景（note）或显式指定 and_analyze=True 时，联动执行「精洗对话 → 刷新复盘」
        if and_analyze is True or (and_analyze is None and bool(note)):
            return await _run_organize_task(
                sid, force_clean=force or bool(note), note=note, rescue=rescue, can_mail=can_mail,
            )

        async def _run_clean() -> dict[str, Any]:
            async with state.pool.acquire() as conn:
                return await clean_recording_session(
                    conn, state.sealer, state.settings, sid,
                    force=force,
                    note=note,
                    rescue=rescue,
                    can_mail=can_mail,
                    llm_transport=getattr(state, "llm_transport", None),
                )

        task = _CLEANING.get(sid)
        if task is not None and not task.done() and (force or note or rescue):
            task.cancel()
            task = None
        if task is None or task.done():
            task = asyncio.create_task(_run_clean())
            _CLEANING[sid] = task
            task.add_done_callback(lambda t, k=sid: _CLEANING.pop(k, None) if _CLEANING.get(k) is t else None)
        done, _ = await asyncio.wait({task}, timeout=CLEAN_WAIT_S)
        if not done:
            return json_fn(202, {"ok": True, "status": "cleaning", "session_id": sid})
        try:
            out = task.result()
        except ReviewError as exc:
            return json_fn(exc.status_code, {"error": exc.code, "detail": exc.detail})
        return json_fn(200, out)

    @api_wrap("write")
    async def api_review_session_analyze(request: Request, who: Principal) -> Response:
        if not who.can("sealed"):
            return json_fn(403, {"error": "forbidden", "detail": "需要本人或封存权限"})
        sid = int(request.path_params["session_id"])
        can_mail = who.can("mail")

        async def _run() -> dict[str, Any]:
            async with state.pool.acquire() as conn:
                return await analyze_recording_session(
                    conn, state.sealer, state.settings, sid, can_mail=can_mail,
                    llm_transport=getattr(state, "llm_transport", None),
                )

        # 整场剖析可能要一两分钟，经 Cloudflare 的请求 100 秒就断：最多等 80 秒，没等到就回「还在剖析」，
        # 剖析在后台接着跑完照常存下，网页自己隔几秒刷新（2026-11-15）
        task = _ANALYZING.get(sid)
        if task is None or task.done():
            task = asyncio.create_task(_run())
            _ANALYZING[sid] = task
            task.add_done_callback(lambda t, k=sid: _ANALYZING.pop(k, None) if _ANALYZING.get(k) is t else None)
        done, _ = await asyncio.wait({task}, timeout=review_hub.ANALYZE_WAIT_S)
        if not done:
            return json_fn(202, {"ok": True, "status": "analyzing", "session_id": sid})
        try:
            out = task.result()
        except ReviewError as exc:
            return json_fn(exc.status_code, {"error": exc.code, "detail": exc.detail})
        return json_fn(200, out)

    @api_wrap("write")
    async def api_review_bind_speaker(request: Request, who: Principal) -> Response:
        if not who.can("sealed"):
            return json_fn(403, {"error": "forbidden", "detail": "需要本人或封存权限"})
        b = await body_fn(request)
        if not isinstance(b, dict):
            return json_fn(400, {"error": "bad_request", "detail": "请求体需要是 JSON 对象"})
        try:
            sid = int(b.get("session_id") or 0)
        except (TypeError, ValueError):
            sid = 0
        if sid <= 0:
            return json_fn(400, {"error": "missing_session", "detail": "缺少有效的 session_id"})
        pid_raw = b.get("person_id")
        pid = int(pid_raw) if isinstance(pid_raw, int) or (isinstance(pid_raw, str) and pid_raw.strip().isdigit()) else None
        vid_raw = b.get("voice_id")
        vid = int(vid_raw) if isinstance(vid_raw, int) or (isinstance(vid_raw, str) and vid_raw.strip().isdigit()) else None
        raw_tidxs = b.get("turn_idxs")
        tidxs = [int(x) for x in raw_tidxs if isinstance(x, int) or (isinstance(x, str) and x.strip().isdigit())] if isinstance(raw_tidxs, list) else None
        refresh_analysis = bool(b.get("refresh_analysis"))
        can_mail = who.can("mail")
        async with state.pool.acquire() as conn:
            try:
                out = await bind_session_speaker(
                    conn, state.sealer, state.settings,
                    session_id=sid, raw_speaker=str(b.get("raw_speaker") or ""), person_id=pid,
                    new_person_name=str(b.get("new_person_name") or ""), new_person_relation=str(b.get("new_person_relation") or ""),
                    is_self=bool(b.get("is_self")), unbind=bool(b.get("unbind")),
                    remember_alias=bool(b.get("remember_alias", True)),
                    dialogue_speaker=str(b.get("dialogue_speaker") or ""),
                    turn_idxs=tidxs,
                    voice_id=vid,
                    remember_voice=bool(b.get("remember_voice", False)),
                    actor=who.actor, can_mail=can_mail,
                )
            except ReviewError as exc:
                return json_fn(exc.status_code, {"error": exc.code, "detail": exc.detail})
        if refresh_analysis:
            async def _reanalyze() -> dict[str, Any]:
                async with state.pool.acquire() as c2:
                    return await analyze_recording_session(
                        c2, state.sealer, state.settings, sid, skip_clean=True,
                        can_mail=can_mail, llm_transport=getattr(state, "llm_transport", None),
                    )
            task = _ANALYZING.get(sid)
            if task is not None and not task.done():
                task.cancel()
            task = asyncio.create_task(_reanalyze())
            _ANALYZING[sid] = task
            task.add_done_callback(lambda t, k=sid: _ANALYZING.pop(k, None) if _ANALYZING.get(k) is t else None)
            out["analyzing"] = True
        return json_fn(200, out)

    def _people_brief(people_by_id: dict[int, dict[str, Any]]) -> list[dict[str, Any]]:
        return [{"id": p["id"], "name": p["name"], "relation": p["relation"]} for p in people_by_id.values() if not p["archived"]]

    @api_wrap("sealed")
    async def api_review_voices(request: Request, who: Principal) -> Response:
        """声纹确认页：还没认的声音（各带三段试听）和认过的。"""
        del who
        tz = ZoneInfo(state.settings.timezone or "Asia/Tokyo")
        async with state.pool.acquire() as conn:
            out = await voice.list_voices(conn, state.sealer, tz)
            people_by_id, _, _, _ = await _load_people_maps(conn, state.sealer)
        return json_fn(200, {"ok": True, **out, "people": _people_brief(people_by_id)})

    @api_wrap("write")
    async def api_review_voice_confirm(request: Request, who: Principal) -> Response:
        """点了这个声音是谁：as = self / person（person_id 或 new_person_name）/ noise / mixed / unknown / pending。"""
        if not who.can("sealed"):
            return json_fn(403, {"error": "forbidden", "detail": "需要本人或封存权限"})
        b = await body_fn(request)
        if not isinstance(b, dict):
            return json_fn(400, {"error": "bad_request", "detail": "请求体需要是 JSON 对象"})
        vid = int(request.path_params["voice_id"])
        as_ = str(b.get("as") or "")
        pid_raw = b.get("person_id")
        pid = int(pid_raw) if isinstance(pid_raw, int) or (isinstance(pid_raw, str) and pid_raw.strip().isdigit()) else None
        new_name = str(b.get("new_person_name") or "").strip()[:60]
        tz = ZoneInfo(state.settings.timezone or "Asia/Tokyo")
        async with state.pool.acquire() as conn:
            try:
                async with conn.transaction():
                    if as_ == "person" and pid is None and new_name:
                        # 写了名字：名字或别名对得上已有的人就挂上，对不上新建一个人（和本场认人一样）
                        _, by_name, _, by_aka = await _load_people_maps(conn, state.sealer)
                        pid = by_name.get(new_name.lower()) or by_aka.get(new_name.lower())
                        if pid is None:
                            created = await domains.create(conn, domains.COLLECTIONS["people"], {"name": new_name}, state.sealer, who.actor, "review")
                            pid = int(created["id"])
                    done = await voice.confirm(conn, state.sealer, vid, as_=as_, person_id=pid, name=new_name, who=who.actor)
            except voice.VoiceError as exc:
                return json_fn(400, {"error": "voice", "detail": str(exc)})
            except ImportError:
                return json_fn(503, {"error": "voice_unavailable", "detail": "这台机器没装声纹的依赖，重判不了"})
            out = await voice.list_voices(conn, state.sealer, tz)
            people_by_id, _, _, _ = await _load_people_maps(conn, state.sealer)
        return json_fn(200, {"ok": True, "done": done, **out, "people": _people_brief(people_by_id)})

    @api_wrap("sealed")
    async def api_review_voice_clip(request: Request, who: Principal) -> Response:
        """试听一句：从谷歌网盘现取、现切，不存。"""
        del who
        import httpx
        chunk = (request.query_params.get("chunk") or "").strip()
        try:
            seq = int(request.query_params.get("seq") or "")
        except ValueError:
            return json_fn(400, {"error": "bad_request", "detail": "缺少 seq"})
        if not chunk:
            return json_fn(400, {"error": "bad_request", "detail": "缺少 chunk"})
        try:
            async with state.pool.acquire() as conn, httpx.AsyncClient(
                timeout=httpx.Timeout(60.0, connect=15.0), transport=getattr(state, "google_transport", None),
            ) as http:
                data = await voice.clip(conn, state.sealer, chunk, seq, http=http, settings=state.settings)
        except voice.VoiceError as exc:
            return json_fn(404, {"error": "no_clip", "detail": str(exc)})
        except (gdrive.DriveError, httpx.HTTPError) as exc:
            log.warning("voice clip failed: %s", str(exc)[:200])
            return json_fn(502, {"error": "drive", "detail": "谷歌网盘那边没取到这段录音"})
        return Response(data, media_type="audio/wav", headers={"Cache-Control": "no-store"})

    @api_wrap("write")
    async def api_review_sessions_merge(request: Request, who: Principal) -> Response:
        if not who.can("sealed"):
            return json_fn(403, {"error": "forbidden", "detail": "需要本人或封存权限"})
        b = await body_fn(request)
        if not isinstance(b, dict):
            return json_fn(400, {"error": "bad_request", "detail": "请求体需要是 JSON 对象"})
        raw_ids = b.get("session_ids")
        if not isinstance(raw_ids, list):
            return json_fn(400, {"error": "bad_request", "detail": "缺少 session_ids 列表"})
        async with state.pool.acquire() as conn:
            try:
                out = await merge_recording_sessions(
                    conn, state.sealer, state.settings, raw_ids, actor=who.actor,
                )
            except ReviewError as exc:
                return json_fn(exc.status_code, {"error": exc.code, "detail": exc.detail})
        if b.get("auto_organize") and out.get("merged_session_id"):
            mid = int(out["merged_session_id"])
            can_mail = who.can("mail")
            async def _bg_org() -> dict[str, Any]:
                def _st(st: str) -> None:
                    _ORGANIZING_STAGE[mid] = st
                try:
                    async with state.pool.acquire() as c2:
                        return await organize_recording_session(
                            c2, state.sealer, state.settings, mid, force_clean=True,
                            can_mail=can_mail, llm_transport=getattr(state, "llm_transport", None), on_stage=_st,
                        )
                finally:
                    _ORGANIZING_STAGE.pop(mid, None)
            _ORGANIZING_STAGE[mid] = "cleaning"
            t = asyncio.create_task(_bg_org())
            _ORGANIZING[mid] = t
            t.add_done_callback(lambda tt, k=mid: _ORGANIZING.pop(k, None) if _ORGANIZING.get(k) is tt else None)
            out["organizing"] = True
        return json_fn(200, out)

    @api_wrap("write")
    async def api_review_session_split(request: Request, who: Principal) -> Response:
        if not who.can("sealed"):
            return json_fn(403, {"error": "forbidden", "detail": "需要本人或封存权限"})
        sid = int(request.path_params["session_id"])
        b = await body_fn(request)
        if not isinstance(b, dict):
            return json_fn(400, {"error": "bad_request", "detail": "请求体需要是 JSON 对象"})
        split_cid = str(b.get("split_chunk_id") or "").strip()
        async with state.pool.acquire() as conn:
            try:
                out = await split_recording_session(
                    conn, state.sealer, state.settings, sid, split_cid, actor=who.actor,
                )
            except ReviewError as exc:
                return json_fn(exc.status_code, {"error": exc.code, "detail": exc.detail})
        return json_fn(200, out)

    @api_wrap("write")
    async def api_review_session_rename(request: Request, who: Principal) -> Response:
        if not who.can("sealed"):
            return json_fn(403, {"error": "forbidden", "detail": "需要本人或封存权限"})
        sid = int(request.path_params["session_id"])
        b = await body_fn(request)
        if not isinstance(b, dict):
            return json_fn(400, {"error": "bad_request", "detail": "请求体需要是 JSON 对象"})
        async with state.pool.acquire() as conn:
            try:
                out = await rename_recording_session(
                    conn, state.sealer, state.settings, sid, str(b.get("title") or ""), can_mail=who.can("mail"),
                )
            except ReviewError as exc:
                return json_fn(exc.status_code, {"error": exc.code, "detail": exc.detail})
        return json_fn(200, out)

    @api_wrap("write")
    async def api_review_apply_item(request: Request, who: Principal) -> Response:
        if not who.can("sealed"):
            return json_fn(403, {"error": "forbidden", "detail": "需要本人或封存权限"})
        b = await body_fn(request)
        if not isinstance(b, dict):
            return json_fn(400, {"error": "bad_request", "detail": "请求体需要是 JSON 对象"})
        async with state.pool.acquire() as conn:
            try:
                out = await apply_review_item(conn, state.brain.env(), who, b)
            except ReviewError as exc:
                return json_fn(exc.status_code, {"error": exc.code, "detail": exc.detail})
        return json_fn(200, out)

    @api_wrap("write")
    async def api_review_undo_item(request: Request, who: Principal) -> Response:
        if not who.can("sealed"):
            return json_fn(403, {"error": "forbidden", "detail": "需要本人或封存权限"})
        b = await body_fn(request)
        if not isinstance(b, dict):
            return json_fn(400, {"error": "bad_request", "detail": "请求体需要是 JSON 对象"})
        try:
            bid = int(b.get("butler_item_id") or 0)
        except (TypeError, ValueError):
            bid = 0
        if bid <= 0:
            return json_fn(400, {"error": "missing_id", "detail": "缺少有效的 butler_item_id"})
        async with state.pool.acquire() as conn:
            try:
                out = await undo_review_item(conn, state.brain.env(), who, bid)
            except ReviewError as exc:
                return json_fn(exc.status_code, {"error": exc.code, "detail": exc.detail})
        return json_fn(200, out)

    @api_wrap("sealed")
    async def api_review_place_anchors_list(request: Request, who: Principal) -> Response:
        del request, who
        async with state.pool.acquire() as conn:
            anchors = await review_footprints.load_place_anchors(conn, state.sealer)
        return json_fn(200, {"ok": True, "anchors": anchors})

    @api_wrap("write")
    async def api_review_place_anchors_save(request: Request, who: Principal) -> Response:
        if not who.can("sealed"):
            return json_fn(403, {"error": "forbidden", "detail": "需要本人或封存权限"})
        b = await body_fn(request)
        if not isinstance(b, dict):
            return json_fn(400, {"error": "bad_request", "detail": "请求体需要是 JSON 对象"})
        async with state.pool.acquire() as conn:
            try:
                anchor, anchors = await review_footprints.save_place_anchor(
                    conn, state.sealer, b, actor=who.actor
                )
            except ValueError as exc:
                return json_fn(400, {"error": "invalid_anchor", "detail": str(exc)})
        return json_fn(200, {"ok": True, "anchor": anchor, "anchors": anchors})

    @api_wrap("write")
    async def api_review_place_anchors_delete(request: Request, who: Principal) -> Response:
        if not who.can("sealed"):
            return json_fn(403, {"error": "forbidden", "detail": "需要本人或封存权限"})
        aid = str(request.path_params.get("anchor_id") or "").strip()
        if not aid:
            return json_fn(400, {"error": "missing_id", "detail": "缺少地点锚点 ID"})
        async with state.pool.acquire() as conn:
            deleted, anchors = await review_footprints.delete_place_anchor(
                conn, state.sealer, aid, actor=who.actor
            )
        if not deleted:
            return json_fn(404, {"error": "not_found", "detail": "未找到该常用地点"})
        return json_fn(200, {"ok": True, "deleted": True, "anchors": anchors})

    return [
        Route("/api/space/review/daily", api_review_daily, methods=["GET"]),
        Route("/api/space/review/footprints", api_review_footprints, methods=["GET"]),
        Route("/api/space/review/place-anchors", api_review_place_anchors_list, methods=["GET"]),
        Route("/api/space/review/place-anchors", api_review_place_anchors_save, methods=["POST"]),
        Route("/api/space/review/place-anchors/{anchor_id:str}", api_review_place_anchors_delete, methods=["DELETE"]),
        Route("/api/space/review/rhythm", api_review_rhythm, methods=["GET"]),
        Route("/api/space/review/sessions", api_review_sessions_list, methods=["GET"]),
        Route("/api/space/review/sessions/merge", api_review_sessions_merge, methods=["POST"]),
        Route("/api/space/review/audio/trends", api_review_audio_trends, methods=["GET"]),
        Route("/api/space/review/sessions/{session_ref:str}", api_review_session_get, methods=["GET"]),
        Route("/api/space/review/sessions/{session_id:int}/analyze", api_review_session_analyze, methods=["POST"]),
        Route("/api/space/review/sessions/{session_id:int}/clean", api_review_session_clean, methods=["POST"]),
        Route("/api/space/review/sessions/{session_id:int}/organize", api_review_session_organize, methods=["POST"]),
        Route("/api/space/review/sessions/{session_id:int}/split", api_review_session_split, methods=["POST"]),
        Route("/api/space/review/sessions/{session_id:int}/rename", api_review_session_rename, methods=["POST"]),
        Route("/api/space/review/bind-speaker", api_review_bind_speaker, methods=["POST"]),
        Route("/api/space/review/voices", api_review_voices, methods=["GET"]),
        Route("/api/space/review/voices/clip", api_review_voice_clip, methods=["GET"]),
        Route("/api/space/review/voices/{voice_id:int}", api_review_voice_confirm, methods=["POST"]),
        Route("/api/space/review/apply-item", api_review_apply_item, methods=["POST"]),
        Route("/api/space/review/undo-item", api_review_undo_item, methods=["POST"]),
    ]
