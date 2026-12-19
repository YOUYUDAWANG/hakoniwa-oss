"""画桌 / 曲绘生图与 iOS 灵动岛跨端状态同步回归测试（隔离 PG + 假生图网关 + 假 APNs）。"""

from __future__ import annotations

import base64
import io
import json
from datetime import datetime, timedelta
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import httpx
import pytest
from PIL import Image
from starlette.testclient import TestClient

from hakoniwa import apns, atelier, nenrin, server
from hakoniwa.config import Settings
from hakoniwa.seal import Sealer

from fakes import FakeNenrin

JST = ZoneInfo("Asia/Tokyo")
SECRET = "sk-atelier-live-test-secret"


def _png(size: tuple[int, int] = (48, 72)) -> bytes:
    im = Image.new("RGB", size, (40, 110, 180))
    buf = io.BytesIO()
    im.save(buf, format="PNG")
    return buf.getvalue()


def _apns_settings() -> Settings:
    return Settings(apns_team_id="", apns_key_id="K123", apns_bundle_id="org.hakoniwa.hibi")


async def _seed_song_art_job(
    conn,
    sealer: Sealer,
    *,
    title: str = "画桌 · なにが悪い",
    state: str = "running",
    want: int = 1,
    done: int = 0,
    request_started: bool = False,
    started_offset_sec: int = 0,
    purpose: str = atelier.PURPOSE,
    author: str = "owner",
) -> dict:
    wid = await conn.fetchval(
        "INSERT INTO atelier_works (title, author) VALUES ($1, $2) RETURNING id",
        sealer.seal(title),
        author,
    )
    segs = atelier.normalize_segments({"subject": "下北泽夕阳下的舞台少女", "style": "胶片水彩"})
    vid = await conn.fetchval(
        """INSERT INTO atelier_versions (work_id, segments, params, refs, change, created_by)
           VALUES ($1, $2, $3::jsonb, '[]'::jsonb, '第一版', 'owner') RETURNING id""",
        wid,
        sealer.seal(json.dumps(segs, ensure_ascii=False)),
        json.dumps({"size": "852x1846", "quality": "low", "n": want}),
    )
    started_at = datetime.now(JST) - timedelta(seconds=started_offset_sec) if state in ("running", "done", "failed") else None
    req_at = started_at if request_started else None
    row = await conn.fetchrow(
        """INSERT INTO atelier_jobs (version_id, want, done, purpose, created_by, state, started_at, request_started_at)
           VALUES ($1, $2, $3, $4, 'owner', $5, $6, $7) RETURNING *""",
        vid, want, done, purpose, state, started_at, req_at,
    )
    return dict(row)


async def _fetch_live_deliveries(conn) -> list[dict]:
    rows = await conn.fetch(
        """SELECT d.id, d.endpoint_id, e.token_kind, e.activity_id, d.status, d.last_error, d.payload_json
           FROM push_deliveries d
           JOIN push_endpoints e ON e.id = d.endpoint_id
           WHERE d.push_type = 'liveactivity'
           ORDER BY d.created_at ASC, d.id ASC"""
    )
    out = []
    for r in rows:
        p = r["payload_json"]
        while isinstance(p, str):
            p = json.loads(p)
        aps = p.get("aps") or {}
        cs = aps.get("content-state") or {}
        out.append({
            "id": str(r["id"]),
            "endpoint_id": str(r["endpoint_id"]),
            "token_kind": r["token_kind"],
            "activity_id": r["activity_id"],
            "status": r["status"],
            "last_error": r["last_error"],
            "event": aps.get("event"),
            "mode": cs.get("mode"),
            "title": cs.get("title"),
            "subtitle": cs.get("subtitle"),
            "session_kind": cs.get("sessionKind"),
            "active_session_id": cs.get("activeSessionID"),
        })
    return out


@pytest.mark.asyncio(loop_scope="session")
async def test_parallel_song_art_jobs_do_not_double_start_or_orphan_activity(pool, clean):
    """复现 12-02 00:25 JST 线上真故障：并行双曲绘绝不连发两笔 live_start，被 superseded 的旧活动必补发 end，且单单先完绝不误收仍在跑的另一单。"""
    sealer = Sealer("MDEyMzQ1Njc4OWFiY2RlZjAxMjM0NTY3ODlhYmNkZWY=")
    cfg = _apns_settings()

    async with pool.acquire() as conn:
        await apns.register_endpoint(conn, sealer, installation_id="iphone-17p", token="1" * 64, token_kind="live_start", environment="sandbox")
        job_a = await _seed_song_art_job(conn, sealer, title="曲绘 · なにが悪い A")
        job_b = await _seed_song_art_job(conn, sealer, title="曲绘 · なにが悪い B")

    # 1. 两个并发任务同时启动 -> 只能发 1 条 live_start，绝不双发产生双岛
    await apns.sync_atelier_job(pool, active=True, job=job_a, work_title="曲绘 · なにが悪い A", done=0, want=1)
    await apns.sync_atelier_job(pool, active=True, job=job_b, work_title="曲绘 · なにが悪い B", done=0, want=1)

    async with pool.acquire() as conn:
        deliveries = await _fetch_live_deliveries(conn)
    starts = [d for d in deliveries if d["event"] == "start"]
    assert len(starts) == 1, f"并行两单不应双发 live_start，实际发了 {len(starts)} 条: {starts}"

    # 2. 若手机侧仍上报了两个不同 activity_id（act-old 被 act-new 顶替）-> act-old 必须收到可送达的 ev=end，而不是默默置 inactive 变僵尸岛
    async with pool.acquire() as conn:
        await apns.register_endpoint(conn, sealer, installation_id="iphone-17p", token="a" * 64, token_kind="live_activity", activity_id="act-old", environment="sandbox")
        await apns.register_endpoint(conn, sealer, installation_id="iphone-17p", token="b" * 64, token_kind="live_activity", activity_id="act-new", environment="sandbox")

    sent_payloads: list[tuple[str, dict]] = []

    def handler(req: httpx.Request) -> httpx.Response:
        tok = req.url.path.rsplit("/", 1)[-1]
        sent_payloads.append((tok, json.loads(req.content.decode("utf-8"))))
        return httpx.Response(200, headers={"apns-id": f"apns-{len(sent_payloads)}"})

    await apns.process_outbox(pool, sealer, cfg, limit=20, transport=httpx.MockTransport(handler))
    old_ends = [p for tok, p in sent_payloads if tok == "a" * 64 and (p.get("aps") or {}).get("event") == "end"]
    assert len(old_ends) == 1, f"被顶替的旧活动 act-old 必须实际发到 APNs 一条 ev=end，避免孤儿转圈：{sent_payloads}"

    # 3. job_b 先完成，但 job_a 在 DB 里仍是 running -> 绝不能提前收岛！
    async with pool.acquire() as conn:
        await conn.execute("UPDATE atelier_jobs SET state='done', done=1, finished_at=now() WHERE id=$1", job_b["id"])
    sent_payloads.clear()
    await apns.sync_atelier_job(pool, active=False, job=job_b, work_title="曲绘 · なにが悪い B")
    await apns.process_outbox(pool, sealer, cfg, limit=20, transport=httpx.MockTransport(handler))
    new_ends = [p for tok, p in sent_payloads if tok == "b" * 64 and (p.get("aps") or {}).get("event") == "end"]
    assert len(new_ends) == 0, f"job_a 仍在跑，job_b 先结束绝不能提前收岛：{sent_payloads}"

    # 4. job_a 也完成（DB 0 条 running）-> 立刻发 ev=end 收岛
    async with pool.acquire() as conn:
        await conn.execute("UPDATE atelier_jobs SET state='done', done=1, finished_at=now() WHERE id=$1", job_a["id"])
    sent_payloads.clear()
    await apns.sync_atelier_job(pool, active=False, job=job_a, work_title="曲绘 · なにが悪い A")
    await apns.process_outbox(pool, sealer, cfg, limit=20, transport=httpx.MockTransport(handler))
    final_ends = [p for tok, p in sent_payloads if tok == "b" * 64 and (p.get("aps") or {}).get("event") == "end"]
    assert len(final_ends) == 1, f"全部生图结束后必须给活跃活动发 ev=end 收岛：{sent_payloads}"
    assert final_ends[0]["aps"]["content-state"]["title"] == "画桌生图完成"


@pytest.mark.asyncio(loop_scope="session")
async def test_fast_failure_before_token_registration_still_ends_late_activity(pool, clean):
    """回归：发完 live_start 后任务在手机回传 live_activity token 前就失败/结束，token 迟到登记时必须立即补发 ev=end 且响应返回 inactive。"""
    sealer = Sealer("MDEyMzQ1Njc4OWFiY2RlZjAxMjM0NTY3ODlhYmNkZWY=")
    cfg = _apns_settings()

    async with pool.acquire() as conn:
        await apns.register_endpoint(conn, sealer, installation_id="iphone-17p", token="1" * 64, token_kind="live_start", environment="sandbox")
        job = await _seed_song_art_job(conn, sealer, title="曲绘 · 失败测试")

    await apns.sync_atelier_job(pool, active=True, job=job, work_title="曲绘 · 失败测试", done=0, want=1)

    # 任务迅速失败，此时手机还没把 live_activity token 报上来
    async with pool.acquire() as conn:
        await conn.execute("UPDATE atelier_jobs SET state='failed', finished_at=now(), error='网关报错' WHERE id=$1", job["id"])
    await apns.sync_atelier_job(pool, active=False, job=job, work_title="曲绘 · 失败测试", end_title="生图未完成")

    # 手机收到刚才的 push-to-start 建好活动后迟到上报 live_activity token
    async with pool.acquire() as conn:
        reg = await apns.register_endpoint(
            conn, sealer, installation_id="iphone-17p", token="e" * 64, token_kind="live_activity",
            activity_id="act-late-after-fail", environment="sandbox",
        )
    assert reg.get("live_state", {}).get("active") is False

    sent: list[dict] = []
    await apns.process_outbox(
        pool, sealer, cfg, limit=20,
        transport=httpx.MockTransport(lambda req: (sent.append(json.loads(req.content)), httpx.Response(200, headers={"apns-id": "ok"}))[1]),
    )
    ends = [p for p in sent if (p.get("aps") or {}).get("event") == "end"]
    assert len(ends) == 1, f"迟到的 live_activity 令牌登记时必须立即补发 ev=end：{sent}"
    assert ends[0]["aps"]["content-state"]["title"] == "生图未完成"


@pytest.mark.asyncio(loop_scope="session")
async def test_startup_cancel_sweep_and_old_job_cannot_kill_new_job(pool, clean):
    """回归：服务重启 startup、取消 cancel、超时 sweep 都必收岛；且旧单晚到回调不能误关新单，也不能误关其他活跃通道（如 focus）。"""
    sealer = Sealer("MDEyMzQ1Njc4OWFiY2RlZjAxMjM0NTY3ODlhYmNkZWY=")
    cfg = _apns_settings()
    st = SimpleNamespace(pool=pool, sealer=sealer, settings=cfg)

    async with pool.acquire() as conn:
        await apns.register_endpoint(conn, sealer, installation_id="iphone-17p", token="1" * 64, token_kind="live_start", environment="sandbox")
        await apns.register_endpoint(conn, sealer, installation_id="iphone-17p", token="f" * 64, token_kind="live_activity", activity_id="act-1", environment="sandbox")
        job_restart = await _seed_song_art_job(conn, sealer, title="曲绘 · 重启前", request_started=True)

    await apns.sync_atelier_job(pool, active=True, job=job_restart, work_title="曲绘 · 重启前", done=0, want=1)
    # 模拟服务重启：startup 把运行中已发出的单转 failed，并必须收起残留灵动岛
    await atelier.startup(st)

    async with pool.acquire() as conn:
        deliveries = await _fetch_live_deliveries(conn)
    assert any(d["event"] == "end" for d in deliveries), f"atelier.startup 恢复失败单后必须发 ev=end 收岛：{deliveries}"

    # 取消任务（cancel）也要收岛，且若有 focus 通道在跑，退回 focus 而不是发 end
    async with pool.acquire() as conn:
        await apns.register_endpoint(conn, sealer, installation_id="iphone-17p", token="c" * 64, token_kind="live_activity", activity_id="act-2", environment="sandbox")
        await apns.sync_live_lane(
            conn, source="focus", active=True, mode="focus", title="专注写代码",
            target_ts=(datetime.now(JST) + timedelta(minutes=25)).timestamp(), is_running=True, session_kind="focus",
        )
        job_cancel = await _seed_song_art_job(conn, sealer, title="曲绘 · 要取消")
    await apns.sync_atelier_job(pool, active=True, job=job_cancel, work_title="曲绘 · 要取消")
    async with pool.acquire() as conn:
        await atelier.cancel(conn, job_cancel["id"])
    async with pool.acquire() as conn:
        raw_store = json.loads(await conn.fetchval("SELECT value FROM settings WHERE key = $1", apns.LIVE_LANES_SETTING_KEY))
    assert "atelier" not in (raw_store.get("lanes") or {}), f"取消最后一条 running 曲绘后 atelier 通道必须清掉：{raw_store}"
    assert "focus" in (raw_store.get("lanes") or {}), "收起 atelier 绝不能误杀同时运行的 focus 通道"

    # 超时 sweep 也要清理残留 atelier 通道
    async with pool.acquire() as conn:
        await apns.sync_live_lane(conn, source="focus", active=False)
        await apns.register_endpoint(conn, sealer, installation_id="iphone-17p", token="d" * 64, token_kind="live_activity", activity_id="act-3", environment="sandbox")
        stale_job = await _seed_song_art_job(conn, sealer, title="曲绘 · 超时单", started_offset_sec=atelier.RUNNING_LIMIT + 60)
    await apns.sync_atelier_job(pool, active=True, job=stale_job, work_title="曲绘 · 超时单")
    async with pool.acquire() as conn:
        swept = await atelier.sweep(conn)
        assert swept == 1
        raw_store_sw = json.loads(await conn.fetchval("SELECT value FROM settings WHERE key = $1", apns.LIVE_LANES_SETTING_KEY))
    assert "atelier" not in (raw_store_sw.get("lanes") or {}), f"sweep 清理超时曲绘后 atelier 通道必须清掉：{raw_store_sw}"

    # 旧单晚到回调不能误关新单
    async with pool.acquire() as conn:
        old_job = await _seed_song_art_job(conn, sealer, title="曲绘 · 旧单", state="done", done=1)
        new_job = await _seed_song_art_job(conn, sealer, title="曲绘 · 新单", state="running", done=0)
    await apns.sync_atelier_job(pool, active=True, job=new_job, work_title="曲绘 · 新单")
    await apns.sync_atelier_job(pool, active=False, job=old_job, work_title="曲绘 · 旧单")
    async with pool.acquire() as conn:
        raw_store = json.loads(await conn.fetchval("SELECT value FROM settings WHERE key = $1", apns.LIVE_LANES_SETTING_KEY))
    assert "atelier" in (raw_store.get("lanes") or {}), f"旧单回调绝不能误关仍在跑的新单：{raw_store}"
    assert raw_store["lanes"]["atelier"]["active_session_id"] == f"atelier-{new_job['id']}"


@pytest.mark.asyncio(loop_scope="session")
async def test_live_state_http_endpoint_and_e2e_success_failure_no_auto_retry(pool, clean, settings, monkeypatch):
    """回归：GET /api/life/push/live-state 对账真源；过期通道由 outbox 自动收岛；全链路画图成功与失败都收岛且失败不自动重交。"""
    fake_nr = FakeNenrin()
    real_nr = nenrin.NenrinClient
    monkeypatch.setattr(server, "NenrinClient", lambda s: real_nr(s, transport=httpx.MockTransport(fake_nr.handler)))

    gw_calls: list[dict] = []
    gw_mode = {"fail": False}

    def gw_handler(req: httpx.Request) -> httpx.Response:
        gw_calls.append({"path": req.url.path})
        if gw_mode["fail"]:
            return httpx.Response(500, text="gateway boom")
        return httpx.Response(200, json={"data": [{"b64_json": base64.b64encode(_png()).decode()}]})

    monkeypatch.setattr(server.state, "llm_transport", httpx.MockTransport(gw_handler), raising=False)
    h = {"Origin": settings.origin}
    with TestClient(server.build_app(settings.model_copy(update={"dev_owner": True})), client=("127.0.0.1", 5000)) as tc:
        # 1. 无运行任务时，即使 settings 里残留了旧的 atelier lane，live-state 接口必须对账清零并返回 active=False
        async with pool.acquire() as conn:
            await apns.sync_live_lane(
                conn, source="atelier", active=True, mode="generating",
                title="曲绘生成中", subtitle="僵尸残留 · 0/1", is_running=True,
                session_kind="atelier", active_session_id="atelier-999999",
            )
        resp = tc.get("/api/life/push/live-state", headers=h)
        assert resp.status_code == 200, resp.text
        data = resp.json()
        assert data["active"] is False and data["winner"] is None, f"0 条 running 任务时 live-state 必须返回 inactive：{data}"

        # 2. 存在运行中任务时，live-state 必须返回 active=True 且为 atelier，客户端绝不误收
        async with pool.acquire() as conn:
            running_job = await _seed_song_art_job(conn, server.state.sealer, title="曲绘 · 正在画", state="running")
        resp2 = tc.get("/api/life/push/live-state", headers=h)
        assert resp2.status_code == 200, resp2.text
        data2 = resp2.json()
        assert data2["active"] is True and data2["winner"]["session_kind"] == "atelier"
        assert data2["winner"]["active_session_id"] == f"atelier-{running_job['id']}"

        # 3. 清理 running_job，开始真状态机全链路验证（使用同事件循环 pool，不跨 TestClient loop）
        async with pool.acquire() as conn:
            await conn.execute("UPDATE atelier_jobs SET state='done', finished_at=now() WHERE id=$1", running_job["id"])
        cfg_resp = tc.post(
            "/api/butler/config",
            json={"api_key": SECRET, "base_url": "https://gw.test/v1", "model_deep": "gpt-4o", "model_fast": "gpt-4o", "model_image": "gpt-image-2.6", "enabled": False},
            headers=h,
        )
        assert cfg_resp.status_code == 200
        app_sealer = server.state.sealer

    st_local = SimpleNamespace(pool=pool, sealer=app_sealer, settings=settings, llm_transport=httpx.MockTransport(gw_handler))

    # 3. 成功全链路：run_job 画完 -> 存图 + 发 ev=end("曲绘已完成") + live-state=inactive
    async with pool.acquire() as conn:
        await apns.register_endpoint(conn, app_sealer, installation_id="iphone-17p", token="9" * 64, token_kind="live_activity", activity_id="act-e2e-ok", environment="sandbox")
        ok_job = await _seed_song_art_job(conn, app_sealer, title="曲绘 · 成功验证", state="running")
    await atelier.run_job(st_local, ok_job)
    async with pool.acquire() as conn:
        ok_row = await conn.fetchrow("SELECT state, done, last_image_id FROM atelier_jobs WHERE id=$1", ok_job["id"])
        assert ok_row["state"] == "done" and ok_row["done"] == 1 and ok_row["last_image_id"] is not None
        ls_ok = await apns.get_authoritative_live_state(conn, sealer=app_sealer)
        assert ls_ok["active"] is False
        deliveries_ok = await _fetch_live_deliveries(conn)
    assert any(d["activity_id"] == "act-e2e-ok" and d["event"] == "end" and d["title"] == "画桌生图完成" for d in deliveries_ok)

    # 4. 失败全链路：网关 500 -> job=failed + 明确错误 + ev=end("曲绘未画成") + live-state=inactive + 绝不自动重交（网关仅被调 1 次）
    gw_calls.clear()
    gw_mode["fail"] = True
    async with pool.acquire() as conn:
        await apns.register_endpoint(conn, app_sealer, installation_id="iphone-17p", token="8" * 64, token_kind="live_activity", activity_id="act-e2e-fail", environment="sandbox")
        fail_job = await _seed_song_art_job(conn, app_sealer, title="曲绘 · 失败验证", state="running")
    await atelier.run_job(st_local, fail_job)
    async with pool.acquire() as conn:
        fail_row = await conn.fetchrow("SELECT state, error FROM atelier_jobs WHERE id=$1", fail_job["id"])
        assert fail_row["state"] == "failed" and bool(fail_row["error"])
        ls_fail = await apns.get_authoritative_live_state(conn, sealer=app_sealer)
        assert ls_fail["active"] is False
        deliveries = await _fetch_live_deliveries(conn)
    assert len(gw_calls) == 1, f"失败后绝不能自动重复提交生图，网关被调用次数={len(gw_calls)}"
    assert any(d["activity_id"] == "act-e2e-fail" and d["event"] == "end" and d["title"] == "生图中断" for d in deliveries)

    # 5. 过期通道由 process_outbox 自动清理发 ev=end
    future = datetime.now(JST) + timedelta(hours=1)
    async with pool.acquire() as conn:
        await apns.register_endpoint(conn, app_sealer, installation_id="iphone-17p", token="7" * 64, token_kind="live_activity", activity_id="act-exp", environment="sandbox")
        await apns.sync_live_lane(
            conn, source="nijika", active=True, mode="working", title="虹夏在整理",
            subtitle="测试过期自动收岛", is_running=True, session_kind="nijika", ttl_seconds=60,
        )
    exp_sent: list[dict] = []
    await apns.process_outbox(
        pool, app_sealer, _apns_settings(), limit=20,
        transport=httpx.MockTransport(lambda req: (exp_sent.append(json.loads(req.content)), httpx.Response(200, headers={"apns-id": "exp-ok"}))[1]),
        now_dt=future,
    )
    assert any((p.get("aps") or {}).get("event") == "end" for p in exp_sent), f"过期通道必须由 outbox 自动发 ev=end：{exp_sent}"


@pytest.mark.asyncio(loop_scope="session")
async def test_review_regressions_readonly_viewer_auth_out_of_order_and_local_island_safety(pool, clean, settings, monkeypatch):
    """定向复验两轮高风险独审阻塞项：
    1. R1-B3：正常收岛后 30s 内手机开启新本地灵动岛，后端绝不误补 ev=end；
    2. R1-N2：乱序迟到的旧 superseded activity_id 绝不能复活反杀新活动；
    3. R2-B1：GET /api/life/push/live-state 的 401/403/只读 sealed Key 零写库与 hk_view 只读事务零 500；
    4. R2-N3：HTTP POST /api/atelier/jobs/{id}/cancel 收岛 & POST /api/life/push/endpoints 返回 live_state。
    """
    from hakoniwa.auth import create_key

    sealer = Sealer("MDEyMzQ1Njc4OWFiY2RlZjAxMjM0NTY3ODlhYmNkZWY=")
    t0 = datetime(2026, 12, 2, 11, 0, 0, tzinfo=JST)

    # 1. R1-B3 + R1-N2
    async with pool.acquire() as conn:
        await apns.register_endpoint(conn, sealer, installation_id="iphone-17p", token="1" * 64, token_kind="live_start", environment="sandbox", now_dt=t0)
        ep1 = await apns.register_endpoint(conn, sealer, installation_id="iphone-17p", token="a" * 64, token_kind="live_activity", activity_id="act-1", environment="sandbox", now_dt=t0)
        ep2 = await apns.register_endpoint(conn, sealer, installation_id="iphone-17p", token="b" * 64, token_kind="live_activity", activity_id="act-2", environment="sandbox", now_dt=t0 + timedelta(seconds=1))
        assert ep1["active"] is True and ep2["active"] is True

        # 乱序迟到的 act-1 重新上报 -> 必须被拒，绝不能复活 act-1 或顶替 act-2
        revive = await apns.register_endpoint(conn, sealer, installation_id="iphone-17p", token="a" * 64, token_kind="live_activity", activity_id="act-1", environment="sandbox", now_dt=t0 + timedelta(seconds=2))
        assert revive["active"] is False and revive.get("rejected") is True
        act2_still_active = await conn.fetchval("SELECT active FROM push_endpoints WHERE id=$1::uuid", ep2["endpoint_id"])
        assert act2_still_active is True

        # 曲绘正常启动并正常发 ev=end 到 act-2
        job = await _seed_song_art_job(conn, sealer, title="曲绘 · 正常结束", state="running")
    await apns.sync_atelier_job(pool, active=True, job=job, work_title="曲绘 · 正常结束", now_dt=t0 + timedelta(seconds=5))
    async with pool.acquire() as conn:
        await conn.execute("UPDATE atelier_jobs SET state='done', done=1, finished_at=now() WHERE id=$1", job["id"])
    await apns.sync_atelier_job(pool, active=False, job=job, work_title="曲绘 · 正常结束", now_dt=t0 + timedelta(seconds=20))

    # 30s 后用户在手机本地新开一个活动 act-local -> 绝不能误发 late-end 把它杀掉！
    async with pool.acquire() as conn:
        await apns.register_endpoint(conn, sealer, installation_id="iphone-17p", token="c" * 64, token_kind="live_activity", activity_id="act-local", environment="sandbox", now_dt=t0 + timedelta(seconds=50))
        local_deliveries = [d for d in await _fetch_live_deliveries(conn) if d["activity_id"] == "act-local"]
    assert local_deliveries == [], f"正常收岛后新开的本地活动绝不能被误补 ev=end：{local_deliveries}"

    # 2. R2-B1：PostgreSQL 只读事务（模拟 hk_view）调用 allow_write=False 零报错且反映真库状态
    async with pool.acquire() as conn:
        # 故意塞一条僵尸 atelier lane（库里已无 running job）
        await apns.sync_live_lane(
            conn, source="atelier", active=True, mode="generating",
            title="曲绘生成中", subtitle="只读对账验证 · 0/1", is_running=True,
            session_kind="atelier", active_session_id="atelier-88888", now_dt=t0 + timedelta(seconds=60),
        )
        async with conn.transaction(readonly=True):
            ro_state = await apns.get_authoritative_live_state(conn, sealer=sealer, now_dt=t0 + timedelta(seconds=65), allow_write=False)
        assert ro_state["active"] is False and ro_state["winner"] is None and ro_state["sampled_at"]

    # 3. HTTP 鉴权边界（401 / 403 / 只读 sealed Key 零写库 / HTTP cancel & endpoints 返回 live_state）
    fake_nr = FakeNenrin()
    real_nr = nenrin.NenrinClient
    monkeypatch.setattr(server, "NenrinClient", lambda s: real_nr(s, transport=httpx.MockTransport(fake_nr.handler)))
    async with pool.acquire() as conn:
        key_read_only = await create_key(conn, "ro-no-sealed", ["read"])
        key_sealed_ro = await create_key(conn, "ro-sealed", ["read", "sealed"])
        key_hibi = await create_key(conn, "hibi-phone", ["read", "write", "sealed"])

    with TestClient(server.build_app(settings.model_copy(update={"dev_owner": False})), client=("127.0.0.1", 5000)) as tc:
        assert tc.get("/api/life/push/live-state").status_code == 401
        assert tc.get("/api/life/push/live-state", headers={"Authorization": f"Bearer {key_read_only}"}).status_code == 403

        # 只读 sealed Key：200 且返回 active=False，且不得改写 settings['apns.live_lanes'] 或入队新推送
        async with pool.acquire() as conn:
            before_raw = await conn.fetchval("SELECT value FROM settings WHERE key=$1", apns.LIVE_LANES_SETTING_KEY)
            before_cnt = await conn.fetchval("SELECT count(*) FROM push_deliveries")
        r_ro = tc.get("/api/life/push/live-state", headers={"Authorization": f"Bearer {key_sealed_ro}"})
        assert r_ro.status_code == 200 and r_ro.json()["active"] is False
        async with pool.acquire() as conn:
            after_raw = await conn.fetchval("SELECT value FROM settings WHERE key=$1", apns.LIVE_LANES_SETTING_KEY)
            after_cnt = await conn.fetchval("SELECT count(*) FROM push_deliveries")
        assert after_raw == before_raw and after_cnt == before_cnt, "只读 sealed Key 绝不能写库或触发推送入队"

        # 完整 hibi Key：POST /api/life/push/endpoints 返回 live_state；HTTP POST /api/atelier/jobs/{id}/cancel 收岛
        async with pool.acquire() as conn:
            cancel_job = await _seed_song_art_job(conn, server.state.sealer, title="曲绘 · HTTP取消", state="running")
        await apns.sync_atelier_job(pool, active=True, job=cancel_job, work_title="曲绘 · HTTP取消")
        r_ep = tc.post(
            "/api/life/push/endpoints",
            json={"installation_id": "iphone-http", "token": "d" * 64, "token_kind": "live_activity", "activity_id": "act-http-1", "environment": "sandbox"},
            headers={"Authorization": f"Bearer {key_hibi}"},
        )
        assert r_ep.status_code == 200 and r_ep.json()["live_state"]["active"] is True
        r_can = tc.post(f"/api/atelier/jobs/{cancel_job['id']}/cancel", headers={"Authorization": f"Bearer {key_hibi}"})
        assert r_can.status_code == 200
        r_ls = tc.get("/api/life/push/live-state", headers={"Authorization": f"Bearer {key_hibi}"})
        assert r_ls.status_code == 200 and r_ls.json()["active"] is False


@pytest.mark.asyncio(loop_scope="session")
async def test_consecutive_queued_job_does_not_prematurely_end_live_activity_and_terminal_titles_match(pool, clean):
    """回归（2026-12-04）：连续生图中第一张完成、第二张仍在 queued 时绝不提前收岛；全部结束后按成功/失败/取消准确标终态。"""
    sealer = Sealer("MDEyMzQ1Njc4OWFiY2RlZjAxMjM0NTY3ODlhYmNkZWY=")
    cfg = _apns_settings()

    async with pool.acquire() as conn:
        await apns.register_endpoint(conn, sealer, installation_id="iphone-17p", token="1" * 64, token_kind="live_start", environment="sandbox")
        await apns.register_endpoint(conn, sealer, installation_id="iphone-17p", token="2" * 64, token_kind="live_activity", activity_id="act-seq-1", environment="sandbox")
        job_1 = await _seed_song_art_job(conn, sealer, title="曲绘 · 连续任务 1", state="running")
        job_2 = await _seed_song_art_job(conn, sealer, title="曲绘 · 连续任务 2", state="queued")

    await apns.sync_atelier_job(pool, active=True, job=job_1, work_title="曲绘 · 连续任务 1")

    # 1. job_1 完成，但 job_2 还在 queued（尚未被 worker 认领成 running）-> 绝不能提前发 ev=end 收岛！
    async with pool.acquire() as conn:
        await conn.execute("UPDATE atelier_jobs SET state='done', done=1, finished_at=now() WHERE id=$1", job_1["id"])
    await apns.sync_atelier_job(pool, active=False, job=job_1, work_title="曲绘 · 连续任务 1")

    sent: list[dict] = []
    await apns.process_outbox(
        pool, sealer, cfg, limit=20,
        transport=httpx.MockTransport(lambda req: (sent.append(json.loads(req.content)), httpx.Response(200, headers={"apns-id": "ok"}))[1]),
    )
    assert not any((p.get("aps") or {}).get("event") == "end" for p in sent), f"还有 queued 任务时绝不提前收岛：{sent}"

    # 2. job_2 随后失败并全部清空 -> 必须收岛且标题为失败态，而不是「曲绘已完成」
    async with pool.acquire() as conn:
        await conn.execute("UPDATE atelier_jobs SET state='failed', finished_at=now(), error='网关忙' WHERE id=$1", job_2["id"])
    sent.clear()
    await apns.sync_atelier_job(
        pool, active=False, job=job_2, work_title="曲绘 · 连续任务 2",
        end_title=atelier._end_title_for_state("failed", job_2["purpose"]),
    )
    await apns.process_outbox(
        pool, sealer, cfg, limit=20,
        transport=httpx.MockTransport(lambda req: (sent.append(json.loads(req.content)), httpx.Response(200, headers={"apns-id": "ok"}))[1]),
    )
    ends = [p for p in sent if (p.get("aps") or {}).get("event") == "end"]
    assert len(ends) == 1
    assert ends[0]["aps"]["content-state"]["title"] == "生图未完成"
    assert atelier._end_title_for_state("canceled", "image.song_art") == "曲绘已取消"
    assert atelier._end_title_for_state("failed", "image.atelier") == "生图未完成"


@pytest.mark.asyncio(loop_scope="session")
async def test_canceled_in_flight_job_that_errors_stays_canceled_without_failure_notify(pool, clean, monkeypatch):
    """P1-2 回归：在途生图被用户取消后，上游网关随后抛错时不得覆盖成「曲绘未画成」或回调曲绘失败错误。"""
    import asyncio
    from hakoniwa import space_wallpaper

    sealer = Sealer("MDEyMzQ1Njc4OWFiY2RlZjAxMjM0NTY3ODlhYmNkZWY=")
    st = SimpleNamespace(pool=pool, sealer=sealer, settings=_apns_settings(), llm_transport=None)
    async with pool.acquire() as conn:
        await conn.execute(
            """INSERT INTO settings(key, value, updated_by) VALUES
               ('llm.enabled', 'true', 'test'),
               ('llm.base_url', 'http://127.0.0.1:9999/v1', 'test'),
               ('llm.api_key', $1, 'test'),
               ('llm.model_image', 'gpt-image-2.6', 'test')
               ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value""",
            sealer.seal(SECRET),
        )
        job = await _seed_song_art_job(conn, sealer, title="曲绘 · 取消后超时", state="running", purpose="image.song_art")

    notified: list[dict] = []
    live_calls: list[dict] = []

    async def fake_gen(**kw):
        async with pool.acquire() as conn:
            await atelier.cancel(conn, job["id"], sealer=sealer)
        raise space_wallpaper.WallpaperError("生图网关超时")

    async def fake_notify(st_arg, j, *, image_id=None, error=""):
        notified.append({"image_id": image_id, "error": error})

    async def fake_live(st_arg, **kw):
        live_calls.append(kw)

    monkeypatch.setattr(space_wallpaper, "generate_image", fake_gen)
    monkeypatch.setattr(atelier, "_notify_song_art", fake_notify)
    monkeypatch.setattr(atelier, "_sync_atelier_live", fake_live)

    await atelier.run_job(st, job)
    async with pool.acquire() as conn:
        row = await conn.fetchrow("SELECT state, error FROM atelier_jobs WHERE id = $1", job["id"])
    assert row["state"] == "canceled" and row["error"] == ""
    assert notified == [], f"已取消任务随后网关报错不得回调曲绘失败：{notified}"
    inactive_calls = [c for c in live_calls if not c.get("active")]
    assert inactive_calls and inactive_calls[-1].get("end_title") == "曲绘已取消"


@pytest.mark.asyncio(loop_scope="session")
async def test_song_art_jobs_do_not_trigger_apns_live_start_or_banner(pool, clean):
    """回归（2026-12-07 降噪）：曲绘（image.song_art / author='song_art'）不触发 APNs 远程灵动岛与 push-to-start 弹窗。"""
    sealer = Sealer("MDEyMzQ1Njc4OWFiY2RlZjAxMjM0NTY3ODlhYmNkZWY=")
    async with pool.acquire() as conn:
        await apns.register_endpoint(conn, sealer, installation_id="iphone-songart", token="1" * 64, token_kind="live_start", environment="sandbox")
        await apns.register_endpoint(conn, sealer, installation_id="iphone-songart", token="2" * 64, token_kind="device", environment="sandbox")
        sa_job = await _seed_song_art_job(conn, sealer, title="曲绘 · glow", state="running", purpose="image.song_art", author="song_art")
        story_job = await _seed_song_art_job(conn, sealer, title="故事 · 十四平米的猫哈欠", state="queued", purpose=atelier.PURPOSE, author="song_art")

    await apns.sync_atelier_job(pool, active=True, job=sa_job, work_title="曲绘 · glow")
    await apns.sync_atelier_job(pool, active=True, job=story_job, work_title="故事 · 十四平米的猫哈欠")

    async with pool.acquire() as conn:
        cnt = await conn.fetchval("SELECT count(*) FROM push_deliveries")
        ls = await apns.get_authoritative_live_state(conn, sealer=sealer)
    assert cnt == 0, f"曲绘任务不得触发任何 APNs 推送或灵动岛弹窗，实际入队={cnt}"
    assert ls["active"] is False



