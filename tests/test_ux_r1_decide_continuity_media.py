"""第 1 轮第 2 组（流程与连续性线）系统性根治回归测试。

覆盖清单：
1. 「等你定 / 台面」暂停尊重单一收口 + 工坊失败死卡净空 + 办结凭据诚实化；
2. 旧附件 recall 正文召回 + _page_turns 跨轮滑窗不断链 + observe_incremental 主分支链提取；
3. 看图页「我的图」缺失静态壁纸过滤、真实计数与破图卸载重排（保留 wallpaper-data.js 原定义）；
4. 放映厅播完并发竞态收敛 + 媒体显式写操作失败回滚与中文错误提示。
"""

from __future__ import annotations

import json
import subprocess
import uuid
from datetime import date, datetime, timezone
from pathlib import Path

import pytest

from hakoniwa import (
    action_lifecycle,
    atelier,
    card_actions,
    confirm_cards,
    context_builder,
    desk_pack,
    heart,
    nijika_mcp,
    plain_chat,
    sense_distill,
)
from hakoniwa.auth import Principal
from hakoniwa.seal import Sealer

ROOT = Path(__file__).resolve().parents[1]
TODAY = date(2026, 12, 4)
OWNER = Principal(kind="owner", name="owner", scopes=frozenset({"read", "write", "sealed", "mail", "nijika"}))


@pytest.fixture
def seal(settings) -> Sealer:
    return Sealer(settings.seal_key.get_secret_value())


@pytest.mark.asyncio(loop_scope="session")
async def test_decide_pause_filtering_workshop_dead_cards_and_desk_pack(pool, clean, settings, seal):
    async with pool.acquire() as c:
        # 1) 项目摘要：1 个 active，1 个 paused，1 个 archived
        await c.execute(
            """INSERT INTO project_digests(project, status, stage_summary, pending_decisions)
               VALUES ('活跃主线', 'active', '正在推进', '["定方案"]'::jsonb),
                      ('旧实验分支', 'paused', '暂时搁置', '["清旧配置"]'::jsonb),
                      ('归档旧项', 'archived', '已归档', '[]'::jsonb)"""
        )
        # 2) 暂停目标与暂停挂念
        paused_gid = await c.fetchval(
            "INSERT INTO goals(title, area, status, created_by) VALUES ('学吹小号', '生活', '暂停', 'owner') RETURNING id"
        )
        active_gid = await c.fetchval(
            "INSERT INTO goals(title, area, status, created_by) VALUES ('日语N1', '学习', '进行中', 'owner') RETURNING id"
        )
        await heart.add(c, seal, "user", "c:paused-one", "暂停的挂念", "先放一放")
        await c.execute("UPDATE concerns SET status = 'paused' WHERE key = 'c:paused-one'")

        # 创建各类待定建议卡
        await confirm_cards.create(
            c, seal, run_id=None, key="card:paused-proj-act", mode="suggested", kind="派活",
            title="清理分支脚本", why="旧待办",
            action={"type": "dispatch", "project": "旧实验分支", "task": "clean"}, status="open",
        )
        await confirm_cards.create(
            c, seal, run_id=None, key="proj:归档旧项:todo", mode="suggested", kind="待办",
            title="归档项目遗留", why="旧待办", action={"type": "none"}, status="open",
        )
        await confirm_cards.create(
            c, seal, run_id=None, key="card:paused-goal-ck", mode="suggested", kind="目标",
            title="练习音阶", why="旧建议", action={"type": "none"}, status="open",
            concern_key=f"goal:{paused_gid}",
        )
        await confirm_cards.create(
            c, seal, run_id=None, key="card:paused-goal-act", mode="suggested", kind="目标",
            title="拆解小号步骤", why="旧建议",
            action={"type": "goal_steps_add", "goal_id": int(paused_gid), "steps": [{"title": "买谱"}]},
            status="open",
        )
        await confirm_cards.create(
            c, seal, run_id=None, key="card:paused-concern", mode="suggested", kind="叩问",
            title="那件挂念还要看吗", why="旧叩问",
            action={"type": "inquire", "options": ["看", "不看"]}, status="open",
            concern_key="c:paused-one",
        )

        # 3) 工坊内部非待验收态（gate_failed / needs_fix / conflict_blocked / running / reviewing / failed）死卡
        for idx, bad_state in enumerate(("gate_failed", "needs_fix", "failed", "conflict_blocked", "running", "reviewing")):
            dead_iid = await confirm_cards.create(
                c, seal, run_id=None, key=f"card:ws-dead-{idx}", mode="suggested", kind="待办",
                title=f"门禁检查未过 ({bad_state})，等你拿主意", why="工坊内部态",
                action={"type": "none"}, status="open",
            )
            await c.execute(
                """INSERT INTO dev_deliverables(event_id, item_id, project, title, state)
                   VALUES ($1, $2, '箱庭', $3, $4)""",
                f"ev-dead-{idx}", dead_iid, f"交付-{bad_state}", bad_state,
            )

        # 4) 真正该留在「等你定」的两张有效卡：1 张活跃目标卡 + 1 张 ready 待验收交付关联卡
        keep_goal_iid = await confirm_cards.create(
            c, seal, run_id=None, key="card:active-goal", mode="suggested", kind="目标",
            title="刷一套N1真题", why="本周计划",
            action={"type": "goal_steps_add", "goal_id": int(active_gid), "steps": [{"title": "听力"}]},
            status="open",
        )
        keep_ready_iid = await confirm_cards.create(
            c, seal, run_id=None, key="card:ws-ready", mode="suggested", kind="待办",
            title="界面改好了等你验收", why="门禁已全绿",
            action={"type": "dev_merge", "deliverable_id": 1}, status="open",
        )
        ready_did = await c.fetchval(
            """INSERT INTO dev_deliverables(event_id, item_id, project, title, state)
               VALUES ('ev-ready-ok', $1, '活跃主线', '正常待验收交付', 'ready') RETURNING id""",
            keep_ready_iid,
        )
        await c.execute(
            "UPDATE butler_items SET action = $2, targets = $3 WHERE id = $1",
            keep_ready_iid,
            seal.seal(json.dumps({"type": "dev_merge", "deliverable_id": int(ready_did)})),
            [f"dev_merge:{int(ready_did)}"],
        )

        pend = await confirm_cards.pending(c, seal, TODAY)
        pend_ids = [it["id"] for it in pend]
        assert set(pend_ids) == {keep_goal_iid, keep_ready_iid}
        assert await confirm_cards.decision_open_count(c, TODAY) == 2
        assert await confirm_cards.decision_open_count(c, TODAY, seal) == 2

    # 5) desk_pack 过滤 paused/archived 项目并带 status；nijika_mcp 显式返回项目 status
    pack = await desk_pack.build(pool, seal, now_dt=datetime(2026, 12, 4, 9, 0, tzinfo=timezone.utc), today_d=TODAY)
    proj_names = [p["project"] for p in pack["projects"]]
    assert "活跃主线" in proj_names
    assert "旧实验分支" not in proj_names and "归档旧项" not in proj_names
    assert all(p.get("status") == "active" for p in pack["projects"])

    class _DummyBrain:
        today_fn = staticmethod(lambda: TODAY)
        now_fn = staticmethod(lambda: datetime(2026, 12, 4, 9, 0, tzinfo=timezone.utc))

    class _DummyState:
        def __init__(self):
            self.pool = pool
            self.sealer = seal
            self.settings = settings
            self.brain = _DummyBrain()
            self.nenrin = None

    ctx = await nijika_mcp.nijika_context_op(_DummyState(), OWNER, sections="projects,waiting")
    by_proj = {p["project"]: p["status"] for p in ctx["projects"]}
    assert by_proj["活跃主线"] == "active"
    assert by_proj["旧实验分支"] == "paused"
    assert ctx["projects"][0]["project"] == "活跃主线"
    assert ctx["waiting_open_count"] == 2


@pytest.mark.asyncio(loop_scope="session")
async def test_legacy_attachment_recall_page_turns_window_and_active_chain_observer(pool, clean, settings, seal):
    async with pool.acquire() as c:
        # 1) 旧附件 chat_attachments 的 recall 正文片段与检索召回
        att_id = uuid.uuid4()
        att_body = "早稻田研究室秋季发表会定在11月28日14点，地点63号馆201室，需要提前交摘要。"
        await c.execute(
            """INSERT INTO chat_attachments(id, actor, name, extracted, method, chars, tokens)
               VALUES ($1, 'owner', $2, $3, '文本提取', $4, 0)""",
            att_id, seal.seal("发表会通知.pdf"), seal.seal(att_body), len(att_body),
        )
        seg = await sense_distill.file_segment(c, seal, f"attachment:{att_id}", 0, 40)
        assert seg["ok"] is True and seg["ref"] == f"attachment:{att_id}"
        assert "63号馆201室" in seg["excerpt"]
        seg_bare = await sense_distill.file_segment(c, seal, str(att_id), 0, 100)
        assert seg_bare["ok"] is True and seg_bare["name"] == "发表会通知.pdf"
        hits = await sense_distill.recall(c, seal, query="63号馆201室", domains=["files"], use_semantic=False)
        assert any(h.get("ref") == f"attachment:{att_id}" for h in hits.get("hits") or [])

        # 2) _page_turns 在 split_input 模式下第 N+2、N+3 轮普通追问不断链
        tid = await c.fetchval("INSERT INTO chat_threads(title, pin_key) VALUES ('', 'main') RETURNING id")

        async def _append_turn(parent_id, u_txt, a_txt, *, scope=None, focus=None, steers=None):
            rctx = seal.seal(json.dumps({"chat_scope": scope})) if scope else ""
            rid = await c.fetchval(
                """INSERT INTO butler_runs(job, trigger, model, status, input, summary, request_context)
                   VALUES ('ask', 'owner', 'hermes-nijika', 'done', $1, $2, $3) RETURNING id""",
                seal.seal(u_txt), seal.seal(a_txt), rctx,
            )
            u_id = await c.fetchval(
                """INSERT INTO chat_messages(thread_id, parent_id, role, speaker, parts, focus, status)
                   VALUES ($1, $2, 'user', 'user', $3, $4, 'done') RETURNING id""",
                tid, parent_id,
                seal.seal(json.dumps([{"type": "text", "text": u_txt}], ensure_ascii=False)),
                seal.seal(json.dumps(focus, ensure_ascii=False)) if focus else "",
            )
            a_parts = ([{"type": "steer", "text": s} for s in (steers or [])]
                       + [{"type": "text", "text": a_txt}])
            a_id = await c.fetchval(
                """INSERT INTO chat_messages(thread_id, parent_id, role, speaker, parts, status, run_id)
                   VALUES ($1, $2, 'assistant', 'nijika', $3, 'done', $4) RETURNING id""",
                tid, u_id, seal.seal(json.dumps(a_parts, ensure_ascii=False)), rid,
            )
            return rid, u_id, a_id

        _, _, a_scoped = await _append_turn(
            None, "这首吉他编曲真好听", "是后摇式的双吉他交织。",
            scope={"area": "music", "object": "song-1"},
            focus={"app_label": "听歌", "title": "星座になれたら"},
        )
        # 第 N+1 轮普通对话
        r_n1, _, a_n1 = await _append_turn(a_scoped, "刚才那首歌是谁作曲的", "是内藤英雅作曲。")
        # 第 N+2 轮继续在普通对话追问（以前在 a_n1 处立即 break 导致断链为空）
        chain_before_n2 = await plain_chat._path(c, a_n1)
        pt_n2 = await plain_chat._page_turns(c, seal, chain_before_n2)
        assert len(pt_n2) == 1 and "星座になれたら" in pt_n2[0]["page"] and "吉他编曲" in pt_n2[0]["he"]

        # 3) observe_incremental：兼容旧 last_run_id 游标平滑过渡 + 覆盖 steer 插话 + 覆盖主动发话 + 排除废弃重生成分支
        await c.execute(
            """INSERT INTO observational_memory (id, last_run_id, observations_sealed)
               VALUES (1, $1, '')
               ON CONFLICT (id) DO UPDATE SET last_run_id = EXCLUDED.last_run_id, observations_sealed = ''""",
            r_n1,
        )
        await c.execute("DELETE FROM settings WHERE key = $1", context_builder.OM_CHAT_CURSOR_KEY)

        # 在 a_n1 下面先产生一条后来被重生成废弃的回答分支 a_abandoned
        r_aban = await c.fetchval(
            "INSERT INTO butler_runs(job, trigger, model, status, input, summary) VALUES ('ask','owner','hermes-nijika','done',$1,$2) RETURNING id",
            seal.seal("周末想去镰仓走走"), seal.seal("废弃分支里的错误回复999"),
        )
        u_kama = await c.fetchval(
            "INSERT INTO chat_messages(thread_id, parent_id, role, speaker, parts, status) VALUES ($1, $2, 'user', 'user', $3, 'done') RETURNING id",
            tid, a_n1, seal.seal(json.dumps([{"type": "text", "text": "周末想去镰仓走走"}], ensure_ascii=False)),
        )
        await c.execute(
            "INSERT INTO chat_messages(thread_id, parent_id, role, speaker, parts, status, run_id) VALUES ($1, $2, 'assistant', 'nijika', $3, 'done', $4)",
            tid, u_kama, seal.seal(json.dumps([{"type": "text", "text": "废弃分支里的错误回复999"}], ensure_ascii=False)), r_aban,
        )
        # 同一 u_kama 下的重生成活跃主分支回复（带用户中途 steer 插话）
        r_active = await c.fetchval(
            "INSERT INTO butler_runs(job, trigger, model, status, input, summary) VALUES ('ask','owner','hermes-nijika','done',$1,$2) RETURNING id",
            seal.seal("周末想去镰仓走走"), seal.seal("那就下午去七里滨看海。"),
        )
        await c.execute(
            "INSERT INTO chat_messages(thread_id, parent_id, role, speaker, parts, status, run_id) VALUES ($1, $2, 'assistant', 'nijika', $3, 'done', $4)",
            tid, u_kama,
            seal.seal(json.dumps([
                {"type": "steer", "text": "避开上午人多的时候"},
                {"type": "text", "text": "那就下午去七里滨看海。"},
            ], ensure_ascii=False)),
            r_active,
        )
        # 虹夏主动发话（无 trigger='owner' run）
        await plain_chat.post_from_her(c, seal, text="明早镰仓海边降温，记得带件防风外套。", thread_id=tid, allow_silence=False)

        res = await context_builder.observe_incremental(c, seal, TODAY)
        assert res["ok"] is True and res["appended"] == 2
        built = await context_builder.build_for_user_chat(c, seal, user_text="看下安排", mode="inject")
        obs_text = "\n".join(built.observations)
        # 旧 last_run_id 之前的消息未重复扫入
        assert "刚才那首歌是谁作曲的" not in obs_text
        # 废弃重生成分支绝不混入
        assert "废弃分支里的错误回复999" not in obs_text
        # steer 插话与主动发话均完整进入观察记忆
        assert "周末想去镰仓走走" in obs_text and "避开上午人多的时候" in obs_text
        assert "明早镰仓海边降温" in obs_text

        # 4) 跨线程并发 streaming 水位线保护：另一线程先完结的消息不得越过在途 streaming 主对话造成游标空洞
        leaf_before = await c.fetchval(
            "SELECT id FROM chat_messages WHERE thread_id = $1 ORDER BY id DESC LIMIT 1", tid
        )
        u_dinner = await c.fetchval(
            """INSERT INTO chat_messages(thread_id, parent_id, role, speaker, parts, status)
               VALUES ($1, $2, 'user', 'user', $3, 'done') RETURNING id""",
            tid,
            leaf_before,
            seal.seal(json.dumps([{"type": "text", "text": "帮我想想周五晚饭吃什么"}], ensure_ascii=False)),
        )
        a_streaming = await c.fetchval(
            """INSERT INTO chat_messages(thread_id, parent_id, role, speaker, parts, status)
               VALUES ($1, $2, 'assistant', 'nijika', '', 'streaming') RETURNING id""",
            tid,
            u_dinner,
        )
        tid_other = await c.fetchval("INSERT INTO chat_threads(title, model) VALUES ('', 'hermes-nijika') RETURNING id")
        await plain_chat.post_from_her(
            c, seal, text="顺便提醒你伞放在玄关了。", thread_id=tid_other, allow_silence=False
        )

        # 第 1 轮：a_streaming 仍在途，水位线挡在 a_streaming 之前，绝不提前跳过
        res_hold = await context_builder.observe_incremental(c, seal, TODAY)
        assert res_hold["ok"] is True and res_hold["appended"] == 0

        # a_streaming 思考完结落定为 done
        await c.execute(
            """UPDATE chat_messages SET status = 'done', finished_at = now(), parts = $2
               WHERE id = $1""",
            a_streaming,
            seal.seal(json.dumps([{"type": "text", "text": "不如去吃寿喜烧。"}], ensure_ascii=False)),
        )
        # 第 2 轮：水位线放行，按序一次性提取主对话与另一线程主动发话，零丢失零重复
        res_flush = await context_builder.observe_incremental(c, seal, TODAY)
        assert res_flush["ok"] is True and res_flush["appended"] == 2
        built_after = await context_builder.build_for_user_chat(c, seal, user_text="再看下", mode="inject")
        obs_after = "\n".join(built_after.observations)
        assert "帮我想想周五晚饭吃什么" in obs_after and "→ 答「" not in obs_after
        assert "顺便提醒你伞放在玄关了" in obs_after


def test_atelier_static_walls_and_frontend_media_gallery_contracts(tmp_path):
    present = atelier.list_present_static_wallpapers()
    assert any(p.startswith("/static/nijika/") for p in present)
    assert all((ROOT / "hakoniwa" / p.removeprefix("/")).is_file() for p in present)

    # 验证软链目录（如 OCI /opt/hakoniwa-assets/nijika 软链到 static/nijika）可正常穿透枚举且防环
    ext_assets = tmp_path / "assets_nijika"
    ext_assets.mkdir()
    (ext_assets / "os_wall_symlink_ok.webp").write_bytes(b"RIFFxxxxWEBPVP8 ")
    fake_static = tmp_path / "static"
    fake_static.mkdir()
    (fake_static / "nijika").symlink_to(ext_assets)
    sym_paths = atelier.list_present_static_wallpapers(fake_static)
    assert "/static/nijika/os_wall_symlink_ok.webp" in sym_paths

    proc = subprocess.run(
        ["node", str(ROOT / "tests" / "ux_r1_media_gallery_check.mjs")],
        cwd=str(ROOT),
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, f"Node 回归校验失败:\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}"
    assert "ux_r1_media_gallery_check OK" in proc.stdout
