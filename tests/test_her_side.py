"""计划阶段 2.6（用户 11-16 选了「A 右侧面板」，年轮 ref）：整页对话右边「她这边」。
一个接口给齐：这段对话带着的页面、她挂着的事（这段对话里答应回来看的排前面）、她在不在线在不在忙、她做过的东西（这段里给的作品在前）。"""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone

import pytest
from starlette.testclient import TestClient

from hakoniwa import gdrive_ops, heart, plain_chat, server, t3_dispatch
from hakoniwa import confirm_cards as butler_items

from test_butler import FakeLLM, make_brain


async def _thread(c, sealer):
    tid = await c.fetchval("INSERT INTO chat_threads(title) VALUES ($1) RETURNING id", sealer.seal("中期发表的准备"))
    parent = None
    rows = [("user", "下周二组会改时间了吗？", {"app_label": "日历", "title": "11 月 18 日"}),
            ("assistant", "改了，改到 15 点。", None),
            ("user", "这个月花了多少？", {"app_label": "个人生活账", "title": "个人生活账"}),
            ("assistant", "我做了一张小表。", None),
            ("user", "那组会呢？", {"app_label": "日历", "title": "11 月 18 日"})]
    for role, text, focus in rows:
        parts = [{"type": "text", "text": text}] + ([{"type": "page", "slug": "spend-nov"}] if text.startswith("我做了") else [])
        parent = await c.fetchval("""INSERT INTO chat_messages(thread_id, parent_id, role, speaker, parts, status, finished_at, focus)
                                     VALUES ($1, $2, $3, $4, $5, 'done', now(), $6) RETURNING id""",
                                  tid, parent, role, "user" if role == "user" else "nijika", plain_chat._seal_parts(sealer, parts),
                                  sealer.seal(json.dumps(focus, ensure_ascii=False)) if focus else "")
    return tid


@pytest.mark.asyncio(loop_scope="session")
async def test_her_side_gathers_topics_remembers_and_made(pool, clean, settings):
    brain, _ = await make_brain(pool, settings, FakeLLM())
    sealer = brain.env().sealer
    async with pool.acquire() as c:
        tid = await _thread(c, sealer)
        other = await c.fetchval("INSERT INTO chat_threads(title) VALUES ($1) RETURNING id", sealer.seal("别的"))
        far = await heart.add(c, sealer, "user", "user:netflix", "Netflix 续费币种")
        near = await heart.add(c, sealer, "user", "user:slides", "中期发表的幻灯片")
        loose = await heart.add(c, sealer, "user", "user:gym", "健身房的会员")
        soon = datetime.now(timezone.utc) + timedelta(days=1)
        await c.execute("UPDATE concerns SET next_look=$2, tell_thread=$3 WHERE id=$1", near, soon, tid)
        await c.execute("UPDATE concerns SET next_look=$2, tell_thread=$3 WHERE id=$1", far, soon - timedelta(hours=12), other)
        await c.execute("INSERT INTO sanctuary_creations(slug, title, code_html) VALUES ('spend-nov', '11 月开销小表', '<p>x</p>'), ('tea', '泡茶计时', '<p>y</p>')")
        side = await plain_chat.her_side(c, sealer, tid)
        assert [t["label"] for t in side["topics"]] == ["日历 · 11 月 18 日", "个人生活账"]          # 新的在前、同一个只列一次、标题和应用同名只写一个
        assert [r["title"] for r in side["remembers"]] == ["中期发表的幻灯片", "Netflix 续费币种", "健身房的会员"]   # 这段里答应的在前，再按回看时间
        assert side["remembers"][0]["here"] is True and side["remembers"][0]["next_look"] and side["remembers"][2]["next_look"] is None
        assert [m["name"] for m in side["made"]] == ["11 月开销小表"]   # 只列本段对话引用的作品，不再拿全库自留地回填
        assert side["her"]["busy"] is False and "online" in side["her"]
        fresh = await plain_chat.her_side(c, sealer, None)                                         # 新对话：没有页面，也不回填自留地展示作品
        assert fresh["topics"] == [] and fresh["made"] == [] and fresh["remembers"][0]["here"] is False
        assert loose


@pytest.mark.asyncio(loop_scope="session")
async def test_her_side_endpoint(pool, clean, settings):
    brain, _ = await make_brain(pool, settings, FakeLLM())
    async with pool.acquire() as c:
        tid = await _thread(c, brain.env().sealer)
    h = {"Origin": settings.origin}
    with TestClient(server.build_app(settings.model_copy(update={"dev_owner": True})), client=("127.0.0.1", 5000)) as tc:
        r = tc.get(f"/api/chat/side?thread={tid}", headers=h)
        assert r.status_code == 200, r.text
        assert r.json()["topics"][0]["label"] == "日历 · 11 月 18 日"
        assert tc.get("/api/chat/side", headers=h).json()["topics"] == []
        assert tc.get("/api/chat/side?thread=abc", headers=h).status_code == 400


def test_her_side_frontend_pieces():
    """「她这边」和「在看」标签的前端：ask-view.js 的 topicOf（台面、整页本身不出标签）；React 包里有这一栏、收起开关和标签；
    11-16 在 ?try=her-side、?try=pins 的地址线上验过后默认打开。"""
    import subprocess
    from pathlib import Path
    root = Path(__file__).parents[1]
    r = subprocess.run(["node", str(root / "tests" / "space_ask_topic_behavior.mjs")], capture_output=True, text=True, timeout=60)
    assert r.returncode == 0, (r.stdout + r.stderr)[-3000:]
    view = (root / "hakoniwa" / "static" / "space" / "ask-view.js").read_text(encoding="utf-8")
    assert "herSide: true" in view and "pins: true" in view and "if (topic) app.setTopic(topic)" in view
    src = (root / "frontend" / "src" / "ask.tsx").read_text(encoding="utf-8")
    assert "HerSidePanel" in src and "ask-her-open" in src and "store.setTopic(null)" in src and "LiveTasksBar" in src
    bundle = (root / "hakoniwa" / "static" / "agent-ui" / "ask.js").read_text(encoding="utf-8")
    assert "/api/chat/side" in bundle and "ask-her" in bundle and "ask-tasks" in bundle, "改了 frontend/src 要重新 node build.mjs"


def test_her_side_mobile_drawer_behavior():
    """手机端（390x844）顶栏上下文按钮 + 右侧抽屉 + 自动收起与桌面（1280x800）三栏回归。"""
    import subprocess
    from pathlib import Path
    root = Path(__file__).parents[1]
    r = subprocess.run(
        ["node", str(root / "tests" / "ask_mobile_her_side.mjs")],
        capture_output=True, text=True, timeout=120,
    )
    assert r.returncode == 0, (r.stdout + r.stderr)[-3000:]


@pytest.mark.asyncio(loop_scope="session")
async def test_her_side_reports_live_stalled_and_interrupted_background_tasks(pool, clean, settings, monkeypatch):
    brain, _ = await make_brain(pool, settings, FakeLLM())
    sealer = brain.env().sealer
    now = datetime.now(timezone.utc)
    fake_drive_jobs = [
        {
            "ok": True, "job_id": "drv-run", "status": "running", "alive": True,
            "src_email": "a@example.com", "dst_email": "b@example.com", "dest_folder": "谷歌云盘转存",
            "total_files": 40, "processed": 10, "copied": 8, "copied_bytes": 50 * 1024 * 1024,
            "already_exists": 2, "skipped_count": 0, "failed_count": 0, "error": "",
            "started_at": (now - timedelta(minutes=2)).isoformat(),
            "updated_at": (now - timedelta(seconds=15)).isoformat(), "finished_at": "",
        },
        {
            "ok": True, "job_id": "drv-dead", "status": "running", "alive": False,
            "src_email": "a@example.com", "dst_email": "b@example.com", "dest_folder": "旧转存任务",
            "total_files": 20, "processed": 2, "copied": 2, "copied_bytes": 4 * 1024 * 1024,
            "already_exists": 0, "skipped_count": 1, "failed_count": 0, "error": "",
            "started_at": (now - timedelta(hours=3)).isoformat(),
            "updated_at": (now - timedelta(hours=2)).isoformat(), "finished_at": "",
        },
    ]
    async def _fake_drive_jobs(_conn, limit=10):
        return fake_drive_jobs[:limit]

    monkeypatch.setattr(gdrive_ops, "list_transfer_jobs", _fake_drive_jobs)

    async with pool.acquire() as c:
        tid = await c.fetchval("INSERT INTO chat_threads(title) VALUES ($1) RETURNING id", sealer.seal("谷歌云盘跨账号转存"))
        run_id = await c.fetchval(
            "INSERT INTO butler_runs(job, trigger, status) VALUES ('ask', 'owner', 'done') RETURNING id"
        )
        await c.execute(
            """INSERT INTO chat_messages(thread_id, role, speaker, parts, status, run_id, finished_at)
               VALUES ($1, 'assistant', 'nijika', $2, 'done', $3, now())""",
            tid, plain_chat._seal_parts(sealer, [{"type": "text", "text": "已安排修复"}]), run_id,
        )
        # 1) 本话题派活：超过 25 分钟无进展 → stalled
        stalled_id = await butler_items.create(
            c, sealer, run_id=run_id, key="dispatch:stalled-1", mode="done", kind="派活",
            title="修复云盘大文件跳过", why="",
            action={"type": "dispatch", "project": "箱庭", "task": "修大文件", "to": "t3-wsl", "mode": "worktree_dev"},
            status="accepted", exec_={"state": "sent", "hand": "t3-wsl", "project": "箱庭"},
        )
        await c.execute(
            "UPDATE butler_items SET created_at=now() - interval '40 minutes', decided_at=now() - interval '40 minutes' WHERE id=$1",
            stalled_id,
        )
        # 2) 另一条带交付单的派活：等待用户点头 → waiting + deliverable_id
        wait_id = await butler_items.create(
            c, sealer, run_id=None, key="dispatch:wait-1", mode="done", kind="派活",
            title="优化抽卡工坊样式", why="",
            action={"type": "dispatch", "project": "抽卡工坊", "task": "调样式", "to": "t3-wsl", "mode": "worktree_dev"},
            status="accepted", exec_={"state": "running", "hand": "t3-wsl", "project": "抽卡工坊"},
        )
        dv_id = await c.fetchval(
            """INSERT INTO dev_deliverables(event_id, item_id, project, title, summary, branch, test_passed, state)
               VALUES ('ev-wait-1', $1, '抽卡工坊', '抽卡工坊细节优化', '已改完', 'feat/gacha', 12, 'ready') RETURNING id""",
            wait_id,
        )
        # 3) 独立活跃 T3 自动化线程
        await t3_dispatch.save_t3_active_threads(
            c, host="wsl", actor="probe",
            threads=[{"thread_id": "th-99", "title": "虹夏派活 · 修转存续传", "project": "年轮", "branch": "fix/resume", "is_dispatch": True}],
        )

        side = await plain_chat.her_side(c, sealer, tid)
        tasks = side["tasks"]
        assert side["tasks_sampled_at"]
        by_id = {t["id"]: t for t in tasks}

        # 云盘转存：活着的有进度条，协程不在的标为已中断
        assert by_id["gdrive:drv-run"]["phase"] == "running"
        assert by_id["gdrive:drv-run"]["progress"] == 0.25
        assert by_id["gdrive:drv-run"]["progress_label"] == "10/40"
        assert by_id["gdrive:drv-run"]["here"] is True
        assert by_id["gdrive:drv-dead"]["phase"] == "failed"
        assert by_id["gdrive:drv-dead"]["stale"] is True
        assert "中断" in by_id["gdrive:drv-dead"]["status_text"]

        # 本话题超期无进展派活：标为 stalled 且 here=True
        stalled_t = by_id[f"dispatch:{stalled_id}"]
        assert stalled_t["phase"] == "stalled" and stalled_t["stale"] is True and stalled_t["here"] is True

        # 待确认交付单：带 deliverable_id 与 waiting 状态
        wait_t = by_id[f"dispatch:{wait_id}"]
        assert wait_t["phase"] == "waiting" and wait_t["deliverable_id"] == dv_id and "12 项检查通过" in wait_t["detail"]

        # 独立 T3 自动化线程可见
        assert by_id["t3:th-99"]["phase"] == "waiting"  # 活跃列表无设备执行证据
        assert by_id["t3:th-99"]["here"] is False

        assert tasks[0]["id"] == "gdrive:drv-run"

        other_tid = await c.fetchval(
            "INSERT INTO chat_threads(title) VALUES ($1) RETURNING id", sealer.seal("今天的日程")
        )
        other_side = await plain_chat.her_side(c, sealer, other_tid)
        other_drive = next(t for t in other_side["tasks"] if t["id"] == "gdrive:drv-run")
        assert other_drive["here"] is False


@pytest.mark.asyncio(loop_scope="session")
async def test_her_side_skips_cancelled_gdrive_job_without_scanning_items(pool, clean, settings):
    """回归（2026-11-28）：已取消的云盘转存任务不进入对话侧栏，且 list_transfer_jobs 不扫其明细表。"""
    brain, _ = await make_brain(pool, settings, FakeLLM())
    sealer = brain.env().sealer
    async with pool.acquire() as c:
        await c.execute(
            """INSERT INTO gdrive_transfer_jobs
               (job_id, src_email, dst_email, src_folder_id, dest_folder, status, scan_complete, started_at, updated_at, finished_at)
               VALUES ('drv-cancel-1', 'a@example.com', 'b@example.com', 'root', '旧取消目录', 'cancelled', true,
                       now() - interval '5 days', now() - interval '5 days', now() - interval '5 days')"""
        )
        await c.execute(
            """INSERT INTO gdrive_transfer_items
               (job_id, seq, src_id, parent_src_id, item_type, name, target_name, rel_path, src_size, status)
               VALUES ('drv-cancel-1', 1, 'f1', 'root', 'file', 'a.js', 'a.js', 'node_modules/a.js', 100, 'pending')"""
        )
        jobs = await gdrive_ops.list_transfer_jobs(c, limit=6)
        cancelled = next(j for j in jobs if j["job_id"] == "drv-cancel-1")
        assert cancelled["status"] == "cancelled" and cancelled["total_files"] == 0 and cancelled["cache_noise_files"] == 0
        side = await plain_chat.her_side(c, sealer, None)
        assert not any(t["id"] == "gdrive:drv-cancel-1" for t in side["tasks"])
