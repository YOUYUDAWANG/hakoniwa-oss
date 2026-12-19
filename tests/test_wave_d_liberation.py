"""Wave D 回归测试：画桌入队统一收口、曲绘与虹夏画廊零拷贝引用 atelier_image_id（不再双份存图）。"""
from __future__ import annotations

import io
from types import SimpleNamespace

import pytest
from PIL import Image

from hakoniwa import atelier, music_song_art, nijika_drawings
from hakoniwa.seal import Sealer, new_key


def _png_bytes(color: tuple[int, int, int] = (255, 220, 120)) -> bytes:
    img = Image.new("RGB", (64, 40), color)
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


@pytest.mark.asyncio(loop_scope="session")
async def test_enqueue_work_version_creates_then_appends_version(pool, clean):
    sealer = Sealer(new_key())
    segs1 = atelier.normalize_segments({"subject": "黄昏海边电车站台"})
    segs2 = atelier.normalize_segments({"subject": "雨后初晴电车站台"})
    params = dict(atelier.DEFAULT_PARAMS, size="1536x1024", quality="high", n=1)
    async with pool.acquire() as conn:
        w1, v1 = await atelier.enqueue_work_version(
            conn, sealer, existing_work_id=None, title="曲绘测试", author="song_art",
            segments=segs1, params=params, refs=[], actor="owner", purpose="image.song_art", note="初版",
        )
        w2, v2 = await atelier.enqueue_work_version(
            conn, sealer, existing_work_id=w1, title="曲绘测试", author="song_art",
            segments=segs2, params=params, refs=[], actor="owner", purpose="image.song_art", note="重画",
        )
        author = await conn.fetchval("SELECT author FROM atelier_works WHERE id = $1", w1)
        parent = await conn.fetchval("SELECT parent_id FROM atelier_versions WHERE id = $1", v2)
        job_cnt = await conn.fetchval("SELECT count(*) FROM atelier_jobs WHERE version_id IN ($1, $2)", v1, v2)
    assert w1 == w2 and v2 != v1 and author == "song_art" and parent == v1 and job_cnt == 2


@pytest.mark.asyncio(loop_scope="session")
async def test_song_art_and_nijika_drawings_zero_copy_from_atelier_images(pool, clean, tmp_path, monkeypatch):
    sealer = Sealer(new_key())
    settings = SimpleNamespace(blob_dir=str(tmp_path / "blobs"))
    st = SimpleNamespace(pool=pool, sealer=sealer, settings=settings)
    raw = _png_bytes((240, 180, 90))

    async def _no_gphotos(*_a, **_k):
        return None

    monkeypatch.setattr(music_song_art, "_upload_song_art_gphotos", _no_gphotos)

    async with pool.acquire() as conn:
        w_id, v_id = await atelier.enqueue_work_version(
            conn, sealer, existing_work_id=None, title="青春コンプレックス", author="song_art",
            segments=atelier.normalize_segments({"subject": "舞台灯光"}),
            params=dict(atelier.DEFAULT_PARAMS, size="1536x1024", quality="high", n=1),
            refs=[], actor="owner", purpose="image.song_art",
        )
        stored = await atelier.store_image(
            conn, raw, actor="owner", role="result", version_id=v_id, model="m", sent_size="1536x1024",
            prompt="舞台灯光", sealer=sealer, blob_dir=settings.blob_dir,
        )
        img_id = int(stored["id"])
        await conn.execute(
            """INSERT INTO music_song_art
               (song_id, variant, album_id, title, artist, album, content_type, prompt, source, origin_song_id, status, error, atelier_work_id)
               VALUES ('s-zero-1', 'song-auto', 'alb-1', '青春', '結束バンド', '专辑', '', '', 'generated', '', 'pending', '', $1)""",
            w_id,
        )

    # 1) 曲绘完成回调：零拷贝只存 atelier_image_id，不再向 music_song_art 写第二份 image/blob_key
    await music_song_art.on_atelier_job_finished(st, version_id=v_id, image_id=img_id)
    async with pool.acquire() as conn:
        row = await conn.fetchrow("SELECT image, blob_key, atelier_image_id, status FROM music_song_art WHERE song_id = 's-zero-1'")
        assert row["status"] == "ready" and row["atelier_image_id"] == img_id
        assert row["image"] is None and row["blob_key"] is None
        status = await music_song_art.status_of(conn, "s-zero-1", "song-auto")
        assert status["ok"] is True and status["mode"] == "art"
        got = await music_song_art.image_bytes(conn, "s-zero-1", "song-auto", state=st)
        assert got is not None and got[0] == raw

        # 2) atelier._as_drawing：同样零拷贝引用 atelier_image_id，nijika_drawings.read_image_bytes 无缝读出
        drawn = await atelier._as_drawing(conn, sealer, img_id, prompt="舞台灯光", actor="nijika")
        drow = await conn.fetchrow("SELECT image, blob_key, atelier_image_id FROM nijika_drawings WHERE id = $1", drawn["drawing_id"])
        assert drow["image"] is None and drow["blob_key"] is None and drow["atelier_image_id"] == img_id
        dbytes = await nijika_drawings.read_image_bytes(dict(drow), sealer, blob_dir=settings.blob_dir, conn=conn)
        assert dbytes == raw


@pytest.mark.asyncio(loop_scope="session")
async def test_album_reuse_clears_stale_atelier_image_id_and_reads_origin_bytes(pool, clean, tmp_path):
    """P1-1 回归：旧曲绘行失败后留着旧 atelier_image_id，改走同专辑复用零拷贝来源图时必须清掉旧引用并读到来源图字节。"""
    sealer = Sealer(new_key())
    settings = SimpleNamespace(blob_dir=str(tmp_path / "blobs"))
    st = SimpleNamespace(pool=pool, sealer=sealer, settings=settings)
    stale_raw = _png_bytes((20, 20, 20))
    origin_raw = _png_bytes((80, 200, 140))

    async with pool.acquire() as conn:
        img_stale = await atelier.store_image(
            conn, stale_raw, actor="owner", role="result", model="m", sent_size="1536x1024",
            prompt="旧图", sealer=sealer, blob_dir=settings.blob_dir,
        )
        img_origin = await atelier.store_image(
            conn, origin_raw, actor="owner", role="result", model="m", sent_size="1536x1024",
            prompt="专辑共用图", sealer=sealer, blob_dir=settings.blob_dir,
        )
        # 来源歌：零拷贝 ready（仅存 atelier_image_id）
        await conn.execute(
            """INSERT INTO music_song_art
               (song_id, variant, album_id, title, artist, album, content_type, prompt, source, origin_song_id, status, error, atelier_image_id)
               VALUES ('s-origin', 'song-auto', 'alb-shared', 'Track 1', 'Band', 'Album', 'image/png', '', 'generated', '', 'ready', '', $1)""",
            int(img_origin["id"]),
        )
        # 当前歌：此前画过并失败，行上残留旧 atelier_image_id
        await conn.execute(
            """INSERT INTO music_song_art
               (song_id, variant, album_id, title, artist, album, content_type, prompt, source, origin_song_id, status, error, atelier_image_id)
               VALUES ('s-stale', 'song-auto', 'alb-shared', 'Track 2', 'Band', 'Album', 'image/png', '', 'generated', '', 'failed', 'timeout', $1)""",
            int(img_stale["id"]),
        )
        res = await music_song_art._claim(
            conn, sealer, song_id="s-stale", variant="song-auto", album_id="alb-shared",
            title="Track 2", artist="Band", album="Album", album_reuse=True, redraw=False,
        )
        assert res["action"] == "ready" and res["reason"] == "album"
        stale_row = await conn.fetchrow("SELECT atelier_image_id, gallery_media_id, origin_song_id FROM music_song_art WHERE song_id = 's-stale'")
        assert stale_row["origin_song_id"] == "s-origin"
        assert stale_row["atelier_image_id"] is None and stale_row["gallery_media_id"] is None
        got = await music_song_art.image_bytes(conn, "s-stale", "song-auto", state=st)
        assert got is not None and got[0] == origin_raw
