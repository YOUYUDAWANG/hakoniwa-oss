"""一天的记录（「日々 Hibi」app 推来的录音转写和到访地点）：按 id 去重、文字加密存、补离开时间不丢地名、要 sealed+write。"""

from __future__ import annotations

import pathlib
import sys

_ROOT = pathlib.Path(__file__).resolve().parent.parent
if str(_ROOT) not in sys.path or sys.path[0] != str(_ROOT):
    sys.path.insert(0, str(_ROOT))

from datetime import date

import pytest
from starlette.testclient import TestClient

from hakoniwa import daylog, domains, server
from hakoniwa.auth import create_key
from hakoniwa.seal import Sealer

from test_server import wired  # noqa: F401  年轮和中枢换成假的


@pytest.fixture
def sealer(settings):
    return Sealer(settings.seal_key.get_secret_value())


REC = {"id": "rec-1", "device": "手表", "started_at": "2026-11-07T09:00:00+09:00", "ended_at": "2026-11-07T09:05:00+09:00",
       "on_date": "2026-11-07", "lang": "zh-CN", "transcript": "和田中聊了新店的事", "flagged": False}
VISIT = {"id": "v-1", "arrived_at": "2026-11-07T10:00:00+09:00", "departed_at": None, "on_date": "2026-11-07",
         "name": "某咖啡店", "area": "渋谷区"}


@pytest.mark.asyncio(loop_scope="session")
async def test_resend_updates_one_row_and_text_is_sealed(pool, clean, sealer):
    async with pool.acquire() as c:
        out = await daylog.ingest(c, sealer, {"recordings": [REC], "visits": [VISIT]}, "t")
        assert out == {"recordings_inserted": 1, "recordings_updated": 0, "visits_inserted": 1, "visits_updated": 0}
        # 断网重发同一批、再补上离开时间和重点标记：还是一条
        out = await daylog.ingest(c, sealer, {"recordings": [REC | {"flagged": True}],
                                              "visits": [{"id": "v-1", "arrived_at": VISIT["arrived_at"], "departed_at": "2026-11-07T11:30:00+09:00"}]}, "t")
        assert out["recordings_updated"] == 1 and out["visits_updated"] == 1
        assert await c.fetchval("SELECT count(*) FROM day_recordings") == 1
        raw = await c.fetchrow("SELECT transcript FROM day_recordings")
        assert "田中" not in raw["transcript"]  # 库里是密文
        d = await daylog.day(c, sealer, date(2026, 11, 7))
    assert d["recordings"][0]["transcript"] == "和田中聊了新店的事" and d["recordings"][0]["flagged"] is True
    # 补离开时间那次没带地名，原来的地名不能被冲掉
    assert d["visits"][0]["name"] == "某咖啡店" and d["visits"][0]["departed_at"].startswith("2026-11-07T02:30")


def test_parse_rejects_bad_items():
    with pytest.raises(domains.Invalid):
        daylog.parse({})
    with pytest.raises(domains.Invalid):  # 没时区
        daylog.parse({"recordings": [REC | {"started_at": "2026-11-07T09:00:00"}]})
    with pytest.raises(domains.Invalid):  # 结束早于开始
        daylog.parse({"recordings": [REC | {"ended_at": "2026-11-07T08:00:00+09:00"}]})
    with pytest.raises(domains.Invalid):  # 没 id
        daylog.parse({"visits": [VISIT | {"id": ""}]})
    with pytest.raises(domains.Invalid):
        daylog.parse({"recordings": [REC] * (daylog.MAX_ITEMS + 1)})
    recs, _ = daylog.parse({"recordings": [REC | {"on_date": None}]})
    assert recs[0]["on_date"] == date(2026, 11, 7)  # 没给日期就用开始时间那天


@pytest.mark.asyncio(loop_scope="session")
async def test_endpoint_needs_sealed_and_write(pool, clean, settings, wired):  # noqa: F811
    async with pool.acquire() as c:
        reader = await create_key(c, "reader", ["read", "sealed"])
        app = await create_key(c, "hibi", ["read", "write", "sealed"])
    with TestClient(server.build_app(settings)) as tc:
        assert tc.post("/api/connectors/day-log", json={"recordings": [REC]}).status_code == 401
        assert tc.post("/api/connectors/day-log", json={"recordings": [REC]}, headers={"Authorization": f"Bearer {reader}"}).status_code == 403
        r = tc.post("/api/connectors/day-log", json={"recordings": [REC], "visits": [VISIT]}, headers={"Authorization": f"Bearer {app}"})
        assert r.status_code == 200, r.text
        assert tc.post("/api/connectors/day-log", json={"recordings": [{"id": "x"}]}, headers={"Authorization": f"Bearer {app}"}).status_code == 400
        g = tc.get("/api/connectors/day-log?date=2026-11-07", headers={"Authorization": f"Bearer {reader}"}).json()
    assert g["recordings"][0]["transcript"] == "和田中聊了新店的事" and g["visits"][0]["area"] == "渋谷区"


@pytest.mark.asyncio(loop_scope="session")
async def test_coverage_and_transcribe_retry(pool, clean, sealer):
    async with pool.acquire() as c:
        # 初始无数据
        cov0 = await daylog.coverage(c)
        assert cov0["connected"] is False
        assert cov0["recordings_total"] == 0

        # 录入一段无转写的录音分段
        raw_rec = {
            "id": "rec-retry-1",
            "device": "iPhone",
            "started_at": "2026-11-11T14:00:00+09:00",
            "ended_at": "2026-11-11T14:05:00+09:00",
            "on_date": "2026-11-11",
            "lang": "zh-CN",
            "transcript": "",
            "flagged": False,
        }
        await daylog.ingest(c, sealer, {"recordings": [raw_rec]}, "t")

        # 模拟前两次转写异常，第三次成功的网关转写
        attempts = 0

        def flaky_gateway(cid: str) -> str:
            nonlocal attempts
            attempts += 1
            if attempts < 3:
                raise ConnectionError("Gateway busy")
            return "讨论了关于新版本感知的技术方案"

        res = await daylog.transcribe_segment(c, sealer, "rec-retry-1", flaky_gateway, max_retries=3, backoff_seconds=0.01)
        assert res["ok"] is True
        assert res["sealed"] is True
        assert attempts == 3

        # 验证数据库中已密文保存并能正常解密
        raw = await c.fetchrow("SELECT transcript FROM day_recordings WHERE client_id='rec-retry-1'")
        assert raw["transcript"].startswith("enc:v1:")
        assert sealer.open(raw["transcript"]) == "讨论了关于新版本感知的技术方案"

        # 覆盖率可见性
        cov1 = await daylog.coverage(c)
        assert cov1["connected"] is True
        assert cov1["recordings_total"] == 1


@pytest.mark.asyncio(loop_scope="session")
async def test_empty_transcript_update_preserves_sealed_text(pool, clean, sealer):
    async with pool.acquire() as c:
        rec = {
            "id": "rec-preserve",
            "device": "AppleWatch",
            "started_at": "2026-11-11T15:00:00+09:00",
            "ended_at": "2026-11-11T15:05:00+09:00",
            "on_date": "2026-11-11",
            "lang": "zh-CN",
            "transcript": "既有已转写内容",
            "flagged": False,
        }
        await daylog.ingest(c, sealer, {"recordings": [rec]}, "t")

        # 仅更新标记（例如 flagged=True），未重传 transcript
        rec_update = dict(rec)
        rec_update["flagged"] = True
        rec_update["transcript"] = ""
        await daylog.ingest(c, sealer, {"recordings": [rec_update]}, "t")

        raw = await c.fetchrow("SELECT transcript, flagged FROM day_recordings WHERE client_id='rec-preserve'")
        assert raw["flagged"] is True
        assert sealer.open(raw["transcript"]) == "既有已转写内容"
