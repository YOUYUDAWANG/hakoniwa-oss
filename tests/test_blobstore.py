"""阶段 4.3：blobstore 加密大对象存储与分表双读/回填测试。"""

from __future__ import annotations

import hashlib
import io
import os
import stat
from pathlib import Path

import pytest
from PIL import Image

from hakoniwa import blobstore, nijika_drawings
from hakoniwa.seal import Sealer


def _sample_png(color: tuple[int, int, int] = (240, 180, 90)) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (16, 16), color).save(buf, format="PNG")
    return buf.getvalue()


def test_blobstore_put_get_exists_size_and_corrupt_check(settings, tmp_path: Path):
    sealer = Sealer(settings.seal_key.get_secret_value())
    bdir = tmp_path / "blobs"
    raw = _sample_png()
    expected_key = hashlib.sha256(raw).hexdigest()

    key1 = blobstore.put(raw, "nijika_drawings", sealer=sealer, blob_dir=bdir)
    assert key1 == expected_key
    assert blobstore.exists(key1, "nijika_drawings", blob_dir=bdir)
    p = blobstore.blob_path(key1, "nijika_drawings", blob_dir=bdir)
    assert stat.S_IMODE(os.stat(p).st_mode) == 0o600
    assert blobstore.size(key1, "nijika_drawings", blob_dir=bdir) > len(raw)
    assert p.read_bytes().startswith(b"enc:v1:")
    assert blobstore.get(key1, "nijika_drawings", sealer=sealer, blob_dir=bdir) == raw

    # 同内容不重写（mtime 不变）
    mtime1 = p.stat().st_mtime_ns
    key2 = blobstore.put(raw, "nijika_drawings", sealer=sealer, blob_dir=bdir)
    assert key2 == key1
    assert p.stat().st_mtime_ns == mtime1

    # 损坏内容检测（重加密不同字节放进同名 key 文件）
    p.write_bytes(sealer.seal_bytes(b"tampered"))
    with pytest.raises(blobstore.BlobCorruptError):
        blobstore.get(key1, "nijika_drawings", sealer=sealer, blob_dir=bdir)


@pytest.mark.asyncio(loop_scope="session")
async def test_nijika_drawings_dual_read_and_backfill(pool, clean, settings, tmp_path: Path):
    sealer = Sealer(settings.seal_key.get_secret_value())
    bdir = tmp_path / "blobs"
    raw_old = _sample_png((10, 20, 30))
    raw_new = _sample_png((40, 50, 60))

    async with pool.acquire() as conn:
        # 1. 老行：仅有 image 列，无 blob_key
        old_id = await conn.fetchval(
            """INSERT INTO nijika_drawings (prompt, note, model, size, content_type, image, created_by)
               VALUES ($1, '', 'm', '1024x1024', 'image/png', $2, 'owner') RETURNING id""",
            sealer.seal("old drawing"),
            raw_old,
        )
        # 2. 新行：只写 blob_key 与 nbytes，image 为 NULL
        new_key = await blobstore.put_async(raw_new, "nijika_drawings", sealer=sealer, blob_dir=bdir)
        new_id = await conn.fetchval(
            """INSERT INTO nijika_drawings (prompt, note, model, size, content_type, image, blob_key, nbytes, created_by)
               VALUES ($1, '', 'm', '1024x1024', 'image/png', NULL, $2, $3, 'owner') RETURNING id""",
            sealer.seal("new drawing"),
            new_key,
            len(raw_new),
        )

        # 双读验证
        r_old = dict(await conn.fetchrow("SELECT image, blob_key FROM nijika_drawings WHERE id = $1", old_id))
        r_new = dict(await conn.fetchrow("SELECT image, blob_key FROM nijika_drawings WHERE id = $1", new_id))
        assert await nijika_drawings.read_image_bytes(r_old, sealer, blob_dir=bdir) == raw_old
        assert await nijika_drawings.read_image_bytes(r_new, sealer, blob_dir=bdir) == raw_new

        # recent() 正确返回新老两行的 bytes
        rec = await nijika_drawings.recent(conn, sealer, limit=10)
        by_id = {d["id"]: d for d in rec["drawings"]}
        assert by_id[old_id]["bytes"] == len(raw_old)
        assert by_id[new_id]["bytes"] == len(raw_new)

        # 逐行回填：老行写入 blob_key 且原 image 列保留不清空；二次跑幂等
        st1 = await blobstore.backfill_table(conn, sealer, "nijika_drawings", blob_dir=bdir)
        assert st1 == {"written": 1, "verified": 1, "skipped": 0}
        r_old_after = await conn.fetchrow("SELECT image, blob_key, nbytes FROM nijika_drawings WHERE id = $1", old_id)
        assert r_old_after["blob_key"] == hashlib.sha256(raw_old).hexdigest()
        assert bytes(r_old_after["image"]) == raw_old   # 不清空原列！
        assert r_old_after["nbytes"] == len(raw_old)

        st2 = await blobstore.backfill_table(conn, sealer, "nijika_drawings", blob_dir=bdir)
        assert st2 == {"written": 0, "verified": 0, "skipped": 0}


@pytest.mark.asyncio(loop_scope="session")
async def test_atelier_images_dual_read_write_and_backfill(pool, clean, settings, tmp_path: Path):
    from hakoniwa import atelier

    sealer = Sealer(settings.seal_key.get_secret_value())
    bdir = tmp_path / "blobs"
    raw_old = _sample_png((11, 22, 33))
    raw_new = _sample_png((44, 55, 66))

    async with pool.acquire() as conn:
        # 新写入：只写 blob_key/thumb_blob_key，不写 image/thumb 列
        stored = await atelier.store_image(conn, raw_new, actor="owner", sealer=sealer, blob_dir=str(bdir))
        row_new = await conn.fetchrow("SELECT image, thumb, blob_key, thumb_blob_key FROM atelier_images WHERE id = $1", stored["id"])
        assert row_new["image"] is None and row_new["thumb"] is None
        assert row_new["blob_key"] == hashlib.sha256(raw_new).hexdigest()
        assert row_new["thumb_blob_key"]

        # 双读新行
        from types import SimpleNamespace
        fake_st = SimpleNamespace(sealer=sealer, settings=SimpleNamespace(blob_dir=str(bdir)))
        got_orig = await atelier.image_bytes(conn, stored["id"], thumb=False, state=fake_st)
        got_thumb = await atelier.image_bytes(conn, stored["id"], thumb=True, state=fake_st)
        assert got_orig and got_orig[0] == raw_new
        assert got_thumb and got_thumb[1] == "image/webp"

        # 老行：仅写原 image/thumb 列，回填后双读且不清空旧列
        old_id = await conn.fetchval(
            """INSERT INTO atelier_images(role, content_type, image, thumb, width, height, nbytes, created_by)
               VALUES ('upload', 'image/png', $1, $2, 16, 16, $3, 'owner') RETURNING id""",
            raw_old, atelier.make_thumb(raw_old), len(raw_old),
        )
        bf = await blobstore.backfill_table(conn, sealer, "atelier_images", blob_dir=bdir)
        assert bf["written"] == 2 and bf["verified"] == 2
        row_old = await conn.fetchrow("SELECT image, thumb, blob_key, thumb_blob_key FROM atelier_images WHERE id = $1", old_id)
        assert row_old["blob_key"] == hashlib.sha256(raw_old).hexdigest()
        assert row_old["thumb_blob_key"]
        assert bytes(row_old["image"]) == raw_old   # 不清空原列！


@pytest.mark.asyncio(loop_scope="session")
async def test_music_song_art_dual_read_and_backfill(pool, clean, settings, tmp_path: Path):
    from types import SimpleNamespace
    from hakoniwa import music_song_art

    sealer = Sealer(settings.seal_key.get_secret_value())
    bdir = tmp_path / "blobs"
    fake_st = SimpleNamespace(sealer=sealer, settings=SimpleNamespace(blob_dir=str(bdir)))
    raw_old = _sample_png((70, 80, 90))
    raw_new = _sample_png((100, 110, 120))

    async with pool.acquire() as conn:
        # 老行：只写 image 列
        await conn.execute(
            """INSERT INTO music_song_art (song_id, variant, title, status, source, content_type, image)
               VALUES ('s-old', 'song-auto', 'Old Song', 'ready', 'generated', 'image/png', $1)""",
            raw_old,
        )
        # 新行：只写 blob_key，image 为 NULL
        new_key = await blobstore.put_async(raw_new, "music_song_art", sealer=sealer, blob_dir=bdir)
        await conn.execute(
            """INSERT INTO music_song_art (song_id, variant, title, status, source, content_type, image, blob_key)
               VALUES ('s-new', 'song-auto', 'New Song', 'ready', 'generated', 'image/png', NULL, $1)""",
            new_key,
        )

        got_old = await music_song_art.image_bytes(conn, "s-old", "song-auto", state=fake_st)
        got_new = await music_song_art.image_bytes(conn, "s-new", "song-auto", state=fake_st)
        assert got_old == (raw_old, "image/png")
        assert got_new == (raw_new, "image/png")

        # 复合主键 (song_id, variant) 逐行回填，原 image 列保留
        bf = await blobstore.backfill_table(conn, sealer, "music_song_art", blob_dir=bdir)
        assert bf == {"written": 1, "verified": 1, "skipped": 0}
        r_old = await conn.fetchrow(
            "SELECT image, blob_key FROM music_song_art WHERE song_id = 's-old' AND variant = 'song-auto'"
        )
        assert r_old["blob_key"] == hashlib.sha256(raw_old).hexdigest()
        assert bytes(r_old["image"]) == raw_old

        # 幂等
        bf2 = await blobstore.backfill_table(conn, sealer, "music_song_art", blob_dir=bdir)
        assert bf2 == {"written": 0, "verified": 0, "skipped": 0}


@pytest.mark.asyncio(loop_scope="session")
async def test_space_wallpaper_dual_read_rollback_and_backfill(pool, clean, settings, tmp_path: Path):
    from hakoniwa import space_wallpaper

    sealer = Sealer(settings.seal_key.get_secret_value())
    bdir = tmp_path / "blobs"
    raw_old = _sample_png((15, 25, 35))
    raw_prev = _sample_png((45, 55, 65))
    raw_new = _sample_png((75, 85, 95))

    async with pool.acquire() as conn:
        # 1. 老行：image 和 previous_image 都在库里，回填后双列都有 blob_key 且旧列保留
        await conn.execute(
            """INSERT INTO space_wallpaper (id, image, content_type, updated_at, updated_by,
                                            previous_image, previous_content_type, previous_updated_at, previous_updated_by)
               VALUES (1, $1, 'image/png', now(), 'old', $2, 'image/png', now() - interval '1 hour', 'prev')""",
            raw_old, raw_prev,
        )
        bf = await blobstore.backfill_table(conn, sealer, "space_wallpaper", blob_dir=bdir)
        assert bf == {"written": 2, "verified": 2, "skipped": 0}
        r = await conn.fetchrow("SELECT image, blob_key, nbytes, previous_image, previous_blob_key, previous_nbytes FROM space_wallpaper WHERE id = 1")
        assert r["blob_key"] == hashlib.sha256(raw_old).hexdigest()
        assert r["previous_blob_key"] == hashlib.sha256(raw_prev).hexdigest()
        assert bytes(r["image"]) == raw_old and bytes(r["previous_image"]) == raw_prev
        assert r["nbytes"] == len(raw_old) and r["previous_nbytes"] == len(raw_prev)

        # 2. 新写一张壁纸：image=NULL、blob_key 有值，旧图退到 previous_*，回退可恢复
        out = await space_wallpaper.put_image(conn, raw_new, actor="nijika", sealer=sealer, blob_dir=str(bdir))
        assert out["ok"] and out["has_previous"] and out["bytes"] == len(raw_new)
        got = await space_wallpaper.current_bytes(conn, sealer=sealer, blob_dir=str(bdir))
        assert got == (raw_new, "image/png")
        r2 = await conn.fetchrow("SELECT image, blob_key FROM space_wallpaper WHERE id = 1")
        assert r2["image"] is None and r2["blob_key"] == hashlib.sha256(raw_new).hexdigest()

        rb = await space_wallpaper.rollback_image(conn, actor="nijika")
        assert rb["ok"] and rb["restored"]
        got_rb = await space_wallpaper.current_bytes(conn, sealer=sealer, blob_dir=str(bdir))
        assert got_rb == (raw_old, "image/png")


@pytest.mark.asyncio(loop_scope="session")
async def test_chat_files_dual_read_and_backfill(pool, clean, settings, tmp_path: Path):
    import base64
    from hakoniwa import plain_chat

    sealer = Sealer(settings.seal_key.get_secret_value())
    bdir = tmp_path / "blobs"
    raw_old = _sample_png((12, 34, 56))
    raw_new = _sample_png((65, 43, 21))

    async with pool.acquire() as conn:
        # 1. 老行：data 列存的是 sealer.seal_bytes 密文，无 blob_key
        await conn.execute(
            """INSERT INTO chat_files(id, name, mime, size, data, text)
               VALUES ('cf-old', $1, 'image/png', $2, $3, $4)""",
            sealer.seal("old.png"), len(raw_old), sealer.seal_bytes(raw_old), sealer.seal(""),
        )
        # 2. 新行：data 为 NULL，blob_key 存内容寻址哈希
        new_key = await blobstore.put_async(raw_new, "chat_files", sealer=sealer, blob_dir=bdir)
        await conn.execute(
            """INSERT INTO chat_files(id, name, mime, size, data, blob_key, text)
               VALUES ('cf-new', $1, 'image/png', $2, NULL, $3, $4)""",
            sealer.seal("new.png"), len(raw_new), new_key, sealer.seal(""),
        )

        # files_images 双读新老两行
        imgs = await plain_chat.files_images(conn, sealer, ["cf-old", "cf-new"], blob_dir=str(bdir))
        by_id = {x["attachment_id"]: base64.b64decode(x["b64"]) for x in imgs}
        assert by_id == {"cf-old": raw_old, "cf-new": raw_new}

        # 回填：老行先解密旧 data 再写入加密 blobstore，原 data 列保留不清空
        bf = await blobstore.backfill_table(conn, sealer, "chat_files", blob_dir=bdir)
        assert bf == {"written": 1, "verified": 1, "skipped": 0}
        row = await conn.fetchrow("SELECT data, blob_key FROM chat_files WHERE id = 'cf-old'")
        assert row["blob_key"] == hashlib.sha256(raw_old).hexdigest()
        assert sealer.open_bytes(bytes(row["data"])) == raw_old
        assert blobstore.get(row["blob_key"], "chat_files", sealer=sealer, blob_dir=bdir) == raw_old

        # 幂等
        bf2 = await blobstore.backfill_table(conn, sealer, "chat_files", blob_dir=bdir)
        assert bf2 == {"written": 0, "verified": 0, "skipped": 0}


@pytest.mark.asyncio(loop_scope="session")
async def test_music_cover_cache_writes_disk_not_db(pool, clean, settings, tmp_path: Path):
    from types import SimpleNamespace
    import httpx
    from hakoniwa import music, music_media

    cover_dir = tmp_path / "covers"
    fake_settings = SimpleNamespace(cover_cache_dir=str(cover_dir), navidrome_db="")
    sample = _sample_png((200, 100, 50))
    fetches = {"n": 0}

    class FakeClient:
        async def cover(self, cid: str, size: int):
            raise music.MusicError("miss")

        async def album(self, ident: str):
            return {"album": {"name": "TestAlbum", "artist": "TestArtist"}}

    def handler(req: httpx.Request) -> httpx.Response:
        if "itunes.apple.com" in str(req.url):
            return httpx.Response(200, json={"results": [{"collectionName": "TestAlbum", "artistName": "TestArtist", "artworkUrl100": "https://is1-ssl.mzstatic.com/image/thumb/a.png"}]})
        if "music.163.com" in str(req.url):
            return httpx.Response(200, json={"result": {"albums": []}})
        if req.url.host == "is1-ssl.mzstatic.com":
            fetches["n"] += 1
            return httpx.Response(200, content=sample, headers={"content-type": "image/png"})
        return httpx.Response(404)

    transport = httpx.MockTransport(handler)
    raw1, ct1 = await music_media.resolve_cover(
        pool, FakeClient(), "al-disk1", 300,
        settings=fake_settings, media_transport=transport, external_enabled=True,
    )
    assert raw1 == sample and ct1 == "image/png" and fetches["n"] == 1

    # 表里 image 必须为 NULL，文件已落本地磁盘
    async with pool.acquire() as conn:
        row = await conn.fetchrow("SELECT content_type, image FROM music_cover_cache WHERE cache_key = 'al:disk1'")
    assert row["content_type"] == "image/png" and row["image"] is None
    assert music_media._cover_cache_path("al:disk1", fake_settings).read_bytes() == sample

    # 二次命中直接从磁盘读，不再发网络请求
    raw2, ct2 = await music_media.resolve_cover(
        pool, FakeClient(), "al-disk1", 300,
        settings=fake_settings, media_transport=transport, external_enabled=True,
    )
    assert raw2 == sample and ct2 == "image/png" and fetches["n"] == 1
