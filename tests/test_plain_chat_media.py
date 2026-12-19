from __future__ import annotations

import pytest
import pytest_asyncio

from hakoniwa import plain_chat, server
from tests.test_plain_chat import Gateway, new_thread, running, turn, upload, use_fake_brain


@pytest_asyncio.fixture(loop_scope="session")
async def media_clean(pool, clean):
    async with pool.acquire() as c:
        await c.execute("TRUNCATE chat_files, chat_threads RESTART IDENTITY CASCADE")
    plain_chat.invalidate_models_cache()
    yield


def test_parse_byte_range_and_media_mime_support() -> None:
    for ext, expected_prefix in [
        (".mp3", "audio/"),
        (".wav", "audio/"),
        (".m4a", "audio/"),
        (".mp4", "video/"),
        (".mov", "video/"),
        (".webm", "video/"),
    ]:
        data, mime, text, cut = plain_chat.prepare_file(f"sample{ext}", b"\x00\x01\x02\x03media-bytes")
        assert data == b"\x00\x01\x02\x03media-bytes"
        assert mime.startswith(expected_prefix)
        assert text == "" and cut is False
        assert plain_chat._disposition(mime) == "inline"

    assert plain_chat._parse_byte_range("bytes=0-1", 1000) == (0, 1)
    assert plain_chat._parse_byte_range("bytes=100-", 1000) == (100, 999)
    assert plain_chat._parse_byte_range("bytes=-200", 1000) == (800, 999)
    assert plain_chat._parse_byte_range("bytes=1200-1300", 1000) == (-1, -1)
    assert plain_chat._parse_byte_range("bytes=0-abc", 1000) is None
    assert plain_chat._parse_byte_range("", 1000) is None


@pytest.mark.asyncio(loop_scope="session")
async def test_audio_video_upload_head_range_streaming_and_turn_parts(pool, media_clean, settings, monkeypatch) -> None:
    gw = Gateway()
    async with running(settings, monkeypatch, gw) as ac:
        fake = use_fake_brain(monkeypatch)
        mp4_bytes = b"\x00\x00\x00\x18ftypmp42video-payload"
        m4a_bytes = b"\x00\x00\x00\x18ftypM4A audio-payload"

        r_vid = await upload(ac, "clip.mp4", mp4_bytes)
        assert r_vid.status_code == 200, r_vid.text
        vid = r_vid.json()["file"]
        assert vid["mime"] == "video/mp4" and vid["kind"] == "video" and vid["size"] == len(mp4_bytes)

        r_aud = await upload(ac, "voice.m4a", m4a_bytes)
        assert r_aud.status_code == 200, r_aud.text
        aud = r_aud.json()["file"]
        assert aud["mime"] == "audio/mp4" and aud["kind"] == "audio" and aud["size"] == len(m4a_bytes)

        head = await ac.head(f"/api/chat/files/{vid['id']}")
        assert head.status_code == 200
        assert head.headers["accept-ranges"] == "bytes"
        assert head.headers["content-type"] == "video/mp4"
        assert head.headers["content-length"] == str(len(mp4_bytes))
        assert head.content == b""

        partial = await ac.get(f"/api/chat/files/{vid['id']}", headers={"Range": "bytes=4-11"})
        assert partial.status_code == 206
        assert partial.headers["content-range"] == f"bytes 4-11/{len(mp4_bytes)}"
        assert partial.content == mp4_bytes[4:12]

        bad_range = await ac.get(f"/api/chat/files/{vid['id']}", headers={"Range": "bytes=9999-10000"})
        assert bad_range.status_code == 416
        assert bad_range.headers["content-range"] == f"bytes */{len(mp4_bytes)}"

        tid = await new_thread(ac)
        ev = await turn(ac, fake, tid, "看看这段视频和录音", files=[vid["id"], aud["id"]])
        assert ev[0][2]["user"]["parts"] == [
            {"type": "text", "text": "看看这段视频和录音"},
            {"type": "file", "file_id": vid["id"], "name": "clip.mp4", "mime": "video/mp4", "chars": 0},
            {"type": "file", "file_id": aud["id"], "name": "voice.m4a", "mime": "audio/mp4", "chars": 0},
        ]
        async with server.state.pool.acquire() as c:
            words = await plain_chat.files_text(c, server.state.sealer, [vid["id"], aud["id"]])
        assert f"（音视频文件，类型 video/mp4，地址 /api/chat/files/{vid['id']}）" in words
        assert f"（音视频文件，类型 audio/mp4，地址 /api/chat/files/{aud['id']}）" in words


@pytest.mark.asyncio(loop_scope="session")
async def test_normalize_own_image_urls_in_bridge_stream_complete_and_plain_chat(pool, clean, settings, monkeypatch) -> None:
    """回归（2026-11-27 慢回合 ref / run #896）：虹夏把自拍/全身照写成裸同源链接时，写/流/读统一规整为相对 Markdown 图片，侧栏摘要不再截出半截 http。"""
    import json
    from types import SimpleNamespace
    from hakoniwa import http_core, nijika_bridge
    from hakoniwa.seal import Sealer

    origin = "https://hakoniwa.example.com"
    norm = lambda s: nijika_bridge.normalize_own_image_urls(s, origin=origin)  # noqa: E731

    # 1) 真实生产复现：裸完整同源链接、尖括号链接、裸相对路径、漏感叹号的 Markdown 链接、带域名的 Markdown 图片
    assert norm(f"喏，全身照来了。\n\n{origin}/api/nijika/drawings/36/image") == "喏，全身照来了。\n\n![画作](/api/nijika/drawings/36/image)"
    assert norm(f"看这张 <{origin}/api/nijika/drawings/36/image>") == "看这张 ![画作](/api/nijika/drawings/36/image)"
    assert norm("看这张 /api/nijika/drawings/34/image。") == "看这张 ![画作](/api/nijika/drawings/34/image)。"
    assert norm(f"[全身照]({origin}/api/nijika/drawings/36/image)") == "![全身照](/api/nijika/drawings/36/image)"
    assert norm("[看图](/api/nijika/drawings/35/image)") == "![看图](/api/nijika/drawings/35/image)"
    assert norm(f"![自拍]({origin}/api/nijika/drawings/36/image)") == "![自拍](/api/nijika/drawings/36/image)"
    assert norm(f"![存图]({origin}/api/chat/files/AbC_d-1)") == "![存图](/api/chat/files/AbC_d-1)"
    assert norm("![第二张](/api/nijika/drawings/35/image)") == "![第二张](/api/nijika/drawings/35/image)"

    # 2) 安全与边界：普通文件链接、外域地址、行内代码、代码块、路径穿越一律不碰
    assert norm("[报告.pdf](/api/chat/files/AbC_d-1)") == "[报告.pdf](/api/chat/files/AbC_d-1)"
    assert norm("https://evil.example/api/nijika/drawings/36/image") == "https://evil.example/api/nijika/drawings/36/image"
    assert norm("![外链](https://example.com/x.png)") == "![外链](https://example.com/x.png)"
    assert norm(f"`{origin}/api/nijika/drawings/36/image`") == f"`{origin}/api/nijika/drawings/36/image`"
    fenced = f"```\n{origin}/api/nijika/drawings/36/image\n```"
    assert norm(fenced) == fenced
    assert norm("![冒充](/api/chat/files/../../secrets)") == "![冒充](/api/chat/files/../../secrets)"

    # 3) 桥接结案写入：把裸同源画作地址在落库前就规整成 Markdown 图片
    seal = Sealer(settings.seal_key.get_secret_value())
    async with pool.acquire() as c:
        rid = await c.fetchval(
            "INSERT INTO butler_runs(job,trigger,model,status,input) VALUES('ask','owner','bridge','running',$1) RETURNING id",
            seal.seal("再来一个全身照吧"),
        )
        tid = await nijika_bridge.enqueue_task(c, seal, task_kind="user_chat", prompt="再来一个全身照吧", run_id=rid)
    brain = SimpleNamespace(live_runs={}, settings=SimpleNamespace(origin=origin))
    res = await nijika_bridge.complete_task(pool, seal, brain, {
        "task_id": tid, "run_id": rid, "status": "done",
        "reply": f"喏，把手机架远了点。\n\n{origin}/api/nijika/drawings/36/image",
    })
    assert res["ok"] is True
    async with pool.acquire() as c:
        saved = seal.open(await c.fetchval("SELECT summary FROM butler_runs WHERE id=$1", rid))
    assert saved == "喏，把手机架远了点。\n\n![画作](/api/nijika/drawings/36/image)"

    # 4) 历史已入库消息读出与侧栏预览同样规整（今晚 #835 / #864 无需迁库即刻内联看图）
    monkeypatch.setattr(http_core.state, "settings", SimpleNamespace(origin=origin), raising=False)
    stored_row = {
        "id": 864, "parent_id": 863, "role": "assistant", "speaker": "nijika", "model": "gpt-6.2-sol",
        "parts": seal.seal(json.dumps([{"type": "text", "text": f"喏。\n\n{origin}/api/nijika/drawings/36/image"}], ensure_ascii=False)),
        "status": "done", "error": "", "created_at": None,
    }
    msg = plain_chat._message(seal, stored_row)
    assert msg["parts"] == [{"type": "text", "text": "喏。\n\n![画作](/api/nijika/drawings/36/image)"}]
    assert plain_chat._preview_text(f"喏，给你看\n\n{origin}/api/nijika/drawings/36/image") == "喏，给你看 [图片]"
    assert plain_chat._preview_text("第二张来啦\n\n![自拍](/api/nijika/drawings/35/image)") == "第二张来啦 [图片]"


@pytest.mark.asyncio(loop_scope="session")
async def test_damaged_file_cannot_be_opened_or_revalidated(pool, media_clean, settings, monkeypatch, tmp_path):
    from hakoniwa import blobstore

    settings = settings.model_copy(update={"blob_dir": str(tmp_path)})
    async with running(settings, monkeypatch, Gateway()) as ac:
        raw = b"\x00\x00\x00\x18ftypmp42synthetic-test"
        fid = (await upload(ac, "synthetic.mp4", raw)).json()["file"]["id"]
        url = f"/api/chat/files/{fid}"
        key = await pool.fetchval("SELECT blob_key FROM chat_files WHERE id=$1", fid)
        path = blobstore.blob_path(key, "chat_files", blob_dir=tmp_path)
        sealed = path.read_bytes()
        etag = (await ac.get(url)).headers["etag"]
        for damaged in (b"", sealed[:-5], sealed[:-1] + bytes([sealed[-1] ^ 1])):
            path.write_bytes(damaged)
            for method, headers in [("GET", {}), ("HEAD", {}), ("GET", {"Range": "bytes=0-2"}),
                                    ("GET", {"If-None-Match": etag})]:
                res = await ac.request(method, url, headers=headers)
                assert res.status_code == 503 and res.headers["cache-control"] == "no-store"
                assert res.headers["content-type"] == "application/json; charset=utf-8"
                assert not {"etag", "content-disposition", "content-range"}.intersection(res.headers)
                if method == "HEAD":
                    assert not res.content
                else:
                    assert res.json() == {"error": "unavailable", "detail": "文件暂时无法读取，请稍后重试"}
        path.write_bytes(sealed)
        assert (await ac.get(url)).content == raw
        assert (await ac.get(url, headers={"If-None-Match": etag})).status_code == 304
        assert (await ac.head(url)).headers["content-length"] == str(len(raw))
        assert (await ac.get(url, headers={"Range": "bytes=-3"})).content == raw[-3:]
