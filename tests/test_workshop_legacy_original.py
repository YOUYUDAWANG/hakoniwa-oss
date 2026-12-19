"""Cross-check old chat columns, post-migration fallback and exact delivery identity."""

import pytest

from hakoniwa import bg_recall, blobstore, plain_chat, workshop_recall
from hakoniwa.seal import Sealer
from test_plain_chat import Gateway, running


@pytest.mark.asyncio(loop_scope="session")
async def test_legacy_receipt_and_fallback_integrity(pool, clean, settings, monkeypatch, tmp_path):
    seal = Sealer(settings.seal_key.get_secret_value())
    settings = settings.model_copy(update={"blob_dir": str(tmp_path)})
    raw = b"original copy"
    sealed = seal.seal_bytes(raw)
    key = blobstore.put(raw, "chat_files", sealer=seal, blob_dir=tmp_path)
    path = blobstore.blob_path(key, "chat_files", blob_dir=tmp_path)
    disk = path.read_bytes()
    fid = "test-legacy"
    parts = [{"type": "file", "file_id": fid, "name": "sample.txt"}]
    async with pool.acquire() as c, running(settings, monkeypatch, Gateway()) as ac:
        tid = await c.fetchval("INSERT INTO chat_threads DEFAULT VALUES RETURNING id")
        mid = await c.fetchval("""INSERT INTO chat_messages(thread_id,role,speaker,parts,status)
            VALUES ($1,'assistant','nijika',$2,'done') RETURNING id""", tid, plain_chat._seal_parts(seal, parts))
        await c.execute("""INSERT INTO her_reach_log (message_id,held,tell_class,sources,body,delivery_key)
            VALUES ($1,'','event','[]'::jsonb,'','legacy')""", mid)
        await c.execute("""INSERT INTO chat_files(id,name,mime,size) VALUES ($1,$2,'text/plain',$3)""",
                        fid, seal.seal("sample.txt"), len(raw))

        async def check(column, blob_key, *, candidate=True, readable=True):
            await c.execute("UPDATE chat_files SET data=$1, blob_key=$2 WHERE id=$3", column, blob_key, fid)
            with monkeypatch.context() as mp:
                def reject_read(*args, **kwargs):
                    pytest.fail("side polling must not read the attachment")
                mp.setattr(Sealer, "open_bytes", reject_read)
                mp.setattr(blobstore, "get", reject_read)
                for suffix in ("", "&collaboration=1"):
                    side = await ac.get(f"/api/chat/side?thread={tid}{suffix}")
                    assert side.status_code == 200
                    assert any(x.get("file_id") == fid for x in side.json()["made"]) is candidate
            bg = await bg_recall._verified_artifacts(
                c, seal, {"delivery_key": "legacy", "thread_id": tid}, {}, tmp_path)
            assert (bool(bg[0]), *bg[1:]) == (readable, int(not readable), 0, mid)
            files, missing, posted = await workshop_recall._delivered(
                c, seal, tid, "legacy", {"extra_parts": parts}, tmp_path)
            assert (bool(files), missing, posted) == (readable, int(not readable), mid)
            response = await ac.get(f"/api/chat/files/{fid}")
            if readable:
                assert response.status_code == 200 and response.content == raw
            else:
                assert response.status_code in (404, 503)
                assert raw not in response.content and key not in response.text

        path.unlink()
        for column in (raw, sealed):
            await check(column, None)  # old, before backfill
            await check(column, key)   # missing blob after backfill
        await check(b"", None, candidate=False, readable=False)
        await check(sealed[:-5], None, candidate=False, readable=False)
        # Stat cannot distinguish these from intact copies. Opening must verify.
        await check(sealed[:-1] + bytes([sealed[-1] ^ 1]), None, readable=False)
        wrong = b"X" * len(raw)
        for column in (wrong, seal.seal_bytes(wrong)):
            await check(column, key, readable=False)
        # A sealed file cut down to the legacy plaintext size is indistinguishable by stat.
        path.write_bytes(disk[:len(raw)])
        await check(None, key, readable=False)
        path.write_bytes(raw)
        await check(None, key)
        path.write_bytes(disk[:-1] + bytes([disk[-1] ^ 1]))
        await check(None, key, readable=False)
        # An existing corrupt primary is not missing: do not silently switch copies.
        path.write_bytes(disk[:-5])
        await check(sealed, key, candidate=False, readable=False)
        path.write_bytes(disk)
        await check(None, key)


@pytest.mark.asyncio(loop_scope="session")
async def test_chat_image_handoff_rejects_another_original_without_losing_its_neighbor(
    pool, clean, settings, monkeypatch, tmp_path
):
    import base64
    from io import BytesIO

    from PIL import Image

    from hakoniwa import atelier

    def png(color):
        buf = BytesIO()
        Image.new("RGB", (3, 5), color).save(buf, "PNG", compress_level=0)
        return buf.getvalue()

    seal = Sealer(settings.seal_key.get_secret_value())
    monkeypatch.setattr(blobstore, "get_settings", lambda: settings.model_copy(update={"blob_dir": str(tmp_path)}))
    original, neighbor = png("green"), png("orange")
    assert len(original) == len(neighbor) and original != neighbor
    key = blobstore.put(original, "chat_files", sealer=seal, blob_dir=tmp_path)
    ref = "/api/chat/files/first"
    async with pool.acquire() as c:
        # The missing primary's fallback is valid, but belongs to the other attachment.
        for fid, blob_key in (("first", key), ("second", None)):
            await c.execute("""INSERT INTO chat_files(id,name,mime,size,blob_key,data)
                VALUES ($1,$2,'image/png',$3,$4,$5)""", fid, seal.seal("same.png"),
                len(original), blob_key, seal.seal_bytes(neighbor))

        async def images():
            items = await plain_chat.files_images(c, seal, ["first", "second"], blob_dir=tmp_path)
            return [(item["attachment_id"], base64.b64decode(item["b64"])) for item in items]

        expected = [("first", original), ("second", neighbor)]
        assert await images() == expected
        blobstore.blob_path(key, "chat_files", blob_dir=tmp_path).unlink()
        assert await images() == expected[1:]
        with pytest.raises(atelier.AtelierError) as exc:
            await atelier.prepare_image(c, seal, ref)
        assert exc.value.status == 503
        blobstore.put(original, "chat_files", sealer=seal, blob_dir=tmp_path)
        assert await images() == expected
        assert (await atelier.prepare_image(c, seal, ref))["raw"] == original
