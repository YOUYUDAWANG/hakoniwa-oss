"""思考层（Hindsight）同步和虹夏的两个工具。Hindsight 用假的：content_hash 就是正文的 sha256，和真的一样。"""

from __future__ import annotations

import hashlib
import json
from datetime import date, datetime, timedelta, timezone
from types import SimpleNamespace

import httpx
import pytest

from hakoniwa import cli, domains, insight, portrait
from hakoniwa.nenrin import NenrinClient
from hakoniwa.seal import Sealer

PREFIX = "/v1/default/banks/hakoniwa"


class FakeHindsight:
    def __init__(self):
        self.docs: dict[str, str] = {}          # document_id → content_hash
        self.texts: dict[str, str] = {}
        self.retained: list[dict] = []
        self.deleted: list[str] = []
        self.models: dict[str, dict] = {}
        self.created: list[dict] = []
        self.refreshed: list[str] = []
        self.recalls: list[dict] = []
        self.operations: list[dict] = []

    def handler(self, req: httpx.Request) -> httpx.Response:
        assert req.url.path.startswith(PREFIX), req.url.path
        path, m = req.url.path[len(PREFIX):], req.method
        if m == "GET" and path == "/operations":
            st = req.url.params.get("status")
            ops = [o for o in self.operations if not st or o.get("status") == st]
            return httpx.Response(200, json={"bank_id": "hakoniwa", "total": len(ops), "operations": ops})
        if m == "GET" and path == "/documents":
            off, lim = int(req.url.params.get("offset", 0)), int(req.url.params.get("limit", 100))
            ids = sorted(self.docs)[off:off + lim]
            return httpx.Response(200, json={"items": [{"id": i, "content_hash": self.docs[i]} for i in ids], "total": len(self.docs)})
        if m == "POST" and path == "/memories":
            body = json.loads(req.content)
            assert body["async"] is True and len(body["items"]) <= 20
            for it in body["items"]:
                self.retained.append(it)
                self.docs[it["document_id"]] = hashlib.sha256(it["content"].encode()).hexdigest()
                self.texts[it["document_id"]] = it["content"]
            return httpx.Response(200, json={"operation_id": "op", "items_count": len(body["items"])})
        if m == "DELETE" and path.startswith("/documents/"):
            did = path[len("/documents/"):]
            self.deleted.append(did)
            self.docs.pop(did, None)
            return httpx.Response(200, json={"success": True})
        if m == "GET" and path == "/mental-models":
            return httpx.Response(200, json={"items": list(self.models.values())})
        if m == "POST" and path == "/mental-models":
            body = json.loads(req.content)
            self.created.append(body)
            self.models[body["id"]] = {"id": body["id"], "name": body["name"], "source_query": body["source_query"], "content": "", "is_stale": False}
            return httpx.Response(200, json={"mental_model_id": body["id"], "operation_id": "op"})
        if m == "POST" and path.endswith("/refresh"):
            self.refreshed.append(path.split("/")[2])
            return httpx.Response(200, json={"operation_id": "op", "status": "queued"})
        if m == "GET" and path.startswith("/mental-models/"):
            return httpx.Response(200, json=self.models[path.split("/")[2]])
        if m == "POST" and path == "/memories/recall":
            self.recalls.append(json.loads(req.content))
            return httpx.Response(200, json={"results": [
                {"type": "observation", "text": "用户常用造工具代替用工具", "document_id": None},
                {"type": "world", "text": "用户和华维用緑華包装开 eBay 企业账户", "occurred_start": "2026-11-02T00:00:00+09:00", "document_id": "event:3"},
            ]})
        return httpx.Response(404, json={"detail": f"{m} {path}"})


FACTS = [
    {"id": 1, "project": "Mercari补货与经营系统", "category": "decision", "text": "补货后全自动重新上架", "evidence_date": "2026-11-01"},
    {"id": 2, "project": "Mercari补货与经营系统", "category": "failure", "text": "某次部署失败", "evidence_date": "2026-11-01"},
    {"id": 3, "project": "用户画像与偏好", "category": "background", "text": "用户在日本生活约六年", "evidence_date": "2026-10-31"},
]


def nenrin_client(settings, facts=FACTS) -> NenrinClient:
    def handler(req: httpx.Request) -> httpx.Response:
        assert req.url.path == "/v1/changes"
        offset = int(req.url.params.get("after") or 0)
        page = facts[offset:offset+500]
        return httpx.Response(200, json={"changes":[{"kind":"created","fact":f} for f in page], "next":str(offset+len(page)), "more":offset+len(page)<len(facts)})
    return NenrinClient(settings, transport=httpx.MockTransport(handler))


@pytest.fixture
def on(settings):
    return settings.model_copy(update={"insight_url": "http://hs.test"})


@pytest.mark.asyncio(loop_scope="session")
async def test_sync_sends_decrypted_records_once_and_follows_edits_and_deletes(pool, clean, settings, on):
    """封存的正文解开后进思考层；没变的不重存（每篇都要调模型），改了的重存，删了的删掉；不是人生同步进来的文档不碰。"""
    sealer = Sealer(settings.seal_key.get_secret_value())
    async with pool.acquire() as c:
        g = await domains.create(c, domains.get_collection("goals"), {"title": "修士论文", "area": "学习", "status": "进行中"}, sealer, "owner:me", "web")
        p = await domains.create(c, domains.get_collection("people"), {"name": "华维", "relation": "合伙人", "note": "一起做代行"}, sealer, "owner:me", "web")
        await domains.create(c, domains.get_collection("promises"), {"person_id": p["id"], "direction": "对方答应的", "what": "寄住民票"}, sealer, "owner:me", "web")
        j = await domains.create(c, domains.get_collection("journal"), {"on_date": "2026-11-07", "mood": 2, "body": "又在造工具，论文没动"}, sealer, "owner:me", "web")
        assert (await c.fetchval("SELECT body FROM journal WHERE id=$1", j["id"])).startswith("enc:v1:")   # 库里是密文
    fake = FakeHindsight()
    fake.docs["manual-note"] = "x"   # 别人手动存进去的
    tr = httpx.MockTransport(fake.handler)
    nen = nenrin_client(settings)

    r = await insight.sync(pool, nen, sealer, on, transport=tr)
    assert r["ok"] and r["submitted"] == r["changed"] == r["total"]
    ids = {it["document_id"] for it in fake.retained}
    assert ids == {f"goal:{g['id']}", f"person:{p['id']}", "promise:1", f"journal:{j['id']}", "nenrin:1", "nenrin:3"}   # 别的项目只收决定
    assert "又在造工具，论文没动" in fake.texts[f"journal:{j['id']}"] and "心情 2/5" in fake.texts[f"journal:{j['id']}"]
    assert "一起做代行" in fake.texts[f"person:{p['id']}"]
    assert fake.texts["promise:1"].startswith("华维答应我的事：寄住民票")
    assert all(it["timestamp"] and it["tags"] for it in fake.retained)

    fake.retained.clear()
    r = await insight.sync(pool, nen, sealer, on, transport=tr)
    assert r["changed"] == 0 and fake.retained == [] and fake.deleted == []

    async with pool.acquire() as c:
        await domains.update(c, domains.get_collection("journal"), j["id"], {"body": "今天先写了论文一页"}, sealer, actor="test")
        await c.execute("DELETE FROM promises")
    r = await insight.sync(pool, nen, sealer, on, transport=tr)
    assert [it["document_id"] for it in fake.retained] == [f"journal:{j['id']}"]
    assert "今天先写了论文一页" in fake.texts[f"journal:{j['id']}"]
    assert fake.deleted == ["promise:1"] and "manual-note" in fake.docs


@pytest.mark.asyncio(loop_scope="session")
async def test_sync_caps_each_round_and_dry_run_sends_nothing(pool, clean, settings, on):
    sealer = Sealer(settings.seal_key.get_secret_value())
    fake = FakeHindsight()
    tr = httpx.MockTransport(fake.handler)
    nen = nenrin_client(settings)
    r = await insight.sync(pool, nen, sealer, on, dry_run=True, transport=tr)
    assert r["changed"] == 2 and r["submitted"] == 0 and fake.retained == []
    r = await insight.sync(pool, nen, sealer, on, limit=1, transport=tr)
    assert r["submitted"] == 1 and r["left"] == 1
    r = await insight.sync(pool, nen, sealer, on, limit=1, transport=tr)
    assert r["submitted"] == 1 and r["left"] == 0


@pytest.mark.asyncio(loop_scope="session")
async def test_only_one_sync_runs_at_a_time(pool, clean, settings, on):
    """定时器和手动同时跑时，后来的直接跳过，不把同一批再存一遍。"""
    fake = FakeHindsight()
    async with pool.acquire() as c:
        assert await c.fetchval("SELECT pg_try_advisory_lock(hashtext('alife.insight.sync'))")
        try:
            r = await insight.sync(pool, nenrin_client(settings), Sealer(settings.seal_key.get_secret_value()), on, transport=httpx.MockTransport(fake.handler))
        finally:
            await c.execute("SELECT pg_advisory_unlock(hashtext('alife.insight.sync'))")
    assert r == {"ok": True, "skipped": "另一轮同步正在跑"} and fake.retained == []


@pytest.mark.asyncio(loop_scope="session")
async def test_sync_is_off_without_url(pool, settings):
    r = await insight.sync(pool, nenrin_client(settings), Sealer(settings.seal_key.get_secret_value()), settings)
    assert r == {"ok": False, "error": "没配 HAKONIWA_INSIGHT_URL，思考层没开"}


def test_mail_addresses_of_others_are_reduced_to_domain():
    assert insight._mask_mail("fayeliu@example.com 发来合同") == "（outlook.com 的邮箱） 发来合同"


async def test_models_are_created_once_and_stale_ones_rewritten_at_most_every_7d(settings, on):
    fake = FakeHindsight()
    now = datetime(2026, 11, 8, 3, 0, tzinfo=timezone.utc)
    fake.models = {
        "mainline": {"id": "mainline", "name": "人生主线", "is_stale": True, "last_refreshed_at": (now - timedelta(days=8)).isoformat()},
        "patterns": {"id": "patterns", "name": "反复出现的模式", "is_stale": True, "last_refreshed_at": (now - timedelta(hours=1)).isoformat()},
        "people": {"id": "people", "name": "重要的人", "is_stale": False, "last_refreshed_at": (now - timedelta(days=10)).isoformat()},
    }
    tr = httpx.MockTransport(fake.handler)
    r = await insight.ensure_models(on, now=now, transport=tr)
    assert sorted(r["created"]) == ["brief", "crosslinks", "desire", "gaps", "shaping"] and r["refreshed"] == ["mainline"]   # desire、brief：2026-11-10 加的；crosslinks：2026-12-06 加的
    assert {b["id"]: b["max_tokens"] for b in fake.created}["brief"] == insight.BRIEF_MAX_TOKENS       # 速写是短的
    assert all(b["max_tokens"] == insight.MODEL_MAX_TOKENS for b in fake.created if b["id"] != "brief")
    assert (await insight.ensure_models(on, refresh=False, transport=tr))["created"] == []


@pytest.mark.asyncio(loop_scope='session')
async def test_change_feed_reads_all_pages_and_only_deletes_explicit_closed(pool,clean,settings,on):
    facts=[{**FACTS[0], 'id':i, 'text':f'有效事实{i}'} for i in range(1,1202)]
    calls=[]
    events=[{'kind':'created','fact':f} for f in facts]+[{'kind':'closed','fact':facts[0]}]
    def handler(req):
        assert req.url.path=='/v1/changes'
        offset=int(req.url.params.get('after') or 0);calls.append(offset)
        page=events[offset:offset+500]
        return httpx.Response(200,json={'changes':page,'next':str(offset+len(page)),'more':offset+len(page)<len(events)})
    nen=NenrinClient(settings,transport=httpx.MockTransport(handler))
    fake=FakeHindsight()
    fake.docs={'nenrin:1':'old','nenrin:2':'old','nenrin:9999':'not visible'}
    r=await insight.sync(pool,nen,Sealer(settings.seal_key.get_secret_value()),on,limit=2000,transport=httpx.MockTransport(fake.handler))
    assert calls==[0,500,1000] and r['total']==1200
    assert fake.deleted==['nenrin:1'] and 'nenrin:9999' in fake.docs
    assert 'nenrin:2' in fake.docs and 'nenrin:1201' in fake.docs
    await nen.aclose()

@pytest.mark.asyncio(loop_scope='session')
async def test_incomplete_change_feed_causes_no_remote_mutation(pool,clean,settings,on):
    requests=[]
    def handler(req):
        requests.append(req)
        if len(requests)>1:return httpx.Response(503,json={'error':'offline'})
        return httpx.Response(200,json={'changes':[{'kind':'closed','fact':FACTS[0]}],'more':True,'next':'500'})
    nen=NenrinClient(settings,transport=httpx.MockTransport(handler));fake=FakeHindsight();fake.docs={'nenrin:1':'old'}
    from hakoniwa.nenrin import NenrinError
    with pytest.raises(NenrinError):
        await insight.sync(pool,nen,Sealer(settings.seal_key.get_secret_value()),on,transport=httpx.MockTransport(fake.handler))
    assert not fake.deleted and not fake.retained
    await nen.aclose()


async def test_unstick_cancels_only_background_work_that_stopped_moving(on, settings):
    """回归（2026-11-08，年轮 ref）：Hindsight 重启时正在跑的那轮合成一直停在 processing，后面的合成排了 18 小时，什么都不报。
    超过 30 分钟没有进度的合成、洞察重写要取消；还在动的、存储类的、刚停一会儿的不碰。"""
    now = datetime(2026, 11, 8, 10, 0, tzinfo=timezone.utc)
    ago = lambda **kw: (now - timedelta(**kw)).isoformat()
    ops = [
        {"id": "stuck", "operation_type": "consolidation", "created_at": ago(hours=18), "updated_at": ago(hours=17, minutes=50), "progress": {"at": ago(hours=17, minutes=50)}},
        {"id": "moving", "operation_type": "consolidation", "created_at": ago(hours=18), "updated_at": ago(minutes=1), "progress": {"at": ago(seconds=20)}},
        {"id": "refresh-stuck", "operation_type": "refresh_mental_model", "created_at": ago(hours=2), "updated_at": ago(hours=2)},
        {"id": "retain-old", "operation_type": "batch_retain", "created_at": ago(hours=5), "updated_at": ago(hours=5)},
        {"id": "brief-pause", "operation_type": "consolidation", "created_at": ago(minutes=40), "updated_at": ago(minutes=12)},
    ]
    seen, deleted = [], []

    def handler(req: httpx.Request) -> httpx.Response:
        path = req.url.path.removeprefix("/v1/default/banks/hakoniwa")
        if req.method == "GET" and path == "/operations":
            seen.append(dict(req.url.params))
            return httpx.Response(200, json={"bank_id": "alife", "total": len(ops), "operations": ops})
        if req.method == "DELETE" and path.startswith("/operations/"):
            deleted.append(path.rsplit("/", 1)[1])
            return httpx.Response(200, json={"success": True})
        return httpx.Response(404)

    tr = httpx.MockTransport(handler)
    dry = await insight.unstick(on, now=now, dry_run=True, transport=tr)
    assert [c["id"] for c in dry["cancelled"]] == ["stuck", "refresh-stuck"] and deleted == []
    r = await insight.unstick(on, now=now, transport=tr)
    assert deleted == ["stuck", "refresh-stuck"] and seen[0]["status"] == "processing"
    assert r["cancelled"][0] == {"id": "stuck", "type": "consolidation", "idle_minutes": 17 * 60 + 50}
    assert (await insight.unstick(settings, now=now, transport=tr))["ok"] is False   # 没配地址就不动


@pytest.mark.asyncio(loop_scope="session")
async def test_insight_brief_cache_and_failure_isolation(pool, clean, settings, on, monkeypatch):
    """思考层速写缓存 10 分钟不重复取，未开启或连不上时返回空串。"""
    fake = FakeHindsight()
    real = insight.client
    monkeypatch.setattr(insight, "client", lambda s, transport=None, timeout=60.0: real(s, httpx.MockTransport(fake.handler), timeout))
    insight._brief_cache.clear()
    assert await insight.brief(settings) == ""
    assert await insight.brief(on) == ""
    fake.models["brief"] = {"id": "brief", "content": "第一版"}
    insight._brief_cache.clear()
    t0 = datetime(2026, 11, 10, 1, 0, tzinfo=timezone.utc)
    assert await insight.brief(on, now=t0) == "第一版"
    fake.models["brief"]["content"] = "第二版"
    assert await insight.brief(on, now=t0 + timedelta(minutes=9)) == "第一版"
    assert await insight.brief(on, now=t0 + timedelta(minutes=11)) == "第二版"


@pytest.mark.asyncio(loop_scope="session")
async def test_what_the_user_said_about_her_understanding_flows_into_the_thinking_layer(pool, clean, settings, on):
    """连接（用户 2026-11-10：系统缺连接）：用户确认过的理解、说不对并给了自己说法的，进思考层；没确认的猜测和「别记这个」的不进；
    之后失效或被删的，从思考层拿掉。"""
    sealer = Sealer(settings.seal_key.get_secret_value())
    today = date(2026, 11, 10)
    async with pool.acquire() as c:
        async def put(facet, text, status, correction=""):
            return await c.fetchval("INSERT INTO portrait_items(facet, text, quotes, status, correction, seen_at, created_on, decided_at) VALUES ($1,$2,$3,$4,$5,$6,$6,now()) RETURNING id",
                                    facet, sealer.seal(text), sealer.seal("[]"), status, sealer.seal(correction) if correction else "", today)
        yes = await put("drive", "有人管着时更有干劲", "confirmed")
        no = await put("want", "想当画家", "corrected", "不是想当画家，是想亲手造出美的东西")
        await put("puzzle", "还没问过他的猜测", "proposed")
        await put("intimate", "他不想留的一条", "dropped")
    fake = FakeHindsight()
    tr = httpx.MockTransport(fake.handler)
    nen = nenrin_client(settings)
    await insight.sync(pool, nen, sealer, on, transport=tr)
    mine = {k: v for k, v in fake.texts.items() if k.startswith("portrait:")}
    assert set(mine) == {f"portrait:{yes}", f"portrait:{no}"}
    assert "我确认过" in mine[f"portrait:{yes}"] and "有人管着时更有干劲" in mine[f"portrait:{yes}"]
    assert "我说这不对" in mine[f"portrait:{no}"] and "是想亲手造出美的东西" in mine[f"portrait:{no}"]
    assert not any("还没问过他的猜测" in t or "他不想留的一条" in t for t in fake.texts.values())
    async with pool.acquire() as c:
        await c.execute("UPDATE portrait_items SET status='retired' WHERE id=$1", yes)
    fake.deleted.clear()
    await insight.sync(pool, nen, sealer, on, transport=tr)
    assert fake.deleted == [f"portrait:{yes}"]


@pytest.mark.asyncio(loop_scope="session")
async def test_what_the_thinking_layer_read_becomes_understanding_waiting_for_the_user(pool, clean, settings, on):
    """连接的另一头：常驻洞察里读出来的，变成待用户确认的理解。一天一次；挂满了不调模型；用户否过的告诉模型别再提；把关规则和旧日记那条路一样。"""
    sealer = Sealer(settings.seal_key.get_secret_value())
    today = date(2026, 11, 10)
    async with pool.acquire() as c:
        for d, body in (("2022-05-07", "我想要亲手造出美的东西，无论是理论还是文章还是绘画。"), ("2023-10-05", "我需要获得世俗的承认来满足我的物欲。")):
            await domains.create(c, domains.get_collection("journal"), {"on_date": d, "body": body}, sealer, "owner:me", "web")
        await c.execute("INSERT INTO portrait_items(facet, text, quotes, status, seen_at, created_on) VALUES ('want', $1, $2, 'dropped', $3, $3)",
                        sealer.seal("想出名"), sealer.seal("[]"), today)
    fake = FakeHindsight()
    fake.models["desire"] = {"id": "desire", "name": "真正想要的", "content": "他在 2022-05-07 的日记里写想亲手造出美的东西；2023-10-05 又写需要世俗的承认。"}
    tr = httpx.MockTransport(fake.handler)
    asked: list[str] = []

    async def ask(system, user):
        asked.append(user)
        return json.dumps({"items": [
            {"facet": "want", "text": "想亲手造出美的东西，同时也要世俗的承认", "quotes": [{"date": "2022-05-07", "text": "想亲手造出美的东西"}, {"date": "2023-10-05", "text": "要世俗的承认才能满足物欲"}]},
            {"facet": "want", "text": "想搬去海边", "quotes": [{"date": "2022-05-07", "text": "想住海边"}, {"date": "2021-01-01", "text": "还是想住海边"}]},     # 2021-01-01 没有日记
            {"facet": "state", "text": "最近很忙", "quotes": [{"date": "2022-05-07", "text": "忙"}, {"date": "2023-10-05", "text": "还是忙"}]},                 # 近况不靠旧材料
        ]}, ensure_ascii=False), 900, 120

    r = await insight.propose(pool, sealer, on, ask, today, limit=3, transport=tr)
    # Wave F：放开双篇门禁后，带 2022-05-07 真实日记日期的条目均作为 history 提议交用户确认，近况 state 仍拦截
    assert r["ok"] and r["models"] == 1 and len(r["proposed"]) == 2 and len(r["rejected"]) == 1
    assert "真正想要的" in asked[0] and "他说过不对或别记的" in asked[0] and "想出名" in asked[0]
    async with pool.acquire() as c:
        items = [x for x in await portrait.listing(c, sealer, today) if x["status"] == "proposed"]
        assert any((x["facet"], x["basis"], x["text"]) == ("want", "history", "想亲手造出美的东西，同时也要世俗的承认") for x in items)
    assert (await insight.propose(pool, sealer, on, ask, today, transport=tr)).get("skipped") == "今天跑过了" and len(asked) == 1
    async with pool.acquire() as c:   # 挂满了：第二天也不调模型
        for i in range(portrait.HISTORY_OPEN_MAX):
            await c.execute("INSERT INTO portrait_items(facet, text, quotes, status, seen_at, created_on, basis) VALUES ('drive', $1, $2, 'proposed', $3, $3, 'history')",
                            sealer.seal(f"占位 {i}"), sealer.seal("[]"), today)
    assert "没确认" in (await insight.propose(pool, sealer, on, ask, today + timedelta(days=1), transport=tr))["skipped"] and len(asked) == 1
    assert (await insight.propose(pool, sealer, settings, ask, today, transport=tr))["ok"] is False        # 思考层没开


# ---------- 灌不进去的篇目：降级重试与线上修复（2026-11-11 ACT-101） ----------
# 回归：journal:140、141、212 每 30 分钟被重新提交一次，Hindsight 抽取（经网关）对它们一律「no choices」，存不进去，
# content_hash 永远对不上，每轮都「changed」，七份常驻洞察被反复标成 is_stale。

BAN = "禁词"


class BlockingHindsight(FakeHindsight):
    """内容被 block(content) 判中的提交，异步抽取会失败：文档存不进去，操作记成 failed。"""

    def __init__(self, block):
        super().__init__()
        self.block = block
        self.ops: dict[str, str] = {}
        self.refresh_calls: list[str] = []

    def handler(self, req: httpx.Request) -> httpx.Response:
        path, m = req.url.path[len(PREFIX):], req.method
        if m == "POST" and path == "/memories":
            body = json.loads(req.content)
            op = f"op{len(self.ops) + 1}"
            ok = True
            for it in body["items"]:
                self.retained.append(it)
                if self.block(it):
                    ok = False
                    continue
                self.docs[it["document_id"]] = hashlib.sha256(it["content"].encode()).hexdigest()
                self.texts[it["document_id"]] = it["content"]
            self.ops[op] = "completed" if ok else "failed"
            return httpx.Response(200, json={"operation_id": op, "items_count": len(body["items"])})
        if m == "GET" and path.startswith("/documents/") and path != "/documents":
            return httpx.Response(200, json={"id": path.split("/")[2]}) if path.split("/")[2] in self.docs else httpx.Response(404, json={"detail": "not found"})
        if m == "GET" and path.startswith("/operations/"):
            return httpx.Response(200, json={"status": self.ops.get(path.split("/")[2], "unknown")})
        if m == "GET" and path == "/operations":
            return httpx.Response(200, json={"operations": []})
        if m == "POST" and path.endswith("/refresh"):
            mid = path.split("/")[2]
            self.refresh_calls.append(mid)
            self.models[mid]["is_stale"] = False
        return super().handler(req)


async def _diary(pool, sealer, on: str, body: str) -> int:
    async with pool.acquire() as c:
        return (await domains.create(c, domains.get_collection("journal"), {"on_date": on, "body": body}, sealer, "owner:me", "web"))["id"]


T0 = datetime(2026, 11, 10, 12, 0, tzinfo=timezone.utc)


@pytest.mark.asyncio(loop_scope="session")
async def test_a_blocked_diary_steps_down_the_ladder_instead_of_retrying_forever(pool, clean, settings, on):
    sealer = Sealer(settings.seal_key.get_secret_value())
    bad = await _diary(pool, sealer, "2021-03-01", ("平常的开头。" * 120) + BAN + ("后面还有很多。" * 400))      # 禁词在第 700 字：前 1500 字还含它，前 600 字不含
    good = await _diary(pool, sealer, "2021-03-02", "一篇正常的日记。")
    fake = BlockingHindsight(lambda it: BAN in it["content"])
    tr = httpx.MockTransport(fake.handler)
    nen = nenrin_client(settings, facts=[])
    bid = f"journal:{bad}"

    r = await insight.sync(pool, nen, sealer, on, transport=tr, now=T0)                          # 第 1 轮：原文，被拦；正常的那篇照常灌好
    assert r["submitted"] == 2 and f"journal:{good}" in fake.docs and bid not in fake.docs and r["gave_up"] == []
    r = await insight.sync(pool, nen, sealer, on, transport=tr, now=T0 + timedelta(minutes=5))  # 5 分钟后：异步抽取可能还在跑，不当失败，也不重复提交
    assert r["submitted"] == 0 and r["pending"] == [bid] and len(fake.retained) == 2
    r = await insight.sync(pool, nen, sealer, on, transport=tr, now=T0 + timedelta(minutes=25))  # 第 2 轮：前 1500 字，还是被拦
    assert r["retried"] == [bid] and "degraded:head" in fake.retained[-1]["tags"] and len(fake.retained[-1]["content"]) < 1700 and f"journal:{good}" in fake.docs
    r = await insight.sync(pool, nen, sealer, on, transport=tr, now=T0 + timedelta(minutes=50))  # 第 3 轮：前 600 字，进去了
    assert r["retried"] == [bid] and bid in fake.docs and BAN not in fake.texts[bid] and "原文在人生里" in fake.texts[bid]
    n = len(fake.retained)
    r = await insight.sync(pool, nen, sealer, on, transport=tr, now=T0 + timedelta(minutes=75))  # 之后：认降级版本的哈希，不再每轮重提交
    assert r["changed"] == 0 and r["submitted"] == 0 and r["gave_up"] == [] and len(fake.retained) == n
    async with pool.acquire() as c:
        assert list(json.loads(await c.fetchval("SELECT value FROM settings WHERE key=$1", insight.ATTEMPTS_KEY))) == [bid]   # 只记着降级过的这一篇

    async with pool.acquire() as c:   # 原文改了（哈希变了）：重新从头来，先试原文
        await domains.update(c, domains.get_collection("journal"), bad, {"body": "改成了一篇没有那个词的日记。"}, sealer, actor="test")
    r = await insight.sync(pool, nen, sealer, on, transport=tr, now=T0 + timedelta(minutes=100))
    assert r["submitted"] == 1 and "改成了一篇没有那个词的日记" in fake.texts[bid]
    r = await insight.sync(pool, nen, sealer, on, transport=tr, now=T0 + timedelta(minutes=130))
    assert r["changed"] == 0
    async with pool.acquire() as c:   # 灌好原文以后记录清掉
        assert await c.fetchval("SELECT value FROM settings WHERE key=$1", insight.ATTEMPTS_KEY) == "{}"


@pytest.mark.asyncio(loop_scope="session")
async def test_when_even_the_stub_is_refused_it_gives_up_loudly_and_stops_submitting(pool, clean, settings, on):
    sealer = Sealer(settings.seal_key.get_secret_value())
    bad = await _diary(pool, sealer, "2021-03-01", "任何形式都进不去的一篇。" * 200)
    bid = f"journal:{bad}"
    fake = BlockingHindsight(lambda it: it["document_id"] == bid)
    tr = httpx.MockTransport(fake.handler)
    nen = nenrin_client(settings, facts=[])
    levels = []
    for i in range(7):
        r = await insight.sync(pool, nen, sealer, on, transport=tr, now=T0 + timedelta(minutes=30 * i))
        levels.append((r["submitted"], list(r["gave_up"])))
    n_variants = len(insight.variants({"content": "任何形式都进不去的一篇。" * 200, "tags": [], "timestamp": "2021-03-01T12:00:00+09:00", "context": "人生 · 日记"}))
    assert n_variants == 4 and [x[0] for x in levels] == [1, 1, 1, 1, 0, 0, 0]                  # 原文、1500、600、占位各一次，然后不再提交
    assert levels[3][1] == [] and levels[4][1] == [bid] and levels[6][1] == [bid]              # 认输要报出来，不是静默
    assert len(fake.retained) == 4 and "只记下有这么一篇" in fake.retained[-1]["content"]


@pytest.mark.asyncio(loop_scope="session")
async def test_repair_gets_missing_diaries_in_and_brings_every_model_up_to_date(pool, clean, settings, on):
    sealer = Sealer(settings.seal_key.get_secret_value())
    bad = [await _diary(pool, sealer, f"2021-03-0{i}", ("前文。" * 300) + BAN + "后文。" * 100) for i in (1, 2)]
    stubby = await _diary(pool, sealer, "2021-03-05", BAN + "全是。" * 10)       # 短，没有截短版本，直接占位
    fine = await _diary(pool, sealer, "2021-03-04", "平常的一篇。")
    fake = BlockingHindsight(lambda it: BAN in it["content"])
    fresh = (T0 - timedelta(hours=1)).isoformat()
    fake.models = {mid: {"id": mid, "name": name, "is_stale": True, "last_refreshed_at": fresh} for mid, name, _ in insight.MODELS}   # 刚刷新过：普通 ensure_models 12 小时内不会再刷
    fake.docs["journal:999"] = "x"      # 思考层里还留着已经合并掉的日记
    tr = httpx.MockTransport(fake.handler)
    nen = nenrin_client(settings, facts=[])
    sleeps: list[float] = []

    async def no_sleep(s):
        sleeps.append(s)
    out = await insight.repair(pool, nen, sealer, on, transport=tr, sleep=no_sleep, attempt_timeout=10)
    assert out["ok"] and sorted(out["missing"]) == sorted(f"journal:{i}" for i in (*bad, stubby, fine))
    assert out["stored"] == {f"journal:{bad[0]}": "head600", f"journal:{bad[1]}": "head600", f"journal:{stubby}": "stub", f"journal:{fine}": "full"}
    assert out["failed"] == [] and out["removed"] == ["journal:999"] and "journal:999" in fake.deleted
    assert sorted(out["models_stale_before"]) == sorted(m[0] for m in insight.MODELS) and out["models_stale_after"] == [] and out["idle"] is True
    assert sorted(fake.refresh_calls) == sorted(m[0] for m in insight.MODELS), "绕过 12 小时间隔，七份洞察全部重写"
    # 幂等：再跑一次什么都不动
    n, refreshed = len(fake.retained), len(fake.refresh_calls)
    again = await insight.repair(pool, nen, sealer, on, transport=tr, sleep=no_sleep, attempt_timeout=10)
    assert again["missing"] == [] and again["stored"] == {} and len(fake.retained) == n and len(fake.refresh_calls) == refreshed
    # 定时同步也认它们是灌好了的：不再每 30 分钟重提交一遍
    r = await insight.sync(pool, nen, sealer, on, transport=tr, now=T0 + timedelta(hours=1))
    assert r["changed"] == 0 and r["submitted"] == 0
    # 演练模式什么都不动
    fake.docs.pop(f"journal:{fine}")
    dry = await insight.repair(pool, nen, sealer, on, transport=tr, apply=False)
    assert dry["would_repair"] == [f"journal:{fine}"] and f"journal:{fine}" not in fake.docs


@pytest.mark.asyncio
async def test_ensure_models_force_skips_the_twelve_hour_gap(on):
    fake = FakeHindsight()
    now = datetime(2026, 11, 8, 3, 0, tzinfo=timezone.utc)
    fake.models = {mid: {"id": mid, "name": n, "is_stale": True, "last_refreshed_at": (now - timedelta(hours=1)).isoformat()} for mid, n, _ in insight.MODELS}
    tr = httpx.MockTransport(fake.handler)
    assert (await insight.ensure_models(on, now=now, transport=tr))["refreshed"] == []
    assert sorted((await insight.ensure_models(on, now=now, force=True, transport=tr))["refreshed"]) == sorted(m[0] for m in insight.MODELS)


@pytest.mark.asyncio(loop_scope="session")
async def test_repair_waits_for_the_timer_sync_instead_of_racing_it(pool, clean, settings, on):
    sealer = Sealer(settings.seal_key.get_secret_value())
    fake = BlockingHindsight(lambda it: False)
    async with pool.acquire() as other:
        assert await other.fetchval("SELECT pg_try_advisory_lock(hashtext('alife.insight.sync'))")
        try:
            out = await insight.repair(pool, nenrin_client(settings, facts=[]), sealer, on, transport=httpx.MockTransport(fake.handler))
        finally:
            await other.execute("SELECT pg_advisory_unlock(hashtext('alife.insight.sync'))")
    assert out["ok"] is False and "定时同步正在跑" in out["error"] and fake.retained == []


@pytest.mark.asyncio(loop_scope="session")
async def test_sync_ingests_both_hakoniwa_and_legacy_alife_nenrin_projects(pool, clean, settings, on):
    """年轮项目「箱庭」与旧名「人生」的非决定事实（如 constraint / background / failure / next）同等同步进思考层。"""
    assert "箱庭" in insight.NENRIN_PROJECTS and "人生" in insight.NENRIN_PROJECTS
    sealer = Sealer(settings.seal_key.get_secret_value())
    fake = FakeHindsight()
    facts = [
        {"id": 101, "project": "箱庭", "category": "constraint", "text": "箱庭通行密钥 rp_id 保持不断连", "evidence_date": "2026-11-11"},
        {"id": 102, "project": "人生", "category": "background", "text": "旧项目名下的历史背景事实", "evidence_date": "2026-11-08"},
        {"id": 103, "project": "Mercari补货与经营系统", "category": "constraint", "text": "其他项目的非决定事实不进", "evidence_date": "2026-11-11"},
    ]
    r = await insight.sync(pool, nenrin_client(settings, facts=facts), sealer, on, transport=httpx.MockTransport(fake.handler))
    assert r["ok"]
    assert {it["document_id"] for it in fake.retained} == {"nenrin:101", "nenrin:102"}


def test_is_upstream_error_separates_systemic_faults_from_content_filters():
    assert insight.is_upstream_error(
        "BadRequestError: Error code: 400 - {'error': {'message': 'unknown provider for model gemini-3.8-flash-high', 'code': 'model_not_found'}}"
    )
    assert insight.is_upstream_error("AuthenticationError: Error code: 401 - invalid_api_key")
    assert insight.is_upstream_error("PermissionDeniedError: Error code: 403 - Forbidden")
    assert insight.is_upstream_error("RateLimitError: Error code: 429 - too many requests")
    assert insight.is_upstream_error("InternalServerError: Error code: 502 - Bad Gateway")
    assert not insight.is_upstream_error("RuntimeError: Fact extraction failed: 1/1 chunks failed: no choices")
    assert not insight.is_upstream_error("BadRequestError: Error code: 400 - content_filter triggered")
    assert not insight.is_upstream_error("")


@pytest.mark.asyncio(loop_scope="session")
async def test_upstream_model_failure_freezes_degradation_ladder_and_recovers_cleanly(pool, clean, settings, on):
    """回归（2026-11-24）：上游模型下线（400 unknown provider / model_not_found）时，绝不把正常记录沿降级阶梯标为 gave_up，
    返回 ok=False；修好上游并出现 completed 后自动恢复，且被波及停在 level=0 的记录以原文重发而非降级成占位。"""
    sealer = Sealer(settings.seal_key.get_secret_value())
    d1 = await _diary(pool, sealer, "2026-11-20", "第一篇正常日记，记录今天的学习与心情。")
    d2 = await _diary(pool, sealer, "2026-11-21", "第二篇正常日记，记录晚上散步。")
    did1, did2 = f"journal:{d1}", f"journal:{d2}"
    nen = nenrin_client(settings, facts=[])

    # 预置 d1 在上一轮刚以 level=0 提交过（模拟故障刚好在上一轮提交后发生）
    docs = await insight.collect(pool, nen, sealer)
    h1 = insight.content_hash(next(d["content"] for d in docs if d["document_id"] == did1))
    before_att = {did1: {"h": h1, "n": 1, "level": 0, "sent": h1, "at": T0.isoformat()}}
    await insight.save_attempts(pool, before_att)

    fake = FakeHindsight()
    err_msg = (
        "RuntimeError: Fact extraction failed: 1/1 chunks failed. First failures: chunk 0: "
        "BadRequestError: Error code: 400 - {'error': {'message': 'unknown provider for model gemini-3.8-flash-high', "
        "'type': 'invalid_request_error', 'code': 'model_not_found', 'param': 'model'}}"
    )
    fake.operations = [
        {
            "id": "op-fail-1",
            "operation_type": "batch_retain",
            "status": "failed",
            "created_at": (T0 + timedelta(minutes=2)).isoformat(),
            "updated_at": (T0 + timedelta(minutes=5)).isoformat(),
            "error_message": err_msg,
        }
    ]
    tr = httpx.MockTransport(fake.handler)

    # 故障刚发生（未满冷却）：不发请求、不推进 insight.attempts、不标 gave_up、返回 ok=False
    r1 = await insight.sync(pool, nen, sealer, on, transport=tr, now=T0 + timedelta(minutes=24))
    assert r1["ok"] is False
    assert "model_not_found" in r1["upstream_error"] and "model_not_found" in r1["error"]
    assert r1["retried"] == [] and r1["gave_up"] == [] and r1["submitted"] == 0
    assert fake.retained == []
    assert await insight.load_attempts(pool) == before_att

    # 超过 20 分钟冷却：仅发 1 篇原文探针，依然不推进 insight.attempts、不标 gave_up、返回 ok=False
    r2 = await insight.sync(pool, nen, sealer, on, transport=tr, now=T0 + timedelta(minutes=30))
    assert r2["ok"] is False
    assert r2["retried"] == [] and r2["gave_up"] == []
    assert len(r2["probed"]) == 1 and r2["submitted"] == 1
    assert "degraded:stub" not in fake.retained[-1]["tags"]
    assert await insight.load_attempts(pool) == before_att

    # 上游修好后出现新的 completed：下一轮解除熔断，d1 重新以原文灌入（不降级成占位），全量恢复 ok=True
    fake.docs.clear()
    fake.retained.clear()
    fake.operations.insert(
        0,
        {
            "id": "op-ok-1",
            "operation_type": "batch_retain",
            "status": "completed",
            "created_at": (T0 + timedelta(minutes=31)).isoformat(),
            "updated_at": (T0 + timedelta(minutes=32)).isoformat(),
            "error_message": None,
        },
    )
    r3 = await insight.sync(pool, nen, sealer, on, transport=tr, now=T0 + timedelta(minutes=60))
    assert r3["ok"] is True
    assert r3["retried"] == [] and r3["gave_up"] == []
    assert {it["document_id"] for it in fake.retained} == {did1, did2}
    assert all("degraded:stub" not in it["tags"] for it in fake.retained)


@pytest.mark.asyncio(loop_scope="session")
async def test_cli_insight_sync_exits_nonzero_and_skips_heartbeat_on_upstream_or_model_failure(
    pool, clean, settings, on, monkeypatch
):
    """cli.insight_sync 在上游模型故障或全部常驻洞察持续失败过时时，不写绿色 insight 心跳并以非零退出。"""
    import argparse

    sealer = Sealer(settings.seal_key.get_secret_value())
    await _diary(pool, sealer, "2026-11-22", "用于 CLI 故障暴露验证的日记。")
    fake = FakeHindsight()
    now = datetime.now(timezone.utc)
    stale_at = (now - timedelta(days=5)).isoformat()
    fake.models = {
        mid: {"id": mid, "name": name, "is_stale": True, "last_refreshed_at": stale_at}
        for mid, name, _ in insight.MODELS
    }

    real_client = insight.client
    tr = httpx.MockTransport(fake.handler)
    monkeypatch.setattr(insight, "client", lambda s, transport=None, timeout=60.0: real_client(s, tr, timeout))
    monkeypatch.setattr(cli, "get_settings", lambda: on)

    async def fake_shared(*_a, **_k):
        return {"errors": []}

    monkeypatch.setattr(portrait, "sync_shared", fake_shared)
    monkeypatch.setattr(insight, "fact_snapshot", lambda _nen: _empty_facts())

    async def _beat():
        async with pool.acquire() as c:
            return await c.fetchval("SELECT value FROM settings WHERE key='heartbeat.insight'")

    args = argparse.Namespace(dry_run=False, limit=10, no_models=False)

    # 场景 1：retain 操作报 model_not_found -> sync 返回 ok=False -> cli 非零退出、不写心跳、并写入 ops_health["insight"]
    fake.operations = [
        {
            "id": "op-retain-fail",
            "operation_type": "batch_retain",
            "status": "failed",
            "updated_at": now.isoformat(),
            "error_message": "BadRequestError: Error code: 400 - {'error': {'message': 'unknown provider for model gemini-3.8-flash-high', 'code': 'model_not_found'}}",
        }
    ]
    with pytest.raises(SystemExit) as exc1:
        await cli.insight_sync(args)
    assert exc1.value.code == 1
    assert await _beat() is None
    assert await insight.load_attempts(pool) == {}
    from hakoniwa import ops_health
    async with pool.acquire() as c:
        oh1 = await ops_health.get(c, "insight")
    assert oh1 is not None and oh1["ok"] is False and oh1["fails"] == 1

    # 场景 2：retain 正常，但 refresh_mental_model 报 model_not_found -> ensure_models 返回 ok=False -> cli 非零退出且不写心跳
    fake.operations = [
        {
            "id": "op-retain-ok",
            "operation_type": "batch_retain",
            "status": "completed",
            "updated_at": now.isoformat(),
            "error_message": None,
        },
        {
            "id": "op-refresh-fail",
            "operation_type": "refresh_mental_model",
            "status": "failed",
            "updated_at": now.isoformat(),
            "error_message": "BadRequestError: Error code: 400 - {'error': {'message': 'unknown provider for model gemini-4-argon-high', 'code': 'model_not_found'}}",
        },
    ]
    with pytest.raises(SystemExit) as exc2:
        await cli.insight_sync(args)
    assert exc2.value.code == 1
    assert await _beat() is None

    # 场景 3：非上游特征的未知错误，但全部 7 份常驻洞察都已过时超过 24 小时且最近刷新失败 -> 依然非零退出且不写心跳
    fake.operations[1] = {
        "id": "op-refresh-fail-generic",
        "operation_type": "refresh_mental_model",
        "status": "failed",
        "updated_at": now.isoformat(),
        "error_message": "RuntimeError: unexpected refresh failure",
    }
    with pytest.raises(SystemExit) as exc3:
        await cli.insight_sync(args)
    assert exc3.value.code == 1
    assert await _beat() is None

    # 场景 4：上游恢复正常（refresh completed 且洞察已刷新）-> 退出码 0 且正常写心跳
    fake.operations[1] = {
        "id": "op-refresh-ok",
        "operation_type": "refresh_mental_model",
        "status": "completed",
        "updated_at": now.isoformat(),
        "error_message": None,
    }
    for m in fake.models.values():
        m["is_stale"] = False
        m["last_refreshed_at"] = now.isoformat()
    await cli.insight_sync(args)
    assert await _beat() is not None
    async with pool.acquire() as c:
        oh_ok = await ops_health.get(c, "insight")
    assert oh_ok is not None and oh_ok["ok"] is True and oh_ok["open"] is False


@pytest.mark.asyncio
async def test_hindsight_runtime_env_sync_and_timeout_detection(tmp_path):
    from hakoniwa.brain.llm import Config
    from hakoniwa.config import Settings

    # Vertex 120s 超时 / http_499 / model_cooldown 必须识别为上游故障，不能当单篇敏感拦截
    assert insight.is_upstream_error("Connection error after 4 attempts: TimeoutError [SSLWantReadError]")
    assert insight.is_upstream_error("[http_499] Post https://aiplatform.googleapis.com/...: context canceled")
    assert insight.is_upstream_error("{'error': {'code': 'model_cooldown', 'message': 'Resource exhausted'}}")

    env_file = tmp_path / "hindsight.env"
    env_file.write_text(
        "# 保留注释\n"
        "HINDSIGHT_API_LLM_PROVIDER=openai\n"
        "HINDSIGHT_API_LLM_BASE_URL=https://gw.test/v1\n"
        "HINDSIGHT_API_LLM_API_KEY=sk-old-secret\n"
        "HINDSIGHT_API_LLM_MODEL=gcp-gemini-3.8-flash\n"
        "HINDSIGHT_API_REFLECT_LLM_MODEL=gemini-4-argon-high\n"
        "HINDSIGHT_API_MENTAL_MODEL_REFRESH_LLM_MODEL=gemini-4-argon-high\n"
        "HINDSIGHT_API_DATABASE_URL=postgresql://hindsight:pw@hindsight-pg:5432/hindsight\n",
        encoding="utf-8",
    )
    cfg = Config("openai", "https://gw.test/v1", "sk-new-secret-9999", "gpt-6.2-sol", "", True)
    s = Settings(insight_url="http://127.0.0.1:8895", insight_bank="alife", insight_env_file=str(env_file))

    before = insight.read_runtime_status(s, cfg)
    assert before["env_managed"] is True and before["in_sync"] is False
    assert "抽取模型" in before["drifted"] and "反思模型" in before["drifted"]
    assert "sk-new-secret" not in json.dumps(before) and "sk-old-secret" not in json.dumps(before)

    restarts: list[bool] = []

    async def fake_restart(*, wait_ready: bool = False):
        restarts.append(wait_ready)
        return True, ""

    res1 = await insight.sync_runtime_config(s, cfg, restart=True, wait_ready=False, restart_fn=fake_restart)
    assert res1["ok"] is True and res1["changed"] is True and res1["restarted"] is True
    assert restarts == [False]
    assert "sk-new-secret" not in json.dumps(res1)

    text = env_file.read_text(encoding="utf-8")
    assert "# 保留注释" in text
    assert "HINDSIGHT_API_DATABASE_URL=postgresql://hindsight:pw@hindsight-pg:5432/hindsight" in text
    assert "HINDSIGHT_API_LLM_MODEL=gpt-6.2-sol" in text
    assert "HINDSIGHT_API_REFLECT_LLM_MODEL=gpt-6.2-sol" in text
    assert "HINDSIGHT_API_MENTAL_MODEL_REFRESH_LLM_MODEL=gpt-6.2-sol" in text
    # 同一网关下保留思考层独立归因 Key，不误覆盖
    assert "HINDSIGHT_API_LLM_API_KEY=sk-old-secret" in text
    assert (env_file.stat().st_mode & 0o777) == 0o600

    # 幂等：再次同步无变动不重启
    res2 = await insight.sync_runtime_config(s, cfg, restart=True, wait_ready=False, restart_fn=fake_restart)
    assert res2["ok"] is True and res2["changed"] is False and res2["restarted"] is False
    assert restarts == [False]

    after = insight.read_runtime_status(s, cfg)
    assert after["in_sync"] is True and after["drifted"] == []

    # 切换新网关时，新网关地址与对应 API Key 一并同步
    cfg2 = Config("openai", "https://gw2.test/v1", "sk-new-secret-9999", "gpt-6.2-sol", "", True)
    res3 = await insight.sync_runtime_config(s, cfg2, restart=True, wait_ready=False, restart_fn=fake_restart)
    assert res3["ok"] is True and res3["changed"] is True
    assert "HINDSIGHT_API_LLM_BASE_URL=https://gw2.test/v1" in env_file.read_text(encoding="utf-8")
    assert "HINDSIGHT_API_LLM_API_KEY=sk-new-secret-9999" in env_file.read_text(encoding="utf-8")


@pytest.mark.asyncio(loop_scope="session")
async def test_butler_config_api_reports_faults_and_syncs_hindsight_env(pool, clean, settings, tmp_path, monkeypatch):
    from starlette.testclient import TestClient
    from hakoniwa import nenrin, ops_health, server
    from fakes import FakeNenrin

    env_file = tmp_path / "hindsight.env"
    env_file.write_text(
        "HINDSIGHT_API_LLM_PROVIDER=openai\n"
        "HINDSIGHT_API_LLM_BASE_URL=https://gw.test/v1\n"
        "HINDSIGHT_API_LLM_API_KEY=sk-old-9988\n"
        "HINDSIGHT_API_LLM_MODEL=gcp-gemini-3.8-flash\n"
        "HINDSIGHT_API_REFLECT_LLM_MODEL=gemini-4-argon-high\n"
        "HINDSIGHT_API_MENTAL_MODEL_REFRESH_LLM_MODEL=gemini-4-argon-high\n",
        encoding="utf-8",
    )
    restarts: list[bool] = []

    async def fake_restart(*, wait_ready: bool, settings, transport=None):
        restarts.append(wait_ready)
        return True, ""

    monkeypatch.setattr(insight, "_restart_hindsight_service", fake_restart)
    fake_nr = FakeNenrin()
    real_nr = nenrin.NenrinClient
    monkeypatch.setattr(server, "NenrinClient", lambda s: real_nr(s, transport=httpx.MockTransport(fake_nr.handler)))

    async with pool.acquire() as conn:
        for _ in range(2):
            await ops_health.record_fail(conn, "insight", "timeout on gcp-gemini-3.8-flash")
            await ops_health.record_fail(conn, "fx", "fx unrelated")
        await conn.execute(
            "INSERT INTO model_calls(purpose, model, interactive, ok, error) VALUES ('mail.extract', 'dead-model', false, false, '400 model_not_found')"
        )

    s = settings.model_copy(update={
        "dev_owner": True,
        "insight_url": "http://127.0.0.1:8895",
        "insight_bank": "alife",
        "insight_env_file": str(env_file),
    })
    h = {"Origin": settings.origin}
    secret = "sk-unified-secret-776655"
    with TestClient(server.build_app(s), client=("127.0.0.1", 5000)) as tc:
        r_save = tc.post("/api/butler/config", json={
            "api_key": secret,
            "base_url": "https://gw.test/v1",
            "model_chat": "gpt-6-sol",
            "model_deep": "gpt-6.2-sol",
            "model_fast": "",
            "model_image": "gpt-image-2.6",
            "enabled": True,
        }, headers=h)
        assert r_save.status_code == 200, r_save.text
        assert secret not in r_save.text and "sk-old-9988" not in r_save.text
        saved = r_save.json()
        assert saved["insight_sync"]["ok"] is True and saved["insight_sync"]["changed"] is True
        assert saved["insight"]["env_managed"] is True and saved["insight"]["in_sync"] is True
        assert restarts == [False]

        r_get = tc.get("/api/butler/config", headers=h)
        assert r_get.status_code == 200, r_get.text
        assert secret not in r_get.text
        got = r_get.json()
        assert [f["key"] for f in got["faults"]] == ["insight"]
        assert got["insight"]["in_sync"] is True
        assert got["insight"]["runtime"]["extract"] == "gpt-6.2-sol"
        assert got["insight"]["runtime"]["reflect"] == "gpt-6.2-sol"
        assert got["recent_failures"] and got["recent_failures"][0]["model"] == "dead-model"


async def _empty_facts():
    return [], set()
