"""阶段 0 安全网（2026-11-08 审查后）：声明和表结构不漂移、人物档案在明文上匹配、目标状态字样一处声明、
通道循环不被一张畸形卡片拖垮、邮件抽取失败会重试、通行密钥必须验证本人、单元失败告警的 key。"""

from __future__ import annotations

import json
from datetime import date, datetime, timedelta, timezone

import anyio
import httpx
import pytest
from pydantic import SecretStr
from starlette.testclient import TestClient

from hakoniwa import domains, loop, mail, nenrin, server
from hakoniwa.brain.llm import Config
from hakoniwa.nenrin import NenrinClient
from hakoniwa.seal import Sealer

from fakes import FakeHub, FakeNenrin
from test_butler import FakeLLM
from test_mail import FakeGoogle, gmail_msg


@pytest.mark.asyncio(loop_scope="session")
async def test_declared_fields_exist_in_database(pool, clean):
    """COLLECTIONS 里声明的每个字段都得真的是表里的列（回归：gaps.py 查 cadence_days 而表里是 every_days）。"""
    async with pool.acquire() as c:
        for col in domains.COLLECTIONS.values():
            cols = {r["column_name"] for r in await c.fetch("SELECT column_name FROM information_schema.columns WHERE table_name=$1", col.table)}
            missing = {f.name for f in col.fields} - cols
            assert not missing, f"{col.name} 声明了表里没有的列：{missing}"
            assert {"id", "created_by", "source", "created_at", "updated_at"} <= cols, col.name


def test_goal_status_words_come_from_one_declaration():
    """follow 和 trajectory 用的状态字样必须和表的 CHECK 一致（回归：写成「已完成」，轨迹页已完成目标永远为空，回流永远不触发）。"""
    choices = domains.COLLECTIONS["goals"].field("status").choices
    assert domains.GOAL_DONE in choices and set(domains.GOAL_CLOSED) == set(choices) - {"进行中"}
    assert "已完成" not in choices


@pytest.mark.asyncio(loop_scope="session")
async def test_person_dossier_matches_decrypted_detail(pool, clean, settings):
    """经历的 detail 是密文，人物档案要解开后再找名字（回归：曾在密文上做子串匹配，共同经历永远匹配不到）。"""
    sealer = Sealer(settings.seal_key.get_secret_value())
    fake = FakeNenrin()
    nen = NenrinClient(settings, transport=httpx.MockTransport(fake.handler))
    async with pool.acquire() as c:
        p = await domains.create(c, domains.COLLECTIONS["people"], {"name": "示例联系人", "relation": "合伙人"}, sealer, "owner:test", "web")
        await domains.create(c, domains.COLLECTIONS["life_events"], {"on_date": "2026-05-01", "title": "去山里露营", "detail": "和示例联系人一起，聊了新店的事"}, sealer, "owner:test", "web")
        await domains.create(c, domains.COLLECTIONS["life_events"], {"on_date": "2026-05-02", "title": "一个人看电影", "detail": "没别人"}, sealer, "owner:test", "web")
        d = await domains.person_dossier(c, nen, sealer, p["id"])
    await nen.aclose()
    titles = {e["title"] for v in d.values() if isinstance(v, list) for e in v if isinstance(e, dict) and "title" in e}
    assert "去山里露营" in titles and "一个人看电影" not in titles


@pytest.mark.asyncio(loop_scope="session")
async def test_channel_loop_survives_malformed_card(pool, clean, settings, monkeypatch):
    """一张 id 不是数字的卡片让 store_card 抛 ValueError，循环要记日志继续领，不能把共用 task group 的其他后台任务连坐。"""
    hub = FakeHub()
    hub.cards = [{"id": "not-a-number", "version": 1, "kind": "ask", "title": "坏的"}, {"id": 5, "version": 1, "kind": "ask", "state": "open", "title": "好的", "options": ["a"]}]
    s = settings.model_copy(update={"loop_url": "http://hub.test", "loop_channel_key": SecretStr("ch")})
    client = loop.LoopClient(s, transport=httpx.MockTransport(hub.handler))
    slept: list[float] = []

    async def fast_sleep(seconds: float) -> None:
        slept.append(seconds)
        await anyio.lowlevel.checkpoint()
    monkeypatch.setattr(loop.anyio, "sleep", fast_sleep)
    async with anyio.create_task_group() as tg:
        tg.start_soon(loop.run_channel, pool, client)
        with anyio.fail_after(5):
            while True:
                async with pool.acquire() as c:
                    if await c.fetchval("SELECT 1 FROM loop_cards WHERE id=5"):
                        break
                await anyio.lowlevel.checkpoint()
        tg.cancel_scope.cancel()
    await client.aclose()
    assert slept and slept[0] == 5.0   # 坏卡片之后退避了一次，然后继续领到了好卡片


@pytest.mark.asyncio(loop_scope="session")
async def test_mail_extract_retries_failed_batches(pool, clean, settings):
    """网关连续 503 让一批信标成 failed；一小时后重新排队，最多三次（回归：曾永远停在 failed）。"""
    sealer = Sealer(settings.seal_key.get_secret_value())
    when = datetime.now(timezone.utc) - timedelta(days=1)
    g = FakeGoogle(msgs=[gmail_msg("m1", "Netflix payment", "¥1,490 monthly", when, sender="info@example.com")])
    async with pool.acquire() as c:
        await mail.save_client(c, sealer, "123-abc.apps.googleusercontent.com", "s", "owner:test")
        await c.execute("INSERT INTO mail_accounts(email, refresh_token, scope, connected_by) VALUES ('me@example.com', $1, $2, 'owner:test')", sealer.seal("rt"), mail.SCOPE)
    async with httpx.AsyncClient(transport=httpx.MockTransport(g.handler)) as http:
        await mail.sync(pool, sealer, http)
    cfg = Config("openai", "https://gw.test/v1", "sk", "m", "", True)
    got = await mail.extract(pool, sealer, cfg, transport=httpx.MockTransport(FakeLLM(fail=9).handler))
    assert got["failed"] == 1 and got["done"] == 0
    async with pool.acquire() as c:
        row = await c.fetchrow("SELECT status, attempts, extracted_at, body FROM mail_messages WHERE id='m1'")
        assert row["status"] == "failed" and row["attempts"] == 1 and row["extracted_at"] is not None and row["body"] != ""  # 正文留着等重试
    # 一小时内不重试
    assert (await mail.extract(pool, sealer, cfg, transport=httpx.MockTransport(FakeLLM(fail=9).handler)))["failed"] == 0
    # 过了一小时：重新进队，这次成功
    async with pool.acquire() as c:
        await c.execute("UPDATE mail_messages SET extracted_at = now() - interval '2 hours' WHERE id='m1'")
    ok = FakeLLM([json.dumps({"items": [{"i": 0, "kind": "receipt", "summary": "Netflix ¥1,490", "action": "", "important": False, "charges": []}]})])
    got = await mail.extract(pool, sealer, cfg, transport=httpx.MockTransport(ok.handler))
    assert got["done"] == 1 and got["failed"] == 0
    async with pool.acquire() as c:
        assert await c.fetchval("SELECT status FROM mail_messages WHERE id='m1'") == "done"
    # 三次都失败就不再排队
    async with pool.acquire() as c:
        await c.execute("UPDATE mail_messages SET status='failed', attempts=3, extracted_at = now() - interval '2 days' WHERE id='m1'")
    assert (await mail.extract(pool, sealer, cfg, transport=httpx.MockTransport(ok.handler)))["done"] == 0


@pytest.mark.asyncio(loop_scope="session")
async def test_passkeys_require_user_verification(pool, clean, settings, monkeypatch):
    """单主人、封存数据：登录和登记都要求验证本人（Touch ID / Face ID / PIN），捡到一把没 PIN 的硬件 key 不能登录。"""
    fake = FakeNenrin()
    real = nenrin.NenrinClient
    monkeypatch.setattr(server, "NenrinClient", lambda s: real(s, transport=httpx.MockTransport(fake.handler)))
    with TestClient(server.build_app(settings.model_copy(update={"origin": "http://testserver", "rp_id": "testserver"}))) as tc:
        r = tc.post("/api/auth/login/options", json={}, headers={"Origin": "http://testserver"})
        assert r.status_code == 200, r.text
        assert '"userVerification": "required"' in r.text.replace(": ", ": ") or '"userVerification":"required"' in r.text
        assert "preferred" not in r.text


def test_unit_failure_alert_key_is_per_day():
    from hakoniwa.cli import alert_key
    assert alert_key("hakoniwa-backup.service", date(2026, 11, 8)) == "unit-failed:hakoniwa-backup.service:2026-11-08"
    assert alert_key("hakoniwa-backup.service", date(2026, 11, 8)) != alert_key("hakoniwa-backup.service", date(2026, 11, 9))
