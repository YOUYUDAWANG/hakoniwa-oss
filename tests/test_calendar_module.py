"""箱庭全景个人日历模块测试（2026-11-14）：
1. 全景聚合（日程 + 订阅续费 + 证件/保修到期 + 体检复查 + 生日 + 目标/约定 + 过去个人花销与生活留痕；额度重置不进日历）及双轨财务隔离；
2. Web CRUD、Sealer 密文落盘与只读旁观（hk_view）防写保护；
3. Apple 日历标准 CalDAV（RFC 4791 / RFC 5545 / RFC 6578）全生命周期读写与 ETag 并发锁；
4. Google Calendar（calendar.events）双向实时推送与断网队列补推；
5. 真无头 Chrome 浏览器行为与响应式布局验证。
"""

from __future__ import annotations

import base64
from datetime import date, datetime, time, timedelta
import json
from pathlib import Path
import subprocess
from zoneinfo import ZoneInfo

import httpx
import pytest
from starlette.testclient import TestClient

from fakes import FakeHub, FakeNenrin
from hakoniwa import (
    caldav,
    calendar_hub,
    domains,
    fx,
    gcal,
    insight,
    loop,
    mail,
    nenrin,
    observatory,
    presence,
    server,
    viewer,
)
from hakoniwa.seal import Sealer

JST = ZoneInfo("Asia/Tokyo")
OWNER_HEADERS = {"Cf-Access-Authenticated-User-Email": "owner@example.com"}

# 日历结果里不该再出现的额度字样（服务名、窗口名、标记种类）。
_QUOTA_NEEDLES = (
    "Antigravity",
    "Codex",
    "Claude Code",
    "Grok",
    "xAI",
    "Colab",
    "Cursor",
    "5 小时窗口",
    "每周额度",
    "每日额度",
    "本期额度",
    "计算单元",
    "Fast Requests",
    "quota:",
    "额度重置",
    "定期重置",
)


def _quota_markers(markers: list[dict]) -> list[dict]:
    """从一组日历标记里挑出额度重置（kind、id，或标题/角标里的额度字样）。"""
    hit = []
    for m in markers:
        blob = " ".join(str(m.get(k) or "") for k in ("id", "kind", "badge", "title", "subtitle"))
        if m.get("kind") == "quota" or str(m.get("id") or "").startswith("quota:") or any(n in blob for n in _QUOTA_NEEDLES):
            hit.append(m)
    return hit


def _calendar_surfaces(snap: dict) -> list[tuple[str, str, list[dict], list[dict]]]:
    """月历格子、近 7 天议程、右侧当天详情，各带日期、日程和标记。"""
    rows: list[tuple[str, str, list[dict], list[dict]]] = []
    for cell in snap["cells"]:
        rows.append(("cell", cell["date"], cell.get("events") or [], cell.get("markers") or []))
    for day in snap["agenda_7d"]:
        rows.append(("agenda", day["date"], day.get("events") or [], day.get("markers") or []))
    det = snap["selected_detail"]
    rows.append(("detail", det["date"], det.get("events") or [], det.get("markers") or []))
    return rows


def _setup_external_mocks(monkeypatch):
    fake = FakeNenrin()
    hub = FakeHub()
    real_nenrin = nenrin.NenrinClient
    real_loop = loop.LoopClient
    real_insight = insight.client
    monkeypatch.setattr(server, "NenrinClient", lambda s: real_nenrin(s, transport=httpx.MockTransport(fake.handler)))
    monkeypatch.setattr(loop, "LoopClient", lambda s: real_loop(s, transport=httpx.MockTransport(hub.handler)))
    monkeypatch.setattr(
        insight,
        "client",
        lambda st_cfg, transport=None, timeout=60.0: real_insight(
            st_cfg,
            transport=httpx.MockTransport(lambda req: httpx.Response(200, json={"items": [], "results": [], "content": ""})),
            timeout=timeout,
        ),
    )


@pytest.mark.asyncio(loop_scope="session")
async def test_panoramic_calendar_aggregation_and_personal_finance_isolation(pool, clean, settings):
    sealer = Sealer(settings.seal_key.get_secret_value())
    today_d = date(2026, 11, 14)

    async with pool.acquire() as conn:
        assert "calendar" in presence.VALID_POSTURES
        assert presence.POSTURE_LABELS["calendar"] == "日历"
        assert "mail" in presence.VALID_POSTURES
        assert presence.POSTURE_LABELS["mail"] == "邮箱"

        # 1. 虹夏本地写入一条日程
        await gcal.write_local(
            conn,
            sealer,
            {
                "title": "去新宿买吉他弦",
                "date": "2026-11-14",
                "time": "16:00",
                "end": "17:30",
                "location": "石桥乐器",
            },
        )

        # 2. 月度订阅（11月16日续费，且推算到12月16日）
        await conn.execute(
            """INSERT INTO manual_subscriptions (service, plan, amount, currency, period, next_renewal, active)
               VALUES ('Anthropic', 'Claude Max', 200, 'USD', 'month', $1, true)""",
            date(2026, 11, 16),
        )

        # 3. 额度重置（应留在 quotas 表、不进日历）、证件到期、设备保修、复查体检、亲友生日（MM-DD 与 YYYY-MM-DD）、进行中目标与约定
        await conn.execute(
            """INSERT INTO quotas (service, name, resets_on, reset_kind, created_by)
               VALUES ('Cursor', 'Fast Requests', $1, '定期重置', 'owner')""",
            date(2026, 11, 18),
        )
        await domains.create(
            conn,
            domains.COLLECTIONS["documents"],
            {"title": "在留卡更新", "kind": "证件", "expires_on": "2026-11-22", "owner": "个人"},
            sealer,
            "owner",
            "test",
        )
        await domains.create(
            conn,
            domains.COLLECTIONS["devices"],
            {"name": "MacBook Pro M4", "kind": "电脑", "warranty_until": "2026-11-25", "status": "在用"},
            sealer,
            "owner",
            "test",
        )
        await domains.create(
            conn,
            domains.COLLECTIONS["health_records"],
            {"on_date": "2026-05-20", "kind": "体检", "title": "视力复查", "next_due": "2026-11-26"},
            sealer,
            "owner",
            "test",
        )
        p_ryo = await domains.create(
            conn,
            domains.COLLECTIONS["people"],
            {"name": "山田凉", "relation": "伙伴", "birthday": "1999-11-28"},
            sealer,
            "owner",
            "test",
        )
        await domains.create(
            conn,
            domains.COLLECTIONS["people"],
            {"name": "后藤一里", "relation": "朋友", "birthday": "11-29"},
            sealer,
            "owner",
            "test",
        )
        await domains.create(
            conn,
            domains.COLLECTIONS["goals"],
            {"title": "声学论文初稿封版", "area": "学习", "target_date": "2026-11-20", "status": "进行中", "progress": 80},
            sealer,
            "owner",
            "test",
        )
        await domains.create(
            conn,
            domains.COLLECTIONS["promises"],
            {"direction": "我答应的", "person_id": p_ryo["id"], "what": "把贝斯谱发给凉", "due": "2026-11-19"},
            sealer,
            "owner",
            "test",
        )

        # 4. 过去日期（2026-11-12）个人支出 vs 煤炉经营支出（必须严格隔离煤炉公司轨）+ 生活留痕
        await domains.create(
            conn,
            domains.COLLECTIONS["transactions"],
            {"on_date": "2026-11-12", "direction": "支出", "amount": 1580, "currency": "JPY", "category": "餐饮", "merchant": "松屋", "owner": "个人", "note": "深夜牛丼"},
            sealer,
            "owner",
            "test",
        )
        await domains.create(
            conn,
            domains.COLLECTIONS["transactions"],
            {"on_date": "2026-11-12", "direction": "支出", "amount": 48000, "currency": "JPY", "category": "公司经营", "merchant": "駿河屋", "owner": "公司", "note": "煤炉进货不计个人花销"},
            sealer,
            "owner",
            "test",
        )
        await domains.create(
            conn,
            domains.COLLECTIONS["life_events"],
            {"on_date": "2026-11-12", "kind": "生活", "title": "下北泽旧唱片淘碟", "place": "Disk Union"},
            sealer,
            "owner",
            "test",
        )
        await domains.create(
            conn,
            domains.COLLECTIONS["journal"],
            {"on_date": "2026-11-12", "mood": 5, "body": "淘到了绝版黑胶，心情大好。"},
            sealer,
            "owner",
            "test",
        )
        await conn.execute(
            """INSERT INTO day_recordings (client_id, device, started_at, ended_at, on_date, transcript, created_by)
               VALUES ('rec_cal_1', 'iphone', $1, $2, $3, $4, 'owner')""",
            datetime(2026, 11, 12, 18, 0, tzinfo=JST),
            datetime(2026, 11, 12, 18, 5, tzinfo=JST),
            date(2026, 11, 12),
            sealer.seal("路上录的一段旋律哼唱"),
        )

        # 查询 2026-11 月历并选中过去日期 2026-11-12
        snap = await calendar_hub.build_panoramic_calendar(
            conn,
            sealer,
            settings,
            today_d=today_d,
            month_param="2026-11",
            selected_param="2026-11-12",
        )
        assert snap["ok"] is True
        assert len(snap["cells"]) == 42
        cells_by_date = {c["date"]: c for c in snap["cells"]}

        # 验证日程与各全景标记均出现在对应日期格；额度重置不出现在任何日期
        assert any("吉他弦" in e["title"] for e in cells_by_date["2026-11-14"]["events"])
        assert any(m["kind"] == "subscription" and "$200" in m["amount_text"] for m in cells_by_date["2026-11-16"]["markers"])
        assert await conn.fetchval(
            "SELECT count(*) FROM quotas WHERE service = 'Cursor' AND resets_on = $1 AND NOT archived",
            date(2026, 11, 18),
        ) == 1
        assert not _quota_markers(cells_by_date["2026-11-18"]["markers"])
        agenda_by_date = {d["date"]: d for d in snap["agenda_7d"]}
        assert not _quota_markers(agenda_by_date["2026-11-18"]["markers"])
        assert not _quota_markers(snap["selected_detail"]["markers"])
        assert any(m["kind"] == "todo" and "贝斯谱" in m["title"] for m in cells_by_date["2026-11-19"]["markers"])
        assert any(m["kind"] == "todo" and "论文初稿" in m["title"] for m in cells_by_date["2026-11-20"]["markers"])
        assert any(m["kind"] == "expiry" and "在留卡" in m["title"] for m in cells_by_date["2026-11-22"]["markers"])
        assert any(m["kind"] == "expiry" and "MacBook" in m["title"] for m in cells_by_date["2026-11-25"]["markers"])
        assert any(m["kind"] == "health" and "视力复查" in m["title"] for m in cells_by_date["2026-11-26"]["markers"])
        assert any(m["kind"] == "birthday" and "山田凉" in m["title"] and "27 岁" in m["subtitle"] for m in cells_by_date["2026-11-28"]["markers"])
        assert any(m["kind"] == "birthday" and "后藤一里" in m["title"] for m in cells_by_date["2026-11-29"]["markers"])

        # 验证下个月（2026-12）自动推算月度订阅续费
        snap_dec = await calendar_hub.build_panoramic_calendar(
            conn, sealer, settings, today_d=today_d, month_param="2026-12"
        )
        dec_cells = {c["date"]: c for c in snap_dec["cells"]}
        assert any(m["kind"] == "subscription" and "Anthropic" in m["title"] for m in dec_cells["2026-12-16"]["markers"])

        # 验证过去日期详情仅含个人支出（¥1,580），绝不混入 ¥48,000 公司采购成本
        det = snap["selected_detail"]
        assert det["date"] == "2026-11-12"
        assert det["finance"]["expense_jpy"] == 1580
        assert len(det["finance"]["items"]) == 1
        assert det["finance"]["items"][0]["merchant"] == "松屋"
        assert det["traces"]["life_events"][0]["title"] == "下北泽旧唱片淘碟"
        assert "绝版黑胶" in det["traces"]["journal"][0]["body"]
        assert det["traces"]["recordings_count"] == 1
        assert len(snap["agenda_7d"]) == 7
        for _where, _on, _events, markers in _calendar_surfaces(snap):
            assert not _quota_markers(markers)
        for _where, _on, _events, markers in _calendar_surfaces(snap_dec):
            assert not _quota_markers(markers)


@pytest.mark.asyncio(loop_scope="session")
async def test_stopped_replacement_hides_auto_renewal_on_calendar(pool, clean, settings):
    """用来替换自动订阅的手工订阅停订后，日历当天和近 7 天不再投影那条自动续费；房租和另外两笔照旧。重新启用只留手工这一条。"""
    sealer = Sealer(settings.seal_key.get_secret_value())
    today_d = date(2026, 11, 24)
    async with pool.acquire() as conn:
        await conn.execute(
            """INSERT INTO charges(account, merchant, product, kind, amount, currency, period, charged_on)
               VALUES ('me@example.com', 'Apple', 'App Store 20 TB 月付', 'subscription', 1989.99, 'TRY', 'month', $1)""",
            date(2026, 10, 27),
        )
        before = await mail.subscriptions(conn, today_d)
        apple = next(
            s for s in before["subscriptions"]
            if s["merchant"] == "Apple" and s["amount"] == pytest.approx(1989.99) and not s["lapsed"]
        )
        assert apple["next_renewal"] == "2026-11-27"
        manual = await mail.save_manual_subscription(conn, {
            "service": "Google One", "plan": "20 TB", "amount": 1800, "currency": "TRY", "period": "month",
            "next_renewal": "2026-11-27", "owner": "个人", "replaces_key": apple["sub_key"],
            "note": "10月27日那笔是5X，11月起不续", "active": False,
        })
        stopped = await mail.subscriptions(conn, today_d)
        assert all(s["sub_key"] not in (apple["sub_key"], manual["sub_key"]) for s in stopped["subscriptions"])
        assert "TRY" not in stopped["monthly_total"]

        for merchant, amount, category in (("房租", 73440, "住房"), ("Paidy", 4994, "日用"), ("Paidy", 611, "日用")):
            await domains.create(
                conn,
                domains.COLLECTIONS["transactions"],
                {
                    "on_date": "2026-11-27", "direction": "支出", "amount": amount, "currency": "JPY",
                    "category": category, "merchant": merchant, "owner": "个人",
                },
                sealer,
                "owner",
                "test",
            )

        snap = await calendar_hub.build_panoramic_calendar(
            conn, sealer, settings, today_d=today_d, month_param="2026-11", selected_param="2026-11-27",
        )
        detail = snap["selected_detail"]
        detail_blob = json.dumps(detail["markers"], ensure_ascii=False)
        agenda = next(day for day in snap["agenda_7d"] if day["date"] == "2026-11-27")
        agenda_blob = json.dumps(agenda["markers"], ensure_ascii=False)
        assert "Apple 续费" not in detail_blob and "Apple 续费" not in agenda_blob
        assert "1,989.99" not in detail_blob and "1,989.99" not in agenda_blob
        merchants = [item["merchant"] for item in detail["finance"]["items"]]
        assert merchants.count("房租") == 1 and merchants.count("Paidy") == 2
        assert any(item["amount"] == 73440 for item in detail["finance"]["items"])

        await mail.save_manual_subscription(conn, {
            "id": manual["id"], "service": "Google One", "plan": "20 TB", "amount": 1800, "currency": "TRY",
            "period": "month", "next_renewal": "2026-11-27", "owner": "个人", "active": True,
        })
        shown = await mail.subscriptions(conn, today_d)
        live_try = [s for s in shown["subscriptions"] if s["currency"] == "TRY" and not s["lapsed"]]
        assert [s["sub_key"] for s in live_try] == [manual["sub_key"]]
        assert shown["monthly_total"]["TRY"] == pytest.approx(1800)
        snap_on = await calendar_hub.build_panoramic_calendar(
            conn, sealer, settings, today_d=today_d, month_param="2026-11", selected_param="2026-11-27",
        )
        titles = [m["title"] for m in snap_on["selected_detail"]["markers"] if m["kind"] == "subscription"]
        assert titles == ["Google One 续费"]
        assert "1,989.99" not in json.dumps(snap_on["selected_detail"]["markers"], ensure_ascii=False)
        back = [item["merchant"] for item in snap_on["selected_detail"]["finance"]["items"]]
        assert back.count("房租") == 1 and back.count("Paidy") == 2


@pytest.mark.asyncio(loop_scope="session")
async def test_same_day_quota_reset_is_absent_while_real_schedule_stays(pool, clean, settings):
    """同一天既有额度重置也有真日程时，月历、近 7 天议程、当天详情只留真日程。

    覆盖 Antigravity / Codex / Claude Code / Grok / xAI / Colab，以及 5 小时窗口、每周、每日、本期额度。
    quotas 表保留这些行，日历只是不再引用。
    """
    sealer = Sealer(settings.seal_key.get_secret_value())
    today_d = date(2026, 11, 14)
    same_day = date(2026, 11, 16)
    quiet_in_agenda = date(2026, 11, 18)
    quiet_in_month = date(2026, 11, 25)

    async with pool.acquire() as conn:
        await gcal.write_local(
            conn,
            sealer,
            {
                "title": "和虹夏对谱",
                "date": same_day.isoformat(),
                "time": "19:00",
                "end": "21:00",
                "location": "Live House",
            },
        )
        quota_rows = [
            ("Antigravity", "5 小时窗口", same_day, datetime(2026, 11, 16, 18, 0, tzinfo=JST), "定期重置"),
            ("Codex", "每周额度", same_day, None, "定期重置"),
            ("Claude Code", "每日额度", same_day, None, "定期重置"),
            ("Grok", "本期额度", same_day, None, "定期重置"),
            ("xAI", "每周额度", quiet_in_agenda, None, "定期重置"),
            ("Colab", "计算单元", quiet_in_month, None, "到期作废"),
        ]
        await conn.executemany(
            """INSERT INTO quotas (service, name, resets_on, resets_at, reset_kind, created_by)
               VALUES ($1, $2, $3, $4, $5, 'owner')""",
            quota_rows,
        )
        stored = await conn.fetchval("SELECT count(*) FROM quotas WHERE NOT archived AND resets_on IS NOT NULL")
        assert stored == len(quota_rows)

        snap = await calendar_hub.build_panoramic_calendar(
            conn,
            sealer,
            settings,
            today_d=today_d,
            month_param="2026-11",
            selected_param=same_day.isoformat(),
        )
        assert snap["ok"] is True
        assert snap["selected_detail"]["date"] == same_day.isoformat()

        leaked = [
            (where, on, m)
            for where, on, _events, markers in _calendar_surfaces(snap)
            for m in _quota_markers(markers)
        ]
        assert leaked == []

        blob = json.dumps(
            {
                "cells": snap["cells"],
                "agenda_7d": snap["agenda_7d"],
                "selected_detail": snap["selected_detail"],
            },
            ensure_ascii=False,
        )
        for needle in _QUOTA_NEEDLES:
            assert needle not in blob, needle

        seen_real = {where: False for where in ("cell", "agenda", "detail")}
        for where, on, events, markers in _calendar_surfaces(snap):
            titles = [e["title"] for e in events]
            if on == same_day.isoformat():
                assert "和虹夏对谱" in titles, (where, titles)
                assert markers == [] or all(m["kind"] != "quota" for m in markers)
                seen_real[where] = True
            else:
                assert "和虹夏对谱" not in titles
        assert seen_real == {"cell": True, "agenda": True, "detail": True}

        cells_by_date = {c["date"]: c for c in snap["cells"]}
        for quiet in (quiet_in_agenda, quiet_in_month):
            cell = cells_by_date[quiet.isoformat()]
            assert cell["events"] == []
            assert cell["markers"] == []
        agenda_by_date = {d["date"]: d for d in snap["agenda_7d"]}
        assert quiet_in_agenda.isoformat() in agenda_by_date
        assert quiet_in_month.isoformat() not in agenda_by_date
        assert agenda_by_date[quiet_in_agenda.isoformat()]["events"] == []
        assert agenda_by_date[quiet_in_agenda.isoformat()]["markers"] == []

        # 选中只有额度重置的那一天，右侧详情同样不列出它
        snap_quiet = await calendar_hub.build_panoramic_calendar(
            conn,
            sealer,
            settings,
            today_d=today_d,
            month_param="2026-11",
            selected_param=quiet_in_agenda.isoformat(),
        )
        quiet_det = snap_quiet["selected_detail"]
        assert quiet_det["date"] == quiet_in_agenda.isoformat()
        assert quiet_det["events"] == []
        assert quiet_det["markers"] == []
        for _where, _on, _events, markers in _calendar_surfaces(snap_quiet):
            assert not _quota_markers(markers)

        assert await conn.fetchval("SELECT count(*) FROM quotas WHERE NOT archived AND resets_on IS NOT NULL") == stored


@pytest.mark.asyncio(loop_scope="session")
async def test_web_calendar_crud_sealer_encryption_and_viewer_readonly(pool, clean, settings, monkeypatch):
    _setup_external_mocks(monkeypatch)
    sealer = Sealer(settings.seal_key.get_secret_value())
    async with pool.acquire() as conn:
        view_token = await viewer.create(conn, "nijika-cal-readonly")

    s = settings.model_copy(update={"dev_owner": True})
    with TestClient(server.build_app(s), client=("127.0.0.1", 5000)) as tc:
        origin_hdrs = {**OWNER_HEADERS, "Origin": s.origin}
        view_cookie_hdr = {"Cookie": f"hk_view={view_token}"}

        # 1. 只读旁观请求（hk_view cookie）读日历：PostgreSQL default_transaction_read_only = on 下必须 200 OK 不写炸
        r_view_get = tc.get("/api/space/calendar?month=2026-11", headers=view_cookie_hdr)
        assert r_view_get.status_code == 200
        assert r_view_get.json()["ok"] is True

        # 只读旁观写日程必须在中间件层被拦下 403
        r_view_post = tc.post(
            "/api/space/calendar/events",
            headers={**view_cookie_hdr, "Origin": s.origin},
            json={"title": "旁观越权写入", "date": "2026-11-15"},
        )
        assert r_view_post.status_code == 403

        # 2. 本人 Web 新建日程 + 参数校验
        r_bad = tc.post(
            "/api/space/calendar/events",
            headers=origin_hdrs,
            json={"title": "", "date": "2026-11-15"},
        )
        assert r_bad.status_code == 400

        r_create = tc.post(
            "/api/space/calendar/events",
            headers=origin_hdrs,
            json={
                "title": "研究室声学实验讨论",
                "date": "2026-11-15",
                "all_day": False,
                "start_time": "13:30",
                "end_time": "15:00",
                "location": "63号馆 502",
                "description": "带上麦克风阵列标定数据",
            },
        )
        assert r_create.status_code == 201
        ev = r_create.json()["event"]
        ev_id = ev["id"]
        assert ev["title"] == "研究室声学实验讨论"
        assert ev["start_time"] == "13:30" and ev["end_time"] == "15:00"

        # 3. 修改日程
        r_patch = tc.patch(
            "/api/space/calendar/events",
            headers=origin_hdrs,
            json={
                "id": ev_id,
                "title": "研究室声学实验讨论（改期）",
                "date": "2026-11-16",
                "all_day": False,
                "start_time": "14:00",
                "end_time": "16:00",
                "location": "63号馆 504",
                "description": "改到 504 会议室",
            },
        )
        assert r_patch.status_code == 200
        assert r_patch.json()["event"]["date"] == "2026-11-16"

    # 核验数据库底层 100% Sealer 加密存储
    async with pool.acquire() as conn:
        raw_row = await conn.fetchrow("SELECT summary, location, description FROM calendar_events WHERE id=$1", ev_id)
        assert raw_row is not None
        for col in ("summary", "location", "description"):
            assert raw_row[col].startswith("enc:v1:")
        assert sealer.open(raw_row["summary"]) == "研究室声学实验讨论（改期）"

    # 4. 删除日程并确认不再出现在日历视图中（新建实例避免重入同一个 session_manager）
    with TestClient(server.build_app(s), client=("127.0.0.1", 5000)) as tc2:
        origin_hdrs = {**OWNER_HEADERS, "Origin": s.origin}
        r_del = tc2.delete(f"/api/space/calendar/events?id={ev_id}", headers=origin_hdrs)
        assert r_del.status_code == 200
        r_after = tc2.get("/api/space/calendar?month=2026-11&selected=2026-11-16", headers=OWNER_HEADERS)
        assert r_after.status_code == 200
        assert not any(x["id"] == ev_id for x in r_after.json()["selected_detail"]["events"])


@pytest.mark.asyncio(loop_scope="session")
async def test_caldav_rfc_protocol_lifecycle_for_apple_calendar(pool, clean, settings, monkeypatch):
    _setup_external_mocks(monkeypatch)
    sealer = Sealer(settings.seal_key.get_secret_value())

    # 先让虹夏在本地记一条日程，稍后验证 iPhone/Mac CalDAV 能直接拉走它
    async with pool.acquire() as conn:
        await gcal.write_local(
            conn,
            sealer,
            {
                "title": "虹夏提醒：带雨伞出门",
                "date": "2026-11-17",
                "time": "09:00",
                "end": "09:30",
                "location": "玄关",
            },
        )

    s = settings.model_copy(update={"dev_owner": True})
    app = server.build_app(s)
    with TestClient(app, client=("127.0.0.1", 5000)) as tc:
        origin_hdrs = {**OWNER_HEADERS, "Origin": s.origin}

        # 1. /.well-known/caldav 301 跳转 + 未认证 401 质询
        r_wk = tc.get("/.well-known/caldav", follow_redirects=False)
        assert r_wk.status_code == 301
        assert r_wk.headers["location"] == "/dav/calendar/"

        r_unauth = tc.request("PROPFIND", "/dav/calendar/", headers={"Depth": "0"})
        assert r_unauth.status_code == 401
        assert "Basic" in r_unauth.headers.get("www-authenticate", "")

        # 2. 获取 CalDAV 专用密码并检查数据库加密保存
        r_tok = tc.post("/api/space/calendar/caldav-token", headers=origin_hdrs, json={"rotate": False})
        assert r_tok.status_code == 200
        token = r_tok.json()["token"]
        assert token.startswith("hkcal_")

        basic = base64.b64encode(f"owner:{token}".encode()).decode()
        dav_hdrs = {"Authorization": f"Basic {basic}"}

        # 3. OPTIONS + 三级 PROPFIND 服务发现（根 -> principal -> default 日历集合含 <D:write/>）
        r_opt = tc.options("/dav/calendar/", headers=dav_hdrs)
        assert r_opt.status_code == 200
        assert "calendar-access" in r_opt.headers.get("dav", "")

        r_pf_root = tc.request(
            "PROPFIND",
            "/dav/calendar/",
            headers={**dav_hdrs, "Depth": "0", "Content-Type": "application/xml"},
            content='<?xml version="1.0"?><d:propfind xmlns:d="DAV:"><d:prop><d:current-user-principal/></d:prop></d:propfind>',
        )
        assert r_pf_root.status_code == 207
        assert "/dav/calendar/principal/" in r_pf_root.text

        r_pf_prin = tc.request(
            "PROPFIND",
            "/dav/calendar/principal/",
            headers={**dav_hdrs, "Depth": "0", "Content-Type": "application/xml"},
            content='<?xml version="1.0"?><d:propfind xmlns:d="DAV:" xmlns:c="urn:ietf:params:xml:ns:caldav"><d:prop><c:calendar-home-set/></d:prop></d:propfind>',
        )
        assert r_pf_prin.status_code == 207
        assert "/dav/calendar/calendars/" in r_pf_prin.text

        r_pf_cal = tc.request(
            "PROPFIND",
            "/dav/calendar/calendars/default/",
            headers={**dav_hdrs, "Depth": "1", "Content-Type": "application/xml"},
            content='<?xml version="1.0"?><d:propfind xmlns:d="DAV:" xmlns:cs="http://calendarserver.org/ns/"><d:prop><d:resourcetype/><cs:getctag/><d:current-user-privilege-set/><d:getetag/></d:prop></d:propfind>',
        )
        assert r_pf_cal.status_code == 207
        assert ":write" in r_pf_cal.text
        assert ".ics" in r_pf_cal.text  # 虹夏记的日程已被枚举为 .ics 资源

        # 4. Apple 日历 PUT 新建一条 .ics 日程 + If-None-Match 并发保护
        ics_create = "\r\n".join([
            "BEGIN:VCALENDAR",
            "VERSION:2.0",
            "PRODID:-//Apple Inc.//macOS 15.0//EN",
            "BEGIN:VEVENT",
            "UID:apple-mac-ev-001",
            "DTSTAMP:20261114T010000Z",
            "DTSTART;TZID=Asia/Tokyo:20261118T190000",
            "DTEND;TZID=Asia/Tokyo:20261118T210000",
            "SUMMARY:下北泽排练房合奏",
            "LOCATION:Studio Noah",
            "DESCRIPTION:练新曲副歌切分音",
            "END:VEVENT",
            "END:VCALENDAR",
            "",
        ])
        r_put1 = tc.put(
            "/dav/calendar/calendars/default/apple-mac-ev-001.ics",
            headers={**dav_hdrs, "Content-Type": "text/calendar; charset=utf-8", "If-None-Match": "*"},
            content=ics_create,
        )
        assert r_put1.status_code == 201
        etag1 = r_put1.headers["etag"]
        assert etag1.startswith('"')

        # 重复带 If-None-Match: * 必须返回 412 Precondition Failed
        r_put_dup = tc.put(
            "/dav/calendar/calendars/default/apple-mac-ev-001.ics",
            headers={**dav_hdrs, "Content-Type": "text/calendar; charset=utf-8", "If-None-Match": "*"},
            content=ics_create,
        )
        assert r_put_dup.status_code == 412

        # 5. 箱庭 Web 全景日历立刻能看到 Apple 日历刚建的事件
        r_web = tc.get("/api/space/calendar?month=2026-11&selected=2026-11-18", headers=OWNER_HEADERS)
        assert r_web.status_code == 200
        day_evs = r_web.json()["selected_detail"]["events"]
        assert any(e["title"] == "下北泽排练房合奏" and e["source_label"] == "Apple 日历" for e in day_evs)

        # 6. REPORT calendar-multiget & sync-collection 增量拉取（含虹夏记的日程）
        r_sync0 = tc.request(
            "REPORT",
            "/dav/calendar/calendars/default/",
            headers={**dav_hdrs, "Depth": "1", "Content-Type": "application/xml"},
            content='<?xml version="1.0"?><d:sync-collection xmlns:d="DAV:"><d:sync-token/><d:sync-level>1</d:sync-level><d:prop><d:getetag/></d:prop></d:sync-collection>',
        )
        assert r_sync0.status_code == 207
        assert "sync-token" in r_sync0.text
        assert "apple-mac-ev-001.ics" in r_sync0.text

        r_get_ics = tc.get("/dav/calendar/calendars/default/apple-mac-ev-001.ics", headers=dav_hdrs)
        assert r_get_ics.status_code == 200
        assert "SUMMARY:下北泽排练房合奏" in r_get_ics.text
        assert "BEGIN:VTIMEZONE" in r_get_ics.text

        # 7. If-Match 更新与错误 ETag 拦截
        ics_update = ics_create.replace("下北泽排练房合奏", "下北泽 Studio Noah 晚间合奏")
        r_bad_etag = tc.put(
            "/dav/calendar/calendars/default/apple-mac-ev-001.ics",
            headers={**dav_hdrs, "Content-Type": "text/calendar; charset=utf-8", "If-Match": '"wrong-etag"'},
            content=ics_update,
        )
        assert r_bad_etag.status_code == 412

        r_put2 = tc.put(
            "/dav/calendar/calendars/default/apple-mac-ev-001.ics",
            headers={**dav_hdrs, "Content-Type": "text/calendar; charset=utf-8", "If-Match": etag1},
            content=ics_update,
        )
        assert r_put2.status_code == 204
        assert r_put2.headers["etag"] != etag1

        # 8. DELETE 删除日程
        r_del = tc.delete("/dav/calendar/calendars/default/apple-mac-ev-001.ics", headers=dav_hdrs)
        assert r_del.status_code == 204
        r_get_404 = tc.get("/dav/calendar/calendars/default/apple-mac-ev-001.ics", headers=dav_hdrs)
        assert r_get_404.status_code == 404

    async with pool.acquire() as conn:
        raw_tok = await conn.fetchval("SELECT value FROM settings WHERE key = $1", caldav.SETTINGS_TOKEN_KEY)
        assert raw_tok.startswith("enc:v1:")


@pytest.mark.asyncio(loop_scope="session")
async def test_google_calendar_bidirectional_sync_and_offline_queue(pool, clean, settings, monkeypatch):
    _setup_external_mocks(monkeypatch)
    sealer = Sealer(settings.seal_key.get_secret_value())
    assert mail.CAL_SCOPE == "https://www.googleapis.com/auth/calendar.events"

    async with pool.acquire() as conn:
        await mail.save_client(conn, sealer, "123456-testcal.apps.googleusercontent.com", "gsec_test_123", "owner")
        await conn.execute(
            """INSERT INTO mail_accounts (email, kind, refresh_token, scope, connected_by, needs_reauth)
               VALUES ('me@example.com', 'gmail', $1, $2, 'owner', false)""",
            sealer.seal("rt_google_cal_rw"),
            f"https://www.googleapis.com/auth/gmail.readonly {mail.CAL_SCOPE}",
        )
        st_mail = await mail.status(conn, sealer, settings)
        assert st_mail["accounts"][0]["calendar"] is True
        assert st_mail["accounts"][0]["calendar_write"] is True

    calls: list[tuple[str, str, dict | None]] = []
    simulate_offline = False

    def google_handler(req: httpx.Request) -> httpx.Response:
        nonlocal simulate_offline
        url_path = req.url.path
        if url_path == "/token":
            return httpx.Response(200, json={"access_token": "at_mock_123", "expires_in": 3600})
        if simulate_offline:
            return httpx.Response(503, json={"error": {"message": "Service Unavailable"}})
        body_json = json.loads(req.content.decode()) if req.content else None
        calls.append((req.method, url_path, body_json))

        if req.method == "POST" and url_path == "/calendar/v3/calendars/primary/events":
            return httpx.Response(200, json={
                "id": "gcal_remote_99",
                "status": "confirmed",
                "summary": body_json["summary"],
                "location": body_json.get("location", ""),
                "description": body_json.get("description", ""),
                "start": body_json["start"],
                "end": body_json["end"],
                "htmlLink": "https://calendar.google.com/event?eid=99",
                "etag": '"g-etag-1"',
                "iCalUID": "user@example.com",
            })
        if req.method == "PATCH" and url_path == "/calendar/v3/calendars/primary/events/gcal_remote_99":
            return httpx.Response(200, json={
                "id": "gcal_remote_99",
                "status": "confirmed",
                "summary": body_json["summary"],
                "location": body_json.get("location", ""),
                "description": body_json.get("description", ""),
                "start": body_json["start"],
                "end": body_json["end"],
                "etag": '"g-etag-2"',
            })
        if req.method == "DELETE" and url_path == "/calendar/v3/calendars/primary/events/gcal_remote_99":
            return httpx.Response(204)
        if req.method == "GET" and url_path == "/calendar/v3/users/me/calendarList":
            return httpx.Response(200, json={"items": [{"id": "primary", "summary": "me@example.com", "primary": True, "selected": True}]})
        if req.method == "GET" and url_path == "/calendar/v3/calendars/primary/events":
            return httpx.Response(200, json={"items": [], "nextSyncToken": "sync_tok_after_push"})
        return httpx.Response(404)

    s = settings.model_copy(
        update={
            "dev_owner": True,
            "google_client_id": "cid_test",
            "google_client_secret": settings.seal_key,
        }
    )
    monkeypatch.setattr(server.state, "google_transport", httpx.MockTransport(google_handler), raising=False)
    app = server.build_app(s)
    with TestClient(app, client=("127.0.0.1", 5000)) as tc:
        origin_hdrs = {**OWNER_HEADERS, "Origin": s.origin}

        # 1. 在线创建：立即 POST 推向 Google Primary Calendar，且保留原 uid 不漂移
        r_c = tc.post(
            "/api/space/calendar/events",
            headers=origin_hdrs,
            json={
                "title": "和导师过论文终稿",
                "date": "2026-11-20",
                "all_day": False,
                "start_time": "10:00",
                "end_time": "11:30",
                "location": "早稻田校区",
            },
        )
        assert r_c.status_code == 201
        created = r_c.json()["event"]
        assert r_c.json()["sync_result"] == "synced"
        assert created["id"] == "me@example.com/primary/gcal_remote_99"
        orig_uid = created["uid"]
        assert orig_uid.startswith("hk-")
        assert any(m == "POST" and p.endswith("/calendars/primary/events") for m, p, _ in calls)

        # 2. 在线编辑：立即 PATCH 同步到 Google，uid 依然恒定
        r_u = tc.patch(
            "/api/space/calendar/events",
            headers=origin_hdrs,
            json={
                "id": created["id"],
                "title": "和导师过论文终稿（定稿）",
                "date": "2026-11-20",
                "all_day": False,
                "start_time": "10:30",
                "end_time": "12:00",
                "location": "早稻田校区",
            },
        )
        assert r_u.status_code == 200
        assert r_u.json()["event"]["uid"] == orig_uid
        assert any(m == "PATCH" and p.endswith("/events/gcal_remote_99") for m, p, _ in calls)

        # 3. 在线删除：立即向 Google 发出 DELETE
        r_d = tc.delete(f"/api/space/calendar/events?id={created['id']}", headers=origin_hdrs)
        assert r_d.status_code == 200
        assert any(m == "DELETE" and p.endswith("/events/gcal_remote_99") for m, p, _ in calls)

        # 4. 模拟断网（503）：新建日程保存在本地队列 pending_push，恢复网络后点「同步」自动补推成功
        simulate_offline = True
        r_off = tc.post(
            "/api/space/calendar/events",
            headers=origin_hdrs,
            json={"title": "断网时记下的看展计划", "date": "2026-11-23", "all_day": True},
        )
        assert r_off.status_code == 201
        assert r_off.json()["event"]["sync_state"] == "pending_push"

        simulate_offline = False
        r_sync = tc.post("/api/space/calendar/sync", headers=origin_hdrs, json={})
        assert r_sync.status_code == 200
        assert r_sync.json()["result"]["me@example.com"]["pushed"] >= 1


def test_repeat_dates_cover_rules_caps_and_short_months():
    from datetime import date as d
    assert calendar_hub.repeat_dates(d(2026, 11, 18), "weekly", d(2026, 12, 9)) == [d(2026, 11, 18), d(2026, 11, 25), d(2026, 12, 2), d(2026, 12, 9)]
    assert calendar_hub.repeat_dates(d(2026, 11, 18), "biweekly", d(2026, 12, 16)) == [d(2026, 11, 18), d(2026, 12, 2), d(2026, 12, 16)]
    assert calendar_hub.repeat_dates(d(2026, 1, 31), "monthly", d(2026, 6, 30)) == [d(2026, 1, 31), d(2026, 3, 31), d(2026, 5, 31)]   # 没有 31 号的月份跳过
    assert len(calendar_hub.repeat_dates(d(2026, 11, 18), "daily", d(2027, 11, 18))) == calendar_hub.REPEAT_MAX                    # 封顶
    assert calendar_hub.parse_repeat({"repeat": {"rule": "weekly", "until": "2026-11-20"}}, d(2026, 11, 18)) is None              # 只排得出一次：当不重复
    for bad in ({"rule": "yearly", "until": "2027-01-01"}, {"rule": "weekly", "until": "2026-11-01"}, {"rule": "weekly", "until": "2028-01-01"}):
        with pytest.raises(calendar_hub.CalendarInputError):
            calendar_hub.parse_repeat({"repeat": bad}, d(2026, 11, 18))


@pytest.mark.asyncio(loop_scope="session")
async def test_repeating_event_is_one_series_editable_and_removable_as_a_whole_in_google_too(pool, clean, settings, monkeypatch):
    """每周组会只建一次：建成一串单独的日程（同一个串号），第一条马上推 Google、其余排队推；
    改的时候能只改这一次 / 这一次和以后的；整串一步删掉，Google 那边每一条都跟着删。"""
    _setup_external_mocks(monkeypatch)
    sealer = Sealer(settings.seal_key.get_secret_value())
    async with pool.acquire() as conn:
        await mail.save_client(conn, sealer, "123456-testcal.apps.googleusercontent.com", "gsec_test_123", "owner")
        await conn.execute(
            """INSERT INTO mail_accounts (email, kind, refresh_token, scope, connected_by, needs_reauth)
               VALUES ('me@example.com', 'gmail', $1, $2, 'owner', false)""",
            sealer.seal("rt_google_cal_rw"), f"https://www.googleapis.com/auth/gmail.readonly {mail.CAL_SCOPE}",
        )
    remote: dict[str, dict] = {}
    calls: list[tuple[str, str]] = []

    def google(req: httpx.Request) -> httpx.Response:
        path = req.url.path
        if path == "/token":
            return httpx.Response(200, json={"access_token": "at", "expires_in": 3600})
        calls.append((req.method, path))
        body = json.loads(req.content.decode()) if req.content else {}
        if req.method == "POST" and path == "/calendar/v3/calendars/primary/events":
            gid = f"g{len(remote) + 1}"
            remote[gid] = body | {"id": gid, "status": "confirmed", "iCalUID": body.get("iCalUID") or f"{gid}@google.com"}
            return httpx.Response(200, json=remote[gid])
        if path.startswith("/calendar/v3/calendars/primary/events/"):
            gid = path.rsplit("/", 1)[-1]
            if req.method == "DELETE":
                remote.pop(gid, None)
                return httpx.Response(204)
            if req.method in ("PATCH", "PUT") and gid in remote:
                remote[gid].update(body)
                return httpx.Response(200, json=remote[gid])
            if req.method == "GET" and gid in remote:
                return httpx.Response(200, json=remote[gid])
            return httpx.Response(404)
        if req.method == "GET" and path == "/calendar/v3/users/me/calendarList":
            return httpx.Response(200, json={"items": [{"id": "primary", "summary": "me@example.com", "primary": True, "selected": True}]})
        if req.method == "GET" and path == "/calendar/v3/calendars/primary/events":
            return httpx.Response(200, json={"items": [], "nextSyncToken": "tok"})
        return httpx.Response(404)

    s = settings.model_copy(update={"dev_owner": True, "google_client_id": "cid_test", "google_client_secret": settings.seal_key})
    monkeypatch.setattr(server.state, "google_transport", httpx.MockTransport(google), raising=False)
    with TestClient(server.build_app(s), client=("127.0.0.1", 5000)) as tc:
        h = {**OWNER_HEADERS, "Origin": s.origin}
        made = tc.post("/api/space/calendar/events", headers=h, json={
            "title": "研究室组会", "date": "2026-11-18", "start_time": "13:00", "end_time": "14:30", "location": "63 号馆",
            "repeat": {"rule": "weekly", "until": "2026-12-09"}})
        assert made.status_code == 201, made.text
        first = made.json()["event"]
        assert made.json()["event"]["series_count"] == 4 and first["series"]["label"] == "每周"
        assert len(remote) == 1                                            # 第一条马上推了，其余排队
        assert tc.post("/api/space/calendar/sync", headers=h, json={}).status_code == 200
        assert len(remote) == 4                                            # 排队的也推上去了

        async with pool.acquire() as conn:
            rows = await conn.fetch("SELECT id, series_id, start_at FROM calendar_events WHERE status <> 'cancelled' ORDER BY start_at")
        assert len(rows) == 4 and len({r["series_id"] for r in rows}) == 1 and rows[0]["series_id"]   # 推上去换了编号，串号还在
        days = [r["start_at"].astimezone(ZoneInfo("Asia/Tokyo")).strftime("%m-%d %H:%M") for r in rows]
        assert days == ["11-18 13:00", "11-25 13:00", "12-02 13:00", "12-09 13:00"]

        # 第三次起改到 14:00、换地点：前两次不动
        third = rows[2]["id"]
        ch = tc.patch("/api/space/calendar/events", headers=h, json={
            "id": third, "scope": "following", "title": "研究室组会", "date": "2026-12-02", "start_time": "14:00", "end_time": "15:00", "location": "51 号馆"})
        assert ch.status_code == 200 and ch.json()["event"]["changed"] == 2
        async with pool.acquire() as conn:
            got = await conn.fetch("SELECT start_at, location FROM calendar_events WHERE status <> 'cancelled' ORDER BY start_at")
        assert [r["start_at"].astimezone(ZoneInfo("Asia/Tokyo")).strftime("%m-%d %H:%M") for r in got] == ["11-18 13:00", "11-25 13:00", "12-02 14:00", "12-09 14:00"]
        assert [sealer.open(r["location"]) for r in got] == ["63 号馆", "63 号馆", "51 号馆", "51 号馆"]
        assert tc.post("/api/space/calendar/sync", headers=h, json={}).status_code == 200
        assert sorted(e.get("location") for e in remote.values()) == ["51 号馆", "51 号馆", "63 号馆", "63 号馆"]   # Google 那边也改了

        # 只删这一次：其余还在
        one = tc.delete(f"/api/space/calendar/events?id={rows[1]['id']}&scope=one", headers=h)
        assert one.status_code == 200 and one.json()["count"] == 1

        # 整串一步删掉：箱庭里都没了，Google 那边一条不剩
        gone = tc.delete(f"/api/space/calendar/events?id={rows[0]['id']}&scope=all", headers=h)
        assert gone.status_code == 200 and gone.json()["count"] == 3
        assert tc.post("/api/space/calendar/sync", headers=h, json={}).status_code == 200
        async with pool.acquire() as conn:
            assert await conn.fetchval("SELECT count(*) FROM calendar_events WHERE status <> 'cancelled'") == 0
        assert remote == {}

        bad = tc.delete(f"/api/space/calendar/events?id={rows[0]['id']}&scope=everything", headers=h)
        assert bad.status_code == 400


@pytest.mark.asyncio(loop_scope="session")
async def test_repeating_event_without_google_stays_local(pool, clean, settings, monkeypatch):
    """没接 Google（本机预览就是这样）：一串照样建在箱庭里，不往外发任何请求。"""
    _setup_external_mocks(monkeypatch)
    sent: list[str] = []
    monkeypatch.setattr(server.state, "google_transport", httpx.MockTransport(lambda req: (sent.append(str(req.url)), httpx.Response(500))[1]), raising=False)
    s = settings.model_copy(update={"dev_owner": True})
    with TestClient(server.build_app(s), client=("127.0.0.1", 5000)) as tc:
        h = {**OWNER_HEADERS, "Origin": s.origin}
        r = tc.post("/api/space/calendar/events", headers=h, json={"title": "每两周的读书会", "date": "2026-11-18", "all_day": True,
                                                                   "repeat": {"rule": "biweekly", "until": "2027-01-13"}})
        assert r.status_code == 201 and r.json()["event"]["series_count"] == 5
        cal = tc.get("/api/space/calendar?month=2026-12").json()
        assert "每两周的读书会" in json.dumps(cal, ensure_ascii=False)
    assert sent == []


def test_blank_clock_is_all_day_and_google_source_stays_locked():
    """时间留空记成全天，不发明钟点；谷歌来源在这一页被认作不可改。"""
    title, start_at, end_at, all_day, location, description, sync_target = calendar_hub._parse_event_datetimes(
        {"title": "只写标题", "date": "2026-11-19", "location": "", "description": ""},
        "Asia/Tokyo",
    )
    assert title == "只写标题"
    assert all_day is True
    assert start_at.hour == 0 and start_at.minute == 0
    assert end_at.date().isoformat() == "2026-11-20"
    assert location == "" and description == ""
    assert sync_target == "auto"
    timed = calendar_hub._parse_event_datetimes(
        {"title": "有钟点", "date": "2026-11-19", "all_day": False, "start_time": "16:00", "end_time": "17:00"},
        "Asia/Tokyo",
    )
    assert timed[3] is False and timed[1].strftime("%H:%M") == "16:00"
    assert gcal.readonly_reason({"source_kind": "gcal", "organizer_self": False})
    assert gcal.readonly_reason({"source_kind": "local", "organizer_self": True}) == ""
    assert gcal.readonly_reason({"source_kind": "caldav", "organizer_self": True}) == ""
    assert gcal.readonly_reason({
        "source_kind": "gcal", "organizer_self": True, "event_id": "solo_20261206",
        "gcal_recurring_event_id": "", "gcal_has_recurrence": False, "raw_ics": "",
    }) == ""


@pytest.mark.asyncio(loop_scope="session")
async def test_google_synced_event_cannot_be_changed_here_and_blank_time_shows_on_that_day(pool, clean, settings, monkeypatch):
    """谷歌同步来的不能改不能删；只填标题和日期的本地日程立刻落在那一天，撤销后消失。"""
    _setup_external_mocks(monkeypatch)
    sealer = Sealer(settings.seal_key.get_secret_value())
    gid = "me@example.com/primary/g-seminar-locked"
    async with pool.acquire() as conn:
        await conn.execute(
            """INSERT INTO calendar_events(
                 id, account, calendar_id, event_id, status, summary, location, description,
                 organizer_self, start_at, end_at, all_day, source_kind, sync_state, uid, etag)
               VALUES ($1, 'me@example.com', 'primary', 'g-seminar-locked', 'confirmed', $2, $3, $4,
                       false, $5, $6, false, 'gcal', 'synced', 'g-seminar-locked', 'etag-locked')""",
            gid,
            sealer.seal("导师组会"),
            sealer.seal("63号馆"),
            sealer.seal("带上笔记本"),
            datetime(2026, 11, 17, 15, 0, tzinfo=JST),
            datetime(2026, 11, 17, 16, 30, tzinfo=JST),
        )
        before = await conn.fetchrow("SELECT summary, status, source_kind FROM calendar_events WHERE id=$1", gid)

    s = settings.model_copy(update={"dev_owner": True})
    with TestClient(server.build_app(s), client=("127.0.0.1", 5000)) as tc:
        origin_hdrs = {**OWNER_HEADERS, "Origin": s.origin}
        looked = tc.get("/api/space/calendar?month=2026-11&selected=2026-11-17", headers=origin_hdrs)
        assert looked.status_code == 200
        body = looked.json()
        assert body["month"] == "2026-11"
        day = next(c for c in body["cells"] if c["date"] == "2026-11-17")
        shown = next(e for e in day["events"] if e["id"] == gid)
        assert shown["editable"] is False
        assert shown["source_kind"] == "gcal"
        assert shown["start_time"] == "15:00" and shown["end_time"] == "16:30"
        assert shown["location"] == "63号馆" and shown["description"] == "带上笔记本"
        detail = body["selected_detail"]
        assert any(e["id"] == gid and e["description"] == "带上笔记本" for e in detail["events"])

        blocked_edit = tc.patch(
            "/api/space/calendar/events",
            headers=origin_hdrs,
            json={"id": gid, "title": "改掉组会", "date": "2026-11-17", "start_time": "15:00", "end_time": "16:30"},
        )
        assert blocked_edit.status_code == 403
        blocked_del = tc.delete(f"/api/space/calendar/events?id={gid}", headers=origin_hdrs)
        assert blocked_del.status_code == 403

        created = tc.post(
            "/api/space/calendar/events",
            headers=origin_hdrs,
            json={"title": "只写标题的散步", "date": "2026-11-19"},
        )
        assert created.status_code == 201
        local = created.json()["event"]
        assert local["source_kind"] == "local" and local["editable"] is True
        assert local["all_day"] is True and local["date"] == "2026-11-19" and local["start_time"] == ""

        landed = tc.get("/api/space/calendar?month=2026-11&selected=2026-11-19", headers=origin_hdrs)
        assert landed.status_code == 200
        landed_day = next(c for c in landed.json()["cells"] if c["date"] == "2026-11-19")
        assert any(e["title"] == "只写标题的散步" for e in landed_day["events"])
        assert any(e["title"] == "只写标题的散步" for e in landed.json()["selected_detail"]["events"])
        neighbour = next(c for c in landed.json()["cells"] if c["date"] == "2026-11-20")
        assert all(e["title"] != "只写标题的散步" for e in neighbour["events"])

        undone = tc.delete(f"/api/space/calendar/events?id={local['id']}", headers=origin_hdrs)
        assert undone.status_code == 200
        after_undo = tc.get("/api/space/calendar?month=2026-11&selected=2026-11-19", headers=origin_hdrs)
        gone_day = next(c for c in after_undo.json()["cells"] if c["date"] == "2026-11-19")
        assert all(e["title"] != "只写标题的散步" for e in gone_day["events"])

    async with pool.acquire() as conn:
        still = await conn.fetchrow("SELECT summary, status, source_kind FROM calendar_events WHERE id=$1", gid)
        assert still["status"] == "confirmed" and still["source_kind"] == "gcal"
        assert still["summary"] == before["summary"]
        left = await conn.fetchval(
            "SELECT count(*) FROM calendar_events WHERE id=$1 AND status <> 'cancelled'",
            local["id"],
        )
        assert left == 0


@pytest.mark.asyncio(loop_scope="session")
async def test_owned_single_gcal_stays_editable_and_a_mixed_series_is_rejected_whole(pool, clean, settings, monkeypatch):
    """本人的普通单次 Google 日程能改能删；重复实例只读。同一串里夹一条重复 Google 日程时，整批不动。"""
    _setup_external_mocks(monkeypatch)
    sealer = Sealer(settings.seal_key.get_secret_value())
    start = datetime(2026, 12, 20, 10, 0, tzinfo=JST)
    end = start + timedelta(hours=1)
    single = "me@example.com/primary/solo_20261220"
    weekly = "me@example.com/primary/weekly_20261220"
    local_a = "local/hakoniwa/mix-a"
    local_b = "local/hakoniwa/mix-b"
    mixed = "me@example.com/primary/mix-weekly"
    recurring_reason = "从 Google 日历同步来的重复日程目前设为只读（暂不支持安全写回重复规则），请在 Google 日历中修改或删除"

    async with pool.acquire() as conn:
        await conn.execute(
            """INSERT INTO calendar_events(
                 id, account, calendar_id, event_id, status, summary, organizer_self,
                 start_at, end_at, all_day, source_kind, sync_state, uid, etag)
               VALUES ($1, 'me@example.com', 'primary', 'solo_20261220', 'confirmed', $2, true,
                       $3, $4, false, 'gcal', 'synced', 'solo_20261220', 'etag-solo')""",
            single, sealer.seal("自己的单次"), start, end,
        )
        await conn.execute(
            """INSERT INTO calendar_events(
                 id, account, calendar_id, event_id, status, summary, organizer_self,
                 start_at, end_at, all_day, source_kind, sync_state, uid, etag,
                 gcal_recurring_event_id, gcal_original_start, gcal_has_recurrence)
               VALUES ($1, 'me@example.com', 'primary', 'weekly_20261220', 'confirmed', $2, true,
                       $3, $4, false, 'gcal', 'synced', 'weekly_20261220', 'etag-weekly',
                       'master-weekly', '2026-12-20T10:00:00+09:00', false)""",
            weekly, sealer.seal("每周例会"), start, end,
        )
        for rid, eid, title, kind, account, cal in (
            (local_a, "mix-a", "串里的第一次", "local", "local", "hakoniwa"),
            (local_b, "mix-b", "串里的第二次", "local", "local", "hakoniwa"),
        ):
            await conn.execute(
                """INSERT INTO calendar_events(
                     id, account, calendar_id, event_id, status, summary, organizer_self,
                     start_at, end_at, all_day, source_kind, sync_state, uid, series_id, series_rule)
                   VALUES ($1, $2, $3, $4, 'confirmed', $5, true, $6, $7, false, $8, 'synced', $4, 'mix-1', 'weekly')""",
                rid, account, cal, eid, sealer.seal(title), start, end, kind,
            )
        await conn.execute(
            """INSERT INTO calendar_events(
                 id, account, calendar_id, event_id, status, summary, organizer_self,
                 start_at, end_at, all_day, source_kind, sync_state, uid, series_id,
                 gcal_recurring_event_id, gcal_has_recurrence)
               VALUES ($1, 'me@example.com', 'primary', 'mix-weekly', 'confirmed', $2, true,
                       $3, $4, false, 'gcal', 'synced', 'mix-weekly', 'mix-1', 'master-mix', true)""",
            mixed, sealer.seal("串里的谷歌重复"), start + timedelta(days=7), end + timedelta(days=7),
        )

    s = settings.model_copy(update={"dev_owner": True})
    with TestClient(server.build_app(s), client=("127.0.0.1", 5000)) as tc:
        origin = {**OWNER_HEADERS, "Origin": s.origin}
        body = tc.get("/api/space/calendar?month=2026-12&selected=2026-12-20", headers=origin)
        assert body.status_code == 200
        events = body.json()["selected_detail"]["events"]
        shown_single = next(e for e in events if e["id"] == single)
        shown_weekly = next(e for e in events if e["id"] == weekly)
        assert shown_single["editable"] is True and shown_single["gcal_recurring"] is False
        assert "readonly_reason" not in shown_single
        assert shown_weekly["editable"] is False and shown_weekly["gcal_recurring"] is True
        assert shown_weekly["readonly_reason"] == recurring_reason

        blocked = tc.patch("/api/space/calendar/events", headers=origin, json={
            "id": weekly, "title": "改掉每周", "date": "2026-12-20", "start_time": "10:00", "end_time": "11:00",
        })
        assert blocked.status_code == 403
        assert blocked.json()["error"] == "readonly_source" and blocked.json()["detail"] == recurring_reason
        blocked_del = tc.delete(f"/api/space/calendar/events?id={weekly}", headers=origin)
        assert blocked_del.status_code == 403 and blocked_del.json()["detail"] == recurring_reason

        mixed_edit = tc.patch("/api/space/calendar/events", headers=origin, json={
            "id": local_a, "title": "整串改掉", "date": "2026-12-20", "start_time": "10:00", "end_time": "11:00", "scope": "all",
        })
        assert mixed_edit.status_code == 403 and mixed_edit.json()["detail"] == recurring_reason
        mixed_del = tc.delete(f"/api/space/calendar/events?id={local_a}&scope=all", headers=origin)
        assert mixed_del.status_code == 403

        changed = tc.patch("/api/space/calendar/events", headers=origin, json={
            "id": single, "title": "改过的单次", "date": "2026-12-20", "start_time": "10:00", "end_time": "11:00",
        })
        assert changed.status_code == 200 and changed.json()["event"]["title"] == "改过的单次"
        one = tc.patch("/api/space/calendar/events", headers=origin, json={
            "id": local_a, "title": "只改这一次", "date": "2026-12-20", "start_time": "10:00", "end_time": "11:00", "scope": "one",
        })
        assert one.status_code == 200

    async with pool.acquire() as conn:
        assert sealer.open((await conn.fetchrow("SELECT summary FROM calendar_events WHERE id=$1", weekly))["summary"]) == "每周例会"
        assert (await conn.fetchrow("SELECT status FROM calendar_events WHERE id=$1", weekly))["status"] == "confirmed"
        assert sealer.open((await conn.fetchrow("SELECT summary FROM calendar_events WHERE id=$1", local_b))["summary"]) == "串里的第二次"
        assert sealer.open((await conn.fetchrow("SELECT summary FROM calendar_events WHERE id=$1", mixed))["summary"]) == "串里的谷歌重复"
        assert sealer.open((await conn.fetchrow("SELECT summary FROM calendar_events WHERE id=$1", local_a))["summary"]) == "只改这一次"
        assert sealer.open((await conn.fetchrow("SELECT summary FROM calendar_events WHERE id=$1", single))["summary"]) == "改过的单次"


@pytest.mark.asyncio(loop_scope="session")
async def test_calendar_multi_currency_folds_consistently_with_observatory_and_stays_honest_without_rate(pool, clean, settings):
    """纯外币日（11/12 仅 RMB 298）与混合日（11/23 JPY 2,727 + RMB 431.71）：
    1. 有可用汇率时，月历格子 cells[].expense_jpy 与右侧详情 selected_detail.finance.expense_jpy 均按 fx.fold_to_jpy
       折算并与 observatory 个人生活账同日金额一致；
    2. 无可用汇率或牌价缺失该币种时，绝不返回 0 或吞掉外币，返回 expense_jpy=None 并在原币字段/文本中诚实呈现；
    3. 纯日元日与无支出日行为不受影响，公司账外币流水仍严格隔离。
    """
    sealer = Sealer(settings.seal_key.get_secret_value())
    today_d = date(2026, 11, 23)
    now_dt = datetime(2026, 11, 23, 18, 0, tzinfo=JST)
    cny_rate = 23.869128  # 298 * 23.869128 ≈ 7113.00; 2727 + 431.71 * 23.869128 ≈ 13031.54
    quote = fx.FxQuote(
        rates_to_jpy={"JPY": 1.0, "CNY": cny_rate, "USD": 154.5},
        fetched_at=now_dt,
        rate_date="2026-11-23",
        source_label="欧洲央行",
    )

    fx.invalidate_cache()
    try:
        async with pool.acquire() as conn:
            # 11-10: 纯日元个人支出
            await domains.create(
                conn,
                domains.COLLECTIONS["transactions"],
                {"on_date": "2026-11-10", "direction": "支出", "amount": 1580, "currency": "JPY", "category": "餐饮", "merchant": "松屋", "owner": "个人"},
                sealer,
                "owner",
                "test",
            )
            # 11-12: 纯人民币个人支出（+ 一笔公司外币支出，必须隔离）
            await domains.create(
                conn,
                domains.COLLECTIONS["transactions"],
                {"on_date": "2026-11-12", "direction": "支出", "amount": 298, "currency": "CNY", "category": "通讯订阅", "merchant": "企业微信", "owner": "个人"},
                sealer,
                "owner",
                "test",
            )
            await domains.create(
                conn,
                domains.COLLECTIONS["transactions"],
                {"on_date": "2026-11-12", "direction": "支出", "amount": 500, "currency": "CNY", "category": "公司经营", "merchant": "国内进货", "owner": "公司"},
                sealer,
                "owner",
                "test",
            )
            # 11-23: 日元 + 人民币混合个人支出
            await domains.create(
                conn,
                domains.COLLECTIONS["transactions"],
                {"on_date": "2026-11-23", "direction": "支出", "amount": 2727, "currency": "JPY", "category": "通讯订阅", "merchant": "OpenAI", "owner": "个人"},
                sealer,
                "owner",
                "test",
            )
            await domains.create(
                conn,
                domains.COLLECTIONS["transactions"],
                {"on_date": "2026-11-23", "direction": "支出", "amount": 431.71, "currency": "CNY", "category": "娱乐", "merchant": "SEAGM", "owner": "个人"},
                sealer,
                "owner",
                "test",
            )
            # 11-20: 牌价缺失的币种（HKD，不在 quote 中），验证局部缺汇率时的诚实回退
            await domains.create(
                conn,
                domains.COLLECTIONS["transactions"],
                {"on_date": "2026-11-20", "direction": "支出", "amount": 50, "currency": "HKD", "category": "通讯订阅", "merchant": "香港区服务", "owner": "个人"},
                sealer,
                "owner",
                "test",
            )

            # 对照 observatory 个人生活账（用带 HKD 的完整 quote 让 observatory 整月折叠）
            full_quote = fx.FxQuote(
                rates_to_jpy={"JPY": 1.0, "CNY": cny_rate, "HKD": 19.8},
                fetched_at=now_dt,
                rate_date="2026-11-23",
                source_label="欧洲央行",
            )
            obs = await observatory._build_personal_finance(conn, sealer, today_d, quote=full_quote, now=now_dt)
            obs_by_date = {d["date"]: d for d in obs["daily_series"]}
            exp_12_expected = round(fx.fold_to_jpy({"CNY": 298}, quote))
            exp_23_expected = round(fx.fold_to_jpy({"JPY": 2727, "CNY": 431.71}, quote))
            assert round(obs_by_date["2026-11-12"]["amount"]) == exp_12_expected == 7113
            assert round(obs_by_date["2026-11-23"]["amount"]) == exp_23_expected == 13032

            # 场景 A：有 CNY 汇率但缺 HKD 汇率
            snap_12 = await calendar_hub.build_panoramic_calendar(
                conn, sealer, settings, today_d=today_d, month_param="2026-11", selected_param="2026-11-12", quote=quote, now=now_dt
            )
            cells_a = {c["date"]: c for c in snap_12["cells"]}
            assert cells_a["2026-11-12"]["expense_jpy"] == exp_12_expected
            assert cells_a["2026-11-12"]["expense_text"] == "-¥7,113"
            assert cells_a["2026-11-12"]["tx_count"] == 1
            assert snap_12["selected_detail"]["finance"]["expense_jpy"] == exp_12_expected
            assert snap_12["selected_detail"]["finance"]["expense_text"] == "¥7,113"
            assert snap_12["selected_detail"]["finance"]["fx"]["ok"] is True
            assert snap_12["selected_detail"]["finance"]["fx"]["needed"] is True
            # 11-23 格子同步折算
            assert cells_a["2026-11-23"]["expense_jpy"] == exp_23_expected
            assert cells_a["2026-11-23"]["expense_text"] == "-¥13,032"
            # 11-20 缺 HKD 牌价：不能返回 0 假装无支出
            assert cells_a["2026-11-20"]["expense_jpy"] is None
            assert cells_a["2026-11-20"]["expense_text"] == "-HKD 50"
            assert cells_a["2026-11-20"]["expense_by_currency"] == {"HKD": 50.0}
            # 无支出日仍为 0
            assert cells_a["2026-11-11"]["expense_jpy"] == 0
            assert cells_a["2026-11-11"]["expense_text"] == ""

            snap_23 = await calendar_hub.build_panoramic_calendar(
                conn, sealer, settings, today_d=today_d, month_param="2026-11", selected_param="2026-11-23", quote=quote, now=now_dt
            )
            det_23 = snap_23["selected_detail"]["finance"]
            assert det_23["expense_jpy"] == exp_23_expected == round(obs_by_date["2026-11-23"]["amount"])
            assert det_23["expense_text"] == "¥13,032"
            assert det_23["expense_by_currency"] == {"JPY": 2727.0, "CNY": 431.71}
            assert det_23["fx"]["ok"] is True and det_23["fx"]["needed"] is True

            # 场景 B：完全无可用汇率（quote=None），纯 RMB 与 JPY+RMB 均不得返回 0 或只算日元
            snap_no_fx_12 = await calendar_hub.build_panoramic_calendar(
                conn, sealer, settings, today_d=today_d, month_param="2026-11", selected_param="2026-11-12", quote=None, now=now_dt
            )
            cells_b = {c["date"]: c for c in snap_no_fx_12["cells"]}
            assert cells_b["2026-11-10"]["expense_jpy"] == 1580
            assert cells_b["2026-11-10"]["expense_text"] == "-¥1,580"
            assert cells_b["2026-11-12"]["expense_jpy"] is None
            assert cells_b["2026-11-12"]["expense_text"] == "-RMB 298"
            assert cells_b["2026-11-12"]["expense_by_currency"] == {"CNY": 298.0}
            assert snap_no_fx_12["selected_detail"]["finance"]["expense_jpy"] is None
            assert snap_no_fx_12["selected_detail"]["finance"]["expense_text"] == "RMB 298"
            assert snap_no_fx_12["selected_detail"]["finance"]["fx"]["ok"] is False
            assert snap_no_fx_12["selected_detail"]["finance"]["fx"]["needed"] is True

            snap_no_fx_23 = await calendar_hub.build_panoramic_calendar(
                conn, sealer, settings, today_d=today_d, month_param="2026-11", selected_param="2026-11-23", quote=None, now=now_dt
            )
            cells_b23 = {c["date"]: c for c in snap_no_fx_23["cells"]}
            assert cells_b23["2026-11-23"]["expense_jpy"] is None
            assert cells_b23["2026-11-23"]["expense_text"] == "-¥2,727 + RMB 431.71"
            assert snap_no_fx_23["selected_detail"]["finance"]["expense_jpy"] is None
            assert snap_no_fx_23["selected_detail"]["finance"]["expense_text"] == "¥2,727 + RMB 431.71"
            assert snap_no_fx_23["selected_detail"]["finance"]["fx"]["ok"] is False

            # 场景 C：通过数据库 settings['fx.last_quote'] 自动解析（不显式传 quote）
            await conn.execute(
                """INSERT INTO settings(key, value, updated_by) VALUES ($1, $2, 'fx')
                   ON CONFLICT (key) DO UPDATE SET value=EXCLUDED.value""",
                fx._LAST_QUOTE_KEY,
                fx._quote_blob(full_quote),
            )
            snap_persisted = await calendar_hub.build_panoramic_calendar(
                conn, sealer, settings, today_d=today_d, month_param="2026-11", selected_param="2026-11-23", now=now_dt
            )
            cells_c = {c["date"]: c for c in snap_persisted["cells"]}
            assert cells_c["2026-11-12"]["expense_jpy"] == exp_12_expected
            assert cells_c["2026-11-23"]["expense_jpy"] == exp_23_expected
            assert snap_persisted["selected_detail"]["finance"]["expense_jpy"] == exp_23_expected
    finally:
        await fx.settle_refresh()


@pytest.mark.asyncio(loop_scope="session")
async def test_undated_subscription_is_listed_not_placed_on_a_day(pool, clean, settings):
    """没写下次扣款日的在订项不占日历上的某一天，但日历响应里能看见它们的原币金额。

    2026-11-27 仍只有写了日期的三笔。So-net 和谷歌 20X Ultra 不进 11 月、12 月的任何一天。
    """
    sealer = Sealer(settings.seal_key.get_secret_value())
    today_d = date(2026, 11, 24)
    async with pool.acquire() as conn:
        await conn.execute(
            """INSERT INTO manual_subscriptions (service, plan, amount, currency, period, next_renewal, owner, active) VALUES
               ('房租', '', 73440, 'JPY', 'month', $1, '个人', true),
               ('Paidy', '甲', 4994, 'JPY', 'month', $1, '个人', true),
               ('Paidy', '乙', 611, 'JPY', 'month', $1, '个人', true),
               ('So-net', '网费', 8470, 'JPY', 'month', NULL, '个人', true),
               ('谷歌 20X Ultra', '', 420, 'CNY', 'month', NULL, '个人', true),
               ('Google One', '', 250, 'JPY', 'month', NULL, '个人', false)""",
            date(2026, 11, 27),
        )
        snap = await calendar_hub.build_panoramic_calendar(
            conn, sealer, settings, today_d=today_d, month_param="2026-11", selected_param="2026-11-27",
        )
        later = await calendar_hub.build_panoramic_calendar(
            conn, sealer, settings, today_d=today_d, month_param="2026-12", selected_param="2026-12-01",
        )
    day = next(c for c in snap["cells"] if c["date"] == "2026-11-27")
    amounts = {m["amount_text"] for m in day["markers"] if m["kind"] == "subscription"}
    assert amounts == {"¥73,440", "¥4,994", "¥611"}
    assert amounts == {m["amount_text"] for m in snap["selected_detail"]["markers"] if m["kind"] == "subscription"}
    titled = " ".join(m["title"] for c in snap["cells"] for m in c["markers"])
    titled += " " + " ".join(m["title"] for c in later["cells"] for m in c["markers"])
    assert "So-net" not in titled and "谷歌" not in titled and "20X" not in titled
    undated = {u["service"]: u for u in snap["undated_subscriptions"]}
    assert set(undated) == {"So-net", "谷歌 20X Ultra"}
    assert undated["So-net"]["currency"] == "JPY" and undated["So-net"]["amount"] == 8470.0
    assert undated["So-net"]["amount_text"] == "¥8,470"
    assert undated["谷歌 20X Ultra"]["currency"] == "CNY" and undated["谷歌 20X Ultra"]["amount"] == 420.0
    assert "Google One" not in undated


@pytest.mark.asyncio(loop_scope="session")
async def test_daigou_and_voided_subscription_charges_do_not_appear_on_personal_calendar(pool, clean, settings):
    """回归 2026-11-26：替别人代购（book='代购'）或已退货作废的订阅类扣款不再挂在个人日历『已扣费』里；个人收支扣款带出 tx_id 可点击核对。"""
    sealer = Sealer(settings.seal_key.get_secret_value())
    today_d = date(2026, 11, 26)
    async with pool.acquire() as conn:
        await conn.execute("INSERT INTO mail_accounts(email, refresh_token, scope, connected_by) VALUES ('m@example.com', $1, '', 't')", sealer.seal("x"))
        for mid in ("m-dg", "m-mine"):
            await conn.execute(
                "INSERT INTO mail_messages(id, account, received_at, sender_domain, subject, sender, sealed_body, status) VALUES ($1, 'm@example.com', now(), 'openai.com', $2, $2, $2, 'done')",
                mid, sealer.seal("sub"),
            )
        c_dg = await conn.fetchval(
            "INSERT INTO charges(message_id, account, merchant, product, kind, amount, currency, period, charged_on, book, note) VALUES ('m-dg', 'm@example.com', 'OPENAI', 'ChatGPT 订阅', 'subscription', 21490, 'JPY', 'month', '2026-10-30', '代购', '') RETURNING id"
        )
        c_mine = await conn.fetchval(
            "INSERT INTO charges(message_id, account, merchant, product, kind, amount, currency, period, charged_on, book, note) VALUES ('m-mine', 'm@example.com', 'OpenAI', 'ChatGPT Plus', 'subscription', 2717, 'JPY', 'month', '2026-11-23', '个人收支', '') RETURNING id"
        )
        await conn.execute(
            "INSERT INTO transactions(on_date, direction, amount, currency, category, merchant, owner, book, book_by, source, ext_id, created_by) VALUES ('2026-10-30', '转账', 21490, 'JPY', '转账', 'OPENAI', '个人', '代购', 'manual', 'mail', $1, 'owner')",
            f"charge:{c_dg}",
        )
        tx_mine = await conn.fetchval(
            "INSERT INTO transactions(on_date, direction, amount, currency, category, merchant, owner, book, book_by, source, ext_id, created_by) VALUES ('2026-11-23', '支出', 2717, 'JPY', '通讯订阅', 'OpenAI', '个人', '个人收支', 'rule', 'mail', $1, 'mail') RETURNING id",
            f"charge:{c_mine}",
        )
        snap_oct = await calendar_hub.build_panoramic_calendar(conn, sealer, settings, today_d=today_d, month_param="2026-10", selected_param="2026-10-30")
        assert not any("OPENAI" in m["title"] for m in snap_oct["selected_detail"]["markers"])
        snap_nov = await calendar_hub.build_panoramic_calendar(conn, sealer, settings, today_d=today_d, month_param="2026-11", selected_param="2026-11-23")
        paid_markers = [m for m in snap_nov["selected_detail"]["markers"] if m["kind"] == "subscription_paid"]
        assert len(paid_markers) == 1 and paid_markers[0]["tx_id"] == tx_mine


@pytest.mark.asyncio(loop_scope="session")
async def test_month_end_subscription_renewals_keep_anchor_day_across_february(pool, clean, settings):
    """回归年轮 ref ⑤：月底/闰日续费跨 2 月和小月后保持原锚定日（1/31→2/28→3/31→4/30→5/31），不永久提前到 28 日。"""
    assert calendar_hub._project_renewals_in_window(
        date(2026, 1, 31), "month", date(2026, 1, 1), date(2026, 6, 1),
    ) == [
        date(2026, 1, 31),
        date(2026, 2, 28),
        date(2026, 3, 31),
        date(2026, 4, 30),
        date(2026, 5, 31),
    ]
    assert calendar_hub._project_renewals_in_window(
        date(2025, 11, 30), "quarter", date(2025, 11, 1), date(2026, 10, 1),
    ) == [
        date(2025, 11, 30),
        date(2026, 2, 28),
        date(2026, 5, 30),
        date(2026, 8, 30),
    ]
    assert calendar_hub._project_renewals_in_window(
        date(2024, 2, 29), "year", date(2024, 1, 1), date(2029, 1, 1),
    ) == [
        date(2024, 2, 29),
        date(2025, 2, 28),
        date(2026, 2, 28),
        date(2027, 2, 28),
        date(2028, 2, 29),
    ]
    assert calendar_hub._project_renewals_in_window(
        date(2026, 1, 31), "none", date(2026, 1, 1), date(2026, 4, 1),
    ) == [date(2026, 1, 31)]

    sealer = Sealer(settings.seal_key.get_secret_value())
    async with pool.acquire() as conn:
        await mail.save_manual_subscription(conn, {
            "service": "月底云盘",
            "plan": "31日扣款",
            "amount": 1500,
            "currency": "JPY",
            "period": "month",
            "next_renewal": "2026-01-31",
            "owner": "个人",
            "active": True,
        })
        snap_mar = await calendar_hub.build_panoramic_calendar(
            conn, sealer, settings, today_d=date(2026, 1, 20), month_param="2026-03", selected_param="2026-03-31",
        )
        mar_cells = {c["date"]: c for c in snap_mar["cells"]}
        assert any(m["kind"] == "subscription" and "月底云盘" in m["title"] for m in mar_cells["2026-03-31"]["markers"])
        assert not any(m["kind"] == "subscription" and "月底云盘" in m["title"] for m in mar_cells["2026-03-28"]["markers"])

        snap_apr = await calendar_hub.build_panoramic_calendar(
            conn, sealer, settings, today_d=date(2026, 1, 20), month_param="2026-04", selected_param="2026-04-30",
        )
        apr_cells = {c["date"]: c for c in snap_apr["cells"]}
        assert any(m["kind"] == "subscription" and "月底云盘" in m["title"] for m in apr_cells["2026-04-30"]["markers"])
        assert not any(m["kind"] == "subscription" and "月底云盘" in m["title"] for m in apr_cells["2026-04-28"]["markers"])


def test_space_calendar_browser_behavior_and_layout():
    script = Path(__file__).parent / "space_calendar_behavior.mjs"
    r = subprocess.run(["node", str(script)], capture_output=True, text=True, timeout=90)
    assert r.returncode == 0, (r.stdout + r.stderr)[-4000:]


def test_space_calendar_chat_handoff_regression(tmp_path, monkeypatch):
    monkeypatch.setenv("SPACE_CAL_SHOTS", str(tmp_path))
    script = Path(__file__).parent / "space_calendar_feedback.mjs"
    r = subprocess.run(["node", str(script)], capture_output=True, text=True, timeout=90)
    assert r.returncode == 0, (r.stdout + r.stderr)[-4000:]


def test_space_calendar_crowded_layout_and_dedup_regression():
    script = Path(__file__).parent / "space_calendar_layout_regression.mjs"
    r = subprocess.run(["node", str(script)], capture_output=True, text=True, timeout=90)
    assert r.returncode == 0, (r.stdout + r.stderr)[-4000:]


@pytest.mark.asyncio(loop_scope="session")
async def test_calendar_subscription_markers_do_not_repeat_amount_in_subtitle(pool, clean, settings):
    """回归 2026-12-11：订阅续费与已扣订阅的 subtitle 不再重复拼金额（金额只放在 amount_text）。"""
    sealer = Sealer(settings.seal_key.get_secret_value())
    async with pool.acquire() as conn:
        await mail.save_manual_subscription(conn, {
            "service": "示例订阅", "plan": "标准月付", "amount": 2500, "currency": "JPY",
            "period": "month", "next_renewal": "2026-12-20", "owner": "个人", "active": True,
        })
        await conn.execute(
            "INSERT INTO mail_accounts(email, refresh_token, scope, connected_by) VALUES ('demo@example.com', 'rt', 'ro', 'test')"
        )
        await conn.execute(
            "INSERT INTO mail_messages(id, account, received_at, sender_domain, subject, body, status) VALUES ('m-sub-1', 'demo@example.com', now(), 'example.com', 's', 'b', 'done')"
        )
        await conn.execute(
            """INSERT INTO charges(message_id, account, merchant, product, kind, amount, currency, period, charged_on, book)
               VALUES ('m-sub-1', 'demo@example.com', '示例订阅', '标准月付', 'subscription', 2500, 'JPY', 'month', '2026-12-10', '个人收支')"""
        )
        snap = await calendar_hub.build_panoramic_calendar(
            conn, sealer, settings, today_d=date(2026, 12, 11), month_param="2026-12", selected_param="2026-12-10",
        )
    cells = {c["date"]: c for c in snap["cells"]}
    paid = [m for m in cells["2026-12-10"]["markers"] if m["kind"] == "subscription_paid"]
    renew = [m for m in cells["2026-12-20"]["markers"] if m["kind"] == "subscription"]
    assert paid and paid[0]["amount_text"] == "¥2,500" and "¥2,500" not in paid[0]["subtitle"]
    assert renew and renew[0]["amount_text"] == "¥2,500" and "¥2,500" not in renew[0]["subtitle"]


def test_calendar_sync_now_surfaces_account_errors(pool, clean, settings, monkeypatch):
    """回归：Google 日历账号同步失败时 sync-now 返回 ok=False 与 errors，不再静默报 ok=True。"""
    _setup_external_mocks(monkeypatch)

    async def _fake_sync(_pool, _sealer, _http):
        return {"good@example.com": {"events": 3}, "bad@example.com": "失败：token expired", "reminders": "ok"}

    monkeypatch.setattr(gcal, "sync", _fake_sync)
    s = settings.model_copy(update={"dev_owner": True})
    with TestClient(server.build_app(s), client=("127.0.0.1", 5000)) as tc:
        r = tc.post("/api/space/calendar/sync", headers={**OWNER_HEADERS, "Origin": s.origin})
        assert r.status_code == 200
        data = r.json()
        assert data["ok"] is False
        assert data["synced_accounts"] == 1
        assert any("bad@example.com" in e for e in data["errors"])
