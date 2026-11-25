"""2026-11-15 新空间顶栏「等你定」：/api/space/decide 一次取齐旧桌面「今天」里要你点头的几样。
设计说明：「老版的桌面里面的今天 那种卡片式的提案 请求确认之类的做的还挺好的 … 重写一下放进新版界面」。
每一样和老接口同名字段是同一个函数、同样的筛法：提案 = /api/butler 的 pending；提问 = 还开着的 ask 卡；
约定 = 我答应的、三天内到期的；草稿 = 等你点发送的；来信 = 要你办的那几组。定、回、发仍走原来的接口。"""

from __future__ import annotations

import subprocess
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest
from starlette.testclient import TestClient

from hakoniwa import domains, server
from hakoniwa import confirm_cards as items
from hakoniwa.seal import Sealer


@pytest.mark.asyncio(loop_scope="session")
async def test_space_decide_collects_what_old_today_asked_you(pool, clean, settings):
    sealer = Sealer(settings.seal_key.get_secret_value())
    d = datetime.now(ZoneInfo(settings.timezone)).date()   # 和服务端 today() 同一个时区
    P = domains.COLLECTIONS
    async with pool.acquire() as c:
        proposal = await items.create(
            c, sealer, run_id=None, key="diary:dup", mode="suggested", kind="整理", title="两篇重复的日记，建议留完整那篇", why="",
            action={"type": "none"}, status="open", did="比对过了", due=d + timedelta(days=1),
            choices=[{"label": "留完整那篇", "does": "accept"}, {"label": "两篇都留", "does": "reject"}], recommend=1)
        decided = await items.create(
            c, sealer, run_id=None, key="diary:old", mode="suggested", kind="整理", title="已经定过的一张", why="",
            action={"type": "none"}, status="accepted", did="比对过了",
            choices=[{"label": "留着", "does": "accept"}], recommend=1)
        for cid, kind, state in ((501, "ask", "open"), (502, "notice", "open"), (503, "ask", "done")):
            await c.execute(
                "INSERT INTO loop_cards(id, version, kind, state, title, body, options, recommend) VALUES ($1, 1, $2, $3, $4, '说明', $5::jsonb, 0)",
                cid, kind, state, f"卡片 {cid}", ["继续", "先不做"])   # 库连接自带 jsonb 编码
        hw = await domains.create(c, P["people"], {"name": "示例联系人"}, sealer, "t", "web")
        soon = await domains.create(c, P["promises"], {"person_id": hw["id"], "what": "把照片发过去", "direction": "我答应的",
                                                       "due": (d + timedelta(days=1)).isoformat()}, sealer, "t", "web")
        await domains.create(c, P["promises"], {"person_id": hw["id"], "what": "下个月请他吃饭", "direction": "我答应的",
                                                "due": (d + timedelta(days=10)).isoformat()}, sealer, "t", "web")
        await domains.create(c, P["promises"], {"person_id": hw["id"], "what": "他答应还书", "direction": "对方答应的",
                                                "due": (d + timedelta(days=1)).isoformat()}, sealer, "t", "web")
        draft_id = await c.fetchval(
            """INSERT INTO mail_outbox(account, to_addrs, subject, body, why, status, created_by)
               VALUES ('me@example.com', $1, $2, $3, '老师问过面谈时间', 'pending', 'butler:ask') RETURNING id""",
            ["sensei@example.com"], sealer.seal("周四面谈"), sealer.seal("木曜日の15時からはいかがでしょうか。"))
        await c.execute(
            """INSERT INTO mail_outbox(account, to_addrs, subject, body, why, status, created_by)
               VALUES ('me@example.com', $1, $2, $3, '', 'sent', 'owner:web')""",
            ["a@example.com"], sealer.seal("已经发了的"), sealer.seal("x"))
        # 她对你的理解：提出来、还没确认的才算等你；确认过的不算（计划阶段 2.1，以前只在旧桌面看得到）
        proposed_u = await c.fetchval(
            """INSERT INTO portrait_items(facet, text, quotes, status, basis, seen_at, created_on) VALUES ('drive', $1, $2, 'proposed', 'recent', now(), CURRENT_DATE) RETURNING id""",
            sealer.seal("晚上效率比白天高"), sealer.seal('[{"quote": "我晚上脑子比较清楚", "kind": "said", "date": "2026-11-15"}]'))
        await c.execute(
            """INSERT INTO portrait_items(facet, text, quotes, status, basis, seen_at, created_on) VALUES ('drive', $1, $2, 'confirmed', 'recent', now(), CURRENT_DATE)""",
            sealer.seal("喜欢先吃早饭再干活"), sealer.seal('[{"quote": "不吃早饭干不动", "kind": "said", "date": "2026-11-15"}]'))

    h = {"Origin": settings.origin}
    with TestClient(server.build_app(settings.model_copy(update={"dev_owner": True})), client=("127.0.0.1", 5000)) as tc:
        r = tc.get("/api/space/decide", headers=h)
        assert r.status_code == 200, r.text
        out = r.json()
        butler_pending = tc.get("/api/butler", headers=h).json()["pending"]

    assert {"pending", "cards", "promises", "drafts", "mail_todo", "portrait", "sampled_at"} <= set(out)
    assert out["sampled_at"] and "T" in out["sampled_at"]   # 件数带来样时间（backend-standard 规范 1）
    assert [u["id"] for u in out["portrait"]] == [proposed_u] and out["portrait"][0]["text"] == "晚上效率比白天高"
    assert out["portrait"][0]["quotes"][0]["quote"] == "我晚上脑子比较清楚"
    # 提案：和 /api/butler 的 pending 一模一样（同一个函数，带着 changed）
    assert out["pending"] == butler_pending
    assert [i["id"] for i in out["pending"]] == [proposal] and decided not in [i["id"] for i in out["pending"]]
    card = out["pending"][0]
    assert card["did"] == "比对过了" and card["options"][0] == {"label": "留完整那篇", "does": "accept", "recommended": True}
    # 提问：只要还开着的 ask 卡，通知和已经回过的不要
    assert [c["id"] for c in out["cards"]] == [501] and out["cards"][0]["options"] == ["继续", "先不做"]
    # 约定：我答应的、三天内到期的
    assert [p["id"] for p in out["promises"]] == [soon["id"]]
    assert out["promises"][0]["what"] == "把照片发过去" and out["promises"][0]["in_days"] == 1 and out["promises"][0]["person"] == "示例联系人"
    # 等你点发送的信：只要 pending，主题和正文解封
    assert [x["id"] for x in out["drafts"]] == [draft_id]
    assert out["drafts"][0]["subject"] == "周四面谈" and out["drafts"][0]["why"] == "老师问过面谈时间"
    assert out["mail_todo"] == []

    # 没登录拿不到（这些都是封存的）
    with TestClient(server.build_app(settings)) as tc:
        assert tc.get("/api/space/decide").status_code == 401


def test_decide_chrome_uses_arrival_not_sample_time():
    """来信 6 小时前到、sampled_at 是刚才：顶栏和浮层不写「刚刚」，按来信时间写「小时前」或「今早」。"""
    r = subprocess.run(
        ["node", str(Path(__file__).parent / "decide_arrival_time.mjs")],
        capture_output=True, text=True, timeout=30,
    )
    assert r.returncode == 0, (r.stdout + r.stderr)[-4000:]


def test_decide_bill_age_on_desk_desktop_and_phone():
    """1280×800 与 390×844 的台面：建行账单顶栏和浮层不再写「刚刚」，正文仍是 18 天后截止。"""
    r = subprocess.run(
        ["node", str(Path(__file__).parent / "decide_arrival_browser.mjs")],
        capture_output=True, text=True, timeout=90,
    )
    assert r.returncode == 0, (r.stdout + r.stderr)[-4000:]
