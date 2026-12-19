"""她和他聊天时看得到自己记下的偏好和身边的人（2026-11-16）：
以前笔记只在她主动调 context 时才有，近三天 129 次聊天只有约 8 次翻过；调了也只给 12 条非经验笔记，其中 8 条被年轮镜像占掉。"""

from __future__ import annotations

import importlib.util
from datetime import date, datetime
from pathlib import Path
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pytest

from hakoniwa import nijika_bridge, nijika_mcp
from hakoniwa.auth import Principal
from hakoniwa.seal import Sealer, new_key

TZ = ZoneInfo("Asia/Tokyo")


async def _seed(conn, sealer):
    rows = [(f"nenrin:{900 + i}", f"别的 agent 的画像观察{i}", f"2026-11-15 0{i % 10}:00+09") for i in range(10)]
    rows += [("pref:ui-airy", "界面要通透、有空气感", "2026-11-12 10:00+09"),
             ("pref:respect-own-pacing", "尊重他自己的节奏", "2026-11-07 10:00+09"),
             ("people:xuanxuan", "璇璇是同一个人，两个称呼合并", "2026-11-10 10:00+09"),
             ("finance:ledger", "雅虎闲鱼账已核对", "2026-11-12 10:00+09"),
             ("lesson:exec:closing-dispatch", "派活按硬数据结案", "2026-11-16 08:00+09")]
    await conn.executemany("INSERT INTO butler_notes(key, body, updated_at) VALUES ($1, $2, $3::timestamptz)",
                           [(k, sealer.seal(b), datetime.fromisoformat(t.replace(" ", "T") + ":00")) for k, b, t in rows])


@pytest.mark.asyncio(loop_scope="session")
async def test_context_pack_mirrors_do_not_push_out_prefs(pool, clean):
    sealer = Sealer(new_key())
    async with pool.acquire() as c:
        await _seed(c, sealer)
    brain = SimpleNamespace(now_fn=lambda: datetime(2026, 11, 16, 9, tzinfo=TZ), today_fn=lambda: date(2026, 11, 16),
                            settings=SimpleNamespace(timezone="Asia/Tokyo"))
    st = SimpleNamespace(pool=pool, sealer=sealer, brain=brain, settings=brain.settings)
    out = await nijika_mcp.nijika_context_op(st, Principal("key", "her", frozenset({"read", "sealed", "nijika"})))
    keys = [n["key"] for n in out["butler_notes"]]
    assert {"pref:ui-airy", "pref:respect-own-pacing", "people:xuanxuan"} <= set(keys)
    assert not any(k.startswith("nenrin:") for k in keys)
    assert "nenrin_profile_mirrors" not in out


@pytest.mark.asyncio(loop_scope="session")
async def test_owner_chat_claim_carries_standing_notes_others_do_not(pool, clean):
    sealer = Sealer(new_key())
    async with pool.acquire() as c:
        await _seed(c, sealer)
        owner_tid = await nijika_bridge.enqueue_task(c, sealer, task_kind="user_chat", prompt="今天想听点什么", sender="owner", job="ask")
    got = await nijika_bridge.poll_and_claim(pool, sealer, host="wsl-nijika", session_id="s", wait_sec=0)
    assert got["task"]["task_id"] == owner_tid
    notes = got["task"]["context"]["standing_notes"]
    keys = [n["key"] for n in notes]
    assert set(keys) == {"pref:ui-airy", "pref:respect-own-pacing", "people:xuanxuan"}   # 经验、账、年轮镜像不每轮带
    assert keys[0] == "pref:ui-airy"                                                          # 新的在前
    async with pool.acquire() as c:
        await c.execute("UPDATE nijika_inbox SET bridge_status='done' WHERE id=$1", owner_tid)
        await c.execute("UPDATE nijika_bridge_state SET busy_task_id=NULL, busy_run_id=NULL WHERE id=1")
        # 明文不进信箱
        assert "界面要通透" not in str(await c.fetchval("SELECT payload FROM nijika_inbox WHERE id=$1", owner_tid))
        ext_tid = await nijika_bridge.enqueue_task(c, sealer, task_kind="user_chat", prompt="外部通道来的", sender="key:alice", job="ask")
    got = await nijika_bridge.poll_and_claim(pool, sealer, host="wsl-nijika", session_id="s", wait_sec=0)
    assert got["task"]["task_id"] == ext_tid and "standing_notes" not in got["task"]["context"]   # 人物笔记是封存的，不给外部通道


@pytest.mark.asyncio(loop_scope="session")
async def test_scoped_owner_chat_reads_page_clock_without_global_sources(pool, clean, monkeypatch):
    from unittest.mock import AsyncMock
    from hakoniwa import growth

    sealer = Sealer(new_key())
    global_sources = [
        (nijika_bridge, "_build_pulse_header"), (nijika_mcp, "standing_notes"), (growth, "fermi_examples"),
    ]
    spies = [AsyncMock(return_value="不属于此页的全局内容") for _ in global_sources]
    for (module, name), spy in zip(global_sources, spies):
        monkeypatch.setattr(module, name, spy)
    async with pool.acquire() as conn:
        await nijika_bridge.enqueue_task(conn, sealer, task_kind="user_chat", job="ask",
            prompt="这首歌叫什么？", sender="owner", context={"chat_scope": {"area": "music", "object": "歌曲 A"}})
    claimed = await nijika_bridge.poll_and_claim(pool, sealer, host="wsl-nijika", session_id="s", wait_sec=0)
    ctx = claimed["task"]["context"]
    for spy in spies:
        spy.assert_not_awaited()
    assert "JST" in ctx["page_clock"]
    assert not {"pulse_header", "standing_notes", "fermi_examples"}.intersection(ctx)


def _daemon():
    path = Path(__file__).resolve().parents[1] / "deploy" / "runtime" / "nijika_hermes_daemon.py"
    spec = importlib.util.spec_from_file_location("nijika_hermes_daemon_standing", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_daemon_renders_standing_notes_for_chat_only():
    mod = _daemon()
    ctx = {"standing_notes": [{"key": "pref:ui-airy", "body": "界面要通透、有空气感", "by_user": False},
                              {"key": "pref:mine", "body": "早报别超过三行", "by_user": True}]}
    text = mod.format_turn_prompt(kind="user_chat", job="ask", prompt="帮我看看主页", context=ctx)
    assert "【长期偏好与人物背景" in text and "- [pref:ui-airy] 界面要通透、有空气感" in text
    assert "早报别超过三行（他亲笔写的）" in text
    assert "standing_notes" not in text                                     # 不再把整包 JSON 塞进回合上下文
    bg = mod.format_turn_prompt(kind="scheduled_job", job="pm", prompt="巡检", context=ctx)
    assert "【长期偏好与人物背景" not in bg and "standing_notes" not in bg


def test_frozen_session_prefix_dedupes_rules_and_emits_only_note_deltas():
    mod = _daemon()
    prefix = mod.FrozenSessionPrefix("sess-1", compaction_epoch=0)
    notes_t1 = [
        {"key": "pref:ui-airy", "body": "界面要通透", "by_user": False},
        {"key": "pref:mine", "body": "早报别超过三行", "by_user": True},
    ]
    ctx1 = {"pulse_header": "[实时脉搏] 08:30 周四｜今日日程：组会｜待定：2项", "standing_notes": notes_t1}

    # 首轮：注入完整管家笔记与长自律准则，固化快照
    p1 = mod.format_turn_prompt(
        kind="user_chat", job="ask", prompt="今天有什么安排", context=ctx1,
        frozen_prefix=prefix, session_has_history=False,
    )
    assert mod.USER_CHAT_AUTONOMY_RULE in p1
    assert "界面要通透" in p1 and "早报别超过三行" in p1

    # 同压缩周期次轮（笔记未变 + 短回复）：不重复拼规则与旧笔记，且保留完整实时脉搏（不再按字数裁掉日程与待定）
    p2 = mod.format_turn_prompt(
        kind="user_chat", job="ask", prompt="好的！", context=ctx1,
        frozen_prefix=prefix, session_has_history=True,
    )
    assert mod.USER_CHAT_AUTONOMY_RULE not in p2
    assert "界面要通透" not in p2
    assert "[实时脉搏] 08:30 周四" in p2 and "今日日程：组会" in p2

    # 同周期第三轮新增了一条笔记：只输出新增行，不重刷未变条目
    notes_t3 = [*notes_t1, {"key": "pref:tea", "body": "下午喜欢乌龙茶", "by_user": False}]
    p3 = mod.format_turn_prompt(
        kind="user_chat", job="ask", prompt="帮我记一下下午买茶",
        context={**ctx1, "standing_notes": notes_t3},
        frozen_prefix=prefix, session_has_history=True,
    )
    assert "【管家笔记本轮新增或更新】" in p3
    assert "下午喜欢乌龙茶" in p3
    assert "界面要通透" not in p3
    assert mod.USER_CHAT_AUTONOMY_RULE not in p3

    # 同周期删除了一条笔记：立刻通知旧内容作废并清理快照；若随后重新写回同文，会重新注入而非漏发
    notes_deleted = [notes_t1[0], notes_t1[1]]
    p_del = mod.format_turn_prompt(
        kind="user_chat", job="ask", prompt="刚才那条茶的偏好删掉",
        context={**ctx1, "standing_notes": notes_deleted},
        frozen_prefix=prefix, session_has_history=True,
    )
    assert "【管家笔记本轮已删除（旧内容不再有效）】" in p_del
    assert "- pref:tea" in p_del
    assert "pref:tea" not in prefix.standing_map

    p_readd = mod.format_turn_prompt(
        kind="user_chat", job="ask", prompt="还是加回来吧",
        context={**ctx1, "standing_notes": notes_t3},
        frozen_prefix=prefix, session_has_history=True,
    )
    assert "【管家笔记本轮新增或更新】" in p_readd and "下午喜欢乌龙茶" in p_readd

    # 模拟会话压缩产生新周期：重新建立一次完整锚点
    prefix_after_compact = mod.FrozenSessionPrefix("sess-2", compaction_epoch=1)
    p4 = mod.format_turn_prompt(
        kind="user_chat", job="ask", prompt="接着刚才聊", context={**ctx1, "standing_notes": notes_t3},
        frozen_prefix=prefix_after_compact, session_has_history=True,
    )
    assert mod.USER_CHAT_AUTONOMY_RULE in p4 and "界面要通透" in p4 and "下午喜欢乌龙茶" in p4

    # 延迟连接器 tool_call 解包供前端展示真实工具名
    real_name, real_args = mod.unwrap_tool_call_info(
        "tool_call",
        {"name": "hakoniwa_nijika_cinema", "arguments": {"op": "search", "title": "孤独摇滚"}},
    )
    assert real_name == "hakoniwa_nijika_cinema" and real_args == {"op": "search", "title": "孤独摇滚"}


@pytest.mark.parametrize(("note", "utterance", "rule"), [
    ("默认简短回答", "这次请详细解释", "以他此刻明确说的话为准"),
    ("平时喝热茶", "今天例外，改点冰茶", "临时例外不必改写长期记忆"),
])
def test_current_request_rule_reaches_first_and_zero_repeat_when_frozen(note, utterance, rule):
    mod = _daemon()
    prefix = mod.FrozenSessionPrefix("synthetic-intent", compaction_epoch=0)
    notes = [{"key": "pref:synthetic", "body": note, "by_user": True}]
    p1 = mod.format_turn_prompt(
        kind="user_chat", job="ask", prompt=utterance, context={"standing_notes": notes},
        frozen_prefix=prefix, session_has_history=False,
    )
    assert p1.count(rule) == 1
    assert p1.endswith(utterance)
    assert note in p1
    # 同一压缩周期次轮笔记未变：不再重复注入 STANDING_PREFERENCE_RULE 与旧笔记
    p2 = mod.format_turn_prompt(
        kind="user_chat", job="ask", prompt=utterance, context={"standing_notes": notes},
        frozen_prefix=prefix, session_has_history=True,
    )
    assert rule not in p2 and note not in p2
    assert p2.endswith(utterance)
    assert notes == [{"key": "pref:synthetic", "body": note, "by_user": True}]
