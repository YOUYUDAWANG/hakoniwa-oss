"""桥接上传产物的回读：只认带标记的文件，哈希一致、分段正确；用户聊天附件仍只有本人能取。"""

from __future__ import annotations

import base64
import hashlib
import io
import wave
from pathlib import Path

import pytest

from hakoniwa import nijika_artifacts, sense_distill, server
from hakoniwa.auth import create_key
from test_plain_chat import Gateway, running


def _wav(n_frames: int = 30000) -> bytes:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(44100)
        w.writeframes(bytes((i * 7 + i // 251) % 256 for i in range(n_frames * 2)))
    return buf.getvalue()


@pytest.mark.asyncio(loop_scope="session")
async def test_bridge_artifact_readback_hash_ranges_and_boundaries(pool, clean, settings, monkeypatch):
    gw = Gateway()
    raw = _wav()
    sha = hashlib.sha256(raw).hexdigest()
    async with running(settings, monkeypatch, gw) as ac:
        async with server.state.pool.acquire() as c:
            bridge_key = await create_key(c, "artifact-bridge", ["write", "nijika"])
            gb_key = await create_key(c, "artifact-grokbot", ["read", "write", "sealed"])
            weak_key = await create_key(c, "artifact-weak", ["read", "write"])
        h = lambda k: {"Authorization": f"Bearer {k}"}

        # 上传：响应里直接给稳定引用和整份 sha256
        up = await ac.post("/api/nijika/bridge/upload?name=X.wav", headers=h(gb_key), content=raw)
        assert up.status_code == 200, up.text
        j = up.json()
        fid = j["file_id"]
        assert j["sha256"] == sha and j["ref"] == f"chat_file:{fid}" and j["size"] == len(raw)
        async with server.state.pool.acquire() as c:
            row = await c.fetchrow("SELECT origin, sha256, uploaded_by FROM chat_files WHERE id=$1", fid)
        assert row["origin"] == "bridge_upload" and row["sha256"] == sha and row["uploaded_by"]

        # 信息口：size/sha256 与上传时一致，且和现算的一致
        info = await ac.get(f"/api/nijika/artifacts/{fid}", headers=h(gb_key))
        assert info.status_code == 200
        ij = info.json()
        assert ij["size"] == len(raw) and ij["sha256"] == sha and ij["sha256_match"] is True and ij["mime"] == "audio/wav"

        # 字节口：分段取完拼回去，整份 sha256 一致；每段的头与内容对得上
        got, off = bytearray(), 0
        while off < len(raw):
            r = await ac.get(f"/api/nijika/artifacts/{fid}/bytes?offset={off}&length=20000", headers=h(gb_key))
            assert r.status_code == 200
            assert r.headers["x-artifact-sha256"] == sha and r.headers["x-artifact-size"] == str(len(raw))
            assert r.headers["x-range-sha256"] == hashlib.sha256(r.content).hexdigest()
            assert int(r.headers["x-range-start"]) == off and len(r.content) <= 20000
            assert r.content == raw[off:off + 20000]
            got += r.content
            off += len(r.content)
        assert bytes(got) == raw and hashlib.sha256(bytes(got)).hexdigest() == sha
        past_end = await ac.get(f"/api/nijika/artifacts/{fid}/bytes?offset={len(raw) + 10}", headers=h(gb_key))
        assert past_end.status_code == 200 and past_end.content == b"" and past_end.headers["x-range-start"] == str(len(raw))
        assert (await ac.get(f"/api/nijika/artifacts/{fid}/bytes?offset=abc", headers=h(gb_key))).status_code == 400
        assert (await ac.get("/api/nijika/artifacts/no-such-id", headers=h(gb_key))).status_code == 404

        # 虹夏的读法（recall file_id → file_segment）：音频走字节分支，窗口有上限，拼回来哈希一致
        async with server.state.pool.acquire() as c:
            seg = await sense_distill.file_segment(c, server.state.sealer, fid, 0, None)
            assert seg["ok"] is True and seg["sha256"] == sha and seg["size"] == len(raw)
            assert (seg["start"], seg["end"]) == (0, nijika_artifacts.DEFAULT_TOOL_WINDOW)
            assert base64.b64decode(seg["bytes_b64"]) == raw[:seg["end"]]
            assert seg["range_sha256"] == hashlib.sha256(raw[:seg["end"]]).hexdigest()
            big = await sense_distill.file_segment(c, server.state.sealer, f"chat_file:{fid}", 100, 10**9)
            assert (big["start"], big["end"]) == (100, 100 + nijika_artifacts.MAX_TOOL_WINDOW)
            assert base64.b64decode(big["bytes_b64"]) == raw[100:big["end"]]
            pieces, pos = bytearray(), 0
            while pos < len(raw):
                s = await sense_distill.file_segment(c, server.state.sealer, fid, pos, None)
                pieces += base64.b64decode(s["bytes_b64"])
                pos = s["end"]
            assert hashlib.sha256(bytes(pieces)).hexdigest() == sha

        # 越权：没有 write+sealed（或 nijika）的钥匙读不了；产物 id 在 /api/chat/files 上仍然只有本人能取
        assert (await ac.get(f"/api/nijika/artifacts/{fid}", headers=h(weak_key))).status_code == 403
        assert (await ac.get(f"/api/nijika/artifacts/{fid}/bytes", headers=h(weak_key))).status_code == 403
        assert (await ac.get(f"/api/chat/files/{fid}", headers=h(gb_key))).status_code == 403
        assert (await ac.get(f"/api/chat/files/{fid}")).status_code == 200  # 本人（dev_owner）照旧

        # 用户自己在聊天里发的音频：没有标记，字节口、信息口、虹夏的读法全部拒绝；原来的 owner_only 口不变
        mine = await ac.post("/api/chat/files?name=private.wav", content=_wav(2000))
        assert mine.status_code == 200, mine.text
        mid = mine.json()["file"]["id"]
        for path in (f"/api/nijika/artifacts/{mid}", f"/api/nijika/artifacts/{mid}/bytes"):
            _r = await ac.get(path, headers=h(gb_key)); assert _r.status_code == 403, (path, _r.status_code, _r.text[:200])
            assert (await ac.get(path, headers=h(bridge_key))).status_code == 403
        assert (await ac.get(f"/api/chat/files/{mid}", headers=h(gb_key))).status_code == 403
        assert (await ac.post("/api/chat/files?name=x.wav", headers=h(gb_key), content=_wav(100))).status_code == 403
        async with server.state.pool.acquire() as c:
            assert await c.fetchval("SELECT origin FROM chat_files WHERE id=$1", mid) is None
            with pytest.raises(PermissionError, match="403"):
                await sense_distill.file_segment(c, server.state.sealer, mid, 0, 100)
            with pytest.raises(PermissionError, match="403"):
                await sense_distill.file_segment(c, server.state.sealer, f"chat_file:{mid}", 0, None)

        # 没标记的非音视频文件仍按原来的文字摘录读（行为不变）
        txt = await ac.post("/api/chat/files?name=note.txt", content="你好，底鼓".encode())
        tid = txt.json()["file"]["id"]
        async with server.state.pool.acquire() as c:
            t = await sense_distill.file_segment(c, server.state.sealer, tid, 0, None)
        assert t["ok"] is True and t["excerpt"] == "你好，底鼓"


@pytest.mark.asyncio(loop_scope="session")
async def test_untrusted_turn_reads_only_bridge_audio_not_user_files(pool, clean, settings, monkeypatch):
    """外部 agent 发起的回合（trusted_input=False）：recall 只放行桥接打标的音频；用户附件和其它文件仍是 403。"""
    from hakoniwa import nijika_bridge, nijika_mcp
    from hakoniwa.auth import Principal

    gw = Gateway()
    raw = _wav(8000)
    sha = hashlib.sha256(raw).hexdigest()
    async with running(settings, monkeypatch, gw) as ac:
        async with server.state.pool.acquire() as c:
            gb_key = await create_key(c, "untrusted-grokbot", ["read", "write", "sealed"])
        h = {"Authorization": f"Bearer {gb_key}"}
        up = await ac.post("/api/nijika/bridge/upload?name=X.wav&deliver=research_artifact", headers=h, content=raw)
        assert up.status_code == 200, up.text
        fid = up.json()["file_id"]
        async with server.state.pool.acquire() as c:
            assert await c.fetchval("SELECT origin FROM chat_files WHERE id=$1", fid) == "research_artifact"
        # 没声明交付的普通桥接上传（虹夏自己回复里的音频走这条）：标记是 bridge_upload，不可信回合读不到；deliver 写别的值直接拒
        plain = await ac.post("/api/nijika/bridge/upload?name=reply.wav", headers=h, content=_wav(500))
        plain_id = plain.json()["file_id"]
        async with server.state.pool.acquire() as c:
            assert await c.fetchval("SELECT origin FROM chat_files WHERE id=$1", plain_id) == "bridge_upload"
        bad = await ac.post("/api/nijika/bridge/upload?name=z.wav&deliver=anything", headers=h, content=_wav(100))
        assert bad.status_code == 400, bad.text
        # 桥接上传的非音频（比如她回执里带的文档）：打标但不是音频，不在放行范围
        doc = await ac.post("/api/nijika/bridge/upload?name=report.txt&deliver=research_artifact", headers=h, content="synthetic report".encode())
        doc_id = doc.json()["file_id"]
        mine_wav = (await ac.post("/api/chat/files?name=private.wav", content=_wav(500))).json()["file"]["id"]
        mine_txt = (await ack_txt(ac)).json()["file"]["id"]

        her = Principal(kind="key", name="nijika-test", scopes=frozenset({"read", "sealed", "nijika"}), via="test")
        st = server.state

        async def recall(file_id, start=0, end=None):
            return await nijika_mcp.nijika_recall_op(st, her, query="", file_id=file_id, seg_start=start, seg_end=end)

        async def turn_ctx(*a, **k):
            return {"trusted_input": False, "scope": "", "actor": "key:grokbot", "caller_scopes": frozenset({"read", "sealed"})}
        monkeypatch.setattr(nijika_bridge, "active_turn_context", turn_ctx)

        # 不可信回合：桥接音频读得到，哈希、大小一致，分段拼回哈希一致
        seg = await recall(f"chat_file:{fid}", 0, 4000)
        assert seg["ok"] is True and seg["sha256"] == sha and seg["size"] == len(raw) and seg["trust"] == "research_artifact"
        assert base64.b64decode(seg["bytes_b64"]) == raw[:4000]
        pieces, pos = bytearray(), 0
        while pos < len(raw):
            s = await recall(fid, pos, pos + nijika_artifacts.MAX_TOOL_WINDOW)
            pieces += base64.b64decode(s["bytes_b64"])
            pos = s["end"]
        assert hashlib.sha256(bytes(pieces)).hexdigest() == sha

        # 其它一律照旧 403：用户聊天音频、用户文档、桥接的非音频、不存在的编号、录音/微信原文口
        for other in (mine_wav, f"chat_file:{mine_wav}", mine_txt, doc_id, plain_id, f"chat_file:{plain_id}", "no-such-id"):
            with pytest.raises(PermissionError, match="403 当前回合不能读取密封原文"):
                await recall(other)
        with pytest.raises(PermissionError, match="403 当前回合不能读取密封原文"):
            await nijika_mcp.nijika_recall_op(st, her, query="", recording_id="any", seg_start=0, seg_end=10)
        with pytest.raises(PermissionError, match="403 当前回合不能读取密封原文"):
            await nijika_mcp.nijika_recall_op(st, her, query="", wechat_session_id=1, seg_start=0, seg_end=10)

        # 后续合法唤醒：规则只看文件自己的标记，不看这一回合是谁发起的（定时唤醒、别的外部 key 发起都一样读得到）
        for actor in ("scheduled:wake", "key:someone-else"):
            async def later_ctx(*a, _actor=actor, **k):
                return {"trusted_input": False, "scope": "", "actor": _actor, "caller_scopes": frozenset({"read", "sealed"})}
            monkeypatch.setattr(nijika_bridge, "active_turn_context", later_ctx)
            again = await recall(fid, 0, 100)
            assert again["ok"] is True and again["sha256"] == sha

        # 一级回溯（X/Y 路径）：PR21 时期留下的旧标记行（bridge_upload、key:grokbot 的音频）经 215 迁移回填后，之后的唤醒仍取得回；
        # 其它上传者的旧行、非音频旧行不被回填，不可信回合照旧读不到
        legacy_sql = (Path(nijika_artifacts.__file__).parent / "migrations" / "215_research_artifact_origin.sql").read_text()
        async with server.state.pool.acquire() as c:
            ids = {}
            for name, mime, who in (("xy", "audio/wav", "key:grokbot"), ("daemon", "audio/wav", "key:nijika-home-out"), ("doc", "text/plain", "key:grokbot")):
                ids[name] = f"legacy-{name}"
                await c.execute(
                    "INSERT INTO chat_files(id, name, mime, size, data, text, origin, uploaded_by) VALUES($1, $2, $3, 1, $4, '', 'bridge_upload', $5)",
                    ids[name], st.sealer.seal(name), mime, b"x", who,
                )
            await c.execute("UPDATE chat_files SET origin='bridge_upload' WHERE id=$1", plain_id)
            before = await nijika_artifacts.readable_in_untrusted_turn(c, ids["xy"])
            await c.execute(legacy_sql)
            await c.execute(legacy_sql)  # 幂等
            after = {k: await nijika_artifacts.readable_in_untrusted_turn(c, v) for k, v in ids.items()}
            assert await nijika_artifacts.readable_in_untrusted_turn(c, plain_id) is False
        assert before is False and after == {"xy": True, "daemon": False, "doc": False}

        # 回合已结束/无效：音频也不放行；工作分舱：同样不放行
        async def invalid_ctx(*a, **k):
            return {"_invalid_turn": True, "trusted_input": False, "caller_scopes": frozenset()}
        monkeypatch.setattr(nijika_bridge, "active_turn_context", invalid_ctx)
        with pytest.raises(PermissionError, match="403 无效或已结束"):
            await recall(fid)

        async def work_ctx(*a, **k):
            return {"trusted_input": False, "scope": "work", "caller_scopes": frozenset({"read", "sealed"})}
        monkeypatch.setattr(nijika_bridge, "active_turn_context", work_ctx)
        with pytest.raises(PermissionError, match="工作分舱"):
            await recall(fid)

        # 没有 sealed 的调用方：音频也不放行
        async def plain_ctx(*a, **k):
            return {"trusted_input": False, "scope": "", "caller_scopes": frozenset({"read"})}
        monkeypatch.setattr(nijika_bridge, "active_turn_context", plain_ctx)
        with pytest.raises(PermissionError):
            await nijika_mcp.nijika_recall_op(st, Principal(kind="key", name="plain", scopes=frozenset({"read"}), via="test"),
                                              query="", file_id=fid)


async def ack_txt(ac):
    return await ac.post("/api/chat/files?name=note.txt", content="我的私人笔记".encode())


@pytest.mark.asyncio(loop_scope="session")
async def test_corrupt_bridge_artifact_is_unavailable_only_after_origin_check(pool, clean, settings, monkeypatch, tmp_path):
    from hakoniwa import blobstore

    settings = settings.model_copy(update={"blob_dir": str(tmp_path)})
    async with running(settings, monkeypatch, Gateway()) as ac:
        async with pool.acquire() as c:
            key = await create_key(c, "artifact-test", ["write", "nijika"])
        headers = {"Authorization": f"Bearer {key}"}
        raw = _wav(100)
        response = await ac.post("/api/nijika/bridge/upload?name=test.wav", headers=headers, content=raw)
        fid = response.json()["file_id"]
        url = f"/api/nijika/artifacts/{fid}"
        path = blobstore.blob_path(response.json()["sha256"], "chat_files", blob_dir=tmp_path)
        path.write_bytes(b"")
        assert (await ac.get(f"/api/chat/files/{fid}", headers=headers)).status_code == 403
        for suffix in ("", "/bytes"):
            res = await ac.get(url + suffix, headers=headers)
            assert res.status_code == 503 and res.json()["error"] == "unavailable"
            assert res.headers["content-type"] == "application/json; charset=utf-8"
        async with pool.acquire() as c:
            assert await sense_distill.file_segment(c, server.state.sealer, fid, 0, 1, blob_dir=str(tmp_path)) == {
                "ok": False, "error": "unavailable"}
            await c.execute("UPDATE chat_files SET origin=NULL WHERE id=$1", fid)
        assert (await ac.get(url + "/bytes", headers=headers)).status_code == 403
