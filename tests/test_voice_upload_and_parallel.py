"""手机与手表原音直传、网盘自动归档、本地加密缓冲池及与饭耳并行期防重转写测试。"""

from __future__ import annotations

import io
import json
import wave
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import httpx
import pytest
from pydantic import SecretStr
from starlette.testclient import TestClient

np = pytest.importorskip("numpy")
pytest.importorskip("scipy")

from fakes import FakeNenrin  # noqa: E402
from hakoniwa import auth, fanear, gdrive, mail, nenrin, server, voice  # noqa: E402
from hakoniwa.seal import BYTES_PREFIX, PREFIX, Sealer  # noqa: E402
from test_gdrive import FakeDrive  # noqa: E402

JST = ZoneInfo("Asia/Tokyo")
DAY = datetime(2026, 11, 19, 10, 0, 0, tzinfo=JST)
DIM = 24
_rng = np.random.default_rng(19)
SELF_VEC = (_v := _rng.normal(size=DIM)) / np.linalg.norm(_v)
GUEST_VEC = (_g := _rng.normal(size=DIM)) / np.linalg.norm(_g)


def _sample_wav_bytes(seconds: int = 4) -> bytes:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(8000)
        w.writeframes((b"\x10\x20" * 4 + b"\xf0\xdf" * 4) * (1000 * seconds))
    return buf.getvalue()


class _PlanEngine:
    def __init__(self):
        self.decoded: list[bytes] = []

    def decode(self, data: bytes):
        self.decoded.append(data)
        return np.zeros(voice.SR * 60, dtype=np.float32)

    def analyze(self, wav, spans):
        out = []
        for i, _ in enumerate(spans):
            base = SELF_VEC if i % 2 == 0 else GUEST_VEC
            v = (base + _rng.normal(size=DIM) * 0.03).astype(np.float32)
            out.append((v / np.linalg.norm(v), 0.9))
        return out


def _fanear_payload(chunk: str, start: datetime, minutes: int = 15) -> bytes:
    sents = [
        {
            "id": f"{chunk}@{i}",
            "start": (start + timedelta(seconds=i * 12)).isoformat(),
            "end": (start + timedelta(seconds=i * 12 + 5)).isoformat(),
            "isMe": i % 2 == 0,
            "speakerName": None,
            "text": f"测试对话第{i}句内容。",
        }
        for i in range(6)
    ]
    return json.dumps(
        {
            "event": "transcript",
            "action": "created",
            "id": f"fe-{chunk}",
            "day": start.date().isoformat(),
            "timeZone": "Asia/Tokyo",
            "schema_version": 1,
            "data": {
                "chunkID": chunk,
                "start": start.isoformat(),
                "end": (start + timedelta(minutes=minutes)).isoformat(),
                "sentences": sents,
            },
        },
        ensure_ascii=False,
    ).encode("utf-8")


async def _connect_drive(conn, sealer: Sealer, *, writable: bool) -> None:
    await mail.save_client(conn, sealer, "321-app.apps.googleusercontent.com", "sec", "owner")
    await conn.execute(
        """INSERT INTO settings(key, value, updated_by) VALUES ($1, $2, 'owner')
           ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value""",
        gdrive.KEY_TOKEN,
        sealer.seal("rt-token"),
    )
    scopes = gdrive.SCOPE if writable else gdrive.SCOPE_READ
    await conn.execute(
        """INSERT INTO settings(key, value, updated_by) VALUES ($1, $2, 'owner')
           ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value""",
        gdrive.KEY_SCOPES,
        scopes,
    )


@pytest.mark.asyncio(loop_scope="session")
async def test_voice_audio_auth_spool_encryption_and_writable_archive(
    pool, clean, settings, tmp_path, monkeypatch,
) -> None:
    fake_n = FakeNenrin()
    real_nenrin = nenrin.NenrinClient
    monkeypatch.setattr(server, "NenrinClient", lambda s: real_nenrin(s, transport=httpx.MockTransport(fake_n.handler)))
    drive = FakeDrive()
    transport = httpx.MockTransport(drive.handler)
    monkeypatch.setattr(server.state, "google_transport", transport, raising=False)

    s = settings.model_copy(
        update={
            "dev_owner": False,
            "voice_model_dir": str(tmp_path / "voice-models"),
            "asr_url": "http://asr.test",
            "asr_key": SecretStr("asr-secret"),
        }
    )
    sealer = Sealer(s.seal_key.get_secret_value())
    async with pool.acquire() as conn:
        k_read = await auth.create_key(conn, "reader", ["read"])
        k_write_only = await auth.create_key(conn, "writer", ["write"])
        k_sealed_only = await auth.create_key(conn, "sealer-only", ["sealed"])
        k_full = await auth.create_key(conn, "watch-uploader", ["read", "write", "sealed"])
        await _connect_drive(conn, sealer, writable=False)

    raw_audio = _sample_wav_bytes(4)
    q_params = {
        "id": "hkwatch:seg-001",
        "device": "箱庭手表",
        "started_at": DAY.isoformat(),
        "ended_at": (DAY + timedelta(minutes=5)).isoformat(),
        "flagged": "false",
        "ext": ".wav",
    }

    with TestClient(server.build_app(s), client=("127.0.0.1", 5000)) as tc:
        # 1) 权限门禁：缺 token 401，缺 sealed 或缺 write 均 403
        assert tc.post("/api/connectors/voice-audio", params=q_params, content=raw_audio).status_code == 401
        for bad_key in (k_read, k_write_only, k_sealed_only):
            r_bad = tc.post(
                "/api/connectors/voice-audio",
                params=q_params,
                content=raw_audio,
                headers={"Authorization": f"Bearer {bad_key}", "Content-Type": "application/octet-stream"},
            )
            assert r_bad.status_code == 403
        # 非法设备名被拒
        r_dev = tc.post(
            "/api/connectors/voice-audio",
            params={**q_params, "device": "未知录音笔"},
            content=raw_audio,
            headers={"Authorization": f"Bearer {k_full}", "Content-Type": "application/octet-stream"},
        )
        assert r_dev.status_code == 400

        # 2) 网盘只读时：加密落入本地 voice_spool，archived=False, spooled=True
        monkeypatch.setattr(server, "now", lambda: DAY + timedelta(minutes=10))
        r_ro = tc.post(
            "/api/connectors/voice-audio",
            params=q_params,
            content=raw_audio,
            headers={"Authorization": f"Bearer {k_full}", "Content-Type": "application/octet-stream"},
        )
        assert r_ro.status_code == 200, r_ro.text
        body_ro = r_ro.json()
        assert body_ro == {
            "ok": True,
            "chunk_id": "hkwatch:seg-001",
            "archived": False,
            "drive_file_id": "",
            "spooled": True,
        }
        spool_files = sorted((tmp_path / "voice_spool").iterdir())
        assert len(spool_files) == 2
        for fp in spool_files:
            raw_disk = fp.read_bytes()
            assert raw_disk.startswith(BYTES_PREFIX) or raw_disk.decode("utf-8", errors="ignore").startswith(PREFIX)
            assert raw_audio[:32] not in raw_disk and b"hkwatch:seg-001" not in raw_disk

        st_ro = tc.get("/api/connectors/voice-status", headers={"Authorization": f"Bearer {k_read}"}).json()
        assert st_ro["writable"] is False
        assert st_ro["today_chunks"] == 1 and st_ro["today_seconds"] == 300.0
        assert st_ro["today_archived_chunks"] == 0 and st_ro["spool_pending_chunks"] == 1

        # 3) 升级网盘为 writable 后：新上传（multipart/form-data）直接自动分层建目录归档并幂等防重
        async with pool.acquire() as conn:
            await _connect_drive(conn, sealer, writable=True)

        t2 = DAY + timedelta(minutes=20)
        mp_data = {
            "id": "hkphone:seg-002",
            "device": "箱庭手机",
            "started_at": t2.isoformat(),
            "ended_at": (t2 + timedelta(minutes=3)).isoformat(),
            "flagged": "false",
        }
        r_rw = tc.post(
            "/api/connectors/voice-audio",
            data=mp_data,
            files={"file": ("clip.m4a", b"M4A-PHONE-SEG2", "audio/mp4")},
            headers={"Authorization": f"Bearer {k_full}"},
        )
        assert r_rw.status_code == 200, r_rw.text
        body_rw = r_rw.json()
        assert body_rw["ok"] is True and body_rw["archived"] is True and body_rw["drive_file_id"]
        assert [c[1] for c in drive.created_folders] == ["箱庭", "记录", "2026", "11", "19", "录音"]
        assert drive.uploads[-1]["name"] == "10点20分00秒.m4a"

        # 同一 chunk_id 重复上传幂等：不新增网盘文件
        uploads_before = len(drive.uploads)
        r_dup = tc.post(
            "/api/connectors/voice-audio",
            data=mp_data,
            files={"file": ("clip.m4a", b"M4A-PHONE-SEG2", "audio/mp4")},
            headers={"Authorization": f"Bearer {k_full}"},
        )
        assert r_dup.status_code == 200 and r_dup.json()["drive_file_id"] == body_rw["drive_file_id"]
        assert len(drive.uploads) == uploads_before

        st_rw = tc.get("/api/connectors/voice-status", headers={"Authorization": f"Bearer {k_read}"}).json()
        assert st_rw["writable"] is True
        assert st_rw["today_chunks"] == 2 and st_rw["today_seconds"] == 480.0
        assert st_rw["today_archived_chunks"] == 1 and st_rw["spool_pending_chunks"] == 1


@pytest.mark.asyncio(loop_scope="session")
async def test_parallel_fanear_dedup_and_post_fanear_moss_asr_pipeline(
    pool, clean, settings, tmp_path,
) -> None:
    drive = FakeDrive()
    asr_files: list[str] = []

    def handler(req: httpx.Request) -> httpx.Response:
        if req.url.host == "asr.test":
            assert req.headers.get("authorization") == "Bearer asr-k"
            if req.method == "POST" and req.url.path == "/v1/audio/transcriptions":
                m = __import__("re").search(rb'filename="([^"]+)"', req.content)
                asr_files.append(m.group(1).decode("utf-8") if m else "")
                segs = [
                    {"start": 0.5, "end": 2.0, "speaker": "S01", "text": "第一句自采原音转写。"},
                    {"start": 2.1, "end": 3.8, "speaker": "S02", "text": "第二句自采对话回应。"},
                ]
                return httpx.Response(200, json={"status": "completed", "segments": segs})
        return drive.handler(req)

    s = settings.model_copy(
        update={
            "voice_model_dir": str(tmp_path / "voice-models"),
            "asr_url": "http://asr.test",
            "asr_key": SecretStr("asr-k"),
        }
    )
    sealer = Sealer(s.seal_key.get_secret_value())
    eng = _PlanEngine()
    now = DAY + timedelta(hours=3)

    async with pool.acquire() as conn, httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        await _connect_drive(conn, sealer, writable=True)
        await voice.import_seeds(
            conn,
            sealer,
            [
                {"kind": "self", "scene": "near", "label": "我", "vec": SELF_VEC.tolist(), "source": "u:self"},
                {"kind": "person", "label": "访客甲", "vec": GUEST_VEC.tolist(), "source": "u:guest"},
            ],
            "test",
        )

        # 饭耳正在采集 10:00 ~ 10:15
        await fanear.store(conn, sealer, _fanear_payload("FE-1000", DAY, minutes=15))
        drive.tree.setdefault("f-d19", [])

        # 段 A（10:02 ~ 10:07，与饭耳重叠 100% >= 50%，flagged=False）：网盘照常归档，但转写阶段应防重跳过
        up_dup = await voice.ingest_audio(
            conn,
            sealer,
            s,
            http=http,
            chunk_id="hkwatch:parallel-1",
            device="箱庭手表",
            started_at=(DAY + timedelta(minutes=2)).isoformat(),
            ended_at=(DAY + timedelta(minutes=7)).isoformat(),
            flagged=False,
            ext=".m4a",
            data=b"M4A-PARALLEL-OVERLAP",
        )
        assert up_dup["archived"] is True and up_dup["drive_file_id"]

        # 段 B（10:08 ~ 10:10，虽与饭耳重叠但 flagged=True 重点标记）：必须走通转写保留
        up_flag = await voice.ingest_audio(
            conn,
            sealer,
            s,
            http=http,
            chunk_id="hkwatch:flagged-1",
            device="箱庭手表",
            started_at=(DAY + timedelta(minutes=8)).isoformat(),
            ended_at=(DAY + timedelta(minutes=10)).isoformat(),
            flagged=True,
            ext=".m4a",
            data=b"M4A-PARALLEL-FLAGGED",
        )
        assert up_flag["archived"] is True

        # 段 C（11:00 ~ 11:05，饭耳停用后无重叠记录）：自动走通 moss-asr 转写 + 声纹入库
        t_solo = DAY + timedelta(hours=1)
        up_solo = await voice.ingest_audio(
            conn,
            sealer,
            s,
            http=http,
            chunk_id="hkphone:solo-1",
            device="箱庭手机",
            started_at=t_solo.isoformat(),
            ended_at=(t_solo + timedelta(minutes=5)).isoformat(),
            flagged=False,
            ext=".m4a",
            data=b"M4A-POST-FANEAR-SOLO",
        )
        assert up_solo["archived"] is True and up_solo["drive_file_id"]

        sync_out = await voice.sync(conn, sealer, s, days=2, engine=eng, http=http, now=now)
        assert sync_out["deduped"] == 1
        assert sync_out["transcribed"] == 2
        # 只给 flagged 段（10点08分00秒.m4a）和无重叠段（11点00分00秒.m4a）调了 ASR，重叠的 10点02分00秒.m4a 没调
        assert sorted(asr_files) == ["10点08分00秒.m4a", "11点00分00秒.m4a"]

        # 重叠的 hkwatch:parallel-1 没有写进 day_recordings，且本地音频密文已清理
        assert await conn.fetchval("SELECT 1 FROM day_recordings WHERE client_id = 'hkwatch:parallel-1'") is None
        mp_dup, bp_dup = voice._spool_paths(voice.spool_dir(s), "hkwatch:parallel-1")
        meta_dup = voice._load_spool_meta(mp_dup, sealer)
        assert meta_dup is not None and meta_dup["transcribe_state"] == "deduped_with_fanear"
        assert not bp_dup.exists()

        # 无重叠的 hkphone:solo-1 和重点标记的 hkwatch:flagged-1 均已写入 day_recordings、recording_sentences 与 voice_chunks
        solo_rec = await conn.fetchrow(
            "SELECT device, flagged, transcript FROM day_recordings WHERE client_id = 'hkphone:solo-1'",
        )
        assert solo_rec is not None and solo_rec["device"] == "箱庭手机" and solo_rec["flagged"] is False
        assert "第一句自采原音转写" in sealer.open(solo_rec["transcript"])
        assert await conn.fetchval("SELECT count(*) FROM recording_sentences WHERE chunk_id = 'hkphone:solo-1'") == 2
        solo_vc = await conn.fetchrow(
            "SELECT status, drive_file_id, sentences FROM voice_chunks WHERE chunk_id = 'hkphone:solo-1'",
        )
        assert tuple(solo_vc) == ("done", up_solo["drive_file_id"], 2)
        _, bp_solo = voice._spool_paths(voice.spool_dir(s), "hkphone:solo-1")
        assert not bp_solo.exists()

        flag_rec = await conn.fetchrow("SELECT device, flagged FROM day_recordings WHERE client_id = 'hkwatch:flagged-1'")
        assert flag_rec is not None and flag_rec["device"] == "箱庭手表" and flag_rec["flagged"] is True

        # 再跑一次 sync：网盘「箱庭」目录下的这三份归档文件均已被识别，不会二次触发 ASR
        sync_again = await voice.sync(conn, sealer, s, days=2, engine=eng, http=http, now=now)
        assert sync_again["transcribed"] == 0 and sync_again["deduped"] == 0 and len(asr_files) == 2

        # 感官体检表状态核对：今日共 3 段箱庭自采（5+2+5 = 12 分钟 = 720s），全部已归档，0 待补传
        cst = await voice.connector_status(conn, sealer, s, now=now)
        assert cst["writable"] is True
        assert cst["today_chunks"] == 3 and cst["today_seconds"] == 720.0
        assert cst["today_archived_chunks"] == 3 and cst["spool_pending_chunks"] == 0


@pytest.mark.asyncio(loop_scope="session")
async def test_spool_local_clip_playback_and_deferred_archive_upgrade(
    pool, clean, settings, tmp_path,
) -> None:
    """网盘只读期间上传的音频：先从本地加密缓冲转写并支持试听；网盘升级可写后 sync 自动补传归档并切换 file_id。"""
    drive = FakeDrive()

    def handler(req: httpx.Request) -> httpx.Response:
        if req.url.host == "asr.test":
            segs = [{"start": 0.5, "end": 3.5, "speaker": "S01", "text": "只读期间录下的一句话。"}]
            return httpx.Response(200, json={"status": "completed", "segments": segs})
        return drive.handler(req)

    s = settings.model_copy(
        update={
            "voice_model_dir": str(tmp_path / "voice-models"),
            "asr_url": "http://asr.test",
            "asr_key": SecretStr("asr-k"),
        }
    )
    sealer = Sealer(s.seal_key.get_secret_value())
    wav_bytes = _sample_wav_bytes(5)
    now = DAY + timedelta(hours=1)

    async with pool.acquire() as conn, httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        await _connect_drive(conn, sealer, writable=False)
        res = await voice.ingest_audio(
            conn,
            sealer,
            s,
            http=http,
            chunk_id="hkwatch:local-only-1",
            device="箱庭手表",
            started_at=DAY.isoformat(),
            ended_at=(DAY + timedelta(seconds=5)).isoformat(),
            flagged=False,
            ext=".wav",
            data=wav_bytes,
        )
        assert res["archived"] is False and res["spooled"] is True

        out1 = await voice.sync(conn, sealer, s, days=2, engine=_PlanEngine(), http=http, now=now)
        assert out1["transcribed"] == 1 and out1["done"] == 1
        fid_before = await conn.fetchval("SELECT drive_file_id FROM voice_chunks WHERE chunk_id = 'hkwatch:local-only-1'")
        assert fid_before == "spool:hkwatch:local-only-1"

        # 从本地加密缓冲直接试听切片
        voice._AUDIO.clear()
        clip_wav = await voice.clip(conn, sealer, "hkwatch:local-only-1", 0, http=http, settings=s)
        assert clip_wav.startswith(b"RIFF")

        # 升级网盘写权限后，sync 自动补传归档并清理本地密文音频
        await _connect_drive(conn, sealer, writable=True)
        out2 = await voice.sync(conn, sealer, s, days=2, engine=_PlanEngine(), http=http, now=now)
        assert out2["archived"] == 1
        fid_after = await conn.fetchval("SELECT drive_file_id FROM voice_chunks WHERE chunk_id = 'hkwatch:local-only-1'")
        assert fid_after and not fid_after.startswith("spool:")
        _, bp = voice._spool_paths(voice.spool_dir(s), "hkwatch:local-only-1")
        assert not bp.exists()
