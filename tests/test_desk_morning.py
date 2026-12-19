"""早上台面（2026-11-15 用户决定，年轮 ref）：前一晚那一版到了新的一天自动换成白天这一份，并放上快到期的事。

当天 06:30 打开台面是空的：停在 01:38 虹夏摆的夜间清空版（mode=evening），她一问才说出「ChatGPT 团队订阅明天到期」。"""

from __future__ import annotations

from datetime import date, datetime
from zoneinfo import ZoneInfo

import httpx
import pytest

from hakoniwa import living_desk
from hakoniwa.nenrin import NenrinClient
from hakoniwa.seal import Sealer

from fakes import FakeNenrin

TZ = ZoneInfo("Asia/Tokyo")
TODAY = date(2026, 11, 15)


def jst(day: int, hour: int, minute: int = 0) -> datetime:
    return datetime(2026, 11, day, hour, minute, tzinfo=TZ)


def test_day_starts_at_midnight():
    assert living_desk.day_start_before(jst(15, 6, 30)) == jst(15, 0)
    assert living_desk.day_start_before(jst(15, 3, 59)) == jst(15, 0)
    assert living_desk.day_start_before(jst(15, 0, 0)) == jst(15, 0)


async def _her_desk(conn, sealer, *, mode: str, at: datetime) -> None:
    await living_desk.update_desk_manifest(
        conn, sealer,
        manifest={"lead_compass": {"title": "今晚只把立牌寄掉就行", "why_now": "明天要早起。", "half_step": "盒子已经找好了。"}, "curated_cards": []},
        mode=mode, reason_note="周日夜里，台面上不留出门的话", actor="nijika", today_d=at.date(),
    )
    await conn.execute("UPDATE desk_state SET created_at = $1 WHERE is_current", at)


@pytest.mark.asyncio(loop_scope="session")
async def test_last_nights_desk_gives_way_in_the_morning(pool, clean, settings):
    sealer = Sealer(settings.seal_key.get_secret_value())
    async with pool.acquire() as conn:
        await _her_desk(conn, sealer, mode="evening", at=jst(15, 1, 38))
        night = await living_desk.get_desk_snapshot(conn, sealer, today_d=TODAY, now_dt=jst(15, 3, 0))
        assert night["curated_by"] == "nijika" and not night["overnight_replaced"]   # 4 点前还是那一晚
        morning = await living_desk.get_desk_snapshot(conn, sealer, today_d=TODAY, now_dt=jst(15, 6, 30))
        assert morning["overnight_replaced"] and morning["curated_by"] == "system" and morning["mode"] == "morning"
        assert morning["reason_note"] == "" and morning["manifest"]["lead_compass"]["title"] != "今晚只把立牌寄掉就行"
        # 她今天早上重新摆了：用她的
        await _her_desk(conn, sealer, mode="morning", at=jst(15, 7, 0))
        again = await living_desk.get_desk_snapshot(conn, sealer, today_d=TODAY, now_dt=jst(15, 8, 0))
        assert again["curated_by"] == "nijika" and not again["overnight_replaced"]


@pytest.mark.asyncio(loop_scope="session")
async def test_yesterdays_daytime_desk_with_open_cards_stays(pool, clean, settings):
    """前一天白天摆的、卡还没处理完的不换：只换夜间档或已经全部处理完的那一版。"""
    sealer = Sealer(settings.seal_key.get_secret_value())
    async with pool.acquire() as conn:
        await _her_desk(conn, sealer, mode="deep_work", at=jst(14, 15, 0))
        snap = await living_desk.get_desk_snapshot(conn, sealer, today_d=TODAY, now_dt=jst(15, 6, 30))
        assert snap["curated_by"] == "nijika" and not snap["overnight_replaced"]


@pytest.mark.asyncio(loop_scope="session")
async def test_due_soon_lists_what_expires_in_three_days(pool, clean, settings):
    sealer = Sealer(settings.seal_key.get_secret_value())
    fake = FakeNenrin()   # 图谱里 ChatGPT Team 11-16 续费
    nenrin = NenrinClient(settings, transport=httpx.MockTransport(fake.handler))
    living_desk._renewal_cache.update(day=None, at=0.0, items=[])
    async with pool.acquire() as conn:
        await conn.execute("""INSERT INTO manual_subscriptions(service, amount, currency, period, next_renewal) VALUES
            ('谷歌 20X Ultra', 420, 'CNY', 'month', '2026-11-17'), ('Google One', 1989.99, 'TRY', 'month', '2026-11-27')""")
        due = await living_desk.build_due_soon(conn, sealer, TODAY, nenrin=nenrin)
    assert [(d["title"], d["days_left"], d["kind"]) for d in due] == [("ChatGPT Team", 1, "renew"), ("谷歌 20X Ultra", 2, "renew")]
    assert all("amount" not in d for d in due)   # 只给标题和日子


@pytest.mark.asyncio(loop_scope="session")
async def test_due_soon_only_for_the_owner(pool, clean, settings):
    from starlette.testclient import TestClient
    from hakoniwa import server
    fake = FakeNenrin()
    real_n = server.NenrinClient
    s = settings.model_copy(update={"dev_owner": True})
    import pytest as _p
    mp = _p.MonkeyPatch()
    mp.setattr(server, "NenrinClient", lambda st: real_n(st, transport=httpx.MockTransport(fake.handler)))
    try:
        with TestClient(server.build_app(s), client=("127.0.0.1", 5000)) as tc:
            r = tc.get("/api/space/companion_pulse")
            assert r.status_code == 200 and "due_soon" in r.json() and "dismissed_whispers" in r.json()
            # 收起一条快到期提醒并持久化：再拉 pulse 会带回 dismissed_whispers
            wkey = "due:renew:2026-11-27:房租"
            rd = tc.post("/api/space/whisper/dismiss", json={"key": wkey, "expires_at": "2026-12-01T00:00:00Z"})
            assert rd.status_code == 200 and wkey in rd.json()["dismissed_whispers"]
            r2 = tc.get("/api/space/companion_pulse")
            assert r2.status_code == 200 and wkey in r2.json()["dismissed_whispers"]
            # 空 key 拒绝
            assert tc.post("/api/space/whisper/dismiss", json={"key": "   "}).status_code == 400
    finally:
        mp.undo()


@pytest.mark.asyncio(loop_scope="session")
async def test_dismiss_whisper_prunes_expired_and_mark_card_keeps_marked_titles(pool, clean, settings):
    sealer = Sealer(settings.seal_key.get_secret_value())
    async with pool.acquire() as conn:
        await conn.execute("DELETE FROM settings WHERE key = $1", living_desk.DESK_DISMISSED_WHISPERS_KEY)
        await conn.execute("DELETE FROM desk_card_marks")
        t0 = jst(26, 10, 0)
        res = await living_desk.dismiss_desk_whisper(
            conn, sealer, keys="due:renew:2026-11-27:房租", expires_at="2026-11-28T00:00:00Z", now_dt=t0,
        )
        assert res["dismissed_whispers"] == ["due:renew:2026-11-27:房租"]
        # 过期后自动清理，下个月同项仍会提醒
        assert await living_desk.list_dismissed_whispers(conn, sealer, now_dt=jst(30, 10, 0)) == []

        # 点了「做完了」的卡：marked_titles 保留标题与摘要，避免对应快到期细行立刻反弹
        await living_desk.update_desk_manifest(
            conn, sealer,
            manifest={
                "lead_compass": {"id": "lead-1", "title": "明天房租和两笔分期一起扣", "why_now": "27 号早上自动扣款。"},
                "curated_cards": [],
            },
            mode="morning", reason_note="", actor="nijika", today_d=date(2026, 11, 26),
        )
        after = await living_desk.mark_card(conn, sealer, card_id="lead-1", verdict="done", today_d=date(2026, 11, 26))
        assert after["cleared"] is True
        assert any("房租" in t for t in after["marked_titles"])


@pytest.mark.asyncio(loop_scope="session")
async def test_viewer_sees_dismissed_state_read_only_and_cannot_dismiss(pool, clean, settings):
    from starlette.testclient import TestClient
    from hakoniwa import server, viewer
    sealer = Sealer(settings.seal_key.get_secret_value())
    async with pool.acquire() as conn:
        await living_desk.dismiss_desk_whisper(conn, sealer, keys="due:renew:2026-11-27:房租")
        vtok = await viewer.create(conn, "test-viewer-whisper", days=1)
    s = settings.model_copy(update={"origin": "http://testserver", "rp_id": "testserver", "dev_owner": False})
    with TestClient(server.build_app(s), client=("127.0.0.1", 5000)) as vtc:
        hdr = {"Origin": "http://testserver"}
        assert vtc.post("/api/auth/view", json={"token": vtok}, headers=hdr).status_code == 200
        vp = vtc.get("/api/space/companion_pulse")
        assert vp.status_code == 200 and "due:renew:2026-11-27:房租" in vp.json()["dismissed_whispers"]
        r_forbid = vtc.post("/api/space/whisper/dismiss", json={"key": "due:renew:2026-11-27:房租"}, headers=hdr)
        assert r_forbid.status_code == 403 and r_forbid.json()["error"] == "read_only"


def test_desk_renders_due_soon_rows_in_node():
    """台面的前端契约（含快到期细行）用 node 实跑 tests/test_space_companion_pulse.mjs；原来这份没接进门禁。"""
    import subprocess
    from pathlib import Path
    r = subprocess.run(["node", "--test", str(Path(__file__).parent / "test_space_companion_pulse.mjs")], capture_output=True, text=True, timeout=120)
    assert r.returncode == 0, r.stdout[-3000:] + r.stderr[-2000:]


def test_desk_brief_popup_contract_in_node():
    """主页早报/周报/月报弹层的新鲜度筛选、稍后再看与反馈上下文契约。"""
    import subprocess
    from pathlib import Path
    r = subprocess.run(["node", str(Path(__file__).parent / "test_brief_popup.mjs")], capture_output=True, text=True, timeout=30)
    assert r.returncode == 0, r.stdout[-3000:] + r.stderr[-2000:]


def test_desk_brief_popup_browser():
    """真实 Chromium 验收主页周期简报自动弹出、切页签、标已读、稍后再看重开与带全文焦点发反馈。"""
    import subprocess
    from pathlib import Path
    from browser_env import HAVE_BROWSER
    if not HAVE_BROWSER:
        pytest.skip("无可用浏览器")
    r = subprocess.run(["node", str(Path(__file__).parent / "brief_popup_browser.mjs")], capture_output=True, text=True, timeout=60)
    assert r.returncode == 0, r.stdout[-3000:] + r.stderr[-2000:]
