"""虹夏把图片发进对话（2026-11-15）。

起因是用户当天的原话：「它也没法发图」「我说的发图是它没法发图给我」。让她挑一张画过的图发过来，她回
「只存到我这边了，没能直接嵌进对话框」，然后想从命令行、浏览器把图传到外面去（被出口闸拦了）。

做法：她在回复里用 Markdown 图片写。箱庭自己的地址原样留着；她电脑上的图片路径由常驻进程
（deploy/runtime/nijika_hermes_daemon.py）读出来，随 done 事件给桥接客户端，客户端随 complete 给云端，
云端（hakoniwa/nijika_bridge.py）存进 chat_files 并把路径换成 /api/chat/files/<id>。
三处渲染回复的地方只显示这两种同源地址的图。
"""

from __future__ import annotations

import asyncio
import base64
import importlib.util
import io
import json
import shutil
import subprocess
import tempfile
import urllib.error
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest
from PIL import Image

from hakoniwa import nenrin, nijika_bridge, server
from hakoniwa.brain.llm import PUBLIC_REPLY_UNAVAILABLE
from hakoniwa.seal import Sealer

from fakes import FakeNenrin

ROOT = Path(__file__).resolve().parents[1]
STATIC = ROOT / "hakoniwa" / "static"


def _load(name: str, filename: str):
    spec = importlib.util.spec_from_file_location(name, ROOT / "deploy" / "runtime" / filename)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _daemon():
    return _load("nijika_hermes_daemon_reply_images", "nijika_hermes_daemon.py")


def _client():
    return _load("nijika_bridge_client_reply_images", "nijika_bridge_client.py")


def _img(fmt: str = "PNG", size=(64, 48), color=(200, 30, 30)) -> bytes:
    out = io.BytesIO()
    Image.new("RGB", size, color).save(out, format=fmt)
    return out.getvalue()


def _photo(size=(3000, 1500), tint=(250, 200, 80)) -> bytes:
    """像照片一样压不小的 PNG（带噪点）：纯色图缩小后的 JPEG 反而比原 PNG 大，常驻进程会原样带走。"""
    noise = Image.effect_noise(size, 40).convert("RGB")
    out = io.BytesIO()
    Image.blend(noise, Image.new("RGB", size, tint), 0.6).save(out, format="PNG")
    return out.getvalue()


def _b64(raw: bytes) -> str:
    return base64.b64encode(raw).decode("ascii")


# ---------- 1. 常驻进程：从回复里挑出本机图片 ----------

def test_daemon_picks_local_image_paths_and_says_why_not(tmp_path):
    mod = _daemon()
    home = tmp_path / "home" / "niji"
    (home / "pics").mkdir(parents=True)
    (home / "my pics").mkdir()
    (home / ".ssh").mkdir()
    data = tmp_path / "data"
    data.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    (home / "pics" / "a.png").write_bytes(_img())
    (home / "my pics" / "b c (1).jpg").write_bytes(_img("JPEG"))
    (data / "d.webp").write_bytes(_img("WEBP"))
    (home / "anim.gif").write_bytes(_img("GIF"))
    (home / "fake.png").write_text("这不是图片，只是改了后缀", encoding="utf-8")
    (home / "notes.txt").write_text("x", encoding="utf-8")
    (home / ".ssh" / "id.png").write_bytes(_img())
    (outside / "o.png").write_bytes(_img())
    (home / "link.png").symlink_to(outside / "o.png")          # 链接在允许的目录里，指向外面
    (home / "sneaky.png").symlink_to(home / "notes.txt")        # 链接叫 .png，指向的不是图片
    (home / "dir.png").mkdir()

    reply = "\n".join([
        "给你看：",
        f"![绝对路径]({home}/pics/a.png)",
        "![波浪号带空格和括号](~/my pics/b c (1).jpg)",
        f"![尖括号加标题](<{data}/d.webp> \"标题\")",
        "![空格写成百分号](~/my%20pics/b%20c%20(1).jpg)",
        "![不存在](~/pics/none.png)",
        "![改了后缀的文本](~/fake.png)",
        "![后缀不是图片](~/notes.txt)",
        f"![目录外]({outside}/o.png)",
        "![链接指到目录外](~/link.png)",
        "![链接指到文本](~/sneaky.png)",
        "![放钥匙的目录](~/.ssh/id.png)",
        "![是个目录](~/dir.png)",
        "![相对路径](pics/a.png)",
        "![画过的图](/api/nijika/drawings/7/image)",
        "![画桌的图](/api/atelier/images/1803/image)",
        "![相册的图](/api/gallery/media/1267/image)",
        "![存过的图](/api/chat/files/AbC_d-1)",
        "![外链](https://example.com/x.png)",
        f"![同一张再写一次]({home}/pics/a.png)",
        f"正文里随口提到的路径不读：{home}/anim.gif",
    ])
    got = mod.collect_reply_images(reply, home=home, roots=(home, data), max_images=8)
    by_path = {g["path"]: g for g in got}

    # 带上了的：path 是回复里写的原样（云端按它对回去），内容就是那个文件
    ok = {
        f"{home}/pics/a.png": "a.png",
        "~/my pics/b c (1).jpg": "b c (1).jpg",
        f"{data}/d.webp": "d.webp",
        "~/my%20pics/b%20c%20(1).jpg": "b c (1).jpg",
    }
    for path, name in ok.items():
        assert by_path[path]["name"] == name and "why" not in by_path[path], path
        with Image.open(io.BytesIO(base64.b64decode(by_path[path]["b64"]))) as im:
            assert im.size == (64, 48)

    # 没带上的：给一句大白话的原因，不带 b64
    why = {
        "~/pics/none.png": "没找到这个文件",
        "~/fake.png": "不是图片文件",
        "~/notes.txt": "不是图片文件",
        f"{outside}/o.png": "不在能读的目录里",
        "~/link.png": "不在能读的目录里",
        "~/sneaky.png": "不是图片文件",
        "~/.ssh/id.png": "不在能读的目录里",
        "~/dir.png": "不是图片文件",
        "pics/a.png": "要写完整的文件路径",
    }
    for path, reason in why.items():
        assert by_path[path].get("why") == reason and "b64" not in by_path[path], path

    # 箱庭自己的地址、外链、正文里提到的路径都不碰；同一个路径只带一次
    assert len(got) == len(ok) + len(why)
    assert not any("/api/" in g["path"] or "example.com" in g["path"] or "anim.gif" in g["path"] for g in got)
    # 没有图片语法就什么都不做
    assert mod.collect_reply_images(f"文件在 {home}/pics/a.png", home=home, roots=(home,)) == []
    assert mod.collect_reply_images("", home=home, roots=(home,)) == []


def test_daemon_caps_count_size_and_total_and_preserves_original_pictures(tmp_path):
    mod = _daemon()
    home = tmp_path / "niji"
    home.mkdir()
    for i in range(6):
        (home / f"p{i}.png").write_bytes(_img(color=(i * 30, 10, 10)))
    six = "\n".join(f"![第{i}张](~/p{i}.png)" for i in range(6))
    got = mod.collect_reply_images(six, home=home, roots=(home,))
    assert [bool(g.get("b64")) for g in got] == [True] * 4 + [False] * 2      # 最多 4 张
    assert got[4]["why"] == got[5]["why"] == "一次最多带 4 张"

    # 单张原文件超过上限（20MB）：不读
    (home / "huge.png").write_bytes(b"\x89PNG\r\n\x1a\n" + b"0" * mod.REPLY_IMAGE_MAX_BYTES)
    huge = mod.collect_reply_images("![大](~/huge.png)", home=home, roots=(home,))
    assert huge == [{"path": "~/huge.png", "name": "huge.png", "why": f"超过 {mod.REPLY_IMAGE_MAX_BYTES // (1024 * 1024)}MB"}]

    # 一轮的图加起来有上限：超出的那张不带（内联通道下靠这条不把 done 那一行撑爆）
    two = len((home / "p0.png").read_bytes()) + len((home / "p1.png").read_bytes())
    tight = mod.collect_reply_images(six, home=home, roots=(home,), total_bytes=two)
    assert [bool(g.get("b64")) for g in tight[:3]] == [True, True, False] and tight[2]["why"] == "这一轮的图加起来太大"
    # done 是一行 JSON：图的总量换成 base64 以后要明显小于两端读一行的上限
    assert mod.REPLY_IMAGES_TOTAL_BYTES * 4 / 3 + 4 * 1024 * 1024 < mod.UNIX_STREAM_LIMIT
    assert _client().UNIX_STREAM_LIMIT == mod.UNIX_STREAM_LIMIT

    # 超 2000px 的壁纸原图（如 iPhone 17 Pro 1206x2622 PNG）：原样直出不缩放、不转有损 JPEG
    iphone_wall = _img("PNG", size=(1206, 2622), color=(240, 210, 120))
    (home / "iphone17pro.png").write_bytes(iphone_wall)
    kept = mod.collect_reply_images("![锁屏壁纸](~/iphone17pro.png)", home=home, roots=(home,))
    assert base64.b64decode(kept[0]["b64"]) == iphone_wall
    with Image.open(io.BytesIO(base64.b64decode(kept[0]["b64"]))) as im:
        assert im.format == "PNG" and im.size == (1206, 2622)

    # 超过流式阈值的大原图提供 stage_dir 时走本地暂存流式通道，字节一字不差
    stage = tmp_path / "stage"
    big_raw = _photo(size=(2400, 1800))
    assert len(big_raw) >= mod.STREAM_FILE_THRESHOLD_BYTES
    (home / "big_wall.png").write_bytes(big_raw)
    staged = mod.collect_reply_images("![4K原图](~/big_wall.png)", home=home, roots=(home,), stage_dir=stage)
    assert len(staged) == 1 and staged[0].get("stream_path") and "b64" not in staged[0]
    assert Path(staged[0]["stream_path"]).read_bytes() == big_raw


def test_she_is_told_how_to_send_a_picture():
    rule = _daemon().USER_CHAT_AUTONOMY_RULE
    assert "![一句说明]" in rule and "完整本机路径" in rule and "原图直出不压缩" in rule and "勿贴裸网址或传外网" in rule


# ---------- 2. 桥接客户端：带图的 complete ----------

class _FlakyHTTP:
    """前 fail 次抛错，之后成功；记下每次发出去的东西。"""

    def __init__(self, errors: list[Exception]):
        self.errors = list(errors)
        self.sent: list[tuple[dict, float]] = []

    async def post_json(self, path: str, payload: dict, *, timeout: float = 15.0) -> dict:
        assert path == "/api/nijika/bridge/complete"
        self.sent.append((payload, timeout))
        if self.errors:
            raise self.errors.pop(0)
        return {"ok": True}


@pytest.mark.asyncio(loop_scope="session")
async def test_client_gives_big_completes_more_time_and_never_loses_the_text():
    mod = _client()
    images = [{"path": "~/a.png", "name": "a.png", "b64": "x" * 4_000_000}]
    payload = {"task_id": 1, "status": "done", "reply": "![图](~/a.png)", "reply_images": images}
    assert mod.complete_timeout_sec({"task_id": 1}) == 20.0
    assert mod.complete_timeout_sec(payload) == 40.0                                   # 每 200KB 多 1 秒
    assert mod.complete_timeout_sec({"reply_images": [{"b64": "x" * 90_000_000}]}) == 180.0

    # 一直送不上去：最后两次不带图，文字要送到
    http = _FlakyHTTP([ConnectionError("down")] * 2)
    c = mod.NijikaBridgeClient(http_client=http, complete_retry_base_sec=0.0, complete_max_retries=4)
    assert await c._post_complete_with_retry(dict(payload)) == {"ok": True}
    assert ["reply_images" in p for p, _ in http.sent] == [True, True, False]
    assert [t for _, t in http.sent] == [40.0, 40.0, 20.0]
    assert http.sent[-1][0]["reply"] == "![图](~/a.png)"

    # 中间哪一层嫌包体太大（413）：马上去掉图重发，不当成不可重试的拒绝
    http = _FlakyHTTP([urllib.error.HTTPError("http://x", 413, "too large", None, None)])  # type: ignore[arg-type]
    c = mod.NijikaBridgeClient(http_client=http, complete_retry_base_sec=0.0, complete_max_retries=4)
    assert await c._post_complete_with_retry(dict(payload)) == {"ok": True}
    assert ["reply_images" in p for p, _ in http.sent] == [True, False]

    # 一次就成：图原样带着
    http = _FlakyHTTP([])
    c = mod.NijikaBridgeClient(http_client=http, complete_retry_base_sec=0.0)
    await c._post_complete_with_retry(dict(payload))
    assert http.sent[0][0]["reply_images"] == images


# ---------- 3. 云端：存图、改写路径 ----------

async def _new_chat_task(pool, seal: Sealer, said: str = "挑一张画过的图发在这里") -> tuple[int, int]:
    async with pool.acquire() as c:
        rid = await c.fetchval(
            "INSERT INTO butler_runs(job,trigger,model,status,input) VALUES('ask','owner','bridge','running',$1) RETURNING id", seal.seal(said))
        tid = await nijika_bridge.enqueue_task(c, seal, task_kind="user_chat", prompt=said, run_id=rid)
    return rid, tid


@pytest.mark.asyncio(loop_scope="session")
async def test_complete_stores_images_encrypted_and_rewrites_paths(pool, clean, settings, monkeypatch):
    seal = Sealer(settings.seal_key.get_secret_value())
    rid, tid = await _new_chat_task(pool, seal)
    png = _img(size=(3000, 1500))
    reply = "\n".join([
        "挑了这几张：",
        "![第一张](/srv/niji/pics/a b (1).png)",
        "![同一张再来](/srv/niji/pics/a b (1).png)",
        "![画过的](/api/nijika/drawings/7/image)",
        "![没找到](~/missing.png)",
        "![没给原因](/srv/niji/silent.png)",
        "![冒充图片](/srv/niji/fake.png)",
        "![后缀不对](/srv/niji/key.pem)",
        "![没人带的相对路径](out/x.png)",
        "![冒充箱庭地址](/api/chat/files/../../secrets)",
        "![外链](https://example.com/x.png)",
        "最后一行是普通的话。",
    ])
    body = {
        "task_id": tid, "run_id": rid, "status": "done", "reply": reply,
        "reply_images": [
            {"path": "/srv/niji/pics/a b (1).png", "name": "a b (1).png", "b64": _b64(png)},
            {"path": "~/missing.png", "name": "missing.png", "why": "没找到这个文件"},
            {"path": "/srv/niji/fake.png", "name": "fake.png", "b64": _b64("只是改了后缀的文本".encode())},
            {"path": "/srv/niji/key.pem", "name": "key.pem", "b64": _b64(png)},
            "不是字典的一项",
        ],
    }
    out = await nijika_bridge.complete_task(pool, seal, SimpleNamespace(live_runs={}), body)
    assert out["ok"] and out["status"] == "done"

    from hakoniwa import blobstore
    async with pool.acquire() as c:
        files = await c.fetch("SELECT id, name, mime, size, data, blob_key, text FROM chat_files")
        summary = seal.open(await c.fetchval("SELECT summary FROM butler_runs WHERE id=$1", rid))
        inbox = seal.open(await c.fetchval("SELECT reply FROM nijika_inbox WHERE id=$1", tid))
        transcript = seal.open(await c.fetchval("SELECT transcript FROM butler_runs WHERE id=$1", rid))
    assert len(files) == 1                                   # 同一个路径写两次也只存一张；不是图片的不存
    f = files[0]
    fid = f["id"]
    # 磁盘里是加密的：文件名、图片字节都不是明文
    assert f["data"] is None and f["blob_key"]
    enc_raw = blobstore.blob_path(f["blob_key"], "chat_files", blob_dir=settings.blob_dir).read_bytes()
    assert enc_raw.startswith(b"enc:v1:") and b"JFIF" not in enc_raw and b"PNG" not in enc_raw
    assert f["name"].startswith("enc:v1:") and seal.open(f["name"]) == "a b (1).png"
    assert f["mime"] == "image/png" and f["text"] == "" and f["size"] == len(png)

    assert summary == inbox
    lines = summary.split("\n")
    assert lines[1] == f"![第一张](/api/chat/files/{fid})"
    assert lines[2] == f"![同一张再来](/api/chat/files/{fid})"
    assert lines[3] == "![画过的](/api/nijika/drawings/7/image)"       # 箱庭自己的地址原样保留
    assert lines[4] == "（图没带过来：没找到这个文件）"
    assert lines[5] == "（图没带过来）"
    assert lines[6] == "（图没带过来：不是能显示的图片）"
    assert lines[7] == "（图没带过来：不是能显示的图片）"
    assert lines[8] == "（图没带过来）"
    assert lines[9] == "（图没带过来）"                                 # 形状不对的 /api/ 地址不放行
    assert lines[10] == "![外链](https://example.com/x.png)"            # 外链留在文字里，页面不会加载它
    assert lines[11] == "最后一行是普通的话。"
    # 图片语法里不剩她电脑上的路径
    for text in (summary, transcript):
        assert "/srv/niji/pics/a b" not in text and "~/missing.png" not in text and "fake.png" not in text and "key.pem" not in text

    # 重发同一个 complete（客户端超时重试）：不重复存图，也不改已经落库的回复
    again = await nijika_bridge.complete_task(pool, seal, SimpleNamespace(live_runs={}), body)
    assert again["already_complete"] is True
    async with pool.acquire() as c:
        assert await c.fetchval("SELECT count(*) FROM chat_files") == 1
        assert seal.open(await c.fetchval("SELECT summary FROM butler_runs WHERE id=$1", rid)) == summary

    # 本人从 /api/chat/files/{id} 取得回来：原图分辨率与无损 PNG 字节完整保留，支持 ?download=1 直接下载
    fake, real = FakeNenrin(), nenrin.NenrinClient
    monkeypatch.setattr(server, "NenrinClient", lambda s: real(s, transport=httpx.MockTransport(fake.handler)))
    app = server.build_app(settings.model_copy(update={"dev_owner": True}))
    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app, client=("127.0.0.1", 5000)), base_url="http://testserver") as ac:
            got = await ac.get(f"/api/chat/files/{fid}")
            assert got.status_code == 200 and got.headers["content-type"] == "image/png" and got.content == png
            assert got.headers["content-disposition"].startswith("inline;")
            with Image.open(io.BytesIO(got.content)) as im:
                assert im.format == "PNG" and im.size == (3000, 1500)
            dl = await ac.get(f"/api/chat/files/{fid}?download=1")
            assert dl.status_code == 200 and dl.content == png and dl.headers["content-disposition"].startswith("attachment;")
            assert (await ac.get("/api/chat/files/nope")).status_code == 404
    # 没登录的人取不到
    anon = server.build_app(settings.model_copy(update={"dev_owner": False}))
    async with anon.router.lifespan_context(anon):
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=anon, client=("127.0.0.1", 5000)), base_url="http://testserver") as ac:
            assert (await ac.get(f"/api/chat/files/{fid}")).status_code == 401


@pytest.mark.asyncio(loop_scope="session")
async def test_reply_images_preserve_animated_gif_and_streamed_original_png(pool, clean, settings):
    """回归（2026-11-27 设计约定「为什么你不能直接发原图呢」）：动图保留全部帧，流式预上传的大原图直接复用不压缩。"""
    from hakoniwa import blobstore

    seal = Sealer(settings.seal_key.get_secret_value())
    # 1) 多帧动图 GIF 保留原样不拍扁成静态图
    f1 = Image.new("RGB", (32, 32), (240, 60, 60))
    f2 = Image.new("RGB", (32, 32), (60, 200, 240))
    gif_buf = io.BytesIO()
    f1.save(gif_buf, format="GIF", save_all=True, append_images=[f2], duration=120, loop=0)
    gif_raw = gif_buf.getvalue()

    # 2) 模拟大原图（iPhone 17 Pro 1206x2622 PNG）经 _prepare_stream_upload 预先落库
    wall_raw = _img("PNG", size=(1206, 2622), color=(255, 224, 150))
    mime, size, sealed, txt = nijika_bridge._prepare_stream_upload(seal, "iphone17pro.png", wall_raw)
    assert mime == "image/png" and size == len(wall_raw) and txt == ""
    assert seal.open_bytes(sealed) == wall_raw

    pre_fid = "stream_wall_1206x2622"
    bkey = await blobstore.put_async(wall_raw, "chat_files", sealer=seal, blob_dir=settings.blob_dir)
    async with pool.acquire() as c:
        await c.execute(
            "INSERT INTO chat_files(id, name, mime, size, data, blob_key, text) VALUES($1, $2, $3, $4, NULL, $5, '')",
            pre_fid, seal.seal("iphone17pro.png"), mime, size, bkey,
        )

    rid, tid = await _new_chat_task(pool, seal, "发一张适配 iPhone 17 Pro 的壁纸原图")
    reply = "原图和动图都给你：\n![锁屏原图](/srv/niji/iphone17pro.png)\n![小动图](/srv/niji/wave.gif)"
    out = await nijika_bridge.complete_task(pool, seal, SimpleNamespace(live_runs={}, settings=settings), {
        "task_id": tid, "run_id": rid, "status": "done", "reply": reply,
        "reply_images": [
            {"path": "/srv/niji/iphone17pro.png", "name": "iphone17pro.png", "file_id": pre_fid},
            {"path": "/srv/niji/wave.gif", "name": "wave.gif", "b64": _b64(gif_raw)},
        ],
    })
    assert out["ok"] and out["status"] == "done"
    async with pool.acquire() as c:
        summary = seal.open(await c.fetchval("SELECT summary FROM butler_runs WHERE id=$1", rid))
        rows = {r["id"]: r for r in await c.fetch("SELECT id, mime, size, blob_key FROM chat_files")}
    assert f"![锁屏原图](/api/chat/files/{pre_fid})" in summary
    assert len(rows) == 2
    gif_id = next(k for k in rows if k != pre_fid)
    assert rows[gif_id]["mime"] == "image/gif" and rows[gif_id]["size"] == len(gif_raw)
    saved_gif = blobstore.get(rows[gif_id]["blob_key"], "chat_files", sealer=seal, blob_dir=settings.blob_dir)
    assert saved_gif == gif_raw
    with Image.open(io.BytesIO(saved_gif)) as im:
        assert getattr(im, "n_frames", 1) == 2


@pytest.mark.asyncio(loop_scope="session")
async def test_complete_keeps_at_most_four_and_stores_nothing_for_blocked_or_keyless_replies(pool, clean, settings):
    seal = Sealer(settings.seal_key.get_secret_value())
    png = _img()

    # 带来 6 张：存 4 张，其余写明原因
    rid, tid = await _new_chat_task(pool, seal)
    reply = "\n".join(f"![第{i}张](/srv/niji/p{i}.png)" for i in range(6))
    images = [{"path": f"/srv/niji/p{i}.png", "name": f"p{i}.png", "b64": _b64(png)} for i in range(6)]
    await nijika_bridge.complete_task(pool, seal, SimpleNamespace(live_runs={}), {"task_id": tid, "run_id": rid, "status": "done", "reply": reply, "reply_images": images})
    async with pool.acquire() as c:
        assert await c.fetchval("SELECT count(*) FROM chat_files") == 4
        summary = seal.open(await c.fetchval("SELECT summary FROM butler_runs WHERE id=$1", rid))
        ids = {r["id"] for r in await c.fetch("SELECT id FROM chat_files")}
        await c.execute("TRUNCATE chat_files")
    lines = summary.split("\n")
    assert {line.split("(/api/chat/files/")[1].rstrip(")") for line in lines[:4]} == ids
    assert lines[4] == lines[5] == "（图没带过来：一次最多带 4 张）"

    # 成对 <think> 标签剥离后正文为空时：不存图
    rid, tid = await _new_chat_task(pool, seal)
    await nijika_bridge.complete_task(pool, seal, SimpleNamespace(live_runs={}), {
        "task_id": tid, "run_id": rid, "status": "done", "reply": "<think>plan ![图](/srv/niji/p0.png)</think>", "reply_images": images[:1]})
    async with pool.acquire() as c:
        assert await c.fetchval("SELECT count(*) FROM chat_files") == 0
        assert seal.open(await c.fetchval("SELECT summary FROM butler_runs WHERE id=$1", rid)) == ""

    # 出错的一轮带回半截回复：路径照样不留
    rid, tid = await _new_chat_task(pool, seal)
    await nijika_bridge.complete_task(pool, seal, SimpleNamespace(live_runs={}), {
        "task_id": tid, "run_id": rid, "status": "error", "reply": "看这张 ![图](/srv/niji/p0.png)", "error": "断了"})
    async with pool.acquire() as c:
        assert seal.open(await c.fetchval("SELECT reply FROM nijika_inbox WHERE id=$1", tid)) == "看这张 （图没带过来）"

    # 没有加密密钥：图不存（chat_files 里不放明文），那一处说明原因
    text, rows = await nijika_bridge.absorb_reply_images(None, "![图](/srv/niji/p0.png)", images[:1])
    assert rows == [] and text == "（图没带过来：云端这会儿存不了图）"
    # 没有图片语法：原样返回，不碰带来的东西
    assert await nijika_bridge.absorb_reply_images(seal, "今天没有图。/srv/niji/p0.png", images) == ("今天没有图。/srv/niji/p0.png", [])


# ---------- 4. 流式中途：本机路径的图片语法不给页面 ----------

@pytest.mark.asyncio(loop_scope="session")
async def test_streaming_text_never_shows_local_image_syntax(pool, clean, settings):
    seal = Sealer(settings.seal_key.get_secret_value())
    rid, tid = await _new_chat_task(pool, seal)
    brain = SimpleNamespace(live_runs={})
    base = {"task_id": tid, "run_id": rid}
    shown = lambda: brain.live_runs[rid]["partial_text"]  # noqa: E731

    await nijika_bridge.apply_progress(pool, brain, base | {"text_delta": "挑了这张：![第一张](/srv/ni"})
    assert shown() == "挑了这张："                                    # 写到一半的图片语法先不显示
    await nijika_bridge.apply_progress(pool, brain, base | {"text_delta": "ji/pics/a b.png) 还有画过的 ![画](/api/nijika/draw"})
    assert shown() == "挑了这张： 还有画过的 "                         # 写完整了的本机路径整段去掉
    await nijika_bridge.apply_progress(pool, brain, base | {"text_delta": "ings/7/image) 和 ![波浪号](~/x.png)。"})
    assert shown() == "挑了这张： 还有画过的 ![画](/api/nijika/drawings/7/image) 和 。"   # 箱庭自己的地址照常显示
    # 整段替换（partial_text）走同一处
    await nijika_bridge.apply_progress(pool, brain, base | {"partial_text": "重来 ![图](<file:///srv/niji/c d.png> \"标题\") 完"})
    assert shown() == "重来  完"
    assert all("/srv/niji" not in str(v) for k, v in brain.live_runs[rid].items() if k != "_bridge_raw_text")   # 给页面的字段里都没有

    # 等待时显示的那句话（say）也过这一处
    assert nijika_bridge.spoken_aside("我把这张找出来 ![图](/srv/niji/a.png)") == "我把这张找出来"
    assert nijika_bridge.strip_local_images("没有图片语法的话原样返回 /srv/niji/a.png") == "没有图片语法的话原样返回 /srv/niji/a.png"
    assert nijika_bridge.strip_local_images("![存过的](/api/chat/files/AbC_d-1) 后面还有字") == "![存过的](/api/chat/files/AbC_d-1) 后面还有字"
    assert nijika_bridge.strip_local_images("![外链](https://example.com/x.png)") == "![外链](https://example.com/x.png)"


# ---------- 5. 整条链路：常驻进程 → 桥接客户端 → 云端 ----------

class _CloudHTTP:
    """把桥接客户端发出的请求直接交给云端的处理函数（中间过一遍 JSON，和真的走网络一样）。"""

    def __init__(self, pool, seal, brain):
        self.pool, self.seal, self.brain = pool, seal, brain
        self.completes: list[dict] = []

    async def post_json(self, path: str, payload: dict, *, timeout: float = 15.0) -> dict:
        body = json.loads(json.dumps(payload, ensure_ascii=False, default=str))
        if path.endswith("/progress"):
            return await nijika_bridge.apply_progress(self.pool, self.brain, body)
        assert path.endswith("/complete")
        self.completes.append(body)
        return await nijika_bridge.complete_task(self.pool, self.seal, self.brain, body)


@pytest.mark.asyncio(loop_scope="session")
async def test_picture_travels_from_her_disk_to_the_conversation(pool, clean, settings):
    daemon_mod, client_mod = _daemon(), _client()
    seal = Sealer(settings.seal_key.get_secret_value())
    rid, tid = await _new_chat_task(pool, seal)

    with tempfile.TemporaryDirectory(dir="/tmp") as td:      # /tmp 在常驻进程允许读的目录里；socket 路径也要短
        pic = Path(td) / "她画的 图.png"
        orig_bytes = _img("PNG", size=(1206, 2622), color=(240, 180, 90))
        pic.write_bytes(orig_bytes)
        reply = f"挑了这张给你：\n\n![上周画的]({pic})\n\n还有画过的那张 ![旧图](/api/nijika/drawings/3/image)，另一张找不到了 ![丢了]({td}/none.png)"

        class FakeAgent:
            model = "gemini-4-carbon-low"
            provider = "custom"
            api_key = "k"
            base_url = "http://127.0.0.1:1/v1"
            api_mode = "chat_completions"
            session_id = "local-main-1"
            stream_delta_callback = None
            interim_assistant_callback = None
            tool_start_callback = None
            tool_complete_callback = None
            _persist_disabled = False

            def clear_interrupt(self) -> None:
                pass

            def run_conversation(self, *, user_message: str, conversation_history: list, task_id: str, persist_user_message=None):
                if self.stream_delta_callback:
                    self.stream_delta_callback(reply)
                return {"final_response": reply, "messages": list(conversation_history) + [{"role": "assistant", "content": reply}]}

        sock = Path(td) / "h.sock"
        daemon = daemon_mod.NijikaHermesDaemon(
            agent=FakeAgent(), bg_agent=None, session_db=None, initial_session_id="local-main-1", initial_history=[],
            fast_model="gemini-4-carbon-low", deep_model="gemini-4-carbon-high",
            sock_path=sock, main_session_file=Path(td) / "main.json", socket_group=None)
        await daemon.start()
        try:
            brain = SimpleNamespace(live_runs={})
            http = _CloudHTTP(pool, seal, brain)
            client = client_mod.NijikaBridgeClient(http_client=http, sock_path=sock, complete_retry_base_sec=0.0, complete_max_retries=1)
            sent = await asyncio.wait_for(client.execute_task({"task_id": tid, "run_id": rid, "kind": "user_chat", "job": "ask", "prompt": "挑一张画过的图发在这里"}), timeout=20)
        finally:
            await daemon.close()

    # 客户端把常驻进程读出来的原图原样带给了云端：一张带上了，一张说了原因
    carried = sent["reply_images"]
    assert [(c["path"], bool(c.get("b64")), c.get("why")) for c in carried] == [(str(pic), True, None), (f"{td}/none.png", False, "没找到这个文件")]
    assert base64.b64decode(carried[0]["b64"]) == orig_bytes
    assert len(http.completes) == 1

    from hakoniwa import blobstore
    async with pool.acquire() as c:
        row = await c.fetchrow("SELECT id, mime, data, blob_key FROM chat_files")
        summary = seal.open(await c.fetchval("SELECT summary FROM butler_runs WHERE id=$1", rid))
        status = await c.fetchval("SELECT status FROM butler_runs WHERE id=$1", rid)
    assert status == "done" and row is not None and row["data"] is None and row["blob_key"] and row["mime"] == "image/png"
    enc_raw = blobstore.blob_path(row["blob_key"], "chat_files", blob_dir=settings.blob_dir).read_bytes()
    assert enc_raw.startswith(b"enc:v1:")
    assert summary == (f"挑了这张给你：\n\n![上周画的](/api/chat/files/{row['id']})\n\n"
                       "还有画过的那张 ![旧图](/api/nijika/drawings/3/image)，另一张找不到了 （图没带过来：没找到这个文件）")
    plain_img = blobstore.get(row["blob_key"], "chat_files", sealer=seal, blob_dir=settings.blob_dir)
    assert plain_img == orig_bytes
    with Image.open(io.BytesIO(plain_img)) as im:
        assert im.format == "PNG" and im.size == (1206, 2622) and im.getpixel((10, 10)) == (240, 180, 90)


# ---------- 6. 页面与裸链接归一：四类同源图直显，裸贴网址自动收口，外链绝不偷跑 ----------

@pytest.mark.asyncio(loop_scope="session")
async def test_bare_own_image_urls_and_atelier_gallery_paths_normalize_cleanly(pool, clean, settings):
    """复现 2026-11-27 05:13 虹夏直接贴裸 https://hakoniwa.example.com/api/nijika/drawings/36/image 导致全端变文字链接的真故障。"""
    seal = Sealer(settings.seal_key.get_secret_value())
    rid, tid = await _new_chat_task(pool, seal, "再来一个全身照吧")
    raw_reply = "\n".join([
        "喏，这回把手机架远了点，从呆毛到帆布鞋都拍进去了。",
        "",
        "https://hakoniwa.example.com/api/nijika/drawings/36/image",
        "画桌那张：![草稿](https://hakoniwa.example.com/api/atelier/images/1803/image)",
        "相册那张：[排练室](/api/gallery/media/1267/image)",
        "文档保持普通链接：[账单.pdf](https://hakoniwa.example.com/api/chat/files/doc_123)",
        "代码里提到的 `https://hakoniwa.example.com/api/nijika/drawings/99/image` 不动。",
        "伪造域名不认：https://evil.example.com/api/nijika/drawings/36/image",
    ])
    out = await nijika_bridge.complete_task(pool, seal, SimpleNamespace(live_runs={}), {
        "task_id": tid, "run_id": rid, "status": "done", "reply": raw_reply,
    })
    assert out["ok"] and out["status"] == "done"
    async with pool.acquire() as c:
        summary = seal.open(await c.fetchval("SELECT summary FROM butler_runs WHERE id=$1", rid))
    lines = summary.split("\n")
    assert lines[2] == "![画作](/api/nijika/drawings/36/image)"
    assert lines[3] == "画桌那张：![草稿](/api/atelier/images/1803/image)"
    assert lines[4] == "相册那张：![排练室](/api/gallery/media/1267/image)"
    assert lines[5] == "文档保持普通链接：[账单.pdf](/api/chat/files/doc_123)"
    assert lines[6] == "代码里提到的 `https://hakoniwa.example.com/api/nijika/drawings/99/image` 不动。"
    assert lines[7] == "伪造域名不认：https://evil.example.com/api/nijika/drawings/36/image"


def test_three_renderers_only_allow_own_image_addresses():
    """源码层面的守门：统一认箱庭自有四类图源（画作、画桌、相册、聊天文件），样式不超过消息栏、不超过 60vh、圆角 12、不加边框。"""
    own = r"/^\/api\/(?:nijika\/drawings\/\d+\/image|atelier\/images\/\d+\/image|gallery\/media\/\d+\/(?:image|thumb)|chat\/files\/[\w-]+)$/"
    core = (STATIC / "views" / "chat-core.js").read_text(encoding="utf-8")
    md = (ROOT / "frontend" / "src" / "ask-markdown.tsx").read_text(encoding="utf-8")
    assert own in core and own in md
    assert "normalizeOwnMediaMarkdown" in core and "normalizeOwnMediaMarkdown" in md
    assert "keepOwnImages(DOMPurify.sanitize(" in core and "new DOMParser()" in core   # 放进页面之前挑，不然 <img> 已经发请求了
    assert "'srcset'" in core and "'picture'" in core
    built = (STATIC / "agent-ui" / "ask.js").read_text(encoding="utf-8")
    assert "atelier\\/images\\/\\d+\\/image" in built and "chat\\/files\\/[\\w-]+" in built  # 产物是从改过的源码构建的
    assert "setImageOpener" in md and "e.preventDefault()" in md and "openImage(src, alt)" in md
    assert "else zoom(src, alt)(e)" in md  # 只有加载成功后，整页对话才就地放大
    ask_css = (ROOT / "frontend" / "src" / "ask.css").read_text(encoding="utf-8")
    assert ".ask-md img { display: block; width: auto; height: auto; max-width: 100%; max-height: 60vh; margin: 10px 0 14px; border: 0; border-radius: 12px; }" in ask_css
    app_css = (STATIC / "app.css").read_text(encoding="utf-8")
    assert ".chat-md img { display: block; max-width: 100%; max-height: 60vh; width: auto; height: auto; border: 0; border-radius: var(--r-inner); }" in app_css


_BROWSER_CHECK = r"""
// 在无头浏览器里真的渲染一遍：就地气泡（chat-core.js 的 renderChatBody）。整页对话的旧包（agent-ui/chat.js）11-16 随旧页删了。
// 输出一行 JSON：各自留下了哪些 <img>、浏览器实际发了哪些请求。找不到 playwright 或浏览器就输出 {"skip": 原因}。
import fs from 'node:fs';
import http from 'node:http';
import path from 'node:path';
import { pathToFileURL } from 'node:url';
const STATIC = process.argv[2];
const HELPER = process.argv[3];
const { launchChromium } = await import(pathToFileURL(HELPER).href);
const MIME = {'.js': 'text/javascript', '.css': 'text/css', '.json': 'application/json', '.svg': 'image/svg+xml'};
const PNG = Buffer.from('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg==', 'base64');
const server = http.createServer((req, res) => {
  const url = new URL(req.url, 'http://x');
  if (url.pathname === '/page') { res.writeHead(200, {'content-type': 'text/html'}); res.end('<!doctype html><meta charset=utf-8><link rel=stylesheet href=/static/ui/tokens.css><link rel=stylesheet href=/static/app.css><body><div id=host style="height:600px;width:700px"></div><div id=bubble style="width:340px"></div></body>'); return; }
  if (/^\/api\/(chat\/files|nijika\/drawings|atelier\/images|gallery\/media)\//.test(url.pathname)) { res.writeHead(200, {'content-type': 'image/png'}); res.end(PNG); return; }
  if (url.pathname.startsWith('/static/')) {
    const f = path.join(STATIC, url.pathname.slice('/static/'.length));
    if (fs.existsSync(f) && fs.statSync(f).isFile()) { res.writeHead(200, {'content-type': MIME[path.extname(f)] || 'application/octet-stream'}); res.end(fs.readFileSync(f)); return; }
  }
  res.writeHead(404, {'content-type': 'application/json'}); res.end('{}');
});
await new Promise((r) => server.listen(0, '127.0.0.1', r));
const base = `http://127.0.0.1:${server.address().port}`;
let browser = null;
try { browser = await launchChromium(); } catch (err) { console.log(JSON.stringify({skip: String(err?.message || err)})); server.close(); process.exit(0); }
const page = await browser.newPage({viewport: {width: 1000, height: 800}});
const requests = [];
page.on('request', (r) => requests.push(r.url()));
const errors = [];
page.on('pageerror', (e) => errors.push(String(e)));
await page.goto(base + '/page');
const out = await page.evaluate(async () => {
  const md = [
    '给你看：', '',
    '![存下的图](/api/chat/files/AbC_d-1)', '',
    '![画过的](/api/nijika/drawings/7/image)', '',
    'https://hakoniwa.example.com/api/nijika/drawings/36/image', '',
    '![画桌图](https://hakoniwa.example.com/api/atelier/images/18/image)', '',
    '![外链](https://tracker.example/pixel.png)', '',
    'https://tracker.example/api/nijika/drawings/99/image', '',
    '![本机](/srv/niji/secret.png)', '',
    '![穿越](/api/chat/files/../../secrets)', '',
    '![内嵌](data:image/png;base64,iVBORw0KGgo=)', '',
    '<img src="https://tracker.example/raw.png" srcset="https://tracker.example/set.png 2x">', '',
    '<picture><source srcset="https://tracker.example/pic.png"><img src="https://tracker.example/pic2.png"></picture>', '',
    '<video poster="https://tracker.example/poster.png"></video>',
  ].join('\n');
  const describe = (root) => ({
    imgs: [...root.querySelectorAll('img')].map((i) => i.getAttribute('src')),
    styles: [...root.querySelectorAll('img')].map((i) => { const cs = getComputedStyle(i); return {radius: cs.borderRadius, border: cs.borderTopWidth, maxH: cs.maxHeight, maxW: cs.maxWidth}; }),
    links: [...root.querySelectorAll('a')].map((a) => a.getAttribute('href')),
    text: root.innerText,
  });
  const { renderChatBody } = await import('/static/views/chat-core.js');
  const bubble = document.getElementById('bubble');
  bubble.append(renderChatBody(md));
  await new Promise((r) => setTimeout(r, 300));
  return {bubble: describe(bubble)};
});
// 点她发的图：在本页放大，不开新页、不跳走；Esc 退出，再开一次点一下也退出（2026-11-16 需求：「放大看就退不出去了」）
const pagesBefore = page.context().pages().length;
await page.locator('#bubble a.chat-img').first().click();
await page.waitForSelector('dialog.hk-image-viewer[open]', {timeout: 3000});
const zoom = {opened: true, pages: page.context().pages().length - pagesBefore, url: page.url().replace(base, '')};
await page.keyboard.press('Escape');
await page.waitForFunction(() => !document.querySelector('dialog.hk-image-viewer'), null, {timeout: 3000});
zoom.escClosed = true;
await page.locator('#bubble a.chat-img').first().click();
await page.waitForSelector('dialog.hk-image-viewer[open]', {timeout: 3000});
await page.mouse.click(20, 20);
await page.waitForFunction(() => !document.querySelector('dialog.hk-image-viewer'), null, {timeout: 3000});
zoom.clickClosed = true;
await browser.close(); server.close();
console.log(JSON.stringify({...out, zoom, errors, requests: requests.filter((u) => !u.startsWith(base + '/static/') && u !== base + '/page').map((u) => u.replace(base, ''))}));
"""


@pytest.mark.skipif(shutil.which("node") is None, reason="要本机的 node")
def test_bubble_loads_only_own_images_in_a_real_browser(tmp_path):
    script = tmp_path / "reply_images_browser.mjs"
    script.write_text(_BROWSER_CHECK, encoding="utf-8")
    r = subprocess.run(["node", str(script), str(STATIC), str(ROOT / "tests" / "_playwright_helper.mjs")], capture_output=True, text=True, timeout=120)
    assert r.returncode == 0, r.stderr[-2000:]
    got = json.loads(r.stdout.strip().splitlines()[-1])
    if got.get("skip"):
        pytest.skip(got["skip"])
    assert got["errors"] == []
    own = ["/api/chat/files/AbC_d-1?protected=09", "/api/nijika/drawings/7/image", "/api/nijika/drawings/36/image", "/api/atelier/images/18/image?protected=09"]
    for where in ("bubble",):
        view = got[where]
        assert view["imgs"] == own, where                                   # 只剩箱庭自己的两张
        assert "/srv/niji" not in " ".join(view["links"]) and "secrets" not in " ".join(view["links"]), where
        assert "https://tracker.example/pixel.png" in view["links"], where   # 外链变成一条可点的链接，不加载
        for st in view["styles"]:
            assert st["radius"] == "12px" and st["border"] == "0px" and st["maxW"] == "100%" and st["maxH"] == "480px", (where, st)   # 60vh × 800
    # 浏览器实际发出去的请求：只有这两张同源图片；没有一条去外面
    assert sorted(set(got["requests"])) == sorted(own)
    assert not any("tracker.example" in u for u in got["requests"])
    # 点开放大不离开这一页、不开新页；Esc 和点一下都能退出（2026-11-16 需求：「现在对话里点开图 放大看就退不出去了」）
    assert got["zoom"] == {"opened": True, "pages": 0, "url": "/page", "escClosed": True, "clickClosed": True}
