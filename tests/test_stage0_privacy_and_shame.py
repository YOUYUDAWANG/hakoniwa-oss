"""Stage 0 隐私封口、去羞耻文案与去自动顺延回归测试。"""

from __future__ import annotations

import json
from datetime import date, datetime
from zoneinfo import ZoneInfo

import httpx
import pytest
from pydantic import SecretStr

from fakes import FakeNenrin
from hakoniwa import domains, notify, pulse, review_hub
from hakoniwa.nenrin import NenrinClient
from hakoniwa.seal import Sealer

JST = ZoneInfo("Asia/Tokyo")
FORBIDDEN_LOCKSCREEN = ("录音", "采集", "麦克风", "服药", "ADHD", "专注力", "逾期", "积压")


def test_public_push_templates_never_contain_forbidden_words():
    for key, (title, body) in notify.PUBLIC_PUSH_TEMPLATES.items():
        blob = f"{title} {body}"
        for bad in FORBIDDEN_LOCKSCREEN:
            assert bad not in blob, f"模板 {key} 含禁词 {bad}: {blob}"


@pytest.mark.asyncio(loop_scope="session")
async def test_web_push_strips_free_text_and_uses_public_template(pool, clean, settings, monkeypatch):
    sent_payloads: list[dict] = []

    def fake_send(_settings, _sub, raw_body: str) -> int:
        sent_payloads.append(json.loads(raw_body))
        return 201

    monkeypatch.setattr(notify, "_send", fake_send)
    s = settings.model_copy(update={"vapid_public_key": "pub", "vapid_private_key": SecretStr("priv"), "vapid_subject": "https://hakoniwa.example.com"})
    async with pool.acquire() as c:
        await notify.subscribe(c, {"endpoint": "https://push.example/1", "keys": {"p256dh": "k1", "auth": "a1"}}, "iPhone", "owner")

    await notify.push(pool, s, title="私密诊断", body="记得吃 ADHD 药，银行卡余额 50000", template="her_message", url="/#/space/talk?thread=1")
    await notify.push(pool, s, title="未传模板的私密标题", body="田中健太 32000 日元")

    assert len(sent_payloads) == 2
    assert sent_payloads[0]["title"] == "箱庭" and sent_payloads[0]["body"] == "小夏给你留了句话。"
    assert sent_payloads[1]["title"] == "箱庭" and sent_payloads[1]["body"] == "有条新动态，进来再看。"
    blob = json.dumps(sent_payloads, ensure_ascii=False)
    for leaked in ("私密诊断", "ADHD", "50000", "田中健太", "32000"):
        assert leaked not in blob


@pytest.mark.asyncio(loop_scope="session")
async def test_pulse_has_no_shame_strings_or_high_guilt_alarms(pool, clean, settings):
    sealer = Sealer(settings.seal_key.get_secret_value())
    today = date(2026, 11, 26)
    async with pool.acquire() as c:
        await domains.create(
            c, domains.COLLECTIONS["goals"],
            {"title": "写完声学论文", "area": "学习", "target_date": "2026-11-10", "status": "进行中"},
            sealer, "owner", "test",
        )
        for d, h in ((date(2026, 11, 24), 4.6), (date(2026, 11, 25), 4.8)):
            await c.execute(
                "INSERT INTO health_metrics(on_date, kind, value, unit, created_by, source) VALUES ($1, '睡眠', $2, '小时', 'test', 'apple_health')",
                d, h,
            )

    nexts = [
        {
            "id": 100 + i, "version": 1, "project": "年轮", "category": "next",
            "text": f"待用户：确认第 {i} 项细节", "evidence_date": "2026-10-01",
            "source_kind": "agent_report", "created_by": "test",
            "created_at": "2026-10-01T00:00:00+00:00", "expires_at": None, "durability": "dated",
        }
        for i in range(12)
    ]
    fake = FakeNenrin(nexts=nexts)
    n = NenrinClient(settings, transport=httpx.MockTransport(fake.handler))
    try:
        out = await pulse.build(pool, n, sealer, today, sealed=True)
    finally:
        await n.aclose()

    by_kind = {t["kind"]: t for t in out["tensions"]}
    assert by_kind["goal_stall"]["severity"] == "info"
    assert by_kind["waiting_backlog"]["severity"] == "info"
    assert by_kind["health_rhythm"]["severity"] == "warn"
    blob = json.dumps(out["tensions"], ensure_ascii=False)
    for shame in ("已超期", "从未记进展", "已积压超", "平均睡眠仅", "已逾期"):
        assert shame not in blob


@pytest.mark.asyncio(loop_scope="session")
async def test_daily_review_omits_auto_extracted_carryovers(pool, clean, settings):
    sealer = Sealer(settings.seal_key.get_secret_value())
    d = date(2026, 11, 26)
    async with pool.acquire() as c:
        p = await domains.create(c, domains.COLLECTIONS["people"], {"name": "田中"}, sealer, "owner", "test")
        await domains.create(
            c, domains.COLLECTIONS["promises"],
            {"person_id": int(p["id"]), "direction": "我答应的", "what": "随口提的小事", "due": "2026-11-20", "done": False},
            sealer, "owner", "test",
        )
        snap = await review_hub.build_daily_review(
            c, sealer, settings, on_d=d, today_d=d, now_dt=datetime(2026, 11, 26, 20, 0, tzinfo=JST),
        )
    assert snap["reconcile"]["carryovers"] == []
    assert not any(a["payload"]["kind"] == "postpone_promise" for a in snap["wrapup_actions"])
    assert "顺延未结" not in snap["mentor"]["headline"]
