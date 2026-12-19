"""有时间范围的经历回忆纳入已授权周报（周回顾）证据回归测试。

覆盖：
1. 有证据：按事件覆盖窗（含默认 7 天窗与标题显式周期、含周日写入覆盖周中查询）纳入周回顾，保留 brief:<id> 出处；
2. 无证据：查询窗外周报不混入、无时间范围不相关查询不误灌、非周回顾简报不误纳、返回 note 要求无证据不编细节；
3. 权限隔离：缺 sealed、work 分舱、外部受限角色与桥接作用域收窄均严禁读取周回顾，不扩大数据权限。
"""

from __future__ import annotations

from datetime import date, datetime, timezone
from types import SimpleNamespace

import pytest

from hakoniwa import nijika_bridge, nijika_mcp, persona_runtime, sense_distill
from hakoniwa.auth import Principal
from hakoniwa.seal import Sealer


def _st(pool, sealer, settings):
    return SimpleNamespace(
        pool=pool,
        sealer=sealer,
        settings=settings,
        brain=SimpleNamespace(
            today_fn=lambda: date(2026, 8, 9),
            now_fn=lambda: datetime(2026, 8, 9, 12, 0, tzinfo=timezone.utc),
            settings=settings,
        ),
    )


def _owner_or_nijika(*scopes: str) -> Principal:
    return Principal(kind="key", name="nijika-home", scopes=frozenset(scopes), via="test")


async def _insert_brief(conn, sealer: Sealer, *, kind: str, on_date: date, title: str, body: str) -> int:
    return int(
        await conn.fetchval(
            """INSERT INTO briefs(kind, on_date, title, body)
               VALUES ($1, $2, $3, $4) RETURNING id""",
            kind,
            on_date,
            sealer.seal(title),
            sealer.seal(body),
        )
    )


@pytest.mark.asyncio(loop_scope="session")
async def test_time_range_experience_recall_includes_authorized_weekly_brief_with_provenance(pool, clean, settings):
    sealer = Sealer(settings.seal_key.get_secret_value())
    async with pool.acquire() as conn:
        bid_target = await _insert_brief(
            conn,
            sealer,
            kind="周回顾",
            on_date=date(2026, 8, 9),
            title="8/3–8/9 周回顾",
            body="8/5–6 家里路由器主板烧毁，连夜换机并重新配置内网路由，把所有服务拉了起来。",
        )
        # 另一周的周回顾与同周早报，前者不在查询窗，后者不是周回顾
        bid_prev = await _insert_brief(
            conn,
            sealer,
            kind="周回顾",
            on_date=date(2026, 8, 2),
            title="7/27–8/2 周回顾",
            body="7/29 去图书馆整理了文献笔记。",
        )
        await _insert_brief(
            conn,
            sealer,
            kind="早报",
            on_date=date(2026, 8, 6),
            title="8/6 早报",
            body="今天天气晴朗。",
        )

    st = _st(pool, sealer, settings)
    who = _owner_or_nijika("read", "sealed", "mail", "nijika")

    # 1. 查询词是开放情绪问法（正文里没有「闹心」二字），且仅传 domains=["journal", "nenrin"] + 时间窗
    out = await nijika_mcp.nijika_recall_op(
        st,
        who,
        query="这周最闹心的事",
        domains=["journal", "nenrin"],
        from_day="2026-08-03",
        to_day="2026-08-09",
        use_semantic=False,
        limit=8,
    )
    brief_hits = [h for h in out["hits"] if h["domain"] == "briefs"]
    assert len(brief_hits) == 1
    bh = brief_hits[0]
    assert bh["ref"] == f"brief:{bid_target}"
    assert bh["trust"] == "nijika_digest"
    assert bh["witness"] == "weekly_brief"
    assert bh["match"] == "time_range"
    assert bh["event_window"] == {"from": "2026-08-03", "to": "2026-08-09"}
    assert bh["verify"]["via"] == "briefs" and bh["verify"]["brief_id"] == bid_target
    assert "路由器主板烧毁" in bh["excerpt"]
    assert all(h["ref"] != f"brief:{bid_prev}" for h in brief_hits)
    assert "不" in out["note"] and "没想起来" in out["note"]

    # 2. 按事件时间判断：查周中 8/5–8/6，仍能命中周日 8/9 写好的周回顾
    midweek = await nijika_mcp.nijika_recall_op(
        st,
        who,
        query="那两天出了什么意外",
        from_day="2026-08-05",
        to_day="2026-08-06",
        use_semantic=False,
        limit=8,
    )
    mid_refs = [h["ref"] for h in midweek["hits"] if h["domain"] == "briefs"]
    assert mid_refs == [f"brief:{bid_target}"]


@pytest.mark.asyncio(loop_scope="session")
async def test_weekly_brief_explicit_period_and_multi_domain_limit_protection(pool, clean, settings):
    sealer = Sealer(settings.seal_key.get_secret_value())
    async with pool.acquire() as conn:
        # 周二补写上周（8/3–8/9）周回顾：按标题显式事件窗判断，不误落进 8/10–8/12
        bid_late = await _insert_brief(
            conn,
            sealer,
            kind="周回顾",
            on_date=date(2026, 8, 11),
            title="8/3–8/9 补写周回顾",
            body=(
                "开头总览：这周推进了若干杂事。\n\n"
                + ("日常记录占位段落。" * 220)
                + "\n\n8/7 实验室设备故障导致数据重采，折腾了一整晚。"
            ),
        )
        # 插入多篇同周日记，验证 domains=["journal", "briefs"] 在 limit 较小时不会把周报挤掉
        for day_i in range(3, 8):
            await conn.execute(
                "INSERT INTO journal(on_date, mood, body, created_by) VALUES ($1, $2, $3, 'test')",
                date(2026, 8, day_i),
                3,
                sealer.seal(f"8/{day_i} 普通日常记录：今天也处理了实验和杂事。"),
            )

    st = _st(pool, sealer, settings)
    who = _owner_or_nijika("read", "sealed", "nijika")

    # 查 8/10–8/12：虽然 on_date=8/11，但事件时间窗是 8/3–8/9，绝不误命
    miss = await nijika_mcp.nijika_recall_op(
        st,
        who,
        query="这几天发生了什么",
        domains=["briefs"],
        from_day="2026-08-10",
        to_day="2026-08-12",
        use_semantic=False,
    )
    assert miss["hits"] == []

    # 查整周 + 窄 limit=2，同时查 journal 与 briefs：5 篇日记命中也不会把周报挤掉，且长周报保住 8/7 关键段
    hit_out = await nijika_mcp.nijika_recall_op(
        st,
        who,
        query="实验",
        domains=["journal", "briefs"],
        from_day="2026-08-03",
        to_day="2026-08-09",
        use_semantic=False,
        limit=2,
    )
    doms = [h["domain"] for h in hit_out["hits"]]
    assert set(doms) == {"journal", "briefs"} and len(hit_out["hits"]) == 2
    bh = next(h for h in hit_out["hits"] if h["domain"] == "briefs")
    assert bh["ref"] == f"brief:{bid_late}"
    assert bh["completeness"] == "truncated"
    assert "设备故障" in bh["excerpt"]


@pytest.mark.asyncio(loop_scope="session")
async def test_weekly_brief_recall_empty_when_no_evidence_in_range_or_unmatched(pool, clean, settings):
    sealer = Sealer(settings.seal_key.get_secret_value())
    async with pool.acquire() as conn:
        await _insert_brief(
            conn,
            sealer,
            kind="周回顾",
            on_date=date(2026, 8, 9),
            title="8/3–8/9 周回顾",
            body="8/5 整理了旧相册并修了台灯。",
        )

    st = _st(pool, sealer, settings)
    who = _owner_or_nijika("read", "sealed", "nijika")

    # 1. 查询无周报的历史时间窗：必须为空，不得借用其它周的周报凑数
    empty_window = await nijika_mcp.nijika_recall_op(
        st,
        who,
        query="那周最烦的事",
        from_day="2026-06-01",
        to_day="2026-06-07",
        use_semantic=False,
    )
    assert empty_window["hits"] == []
    assert empty_window["hit_count"] == 0

    # 2. 非法倒置区间返回空
    inverted = await nijika_mcp.nijika_recall_op(
        st,
        who,
        query="台灯",
        domains=["briefs"],
        from_day="2026-08-09",
        to_day="2026-08-03",
        use_semantic=False,
    )
    assert inverted["hits"] == []

    # 3. 无时间范围时，不相关的词不会把历史周报无条件塞进来；匹配关键词才返回
    unmatched = await nijika_mcp.nijika_recall_op(
        st,
        who,
        query="量子纠缠实验",
        domains=["briefs"],
        use_semantic=False,
    )
    assert unmatched["hits"] == []

    matched = await nijika_mcp.nijika_recall_op(
        st,
        who,
        query="台灯",
        domains=["briefs"],
        use_semantic=False,
    )
    assert len(matched["hits"]) == 1 and matched["hits"][0]["match"] in ("exact", "keyword")


@pytest.mark.asyncio(loop_scope="session")
async def test_weekly_brief_recall_never_expands_permissions(pool, clean, settings):
    sealer = Sealer(settings.seal_key.get_secret_value())
    async with pool.acquire() as conn:
        await _insert_brief(
            conn,
            sealer,
            kind="周回顾",
            on_date=date(2026, 8, 9),
            title="8/3–8/9 周回顾",
            body="私密记录：这周处理了个人账务与家事。",
        )

    st = _st(pool, sealer, settings)

    # 1. 缺少 sealed 的 key（即使有 read/mail/write）：显式查 briefs 被 403 拒绝；全库查 briefs 进入 withheld_domains
    no_sealed = Principal(kind="key", name="ext-reader", scopes=frozenset({"read", "mail", "write", "nijika"}), via="test")
    with pytest.raises(PermissionError, match="sealed"):
        await nijika_mcp.nijika_recall_op(
            st, no_sealed, query="这周最闹心的事", domains=["briefs"], from_day="2026-08-03", to_day="2026-08-09", use_semantic=False
        )
    res_no_sealed = await nijika_mcp.nijika_recall_op(
        st, no_sealed, query="这周最闹心的事", from_day="2026-08-03", to_day="2026-08-09", use_semantic=False
    )
    assert "briefs" in (res_no_sealed.get("withheld_domains") or [])
    assert all(h["domain"] != "briefs" for h in res_no_sealed["hits"])

    # 2. work 分舱：即便主脑持有 sealed，也不得读取 briefs（显式拒绝，默认查也不返回）
    full_key = _owner_or_nijika("read", "sealed", "mail", "nijika")
    async with pool.acquire() as conn:
        tid = await nijika_bridge.enqueue_task(
            conn, sealer, task_kind="user_chat", sender="owner", job="ask", prompt="工作查询",
            context={"scope": "work"},
        )
        await conn.execute("UPDATE nijika_inbox SET bridge_status='claimed', claimed_at=now() WHERE id=$1", tid)
        await conn.execute("UPDATE nijika_bridge_state SET busy_task_id=$1, busy_run_id=NULL, last_seen_at=now() WHERE id=1", tid)
    try:
        with pytest.raises(PermissionError, match="work"):
            await nijika_mcp.nijika_recall_op(
                st, full_key, query="这周最闹心的事", domains=["briefs"], from_day="2026-08-03", to_day="2026-08-09", use_semantic=False
            )
        work_res = await nijika_mcp.nijika_recall_op(
            st, full_key, query="这周最闹心的事", from_day="2026-08-03", to_day="2026-08-09", use_semantic=False
        )
        assert "briefs" in (work_res.get("withheld_domains") or [])
        assert all(h["domain"] != "briefs" for h in work_res["hits"])
    finally:
        async with pool.acquire() as conn:
            await conn.execute("UPDATE nijika_inbox SET bridge_status='done' WHERE id=$1", tid)
            await conn.execute("UPDATE nijika_bridge_state SET busy_task_id=NULL, busy_run_id=NULL WHERE id=1")

    # 3. 桥接调用方作用域收窄：主脑钥匙带 sealed，但外部调用方 _caller_scopes 不含 sealed -> 严禁读周报
    async with pool.acquire() as conn:
        tid_narrow = await nijika_bridge.enqueue_task(
            conn, sealer, task_kind="user_chat", sender="key:ext-no-sealed", job="ask", prompt="查这周经历",
            context={"_caller_scopes": ["read", "mail"]},
        )
        await conn.execute("UPDATE nijika_inbox SET bridge_status='claimed', claimed_at=now() WHERE id=$1", tid_narrow)
        await conn.execute("UPDATE nijika_bridge_state SET busy_task_id=$1, busy_run_id=NULL, last_seen_at=now() WHERE id=1", tid_narrow)
    try:
        with pytest.raises(PermissionError, match="sealed"):
            await nijika_mcp.nijika_recall_op(
                st, full_key, query="这周最闹心的事", domains=["briefs"], from_day="2026-08-03", to_day="2026-08-09", use_semantic=False
            )
        narrow_res = await nijika_mcp.nijika_recall_op(
            st, full_key, query="这周最闹心的事", from_day="2026-08-03", to_day="2026-08-09", use_semantic=False
        )
        assert "briefs" in (narrow_res.get("withheld_domains") or [])
        assert all(h["domain"] != "briefs" for h in narrow_res["hits"])
    finally:
        async with pool.acquire() as conn:
            await conn.execute("UPDATE nijika_inbox SET bridge_status='done' WHERE id=$1", tid_narrow)
            await conn.execute("UPDATE nijika_bridge_state SET busy_task_id=NULL, busy_run_id=NULL WHERE id=1")

    # 4. 外部角色 persona_runtime 仍严禁访问 briefs
    ok_persona, reason = persona_runtime.is_mcp_call_allowed(
        {"shared_memory_read", "projects_read"},
        "hakoniwa_nijika_recall",
        {"query": "这周最闹心的事", "domains": ["briefs"], "from_day": "2026-08-03", "to_day": "2026-08-09"},
    )
    assert not ok_persona and "projects/nenrin" in reason

    # 5. 正文开头出现单件事 2 天短日期区间（如 8/5–6）不得把整周事件窗错误收窄
    assert sense_distill._weekly_brief_window(
        date(2026, 8, 9), "周回顾", "8/5–6 发生了一件事，其余几天正常推进。"
    ) == (date(2026, 8, 3), date(2026, 8, 9))
