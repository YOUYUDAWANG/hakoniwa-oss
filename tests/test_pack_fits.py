"""回归（2026-11-18）：给助手的材料包要整份到得了她手里。

线上她的上下文包涨到约 8.8 万字、摆台面的材料包约 6 万字，她那边的 repeat_guard 上限是 16000 和 6000，只留头尾：
她只看得到 13% 和 7%，对他的理解、思考层速写、他的反应、经验、挂念全在被截掉的中间。
现在两个包都有预算（pack_fit.PACK_BUDGET），超了按顺序瘦身；她那边对这两个工具的上限比预算大四分之一以上。
"""

from __future__ import annotations

import importlib.util
import json
from datetime import date, datetime
from pathlib import Path
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pytest

from hakoniwa import desk_pack, nijika_mcp, pack_fit
from hakoniwa.auth import Principal
from hakoniwa.seal import Sealer, new_key

ROOT = Path(__file__).resolve().parents[1]
TZ = ZoneInfo("Asia/Tokyo")
CONTEXT_TOOL = "mcp__alife__hakoniwa_nijika_context"
DESK_TOOL = "mcp__alife__hakoniwa_nijika_desk"


def _as_she_gets_it(pack: dict) -> str:
    """工具结果到她那边的样子：带缩进的 JSON 外面再套一层引号（最费字数的那种）。"""
    return json.dumps({"result": json.dumps(pack, ensure_ascii=False, indent=2)}, ensure_ascii=False)


def _rhythm() -> dict:
    points = [{"at": f"2026-11-17T{8 + i // 6:02d}:{i % 6}0:00+09:00", "place_name": ["家", "车站", "图书馆"][i // 20], "source": "fanear:track-20261117.gpx",
               "on_date": "2026-11-17", "lat": 35.7 + i / 1000, "lon": 139.7 + i / 1000, "departed_at": f"2026-11-17T{8 + i // 6:02d}:{i % 6}5:00+09:00"} for i in range(60)]
    metrics = [{"kind": f"指标{i}", "value": i, "unit": "次", "on_date": "2026-11-17", "anomaly": i == 3, "shift": "高于近况" if i == 3 else None,
                "partial": False, "state": "ok"} for i in range(30)]
    metrics += [{"kind": "睡眠", "value": 6.5, "unit": "小时", "on_date": "2026-11-17", "anomaly": False, "shift": None, "partial": False, "state": "ok"},
                {"kind": "步数", "value": 9000, "unit": "步", "on_date": "2026-11-17", "anomaly": False, "shift": None, "partial": False, "state": "ok"}]
    return {"sleep": {"hours": 6.5}, "places": {"today": [], "yesterday": [{"place_name": "图书馆"}]},
            "footprints": {"today": [], "yesterday": points, "routes": []}, "health": {"count": 32, "metrics": metrics, "anomalies": []}}


def _recordings(n: int) -> dict:
    return {"window_hours": 48, "items": [
        {"id": f"rec-{i:036d}", "device": "饭耳", "started_at": "2026-11-17T10:00:00+09:00", "ended_at": "2026-11-17T10:20:00+09:00", "on_date": "2026-11-17",
         "lang": "zh", "flagged": False, "speakers": ["我"], "speaker_basis": "voice", "dropped": {"ambient": 3}, "chars": 900,
         "summary": "聊了开包小游戏的抽卡动画", "excerpt": "这一段他在说抽卡动画的节奏" * 20} for i in range(n)],
        "fanear": [{"source": "fanear", "kind": "summary", "title": "上午", "excerpt": "上午在改动画" * 50} for _ in range(6)]}


WHO_HE_IS = {
    "insight_sketch": "我真正想要的是亲手创造美的东西。" * 40,
    "portrait": {"summary": "用户确认过的：\n- （想要的、冲动）想学好画画。" * 40,
                 "items": [{"id": i, "facet": "want", "text": "想学好画画", "status": "confirmed"} for i in range(10)]},
    "his_response": {"his_words": [{"day": "2026-11-17", "at": "21:00", "text": "这个画的和原曲完全不搭呀"} for _ in range(30)],
                     "desk_marks": [{"title": "今晚前有三张卡", "his_mark": "done"} for _ in range(8)]},
    "pursuing": [{"id": i, "key": f"thought:{i}", "title": f"在追的事{i}", "status": "open", "origin": "self", "view": "我的看法" * 10,
                  "waiting_for": "", "next_look": None, "weight": 3, "question": "", "linked_items": []} for i in range(10)],
    "goal_steps_open": [{"goal_id": 2, "goal": "毕业论文", "step_id": i, "step": "先试跑一个世界", "due": "2026-11-16"} for i in range(8)],
}


def _fat_context() -> dict:
    """照 2026-11-18 线上那一包的比例造的：30 条全文经验、11 条带经过记录的挂念、60 个足迹点、32 项健康。"""
    return {
        "ok": True, "today": "2026-11-18",
        "busy_run_id": None, "bridge": {"online": True},
        "butler_notes": [{"key": f"pref:{i}", "body": "界面要通透" * 64, "by_user": False} for i in range(12)],
        "sense_sync": {"ok": True}, "freshness": {"stale": [], "no_data": []},
        "waiting_today": [{"id": i, "kind": "叩问", "title": "去不去讲座", "why": "他提过想去" * 20} for i in range(3)],
        "nenrin_profile_mirrors": [{"key": f"nenrin:{i}", "body": "别的 agent 的观察" * 30} for i in range(4)],
        "learning": {"lessons": [{"key": f"lesson:exec:{i}", "body": "经验假设（不是用户决定）：" + "复查超时先等自动再试。" * 70, "by_user": False,
                                  "updated_at": "2026-11-17T10:00:00+00:00"} for i in range(30)], "workflow": "做同类事情前先看已有经验"},
        "heart_concerns": [{"id": i, "key": f"thought:{i}", "origin": "self", "origin_label": "她自己想到的", "title": f"在追的事{i}", "why": "因为他提过",
                            "view": "我的看法" * 10, "confidence": "中", "question": "", "log": [{"at": "2026-11-17", "note": "看了一眼" * 40}] * 5,
                            "to_say": "想跟他说一句", "weight": 3, "status": "open", "waiting_for": "", "next_look": None, "user_mark": "", "correction": "",
                            "thoughts": 4, "last_thought_at": None, "created_at": "2026-11-12T00:00:00+00:00", "updated_at": "2026-11-17T00:00:00+00:00"}
                           for i in range(11)],
        "projects": [{"project": f"项目{i}", "status": "active", "stage_summary": "在收尾" * 10, "recent_progress": ["修好了两处"] * 3,
                      "pending_decisions": ["要他去拍实景"], "updated_at": "2026-11-17T00:00:00+00:00"} for i in range(16)],
        "github_7d": {"repos": [{"repo": f"r{i}", "commits": 100} for i in range(7)]},
        "recordings": _recordings(24), "rhythm": _rhythm(), "mail_todos": {"todo": []}, "qq_said_digest": [],
        **WHO_HE_IS,
    }


def _context_as_served(pack: dict) -> dict:
    out = pack_fit.fit(pack, pack_fit.PACK_BUDGET, nijika_mcp._CONTEXT_SLIM, nijika_mcp._CONTEXT_DROPPABLE)
    return {**{k: out[k] for k in nijika_mcp.CONTEXT_FIRST if k in out}, **{k: v for k, v in out.items() if k not in nijika_mcp.CONTEXT_FIRST}}


def test_fat_context_reaches_her_whole_and_keeps_who_he_is():
    fat = _fat_context()
    # 超过当前 PACK_BUDGET（96,000）触发兜底瘦身
    fat["learning"]["lessons"] = [
        {"key": f"lesson:exec:{i}", "body": "经验假设（不是用户决定）：" + "复查超时先等自动再试。" * 160, "by_user": False,
         "updated_at": "2026-11-17T10:00:00+00:00"}
        for i in range(30)
    ]
    assert pack_fit.tight_len(fat) > pack_fit.PACK_BUDGET
    out = _context_as_served(fat)
    assert pack_fit.tight_len(out) <= pack_fit.PACK_BUDGET
    for key in ("insight_sketch", "his_response", "pursuing", "goal_steps_open"):
        assert out[key] == WHO_HE_IS[key], f"{key} 不该被瘦掉"
    assert out["portrait"]["summary"] == WHO_HE_IS["portrait"]["summary"]
    # 他是谁排在作息、录音、经验前面
    order = list(out)
    assert order.index("insight_sketch") < order.index("portrait") < order.index("rhythm") < order.index("learning")
    # 瘦过哪几处、去哪取全文，她看得到
    said = "\n".join(out["slimmed"])
    assert "learning.lessons" in said and "scope='work'" in said
    assert order.index("slimmed") < order.index("insight_sketch")
    assert len(out["learning"]["lessons"]) == 30 and all(len(x["body"]) <= nijika_mcp.LESSON_CLIP + 1 for x in out["learning"]["lessons"])


def test_each_later_step_keeps_what_matters():
    pack = {"rhythm": _rhythm(), "recordings": _recordings(3)}
    assert pack_fit.slim_health(pack)
    kinds = {m["kind"] for m in pack["rhythm"]["health"]["metrics"]}
    assert kinds == {"指标3", "睡眠", "步数"} and pack["rhythm"]["health"]["metrics_ordinary_left_out"] == 29
    assert pack_fit.slim_recording_meta(pack)
    assert set(pack["recordings"]["items"][0]) == {"id", "device", "started_at", "ended_at", "speakers", "summary", "excerpt"}
    assert pack_fit.slim_excerpts(120)(pack)
    assert all(len(r["excerpt"]) == 121 and r["excerpt"].endswith("…") for r in pack["recordings"]["items"] + pack["recordings"]["fanear"])
    assert pack_fit.slim_health(pack) is None and pack_fit.slim_recording_meta(pack) is None and pack_fit.slim_excerpts(120)(pack) is None


def test_small_context_is_left_exactly_as_it_was():
    small = {"ok": True, "today": "2026-11-18", "learning": {"lessons": [{"key": "lesson:care:a", "body": "长" * 2000, "by_user": False}]},
             "rhythm": _rhythm(), **WHO_HE_IS}
    out = pack_fit.fit(small, pack_fit.PACK_BUDGET, nijika_mcp._CONTEXT_SLIM, nijika_mcp._CONTEXT_DROPPABLE)
    assert out is small and "slimmed" not in out


def test_his_own_lessons_are_not_clipped():
    fat = _fat_context()
    fat["learning"]["lessons"][0] = {"key": "lesson:care:his", "body": "他亲笔写的" * 100, "by_user": True}
    out = _context_as_served(fat)
    assert out["learning"]["lessons"][0]["body"] == "他亲笔写的" * 100


def test_when_slimming_is_not_enough_whole_sections_go_last_and_say_where():
    fat = _fat_context()
    fat["butler_notes"] = [{"key": f"pref:{i}", "body": "界面要通透" * 1800, "by_user": True} for i in range(12)]   # 瘦不动的一大栏
    out = _context_as_served(fat)
    assert pack_fit.tight_len(out) <= pack_fit.PACK_BUDGET
    assert out["github_7d"] == {"left_out": nijika_mcp._CONTEXT_DROPPABLE[0][1]}
    assert any(n.startswith("github_7d：这次整栏没放") for n in out["slimmed"])
    for key in ("insight_sketch", "his_response", "pursuing", "goal_steps_open"):
        assert out[key] == WHO_HE_IS[key]


def test_fat_desk_pack_reaches_her_whole_with_understanding_and_his_words():
    said = {"today": [{"at": "21:00", "text": "这个画的和原曲完全不搭呀"}] * 12, "yesterday": [{"at": "04:16", "text": "这首也是悲怆"}] * 12}
    fat = {"ok": True, "now": {"date": "2026-11-18"}, "note": desk_pack.NOTE, "calendar": {"events": []}, "goals": [{"id": 1, "title": "毕业论文", "why": "毕业"}],
           "deadlines": [], "rhythm": _rhythm(), "recordings": _recordings(220), "said": said, "understanding": "用户确认过的：\n- 想学好画画。" * 80,
           "waiting": [], "projects": [{"project": f"项目{i}", "stage_summary": "在收尾" * 20, "pending_decisions": []} for i in range(12)],
           "mail_recent": [{"id": i, "from": "商家", "summary": "发货通知" * 30, "needs_him": i == 0, "important": False} for i in range(20)],
           "concerns": [], "he_marked": [{"title": "今晚前有三张卡", "he": "做完了"}] * 17}
    out = pack_fit.fit(fat, pack_fit.PACK_BUDGET, desk_pack._PACK_SLIM, desk_pack._PACK_DROPPABLE)
    out = {**{k: out[k] for k in desk_pack.PACK_FIRST if k in out}, **{k: v for k, v in out.items() if k not in desk_pack.PACK_FIRST}}
    assert pack_fit.tight_len(out) <= pack_fit.PACK_BUDGET
    assert out["understanding"] == fat["understanding"] and out["said"] == said and out["he_marked"] == fat["he_marked"]
    order = list(out)
    assert order.index("understanding") < order.index("said") < order.index("rhythm") < order.index("recordings")
    assert len(out["recordings"]["items"]) == 220 and all(r["summary"] and "speaker_basis" not in r for r in out["recordings"]["items"])
    assert any(m["needs_him"] for m in out["mail_recent"])


@pytest.mark.asyncio(loop_scope="session")
async def test_context_tool_slims_itself_when_the_notebook_is_fat(pool, clean):
    sealer = Sealer(new_key())
    async with pool.acquire() as c:
        await c.executemany("INSERT INTO butler_notes(key, body, updated_at) VALUES ($1, $2, $3)",
                            [(f"lesson:exec:fat-{i}", sealer.seal("经验假设（不是用户决定）：" + "复查超时先等自动再试。" * 300),
                              datetime(2026, 11, 17, 10, i, tzinfo=TZ)) for i in range(30)])
    brain = SimpleNamespace(now_fn=lambda: datetime(2026, 11, 18, 9, tzinfo=TZ), today_fn=lambda: date(2026, 11, 18),
                            settings=SimpleNamespace(timezone="Asia/Tokyo"))
    st = SimpleNamespace(pool=pool, sealer=sealer, brain=brain, settings=brain.settings)
    out = await nijika_mcp.nijika_context_op(st, Principal("key", "her", frozenset({"read", "sealed", "nijika"})))
    assert pack_fit.tight_len(out) <= pack_fit.PACK_BUDGET
    assert len(out["learning"]["lessons"]) == 30 and any("learning.lessons" in n for n in out["slimmed"])
    assert list(out)[:3] == ["ok", "today", "slimmed"] and "portrait" in out and "his_response" in out
    assert "正向经验" in out["learning"]["workflow"]


@pytest.mark.asyncio(loop_scope="session")
async def test_context_tool_preserves_all_11_confirmed_wants_within_budget(pool, clean):
    """2026-11-21 回归：32 条 confirmed 画像（含 11 条 want）时，上下文包完整送达全部 11 条 want 且不超预算。"""
    sealer = Sealer(new_key())
    async with pool.acquire() as c:
        for i in range(21):
            await c.execute(
                "INSERT INTO portrait_items(facet, text, quotes, status, seen_at, created_on) VALUES ('puzzle', $1, $2, 'confirmed', $3, $3)",
                sealer.seal(f"长期困惑第{i:02d}条，需要留待慢慢结合生活经历消化。"),
                sealer.seal("[]"),
                date(2026, 11, 20),
            )
        for i in range(11):
            await c.execute(
                "INSERT INTO portrait_items(facet, text, quotes, status, seen_at, created_on) VALUES ('want', $1, $2, 'confirmed', $3, $3)",
                sealer.seal(f"他确认过的想要的事第{i:02d}条：创造美的作品并拥有时间自由。"),
                sealer.seal("[]"),
                date(2026, 11, 10),
            )
    brain = SimpleNamespace(now_fn=lambda: datetime(2026, 11, 21, 1, 30, tzinfo=TZ), today_fn=lambda: date(2026, 11, 21),
                            settings=SimpleNamespace(timezone="Asia/Tokyo"))
    st = SimpleNamespace(pool=pool, sealer=sealer, brain=brain, settings=brain.settings)
    out = await nijika_mcp.nijika_context_op(st, Principal("key", "her", frozenset({"read", "sealed", "nijika"})))
    assert pack_fit.tight_len(out) <= pack_fit.PACK_BUDGET
    for i in range(11):
        assert f"他确认过的想要的事第{i:02d}条" in out["portrait"]["summary"]
    want_items = [x for x in out["portrait"].get("items", []) if x["facet"] == "want"]
    assert len(want_items) == 11
