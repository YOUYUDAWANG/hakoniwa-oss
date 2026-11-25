"""声纹第一期：网盘录音对上录音块、按整段判成本人 / 不是人声 / 别人、判定接进复盘。模型、网盘、清洗用的 LLM 都是假的。"""

from __future__ import annotations

import argparse
import json
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import httpx
import pytest

np = pytest.importorskip("numpy")
pytest.importorskip("scipy")

from hakoniwa import cli, fanear, gdrive, mail, review_hub, transcript_clean, voice   # noqa: E402
from hakoniwa.brain import llm as brain_llm   # noqa: E402
from hakoniwa.seal import Sealer   # noqa: E402

from test_gdrive import FakeDrive   # noqa: E402

JST = ZoneInfo("Asia/Tokyo")
T0 = datetime(2026, 11, 14, 15, 0, 0, tzinfo=JST)
DIM = 24
rng = np.random.default_rng(7)
BASE = {k: v / np.linalg.norm(v) for k, v in (("self", rng.normal(size=DIM)), ("noise", rng.normal(size=DIM)), ("guest", rng.normal(size=DIM)), ("far", rng.normal(size=DIM)))}


def near(kind: str, jitter: float = 0.08):
    v = BASE[kind] + rng.normal(size=DIM) * jitter
    return (v / np.linalg.norm(v)).astype(np.float32)


PRINTS = [{"id": 1, "kind": "self", "scene": "near", "vec": BASE["self"]}, {"id": 2, "kind": "nonspeech", "scene": "", "vec": BASE["noise"]},
          {"id": 3, "kind": "person", "scene": "", "vec": BASE["guest"]}, {"id": 4, "kind": "self", "scene": "far", "vec": BASE["far"]}]


def test_match_file_by_start_time_within_three_seconds():
    files = [{"id": "a", "name": "15点00分02秒.m4a"}, {"id": "b", "name": "15点15分00秒.m4a"}, {"id": "c", "name": "录音清单.json"}, {"id": "d", "name": "99点00分00秒.m4a"}]
    assert voice.match_file(T0, JST, files)["id"] == "a"
    assert voice.match_file(T0 + timedelta(minutes=15, seconds=3), JST, files)["id"] == "b"
    assert voice.match_file(T0 + timedelta(minutes=7), JST, files) is None           # 差得远：不硬凑
    assert voice.match_file(T0.astimezone(ZoneInfo("UTC")), JST, files)["id"] == "a"   # 库里是 UTC，按本地钟点对文件名


def test_decide_by_whole_slot_not_by_fanear_label():
    sents = ([{"seq": i, "dur": 4.0, "ratio": 0.8, "vec": near("self")} for i in range(8)]            # 本人 32 秒
             + [{"seq": 10 + i, "dur": 30.0, "ratio": 0.0, "vec": near("noise")} for i in range(3)]   # 环境声
             + [{"seq": 20 + i, "dur": 4.0, "ratio": 0.9, "vec": near("guest")} for i in range(8)]    # 别人
             + [{"seq": 30, "dur": 0.4, "ratio": 0.9, "vec": None}, {"seq": 31, "dur": 2.0, "ratio": 0.0, "vec": None}])
    got = {m["seq"]: m for m in voice.decide(sents, PRINTS)}
    assert {got[i]["kind"] for i in range(8)} == {"self"} and got[0]["voiceprint_id"] == 1 and got[0]["slot"] > 0
    assert {got[10 + i]["kind"] for i in range(3)} == {"nonspeech"} and got[10]["voiceprint_id"] == 2
    assert {got[20 + i]["kind"] for i in range(8)} == {"other"}
    assert got[30]["kind"] == "other" and got[30]["slot"] == 0          # 太短、有人声：不认
    assert got[31]["kind"] == "nonspeech"                               # 太短、一点人声都没有
    assert len({got[0]["slot"], got[10]["slot"], got[20]["slot"]}) == 3

    # 没有样本也认得出不是人声：整段几乎没有人声
    unknown_noise = rng.normal(size=DIM)
    got = voice.decide([{"seq": i, "dur": 15.0, "ratio": 0.02, "vec": (unknown_noise + rng.normal(size=DIM) * 0.05)} for i in range(3)], PRINTS)
    assert {m["kind"] for m in got} == {"nonspeech"} and got[0]["voiceprint_id"] is None

    # 只攒了几秒的声槽：阈值更严，像得不够就不认成本人
    orth = rng.normal(size=DIM)
    for b in BASE.values():                                              # 和声纹库里谁都不像的一个方向
        orth = orth - (orth @ b) * b
    orth /= np.linalg.norm(orth)
    weak = BASE["self"] * 0.55 + orth * (1 - 0.55 ** 2) ** 0.5           # 和本人的相似度 0.55：整段够（0.50），几秒的不够（0.60）
    def kinds(n):
        return {m["kind"] for m in voice.decide([{"seq": i, "dur": 4.0, "ratio": 0.9, "vec": weak + rng.normal(size=DIM) * 0.01} for i in range(n)], PRINTS)}
    assert kinds(8) == {"self"} and kinds(2) == {"other"}

    # 回归（2026-11-15 回填）：差一点没到 0.50（0.48），但声纹库里最像的别人差得远 → 算本人；别人也差不多像 → 不算
    def rel(sim_self: float, sim_guest: float) -> set[str]:
        v = BASE["self"] * sim_self + orth * (1 - sim_self ** 2) ** 0.5
        if sim_guest:
            g = BASE["guest"] - (BASE["guest"] @ BASE["self"]) * BASE["self"]
            v = v + g / np.linalg.norm(g) * sim_guest
        return {m["kind"] for m in voice.decide([{"seq": i, "dur": 5.0, "ratio": 0.9, "vec": v + rng.normal(size=DIM) * 0.01} for i in range(6)], PRINTS)}
    assert rel(0.48, 0.0) == {"self"} and rel(0.42, 0.0) == {"other"} and rel(0.48, 0.9) == {"other"}

    # 夹在两句本人中间的短句（没有向量）跟着算本人；一边是别人就不算；离得太远也不算
    def gap(mid_at: float, right: str) -> str:
        sents = ([{"seq": i, "dur": 6.0, "ratio": 0.9, "vec": near("self"), "at": i * 7.0} for i in range(4)]
                 + [{"seq": 4, "dur": 0.5, "ratio": 0.9, "vec": None, "at": mid_at}]
                 + [{"seq": 5 + i, "dur": 6.0, "ratio": 0.9, "vec": near(right), "at": mid_at + 3 + i * 7.0} for i in range(4)])
        return {m["seq"]: m["kind"] for m in voice.decide(sents, PRINTS)}[4]
    assert gap(28.0, "self") == "self" and gap(28.0, "guest") == "other" and gap(60.0, "self") == "other"

    # 聚会里收的本人声纹：要比最像的别人高出一截才认（远处收的声音带着房间的特征，谁都有点像）
    roomy = BASE["far"] + BASE["guest"]                                  # 像聚会里的本人，也一样像那位客人
    got = voice.decide([{"seq": i, "dur": 5.0, "ratio": 0.9, "vec": roomy + rng.normal(size=DIM) * 0.01} for i in range(6)], PRINTS)
    assert {m["kind"] for m in got} == {"other"}
    got = voice.decide([{"seq": i, "dur": 5.0, "ratio": 0.9, "vec": near("far", 0.02)} for i in range(6)], PRINTS)
    assert {m["kind"] for m in got} == {"self"} and got[0]["voiceprint_id"] == 4
    assert voice.decide([], PRINTS) == [] and np.allclose(voice.unpack(voice.pack(BASE["self"])), BASE["self"].astype(np.float32))


class FakeEngine:
    """假的解码和模型：第 i 句的向量和人声占比由 plan 给。"""

    def __init__(self, plan):
        self.plan, self.decoded = plan, []

    def decode(self, data: bytes):
        self.decoded.append(data)
        return np.zeros(voice.SR * 900, dtype=np.float32)

    def analyze(self, wav, spans):
        return [self.plan(i, a, b) for i, (a, b) in enumerate(spans)]


def _push(n: int = 30, chunk: str = "V1", me=lambda i: False, at: datetime | None = None, text=None) -> bytes:
    T0 = at or globals()["T0"]
    sentences = [{"id": f"{chunk}@{i}", "start": (T0 + timedelta(seconds=i * 10)).isoformat(), "end": (T0 + timedelta(seconds=i * 10 + 4)).isoformat(),
                  "isMe": me(i), "speakerName": None,
                  "text": (text(i) if callable(text) else f"第{i}句：下周三之前把报价单和合同的预算都确认一下。")} for i in range(n)]
    return json.dumps({"event": "transcript", "action": "created", "id": f"p-{chunk}-{n}", "day": "2026-11-14", "timeZone": "Asia/Tokyo", "schema_version": 1,
                       "data": {"chunkID": chunk, "start": T0.isoformat(), "end": (T0 + timedelta(minutes=15)).isoformat(), "sentences": sentences}},
                      ensure_ascii=False).encode()


def _plan(i, a, b):      # 0-9 本人，10-19 环境声（饭耳偏偏把这段标成本人），20-29 别人
    if i < 10:
        return near("self"), 0.8
    if i < 20:
        return near("noise"), 0.0
    return near("guest"), 0.9


async def _setup(conn, sealer) -> None:
    await mail.save_client(conn, sealer, "123-abc.apps.googleusercontent.com", "s3cret", "owner")
    await conn.execute("INSERT INTO settings(key, value, updated_by) VALUES ($1, $2, 'owner')", gdrive.KEY_TOKEN, sealer.seal("rt"))
    assert await voice.import_seeds(conn, sealer, [
        {"kind": "self", "scene": "near", "label": "是我", "vec": BASE["self"].tolist(), "sample_seconds": 60, "source": "t:self"},
        {"kind": "nonspeech", "label": "环境声", "vec": BASE["noise"].tolist(), "source": "t:noise"},
        {"kind": "person", "label": "示例联系人", "vec": BASE["guest"].tolist(), "source": "t:guest"}], "test") == 3


@pytest.mark.asyncio(loop_scope="session")
async def test_sync_fetches_audio_marks_sentences_and_feeds_the_review(pool, clean, settings) -> None:
    sealer = Sealer(settings.seal_key.get_secret_value())
    drive = FakeDrive()
    eng = FakeEngine(_plan)
    now = T0 + timedelta(hours=2)
    async with pool.acquire() as conn, httpx.AsyncClient(transport=httpx.MockTransport(drive.handler)) as http:
        await _setup(conn, sealer)
        assert await voice.import_seeds(conn, sealer, [{"kind": "self", "label": "是我", "vec": BASE["self"].tolist(), "source": "t:self"}], "test") == 0   # 同一来源不重复存
        stored = await conn.fetchrow("SELECT label, vec FROM voiceprints WHERE kind = 'person'")
        assert "示例联系人" not in stored["label"] and sealer.open(stored["label"]) == "示例联系人" and stored["vec"].startswith("enc:")                              # 名字和向量都是密文
        # 10..14 为纯拟声杂音（硬非人声，先收起且不发模型）；15..19 虽被声纹标 nonspeech 但有完整业务句（R1-1 软参考，带提示发给模型由语境定夺）
        await fanear.store(conn, sealer, _push(
            me=lambda i: 10 <= i < 20,
            text=lambda i: "呼噜呼噜" if 10 <= i < 15 else f"第{i}句：下周三之前把报价单和合同的预算都确认一下。",
        ))

        out = await voice.sync(conn, sealer, settings, days=3, engine=eng, http=http, now=now)
        assert (out["done"], out["missing"], out["error"]) == (1, 0, 0) and (out["self"], out["nonspeech"], out["other"]) == (10, 10, 10)
        assert eng.decoded == [b"AUDIO-a0"]                                             # 按开始时刻对上了网盘里的 15点00分00秒.m4a
        assert "f-private" not in drive.listed
        row = await conn.fetchrow("SELECT status, drive_file_id, sentences, model FROM voice_chunks WHERE chunk_id = 'fanear:V1'")
        assert tuple(row) == ("done", "a0", 30, voice.MODEL)
        vec = await conn.fetchval("SELECT vec FROM voice_embeddings WHERE chunk_id = 'fanear:V1' AND seq = 0")
        assert vec.startswith("enc:")                                                   # 向量是密文
        assert (await voice.sync(conn, sealer, settings, days=3, engine=eng, http=http, now=now))["pending"] == 0     # 处理过的不重做

        # 两个同步撞上（定时任务和手动回填）：后来的让开，不抢着处理同一块
        await fanear.store(conn, sealer, _push(n=30, chunk="V2", at=T0 + timedelta(minutes=30)))
        async with pool.acquire() as other:
            await other.execute("SELECT pg_advisory_lock(hashtext('hakoniwa.voice.sync'))")
            busy = await voice.sync(conn, sealer, settings, days=3, engine=eng, http=http, now=now)
            assert busy.get("skipped") == "busy" and busy["done"] == 0
            await other.execute("SELECT pg_advisory_unlock(hashtext('hakoniwa.voice.sync'))")
        await conn.execute("DELETE FROM day_recordings WHERE client_id = 'fanear:V2'")

        # 复盘：本人听声音的（饭耳把环境声那 10 句标成了本人，真正的本人一句没标）
        rows = await review_hub.sync_recording_sessions(conn, sealer, settings, T0.date())
        detail = (await review_hub.get_session_detail(conn, sealer, settings, rows[0]["id"]))["session"]
        by_kind: dict[str, list] = {}
        for t in detail["turns"]:
            by_kind.setdefault(t["voice_kind"], []).append(t)
        assert set(by_kind) == {"self", "nonspeech", "other"}
        assert all(t["is_self"] for t in by_kind["self"]) and not any(t["is_self"] for t in by_kind["nonspeech"] + by_kind["other"])
        hard_ns = [t for t in by_kind["nonspeech"] if transcript_clean.is_hard_nonspeech(t)]
        soft_ns = [t for t in by_kind["nonspeech"] if not transcript_clean.is_hard_nonspeech(t)]
        assert len(hard_ns) == 5 and len(soft_ns) == 5
        assert all(t["clean_keep"] is False and t["clean_scene"] == "ambient" for t in hard_ns)     # 纯杂音直接先收起
        assert all(t["clean_keep"] is True for t in by_kind["self"] + by_kind["other"] + soft_ns)   # 有完整人话的保留给模型定夺
        assert detail["clean"]["source"] == "heuristic" and detail["clean"]["dropped_count"] == len(hard_ns)

        # 清洗：纯杂音不发给模型；声纹标 nonspeech 但有完整人话的行带软提示发给模型由模型决定
        asked: list[str] = []
        def llm(req: httpx.Request) -> httpx.Response:
            content = str(json.loads(req.content)["messages"][-1]["content"])
            asked.append(content)
            if "【整场原始听写稿】" in content:
                idxs = [int(x) for x in __import__("re").findall(r"^\[(\d+)\]", content.split("【整场原始听写稿】")[1], __import__("re").M)]
                body = {
                    "title": "谈报价",
                    "summary": "谈报价和安排",
                    "participants": [{"label": "我", "is_self": True, "clues": ""}],
                    "fixes": [],
                    "sections": [{"from": min(idxs), "to": max(idxs), "kind": "topic", "keep": True, "title": "报价讨论"}],
                }
            else:
                idxs = [int(x) for x in __import__("re").findall(r"^\[(\d+)\]", content, __import__("re").M)]
                body = {
                    "sections": [{
                        "title": "报价讨论", "from": min(idxs), "to": max(idxs),
                        "entries": [{"speaker": "我", "is_self": True, "inferred": False, "time": "15:00", "idxs": idxs, "text": "确认报价。"}],
                    }],
                }
            return httpx.Response(200, json={"choices": [{"message": {"role": "assistant", "content": json.dumps(body, ensure_ascii=False)}, "finish_reason": "stop"}],
                                             "usage": {"prompt_tokens": 1, "completion_tokens": 1}})
        await brain_llm.save_config(conn, sealer, {"kind": "openai", "base_url": "https://cpa.example.org/v1", "api_key": "sk-test",
                                                   "model_deep": "m-deep", "model_fast": "m-fast", "enabled": True}, "owner")
        cleaned = (await review_hub.clean_recording_session(conn, sealer, settings, rows[0]["id"], llm_transport=httpx.MockTransport(llm)))["session"]
        hard_ns_idx = {t["idx"] for t in cleaned["turns"] if transcript_clean.is_hard_nonspeech(t)}
        soft_ns_idx = {t["idx"] for t in cleaned["turns"] if t["voice_kind"] == "nonspeech"} - hard_ns_idx
        sent = {int(x) for x in __import__("re").findall(r"^\[(\d+)\]", asked[0].split("【整场原始听写稿】")[1], __import__("re").M)}
        assert hard_ns_idx and not (hard_ns_idx & sent) and soft_ns_idx <= sent
        assert "[声纹提示:疑似非人声]" in asked[0]
        assert cleaned["clean"]["source"] == "llm_clean" and cleaned["clean"]["dialogue_ready"] is True
        assert all(t["clean_keep"] is False and t["clean_scene"] == "ambient" for t in cleaned["turns"] if t["idx"] in hard_ns_idx)

        # 饭耳改了字再推（句数变了）：这一块重算
        await fanear.store(conn, sealer, _push(n=12))
        assert await conn.fetchval("SELECT count(*) FROM voice_marks WHERE chunk_id = 'fanear:V1'") == 0      # 旧句子换掉，判定跟着清掉
        out = await voice.sync(conn, sealer, settings, days=3, engine=eng, http=http, now=now)
        assert out["done"] == 1 and (out["self"], out["nonspeech"]) == (10, 2)


@pytest.mark.asyncio(loop_scope="session")
async def test_missing_audio_waits_and_all_noise_session_is_noise(pool, clean, settings) -> None:
    sealer = Sealer(settings.seal_key.get_secret_value())
    drive = FakeDrive()
    drive.tree["f-rec"] = []                                    # 网盘里还没有这一块的录音
    eng = FakeEngine(lambda i, a, b: (near("noise"), 0.0))      # 整块都是环境声
    now = T0 + timedelta(hours=2)
    async with pool.acquire() as conn, httpx.AsyncClient(transport=httpx.MockTransport(drive.handler)) as http:
        await _setup(conn, sealer)
        await fanear.store(conn, sealer, _push(me=lambda i: True, text=lambda i: "呼噜呼噜"))
        out = await voice.sync(conn, sealer, settings, days=3, engine=eng, http=http, now=now)
        assert out["missing"] == 1 and out["done"] == 0 and eng.decoded == []
        assert (await voice.sync(conn, sealer, settings, days=3, engine=eng, http=http, now=now))["pending"] == 0                    # 一小时内不反复找
        before = await review_hub.sync_recording_sessions(conn, sealer, settings, T0.date())
        assert before[0]["session_kind"] == "monologue"         # 还没过声纹：饭耳说全是本人在说话，被当成一场独白
        drive.tree["f-rec"] = [{"id": "late", "name": "15点00分01秒.m4a", "mimeType": "audio/mp4", "size": "7000000"}]
        await conn.execute("UPDATE voice_chunks SET processed_at = $1", now)        # 库里记的是真实时刻；测试里的「现在」是假的，对齐一下
        out = await voice.sync(conn, sealer, settings, days=3, engine=eng, http=http, now=now + timedelta(hours=2))
        assert out["done"] == 1 and out["nonspeech"] == 30
        after = await review_hub.sync_recording_sessions(conn, sealer, settings, T0.date())
        assert after[0]["session_kind"] == "noise"              # 过了声纹：整场不是人声，归环境碎片
        st = await voice.status(conn)
        assert st["chunks"] == {"done": 1} and st["marks"] == {"nonspeech": 30} and st["voiceprints"] == {"nonspeech": 1, "person": 1, "self": 1}
        assert (await voice.redecide(conn, sealer, days=365 * 3))["nonspeech"] == 30


class _InvalidAudio(ValueError):
    """跟 PyAV 19 的 InvalidDataError 一样：ValueError 的子类，errno 是 AVERROR_INVALIDDATA。"""

    def __init__(self) -> None:
        super().__init__(1094995529, "Invalid data found when processing input", "<none>")
        self.errno = 1094995529
        self.strerror = "Invalid data found when processing input"

    def __str__(self) -> str:
        return "[Errno 1094995529] Invalid data found when processing input: '<none>'"


class _SplitEngine:
    """好的录音正常解码；a1 是输入无效；a2 是别的暂时错误。"""

    decoded: list[bytes] = []

    def __init__(self, *_a, **_k) -> None:
        pass

    def decode(self, data: bytes):
        _SplitEngine.decoded.append(data)
        if data == b"AUDIO-a1":
            raise _InvalidAudio()
        if data == b"AUDIO-a2":
            raise OSError("temporary io error")
        return b"\x00" * voice.SR

    def analyze(self, wav, spans):
        return [(None, 0.0) for _ in spans]


@pytest.mark.asyncio(loop_scope="session")
async def test_unreadable_audio_is_recorded_and_does_not_fail_the_round(pool, clean, settings, monkeypatch, capsys) -> None:
    """回归（2026-11-19）：三块读不出来的录音让整点声纹以退出码 1 结束，下一小时又拿同一块去试。

    输入无效的块记下错误、标成 unreadable，不再每小时重试，整趟仍成功。能读的录音照常算声纹。
    别的错误仍记成 error，一小时后重试，并让这一趟以非零退出。录音行本身不删。
    """
    assert voice._unreadable_audio(_InvalidAudio())
    assert not voice._unreadable_audio(OSError("temporary io error"))
    assert not voice._unreadable_audio(ValueError("句子时间不对"))

    sealer = Sealer(settings.seal_key.get_secret_value())
    drive = FakeDrive()
    now = datetime.now(timezone.utc)
    _SplitEngine.decoded = []
    tidy_calls: list[dict] = []

    async def _tidy(**_k):
        tidy_calls.append(_k)
        return {"ok": True, "tidied": 0}

    real_client = httpx.AsyncClient

    def _client(*args, **kwargs):
        kwargs["transport"] = httpx.MockTransport(drive.handler)
        return real_client(*args, **kwargs)

    monkeypatch.setattr(cli, "get_settings", lambda: settings)
    monkeypatch.setattr(cli, "_review_tidy", _tidy)
    monkeypatch.setattr(voice, "Engine", _SplitEngine)
    monkeypatch.setattr(voice.httpx, "AsyncClient", _client)

    async with pool.acquire() as conn, real_client(transport=httpx.MockTransport(drive.handler)) as http:
        await _setup(conn, sealer)
        await fanear.store(conn, sealer, _push(n=4, chunk="OK", at=T0))
        await fanear.store(conn, sealer, _push(n=4, chunk="BAD", at=T0 + timedelta(minutes=1)))

        await cli.voice_sync(argparse.Namespace(days=30, limit=24))
        printed = [json.loads(ln) for ln in capsys.readouterr().out.splitlines() if ln.startswith("{")]
        assert printed[0]["done"] == 1 and printed[0]["error"] == 0 and printed[0]["unreadable"] == 1
        assert tidy_calls == []                                      # 自动整理已解耦到 hakoniwa-review.timer，不再寄生在 voice sync 尾部
        beat = await conn.fetchval("SELECT value FROM settings WHERE key = 'heartbeat.voice'")
        assert beat == "done=1 missing=0 error=0 unreadable=1"

        bad = await conn.fetchrow("SELECT status, error, drive_file_id FROM voice_chunks WHERE chunk_id = 'fanear:BAD'")
        assert bad["status"] == "unreadable"
        assert "Invalid data found when processing input" in bad["error"] and "[Errno 1094995529]" in bad["error"]
        assert bad["drive_file_id"] == "a1"                        # 网盘上的文件还指着，没有把录音丢掉
        assert await conn.fetchval("SELECT count(*) FROM day_recordings WHERE client_id = 'fanear:BAD'") == 1
        assert await conn.fetchval("SELECT count(*) FROM recording_sentences WHERE chunk_id = 'fanear:BAD'") == 4
        assert await conn.fetchval("SELECT count(*) FROM voice_embeddings WHERE chunk_id = 'fanear:BAD'") == 0
        assert await conn.fetchval("SELECT count(*) FROM voice_marks WHERE chunk_id = 'fanear:BAD'") == 0
        good = await conn.fetchrow("SELECT status, sentences FROM voice_chunks WHERE chunk_id = 'fanear:OK'")
        assert tuple(good) == ("done", 4)
        assert await conn.fetchval("SELECT count(*) FROM voice_marks WHERE chunk_id = 'fanear:OK'") == 4
        assert set(_SplitEngine.decoded) == {b"AUDIO-a0", b"AUDIO-a1"}

        # 过了一小时：unreadable 不再被拿出来试；能读的那块已经 done，也不重做
        await conn.execute("UPDATE voice_chunks SET processed_at = now() - interval '2 hours'")
        _SplitEngine.decoded = []
        again = await voice.sync(conn, sealer, settings, days=30, engine=_SplitEngine(), http=http, now=now)
        assert again["pending"] == 0 and again["error"] == 0 and again["unreadable"] == 0 and _SplitEngine.decoded == []
        assert await conn.fetchval("SELECT status FROM voice_chunks WHERE chunk_id = 'fanear:BAD'") == "unreadable"

        # 另一种错误仍记成 error，过一小时会再试，并让整趟以非零结束
        await fanear.store(conn, sealer, _push(n=4, chunk="FLAKE", at=T0 + timedelta(minutes=2)))
        flake = await voice.sync(conn, sealer, settings, days=30, engine=_SplitEngine(), http=http, now=now)
        assert flake["error"] == 1 and flake["done"] == 0 and flake["unreadable"] == 0
        row = await conn.fetchrow("SELECT status, error FROM voice_chunks WHERE chunk_id = 'fanear:FLAKE'")
        assert row["status"] == "error" and "temporary io error" in row["error"]
        assert await conn.fetchval("SELECT count(*) FROM day_recordings WHERE client_id = 'fanear:FLAKE'") == 1
        await conn.execute("UPDATE voice_chunks SET processed_at = now() - interval '2 hours' WHERE chunk_id = 'fanear:FLAKE'")
        _SplitEngine.decoded = []
        with pytest.raises(SystemExit) as exit_:
            await cli.voice_sync(argparse.Namespace(days=30, limit=24))
        assert exit_.value.code not in (0, None)
        assert "退避" in str(exit_.value.code)
        assert b"AUDIO-a2" in _SplitEngine.decoded and b"AUDIO-a1" not in _SplitEngine.decoded
        assert await conn.fetchval("SELECT status FROM voice_chunks WHERE chunk_id = 'fanear:BAD'") == "unreadable"
        assert await conn.fetchval("SELECT status FROM voice_chunks WHERE chunk_id = 'fanear:OK'") == "done"


# 2026-11-19 04:20 / 05:20 GMT 整点失败的那三块手表录音。转写时解不开，被算进 asr_error 和 error。
_WATCH_BAD = (
    "watch-FF4D394F-9AB3-4FE0-8A55-6B2AE6CE9FF0",
    "watch-1785FB58-B975-41B8-B07A-A759F5B055D8",
    "watch-CA52124E-CE9A-4F92-A53D-9C4D9F8F93F5",
)


class _WatchRoundEngine:
    """三块坏录音是 Invalid data；另一块暂时读不了；好的录音能解码。"""

    decoded: list[bytes] = []

    def __init__(self, *_a, **_k) -> None:
        pass

    def decode(self, data: bytes):
        raw = bytes(data)
        _WatchRoundEngine.decoded.append(raw)
        if raw.startswith(b"BAD-"):
            raise _InvalidAudio()
        if raw.startswith(b"FLAKY-"):
            raise OSError("temporary io error")
        return np.zeros(voice.SR, dtype=np.float32)

    def analyze(self, wav, spans):
        return [(None, 0.0) for _ in spans]


@pytest.mark.asyncio(loop_scope="session")
async def test_three_invalid_watch_recordings_exit_zero_and_are_not_retried(pool, clean, settings, tmp_path, monkeypatch, capsys) -> None:
    """回归（2026-11-19）：三块手表录音都是 Invalid data found 时，整点声纹仍以退出码 0 结束。

    错误记在这三块上，状态是 unreadable，下一趟不再解码。不是记成 error 然后一小时后再跑。
    同一趟里能解开的录音照常转写、算声纹、去整理。暂时的读失败仍记成 error，下一趟会再试，整趟非零退出。
    """
    from pydantic import SecretStr

    sealer = Sealer(settings.seal_key.get_secret_value())
    s = settings.model_copy(update={
        "voice_model_dir": str(tmp_path / "voice-models"),
        "asr_url": "http://asr.test",
        "asr_key": SecretStr("k-asr"),
    })
    start = datetime.now(timezone.utc).astimezone(JST).replace(microsecond=0) - timedelta(hours=3)
    _WatchRoundEngine.decoded = []
    tidy_calls: list[dict] = []

    async def _tidy(**kw):
        tidy_calls.append(kw)
        return {"ok": True, "tidied": 0}

    def handler(req: httpx.Request) -> httpx.Response:
        if req.url.host == "asr.test" and req.method == "POST":
            return httpx.Response(200, json={"status": "completed", "segments": [
                {"start": 0.2, "end": 1.4, "speaker": "S01", "text": "这块手表录音听得清。"},
            ]})
        return httpx.Response(404)

    real_client = httpx.AsyncClient

    def _client(*args, **kwargs):
        kwargs["transport"] = httpx.MockTransport(handler)
        return real_client(*args, **kwargs)

    monkeypatch.setattr(cli, "get_settings", lambda: s)
    monkeypatch.setattr(cli, "_review_tidy", _tidy)
    monkeypatch.setattr(voice, "Engine", _WatchRoundEngine)
    monkeypatch.setattr(voice.httpx, "AsyncClient", _client)

    async with pool.acquire() as conn, real_client(transport=httpx.MockTransport(handler)) as http:
        for i, cid in enumerate(_WATCH_BAD):
            at = start + timedelta(minutes=20 * i)
            await voice.ingest_audio(
                conn, sealer, s, http=http, chunk_id=cid, device="箱庭手表",
                started_at=at.isoformat(), ended_at=(at + timedelta(minutes=5)).isoformat(),
                flagged=False, ext=".m4a", data=f"BAD-{cid}".encode(),
            )
        good_at = start + timedelta(minutes=80)
        await voice.ingest_audio(
            conn, sealer, s, http=http, chunk_id="watch-GOOD-ONE", device="箱庭手表",
            started_at=good_at.isoformat(), ended_at=(good_at + timedelta(minutes=5)).isoformat(),
            flagged=False, ext=".m4a", data=b"GOOD-AUDIO",
        )

    exited: SystemExit | None = None
    try:
        await cli.voice_sync(argparse.Namespace(days=3, limit=24))
    except SystemExit as exc:
        exited = exc
    assert exited is None or exited.code in (0, None)
    captured = capsys.readouterr().out
    printed = [json.loads(ln) for ln in captured.splitlines() if ln.startswith("{")]
    assert printed[0]["unreadable"] == 3 and printed[0]["error"] == 0 and printed[0]["asr_error"] == 0
    assert printed[0]["transcribed"] == 1 and printed[0]["done"] == 1
    assert "自动重试" not in captured
    assert tidy_calls == []
    assert sum(d.startswith(b"BAD-") for d in _WatchRoundEngine.decoded) == 3
    assert b"GOOD-AUDIO" in _WatchRoundEngine.decoded

    async with pool.acquire() as conn:
        rows = await conn.fetch(
            "SELECT chunk_id, status, error FROM voice_chunks WHERE chunk_id = ANY($1::text[]) ORDER BY chunk_id",
            list(_WATCH_BAD),
        )
        assert [r["chunk_id"] for r in rows] == sorted(_WATCH_BAD)
        assert {r["status"] for r in rows} == {"unreadable"}
        assert all("Invalid data found when processing input" in r["error"] and "[Errno 1094995529]" in r["error"] for r in rows)
        assert await conn.fetchval(
            "SELECT count(*) FROM voice_chunks WHERE chunk_id = ANY($1::text[]) AND status = 'error'",
            list(_WATCH_BAD),
        ) == 0
        assert await conn.fetchval(
            "SELECT count(*) FROM voice_asr_failures WHERE drive_file_id = ANY($1::text[])",
            [f"spool:{cid}" for cid in _WATCH_BAD],
        ) == 0
        good = await conn.fetchrow("SELECT status, sentences FROM voice_chunks WHERE chunk_id = 'watch-GOOD-ONE'")
        assert tuple(good) == ("done", 1)
        for cid in _WATCH_BAD:
            # 解不开的块只记在 voice_chunks 上。空转写占位行会把同一时段的饭耳对话从复盘里滤掉。
            assert await conn.fetchval("SELECT 1 FROM day_recordings WHERE client_id = $1", cid) is None
            assert await conn.fetchval("SELECT count(*) FROM recording_sentences WHERE chunk_id = $1", cid) == 0
            meta = voice._load_spool_meta(voice._spool_paths(voice.spool_dir(s), cid)[0], sealer)
            assert meta is not None and meta["transcribe_state"] == "unreadable"
        beat = await conn.fetchval("SELECT value FROM settings WHERE key = 'heartbeat.voice'")
        assert beat == "done=1 missing=0 error=0 unreadable=3"

        # 下一趟：这三块不进重试。就算缓冲状态被改回 pending，库里的标记也拦住，不再解码。
        _WatchRoundEngine.decoded = []
        await cli.voice_sync(argparse.Namespace(days=3, limit=24))
        assert _WatchRoundEngine.decoded == []
        for cid in _WATCH_BAD:
            meta = voice._load_spool_meta(voice._spool_paths(voice.spool_dir(s), cid)[0], sealer)
            assert meta["transcribe_state"] == "unreadable"
            meta["transcribe_state"] = "pending"
            voice._save_spool_meta(voice._spool_paths(voice.spool_dir(s), cid)[0], sealer, meta)
        _WatchRoundEngine.decoded = []
        await cli.voice_sync(argparse.Namespace(days=3, limit=24))
        assert not any(d.startswith(b"BAD-") for d in _WatchRoundEngine.decoded)
        statuses = [await conn.fetchval("SELECT status FROM voice_chunks WHERE chunk_id = $1", cid) for cid in _WATCH_BAD]
        assert set(statuses) == {"unreadable"}
        for cid in _WATCH_BAD:
            meta = voice._load_spool_meta(voice._spool_paths(voice.spool_dir(s), cid)[0], sealer)
            assert meta["transcribe_state"] == "unreadable"

        # 暂时的读失败记入 voice_asr_jobs 并进入指数退避：这一趟非零退出，立刻下一趟被退避拦住不再制造风暴，到期后才会再解码；三块坏录音不动。
        flake_at = start + timedelta(minutes=100)
        async with real_client(transport=httpx.MockTransport(handler)) as http:
            await voice.ingest_audio(
                conn, sealer, s, http=http, chunk_id="watch-FLAKY-IO", device="箱庭手表",
                started_at=flake_at.isoformat(), ended_at=(flake_at + timedelta(minutes=5)).isoformat(),
                flagged=False, ext=".m4a", data=b"FLAKY-AUDIO",
            )
        _WatchRoundEngine.decoded = []
        with pytest.raises(SystemExit) as exit_:
            await cli.voice_sync(argparse.Namespace(days=3, limit=24))
        assert exit_.value.code not in (0, None)
        assert "退避" in str(exit_.value.code)
        assert _WatchRoundEngine.decoded == [b"FLAKY-AUDIO"]
        assert await conn.fetchval("SELECT status FROM voice_chunks WHERE chunk_id = 'watch-FLAKY-IO'") is None
        job_row = await conn.fetchrow("SELECT status, attempts, retry_after FROM voice_asr_jobs WHERE chunk_id = 'watch-FLAKY-IO'")
        assert job_row is not None and job_row["status"] == "failed" and job_row["attempts"] == 1 and job_row["retry_after"] is not None
        # 退避期内立刻再跑：不再重复解码也不再报错
        _WatchRoundEngine.decoded = []
        await cli.voice_sync(argparse.Namespace(days=3, limit=24))
        assert _WatchRoundEngine.decoded == []
        # 退避到期后重新解码
        await conn.execute("UPDATE voice_asr_jobs SET retry_after = now() - interval '1 minute' WHERE chunk_id = 'watch-FLAKY-IO'")
        _WatchRoundEngine.decoded = []
        with pytest.raises(SystemExit) as again:
            await cli.voice_sync(argparse.Namespace(days=3, limit=24))
        assert again.value.code not in (0, None)
        assert _WatchRoundEngine.decoded == [b"FLAKY-AUDIO"]
        assert await conn.fetchval(
            "SELECT count(*) FROM voice_chunks WHERE chunk_id = ANY($1::text[]) AND status = 'unreadable'",
            list(_WATCH_BAD),
        ) == 3


@pytest.mark.asyncio(loop_scope="session")
async def test_unreadable_drive_audio_is_not_scheduled_for_hourly_retry(pool, clean, settings) -> None:
    """网盘上解不开的录音记在块上，不写 voice_asr_failures 的一小时退避。过了两小时也不再解码。

    暂时的网络或文件错误仍写退避，一小时内不试，过了一小时会再试。
    """
    from pydantic import SecretStr

    sealer = Sealer(settings.seal_key.get_secret_value())
    drive = FakeDrive()
    drive.tree["f-rec"] = [
        {"id": "bad1", "name": "15点00分00秒.m4a", "mimeType": "audio/mp4", "size": "100"},
        {"id": "bad2", "name": "15点20分00秒.m4a", "mimeType": "audio/mp4", "size": "100"},
        {"id": "bad3", "name": "15点40分00秒.m4a", "mimeType": "audio/mp4", "size": "100"},
        {"id": "good1", "name": "16点00分00秒.m4a", "mimeType": "audio/mp4", "size": "100"},
    ]
    drive.blobs["good1"] = b"GOOD-DRIVE"

    class Eng:
        def __init__(self) -> None:
            self.decoded: list[bytes] = []

        def decode(self, data: bytes):
            raw = bytes(data)
            self.decoded.append(raw)
            if raw.startswith(b"AUDIO-bad"):
                raise _InvalidAudio()
            if raw.startswith(b"AUDIO-tmp"):
                raise OSError("temporary io error")
            return np.zeros(voice.SR, dtype=np.float32)

        def analyze(self, wav, spans):
            return [(None, 0.0) for _ in spans]

    def handler(req: httpx.Request) -> httpx.Response:
        if req.url.host == "asr.test" and req.method == "POST":
            return httpx.Response(200, json={"status": "completed", "segments": [
                {"start": 0.2, "end": 1.2, "speaker": "S01", "text": "网盘上这段听得清。"},
            ]})
        return drive.handler(req)

    eng = Eng()
    asr_settings = settings.model_copy(update={"asr_url": "http://asr.test", "asr_key": SecretStr("k-asr")})
    now = T0 + timedelta(hours=2)
    async with pool.acquire() as conn, httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        await _setup(conn, sealer)
        out = await voice.sync(conn, sealer, asr_settings, days=3, limit=24, engine=eng, http=http, now=now)
        assert out["unreadable"] == 3 and out["error"] == 0 and out["asr_error"] == 0
        assert out["transcribed"] == 1 and out["done"] == 1
        rows = await conn.fetch(
            "SELECT chunk_id, status, error FROM voice_chunks WHERE chunk_id = ANY($1::text[]) ORDER BY chunk_id",
            ["gdrive:bad1", "gdrive:bad2", "gdrive:bad3"],
        )
        assert [r["chunk_id"] for r in rows] == ["gdrive:bad1", "gdrive:bad2", "gdrive:bad3"]
        assert {r["status"] for r in rows} == {"unreadable"}
        assert all("Invalid data found when processing input" in r["error"] and "[Errno 1094995529]" in r["error"] for r in rows)
        assert await conn.fetchval("SELECT status FROM voice_chunks WHERE chunk_id = 'gdrive:good1'") == "done"
        assert await conn.fetchval(
            "SELECT count(*) FROM day_recordings WHERE client_id = ANY($1::text[])",
            ["gdrive:bad1", "gdrive:bad2", "gdrive:bad3"],
        ) == 0
        assert await conn.fetchval(
            "SELECT count(*) FROM voice_asr_failures WHERE drive_file_id = ANY($1::text[])",
            ["bad1", "bad2", "bad3"],
        ) == 0

        eng.decoded.clear()
        later = await voice.sync(conn, sealer, asr_settings, days=3, limit=24, engine=eng, http=http, now=now + timedelta(hours=2))
        assert later["error"] == 0 and later["unreadable"] == 0 and later["asr_error"] == 0 and eng.decoded == []
        still = [await conn.fetchval("SELECT status FROM voice_chunks WHERE chunk_id = $1", cid)
                 for cid in ("gdrive:bad1", "gdrive:bad2", "gdrive:bad3")]
        assert set(still) == {"unreadable"}

        drive.tree["f-rec"].append({"id": "tmp1", "name": "17点00分00秒.m4a", "mimeType": "audio/mp4", "size": "100"})
        eng.decoded.clear()
        flake_at = now + timedelta(hours=2)
        flake = await voice.sync(conn, sealer, asr_settings, days=3, limit=24, engine=eng, http=http, now=flake_at)
        assert flake["error"] == 1 and flake["asr_error"] == 1 and flake["unreadable"] == 0
        assert eng.decoded == [b"AUDIO-tmp1"]
        failure = await conn.fetchrow("SELECT status, attempts, last_error, retry_after FROM voice_asr_jobs WHERE chunk_id = 'gdrive:tmp1'")
        assert failure is not None and failure["status"] == "failed" and failure["attempts"] == 1
        assert "temporary io error" in failure["last_error"] and failure["retry_after"] > flake_at
        eng.decoded.clear()
        held = await voice.sync(conn, sealer, asr_settings, days=3, limit=24, engine=eng, http=http, now=flake_at + timedelta(minutes=5))
        assert held["error"] == 0 and held["asr_error"] == 0 and eng.decoded == []
        eng.decoded.clear()
        retried = await voice.sync(conn, sealer, asr_settings, days=3, limit=24, engine=eng, http=http, now=flake_at + timedelta(minutes=15))
        assert retried["error"] == 1 and retried["asr_error"] == 1
        assert eng.decoded == [b"AUDIO-tmp1"]
        assert await conn.fetchval("SELECT attempts FROM voice_asr_jobs WHERE chunk_id = 'gdrive:tmp1'") == 2
        still_bad = [await conn.fetchval("SELECT status FROM voice_chunks WHERE chunk_id = $1", cid)
                     for cid in ("gdrive:bad1", "gdrive:bad2", "gdrive:bad3")]
        assert set(still_bad) == {"unreadable"}


def _dialogue(chunk: str, at: datetime, text: str, speaker: str) -> bytes:
    """一块饭耳转写：一句够长的原话，复盘不会把它收成空白切片。"""
    end = at + timedelta(minutes=15)
    return json.dumps({
        "event": "transcript", "action": "created", "id": f"p-{chunk}", "day": at.astimezone(JST).date().isoformat(),
        "timeZone": "Asia/Tokyo", "schema_version": 1,
        "data": {"chunkID": chunk, "start": at.isoformat(), "end": end.isoformat(), "sentences": [{
            "id": f"{chunk}@0", "start": at.isoformat(), "end": (at + timedelta(seconds=12)).isoformat(),
            "isMe": False, "speakerName": speaker, "text": text,
        }]},
    }, ensure_ascii=False).encode()


_THERE = "并存这场饭耳对话要整段留下：示例联系人说明天下午三点在学校门口碰头，把报价单和合同一起确认。"
_LATER = "后到这场饭耳对话要整段留下：李哥说坏掉的手表录音不该把这段原话从复盘场次里抹掉。"


class _BadThenGood:
    """以 BAD- 开头的字节解不开；其余是完好音频。"""

    def __init__(self) -> None:
        self.decoded: list[bytes] = []

    def decode(self, data: bytes):
        raw = bytes(data)
        self.decoded.append(raw)
        if raw.startswith(b"BAD-"):
            raise _InvalidAudio()
        return np.zeros(voice.SR, dtype=np.float32)

    def analyze(self, wav, spans):
        return [(None, 0.0) for _ in spans]


def _asr_ok(text: str):
    def handler(req: httpx.Request) -> httpx.Response:
        if req.url.host == "asr.test" and req.method == "POST":
            return httpx.Response(200, json={"status": "completed", "segments": [
                {"start": 0.2, "end": 2.0, "speaker": "S01", "text": text},
            ]})
        return httpx.Response(404)

    return handler


@pytest.mark.asyncio(loop_scope="session")
async def test_unreadable_does_not_swallow_overlapping_fanear(pool, clean, settings, tmp_path) -> None:
    """回归：手表或网盘坏录音标成 unreadable 后不写 day_recordings。

    同一时段后到的饭耳、以及先到的饭耳，经 fanear.store 和复盘场次都还在，原话整段留下。
    删掉一条真录音时，voice_chunks 仍跟着清掉。
    """
    from pydantic import SecretStr

    sealer = Sealer(settings.seal_key.get_secret_value())
    drive = FakeDrive()
    drive.tree["f-rec"] = []
    folder = gdrive.FOLDER

    def d(i: str, n: str) -> dict:
        return {"id": i, "name": n, "mimeType": folder}

    drive.tree["root"].append(d("f-hk", "箱庭"))
    drive.tree["f-hk"] = [d("f-hk-log", "记录")]
    drive.tree["f-hk-log"] = [d("f-hk-y", "2026")]
    drive.tree["f-hk-y"] = [d("f-hk-m", "11")]
    drive.tree["f-hk-m"] = [d("f-hk-d", "14")]
    drive.tree["f-hk-d"] = [d("f-hk-rec", "录音")]
    drive.tree["f-hk-rec"] = [{"id": "bad-hk", "name": "19点00分10秒.m4a", "mimeType": "audio/mp4", "size": "80"}]
    drive.blobs["bad-hk"] = b"BAD-DRIVE-BOX"
    s = settings.model_copy(update={
        "voice_model_dir": str(tmp_path / "voice-models"),
        "asr_url": "http://asr.test",
        "asr_key": SecretStr("k-asr"),
    })
    there_at = T0 + timedelta(hours=4)          # 19:00，网盘坏文件晚 10 秒，起始差仍 ≤120 秒
    later_at = T0 + timedelta(hours=3)          # 18:00，坏手表先入库，饭耳后到
    now = T0 + timedelta(hours=6)
    eng = _BadThenGood()

    def handler(req: httpx.Request) -> httpx.Response:
        if req.url.host == "asr.test":
            return _asr_ok("不该转写到坏文件上。")(req)
        return drive.handler(req)

    async with pool.acquire() as conn, httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        await _setup(conn, sealer)
        stayed = await fanear.store(conn, sealer, _dialogue("FE-THERE", there_at, _THERE, "示例联系人"))
        assert stayed["created"] is True and stayed["mapped"] is True
        await voice.ingest_audio(
            conn, sealer, s, http=http, chunk_id="watch-BAD-LATER", device="箱庭手表",
            started_at=later_at.isoformat(), ended_at=(later_at + timedelta(minutes=5)).isoformat(),
            flagged=True, ext=".m4a", data=b"BAD-WATCH-LATER",
        )
        out = await voice.sync(conn, sealer, s, days=3, limit=24, engine=eng, http=http, now=now)
        assert out["unreadable"] == 2 and out["transcribed"] == 0 and out["error"] == 0
        assert await conn.fetchval("SELECT status FROM voice_chunks WHERE chunk_id = 'watch-BAD-LATER'") == "unreadable"
        assert await conn.fetchval("SELECT status FROM voice_chunks WHERE chunk_id = 'gdrive:bad-hk'") == "unreadable"
        assert await conn.fetchval(
            "SELECT count(*) FROM day_recordings WHERE client_id = ANY($1::text[])",
            ["watch-BAD-LATER", "gdrive:bad-hk"],
        ) == 0
        assert await conn.fetchval("SELECT count(*) FROM day_recordings WHERE created_by = 'voice:unreadable'") == 0
        kept = await conn.fetchval("SELECT transcript FROM day_recordings WHERE client_id = 'fanear:FE-THERE'")
        assert kept and _THERE in sealer.open(kept)

        late = await fanear.store(conn, sealer, _dialogue("FE-LATER", later_at, _LATER, "李哥"))
        assert late["created"] is True and late["mapped"] is True
        late_tx = await conn.fetchval("SELECT transcript FROM day_recordings WHERE client_id = 'fanear:FE-LATER'")
        assert late_tx and _LATER in sealer.open(late_tx)
        assert await conn.fetchval("SELECT count(*) FROM day_recordings WHERE on_date = $1", there_at.date()) == 2

        sessions = await review_hub.sync_recording_sessions(conn, sealer, settings, there_at.date())
        by_chunk = {cid: s["id"] for s in sessions for cid in s["chunk_ids"]}
        assert "fanear:FE-THERE" in by_chunk and "fanear:FE-LATER" in by_chunk
        assert "watch-BAD-LATER" not in by_chunk and "gdrive:bad-hk" not in by_chunk
        for cid, phrase in (("fanear:FE-THERE", _THERE), ("fanear:FE-LATER", _LATER)):
            detail = await review_hub.get_session_detail(conn, sealer, settings, by_chunk[cid])
            blob = "".join(t["text"] for t in detail["session"]["turns"] if t["chunk_id"] == cid)
            assert phrase in blob

        await conn.execute(
            """INSERT INTO voice_chunks(chunk_id, status) VALUES ('fanear:FE-THERE', 'done')
               ON CONFLICT (chunk_id) DO UPDATE SET status = 'done'""")
        await conn.execute("DELETE FROM day_recordings WHERE client_id = 'fanear:FE-THERE'")
        assert await conn.fetchval("SELECT 1 FROM voice_chunks WHERE chunk_id = 'fanear:FE-THERE'") is None
        assert await conn.fetchval("SELECT 1 FROM recording_sentences WHERE chunk_id = 'fanear:FE-THERE'") is None


@pytest.mark.asyncio(loop_scope="session")
async def test_unreadable_chunk_reingest_transcribes_on_next_sync(pool, clean, settings, tmp_path) -> None:
    """回归：同一 chunk_id 标过 unreadable 后，重传完好音频不能早退丢掉。

    本地缓冲还在、以及缓冲已清只剩 voice_chunks 行，两种都要覆盖密文、清掉旧行、网盘可写时换上新音频。
    下一趟 sync 能转写，并标成 done。
    """
    from pydantic import SecretStr

    sealer = Sealer(settings.seal_key.get_secret_value())
    drive = FakeDrive()
    drive.tree["f-rec"] = []
    s = settings.model_copy(update={
        "voice_model_dir": str(tmp_path / "voice-models"),
        "asr_url": "http://asr.test",
        "asr_key": SecretStr("k-asr"),
    })
    said = "重传之后这段听得清。"
    eng = _BadThenGood()
    archived_at = T0 + timedelta(hours=1)
    orphan_at = T0 + timedelta(hours=2)
    now = T0 + timedelta(hours=6)

    def handler(req: httpx.Request) -> httpx.Response:
        if req.url.host == "asr.test":
            return _asr_ok(said)(req)
        return drive.handler(req)

    async def _ingest(http, cid: str, at: datetime, data: bytes) -> dict:
        return await voice.ingest_audio(
            conn, sealer, s, http=http, chunk_id=cid, device="箱庭手表",
            started_at=at.isoformat(), ended_at=(at + timedelta(minutes=5)).isoformat(),
            flagged=False, ext=".m4a", data=data,
        )

    async with pool.acquire() as conn, httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        await _setup(conn, sealer)
        await conn.execute(
            """INSERT INTO settings(key, value, updated_by) VALUES ($1, $2, 'owner')
               ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value""",
            gdrive.KEY_SCOPES, gdrive.SCOPE,
        )
        await _ingest(http, "watch-RETRY-ARCHIVED", archived_at, b"BAD-ARCHIVED")
        await _ingest(http, "watch-RETRY-ORPHAN", orphan_at, b"BAD-ORPHAN")
        first = await voice.sync(conn, sealer, s, days=3, limit=24, engine=eng, http=http, now=now)
        assert first["unreadable"] == 2 and first["transcribed"] == 0 and first["error"] == 0
        assert await conn.fetchval(
            "SELECT count(*) FROM day_recordings WHERE client_id = ANY($1::text[])",
            ["watch-RETRY-ARCHIVED", "watch-RETRY-ORPHAN"],
        ) == 0

        base = voice.spool_dir(s)
        mp_a, _ = voice._spool_paths(base, "watch-RETRY-ARCHIVED")
        meta_a = voice._load_spool_meta(mp_a, sealer)
        assert meta_a is not None and meta_a["transcribe_state"] == "unreadable" and meta_a["archived"] is True
        fid_a = str(meta_a["drive_file_id"])
        assert drive.blobs[fid_a].startswith(b"BAD-")
        mp_o, bp_o = voice._spool_paths(base, "watch-RETRY-ORPHAN")
        meta_o = voice._load_spool_meta(mp_o, sealer)
        assert meta_o is not None and meta_o["archived"] is True
        fid_o = str(meta_o["drive_file_id"])
        # 已归档的坏音频在标成 unreadable 时就删掉本地密文。这里只清元数据，留下 voice_chunks 那一行。
        assert not bp_o.exists()
        mp_o.unlink()
        assert voice._load_spool_meta(mp_o, sealer) is None
        assert await conn.fetchval("SELECT status FROM voice_chunks WHERE chunk_id = 'watch-RETRY-ORPHAN'") == "unreadable"

        eng.decoded.clear()
        await _ingest(http, "watch-RETRY-ARCHIVED", archived_at, b"GOOD-ARCHIVED")
        await _ingest(http, "watch-RETRY-ORPHAN", orphan_at, b"GOOD-ORPHAN")
        for cid, good, fid in (
            ("watch-RETRY-ARCHIVED", b"GOOD-ARCHIVED", fid_a),
            ("watch-RETRY-ORPHAN", b"GOOD-ORPHAN", fid_o),
        ):
            mp, bp = voice._spool_paths(base, cid)
            meta = voice._load_spool_meta(mp, sealer)
            assert meta is not None and meta["transcribe_state"] == "pending"
            assert voice._load_spool_audio(bp, sealer) == good
            assert meta["drive_file_id"] == fid and drive.blobs[fid] == good
            assert await conn.fetchval("SELECT 1 FROM voice_chunks WHERE chunk_id = $1", cid) is None

        second = await voice.sync(conn, sealer, s, days=3, limit=24, engine=eng, http=http, now=now)
        assert second["transcribed"] == 2 and second["done"] == 2 and second["unreadable"] == 0 and second["error"] == 0
        assert b"GOOD-ARCHIVED" in eng.decoded and b"GOOD-ORPHAN" in eng.decoded
        assert not any(raw.startswith(b"BAD-") for raw in eng.decoded)
        for cid in ("watch-RETRY-ARCHIVED", "watch-RETRY-ORPHAN"):
            row = await conn.fetchrow(
                "SELECT device, created_by, transcript FROM day_recordings WHERE client_id = $1", cid,
            )
            assert row is not None and row["device"] == "箱庭手表" and row["created_by"] == "asr:moss"
            assert said in sealer.open(row["transcript"])
            assert await conn.fetchval("SELECT status FROM voice_chunks WHERE chunk_id = $1", cid) == "done"

        await _ingest(http, "watch-RETRY-ARCHIVED", archived_at, b"GOOD-ARCHIVED-AGAIN")
        meta_done = voice._load_spool_meta(voice._spool_paths(base, "watch-RETRY-ARCHIVED")[0], sealer)
        assert meta_done is not None and meta_done["transcribe_state"] == "done"
        third = await voice.sync(conn, sealer, s, days=3, limit=24, engine=eng, http=http, now=now)
        assert third["transcribed"] == 0 and third["unreadable"] == 0


def test_preclean_only_hides_nonspeech():
    turns = [{"idx": 0, "voice_kind": "self", "text": "a"}, {"idx": 1, "voice_kind": "nonspeech", "text": "b"}, {"idx": 2, "voice_kind": "", "text": "c"}]
    pre = transcript_clean.voice_preclean(turns)
    assert pre["source"] == "heuristic" and [r["keep"] for r in pre["turns"]] == [True, False, True] and pre["dropped_count"] == 1
    assert [r["scene"] for r in pre["turns"]] == ["", "ambient", ""]      # 留下的行不贴场景标签
    marked = transcript_clean.annotate_turns_for_analysis(turns, pre)
    assert [m["clean_label"] for m in marked] == ["", "环境杂音", ""]
    assert transcript_clean.voice_preclean(turns[:1])["source"] == ""        # 没有非人声：和没清洗一样


# ---------- 第二期：别人的声音跨录音块归成同一个声纹，用户认一次，别的场次跟着认 ----------

def _apart(seed: int):
    """一个和 BASE 里谁都不像的声音（随机向量在 24 维里可能碰巧有点像，先正交掉）。"""
    v = np.random.default_rng(seed).normal(size=DIM)
    for b in BASE.values():
        v = v - (v @ b) * b
    return v / np.linalg.norm(v)


STRANGER = _apart(11)
_r2 = np.random.default_rng(23)


def _like(base, jitter: float = 0.08):
    v = base + _r2.normal(size=DIM) * jitter
    return (v / np.linalg.norm(v)).astype(np.float32)


def test_other_slot_hangs_on_the_closest_voiceprint():
    prints = PRINTS + [{"id": 9, "kind": "unknown", "scene": "", "vec": STRANGER}]
    sents = ([{"seq": i, "dur": 4.0, "ratio": 0.9, "vec": near("guest")} for i in range(8)]                # 认过的人
             + [{"seq": 10 + i, "dur": 4.0, "ratio": 0.9, "vec": _like(STRANGER)} for i in range(8)]       # 还没名字的声音
             + [{"seq": 20 + i, "dur": 4.0, "ratio": 0.9, "vec": _like(_apart(31))} for i in range(8)])    # 库里没有的声音
    got = {m["seq"]: m for m in voice.decide(sents, prints)}
    assert {got[i]["kind"] for i in list(range(8)) + list(range(10, 18)) + list(range(20, 28))} == {"other"}
    assert {got[i]["voiceprint_id"] for i in range(8)} == {3} and {got[10 + i]["voiceprint_id"] for i in range(8)} == {9}
    assert {got[20 + i]["voiceprint_id"] for i in range(8)} == {None}
    # 有点像但没到线（两个人在同一间屋里远处收的声音会这样）：不挂
    halfway = BASE["guest"] + 1.4 * _apart(41)          # 相似度约 0.58
    got = voice.decide([{"seq": i, "dur": 5.0, "ratio": 0.9, "vec": halfway + _r2.normal(size=DIM) * 0.01} for i in range(6)], prints)
    assert {m["voiceprint_id"] for m in got} == {None} and 0.5 < float(halfway / np.linalg.norm(halfway) @ BASE["guest"]) < voice.VOICE_T


def _plan2(i, a, b):      # 0-9 本人，10-19 没见过的声音，20-29 认过的示例联系人
    if i < 10:
        return near("self"), 0.8
    if i < 20:
        return _like(STRANGER), 0.9
    return near("guest"), 0.9


async def _two_chunks(conn, sealer, settings, http, now):
    """两块录音：第一块里本人、陌生声音、示例联系人各 10 句；半小时后的第二块全是那个陌生声音。"""
    await _setup(conn, sealer)
    await fanear.store(conn, sealer, _push(chunk="V1"))
    await fanear.store(conn, sealer, _push(chunk="V2", at=T0 + timedelta(minutes=30)))
    plans = {"fanear:V1": _plan2, "fanear:V2": lambda i, a, b: (_like(STRANGER), 0.9)}

    class Eng(FakeEngine):
        def analyze(self, wav, spans):
            cid = "fanear:V1" if len(self.decoded) == 1 else "fanear:V2"
            return [plans[cid](i, a, b) for i, (a, b) in enumerate(spans)]
    return await voice.sync(conn, sealer, settings, days=3, engine=Eng(None), http=http, now=now)


@pytest.mark.asyncio(loop_scope="session")
async def test_new_voice_gets_one_number_across_chunks_and_one_confirm_names_it_everywhere(pool, clean, settings) -> None:
    sealer = Sealer(settings.seal_key.get_secret_value())
    drive = FakeDrive()
    drive.tree["f-rec"].append({"id": "a30", "name": "15点30分00秒.m4a", "mimeType": "audio/mp4", "size": "7000000"})
    now = T0 + timedelta(hours=2)
    async with pool.acquire() as conn, httpx.AsyncClient(transport=httpx.MockTransport(drive.handler)) as http:
        out = await _two_chunks(conn, sealer, settings, http, now)
        assert out["done"] == 2 and out["new_voices"] == 1
        new = await conn.fetchrow("SELECT id, kind, reviewed_at, created_by, vec FROM voiceprints WHERE kind = 'unknown'")
        vid = new["id"]
        assert new["reviewed_at"] is None and new["created_by"] == voice.REGROUP_BY and new["vec"].startswith("enc:")
        # 两块录音里的同一个声音挂在同一条声纹上
        hung = await conn.fetch("SELECT chunk_id, count(*) n FROM voice_marks WHERE voiceprint_id = $1 AND kind = 'other' GROUP BY 1 ORDER BY 1", vid)
        assert [(r["chunk_id"], r["n"]) for r in hung] == [("fanear:V1", 10), ("fanear:V2", 30)]
        assert (await voice.regroup(conn, sealer, now=now))["voices"] == 0             # 归过的不再建
        assert await voice.pending_count(conn) == 1

        # 确认页：一个待认的声音，三段试听来自两块录音，带原话
        listed = await voice.list_voices(conn, sealer, JST)
        assert listed["pending"] == 1
        v = listed["voices"][0]
        assert (v["id"], v["code"], v["pending"], v["kind"], v["days"], v["sentences"]) == (vid, f"声纹 {vid}", True, "unknown", ["11-14"], 40)
        assert len(v["clips"]) == 3 and {c["chunk"] for c in v["clips"]} == {"fanear:V1", "fanear:V2"} and v["suggest"] is None
        assert all("报价单" in c["text"] and c["at"].startswith("11-14 ") and c["seconds"] == 4.0 for c in v["clips"])
        known = {x["name"]: x for x in listed["voices"] if not x["pending"]}
        assert set(known) == {"我", "示例联系人", "环境声"} and known["示例联系人"]["sentences"] == 10 and len(known["示例联系人"]["clips"]) == 3

        # 复盘：没认的显示编号，认过的（示例联系人）显示名字；饭耳没标名字也一样
        rows = await review_hub.sync_recording_sessions(conn, sealer, settings, T0.date())
        assert len(rows) == 2                                    # 隔了一刻钟，两块录音是两场
        sid, sid2 = rows[0]["id"], rows[1]["id"]
        detail = (await review_hub.get_session_detail(conn, sealer, settings, sid))["session"]
        who = {(t["raw_speaker"], t["speaker_label"], t["trust"]) for t in detail["turns"]}
        assert who == {("我", "我", "session"), (f"声纹 {vid}", f"声纹 {vid}", "anonymous"), ("声纹 3", "示例联系人", "voice")}
        assert {s["voice_id"] for s in detail["speakers"]} == {None, vid, 3}

        # 「像××」的提示：明显只像一个认过的人才提；和本人、和另一个人差不多像的不提（提了等于替用户先选）
        async def hint(vec):
            await conn.execute("UPDATE voiceprints SET vec = $2 WHERE id = $1", vid, sealer.seal(voice.pack(vec / np.linalg.norm(vec))))
            return (await voice.list_voices(conn, sealer, JST))["voices"][0]["suggest"]
        keep = await conn.fetchval("SELECT vec FROM voiceprints WHERE id = $1", vid)
        only_guest = await hint(BASE["guest"] + 0.5 * STRANGER)
        assert only_guest["as"] == "person" and only_guest["name"] == "示例联系人" and only_guest["score"] > 0.8
        assert await hint(BASE["guest"] + 0.9 * BASE["self"] + 0.3 * STRANGER) is None
        await conn.execute("UPDATE voiceprints SET vec = $2 WHERE id = $1", vid, keep)

        # 认成一个人：两场里都是他了，不用重判
        pid = await conn.fetchval("INSERT INTO people(name, created_by) VALUES ('示例联系人', 'owner') RETURNING id")
        done = await voice.confirm(conn, sealer, vid, as_="person", person_id=pid, who="owner")
        assert done["kind"] == "person" and await voice.pending_count(conn) == 0
        for one, chunk in ((sid, "fanear:V1"), (sid2, "fanear:V2")):
            detail = (await review_hub.get_session_detail(conn, sealer, settings, one))["session"]
            named = [t for t in detail["turns"] if t["raw_speaker"] == f"声纹 {vid}"]
            assert named and all(t["speaker_label"] == "示例联系人" and t["person_id"] == pid and t["trust"] == "voice" and not t["is_self"] for t in named)
            assert {t["chunk_id"] for t in named} == {chunk}
        assert (await voice.list_voices(conn, sealer, JST))["pending"] == 0

        with pytest.raises(voice.VoiceError):
            await voice.confirm(conn, sealer, vid, as_="person")                       # 没选人也没写名字
        with pytest.raises(voice.VoiceError):
            await voice.confirm(conn, sealer, 99999, as_="self")

        # 改口：其实是我 → 那些句子改判成本人；环境声 → 不是人声；不认识 → 留着编号不再问；放回待认
        assert (await voice.confirm(conn, sealer, vid, as_="self"))["chunks"] == 2
        assert await conn.fetchval("SELECT scene FROM voiceprints WHERE id = $1", vid) == "far"
        assert await conn.fetchval("SELECT count(*) FROM voice_marks WHERE kind = 'self'") == 50
        await voice.confirm(conn, sealer, vid, as_="noise")
        assert await conn.fetchval("SELECT count(*) FROM voice_marks WHERE kind = 'nonspeech' AND voiceprint_id = $1", vid) == 40
        await voice.confirm(conn, sealer, vid, as_="unknown")
        assert await conn.fetchval("SELECT count(*) FROM voice_marks WHERE kind = 'other' AND voiceprint_id = $1", vid) == 40
        assert await voice.pending_count(conn) == 0
        # 好几个人混着说：不是哪一个人，话留在复盘里、不安名字，也不再问
        await voice.confirm(conn, sealer, vid, as_="mixed")
        mixed = next(v for v in (await voice.list_voices(conn, sealer, JST))["voices"] if v["id"] == vid)
        assert (mixed["kind"], mixed["mixed"], mixed["pending"], mixed["name"]) == ("unknown", True, False, voice.MIXED_LABEL)
        detail = (await review_hub.get_session_detail(conn, sealer, settings, sid2))["session"]
        assert detail["turns"] and {(t["speaker_label"], t["person_id"], t["is_self"], t["voice_kind"]) for t in detail["turns"]} == {(voice.MIXED_LABEL, None, False, "other")}
        await voice.confirm(conn, sealer, vid, as_="unknown")
        assert next(v for v in (await voice.list_voices(conn, sealer, JST))["voices"] if v["id"] == vid)["mixed"] is False
        await voice.confirm(conn, sealer, vid, as_="pending")
        assert await voice.pending_count(conn) == 1

        # 在某一场里点「声纹 N 是我」：认的是这个声音，记到声纹上，不只记这一场
        await review_hub.bind_session_speaker(conn, sealer, settings, session_id=sid, raw_speaker=f"声纹 {vid}", is_self=True)
        assert await conn.fetchval("SELECT kind FROM voiceprints WHERE id = $1", vid) == "self"
        assert await conn.fetchval("SELECT speaker_map FROM recording_sessions WHERE id = $1", sid) in ({}, "{}")
        detail = (await review_hub.get_session_detail(conn, sealer, settings, sid2))["session"]
        assert detail["turns"] and all(t["is_self"] for t in detail["turns"])          # 另一场里的同一个声音也成了本人


@pytest.mark.asyncio(loop_scope="session")
async def test_voice_page_api_lists_confirms_and_plays_a_clip_without_keeping_audio(pool, clean, settings, monkeypatch) -> None:
    from starlette.testclient import TestClient

    from hakoniwa import server
    from test_review_module import OWNER_HEADERS

    sealer = Sealer(settings.seal_key.get_secret_value())
    drive = FakeDrive()
    drive.tree["f-rec"].append({"id": "a30", "name": "15点30分00秒.m4a", "mimeType": "audio/mp4", "size": "7000000"})
    async with pool.acquire() as conn, httpx.AsyncClient(transport=httpx.MockTransport(drive.handler)) as http:
        await _two_chunks(conn, sealer, settings, http, T0 + timedelta(hours=2))
        vid = await conn.fetchval("SELECT id FROM voiceprints WHERE kind = 'unknown'")
    cuts: list[tuple[bytes, float, float]] = []
    monkeypatch.setattr(voice, "cut_wav", lambda data, a, b: cuts.append((data, a, b)) or b"RIFF-clip")
    monkeypatch.setattr(server.state, "google_transport", httpx.MockTransport(drive.handler), raising=False)
    voice._AUDIO.clear()
    s = settings.model_copy(update={"dev_owner": True})
    with TestClient(server.build_app(s), client=("127.0.0.1", 5000)) as tc:
        hdrs = {**OWNER_HEADERS, "Origin": s.origin}
        assert tc.get("/api/space/review/sessions?date=2026-11-14", headers=OWNER_HEADERS).json()["voices_pending"] == 1
        page = tc.get("/api/space/review/voices", headers=OWNER_HEADERS).json()
        assert page["pending"] == 1 and page["voices"][0]["id"] == vid and page["people"] == []

        # 试听：按这一句在这块录音里的位置切（第 12 句从 120 秒起、4 秒长），同一个文件只去网盘取一次，回的音频不让浏览器存
        before = len([c for c in drive.calls if c[2].get("alt") == "media"])
        r = tc.get("/api/space/review/voices/clip?chunk=fanear:V1&seq=12", headers=OWNER_HEADERS)
        assert r.status_code == 200 and r.content == b"RIFF-clip" and r.headers["content-type"] == "audio/wav" and r.headers["cache-control"] == "no-store"
        assert cuts[0][0] == b"AUDIO-a0" and cuts[0][1] == pytest.approx(119.8) and cuts[0][2] == pytest.approx(124.2)
        assert tc.get("/api/space/review/voices/clip?chunk=fanear:V1&seq=13", headers=OWNER_HEADERS).status_code == 200
        assert len([c for c in drive.calls if c[2].get("alt") == "media"]) == before + 1
        assert tc.get("/api/space/review/voices/clip?chunk=fanear:nope&seq=1", headers=OWNER_HEADERS).status_code == 404
        assert tc.get("/api/space/review/voices/clip?chunk=fanear:V1", headers=OWNER_HEADERS).status_code == 400

        # 写个名字：没有这个人就新建，再认一个同名的就挂到同一个人上
        r = tc.post(f"/api/space/review/voices/{vid}", headers=hdrs, json={"as": "person", "new_person_name": "示例联系人"})
        body = r.json()
        assert r.status_code == 200 and body["pending"] == 0 and [p["name"] for p in body["people"]] == ["示例联系人"]
        mine = next(v for v in body["voices"] if v["id"] == vid)
        assert mine["name"] == "示例联系人" and mine["person_id"] == body["people"][0]["id"] and mine["kind"] == "person"
        r = tc.post("/api/space/review/voices/3", headers=hdrs, json={"as": "person", "new_person_name": "示例联系人"})
        assert len(r.json()["people"]) == 1 and next(v for v in r.json()["voices"] if v["id"] == 3)["person_id"] == mine["person_id"]
        assert tc.post(f"/api/space/review/voices/{vid}", headers=hdrs, json={"as": "nope"}).status_code == 400


def test_cut_wav_takes_the_asked_seconds():
    import io
    import wave
    src = io.BytesIO()
    with wave.open(src, "wb") as w:      # 3 秒、8k 的录音：第 1 秒静音，后面是方波
        w.setnchannels(1); w.setsampwidth(2); w.setframerate(8000)
        w.writeframes(b"\x00\x00" * 8000 + (b"\x00\x40" * 4 + b"\x00\xc0" * 4) * 2000)
    with wave.open(io.BytesIO(voice.cut_wav(src.getvalue(), 0.5, 2.0)), "rb") as w:
        assert (w.getnchannels(), w.getsampwidth(), w.getframerate()) == (1, 2, voice.SR)
        assert abs(w.getnframes() - int(1.5 * voice.SR)) <= voice.SR // 20
        frames = w.readframes(w.getnframes())
    quiet, loud = frames[: voice.SR // 2], frames[voice.SR * 2 // 2 + 3200:]      # 前 0.25 秒还在静音里，1 秒以后是方波
    assert max(quiet) == 0 and max(loud) > 0
    with pytest.raises(voice.VoiceError):
        voice.cut_wav(src.getvalue(), 10.0, 12.0)       # 超出录音长度


def test_who_is_speaking_order_session_binding_then_confirmed_voice_then_number():
    def chunk(person=None, name=""):
        sents = [{"seq": i, "started_at": T0 + timedelta(seconds=i * 3), "ended_at": T0 + timedelta(seconds=i * 3 + 2), "is_me": False, "speaker": "声音 28",
                  "text": f"第{i}句", "voice": "other", "voice_id": 5, "voice_person": person, "voice_name": name} for i in range(3)]
        return [{"client_id": "c1", "started_at": T0, "flagged": False, "plain_transcript": "", "sentences": sents}]
    people = {2: {"id": 2, "name": "示例联系人"}, 9: {"id": 9, "name": "示例联系人"}}

    def who(chunks, smap=None):
        turns, _ = review_hub.parse_transcript_turns(chunks, JST, speaker_map=smap or {}, people_by_id=people)
        return {(t["raw_speaker"], t["speaker_label"], t["person_id"], t["trust"]) for t in turns}
    assert who(chunk()) == {("声纹 5", "声纹 5", None, "anonymous")}                                   # 没认过：只有编号，不用饭耳标的「声音 28」
    assert who(chunk(person=2)) == {("声纹 5", "示例联系人", 2, "voice")}                                    # 确认页上认过这条声纹
    assert who(chunk(name="一起吃饭的一个人")) == {("声纹 5", "一起吃饭的一个人", None, "voice")}       # 只写了名字、没挂人物
    old = {"声音 28": {"name": "示例联系人", "person_id": 9, "is_self": False}}
    assert who(chunk(), old) == {("声纹 5", "示例联系人", 9, "session")}                                     # 声纹尚未认人时，沿用历史饭耳占位绑定
    assert who(chunk(person=2), old) == {("声纹 5", people[2]["name"], 2, "voice")}                    # 已确认的声纹高于陈旧饭耳占位标签，避免 UI 改不掉死锁
    new = {**old, "声纹 5": {"name": "我", "person_id": None, "is_self": True}}
    assert who(chunk(person=2), new) == {("声纹 5", "我", None, "session")}                            # 这一场按声纹认过：最优先


# ---------- 没挂上的短句：按单句、按饭耳在这一块里的标签补挂；剩下的代号合成「说话人」 ----------

def test_short_leftovers_join_a_voice_only_on_solid_evidence():
    prints = PRINTS + [{"id": 9, "kind": "unknown", "scene": "", "vec": STRANGER}]
    lone = _apart(51)
    base = ([{"seq": i, "dur": 4.0, "ratio": 0.9, "vec": near("guest"), "label": "示例联系人", "at": i * 5.0} for i in range(8)]                   # 示例联系人 32 秒
            + [{"seq": 10 + i, "dur": 4.0, "ratio": 0.9, "vec": _like(STRANGER), "label": "声音 22", "at": 50 + i * 5.0} for i in range(8)])   # 没名字的声音 32 秒
    # 这几句自己聚成一个只有几秒的小声槽（都带着同一种杂音 lone），整段哪条声纹都够不上，要靠单句和标签
    extra = [
        {"seq": 30, "dur": 1.2, "ratio": 0.9, "vec": BASE["guest"] + 1.7 * lone, "label": "", "at": 100.0},          # 单句像示例联系人（0.51），另一个声音一点不像 → 挂
        {"seq": 31, "dur": 0.5, "ratio": 0.9, "vec": None, "label": "声音 22", "at": 102.0},                          # 没有向量，但饭耳这个标签的句子全挂在声纹 9 上 → 挂
        {"seq": 32, "dur": 0.5, "ratio": 0.9, "vec": None, "label": "说话人 7", "at": 104.0},                         # 没证据 → 不挂
        {"seq": 33, "dur": 1.2, "ratio": 0.9, "vec": BASE["guest"] + 1.7 * lone, "label": "声音 22", "at": 106.0},    # 声音说示例联系人、标签说声纹 9 → 不挂
        {"seq": 34, "dur": 1.5, "ratio": 0.9, "vec": BASE["guest"] + STRANGER + 1.5 * lone, "label": "", "at": 108.0},   # 两个都像（各 0.49）、分不出 → 不挂
        {"seq": 36, "dur": 1.2, "ratio": 0.9, "vec": 0.1 * BASE["guest"] + lone, "label": "", "at": 110.0},             # 谁都不像 → 不挂
        {"seq": 35, "dur": 0.5, "ratio": 0.9, "vec": None, "label": "", "at": 22.0},                                   # 夹在示例联系人两句中间、没证据 → 不挂（多半是别人应的一声）
    ]
    got = {m["seq"]: m for m in voice.decide(base + extra, prints)}
    assert (got[30]["kind"], got[30]["voiceprint_id"]) == ("other", 3)
    assert (got[31]["kind"], got[31]["voiceprint_id"]) == ("other", 9)
    assert got[30]["slot"] == 0 and got[33]["slot"] not in (0, got[0]["slot"], got[10]["slot"])      # 补挂的记成不属于哪个声槽；那几句原本在自己的小声槽里
    assert [got[i]["voiceprint_id"] for i in (32, 33, 34, 35, 36)] == [None] * 5 and {got[i]["kind"] for i in (32, 33, 34, 35, 36)} == {"other"}

    # 认成本人的线更高：单句 0.5 像本人不够（整段的线是 0.5，单句要 0.6）；饭耳这个标签的句子都是本人的，可以
    me = ([{"seq": 100 + i, "dur": 4.0, "ratio": 0.9, "vec": near("self"), "label": "说话人 1", "at": 300 + i * 5.0} for i in range(4)]
          + [{"seq": 104, "dur": 0.5, "ratio": 0.9, "vec": None, "label": "", "at": 318.0}]                    # 夹在两句本人中间的碎句
          + [{"seq": 105 + i, "dur": 4.0, "ratio": 0.9, "vec": near("self"), "label": "说话人 1", "at": 320 + i * 5.0} for i in range(4)])
    got = {m["seq"]: m for m in voice.decide(me + base[:8] + [
        {"seq": 40, "dur": 1.2, "ratio": 0.9, "vec": BASE["self"] + 1.7 * lone, "label": "", "at": 200.0},
        {"seq": 43, "dur": 1.2, "ratio": 0.9, "vec": 0.1 * BASE["self"] + lone, "label": "", "at": 204.0},
        {"seq": 41, "dur": 0.5, "ratio": 0.9, "vec": None, "label": "说话人 1", "at": 202.0}], prints)}
    assert got[40]["kind"] == "other" and got[40]["voiceprint_id"] is None
    assert (got[41]["kind"], got[41]["voiceprint_id"]) == ("self", 1)
    assert got[104]["kind"] == "other"                                    # 有别人在场的块：夹在两句本人中间也不跟着算本人
    assert {m["seq"]: m for m in voice.decide(me, prints)}[104]["kind"] == "self"      # 独处的块照旧


def test_leftover_fanear_codes_show_as_one_speaker_but_names_and_old_bindings_stay():
    def sent(seq, speaker, **kw):
        return {"seq": seq, "started_at": T0 + timedelta(seconds=seq * 3), "ended_at": T0 + timedelta(seconds=seq * 3 + 2), "is_me": False,
                "speaker": speaker, "text": f"第{seq}句", "voice": "other", "voice_id": None, "voice_person": None, "voice_name": "", **kw}
    sents = [sent(0, "说话人 3"), sent(1, "说话人 3"), sent(2, "声音 22"), sent(3, "示例联系人"), sent(4, ""), sent(5, "说话人 3", voice=None),
             sent(6, "说话人 9", voice="nonspeech")]
    chunks = [{"client_id": "c1", "started_at": T0, "flagged": False, "plain_transcript": "", "sentences": sents}]
    turns, _ = review_hub.parse_transcript_turns(chunks, JST)
    assert [(t["raw_speaker"], t["text"]) for t in turns] == [
        ("说话人", "第0句第1句"), ("说话人", "第2句"),          # 代号合成「说话人」，但饭耳的代号换了就另起一行
        ("示例联系人", "第3句"), ("说话人", "第4句"),                # 它起的名字照旧
        ("说话人 3", "第5句"),                                   # 没过声纹的句子不动
        ("说话人", "第6句")]                                     # 不是人声的行，饭耳给的代号也不留
    smap = {"说话人 3": {"name": "示例联系人", "person_id": 2, "is_self": False}}
    turns, _ = review_hub.parse_transcript_turns(chunks, JST, speaker_map=smap, people_by_id={2: {"id": 2, "name": "示例联系人"}})
    assert [(t["raw_speaker"], t["speaker_label"], t["person_id"]) for t in turns][:2] == [("说话人 3", "示例联系人", 2), ("说话人", "说话人", None)]   # 这一场以前按代号认过的照旧


def test_humanlike_noise_print_does_not_swallow_people_in_the_same_room():
    # 回归（2026-11-15）：用户把一个带人声的声音（店里的嘈杂）标成「环境声或广播」后，同一间屋里的人和它有六成多像，
    # 整段被收成了「不是人声」。认过的人更像自己的声纹，不该被它盖掉
    babble = BASE["guest"] + 1.1 * _apart(61)                       # 和示例联系人的声纹约 0.67 像
    babble = babble / np.linalg.norm(babble)
    prints = PRINTS + [{"id": 21, "kind": "nonspeech", "scene": "", "vec": babble}]
    assert 0.6 < float(babble @ BASE["guest"]) < 0.75
    person = voice.decide([{"seq": i, "dur": 4.0, "ratio": 0.9, "vec": near("guest", 0.03)} for i in range(8)], prints)
    noise = voice.decide([{"seq": i, "dur": 4.0, "ratio": 0.9, "vec": babble + _r2.normal(size=DIM) * 0.02} for i in range(8)], prints)
    assert {(m["kind"], m["voiceprint_id"]) for m in person} == {("other", 3)}            # 示例联系人还是示例联系人
    assert {(m["kind"], m["voiceprint_id"]) for m in noise} == {("nonspeech", 21)}        # 那个嘈杂声本身照旧收起


def test_two_self_prints_backing_each_other_beat_a_similar_sounding_person():
    # 回归（2026-11-15）：用户在确认页上认了深夜口述的声音是自己，它和另一个人的声纹有五六成像。
    # 一段口述对这条本人声纹 0.88、对那个人 0.85、对近处的本人 0.48：差不到 0.10，整段会被挂到那个人名下
    S, u, v = BASE["self"], _apart(71), _apart(72)
    v = v - (v @ u) * u
    v = v / np.linalg.norm(v)
    unit = lambda x: x / np.linalg.norm(x)      # noqa: E731
    mine, other = unit(0.2 * S + 0.95 * u + 0.1 * v), unit(0.7 * u + 0.7 * v)
    prints = [{"id": 1, "kind": "self", "scene": "near", "vec": S}, {"id": 12, "kind": "self", "scene": "far", "vec": mine},
              {"id": 11, "kind": "person", "scene": "", "vec": other}]
    talk = unit(0.48 * S + 0.75 * u + 0.45 * v)
    assert float(talk @ mine) - float(talk @ other) < voice.SELF_FAR_MARGIN and float(talk @ S) < voice.SELF_NEAR_T
    got = voice.decide([{"seq": i, "dur": 5.0, "ratio": 0.9, "vec": talk + _r2.normal(size=DIM) * 0.01} for i in range(6)], prints)
    assert {(m["kind"], m["voiceprint_id"]) for m in got} == {("self", 12)}
    # 那个人自己的声音：对这条本人声纹也有七成多像，但对近处的本人不像，不会被认成本人
    got = voice.decide([{"seq": i, "dur": 5.0, "ratio": 0.9, "vec": other + _r2.normal(size=DIM) * 0.01} for i in range(6)], prints)
    assert float(other @ mine) >= voice.SELF_BOTH_T and {(m["kind"], m["voiceprint_id"]) for m in got} == {("other", 11)}


def test_segment_as_close_to_me_as_to_a_named_person_gets_no_name():
    # 回归（2026-11-15）：聚会里一段声音对「示例联系人」0.84、对本人的声纹 0.85。本人这边没高出 0.10 不算本人，
    # 结果落到了示例联系人名下，那场 13 分钟「示例联系人」的话其实分不清是不是用户自己说的
    u, v, w = _apart(81), _apart(82), _apart(83)
    v = v - (v @ u) * u
    v = v / np.linalg.norm(v)
    unit = lambda x: x / np.linalg.norm(x)      # noqa: E731
    room = unit(u + 0.25 * v)                                               # 这段声音
    me_far, hua = unit(u + 0.25 * v + 0.6 * w), unit(u + 0.25 * v - 0.6 * w + 0.1 * v)
    prints = [{"id": 1, "kind": "self", "scene": "near", "vec": BASE["self"]}, {"id": 8, "kind": "self", "scene": "far", "vec": me_far},
              {"id": 2, "kind": "person", "scene": "", "vec": hua}]
    seg = [{"seq": i, "dur": 5.0, "ratio": 0.9, "vec": room + _r2.normal(size=DIM) * 0.01} for i in range(6)]
    assert abs(float(room @ me_far) - float(room @ hua)) < 0.05 and float(room @ hua) > voice.VOICE_T
    assert {(m["kind"], m["voiceprint_id"]) for m in voice.decide(seg, prints)} == {("other", None)}        # 两边都不挂
    # 同一块里还有别人在场：这一整段也不拆开一句句挂到那个人身上，留着等并成新声音
    chen = [{"seq": 50 + i, "dur": 5.0, "ratio": 0.9, "vec": near("guest", 0.03)} for i in range(6)]
    both = {m["seq"]: m for m in voice.decide(seg + chen, prints + [{"id": 3, "kind": "person", "scene": "", "vec": BASE["guest"]}])}
    assert {both[i]["voiceprint_id"] for i in range(6)} == {None} and {both[50 + i]["voiceprint_id"] for i in range(6)} == {3}
    # 同一段声音：最像的是一条还没名字的声纹 → 挂上去等用户听（不算给谁安名字）
    fresh = prints + [{"id": 30, "kind": "unknown", "scene": "", "vec": room}]
    assert {(m["kind"], m["voiceprint_id"]) for m in voice.decide(seg, fresh)} == {("other", 30)}
    # 认过的人自己的声音（像到 0.9 以上）不受影响，哪怕本人的声纹也有七八成像
    own = [{"seq": i, "dur": 5.0, "ratio": 0.9, "vec": hua + _r2.normal(size=DIM) * 0.01} for i in range(6)]
    assert float(hua @ me_far) > 0.4 and {(m["kind"], m["voiceprint_id"]) for m in voice.decide(own, prints)} == {("other", 2)}


@pytest.mark.asyncio(loop_scope="session")
async def test_sync_transcribes_gdrive_audio_via_moss_asr_when_fanear_asr_is_off(pool, clean, settings) -> None:
    """饭耳关掉转写时：网盘有录音、库里没句子 → 箱庭自动调 moss-asr 转写、入库并复用解码音频算声纹；已有块不重复转。"""
    from pydantic import SecretStr
    sealer = Sealer(settings.seal_key.get_secret_value())
    drive = FakeDrive()
    drive.tree["f-rec"] = [{"id": "f-a1", "name": "15点00分02秒.m4a", "mimeType": "audio/mp4", "size": "7000000"}]
    asr_calls: list[str] = []
    poll_n = 0

    def handler(req: httpx.Request) -> httpx.Response:
        nonlocal poll_n
        if req.url.host == "asr.test":
            assert req.headers.get("authorization") == "Bearer k-asr"
            if req.method == "POST" and req.url.path == "/v1/audio/transcriptions":
                asr_calls.append(str(req.url))
                return httpx.Response(202, json={"id": "job-1", "status": "queued"})
            if req.method == "GET" and req.url.path == "/v1/audio/transcriptions/job-1":
                poll_n += 1
                if poll_n == 1:
                    return httpx.Response(200, json={"id": "job-1", "status": "processing"})
                segs = ([{"start": i * 10.0, "end": i * 10.0 + 4.0, "speaker": "S01", "text": f"我第{i}句说今天的事。"} for i in range(8)]
                        + [{"start": 100.0 + i * 10.0, "end": 104.0 + i * 10.0, "speaker": "S02", "text": f"对方第{i}句回应。"} for i in range(8)])
                return httpx.Response(200, json={"id": "job-1", "status": "completed", "segments": segs})
        return drive.handler(req)

    # 8 句本人 + 8 句客人
    eng = FakeEngine(lambda i, a, b: (near("self") if i < 8 else near("guest"), 0.9))
    asr_settings = settings.model_copy(update={"asr_url": "http://asr.test", "asr_key": SecretStr("k-asr")})
    now = T0 + timedelta(hours=2)

    async with pool.acquire() as conn, httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        await _setup(conn, sealer)
        # 1) 异步三阶段状态机：第 1 轮投递 202 持久化 job_id 立刻返回，不阻塞等转写
        t1 = await voice.sync(conn, sealer, asr_settings, days=3, engine=eng, http=http, now=now)
        assert t1["submitted"] == 1 and t1["inflight"] == 1 and t1["transcribed"] == 0 and t1["asr_error"] == 0
        assert len(asr_calls) == 1
        jrow = await conn.fetchrow("SELECT status, asr_job_id FROM voice_asr_jobs WHERE chunk_id = 'gdrive:f-a1'")
        assert jrow is not None and jrow["status"] == "submitted" and jrow["asr_job_id"] == "job-1"

        # 2) 第 2 轮轮询见 processing：保持在途、绝不重复 POST 制造队列堆积
        t2 = await voice.sync(conn, sealer, asr_settings, days=3, engine=eng, http=http, now=now + timedelta(minutes=2))
        assert t2["submitted"] == 0 and t2["inflight"] == 1 and t2["transcribed"] == 0 and len(asr_calls) == 1

        # 3) 第 3 轮轮询见 completed：收割入库并顺手算完声纹
        out = await voice.sync(conn, sealer, asr_settings, days=3, engine=eng, http=http, now=now + timedelta(minutes=4))
        assert out["transcribed"] == 1 and out["asr_error"] == 0 and out["done"] == 1
        assert (out["self"], out["other"]) == (8, 8)
        assert len(asr_calls) == 1
        row = await conn.fetchrow("SELECT client_id, device, on_date, created_by FROM day_recordings WHERE client_id = 'gdrive:f-a1'")
        assert row is not None and row["device"] == "饭耳" and str(row["on_date"]) == "2026-11-14" and row["created_by"] == "asr:moss"
        assert await conn.fetchval("SELECT count(*) FROM recording_sentences WHERE chunk_id = 'gdrive:f-a1'") == 16
        assert await conn.fetchval("SELECT status FROM voice_asr_jobs WHERE chunk_id = 'gdrive:f-a1'") == "done"

        # 4) 再跑一次：幂等跳过，不再调 ASR 也不重算声纹
        out2 = await voice.sync(conn, sealer, asr_settings, days=3, engine=eng, http=http, now=now + timedelta(minutes=6))
        assert out2["transcribed"] == 0 and out2["submitted"] == 0 and out2["pending"] == 0 and len(asr_calls) == 1

        # 5) 如果库里已经有一条时间重合的饭耳推送记录（如 fanear:V1 在 15:00:00），不重复用 ASR 转 f-a1
        await conn.execute("DELETE FROM day_recordings WHERE client_id = 'gdrive:f-a1'")
        await conn.execute("DELETE FROM voice_asr_jobs WHERE chunk_id = 'gdrive:f-a1'")
        await fanear.store(conn, sealer, _push(n=8, chunk="V1"))
        out3 = await voice.sync(conn, sealer, asr_settings, days=3, engine=eng, http=http, now=now + timedelta(minutes=8))
        assert out3["transcribed"] == 0 and out3["submitted"] == 0 and len(asr_calls) == 1 and out3["done"] == 1


@pytest.mark.asyncio(loop_scope="session")
async def test_spool_and_gdrive_asr_unreadable_audio_marks_unreadable_without_failing_round(pool, clean, settings, tmp_path) -> None:
    """回归（2026-11-19）：无 moov 的手表 .m4a 缓冲块在 ASR 预解码阶段报 InvalidDataError 时，
    必须标成 unreadable 并写进 voice_chunks，删除已归档本地缓存，不再每小时重试报错；
    仅存在于 Drive 的损坏文件同理标成 unreadable 并清理退避表，不再次下载。"""
    from pydantic import SecretStr

    sealer = Sealer(settings.seal_key.get_secret_value())
    drive = FakeDrive()
    drive.tree["f-rec"] = [
        {"id": "drive-bad-spool", "name": "10点03分31秒.m4a", "mimeType": "audio/mp4", "size": "976971"},
    ]
    bad_bytes = b"\x00\x00\x00\x1cftypM4A \x00\x00\x00\x00M4A mp42isom"

    class _MockDecodeEngine:
        def __init__(self) -> None:
            self.decoded: list[bytes] = []

        def decode(self, data: bytes):
            self.decoded.append(data)
            raise _InvalidAudio()

        def analyze(self, wav, spans):
            return [(None, 0.0) for _ in spans]

    def handler(req: httpx.Request) -> httpx.Response:
        if req.url.host == "asr.test":
            raise AssertionError("无法解码的录音不应发往 moss-asr")
        return drive.handler(req)

    eng = _MockDecodeEngine()
    asr_settings = settings.model_copy(update={
        "voice_model_dir": str(tmp_path / "models"),
        "asr_url": "http://asr.test",
        "asr_key": SecretStr("k-asr"),
    })
    cid_spool = "watch-BAD-SPOOL"
    mp, bp = voice._spool_paths(voice.spool_dir(asr_settings), cid_spool)
    voice._save_spool_meta(mp, sealer, {
        "chunk_id": cid_spool,
        "device": "箱庭手表",
        "started_at": (T0 - timedelta(hours=5)).isoformat(),
        "ended_at": (T0 - timedelta(hours=4, minutes=56)).isoformat(),
        "day_str": "2026-11-14",
        "filename": "10点03分31秒.m4a",
        "archived": True,
        "drive_file_id": "drive-bad-spool",
        "transcribe_state": "pending",
    })
    voice._atomic_write_bytes(bp, sealer.seal_bytes(bad_bytes))
    now = T0 + timedelta(hours=2)

    async with pool.acquire() as conn, httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        await _setup(conn, sealer)

        # 1) spool 坏音频：标成 unreadable，不计 error/asr_error，删除已归档 .bin.enc，不向 day_recordings 写空录音
        out1 = await voice.sync(conn, sealer, asr_settings, days=3, engine=eng, http=http, now=now)
        assert out1["error"] == 0 and out1["asr_error"] == 0 and out1["unreadable"] == 1
        assert len(eng.decoded) == 1
        meta_after = voice._load_spool_meta(mp, sealer)
        assert meta_after is not None and meta_after["transcribe_state"] == "unreadable"
        assert meta_after["drive_file_id"] == "drive-bad-spool"
        assert "Invalid data found when processing input" in meta_after["error"]
        assert not bp.exists()
        spool_row = await conn.fetchrow(
            "SELECT status, error, drive_file_id FROM voice_chunks WHERE chunk_id = $1", cid_spool,
        )
        assert spool_row["status"] == "unreadable"
        assert spool_row["drive_file_id"] == "drive-bad-spool"
        assert "Invalid data found when processing input" in spool_row["error"]
        assert await conn.fetchval("SELECT count(*) FROM day_recordings WHERE client_id = $1", cid_spool) == 0

        # 2) 再跑一轮：既不重跑 spool，也不会在 Drive 扫到 drive-bad-spool 重新下载解码
        eng.decoded.clear()
        out2 = await voice.sync(conn, sealer, asr_settings, days=3, engine=eng, http=http, now=now + timedelta(hours=2))
        assert out2["unreadable"] == 0 and out2["error"] == 0 and out2["asr_error"] == 0 and eng.decoded == []

        # 3) 仅在 Drive 的坏音频（之前还被退避表记过一次）也用 spool_meta 记为 unreadable 且删退避记录
        drive.tree["f-rec"].append({"id": "drive-bad-only", "name": "15点10分00秒.m4a", "mimeType": "audio/mp4", "size": "888"})
        drive.blobs["drive-bad-only"] = bad_bytes
        await conn.execute(
            "INSERT INTO voice_asr_failures(drive_file_id, attempts, last_error, retry_after) VALUES ('drive-bad-only', 1, 'old', $1)",
            now - timedelta(minutes=1),
        )
        out3 = await voice.sync(conn, sealer, asr_settings, days=3, engine=eng, http=http, now=now + timedelta(hours=3))
        assert out3["unreadable"] == 1 and out3["error"] == 0 and out3["asr_error"] == 0
        mp2, _ = voice._spool_paths(voice.spool_dir(asr_settings), "gdrive:drive-bad-only")
        m2 = voice._load_spool_meta(mp2, sealer)
        assert m2 is not None and m2["transcribe_state"] == "unreadable" and m2["drive_file_id"] == "drive-bad-only" and m2["from_gdrive_scan"] is True
        drive_row = await conn.fetchrow(
            "SELECT status, drive_file_id FROM voice_chunks WHERE chunk_id = 'gdrive:drive-bad-only'",
        )
        assert drive_row["status"] == "unreadable" and drive_row["drive_file_id"] == "drive-bad-only"
        assert await conn.fetchval("SELECT count(*) FROM day_recordings WHERE client_id = 'gdrive:drive-bad-only'") == 0
        assert await conn.fetchval("SELECT count(*) FROM voice_asr_failures WHERE drive_file_id = 'drive-bad-only'") == 0

        # 4) 再跑一轮不再重新下载或解码
        eng.decoded.clear()
        out4 = await voice.sync(conn, sealer, asr_settings, days=3, engine=eng, http=http, now=now + timedelta(hours=5))
        assert out4["unreadable"] == 0 and out4["error"] == 0 and eng.decoded == []


@pytest.mark.asyncio(loop_scope="session")
async def test_bind_session_speaker_unbind_clears_mapping_alias_voice_and_prevents_fallback(pool, clean, settings) -> None:
    """说话人解绑：清本场映射并阻止回落到别名/姓名撞车提示、清全局别名、退回声纹待认，同步刷新 turns 与 analysis_sealed。"""
    import json
    from starlette.testclient import TestClient

    from hakoniwa import domains, recording_text, review_hub, server
    from test_review_module import OWNER_HEADERS

    sealer = Sealer(settings.seal_key.get_secret_value())
    async with pool.acquire() as conn:
        p = await domains.create(conn, domains.COLLECTIONS["people"], {"name": "示例联系人", "relation": "朋友"}, sealer, "owner", "test")
        pid = int(p["id"])
        cid = "fanear:unbind-1"
        t0 = T0 - timedelta(days=1)
        await conn.execute(
            """INSERT INTO day_recordings(client_id, device, started_at, ended_at, on_date, lang, transcript, flagged, created_by)
               VALUES ($1, 'fanear', $2, $3, $4, 'zh', $5, false, 'owner')""",
            cid, t0, t0 + timedelta(minutes=2), t0.date(), sealer.seal("示例联系人：下周我来对接。\n说话人A：好，我记一下。"),
        )
        turns_init, _ = review_hub.parse_transcript_turns(await recording_text.load_chunks(conn, sealer, [cid]), JST)
        analysis = {
            "source": "llm_verified",
            "input_hash": review_hub.turns_hash(turns_init),
            "self_speaker": "说话人A",
            "four_dimensions": {
                "counterparty_gaps": {"items": [{"turn_idx": 0, "speaker": "示例联系人", "person_id": pid, "issue": "待确认"}]},
            },
            "promises": [{"turn_idx": 0, "speaker": "示例联系人", "person_id": pid, "direction": "对方答应的", "text": "下周对接"}],
            "people_increments": [{"turn_idx": 0, "person_id": pid, "person_name": "示例联系人", "note": "负责对接"}],
        }
        sid = await conn.fetchval(
            """INSERT INTO recording_sessions(on_date, session_key, started_at, ended_at, chunk_ids, title, analysis_sealed, speaker_map)
               VALUES ($1, 'unbind-s1', $2, $3, $4, $5, $6, '{}'::jsonb) RETURNING id""",
            t0.date(), t0, t0 + timedelta(minutes=2), [cid], sealer.seal("测试对话"), sealer.seal(json.dumps(analysis, ensure_ascii=False)),
        )

        # 先绑定：示例联系人 -> 人物档案（写全局 speaker_aliases），说话人A -> 本人
        await review_hub.bind_session_speaker(conn, sealer, settings, session_id=sid, raw_speaker="示例联系人", person_id=pid)
        await review_hub.bind_session_speaker(conn, sealer, settings, session_id=sid, raw_speaker="说话人A", is_self=True)
        assert await conn.fetchval("SELECT person_id FROM speaker_aliases WHERE alias_name = '示例联系人'") == pid

        # 解绑「示例联系人」：清全局别名，写入 unbound=True 阻断姓名撞车建议（hint_person_id）与别名回落，并刷新 analysis_sealed
        out = await review_hub.bind_session_speaker(conn, sealer, settings, session_id=sid, raw_speaker="示例联系人", unbind=True)
        assert await conn.fetchval("SELECT count(*) FROM speaker_aliases WHERE alias_name = '示例联系人'") == 0
        smap = review_hub._json_dict(await conn.fetchval("SELECT speaker_map FROM recording_sessions WHERE id = $1", sid))
        assert smap["示例联系人"] == {"name": "示例联系人", "person_id": None, "is_self": False, "unbound": True}
        huage_sp = next(sp for sp in out["session"]["speakers"] if sp["raw_speaker"] == "示例联系人")
        assert huage_sp["person_id"] is None and not huage_sp["is_self"] and huage_sp["trust"] == "anonymous"
        assert huage_sp["hint_person_id"] is None and huage_sp["hint_name"] == ""
        saved_a = json.loads(sealer.open(await conn.fetchval("SELECT analysis_sealed FROM recording_sessions WHERE id = $1", sid)))
        assert saved_a["promises"][0]["person_id"] is None
        assert saved_a["four_dimensions"]["counterparty_gaps"]["items"][0]["person_id"] is None
        assert saved_a["people_increments"][0]["person_id"] is None

        # 解绑「说话人A」（不是我）：清本人状态并清空 llm 猜出的 self_speaker，不再反复提示「是你吗」
        out_self = await review_hub.bind_session_speaker(conn, sealer, settings, session_id=sid, raw_speaker="说话人A", unbind=True)
        spk_a = next(sp for sp in out_self["session"]["speakers"] if sp["raw_speaker"] == "说话人A")
        assert not spk_a["is_self"] and spk_a["person_id"] is None and spk_a["trust"] == "anonymous"
        saved_a2 = json.loads(sealer.open(await conn.fetchval("SELECT analysis_sealed FROM recording_sessions WHERE id = $1", sid)))
        assert saved_a2["self_speaker"] == ""

    # HTTP 契约验证：POST /api/space/review/bind-speaker 接受 {session_id, raw_speaker, unbind: true}
    s = settings.model_copy(update={"dev_owner": True})
    with TestClient(server.build_app(s), client=("127.0.0.1", 5000)) as tc:
        hdrs = {**OWNER_HEADERS, "Origin": s.origin}
        r_bind = tc.post("/api/space/review/bind-speaker", headers=hdrs, json={"session_id": sid, "raw_speaker": "示例联系人", "person_id": pid})
        assert r_bind.status_code == 200, r_bind.text
        r_unbind = tc.post("/api/space/review/bind-speaker", headers=hdrs, json={"session_id": sid, "raw_speaker": "示例联系人", "unbind": True})
        assert r_unbind.status_code == 200, r_unbind.text
        sp_after = next(sp for sp in r_unbind.json()["session"]["speakers"] if sp["raw_speaker"] == "示例联系人")
        assert sp_after["person_id"] is None and sp_after["trust"] == "anonymous" and sp_after["hint_person_id"] is None

    # 声纹代号（「声纹 <id>」）解绑：同步调用 voice.confirm(..., as_="pending") 退回待认并刷新本场与其他场次
    drive = FakeDrive()
    drive.tree["f-rec"].append({"id": "a30", "name": "15点30分00秒.m4a", "mimeType": "audio/mp4", "size": "7000000"})
    async with pool.acquire() as conn, httpx.AsyncClient(transport=httpx.MockTransport(drive.handler)) as http:
        await _two_chunks(conn, sealer, settings, http, T0 + timedelta(hours=2))
        await review_hub.sync_recording_sessions(conn, sealer, settings, T0.date())
        vid = await conn.fetchval("SELECT id FROM voiceprints WHERE kind = 'unknown'")
        v_sid1 = await conn.fetchval("SELECT id FROM recording_sessions WHERE 'fanear:V1' = ANY(chunk_ids)")
        v_sid2 = await conn.fetchval("SELECT id FROM recording_sessions WHERE 'fanear:V2' = ANY(chunk_ids)")
        v_label = f"声纹 {vid}"
        await review_hub.bind_session_speaker(conn, sealer, settings, session_id=v_sid1, raw_speaker=v_label, person_id=pid)
        assert await conn.fetchval("SELECT kind FROM voiceprints WHERE id = $1", vid) == "person"
        assert await voice.pending_count(conn) == 0

        out_v = await review_hub.bind_session_speaker(conn, sealer, settings, session_id=v_sid1, raw_speaker=v_label, unbind=True)
        vrow = await conn.fetchrow("SELECT kind, person_id, reviewed_at FROM voiceprints WHERE id = $1", vid)
        assert vrow["kind"] == "unknown" and vrow["person_id"] is None and vrow["reviewed_at"] is None
        assert await voice.pending_count(conn) == 1
        smap_v = review_hub._json_dict(await conn.fetchval("SELECT speaker_map FROM recording_sessions WHERE id = $1", v_sid1))
        assert smap_v[v_label] == {"name": v_label, "person_id": None, "is_self": False, "unbound": True}
        named1 = [t for t in out_v["session"]["turns"] if t["raw_speaker"] == v_label]
        assert named1 and all(t["speaker_label"] == v_label and t["person_id"] is None and not t["is_self"] and t["trust"] == "anonymous" for t in named1)
        detail2 = (await review_hub.get_session_detail(conn, sealer, settings, v_sid2))["session"]
        named2 = [t for t in detail2["turns"] if t["raw_speaker"] == v_label]
        assert named2 and all(t["speaker_label"] == v_label and t["person_id"] is None and not t["is_self"] and t["trust"] == "anonymous" for t in named2)


@pytest.mark.asyncio(loop_scope="session")
async def test_async_asr_inflight_cap_ttl_and_pipeline_status(pool, clean, settings, tmp_path, monkeypatch) -> None:
    """回归（2026-11-25 重构）：
    1) 本地手表缓冲 3 段同时待转写时，受 ASR_MAX_INFLIGHT=2 并发封顶，不会一口气塞爆单卡 GPU；
    2) 在途任务超过 ASR_JOB_TTL_S（35 分钟）仍未完成时，自动标 failed 并进入退避，释放并发槽位；
    3) voice.pipeline_status 与 /api/space/review/sessions 实时准确反映在途/排队/退避/待整理数量。"""
    from pydantic import SecretStr
    from starlette.testclient import TestClient

    from hakoniwa import server
    from test_review_module import OWNER_HEADERS

    sealer = Sealer(settings.seal_key.get_secret_value())
    s = settings.model_copy(update={
        "voice_model_dir": str(tmp_path / "models"),
        "asr_url": "http://asr.test",
        "asr_key": SecretStr("k-asr"),
        "dev_owner": True,
    })
    posts: list[str] = []
    job_states: dict[str, dict] = {}

    def handler(req: httpx.Request) -> httpx.Response:
        if req.url.host == "asr.test" and req.method == "POST":
            jid = f"j-{len(posts) + 1}"
            posts.append(jid)
            job_states[jid] = {"status": "processing"}
            return httpx.Response(202, json={"id": jid, "status": "queued"})
        if req.url.host == "asr.test" and req.method == "GET":
            jid = req.url.path.rsplit("/", 1)[-1]
            st = job_states.get(jid)
            if not st:
                return httpx.Response(404, json={"detail": "not found"})
            return httpx.Response(200, json={"id": jid, **st})
        return httpx.Response(404)

    eng = _BadThenGood()
    now = T0 + timedelta(hours=2)
    async with pool.acquire() as conn, httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        for i in range(3):
            at = T0 + timedelta(minutes=15 * i)
            await voice.ingest_audio(
                conn, sealer, s, http=http, chunk_id=f"watch-CAP-{i}", device="箱庭手表",
                started_at=at.isoformat(), ended_at=(at + timedelta(minutes=10)).isoformat(),
                flagged=False, ext=".m4a", data=f"GOOD-{i}".encode(),
            )
        # 第 1 轮：只投递 2 段，第 3 段留在 pending
        r1 = await voice.sync(conn, sealer, s, days=3, engine=eng, http=http, now=now)
        assert r1["submitted"] == 2 and r1["inflight"] == 2 and len(posts) == 2
        pipe1 = await voice.pipeline_status(conn, s, T0.date(), now)
        assert (pipe1["asr_active"], pipe1["asr_pending"], pipe1["asr_failed"]) == (2, 1, 0)

        # 第 2 轮（+4 分钟）：2 段仍在 processing，不重复投递也不越过并发上限
        r2 = await voice.sync(conn, sealer, s, days=3, engine=eng, http=http, now=now + timedelta(minutes=4))
        assert r2["submitted"] == 0 and r2["inflight"] == 2 and len(posts) == 2

        # 第 3 轮（+36 分钟）：j-1 还在卡着超 TTL 标 failed；j-2 完成收割；槽位空出立即补投第 3 段！
        job_states["j-2"] = {"status": "completed", "segments": [
            {"start": 0.2, "end": 2.0, "speaker": "S01", "text": "第二段录音顺利转写完成，记下来。"},
        ]}
        r3 = await voice.sync(conn, sealer, s, days=3, engine=eng, http=http, now=now + timedelta(minutes=36))
        assert r3["transcribed"] == 1 and r3["asr_error"] == 1 and r3["submitted"] == 1 and r3["inflight"] == 1
        assert len(posts) == 3
        pipe3 = await voice.pipeline_status(conn, s, T0.date(), now + timedelta(minutes=36))
        assert (pipe3["asr_active"], pipe3["asr_pending"], pipe3["asr_failed"]) == (1, 0, 1)

    with TestClient(server.build_app(s), client=("127.0.0.1", 5000)) as tc:
        resp = tc.get("/api/space/review/sessions?date=2026-11-14", headers=OWNER_HEADERS)
        assert resp.status_code == 200
        body = resp.json()
        assert "pipeline" in body and body["pipeline"]["asr_active"] == 1 and body["pipeline"]["asr_failed"] == 1
