"""周期任务登记表和「管线活没活」（docs/backend-standard.md 规范 3，2026-11-15）。

审查看到的：有的任务写了心跳没人判，有的没有心跳，部分失败时退出码是 0，收信 busy 也记成功，
日历挂在收信的尾巴上，故障表列了六项只有一项在记。这里守的是改完以后的行为；
登记表和源码、部署脚本、文档对不对得上，在 tests/test_backend_standard.py。
"""

from __future__ import annotations

import asyncio

import argparse
import json

import anyio
import httpx
import pytest

from starlette.testclient import TestClient

from hakoniwa import cli, db, gcal, insight, inventory, jobs_registry, loop, mail, nenrin, ops_health, portrait, review_hub, sense_sync, server, voice
from hakoniwa.brain import llm as brain_llm
from hakoniwa.seal import Sealer

from fakes import FakeNenrin

ALL_ON = {"loop": True, "watch": True, "nenrin": True}


@pytest.fixture(autouse=True)
def _fresh_signals():
    ops_health.bind_pool(None)
    yield
    ops_health.bind_pool(None)


async def _beat_note(pool, name: str) -> str | None:
    async with pool.acquire() as c:
        return await c.fetchval("SELECT value FROM settings WHERE key = $1", f"heartbeat.{name}")


# ---------- /health/deep 从登记表生成 ----------

@pytest.mark.asyncio(loop_scope="session")
async def test_health_expects_every_registered_job_and_waits_for_a_first_beat(pool, clean):
    async with pool.acquire() as c:
        await c.execute("TRUNCATE quota_runs")
        first = await jobs_registry.health(c, ALL_ON)
        # 没连邮箱、没连过桥：不要求；不进 /health/deep 的（Mac mini 上的推送）不要求；其余登记的任务都要求。年轮的探测读这四个字段，不能少
        assert set(first["expected"]) == {j.name for j in jobs_registry.JOBS if j.deep} - {"mail", "mail_realtime", "calendar", "hermes-backup"}
        assert first["ok"] and first["stale"] == [] and first["ages"] == {} and set(first["waiting"]) == set(first["expected"])
        assert {j["name"]: j["state"] for j in first["jobs"]}["mail"] == "off"
        # 没配中台、没配年轮：对应的任务不要求
        bare = await jobs_registry.health(c, {"loop": False, "watch": False, "nenrin": False})
        assert not {"watch", "channel", "follow", "nenrin_feed"} & set(bare["expected"])

        # 「从这时起等它」只记一次，再查不会把钟往后拨
        await c.execute("UPDATE settings SET updated_at = now() - interval '27 hours' WHERE key = 'jobs.expected_since.backup'")
        late = await jobs_registry.health(c, ALL_ON)
        assert late["stale"] == ["backup"] and not late["ok"]          # 等过了 26 小时还没有备份心跳：算停了
        assert "restore-drill" in late["waiting"]                       # 一月一次的还在等
        await db.heartbeat(c, "backup")
        fresh = await jobs_registry.health(c, ALL_ON)
        assert fresh["ok"]
        backup_fresh = next(j for j in fresh["jobs"] if j["name"] == "backup")
        assert backup_fresh["age_label"] == "刚刚"

        # 有心跳以后按心跳的年龄判，阈值是登记表里的那个数，并带上人话 age_label（规范 1 / 3）
        await c.execute("UPDATE settings SET updated_at = now() - make_interval(secs => $1) WHERE key = 'heartbeat.backup'",
                        float(jobs_registry.stale_after("backup") + 60))
        stale_out = await jobs_registry.health(c, ALL_ON)
        assert stale_out["stale"] == ["backup"]
        backup_stale = next(j for j in stale_out["jobs"] if j["name"] == "backup")
        assert backup_stale["state"] == "stale" and "小时前" in backup_stale["age_label"]


@pytest.mark.asyncio(loop_scope="session")
async def test_health_judges_the_hg_quota_push_by_its_last_run(pool, clean):
    """HG 额度是 Mac mini 推来的，不写 settings 心跳：看 quota_runs 里 hg 那一行多久没更新以及上次采没采到。
    停了或推来失败都照实标出来（jobs 里那一行与 failed 列表），但不让 /health/deep 变红：Mac mini 关机或登录过期不等于箱庭坏了。"""
    async with pool.acquire() as c:
        await c.execute("TRUNCATE quota_runs")
        await c.execute("INSERT INTO quota_runs(source, collected_at, ok, error, items, via) VALUES ('hg', now() - interval '6 minutes', true, '', 3, '')")
        out = await jobs_registry.health(c, ALL_ON)
        hg = next(j for j in out["jobs"] if j["name"] == "hg_quota")
        assert hg["state"] == "ok" and hg["error"] == "" and out["failed"] == []
        assert 300 < out["ages"]["hg_quota"] < 500 and "hg_quota" not in out["expected"]

        # 刚推来但这次没采到（ok=false）：不再误报 ok，照实标 failed 并透出失败原因，且仍不把 /health/deep 判红
        await c.execute("UPDATE quota_runs SET collected_at = now() - interval '2 minutes', ok = false, error = 'HG 登录态已过期' WHERE source = 'hg'")
        out = await jobs_registry.health(c, ALL_ON)
        hg = next(j for j in out["jobs"] if j["name"] == "hg_quota")
        assert hg["state"] == "failed" and hg["error"] == "HG 登录态已过期" and hg["age_label"] == "2 分钟前"
        assert out["failed"] == ["hg_quota"] and "hg_quota" not in out["stale"] and out["ok"] is True

        # 恢复成功但超过 20 分钟没再推：判 stale，不留旧 error
        await c.execute("UPDATE quota_runs SET collected_at = now() - interval '21 minutes', ok = true, error = '' WHERE source = 'hg'")
        out = await jobs_registry.health(c, ALL_ON)
        hg = next(j for j in out["jobs"] if j["name"] == "hg_quota")
        assert hg["state"] == "stale" and hg["error"] == "" and out["failed"] == [] and "hg_quota" not in out["stale"]
        await c.execute("TRUNCATE quota_runs")


@pytest.mark.asyncio(loop_scope="session")
async def test_health_deep_endpoint_answers_from_the_registry(pool, clean, settings, monkeypatch):
    """/health/deep 的状态码和字段：年轮的探测读 ok / stale / ages / expected，这四个不能少。"""
    fake = FakeNenrin()
    real = nenrin.NenrinClient
    monkeypatch.setattr(server, "NenrinClient", lambda s: real(s, transport=httpx.MockTransport(fake.handler)))
    async with pool.acquire() as c:
        await c.execute("TRUNCATE quota_runs")
        await db.heartbeat(c, "voice")
        await c.execute("UPDATE settings SET updated_at = now() - interval '5 hours' WHERE key = 'heartbeat.voice'")
    with TestClient(server.build_app(settings)) as tc:
        r = tc.get("/health/deep")
        body = r.json()
        assert r.status_code == 503 and body["ok"] is False and body["stale"] == ["voice"]      # 以前写了心跳没人判的
        assert {"ok", "stale", "ages", "expected", "waiting", "jobs"} <= set(body) and 17000 < body["ages"]["voice"] < 19000
        assert {"voice", "review-auto", "inventory", "insight", "backup", "restore-drill", "sense_sync"} <= set(body["expected"])
        assert "channel" not in body["expected"] and "watch" not in body["expected"]            # 这份设置没配中台
        async with pool.acquire() as c:
            await db.heartbeat(c, "voice")
        r = tc.get("/health/deep")
        assert r.status_code == 200 and r.json()["ok"] and r.json()["stale"] == []


# ---------- 收信和日历：分开跑，各记各的 ----------

def _mail_cli(monkeypatch, settings, *, mail_out=None, mail_exc=None, cal_out=None, mail_hangs=False):
    monkeypatch.setattr(cli, "get_settings", lambda: settings)
    ran: list[str] = []

    async def fake_mail(*_a, **_k):
        ran.append("mail")
        if mail_hangs:
            await asyncio.sleep(3600)
        if mail_exc is not None:
            raise mail_exc
        return dict(mail_out or {})

    async def fake_cal(*_a, **_k):
        ran.append("calendar")
        return dict(cal_out or {"reminders": 0})

    monkeypatch.setattr(mail, "sync_and_extract", fake_mail)
    monkeypatch.setattr(gcal, "sync", fake_cal)
    return ran


@pytest.mark.asyncio(loop_scope="session")
async def test_mail_busy_is_not_recorded_as_a_successful_round(pool, clean, settings, monkeypatch, capsys):
    """回归：另一轮在跑（busy）时这一轮什么都没收，以前照记心跳；那一轮卡死了也看不出来。"""
    ran = _mail_cli(monkeypatch, settings, mail_out={"busy": True})
    await cli.mail_sync(argparse.Namespace())            # busy 不是失败：正常退出
    assert await _beat_note(pool, "mail") is None
    assert ran == ["calendar", "mail"] and await _beat_note(pool, "calendar") is not None   # 日历不看收信忙不忙
    assert json.loads(capsys.readouterr().out.strip().splitlines()[-1])["busy"] is True

    ran = _mail_cli(monkeypatch, settings, mail_out={})
    await cli.mail_sync(argparse.Namespace())
    assert await _beat_note(pool, "mail") is not None


@pytest.mark.asyncio(loop_scope="session")
async def test_calendar_still_runs_when_mail_raises(pool, clean, settings, monkeypatch, capsys):
    """回归：日历同步和「日程快开始」提醒挂在收信后面，收信一抛错就整轮不跑。"""
    ran = _mail_cli(monkeypatch, settings, mail_exc=RuntimeError("库抖了一下"))
    with pytest.raises(RuntimeError):                    # 收信没成：这条命令仍然退出非零，OnFailure 会提醒
        await cli.mail_sync(argparse.Namespace())
    assert ran == ["calendar", "mail"]
    assert await _beat_note(pool, "mail") is None and await _beat_note(pool, "calendar") is not None
    assert "库抖了一下" in json.loads(capsys.readouterr().out.strip().splitlines()[-1])["mail_error"]


@pytest.mark.asyncio(loop_scope="session")
async def test_calendar_is_synced_before_a_long_mail_round(pool, clean, settings, monkeypatch):
    """回归（2026-12-04 迁回 OCI）：收信积压四千多封，抽取每轮跑满 600 秒被 systemd 杀掉，排在后面的日历 11 小时没同步。"""
    ran = _mail_cli(monkeypatch, settings, mail_hangs=True)
    with pytest.raises(asyncio.TimeoutError):            # 模拟 systemd 超时：收信这一轮没跑完就被掐
        await asyncio.wait_for(cli.mail_sync(argparse.Namespace()), timeout=2)
    assert ran == ["calendar", "mail"] and await _beat_note(pool, "calendar") is not None


@pytest.mark.asyncio(loop_scope="session")
async def test_calendar_beat_is_withheld_when_an_account_fails(pool, clean, settings, monkeypatch):
    """所有账号都没同步成：日历这条管线等于没在跑，不记心跳。"""
    _mail_cli(monkeypatch, settings, cal_out={"me@example.com": "失败：token 过期", "reminders": 0})
    await cli.mail_sync(argparse.Namespace())
    assert await _beat_note(pool, "mail") is not None and await _beat_note(pool, "calendar") is None


@pytest.mark.asyncio(loop_scope="session")
async def test_calendar_beat_is_kept_when_only_some_accounts_lack_permission(pool, clean, settings, monkeypatch):
    """回归（2026-11-15 线上）：3 个账号一直没给日历权限，按「有一个失败就不记」日历心跳永远写不上，
    /health/deep 上线后一直是 503。个别账号要用户自己重新连接的，不算整条管线停了。"""
    _mail_cli(monkeypatch, settings, cal_out={"ok@example.com": {"calendars": 2, "new": 0},
                                              "noperm@example.com": "失败：Google 没给日历权限：到设置页重新连接 Gmail，并勾上日历权限",
                                              "reminders": 0})
    await cli.mail_sync(argparse.Namespace())
    assert await _beat_note(pool, "calendar") is not None


# ---------- 部分失败：心跳照记，退出码非零 ----------

@pytest.mark.asyncio(loop_scope="session")
async def test_voice_sync_exits_nonzero_when_chunks_failed(pool, clean, settings, monkeypatch):
    """回归：有录音块处理出错时 voice sync 退出码是 0，systemd 的 OnFailure 不会提醒。"""
    monkeypatch.setattr(cli, "get_settings", lambda: settings)
    result = {"pending": 2, "done": 1, "missing": 1, "error": 1, "self": 0, "nonspeech": 0, "other": 0}

    async def fake_sync(*_a, **_k):
        return dict(result)

    monkeypatch.setattr(voice, "sync", fake_sync)
    with pytest.raises(SystemExit) as exit_:
        await cli.voice_sync(argparse.Namespace(days=3, limit=24))
    assert exit_.value.code not in (0, None)
    assert "error=1" in await _beat_note(pool, "voice")          # 这一轮跑到了：心跳照记，备注里有出错的块数
    result["error"] = 0                                           # 录音还没传到网盘（missing）不算出错
    await cli.voice_sync(argparse.Namespace(days=3, limit=24))


@pytest.mark.asyncio(loop_scope="session")
async def test_review_auto_exits_nonzero_when_sessions_failed(pool, clean, settings, monkeypatch):
    """回归：有场次没清洗或没剖析成时 review auto 退出码非 0，且心跳记录 cleaned/analyzed/failed。"""
    monkeypatch.setattr(cli, "get_settings", lambda: settings)
    result = {"done": [1], "analyzed": [1], "failed": [2], "analyze_failed": [3]}

    async def fake_auto(*_a, **_k):
        return dict(result)

    monkeypatch.setattr(review_hub, "auto_review_cycle", fake_auto)
    with pytest.raises(SystemExit) as exit_:
        await cli.review_auto(argparse.Namespace(limit=1, force=False))
    assert exit_.value.code not in (0, None)
    assert await _beat_note(pool, "review-auto") == "cleaned=1 analyzed=1 failed=2"
    result["failed"] = []
    result["analyze_failed"] = []
    await cli.review_auto(argparse.Namespace(limit=1, force=False))
    assert await _beat_note(pool, "review-auto") == "cleaned=1 analyzed=1 failed=0"


# ---------- 以前没有心跳的任务 ----------

@pytest.mark.asyncio(loop_scope="session")
async def test_heartbeat_command_is_what_shell_jobs_call(pool, clean, settings, monkeypatch):
    """备份和恢复演练是 shell 脚本，成功后调 hakoniwa heartbeat <名字>。"""
    monkeypatch.setattr(cli, "get_settings", lambda: settings)
    await cli.heartbeat_cmd(argparse.Namespace(name="backup", note="hakoniwa-20261115-195000.sql.gz"))
    assert await _beat_note(pool, "backup") == "hakoniwa-20261115-195000.sql.gz"


@pytest.mark.asyncio(loop_scope="session")
async def test_inventory_and_insight_rounds_leave_a_heartbeat(pool, clean, settings, monkeypatch, capsys):
    monkeypatch.setattr(cli, "get_settings", lambda: settings)

    async def fake_collect(sources, local, models_fn=None):
        return [{"source": "oci", "via": "本机", "collected_at": "2026-11-15T03:00:00+00:00", "error": "连不上", "items": []}]

    monkeypatch.setattr(inventory, "collect_many", fake_collect)
    await cli.inventory_collect(argparse.Namespace(sources=["oci"], local=["oci"], ingest=True))
    assert await _beat_note(pool, "inventory") == "没采到：oci"      # 这一轮跑到了；哪个来源没采到记在备注里

    outcome = {"ok": False, "error": "思考层连不上"}

    async def fake_shared(*_a, **_k):
        return {"errors": []}

    async def fake_insight_sync(*_a, **_k):
        return dict(outcome)

    monkeypatch.setattr(insight, "enabled", lambda _s: False)
    monkeypatch.setattr(portrait, "sync_shared", fake_shared)
    monkeypatch.setattr(insight, "sync", fake_insight_sync)
    args = argparse.Namespace(dry_run=False, limit=1, no_models=True)
    with pytest.raises(SystemExit):
        await cli.insight_sync(args)
    assert await _beat_note(pool, "insight") is None                 # 没同步成：不记心跳
    outcome.update(ok=True, error="")
    await cli.insight_sync(args)
    assert await _beat_note(pool, "insight") is not None


@pytest.mark.asyncio(loop_scope="session")
async def test_in_process_loops_beat_only_when_a_round_works(pool, clean, settings, monkeypatch):
    outcome = {"ok": False, "error": "RuntimeError"}

    async def fake_once(*_a, **_k):
        return dict(outcome)

    monkeypatch.setattr(sense_sync, "sync_once", fake_once)
    sealer = Sealer(settings.seal_key.get_secret_value())
    with anyio.move_on_after(0.2):
        await sense_sync.run_sense_sync(pool, sealer, lambda: None, lambda: None, interval=0.02, initial_delay=0)
    assert await _beat_note(pool, "sense_sync") is None
    outcome.update(ok=True, error="")
    with anyio.move_on_after(0.2):
        await sense_sync.run_sense_sync(pool, sealer, lambda: None, lambda: None, interval=0.02, initial_delay=0)
    assert await _beat_note(pool, "sense_sync") is not None

    class Hub:
        down = True

        async def next_card(self):
            await anyio.sleep(0.02)
            if self.down:
                raise loop.LoopError("中台连不上：ConnectError")
            return None

    hub = Hub()
    with anyio.move_on_after(0.2):
        await loop.run_channel(pool, hub)
    assert await _beat_note(pool, "channel") is None                 # 中台连不上：通道没通，不记
    hub.down = False
    with anyio.move_on_after(0.2):
        await loop.run_channel(pool, hub)
    assert await _beat_note(pool, "channel") is not None


# ---------- 故障表：只留接了信号的，模型网关和邮件接上 ----------

def test_fault_table_lists_only_wired_signals():
    assert set(ops_health.KNOWN) == {"fx", "mail", "calendar", "model", "image", "insight", "deploy_drift", "watch_sub", "voice", "s10_phone_guard"}


def _gateway(status: list[int]) -> httpx.MockTransport:
    def handler(_req: httpx.Request) -> httpx.Response:
        if status[0] != 200:
            return httpx.Response(status[0], json={"error": "boom"})
        return httpx.Response(200, json={"choices": [{"message": {"role": "assistant", "content": "好"}, "finish_reason": "stop"}],
                                         "usage": {"prompt_tokens": 1, "completion_tokens": 1}})
    return httpx.MockTransport(handler)


@pytest.mark.asyncio(loop_scope="session")
async def test_model_gateway_calls_feed_the_fault_table(pool, clean, monkeypatch):
    monkeypatch.setattr(brain_llm, "backoff", lambda _attempt: 0.0)
    status = [503]
    client = brain_llm.LLM(brain_llm.Config("openai", "https://gw.test/v1", "sk-test", "m", "m", True), transport=_gateway(status))
    ask = lambda: client.chat("m", "sys", [{"role": "user", "content": "在吗"}], [])   # noqa: E731
    try:
        with pytest.raises(brain_llm.LLMError):
            await ask()
        async with pool.acquire() as c:
            assert await ops_health.get(c, "model") is None          # 没绑连接池（测试、一次性脚本）：什么都不记
        ops_health.bind_pool(pool)
        for _ in range(2):
            with pytest.raises(brain_llm.LLMError):
                await ask()
        async with pool.acquire() as c:
            row = await ops_health.get(c, "model")
            assert row["label"] == "模型网关" and row["fails"] == 2 and row["open"]   # 连着两次不通：故障开着
        status[0] = 200
        assert (await ask()).text == "好"
        async with pool.acquire() as c:
            row = await ops_health.get(c, "model")
            assert row["ok"] and not row["open"]                     # 通了：自己关掉
            await c.execute("UPDATE ops_health SET updated_at = 'epoch' WHERE key = 'model'")
        await ask()
        async with pool.acquire() as c:                               # 一直成功时不是每次调用都写库
            assert (await c.fetchval("SELECT updated_at FROM ops_health WHERE key = 'model'")).year == 1970
        status[0] = 400                                               # 这一条请求本身的问题（太长、参数不对）不算网关坏了
        with pytest.raises(brain_llm.LLMError):
            await ask()
        async with pool.acquire() as c:
            assert (await ops_health.get(c, "model"))["ok"]
    finally:
        await client.aclose()


@pytest.mark.asyncio(loop_scope="session")
async def test_mail_rounds_feed_the_fault_table(pool, clean, settings, monkeypatch):
    synced: dict = {"me@example.com": "失败：refresh token 过期"}

    async def fake_sync(*_a, **_k):
        return dict(synced)

    async def fake_extract(*_a, **_k):
        return {"charges": 0}

    class Brain:
        transport = None

        async def config(self):
            return None

    monkeypatch.setattr(mail, "sync", fake_sync)
    monkeypatch.setattr(mail, "extract", fake_extract)
    sealer = Sealer(settings.seal_key.get_secret_value())
    for _ in range(2):
        await mail.sync_and_extract(pool, sealer, Brain())
    async with pool.acquire() as c:
        row = await ops_health.get(c, "mail")
        assert row["open"] and row["label"] == "邮件" and "1 个邮箱没收成" in row["last_error"]
    synced["me@example.com"] = {"new": 0}
    await mail.sync_and_extract(pool, sealer, Brain())
    async with pool.acquire() as c:
        assert not (await ops_health.get(c, "mail"))["open"]


@pytest.mark.asyncio(loop_scope="session")
async def test_mail_transient_single_error_within_stale_after_stays_ok_and_persistent_error_fails(pool, clean):
    """单账号偶发一次超时但 last_sync 仍在 stale_after（16 分钟）内，不误把 /health/deep 打红成 503；
    持续失败超过 stale_after 或从未同步成功过即报错，必须准确标 failed 并让 /health/deep 变红。"""
    async with pool.acquire() as c:
        await c.execute("TRUNCATE quota_runs")
        await c.execute(
            """INSERT INTO mail_accounts(email, refresh_token, scope, connected_by, last_error, last_sync)
               VALUES ('flaky@163.com', '', 'imap', 'owner', 'IMAP：The read operation timed out', now() - interval '2 minutes'),
                      ('ok@example.com', '', 'gmail', 'owner', '', now() - interval '1 minute')"""
        )
        h_transient = await jobs_registry.health(c, {"loop": False, "watch": False, "nenrin": False})
        mail_job = next(j for j in h_transient["jobs"] if j["name"] == "mail")
        assert mail_job["state"] == "ok" and "mail" not in h_transient["failed"] and "mail" not in h_transient["stale"]
        assert h_transient["ok"] is True

        # 超过 stale_after（16 分钟）仍报错 -> failed + stale + ok=False
        await c.execute(
            "UPDATE mail_accounts SET last_sync = now() - interval '20 minutes' WHERE email = 'flaky@163.com'"
        )
        h_persistent = await jobs_registry.health(c, {"loop": False, "watch": False, "nenrin": False})
        mail_job = next(j for j in h_persistent["jobs"] if j["name"] == "mail")
        assert mail_job["state"] == "failed" and "1 个邮箱持续同步未完成" in mail_job["error"]
        assert "mail" in h_persistent["failed"] and "mail" in h_persistent["stale"] and h_persistent["ok"] is False

        # 从未成功同步过（last_sync IS NULL）且报错 -> 立即 failed
        await c.execute("UPDATE mail_accounts SET last_sync = NULL WHERE email = 'flaky@163.com'")
        h_never = await jobs_registry.health(c, {"loop": False, "watch": False, "nenrin": False})
        mail_job = next(j for j in h_never["jobs"] if j["name"] == "mail")
        assert mail_job["state"] == "failed" and "mail" in h_never["failed"] and "mail" in h_never["stale"]
