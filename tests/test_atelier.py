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
    assert len(atelier._image_items([f"https://gakumas.test/chara/n{i}.png" for i in range(1, atelier.MAX_INPUT_IMAGES + 1)])) == atelier.MAX_INPUT_IMAGES
    with pytest.raises(atelier.AtelierError, match="不会悄悄丢掉") as over:
        atelier._image_items([f"https://gakumas.test/chara/n{i}.png" for i in range(1, atelier.MAX_INPUT_IMAGES + 2)])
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
    assert atelier.compose_prompt(segs) == "Style: XilmO 水彩\n\n窗边看书的女孩\n\nAvoid: glossy"
    assert atelier.describe_change(None, segs, atelier.DEFAULT_PARAMS, []) == "第一版"
    parent = {"segments": segs, "params": atelier.DEFAULT_PARAMS, "refs": []}
    changed = dict(segs, style="35mm 胶片", scene="下北泽的雨夜", avoid="")
    note = atelier.describe_change(parent, changed, {"size": "1024x1024", "quality": "high", "n": 2}, [{"image_id": 5, "role": "base"}, {"image_id": 6, "role": "mask"}])
    assert "加了场景：下北泽的雨夜" in note and "画风 → 35mm 胶片" in note and "去掉不要" in note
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
        assert work["versions"][0]["prompt"] == "Style: XilmO 水彩\n\n窗边看书的女孩"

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
        assert body["prompt"] == "Style: 35mm 胶片\n\n窗边看书的女孩" and body["size"] == "1024x1024" and body["quality"] == "low"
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
        # 虹夏的钥匙能看，不能写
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
        await atelier.save_version(conn, sealer, parent_id=made["version_id"], segments={"subject": "雨夜里撑伞走过下北泽高架桥下的女孩"},
                                   actor="owner:me", in_place=True)
        assert sealer.open(await conn.fetchval("SELECT title FROM atelier_works WHERE id=$1", made["work_id"])) == "雨夜里撑伞走过下北泽高架桥下的女孩"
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
    assert after["state"] == "running" and after["done"] == 1
    async with pool.acquire() as conn:
        assert await conn.fetchval("SELECT count(*) FROM atelier_images WHERE version_id=$1", job["version_id"]) == 1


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
        saved = tc.post("/api/atelier/materials", json={"segment": "scene", "name": "下北泽雨夜", "body": "下北泽高架下的雨夜"}, headers=h).json()
        assert saved["preset"] is False and saved["name"] == "下北泽雨夜"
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
    """用户 2026-11-16「都按建议」里定了虹夏的画并进画桌（ref）。旧画启动时回填，新画顺手并入；
    她用舞台工具 atelier_draw 改一张，等画完拿到能发进对话的 /api/nijika/drawings/<id>/image。"""
    gw = _Gateway()
    h = {"Origin": settings.origin}
    old_png = _png((40, 30), (10, 200, 90))
    async with pool.acquire() as conn:
        nijika = await create_key(conn, "wsl-nijika-atelier", ["nijika"])
    with _client(settings, monkeypatch, gw) as tc:
        _configure(tc, h)
        sealer = server.state.sealer
        async with pool.acquire() as conn:
            old_id = await conn.fetchval(
                """INSERT INTO nijika_drawings (prompt, note, model, size, content_type, image, created_by)
                   VALUES ($1, $2, 'gpt-image-2.6', '1536x1024', 'image/png', $3, 'key:wsl-nijika') RETURNING id""",
                sealer.seal("下北泽的雨夜"), sealer.seal("想换个晚上的壁纸"), old_png)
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
            chat_png = _png((24, 24), (200, 30, 30))
            await conn.execute("INSERT INTO chat_files (id, name, mime, size, data) VALUES ('chatimg1', $1, 'image/png', $2, $3)",
                               sealer.seal("他发的.png"), len(chat_png), sealer.seal_bytes(chat_png))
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
        self.numbered = {
            i: _png((18, 18), ((20 + i * 13) % 256, (40 + i * 11) % 256, (90 + i * 7) % 256))
            for i in range(1, atelier.MAX_INPUT_IMAGES + 2)
        }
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
        nijika = await create_key(conn, "wsl-nijika-webref", ["nijika"])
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
        nijika = await create_key(conn, "wsl-nijika-multiref", ["nijika"])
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
                "INSERT INTO chat_files (id, name, mime, size, data) VALUES ('multiref-chat', $1, 'image/png', $2, $3)",
                sealer.seal("他发的.png"), len(chat_png), sealer.seal_bytes(chat_png))
            draw_id = await conn.fetchval(
                """INSERT INTO nijika_drawings (prompt, note, model, size, content_type, image, created_by)
                   VALUES ($1, '', 'gpt-image-2.6', '1024x1024', 'image/png', $2, 'key:wsl-nijika') RETURNING id""",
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

        # 多张网上的图（直到上限 16 张）都可以；超过上限整单拒绝，已经下到的也不留下，不建作品
        st, out = _mcp_call(tc, nijika, "hakoniwa_atelier", {
            "op": "draw", "image": [f"https://gakumas.test/chara/n{i}.png" for i in range(1, 10)],
            "instruction": "九个人", "quality": "low"})
        assert st == "ok" and out["ok"] is True, out
        sent = _edits(gw)[-1]["raw"]
        assert sent.count(b'name="image[]"') == 9
        assert all(web.numbered[i] in sent for i in range(1, 10))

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
            "op": "draw", "image": [f"https://gakumas.test/chara/n{i}.png" for i in range(1, atelier.MAX_INPUT_IMAGES + 2)], "instruction": "太多了"})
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
        too_many = tc.post("/api/atelier/images", json={"urls": [f"https://gakumas.test/chara/n{i}.png" for i in range(1, atelier.MAX_INPUT_IMAGES + 2)]}, headers=h)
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
    """2026-11-16 需求：「画画可以并行来画」。原来一次只画一张，五张要排着画；现在同时最多画 PARALLEL 张，
    几个画手不会抢到同一单，多出来的等前面画完再画。"""
    import asyncio

    from hakoniwa.brain import llm as llm_mod
    from hakoniwa.seal import Sealer, new_key

    sealer = Sealer(new_key())
    total_jobs = atelier.PARALLEL + 2
    async with pool.acquire() as conn:
        for i in range(total_jobs):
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
    assert running == atelier.PARALLEL                 # 同时在画 PARALLEL 张
    async with pool.acquire() as conn:
        assert await conn.fetchval("SELECT count(*) FROM atelier_jobs WHERE state = 'running'") == atelier.PARALLEL
        assert await conn.fetchval("SELECT count(*) FROM atelier_jobs WHERE state = 'queued'") == total_jobs - atelier.PARALLEL
    gate.set()
    for _ in range(500):
        async with pool.acquire() as conn:
            if await conn.fetchval("SELECT count(*) FROM atelier_jobs WHERE state = 'done'") == total_jobs:
                break
        await asyncio.sleep(0.01)
    assert peak == atelier.PARALLEL and sorted(drawn) == sorted(f"第{i}张" for i in range(total_jobs))
    async with pool.acquire() as conn:
        assert await conn.fetchval("SELECT count(*) FROM atelier_jobs WHERE state = 'done'") == total_jobs


@pytest.mark.asyncio
async def test_moderation_retries_raw_first_then_strips_artist_names_and_cleans_errors(monkeypatch):
    """2026-11-26 / 2026-12-08：首请求保留画师真名原味，撞上输入审查（400 moderation_blocked）立即去画师真名兜底 1 次，不再空转重试；524 转中文报错。"""
    calls = []

    async def fake_record(purpose, model, tin, tout, ok, error):
        calls.append((purpose, model, ok, error))

    monkeypatch.setattr(llm, "record_call", fake_record)
    png_b64 = base64.b64encode(_png((16, 16))).decode()
    mod_err = {"error": {"code": "moderation_blocked", "message": "Your request was rejected by the safety system."}}
    film_prompt = "海边少女\n\nStyle: 采用 XilmO（@xilmo1）粗糙画纸上有触感的哑光冷暖笔触对比，与 Rella 细腻线条及受光处半透明发丝散射质感"

    # 1) 首次原词直接放行：一字不改保留画师真名
    seen_raw: list[str] = []

    def handler_ok_raw(req: httpx.Request) -> httpx.Response:
        seen_raw.append(json.loads(req.content)["prompt"])
        return httpx.Response(200, json={"data": [{"b64_json": png_b64}]})

    got1 = await space_wallpaper.generate_image(
        base_url="https://gw.test/v1", api_key=SECRET, model="gpt-image-2.6",
        prompt=film_prompt, size="1536x1024", quality="high", transport=httpx.MockTransport(handler_ok_raw),
    )
    assert len(seen_raw) == 1 and "XilmO（@xilmo1）" in seen_raw[0] and "Rella" in seen_raw[0]
    assert got1.sent_prompt == film_prompt and calls[-1][2] is True

    # 2) 首请求撞上输入审查：第 2 次立即剥离在世画师真名与账号并成功出图（含 multipart edit_image，不空耗重试）
    seen_strict: list[bytes] = []

    def handler_strict_artist(req: httpx.Request) -> httpx.Response:
        seen_strict.append(req.content)
        text = req.content.decode("utf-8", errors="ignore")
        if any(name in text for name in ("XilmO", "xilmo1", "Rella")):
            return httpx.Response(400, json=mod_err)
        return httpx.Response(200, json={"data": [{"b64_json": png_b64}]})

    got2 = await space_wallpaper.edit_image(
        base_url="https://gw.test/v1", api_key=SECRET, model="gpt-image-2.6",
        prompt="Rella 风格：逆光海边少女，XilmO (@xilmo1) 哑光笔触", images=[(_png((16, 16)), "image/png")],
        size="1536x1024", quality="high", transport=httpx.MockTransport(handler_strict_artist),
    )
    assert len(seen_strict) == 2
    assert "Rella" not in got2.sent_prompt and "XilmO" not in got2.sent_prompt and "xilmo1" not in got2.sent_prompt
    assert calls[-1][2] is True

    # 3) 524 或无画师名拦截时输出干净中文，保留原来的错误说明覆盖。
    with pytest.raises(space_wallpaper.WallpaperError) as e_524:
        await space_wallpaper.generate_image(
            base_url="https://gw.test/v1", api_key=SECRET, model="gpt-image-2.6",
            prompt="普通风景", size="1536x1024",
            transport=httpx.MockTransport(lambda _r: httpx.Response(524, text="<!DOCTYPE html><html>timeout</html>")),
        )
    assert "524（上游响应超时）" in str(e_524.value) and "DOCTYPE" not in str(e_524.value)

    no_artist_seen = 0

    def handler_always_mod(_req: httpx.Request) -> httpx.Response:
        nonlocal no_artist_seen
        no_artist_seen += 1
        return httpx.Response(400, json=mod_err)

    with pytest.raises(space_wallpaper.WallpaperError) as e_mod:
        await space_wallpaper.generate_image(
            base_url="https://gw.test/v1", api_key=SECRET, model="gpt-image-2.6",
            prompt="普通风景", size="1536x1024", transport=httpx.MockTransport(handler_always_mod),
        )
    assert no_artist_seen == 1   # 本来就不含画师真名，被拦直接报错不再无谓重试
    assert "安全策略拦截" in str(e_mod.value) and "safety system" not in str(e_mod.value)

    # 4) 不含在世画师名但含「女子中学 / 中学生」等低学段字眼触发误拦时，自动脱敏为学园词重试一次救回
    campus_seen: list[str] = []

    def handler_strict_campus(req: httpx.Request) -> httpx.Response:
        p = json.loads(req.content)["prompt"]
        campus_seen.append(p)
        if "女子中学" in p or "中学生" in p:
            return httpx.Response(400, json=mod_err)
        return httpx.Response(200, json={"data": [{"b64_json": png_b64}]})

    got_campus = await space_wallpaper.generate_image(
        base_url="https://gw.test/v1", api_key=SECRET, model="gpt-image-2.6",
        prompt="午后的私立藤崎女子中学生徒会室，棚橋鈴音穿校服微笑", size="1536x1024",
        quality="medium", transport=httpx.MockTransport(handler_strict_campus),
    )
    assert len(campus_seen) == 2
    assert "女子中学" in campus_seen[0] and "女子学园" in got_campus.sent_prompt


def test_flipped_orientation_is_detected_for_redraw():
    """回归（2026-11-28）：要 1536x1024 的曲绘，网关回了 992x1586 的竖图，电脑上铺不满；横竖反了要重画。"""
    def png(w, h):
        buf = io.BytesIO()
        Image.new("RGB", (w, h), (90, 90, 90)).save(buf, format="PNG")
        return buf.getvalue()

    assert atelier._flipped("1536x1024", png(992, 1586)) is True
    assert atelier._flipped("1536x1024", png(1254, 1254)) is True
    assert atelier._flipped("1536x1024", png(8, 8)) is False
    assert atelier._flipped("1536x1024", png(1586, 992)) is False
    assert atelier._flipped("1024x1536", png(1586, 992)) is True
    assert atelier._flipped("1024x1024", png(992, 1586)) is False
    assert atelier._flipped("auto", png(992, 1586)) is False
    assert atelier._flipped("1536x1024", b"not an image") is False


@pytest.mark.asyncio(loop_scope="session")
async def test_drain_stops_claiming_queued_jobs_when_draining_marker_exists(pool, clean, tmp_path):
    """回归（2026-12-01）：部署脚本重启前写入 .draining，画桌停止认领新单但保留队列供重启后继续。"""
    from types import SimpleNamespace
    from hakoniwa.seal import Sealer, new_key

    sealer = Sealer(new_key())
    async with pool.acquire() as conn:
        made = await atelier.create_work(conn, sealer, segments={"subject": "等部署完再画"}, actor="owner:me")
        job = await atelier.enqueue(conn, made["version_id"], actor="owner:me")

    marker = tmp_path / ".draining"
    marker.write_text("1", encoding="utf-8")
    st = SimpleNamespace(pool=pool, sealer=sealer, drain_file=marker)
    await atelier.drain(st)
    async with pool.acquire() as conn:
        state = await conn.fetchval("SELECT state FROM atelier_jobs WHERE id = $1", job["id"])
    assert state == "queued"


def test_strip_living_artist_names_covers_genga_and_new_xilmo_phrasing():
    """回归（2026-12-01）：400 兜底剥离覆盖新版 xilmo 描述与 genga 在世原画师名，不影响非在世/普通词。"""
    from hakoniwa.music_art_catalog import ALL_STYLE_CATALOG

    xilmo_stripped = space_wallpaper.strip_living_artist_names(ALL_STYLE_CATALOG["xilmo"][1])
    assert "XilmO" not in xilmo_stripped and "xilmo1" not in xilmo_stripped

    genga_stripped = space_wallpaper.strip_living_artist_names(ALL_STYLE_CATALOG["genga"][1])
    for name in ("吉成曜", "冲浦启之", "井上俊之"):
        assert name not in genga_stripped
    assert "修正原画质感" in genga_stripped


@pytest.mark.asyncio(loop_scope="session")
@pytest.mark.parametrize("last_size", [(48, 32), (32, 48)], ids=["corrected", "retry-limit"])
async def test_wrong_orientation_is_redrawn_at_most_twice(pool, clean, settings, monkeypatch, last_size):
    gw = _Gateway()
    sizes = iter([(32, 48), (32, 48), last_size])
    original_handler = gw.handler

    def handler(request):
        gw.out = _png(next(sizes))
        return original_handler(request)

    monkeypatch.setattr(gw, "handler", handler)
    headers = {"Origin": settings.origin}
    with _client(settings, monkeypatch, gw) as tc:
        _configure(tc, headers)
        made = tc.post("/api/atelier/works", headers=headers, json={
            "segments": {"subject": "雪地小站"}, "params": {"size": "1536x1024"},
        }).json()
        wid, vid = made["work"]["id"], made["version_id"]
        assert tc.post(f"/api/atelier/versions/{vid}/generate", headers=headers).status_code < 300
        final = _wait_job(tc, headers, wid, vid)
        assert final["job"]["state"] == "done"
        [image] = final["images"]
        assert (image["width"], image["height"]) == last_size
        assert len(gw.seen) == 3


@pytest.mark.asyncio(loop_scope="session")
async def test_atelier_results_supports_scope_pagination_search_and_featured(pool, clean, settings, monkeypatch):
    """2026-12-01 看图重构：/api/atelier/results 支持按 scope(works/song_art) 隔离、before_id 分页、q 搜索与 featured 优先星标。"""
    from hakoniwa.seal import Sealer

    sealer = Sealer(settings.seal_key.get_secret_value())
    async with pool.acquire() as conn:
        w1 = await atelier.create_work(conn, sealer, title="下北泽雨夜画作", segments={"subject": "a"}, actor="nijika")
        im_work = await atelier.store_image(conn, _png((32, 24)), actor="nijika", role="result", version_id=w1["version_id"], sealer=sealer)
        song_ids = []
        for idx, title in enumerate(("曲绘 · 星河漫步", "曲绘 · 苍蓝吉他", "曲绘 · 夕阳电车")):
            ws = await atelier.create_work(conn, sealer, title=title, segments={"subject": title}, actor="song_art")
            im = await atelier.store_image(conn, _png((32, 24)), actor="song_art", role="result", version_id=ws["version_id"], sealer=sealer)
            song_ids.append(int(im["id"]))
        # 给最早那张曲绘打星标，验证 featured=1 时它排在最前
        await atelier.star(conn, song_ids[0], True)

    gw = _Gateway()
    with _client(settings, monkeypatch, gw) as tc:
        works_res = tc.get("/api/atelier/results?scope=works&limit=50").json()
        assert works_res["total"] == 1
        assert [x["id"] for x in works_res["images"]] == [int(im_work["id"])]
        assert works_res["images"][0]["author"] == "nijika"

        page1 = tc.get("/api/atelier/results?scope=song_art&limit=2").json()
        assert page1["total"] == 3 and page1["has_more"] is True and page1["next_before_id"] == song_ids[1]
        assert [x["id"] for x in page1["images"]] == [song_ids[2], song_ids[1]]

        page2 = tc.get(f"/api/atelier/results?scope=song_art&limit=2&before_id={page1['next_before_id']}").json()
        assert page2["total"] == 3 and page2["has_more"] is False and page2["next_before_id"] is None
        assert [x["id"] for x in page2["images"]] == [song_ids[0]]

        featured = tc.get("/api/atelier/results?scope=song_art&featured=1&limit=3").json()
        assert featured["images"][0]["id"] == song_ids[0]

        found = tc.get("/api/atelier/results?scope=song_art&q=吉他&limit=10").json()
        assert [x["id"] for x in found["images"]] == [song_ids[1]]


@pytest.mark.asyncio(loop_scope="session")
async def test_atelier_and_drawing_permanent_delete_syncs_gphotos_album(pool, clean, settings, monkeypatch):
    """2026-12-01 看图永久删图：曲绘与生成画作支持彻底删除，清理画桌/画作/相册索引并同步调用 Google Photos 移出专辑。"""
    from hakoniwa import gphotos, mail, nijika_drawings
    from hakoniwa.seal import Sealer

    sealer = Sealer(settings.seal_key.get_secret_value())
    removed_ids: list[str] = []

    def gphotos_handler(req: httpx.Request) -> httpx.Response:
        if req.url.path.endswith("/token"):
            return httpx.Response(200, json={"access_token": "at-del", "expires_in": 3600, "token_type": "Bearer"})
        if req.url.path.endswith(":batchRemoveMediaItems"):
            removed_ids.extend(json.loads(req.content).get("mediaItemIds") or [])
            return httpx.Response(200, json={})
        return httpx.Response(404, json={"error": {"message": req.url.path}})

    gphotos.clear_token_cache()
    monkeypatch.setattr(server.state, "google_transport", httpx.MockTransport(gphotos_handler), raising=False)

    async with pool.acquire() as conn:
        await mail.save_client(conn, sealer, "459-del.apps.googleusercontent.com", "secret", "owner")
        await gphotos._set(conn, gphotos.KEY_TOKEN, sealer.seal("rt-del"), "owner")
        await gphotos._set(conn, gphotos.KEY_ALBUM, "album-del-1", "owner")

        # 1) 普通画作 + 关联 nijika_drawings + gallery_media
        w_work = await atelier.create_work(conn, sealer, title="不满意的画作", segments={"subject": "a"}, actor="nijika")
        im_work = await atelier.store_image(conn, _png((32, 24)), actor="nijika", role="result", version_id=w_work["version_id"], sealer=sealer)
        wid_img = int(im_work["id"])
        linked = await atelier._as_drawing(conn, sealer, wid_img, prompt="p", actor="nijika")
        gm_work = await conn.fetchval(
            """INSERT INTO gallery_media (kind, local_key, local_src, cat, title, photos_media_id, photos_base_url, base_url_at)
               VALUES ('drawing', $1, $2, 'drawing', 'w', 'pm-work-1', 'https://lh3.test/w1', now()) RETURNING id""",
            str(linked["drawing_id"]), linked["url"],
        )
        await conn.execute("UPDATE atelier_images SET gallery_media_id = $2 WHERE id = $1", wid_img, int(gm_work))

        # 2) 曲绘 + gallery_media
        w_song = await atelier.create_work(conn, sealer, title="不满意的曲绘", segments={"subject": "s"}, actor="song_art")
        im_song = await atelier.store_image(conn, _png((32, 24)), actor="song_art", role="result", version_id=w_song["version_id"], sealer=sealer)
        sid_img = int(im_song["id"])
        gm_song = await conn.fetchval(
            """INSERT INTO gallery_media (kind, local_key, local_src, cat, title, photos_media_id, photos_base_url, base_url_at)
               VALUES ('song_art', $1, $2, 'song_art', 's', 'pm-song-1', 'https://lh3.test/s1', now()) RETURNING id""",
            str(sid_img), f"/api/atelier/images/{sid_img}/image",
        )
        await conn.execute("UPDATE atelier_images SET gallery_media_id = $2 WHERE id = $1", sid_img, int(gm_song))

        # 3) 未并入画桌的独立 nijika_drawings
        raw_did = int(await conn.fetchval(
            """INSERT INTO nijika_drawings (prompt, note, model, size, content_type, image, nbytes, created_by)
               VALUES ($1, $2, 'gpt', '1536x1024', 'image/png', $3, 10, 'nijika') RETURNING id""",
            sealer.seal("p"), sealer.seal("独立旧画"), _png((16, 16)),
        ))
        await conn.execute(
            """INSERT INTO gallery_media (kind, local_key, local_src, cat, title, photos_media_id, photos_base_url, base_url_at)
               VALUES ('drawing', $1, $2, 'drawing', 'd', 'pm-draw-1', 'https://lh3.test/d1', now())""",
            str(raw_did), nijika_drawings.image_url(raw_did),
        )

    gw = _Gateway()
    h = {"Origin": settings.origin}
    with _client(settings, monkeypatch, gw) as tc:
        r1 = tc.post(f"/api/atelier/images/{wid_img}/delete", headers=h)
        assert r1.status_code == 200 and r1.json()["deleted"] is True and r1.json()["gphotos_removed"] is True

        r2 = tc.post(f"/api/atelier/images/{sid_img}/delete", headers=h)
        assert r2.status_code == 200 and r2.json()["deleted"] is True and r2.json()["gphotos_removed"] is True

        r3 = tc.post(f"/api/nijika/drawings/{raw_did}/delete", headers=h)
        assert r3.status_code == 200 and r3.json()["deleted"] is True and r3.json()["gphotos_removed"] is True

    assert sorted(removed_ids) == ["pm-draw-1", "pm-song-1", "pm-work-1"]
    async with pool.acquire() as conn:
        assert await conn.fetchval("SELECT count(*) FROM atelier_images WHERE id = ANY($1::bigint[])", [wid_img, sid_img]) == 0
        assert await conn.fetchval("SELECT count(*) FROM nijika_drawings WHERE id = ANY($1::bigint[])", [int(linked["drawing_id"]), raw_did]) == 0
        assert await conn.fetchval("SELECT count(*) FROM gallery_media") == 0


