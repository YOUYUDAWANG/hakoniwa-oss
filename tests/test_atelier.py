"""画桌（2026-11-16，计划 docs/archive/atelier-20261116.md）：版本树、改动摘要、生成排队、图生图和蒙版、期限、钥匙不外露。"""

from __future__ import annotations

import base64
import io
import json
import time

import httpx
import pytest
from PIL import Image
from starlette.testclient import TestClient

from hakoniwa import atelier, nenrin, nijika_drawings, server, space_wallpaper
from hakoniwa.auth import create_key
from hakoniwa.brain import llm

from fakes import FakeNenrin

SECRET = "sk-atelier-SECRET-do-not-leak"


def _png(size: tuple[int, int], color=(30, 120, 200), alpha: bool = False) -> bytes:
    im = Image.new("RGBA" if alpha else "RGB", size, color + ((0,) if alpha else ()))
    buf = io.BytesIO()
    im.save(buf, format="PNG")
    return buf.getvalue()


class _Gateway:
    """假的生图网关：/images/generations 回 JSON b64，/images/edits 收 multipart。可以让它回别的尺寸、报错。"""

    def __init__(self) -> None:
        self.out = _png((48, 32))
        self.seen: list[dict] = []
        self.fail_with: int | None = None
        self.reject_size = False

    def handler(self, req: httpx.Request) -> httpx.Response:
        entry: dict = {"path": req.url.path, "auth_ok": req.headers.get("authorization") == f"Bearer {SECRET}",
                       "ctype": req.headers.get("content-type", "")}
        if entry["ctype"].startswith("application/json"):
            entry["body"] = json.loads(req.content)
        else:
            entry["raw"] = req.content
        self.seen.append(entry)
        if not entry["auth_ok"]:
            return httpx.Response(401, json={"error": "unauthorized"})
        if self.fail_with:
            return httpx.Response(self.fail_with, text=f"upstream broke {SECRET}")
        sent_size = (entry.get("body") or {}).get("size") or (b'name="size"' in entry.get("raw", b""))
        if self.reject_size and sent_size:
            return httpx.Response(400, json={"error": {"message": "bad size"}})
        return httpx.Response(200, json={"data": [{"b64_json": base64.b64encode(self.out).decode()}],
                                         "usage": {"input_tokens": 11, "output_tokens": 1290, "total_tokens": 1301}})


def _wait_job(tc, h, work_id: int, version_id: int, timeout: float = 10.0) -> dict:
    deadline = time.time() + timeout
    while time.time() < deadline:
        work = tc.get(f"/api/atelier/works/{work_id}", headers=h).json()
        v = next(x for x in work["versions"] if x["id"] == version_id)
        if v["job"] and v["job"]["state"] not in ("queued", "running"):
            return v
        time.sleep(0.05)
    raise AssertionError("任务没在期限内结束")


# ---------- 不碰库的部分 ----------

def test_image_items_accepts_one_address_or_a_list():
    """image 同时接受一个地址和一个列表。超过 4 张直接拒绝，不悄悄只留第一张。
    单独一条 https（问号里带逗号）仍是一张，不拆开。"""
    one = "https://gakumas.test/chara/lilja.png"
    assert atelier._image_items(one) == [one]
    assert atelier._image_items("https://gakumas.test/a.png?x=1,2") == ["https://gakumas.test/a.png?x=1,2"]
    assert atelier._image_items(["https://gakumas.test/chara/lilja.png", "/api/atelier/images/3/image", 12]) == [
        "https://gakumas.test/chara/lilja.png", "/api/atelier/images/3/image", 12]
    assert atelier._image_items('["https://gakumas.test/chara/ruka.png", "/api/nijika/drawings/4/image"]') == [
        "https://gakumas.test/chara/ruka.png", "/api/nijika/drawings/4/image"]
    assert atelier._image_items("https://gakumas.test/chara/lilja.png https://gakumas.test/chara/ruka.png") == [
        "https://gakumas.test/chara/lilja.png", "https://gakumas.test/chara/ruka.png"]
    assert len(atelier._image_items([f"https://gakumas.test/chara/n{i}.png" for i in range(1, 5)])) == 4
    with pytest.raises(atelier.AtelierError, match="不会悄悄丢掉") as over:
        atelier._image_items([f"https://gakumas.test/chara/n{i}.png" for i in range(1, 6)])
    assert "最多" in str(over.value)
    assert atelier._image_items(None) == [] and atelier._image_items("") == []
    assert atelier._image_items(["https://gakumas.test/chara/lilja.png"]) == ["https://gakumas.test/chara/lilja.png"]


def test_refs_rules():
    assert atelier.normalize_refs([{"image_id": 1, "role": "base"}, {"image_id": 2, "role": "mask"}]) == [
        {"image_id": 1, "role": "base"}, {"image_id": 2, "role": "mask"}]
    with pytest.raises(atelier.AtelierError, match="先有底图"):
        atelier.normalize_refs([{"image_id": 2, "role": "mask"}])
    with pytest.raises(atelier.AtelierError, match="各最多一张"):
        atelier.normalize_refs([{"image_id": 1, "role": "base"}, {"image_id": 2, "role": "base"}])
    with pytest.raises(atelier.AtelierError, match="最多"):
        atelier.normalize_refs([{"image_id": i, "role": "ref"} for i in range(atelier.MAX_INPUT_IMAGES + 1)])
    with pytest.raises(atelier.AtelierError):
        atelier.normalize_refs([{"image_id": 1, "role": "style"}])


def test_params_rules():
    assert atelier.normalize_params({}) == atelier.DEFAULT_PARAMS
    assert atelier.normalize_params({"n": 3}, {"size": "1024x1024", "quality": "low", "n": 1}) == {"size": "1024x1024", "quality": "low", "n": 3}
    for bad in ({"size": "999x999"}, {"quality": "ultra"}, {"n": 0}, {"n": atelier.MAX_N + 1}, {"n": "x"}):
        with pytest.raises(atelier.AtelierError):
            atelier.normalize_params(bad)


def test_prompt_and_change_summary():
    segs = atelier.normalize_segments({"subject": "窗边看书的女孩", "style": "XilmO 水彩", "avoid": "glossy"})
    assert atelier.compose_prompt(segs) == "窗边看书的女孩\n\nStyle: XilmO 水彩\n\nAvoid: glossy"
    assert atelier.describe_change(None, segs, atelier.DEFAULT_PARAMS, []) == "第一版"
    parent = {"segments": segs, "params": atelier.DEFAULT_PARAMS, "refs": []}
    changed = dict(segs, style="35mm 胶片", scene="示例街区的雨夜", avoid="")
    note = atelier.describe_change(parent, changed, {"size": "1024x1024", "quality": "high", "n": 2}, [{"image_id": 5, "role": "base"}, {"image_id": 6, "role": "mask"}])
    assert "加了场景：示例街区的雨夜" in note and "画风 → 35mm 胶片" in note and "去掉不要" in note
    assert "尺寸 横→方" in note and "涂了要重画的地方" in note and "拿一张图当底" in note
    assert "张数" not in note    # 只改张数不算改了这一版
    assert atelier.describe_change(parent, segs, atelier.DEFAULT_PARAMS, []) == "没改，再画一次"


@pytest.mark.asyncio
async def test_edit_image_sends_multipart_retries_without_size_and_records(monkeypatch):
    gw = _Gateway()
    gw.reject_size = True
    calls = []

    async def fake_record(purpose, model, tin, tout, ok, error):
        calls.append((purpose, model, tin, tout, ok, error))

    monkeypatch.setattr(llm, "record_call", fake_record)
    base, ref, mask = _png((16, 16)), _png((8, 8), (200, 10, 10)), _png((16, 16), alpha=True)
    got = await space_wallpaper.edit_image(base_url="https://gw.test/v1", api_key=SECRET, model="gpt-image-2.6", prompt="换成星星",
                                           images=[(base, "image/png"), (ref, "image/png")], mask=mask, size="1024x1024", quality="low",
                                           transport=httpx.MockTransport(gw.handler))
    assert got.raw == gw.out and got.sent_size == "" and got.usage["output_tokens"] == 1290
    first, second = gw.seen
    assert first["path"] == "/v1/images/edits" and first["ctype"].startswith("multipart/form-data")
    assert first["raw"].count(b'name="image[]"') == 2 and b'name="mask"' in first["raw"] and b'name="size"' in first["raw"]
    assert b'name="size"' not in second["raw"] and b'name="quality"' in second["raw"]
    assert calls == [("image.atelier", "gpt-image-2.6", 11, 1290, True, None)]

    # 只有一张底图时字段叫 image；网关报错记一笔失败，报错里没有钥匙
    gw.reject_size, gw.fail_with = False, 500
    with pytest.raises(space_wallpaper.WallpaperError) as err:
        await space_wallpaper.edit_image(base_url="https://gw.test", api_key=SECRET, model="m", prompt="p",
                                         images=[(base, "image/png")], transport=httpx.MockTransport(gw.handler))
    assert SECRET not in str(err.value) and b'name="image"' in gw.seen[-1]["raw"] and b"image[]" not in gw.seen[-1]["raw"]
    assert calls[-1][4] is False and SECRET not in (calls[-1][5] or "")


@pytest.mark.asyncio(loop_scope="session")
async def test_image_calls_do_not_count_toward_daily_budget(pool, clean):
    """每日 token 阻断门禁已废止：over_budget 始终返回 None，不阻断后台或生图调用。"""
    async with pool.acquire() as conn:
        await conn.execute("INSERT INTO settings(key, value, updated_by) VALUES ($1, '1000', 'test')", llm.BUDGET_KEY)
        await conn.execute("INSERT INTO model_calls(purpose, interactive, model, tokens_in, tokens_out) VALUES ('image.nijika', false, 'gpt-image', 0, 5000)")
        assert await llm.over_budget(conn) is None
        await conn.execute("INSERT INTO model_calls(purpose, interactive, model, tokens_in, tokens_out) VALUES ('mail.extract', false, 'gpt', 0, 900)")
        assert await llm.over_budget(conn) is None


# ---------- 走接口 ----------

def _client(settings, monkeypatch, gw):
    fake = FakeNenrin()
    real = nenrin.NenrinClient
    monkeypatch.setattr(server, "NenrinClient", lambda s: real(s, transport=httpx.MockTransport(fake.handler)))
    monkeypatch.setattr(server.state, "llm_transport", httpx.MockTransport(gw.handler), raising=False)
    return TestClient(server.build_app(settings.model_copy(update={"dev_owner": True})), client=("127.0.0.1", 5000))


def _configure(tc, h):
    saved = tc.post("/api/butler/config", json={"api_key": SECRET, "base_url": "https://gw.test/v1", "model_deep": "gpt-4o",
                                                 "model_fast": "gpt-4o", "model_image": "gpt-image-2.6", "enabled": False}, headers=h)
    assert saved.status_code == 200, saved.text


@pytest.mark.asyncio(loop_scope="session")
async def test_work_versions_generate_branch_and_edit(pool, clean, settings, monkeypatch):
    gw = _Gateway()
    h = {"Origin": settings.origin}
    with _client(settings, monkeypatch, gw) as tc:
        _configure(tc, h)
        made = tc.post("/api/atelier/works", json={"segments": {"subject": "窗边看书的女孩", "style": "XilmO 水彩"},
                                                    "params": {"size": "1024x1024", "quality": "low"}}, headers=h)
        assert made.status_code == 200, made.text
        work = made.json()
        work_id, root = work["work"]["id"], work["version_id"]
        assert work["work"]["title"] == "窗边看书的女孩" and work["versions"][0]["change"] == "第一版"
        assert work["versions"][0]["prompt"] == "窗边看书的女孩\n\nStyle: XilmO 水彩"

        # 草稿还没画过：原地改，不堆空版本
        again = tc.post("/api/atelier/versions", json={"parent_id": root, "segments": {"subject": "窗边看书的女孩", "style": "35mm 胶片"},
                                                        "in_place": True}, headers=h).json()
        assert again["version_id"] == root and len(again["versions"]) == 1
        assert again["versions"][0]["segments"]["style"] == "35mm 胶片"

        # 生成：排队，画两张，尺寸以网关回的为准
        gen = tc.post(f"/api/atelier/versions/{root}/generate", json={"n": 2}, headers=h)
        assert gen.status_code == 200, gen.text
        v = _wait_job(tc, h, work_id, root)
        assert v["job"]["state"] == "done" and v["job"]["done"] == 2 and len(v["images"]) == 2
        assert (v["images"][0]["width"], v["images"][0]["height"]) == (48, 32)
        body = [s for s in gw.seen if s["path"].endswith("/images/generations")][0]["body"]
        assert body["prompt"] == "窗边看书的女孩\n\nStyle: 35mm 胶片" and body["size"] == "1024x1024" and body["quality"] == "low"
        # 画过的版本不再原地改：in_place 也新建一版
        locked = tc.post("/api/atelier/versions", json={"parent_id": root, "segments": {"subject": "窗边看书的女孩"}, "in_place": True}, headers=h).json()
        assert locked["version_id"] != root
        # 画完的同一版可以再排一次（再画），但在排队时不能重复排：上面已画完，这里直接看图
        img = v["images"][0]
        thumb = tc.get(img["thumb_url"], headers=h)
        assert thumb.status_code == 200 and thumb.content[8:12] == b"WEBP"
        assert tc.get(img["url"], headers=h).content == gw.out

        # 从根版本改画风再生成：根下面第二个孩子，分叉
        branch = tc.post("/api/atelier/versions", json={"parent_id": root, "segments": {"subject": "窗边看书的女孩", "style": "Rella 逆光"},
                                                         "generate": True}, headers=h).json()
        bid = branch["version_id"]
        assert branch["job"]["state"] == "queued"
        bv = _wait_job(tc, h, work_id, bid)
        assert bv["parent_id"] == root and bv["change"] == "画风 → Rella 逆光" and bv["job"]["state"] == "done"
        tree = tc.get(f"/api/atelier/works/{work_id}", headers=h).json()
        assert sorted(x["id"] for x in tree["versions"] if x["parent_id"] == root) == sorted([locked["version_id"], bid])
        assert tree["today"] == 3 and tree["work"]["cover_id"] == bv["images"][0]["id"]

        # 上传底图和蒙版：图生图走 /images/edits
        base = tc.post("/api/atelier/images", content=_png((20, 20)), headers=h | {"content-type": "image/png"}).json()
        mask = tc.post("/api/atelier/images", json={"image_base64": base64.b64encode(_png((20, 20), alpha=True)).decode()}, headers=h).json()
        edit = tc.post("/api/atelier/versions", json={"parent_id": bid, "segments": {"subject": "把天空换成黄昏"},
                                                       "refs": [{"image_id": base["id"], "role": "base"}, {"image_id": mask["id"], "role": "mask"}],
                                                       "generate": True}, headers=h).json()
        ev = _wait_job(tc, h, work_id, edit["version_id"])
        assert ev["job"]["state"] == "done", ev["job"]
        assert "涂了要重画的地方" in ev["change"] and "拿一张图当底" in ev["change"]
        sent = [s for s in gw.seen if s["path"].endswith("/images/edits")][-1]["raw"]
        assert b'name="image"' in sent and b'name="mask"' in sent

        # 蒙版和底图不一样大：不调网关，任务失败并说原因
        small_mask = tc.post("/api/atelier/images", content=_png((10, 10), alpha=True), headers=h | {"content-type": "image/png"}).json()
        before = len(gw.seen)
        bad = tc.post("/api/atelier/versions", json={"parent_id": bid, "refs": [{"image_id": base["id"], "role": "base"},
                                                                                  {"image_id": small_mask["id"], "role": "mask"}],
                                                      "generate": True}, headers=h).json()
        bv2 = _wait_job(tc, h, work_id, bad["version_id"])
        assert bv2["job"]["state"] == "failed" and "大小对不上" in bv2["job"]["error"] and len(gw.seen) == before

        # 网关报错：任务失败，原因里没有钥匙
        gw.fail_with = 500
        oops = tc.post("/api/atelier/versions", json={"parent_id": bid, "segments": {"subject": "会失败"}, "generate": True}, headers=h).json()
        ov = _wait_job(tc, h, work_id, oops["version_id"])
        assert ov["job"]["state"] == "failed" and "生图网关返回 500" in ov["job"]["error"] and SECRET not in ov["job"]["error"]

        # 按提示词找得到
        assert [w["id"] for w in tc.get("/api/atelier/works?q=Rella", headers=h).json()["works"]] == [work_id]
        assert tc.get("/api/atelier/works?q=没有的东西", headers=h).json()["works"] == []

        # 挂成壁纸
        hung = tc.post(f"/api/atelier/images/{bv['images'][0]['id']}/mount", headers=h)
        assert hung.status_code == 200 and hung.json()["image_id"] == bv["images"][0]["id"]
        assert tc.get("/api/space/wallpaper/image", headers=h).content == gw.out

    async with pool.acquire() as conn:
        stored = await conn.fetchrow("SELECT segments, change FROM atelier_versions WHERE id = $1", bid)
        title = await conn.fetchval("SELECT title FROM atelier_works WHERE id = $1", work_id)
        audit = await conn.fetchval("SELECT coalesce(string_agg(params::text || result::text, ' '), '') FROM audit_log")
    assert stored["segments"].startswith("enc:") and "Rella" not in stored["segments"] and stored["change"].startswith("enc:")
    assert title.startswith("enc:")
    assert SECRET not in (audit or "")


@pytest.mark.asyncio(loop_scope="session")
async def test_keys_cannot_generate_and_deadlines_and_restart(pool, clean, settings, monkeypatch):
    gw = _Gateway()
    h = {"Origin": settings.origin}
    async with pool.acquire() as conn:
        writer = await create_key(conn, "atelier-writer", ["write"])
        nijika = await create_key(conn, "atelier-nijika", ["nijika"])
    with _client(settings, monkeypatch, gw) as tc:
        _configure(tc, h)
        work = tc.post("/api/atelier/works", json={"segments": {"subject": "雪地小站"}}, headers=h).json()
        root = work["version_id"]
        # 有 write 的钥匙能起草，不能生成（阶段 3 再接确认）
        assert tc.post(f"/api/atelier/versions/{root}/generate", headers={"Authorization": f"Bearer {writer}"}).status_code == 403
        draft = tc.post("/api/atelier/versions", json={"parent_id": root, "segments": {"subject": "雪地小站，夜"}, "generate": True},
                        headers={"Authorization": f"Bearer {writer}"})
        assert draft.status_code == 403
        assert tc.post("/api/atelier/versions", json={"parent_id": root, "segments": {"subject": "雪地小站，夜"}},
                       headers={"Authorization": f"Bearer {writer}"}).status_code == 200
        # 助手的钥匙能看，不能写
        assert tc.get(f"/api/atelier/works/{work['work']['id']}", headers={"Authorization": f"Bearer {nijika}"}).status_code == 200
        assert tc.post("/api/atelier/works", json={}, headers={"Authorization": f"Bearer {nijika}"}).status_code == 403
        assert not gw.seen

    async with pool.acquire() as conn:
        v = await conn.fetchval("SELECT id FROM atelier_versions ORDER BY id LIMIT 1")
        # 过了期限：在画超过 5 分钟、排队超过 30 分钟都算失败
        await conn.execute("""INSERT INTO atelier_jobs (version_id, state, started_at, created_at)
                              VALUES ($1, 'running', now() - interval '6 minutes', now() - interval '6 minutes')""", v)
        await conn.execute("INSERT INTO atelier_jobs (version_id, state, created_at) VALUES ($1, 'queued', now() - interval '31 minutes')", v)
        assert await atelier.sweep(conn) == 2
        errors = [r["error"] for r in await conn.fetch("SELECT error FROM atelier_jobs ORDER BY id")]
        assert "5 分钟" in errors[0] and "30 分钟" in errors[1]
        # 重启：在画的改回排队；排队中的能取消，取消后不能再取消
        job = await conn.fetchrow("INSERT INTO atelier_jobs (version_id, state, started_at) VALUES ($1, 'running', now()) RETURNING id", v)

    class _St:
        pass

    st = _St()
    st.pool = pool
    monkeypatch.setattr(atelier, "kick", lambda s: None)
    await atelier.startup(st)
    async with pool.acquire() as conn:
        assert await conn.fetchval("SELECT state FROM atelier_jobs WHERE id = $1", job["id"]) == "queued"
        assert (await atelier.cancel(conn, job["id"]))["state"] == "canceled"
        with pytest.raises(atelier.AtelierError):
            await atelier.cancel(conn, job["id"])


@pytest.mark.asyncio(loop_scope="session")
async def test_untitled_work_takes_its_name_from_the_subject(pool, clean):
    from hakoniwa.seal import Sealer, new_key

    sealer = Sealer(new_key())
    async with pool.acquire() as conn:
        made = await atelier.create_work(conn, sealer, segments={}, actor="owner:me")
        assert sealer.open(await conn.fetchval("SELECT title FROM atelier_works WHERE id=$1", made["work_id"])) == "未命名"
        await atelier.save_version(conn, sealer, parent_id=made["version_id"], segments={"subject": "雨夜里撑伞走过示例街区高架桥下的女孩"},
                                   actor="owner:me", in_place=True)
        assert sealer.open(await conn.fetchval("SELECT title FROM atelier_works WHERE id=$1", made["work_id"])) == "雨夜里撑伞走过示例街区高架桥下的女孩"
        # 起过名的不再跟着主体改
        await atelier.save_version(conn, sealer, parent_id=made["version_id"], segments={"subject": "别的"}, actor="owner:me", in_place=True)
        assert sealer.open(await conn.fetchval("SELECT title FROM atelier_works WHERE id=$1", made["work_id"])).startswith("雨夜")


@pytest.mark.asyncio(loop_scope="session")
async def test_worker_stops_when_another_process_reclaims_the_job(pool, clean, monkeypatch):
    """2026-11-16 线上：一单要 1 张画出了 2 张。在画的时候服务重启，新进程把「在画」的改回排队又认领了一次，
    两边各画一张。现在每画一张前核对认领记号（started_at），被别人认领了就停，也不替别人记数。"""
    from hakoniwa.brain import llm as llm_mod
    from hakoniwa.seal import Sealer, new_key

    sealer = Sealer(new_key())
    async with pool.acquire() as conn:
        made = await atelier.create_work(conn, sealer, segments={"subject": "雪地小站"}, params={"n": 2}, actor="owner:me")
        await atelier.enqueue(conn, made["version_id"], actor="owner:me")
        job = await conn.fetchrow("""UPDATE atelier_jobs SET state = 'running', started_at = now() - interval '1 second'
                                     WHERE version_id = $1 RETURNING *""", made["version_id"])

    class Cfg:
        model_image, base_url, api_key = "gpt-image-2.6", "https://gw.test/v1", SECRET

    async def fake_config(conn, sealer):
        return Cfg()

    calls = []

    async def fake_generate(**kw):
        calls.append(kw["prompt"])
        async with pool.acquire() as conn:   # 画到一半：别的进程重启后重新认领
            await conn.execute("UPDATE atelier_jobs SET started_at = now() WHERE id = $1", job["id"])
        return space_wallpaper.ImageCall(raw=_png((32, 24)), sent_size="1536x1024", usage={}, elapsed_ms=10)

    monkeypatch.setattr(llm_mod, "load_config", fake_config)
    monkeypatch.setattr(space_wallpaper, "generate_image", fake_generate)

    class St:
        pass

    st = St()
    st.pool, st.sealer = pool, sealer
    await atelier.run_job(st, job)
    async with pool.acquire() as conn:
        after = await conn.fetchrow("SELECT state, done FROM atelier_jobs WHERE id = $1", job["id"])
    assert calls == ["雪地小站"]                          # 画完第一张发现被别人认领，不画第二张
    assert after["state"] == "running" and after["done"] == 0   # 不替别人记数、不替别人收尾


def test_random_pool_picks_one_option_per_braces():
    import random

    segs = atelier.normalize_segments({"subject": "女孩，{雨天|晴天|雪天}", "style": "{Rella 逆光|}，胶片", "avoid": "glossy"})
    assert atelier.has_pool(segs) and not atelier.has_pool(atelier.normalize_segments({"subject": "{没有竖线}"}))
    seen = set()
    for seed in range(30):
        rolled, picks = atelier.roll_segments(segs, random.Random(seed))
        assert "{" not in rolled["subject"] and "|" not in rolled["style"]
        assert rolled["avoid"] == "glossy" and rolled["style"] in ("Rella 逆光，胶片", "胶片")
        assert [p["segment"] for p in picks] == ["subject", "style"]
        seen.add(rolled["subject"])
    assert seen == {"女孩，雨天", "女孩，晴天", "女孩，雪天"}


@pytest.mark.asyncio(loop_scope="session")
async def test_pool_images_remember_what_they_drew_and_materials_and_results(pool, clean, settings, monkeypatch):
    gw = _Gateway()
    h = {"Origin": settings.origin}
    with _client(settings, monkeypatch, gw) as tc:
        _configure(tc, h)
        work = tc.post("/api/atelier/works", json={"segments": {"subject": "女孩，{雨天|晴天}"}, "params": {"n": 3}}, headers=h).json()
        wid, vid = work["work"]["id"], work["version_id"]
        assert work["versions"][0]["pool"] is True
        assert work["work"]["title"] == "女孩，雨天"          # 起名时随机池取第一个选项，不把 {…|…} 写进名字
        tc.post(f"/api/atelier/versions/{vid}/generate", headers=h)
        v = _wait_job(tc, h, wid, vid)
        assert len(v["images"]) == 3
        prompts = [s["body"]["prompt"] for s in gw.seen if s["path"].endswith("/images/generations")]
        assert all(p in ("女孩，雨天", "女孩，晴天") for p in prompts)                      # 交给网关的是抽完的
        assert [im["picks"][0]["chosen"] for im in v["images"]] == [p.split("，")[1] for p in prompts]

        # 素材：预置的在、删不掉；自己存的能存、能删
        mats = tc.get("/api/atelier/materials", headers=h).json()["materials"]
        assert any(m["id"] == "preset:film" and m["segment"] == "style" for m in mats)
        assert tc.delete("/api/atelier/materials/preset:film", headers=h).status_code == 400
        saved = tc.post("/api/atelier/materials", json={"segment": "scene", "name": "示例街区雨夜", "body": "示例街区高架下的雨夜"}, headers=h).json()
        assert saved["preset"] is False and saved["name"] == "示例街区雨夜"
        assert tc.post(f"/api/atelier/materials/{saved['id']}/used", headers=h).status_code == 200
        assert tc.post("/api/atelier/materials", json={"segment": "nope", "body": "x"}, headers=h).status_code == 400
        assert tc.delete(f"/api/atelier/materials/{saved['id']}", headers=h).status_code == 200

        # 看图页的「画桌」：新的在前，归档的作品不算
        res = tc.get("/api/atelier/results", headers=h).json()["images"]
        assert [r["id"] for r in res] == sorted((im["id"] for im in v["images"]), reverse=True)
        assert res[0]["work_id"] == wid and res[0]["title"]
        tc.patch(f"/api/atelier/works/{wid}", json={"archived": True}, headers=h)
        assert tc.get("/api/atelier/results", headers=h).json()["images"] == []

    async with pool.acquire() as conn:
        row = await conn.fetchrow("SELECT prompt, picks FROM atelier_images ORDER BY id LIMIT 1")
        name = await conn.fetchval("SELECT name FROM atelier_materials LIMIT 1")
    assert row["prompt"].startswith("enc:") and row["picks"].startswith("enc:") and name is None


# ---------- 阶段 3：她的画并进画桌、agent 起草和画、导出导入 ----------

from test_image_model import _mcp_call  # noqa: E402


def _edits(gw):
    return [s for s in gw.seen if s["path"].endswith("/images/edits")]


@pytest.mark.asyncio(loop_scope="session")
async def test_her_drawings_merge_into_atelier_and_she_edits_through_it(pool, clean, settings, monkeypatch):
    """用户 2026-11-16「都按建议」里定了助手的画并进画桌（）。旧画启动时回填，新画顺手并入；
    她用舞台工具 atelier_draw 改一张，等画完拿到能发进对话的 /api/nijika/drawings/<id>/image。"""
    gw = _Gateway()
    h = {"Origin": settings.origin}
    old_png = _png((40, 30), (10, 200, 90))
    async with pool.acquire() as conn:
        nijika = await create_key(conn, "agent-host-15-nijika-atelier", ["nijika"])
    with _client(settings, monkeypatch, gw) as tc:
        _configure(tc, h)
        sealer = server.state.sealer
        async with pool.acquire() as conn:
            old_id = await conn.fetchval(
                """INSERT INTO nijika_drawings (prompt, note, model, size, content_type, image, created_by)
                   VALUES ($1, $2, 'gpt-image-2.6', '1536x1024', 'image/png', $3, 'key:agent_host_15-nijika') RETURNING id""",
                sealer.seal("示例街区的雨夜"), sealer.seal("想换个晚上的壁纸"), old_png)
            assert await atelier.backfill_nijika(conn, sealer) == 1
            assert await atelier.backfill_nijika(conn, sealer) == 0          # 并过的不再并
            linked = await conn.fetchval("SELECT atelier_image_id FROM nijika_drawings WHERE id = $1", old_id)
        works = tc.get("/api/atelier/works", headers=h).json()["works"]
        assert len(works) == 1 and works[0]["author"] == "nijika" and works[0]["title"] == "想换个晚上的壁纸"
        assert tc.get(f"/api/atelier/images/{linked}/image", headers=h).content == old_png

        # 她用舞台工具的 draw 画新的一张：照旧存进她的画，也并进画桌
        st, out = _mcp_call(tc, nijika, "hakoniwa_nijika_stage", {"op": "draw", "prompt": "晴天的天台"})
        assert st == "ok" and out["ok"] is True and out["atelier_image_id"]

        # 她改以前那张：拿它当底图，写改成什么，等画完（统一经 hakoniwa_atelier，不再在 stage 重复暴露）
        st, out = _mcp_call(tc, nijika, "hakoniwa_atelier", {
            "op": "draw", "image": f"/api/nijika/drawings/{old_id}/image", "instruction": "把天空换成黄昏，别的不动", "quality": "low"})
        assert st == "ok" and out["ok"] is True, out
        assert out["job"]["state"] == "done" and len(out["images"]) == 1
        assert out["images"][0]["url"].startswith("/api/nijika/drawings/")
        assert tc.get(out["images"][0]["url"], headers=h).content == gw.out
        sent = _edits(gw)[-1]["raw"]
        assert "把天空换成黄昏".encode() in sent and b'name="quality"' in sent
        tree = tc.get(f"/api/atelier/works/{works[0]['id']}", headers=h).json()
        assert [v["parent_id"] for v in tree["versions"]] == [None, tree["versions"][0]["id"]]   # 改的是那一版下面的新一版

        # 对话里他发的图：拷一份进画桌再改
        async with pool.acquire() as conn:
            await conn.execute("INSERT INTO chat_files (id, name, mime, size, data) VALUES ('chatimg1', $1, 'image/png', 10, $2)",
                               sealer.seal("他发的.png"), sealer.seal_bytes(_png((24, 24), (200, 30, 30))))
        st, out = _mcp_call(tc, nijika, "hakoniwa_atelier", {
            "op": "draw", "image": "/api/chat/files/chatimg1", "instruction": "换成水彩"})
        assert st == "ok" and out["ok"] is True and out["images"]

        # 每天的限额和 draw 共用
        monkeypatch.setattr(nijika_drawings, "DAILY_LIMIT", 3)
        st, out = _mcp_call(tc, nijika, "hakoniwa_atelier", {"op": "draw", "instruction": "再来一张"})
        assert st == "ok" and out["ok"] is False and "超过每天" in out["error"]


class _Web:
    """假的外网：官网立绘（png）、一张 gif、一次跳转、一个网页、一个 403，另有第二个人和编号图。"""

    def __init__(self) -> None:
        self.lilja = _png((30, 40), (220, 220, 240))
        self.ruka = _png((28, 36), (240, 80, 120))
        self.numbered = {i: _png((18, 18), (20 + i * 30, 40, 90)) for i in range(1, 6)}
        buf = io.BytesIO()
        Image.new("RGB", (20, 20), (240, 140, 40)).save(buf, format="GIF")
        self.kiyo_gif = buf.getvalue()
        self.seen: list[httpx.Request] = []

    def handler(self, req: httpx.Request) -> httpx.Response:
        self.seen.append(req)
        path = req.url.path
        if path == "/chara/lilja.png":
            return httpx.Response(200, content=self.lilja, headers={"content-type": "image/png"})
        if path == "/chara/ruka.png":
            return httpx.Response(200, content=self.ruka, headers={"content-type": "image/png"})
        if path == "/chara/kiyo.gif":
            return httpx.Response(200, content=self.kiyo_gif, headers={"content-type": "image/gif"})
        numbered = path.removeprefix("/chara/n").removesuffix(".png")
        if path.startswith("/chara/n") and numbered.isdigit() and int(numbered) in self.numbered:
            return httpx.Response(200, content=self.numbered[int(numbered)], headers={"content-type": "image/png"})
        if path == "/moved":
            return httpx.Response(302, headers={"location": "/chara/lilja.png"})
        if path == "/page.html":
            return httpx.Response(200, text="<html><body>官网</body></html>", headers={"content-type": "text/html"})
        return httpx.Response(403, text="forbidden")


@pytest.mark.asyncio(loop_scope="session")
async def test_she_can_use_web_images_as_base_and_references(pool, clean, settings, monkeypatch):
    """2026-11-16 bug：她从官网找到两人的立绘，画图那边只认画桌、她画过的、对话里发的图，外面的图塞不进去，
    也没法当参考图（只能当底图）。现在 https 地址会下下来存进画桌，tokens.refs 当参考图一起交给网关。"""
    gw, web = _Gateway(), _Web()
    h = {"Origin": settings.origin}
    monkeypatch.setattr(atelier, "_fetch_transport", httpx.MockTransport(web.handler))
    async with pool.acquire() as conn:
        nijika = await create_key(conn, "agent-host-15-nijika-webref", ["nijika"])
        agent = await create_key(conn, "claude-code-webref", ["write", "read"])
    with _client(settings, monkeypatch, gw) as tc:
        _configure(tc, h)
        # 两张官网图当参考图（一张经过跳转，一张是 gif），画一张新的
        st, out = _mcp_call(tc, nijika, "hakoniwa_atelier", {
            "op": "draw", "refs": ["https://gakumas.test/moved", "https://gakumas.test/chara/kiyo.gif"],
            "instruction": "照参考图里两人的长相，画成胶片水彩风，在放学路上推着自行车", "quality": "low"})
        assert st == "ok" and out["ok"] is True, out
        assert out["job"]["state"] == "done" and out["images"][0]["url"].startswith("/api/nijika/drawings/")
        sent = _edits(gw)[-1]["raw"]
        assert sent.count(b'name="image[]"') == 2 and web.lilja in sent      # 两张都交给了网关
        assert b"GIF8" not in sent                                            # gif 转成了 PNG 再交
        assert web.seen[0].headers["referer"] == "https://gakumas.test/"
        work = tc.get(f"/api/atelier/works/{out['work_id']}", headers=h).json()
        assert [r["role"] for r in work["versions"][0]["refs"]] == ["ref", "ref"]

        # 网上的图当底图改；在那一版下面再换参考图时底图留着
        st, out = _mcp_call(tc, nijika, "hakoniwa_atelier", {
            "op": "draw", "image": "https://gakumas.test/chara/lilja.png", "instruction": "换成水彩", "quality": "low"})
        assert st == "ok" and out["ok"] is True, out
        st, out2 = _mcp_call(tc, nijika, "hakoniwa_atelier", {
            "op": "draw", "version_id": out["version_id"], "refs": "https://gakumas.test/chara/kiyo.gif", "quality": "low"})
        assert st == "ok" and out2["ok"] is True, out2
        work = tc.get(f"/api/atelier/works/{out2['work_id']}", headers=h).json()
        assert [r["role"] for r in work["versions"][-1]["refs"]] == ["base", "ref"]

        # 别的 agent 用 hakoniwa_atelier 起草，也能给参考图
        st, drafted = _mcp_call(tc, agent, "hakoniwa_atelier", {"op": "draw", "instruction": "两人合照", "refs": ["https://gakumas.test/chara/lilja.png"]})
        assert st == "ok" and drafted["awaiting"] is True

        # 讲得清楚的拒绝：内网、本机路径、网页、403；都不该建作品
        before = len(tc.get("/api/atelier/works", headers=h).json()["works"])
        for bad, why in (("http://127.0.0.1/a.png", "不能下"), ("http://169.254.169.254/latest/meta-data", "不能下"),
                         ("/tmp/Pictures/lilja.png", "电脑上的文件"), ("https://gakumas.test/page.html", "不是图片"),
                         ("https://gakumas.test/nope.png", "403")):
            st, out = _mcp_call(tc, nijika, "hakoniwa_atelier", {"op": "draw", "refs": [bad], "instruction": "画"})
            assert st == "error" and why in str(out), (bad, out)
        assert len(tc.get("/api/atelier/works", headers=h).json()["works"]) == before


def _image_parts(raw: bytes) -> int:
    """网关 multipart 里真正的图有几段。一张时字段叫 image，多张时叫 image[]。拼成一张的话这里只有 1。"""
    return raw.count(b'name="image[]"') or raw.count(b'name="image"')


@pytest.mark.asyncio(loop_scope="session")
async def test_image_field_sends_one_or_many_references_together(pool, clean, settings, monkeypatch):
    """只放一张时仍当底图（单张 https 不能坏）。一次放 2 到 4 张时全部当参考图，按原顺序一起交给生图。
    列表、JSON 数组字符串、网上的图和站里已有的图混在一起，都不要报「认不出这是哪张图」。超过 4 张整单拒绝。"""
    from hakoniwa import music_song_art

    gw, web = _Gateway(), _Web()
    h = {"Origin": settings.origin}
    monkeypatch.setattr(atelier, "_fetch_transport", httpx.MockTransport(web.handler))
    async with pool.acquire() as conn:
        nijika = await create_key(conn, "agent-host-15-nijika-multiref", ["nijika"])
        agent = await create_key(conn, "claude-code-multiref", ["write", "read"])
    with _client(settings, monkeypatch, gw) as tc:
        _configure(tc, h)

        # 传一张：https 立绘当底图改，字段仍是 image，不是 image[]
        st, out = _mcp_call(tc, nijika, "hakoniwa_atelier", {
            "op": "draw", "image": "https://gakumas.test/chara/lilja.png", "instruction": "换成水彩", "quality": "low"})
        assert st == "ok" and out["ok"] is True, out
        assert "认不出这是哪张图" not in str(out)
        sent = _edits(gw)[-1]["raw"]
        assert _image_parts(sent) == 1 and b'name="image[]"' not in sent and web.lilja in sent
        work = tc.get(f"/api/atelier/works/{out['work_id']}", headers=h).json()
        assert [r["role"] for r in work["versions"][-1]["refs"]] == ["base"]

        # 列表里只放一张，和上面一样
        st, out = _mcp_call(tc, nijika, "hakoniwa_atelier", {
            "op": "draw", "image": ["https://gakumas.test/chara/ruka.png"], "instruction": "只改这一张", "quality": "low"})
        assert st == "ok" and out["ok"] is True, out
        sent = _edits(gw)[-1]["raw"]
        assert b'name="image[]"' not in sent and web.ruka in sent and web.lilja not in sent

        # 两张不同角色：一起当参考图。以前把列表整段当成一个地址，会报「认不出这是哪张图」。
        prompt = "照这两张官方立绘的长相，画她们两人同框，站在放学路上"
        st, out = _mcp_call(tc, nijika, "hakoniwa_atelier", {
            "op": "draw", "image": ["https://gakumas.test/chara/lilja.png", "https://gakumas.test/chara/ruka.png"],
            "instruction": prompt, "quality": "low"})
        assert st == "ok" and out["ok"] is True, out
        assert "认不出这是哪张图" not in str(out)
        assert out["job"]["state"] == "done" and out["images"][0]["url"].startswith("/api/nijika/drawings/")
        sent = _edits(gw)[-1]["raw"]
        assert sent.count(b'name="image[]"') == 2
        assert web.lilja in sent and web.ruka in sent
        assert sent.find(web.lilja) < sent.find(web.ruka)
        assert prompt.encode() in sent
        work = tc.get(f"/api/atelier/works/{out['work_id']}", headers=h).json()
        assert [r["role"] for r in work["versions"][0]["refs"]] == ["ref", "ref"]

        # JSON 数组字符串同样是两张，不要整段认不出
        st, out = _mcp_call(tc, nijika, "hakoniwa_atelier", {
            "op": "draw", "image": '["https://gakumas.test/chara/lilja.png", "https://gakumas.test/chara/ruka.png"]',
            "instruction": prompt, "quality": "low"})
        assert st == "ok" and out["ok"] is True, out
        assert "认不出这是哪张图" not in str(out)
        sent = _edits(gw)[-1]["raw"]
        assert sent.count(b'name="image[]"') == 2 and web.lilja in sent and web.ruka in sent

        # 网上的图、画桌里的图、对话里的图、她画过的图，一次四张一起交出去
        local = _png((22, 18), (10, 200, 40))
        chat_png = _png((16, 16), (10, 20, 200))
        drawn_png = _png((26, 20), (200, 160, 20))
        up = tc.post("/api/atelier/images", content=local, headers=h | {"content-type": "image/png"})
        assert up.status_code == 200, up.text
        sealer = server.state.sealer
        async with pool.acquire() as conn:
            await conn.execute(
                "INSERT INTO chat_files (id, name, mime, size, data) VALUES ('multiref-chat', $1, 'image/png', 10, $2)",
                sealer.seal("他发的.png"), sealer.seal_bytes(chat_png))
            draw_id = await conn.fetchval(
                """INSERT INTO nijika_drawings (prompt, note, model, size, content_type, image, created_by)
                   VALUES ($1, '', 'gpt-image-2.6', '1024x1024', 'image/png', $2, 'key:agent_host_15-nijika') RETURNING id""",
                sealer.seal("她以前画的"), drawn_png)
        st, out = _mcp_call(tc, nijika, "hakoniwa_atelier", {
            "op": "draw",
            "image": [
                "https://gakumas.test/chara/lilja.png",
                f"/api/atelier/images/{up.json()['id']}/image",
                "/api/chat/files/multiref-chat",
                f"/api/nijika/drawings/{draw_id}/image",
            ],
            "instruction": "四张一起", "quality": "low"})
        assert st == "ok" and out["ok"] is True, out
        assert "认不出这是哪张图" not in str(out)
        sent = _edits(gw)[-1]["raw"]
        assert sent.count(b'name="image[]"') == 4
        assert sent.find(web.lilja) < sent.find(local) < sent.find(chat_png) < sent.find(drawn_png)

        # 四张网上的图可以；第五张拒绝，已经下到的也不留下，不建作品
        st, out = _mcp_call(tc, nijika, "hakoniwa_atelier", {
            "op": "draw", "image": [f"https://gakumas.test/chara/n{i}.png" for i in range(1, 5)],
            "instruction": "四个人", "quality": "low"})
        assert st == "ok" and out["ok"] is True, out
        sent = _edits(gw)[-1]["raw"]
        assert sent.count(b'name="image[]"') == 4
        assert all(web.numbered[i] in sent for i in range(1, 5))

        async with pool.acquire() as conn:
            before_images = await conn.fetchval("SELECT count(*) FROM atelier_images")
        before_works = len(tc.get("/api/atelier/works", headers=h).json()["works"])
        st, out = _mcp_call(tc, nijika, "hakoniwa_atelier", {
            "op": "draw", "image": ["https://gakumas.test/chara/lilja.png", "https://gakumas.test/nope.png"],
            "instruction": "第二张下不来"})
        assert st == "error" and "403" in str(out), out
        assert "认不出这是哪张图" not in str(out)
        assert len(tc.get("/api/atelier/works", headers=h).json()["works"]) == before_works
        async with pool.acquire() as conn:
            assert await conn.fetchval("SELECT count(*) FROM atelier_images") == before_images
        st, out = _mcp_call(tc, nijika, "hakoniwa_atelier", {
            "op": "draw", "image": [f"https://gakumas.test/chara/n{i}.png" for i in range(1, 6)], "instruction": "太多了"})
        assert st == "error" and "最多" in str(out) and "不会悄悄丢掉" in str(out), out
        assert len(tc.get("/api/atelier/works", headers=h).json()["works"]) == before_works
        async with pool.acquire() as conn:
            assert await conn.fetchval("SELECT count(*) FROM atelier_images") == before_images

        # 画桌页面一次贴两张地址，再拿它们当参考图生成
        both = tc.post("/api/atelier/images", json={"urls": [
            "https://gakumas.test/chara/lilja.png", "https://gakumas.test/chara/ruka.png"]}, headers=h)
        assert both.status_code == 200, both.text
        saved = both.json()["images"]
        assert len(saved) == 2 and saved[0]["id"] != saved[1]["id"]
        one = tc.post("/api/atelier/images", json={"url": "https://gakumas.test/chara/n1.png"}, headers=h)
        assert one.status_code == 200 and one.json()["id"] and "images" not in one.json()
        too_many = tc.post("/api/atelier/images", json={"urls": [f"https://gakumas.test/chara/n{i}.png" for i in range(1, 6)]}, headers=h)
        assert too_many.status_code == 400 and "不会悄悄丢掉" in too_many.text
        made = tc.post("/api/atelier/works", json={
            "segments": {"subject": prompt}, "params": {"quality": "low", "n": 1},
            "refs": [{"image_id": saved[0]["id"], "role": "ref"}, {"image_id": saved[1]["id"], "role": "ref"}]}, headers=h)
        assert made.status_code == 200, made.text
        body = made.json()
        assert tc.post(f"/api/atelier/versions/{body['version_id']}/generate", headers=h).status_code == 200
        done = _wait_job(tc, h, body["work"]["id"], body["version_id"])
        assert done["job"]["state"] == "done" and done["images"]
        sent = _edits(gw)[-1]["raw"]
        assert sent.count(b'name="image[]"') == 2 and web.lilja in sent and web.ruka in sent

        # 别的 agent 的工具同样接受 image 列表，只起草、不画
        seen = len(gw.seen)
        st, drafted = _mcp_call(tc, agent, "hakoniwa_atelier", {"op": "draw", "instruction": "两人同框", "image": [
            "https://gakumas.test/chara/lilja.png", "https://gakumas.test/chara/ruka.png"]})
        assert st == "ok" and drafted["awaiting"] is True, drafted
        drafted_work = tc.get(f"/api/atelier/works/{drafted['work_id']}", headers=h).json()
        assert [r["role"] for r in drafted_work["versions"][0]["refs"]] == ["ref", "ref"]
        assert len(gw.seen) == seen

        # 曲绘还在同一张画桌上：一次贴两张参考图不把曲绘作品挤掉
        png = _png((24, 18), (180, 40, 90))
        async with pool.acquire() as conn:
            await conn.execute(
                """INSERT INTO music_song_art(song_id, variant, title, prompt, image, content_type, source, status)
                   VALUES ('multiref-star', 'song-auto', '星の夜', $1, $2, 'image/png', 'generated', 'ready')""",
                sealer.seal("SUBJECT: 星空"), png)
            assert await music_song_art.backfill_atelier(conn, sealer) == 1
        listed = tc.get("/api/atelier/works", headers=h).json()["works"]
        song = next(w for w in listed if w["author"] == "song_art")
        assert song["title"] == "曲绘 · 星の夜（这首歌 · 按歌挑）"
        opened = tc.get(f"/api/atelier/works/{song['id']}", headers=h).json()
        assert opened["versions"][0]["refs"] == []
        assert opened["versions"][0]["images"]


@pytest.mark.asyncio(loop_scope="session")
async def test_other_agents_only_draft_and_wait_for_the_owner(pool, clean, settings, monkeypatch):
    gw = _Gateway()
    h = {"Origin": settings.origin}
    async with pool.acquire() as conn:
        agent = await create_key(conn, "claude-code-atelier", ["write", "read"])
        reader = await create_key(conn, "only-read-atelier", ["read"])
    with _client(settings, monkeypatch, gw) as tc:
        _configure(tc, h)
        st, out = _mcp_call(tc, reader, "hakoniwa_atelier", {"op": "draw", "instruction": "不该起草"})
        assert st == "error"
        st, out = _mcp_call(tc, agent, "hakoniwa_atelier", {"op": "draw", "segments": {"subject": "雪地小站"}, "note": "他昨天说想看雪"})
        assert st == "ok" and out["awaiting"] is True and out["job"]["state"] == "awaiting"
        assert not gw.seen                                              # 没点头之前不调网关
        work = tc.get(f"/api/atelier/works/{out['work_id']}", headers=h).json()
        assert work["versions"][0]["job"]["note"] == "他昨天说想看雪"
        assert tc.get("/api/atelier/works", headers=h).json()["works"][0]["awaiting"] == 1
        st, listed = _mcp_call(tc, agent, "hakoniwa_atelier", {"op": "list"})
        assert st == "ok" and listed["works"][0]["id"] == out["work_id"]
        # 钥匙不能替他点头；他点了才画
        assert tc.post(f"/api/atelier/jobs/{out['job']['id']}/approve", headers={"Authorization": f"Bearer {agent}"}).status_code == 403
        assert tc.post(f"/api/atelier/jobs/{out['job']['id']}/approve", headers=h).status_code == 200
        v = _wait_job(tc, h, out["work_id"], out["version_id"])
        assert v["job"]["state"] == "done" and v["images"]
        st, got = _mcp_call(tc, agent, "hakoniwa_atelier", {"op": "get", "work_id": out["work_id"]})
        assert st == "ok" and got["versions"][0]["images"][0]["url"].startswith("/api/atelier/images/")
    async with pool.acquire() as conn:
        vid = await conn.fetchval("SELECT id FROM atelier_versions ORDER BY id LIMIT 1")
        await conn.execute("INSERT INTO atelier_jobs (version_id, state, created_at) VALUES ($1, 'awaiting', now() - interval '8 days')", vid)
        await atelier.sweep(conn)
        assert await conn.fetchval("SELECT state FROM atelier_jobs ORDER BY id DESC LIMIT 1") == "canceled"


@pytest.mark.asyncio(loop_scope="session")
async def test_export_carries_the_prompt_and_import_restores_it(pool, clean, settings, monkeypatch):
    gw = _Gateway()
    h = {"Origin": settings.origin}
    with _client(settings, monkeypatch, gw) as tc:
        _configure(tc, h)
        made = tc.post("/api/atelier/works", json={"title": "雨天花伞街", "segments": {"subject": "撑伞的女孩", "style": "Rella"},
                                                    "params": {"size": "1024x1536", "quality": "medium"}}, headers=h).json()
        tc.post(f"/api/atelier/versions/{made['version_id']}/generate", headers=h)
        img = _wait_job(tc, h, made["work"]["id"], made["version_id"])["images"][0]
        exported = tc.get(f"/api/atelier/images/{img['id']}/export", headers=h)
        assert exported.status_code == 200 and exported.headers["content-type"] == "image/png"
        meta = atelier.read_png_meta(exported.content)
        assert meta["segments"]["subject"] == "撑伞的女孩" and meta["params"]["size"] == "1024x1536" and meta["title"] == "雨天花伞街"
        back = tc.post("/api/atelier/import", content=exported.content, headers=h | {"content-type": "image/png"}).json()
        assert back["restored"] is True and back["work"]["title"] == "雨天花伞街"
        v = back["versions"][0]
        assert v["segments"]["style"] == "Rella" and v["params"]["quality"] == "medium" and len(v["images"]) == 1
        plain = tc.post("/api/atelier/import", content=_png((30, 20)), headers=h | {"content-type": "image/png"}).json()
        assert plain["restored"] is False and plain["versions"][0]["refs"][0]["role"] == "base"


@pytest.mark.asyncio(loop_scope="session")
async def test_queue_draws_several_at_once(pool, clean, monkeypatch):
    """2026-11-16 需求说明：「画画可以并行来画」。原来一次只画一张，五张要排着画；现在同时最多画 PARALLEL 张，
    几个画手不会抢到同一单，多出来的等前面画完再画。"""
    import asyncio

    from hakoniwa.brain import llm as llm_mod
    from hakoniwa.seal import Sealer, new_key

    sealer = Sealer(new_key())
    async with pool.acquire() as conn:
        for i in range(5):
            made = await atelier.create_work(conn, sealer, segments={"subject": f"第{i}张"}, actor="owner:me")
            await atelier.enqueue(conn, made["version_id"], actor="owner:me")

    class Cfg:
        model_image, base_url, api_key = "gpt-image-2.6", "https://gw.test/v1", SECRET

    async def fake_config(conn, sealer):
        return Cfg()

    running = 0
    peak = 0
    drawn: list[str] = []
    gate = asyncio.Event()

    async def fake_generate(**kw):
        nonlocal running, peak
        running += 1
        peak = max(peak, running)
        await gate.wait()
        running -= 1
        drawn.append(kw["prompt"])
        return space_wallpaper.ImageCall(raw=_png((32, 24)), sent_size="1536x1024", usage={}, elapsed_ms=10)

    monkeypatch.setattr(llm_mod, "load_config", fake_config)
    monkeypatch.setattr(space_wallpaper, "generate_image", fake_generate)
    monkeypatch.setattr(atelier, "_worker", {"loop": None, "task": None, "tasks": set()})

    class St:
        pass

    st = St()
    st.pool, st.sealer = pool, sealer
    atelier.kick(st)
    atelier.kick(st)                                   # 多踢一次也不会多出画手
    for _ in range(100):
        await asyncio.sleep(0.01)
    assert running == 3                                # 同时在画三张（原来只有一张）
    async with pool.acquire() as conn:
        assert await conn.fetchval("SELECT count(*) FROM atelier_jobs WHERE state = 'running'") == 3
        assert await conn.fetchval("SELECT count(*) FROM atelier_jobs WHERE state = 'queued'") == 2
    gate.set()
    for _ in range(500):
        async with pool.acquire() as conn:
            if await conn.fetchval("SELECT count(*) FROM atelier_jobs WHERE state = 'done'") == 5:
                break
        await asyncio.sleep(0.01)
    assert peak == 3 and sorted(drawn) == [f"第{i}张" for i in range(5)]   # 五张都画了，每张只画一次
    async with pool.acquire() as conn:
        assert await conn.fetchval("SELECT count(*) FROM atelier_jobs WHERE state = 'done'") == 5
