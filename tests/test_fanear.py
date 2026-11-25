"""饭耳 FanEar 的 Webhook 进料口：用单独的密钥验、原样加密存、同一份正文不重复存、读要 sealed。"""

from __future__ import annotations

import pathlib
import sys

_ROOT = pathlib.Path(__file__).resolve().parent.parent
if str(_ROOT) not in sys.path or sys.path[0] != str(_ROOT):
    sys.path.insert(0, str(_ROOT))

import json

import asyncpg
import pytest
from starlette.testclient import TestClient

from hakoniwa import fanear, server
from hakoniwa.auth import create_key
from hakoniwa.seal import Sealer

from test_server import wired  # noqa: F401  年轮和中枢换成假的

PUSH = {"type": "transcript", "chunk": "c-1", "sentences": [{"start": 1.5, "speaker": "示例联系人", "text": "下周把合同发你"}]}


def test_verify_and_shape():
    assert fanear.verify("k", {"authorization": "Bearer k"}) and fanear.verify("k", {"x-fanear-token": "k"})
    assert not fanear.verify("k", {"authorization": "Bearer x"}) and not fanear.verify("k", {}) and not fanear.verify("", {"authorization": "Bearer "})
    assert fanear.shape(PUSH) == "chunk,sentences,type" and fanear.shape([PUSH]) == "[chunk,sentences,type]" and fanear.shape([]) == "[]" and fanear.shape("x") == "str"


@pytest.mark.asyncio(loop_scope="session")
async def test_webhook_stores_sealed_and_dedupes(pool, clean, settings, wired):  # noqa: F811
    async with pool.acquire() as c:
        reader = await create_key(c, "reader", ["read", "sealed"])
        plain = await create_key(c, "plain", ["read", "write"])
    raw = json.dumps(PUSH, ensure_ascii=False).encode()
    with TestClient(server.build_app(settings)) as tc:   # 没配密钥：什么都不收
        assert tc.post("/api/connectors/fanear", content=raw, headers={"Authorization": "Bearer s3cret"}).status_code == 503
    s = settings.model_copy(update={"fanear_webhook_secret": type(settings.seal_key)("s3cret")})
    with TestClient(server.build_app(s)) as tc:
        assert tc.post("/api/connectors/fanear", content=raw).status_code == 401
        assert tc.post("/api/connectors/fanear", content=raw, headers={"Authorization": "Bearer wrong"}).status_code == 401
        assert tc.post("/api/connectors/fanear", content=raw, headers={"Authorization": f"Bearer {reader}"}).status_code == 401   # 「人生」的 key 在这里不算数
        r = tc.post("/api/connectors/fanear", content=raw, headers={"Authorization": "Bearer s3cret"})
        assert r.status_code == 200 and r.json()["created"] is True, r.text
        again = tc.post("/api/connectors/fanear", content=raw, headers={"X-Fanear-Token": "s3cret"})
        assert again.json() == {"created": False, "id": r.json()["id"]}                                    # 同一份正文再推：不重复存
        assert tc.post("/api/connectors/fanear", content=b"{bad", headers={"Authorization": "Bearer s3cret"}).status_code == 400
        assert tc.post("/api/connectors/fanear", content=b"x" * (fanear.MAX_BYTES + 1), headers={"Authorization": "Bearer s3cret"}).status_code == 413
        # 读：饭耳那把密钥读不了，要「人生」的 sealed
        assert tc.get("/api/connectors/fanear/deliveries", headers={"Authorization": "Bearer s3cret"}).status_code == 401
        assert tc.get("/api/connectors/fanear/deliveries", headers={"Authorization": f"Bearer {plain}"}).status_code == 403
        listed = tc.get("/api/connectors/fanear/deliveries", headers={"Authorization": f"Bearer {reader}"}).json()["deliveries"]
        assert len(listed) == 1 and listed[0]["shape"] == "chunk,sentences,type" and listed[0]["mapped"] is False and "payload" not in listed[0]
        got = tc.get(f"/api/connectors/fanear/deliveries?id={listed[0]['id']}", headers={"Authorization": f"Bearer {reader}"}).json()
        assert got["payload"] == PUSH
        assert tc.get("/api/connectors/fanear/deliveries?id=999999", headers={"Authorization": f"Bearer {reader}"}).status_code == 404
    async with pool.acquire() as c:
        stored = await c.fetchval("SELECT payload FROM fanear_deliveries")
    assert "合同" not in stored and "示例联系人" not in stored   # 库里是密文


CHUNK = {"event": "transcript", "action": "created", "id": "c-9", "revision": "r1", "day": "2026-11-10", "timeZone": "Asia/Tokyo", "schema_version": 1,
         "data": {"chunkID": "C9", "start": "2026-11-10T10:49:35+09:00", "end": "2026-11-10T11:04:35+09:00", "sentences": [
             {"id": "C9@0", "start": "2026-11-10T10:49:36+09:00", "end": "2026-11-10T10:49:40+09:00", "isMe": False, "speakerName": "示例联系人", "text": "下周把合同发你，"},
             {"id": "C9@1", "start": "2026-11-10T10:49:40+09:00", "end": "2026-11-10T10:49:44+09:00", "isMe": False, "speakerName": "示例联系人", "text": "你看一下。"},
             {"id": "C9@2", "start": "2026-11-10T10:49:45+09:00", "end": "2026-11-10T10:49:47+09:00", "isMe": True, "speakerName": "aki", "text": "好的。"},
             {"id": "C9@3", "start": "2026-11-10T10:49:48+09:00", "end": "2026-11-10T10:49:50+09:00", "isMe": False, "speakerName": None, "text": "嗯。"},
             {"id": "C9@4", "start": "2026-11-10T10:49:51+09:00", "end": "2026-11-10T10:49:52+09:00", "isMe": False, "speakerName": "示例联系人", "text": "  "}]}}
# 2026-11-11 饭耳「测试」按钮真发来的那一条（原话照抄，只留用得到的字段）
TEST_EVENT = {"event": "test", "action": "created", "id": "test", "day": "2026-11-11", "trigger": "test", "schema_version": 1,
              "data": {"message": "饭耳 Webhook 测试", "example": {"chunkID": "00000000-0000-0000-0000-000000000000", "start": "2026-11-11T12:35:39.967+09:00",
                       "end": "2026-11-11T12:36:39.967+09:00", "sentences": [{"isMe": False, "speakerName": "示例说话人", "text": "这是饭耳发来的测试，不是真的录音内容。"}]}}}


@pytest.mark.asyncio(loop_scope="session")
@pytest.mark.parametrize("data,table", [
    ({"event": "snapshot", "id": "memory", "data": {"name": "memory", "content": {"me.md": "x"}}}, "fanear_notes"),
    (CHUNK, "day_recordings"),
])
async def test_apply_rolls_back_formal_write_and_mapping(pool, clean, settings, data, table):
    sealer = Sealer(settings.seal_key.get_secret_value())
    async with pool.acquire() as c:
        row_id = await c.fetchval(
            "INSERT INTO fanear_deliveries(digest, shape, bytes, payload) VALUES ($1, $2, $3, $4) RETURNING id",
            "rollback-test", "test", 1, sealer.seal("{}"),
        )
        await c.execute("""
            CREATE OR REPLACE FUNCTION pg_temp.fail_fanear_mapping() RETURNS trigger AS $$
            BEGIN
                RAISE EXCEPTION 'injected mapping failure';
            END;
            $$ LANGUAGE plpgsql;
            CREATE TRIGGER fail_fanear_mapping AFTER UPDATE ON fanear_deliveries
            FOR EACH ROW EXECUTE FUNCTION pg_temp.fail_fanear_mapping();
        """)
        try:
            with pytest.raises(asyncpg.RaiseError, match="injected mapping failure"):
                await fanear.apply(c, sealer, row_id, data)
            assert await c.fetchval(f"SELECT count(*) FROM {table}") == 0
            assert await c.fetchval("SELECT mapped_at FROM fanear_deliveries WHERE id = $1", row_id) is None
        finally:
            await c.execute("DROP TRIGGER fail_fanear_mapping ON fanear_deliveries")


def test_transcript_push_becomes_one_recording():
    rec = fanear.as_recording(CHUNK)
    assert rec == {"id": "fanear:C9", "device": "饭耳", "started_at": "2026-11-10T10:49:35+09:00", "ended_at": "2026-11-10T11:04:35+09:00",
                   "on_date": "2026-11-10", "transcript": "示例联系人：下周把合同发你，你看一下。\n我：好的。\n说话人：嗯。",
                   "sentences": CHUNK["data"]["sentences"]}
    assert fanear.as_recording(TEST_EVENT) is None                                   # 测试推送不进一天的记录
    assert fanear.as_recording({"event": "todo", "data": {"title": "发合同"}}) is None   # 不认得的种类只存原文
    assert fanear.as_recording({"event": "transcript", "data": {"sentences": [], "start": "x", "end": "y"}}) is None   # 没有 chunkID


@pytest.mark.asyncio(loop_scope="session")
async def test_webhook_maps_transcripts_into_day_log_and_replays(pool, clean, settings, wired):  # noqa: F811
    async with pool.acquire() as c:
        reader = await create_key(c, "reader", ["read", "sealed"])
    s = settings.model_copy(update={"fanear_webhook_secret": type(settings.seal_key)("s3cret")})
    h = {"Authorization": "Bearer s3cret"}
    with TestClient(server.build_app(s)) as tc:
        assert tc.post("/api/connectors/fanear", json=TEST_EVENT, headers=h).json()["mapped"] is False
        assert tc.post("/api/connectors/fanear", json=CHUNK, headers=h).json()["mapped"] is True
        edited = json.loads(json.dumps(CHUNK)) | {"action": "updated", "revision": "r2"}
        edited["data"]["sentences"][2]["text"] = "好的，周三前回你。"
        assert tc.post("/api/connectors/fanear", json=edited, headers=h).json()["mapped"] is True          # 改了字再推：更新同一条
        bad = json.loads(json.dumps(CHUNK)); bad["data"]["chunkID"] = "C10"; bad["data"]["start"] = "不是时间"
        r = tc.post("/api/connectors/fanear", json=bad, headers=h)
        assert r.status_code == 200 and r.json()["mapped"] is False                                         # 转不了也收下，不让饭耳一直重试
        day = tc.get("/api/connectors/day-log?date=2026-11-10", headers={"Authorization": f"Bearer {reader}"}).json()
        assert [(x["id"], x["device"]) for x in day["recordings"]] == [("fanear:C9", "饭耳")]
        assert day["recordings"][0]["transcript"] == "示例联系人：下周把合同发你，你看一下。\n我：好的，周三前回你。\n说话人：嗯。"
        mapped = {d["shape"]: d["mapped"] for d in tc.get("/api/connectors/fanear/deliveries", headers={"Authorization": f"Bearer {reader}"}).json()["deliveries"]}
        assert sum(mapped.values()) >= 1
    async with pool.acquire() as c:
        last = await c.fetchval("SELECT max(id) FROM fanear_deliveries")
    # Mac 从恢复点补的历史：这一块已有 Webhook 来的版本就不覆盖；没有的才补上；整份文件只存原文
    with TestClient(server.build_app(s)) as tc:
        old = json.loads(json.dumps(CHUNK)) | {"event": "transcript_history", "trigger": "mac-restore-point"}
        old["data"]["sentences"] = [{"isMe": False, "speakerName": None, "text": "恢复点里没有名字的旧版本"}]
        assert tc.post("/api/connectors/fanear", json=old, headers=h).json()["mapped"] is False
        fresh = json.loads(json.dumps(old)); fresh["data"]["chunkID"] = "C8"; fresh["day"] = "2026-11-09"
        fresh["data"]["start"], fresh["data"]["end"] = "2026-11-09T16:06:56+09:00", "2026-11-09T16:21:56+09:00"
        assert tc.post("/api/connectors/fanear", json=fresh, headers=h).json()["mapped"] is True
        assert tc.post("/api/connectors/fanear", json={"event": "snapshot", "id": "memory", "data": {"name": "memory", "content": {"me.md": "x"}}}, headers=h).json()["mapped"] is True   # 快照 2026-11-11 起抽成文字进 fanear_notes
        day = tc.get("/api/connectors/day-log?date=2026-11-10", headers={"Authorization": f"Bearer {reader}"}).json()
        assert "周三前回你" in day["recordings"][0]["transcript"]
        day9 = tc.get("/api/connectors/day-log?date=2026-11-09", headers={"Authorization": f"Bearer {reader}"}).json()
        assert day9["recordings"][0]["transcript"] == "说话人：恢复点里没有名字的旧版本"
    async with pool.acquire() as c:
        await c.execute("DELETE FROM fanear_deliveries WHERE id > $1", last)   # 下面数的是 Webhook 来的那四条
        await c.execute("DELETE FROM day_recordings WHERE client_id = 'fanear:C8'")
        assert await c.fetchval("SELECT count(*) FROM fanear_deliveries WHERE mapped_at IS NULL") == 2      # 测试推送和转不了的那条
        await c.execute("UPDATE fanear_deliveries SET mapped_at = NULL")
        assert await fanear.replay(c, Sealer(settings.seal_key.get_secret_value())) == {"seen": 4, "mapped": 2}
        assert await c.fetchval("SELECT count(*) FROM day_recordings") == 1


def test_sentence_rows_keep_time_speaker_and_drop_empty():
    rows = fanear.sentence_rows(CHUNK["data"]["sentences"] + ["x", {"text": "时间坏了", "start": "not-a-time", "isMe": False}])
    assert [r["seq"] for r in rows] == [0, 1, 2, 3, 4]                       # 空句（C9@4）和不是对象的不要，序号连着排
    assert rows[0]["key"] == "C9@0" and rows[0]["speaker"] == "示例联系人" and rows[0]["started_at"].isoformat() == "2026-11-10T10:49:36+09:00"
    assert rows[2]["is_me"] is True and rows[2]["speaker"] == ""              # 本人不记饭耳给的名字
    assert rows[3]["speaker"] == "" and rows[3]["is_me"] is False              # 没标说话人
    assert rows[4]["text"] == "时间坏了" and rows[4]["started_at"] is None     # 时间认不出：这一句照样留


@pytest.mark.asyncio(loop_scope="session")
async def test_transcript_push_stores_sentences_and_backfill_replays_them(pool, clean, settings):
    """086：逐句转写一句一行存下；改了字再推整块换掉；以前只存了文字的录音块能从原始推送补回来。"""
    sealer = Sealer(settings.seal_key.get_secret_value())
    raw = json.dumps(CHUNK, ensure_ascii=False).encode()
    async with pool.acquire() as c:
        assert (await fanear.store(c, sealer, raw))["mapped"] is True
        rows = await c.fetch("SELECT seq, sentence_key, started_at, is_me, speaker, body FROM recording_sentences WHERE chunk_id = 'fanear:C9' ORDER BY seq")
        assert [r["seq"] for r in rows] == [0, 1, 2, 3] and [r["is_me"] for r in rows] == [False, False, True, False]
        assert sealer.open(rows[0]["body"]) == "下周把合同发你，" and sealer.open(rows[0]["speaker"]) == "示例联系人"
        assert "合同" not in rows[0]["body"] and "示例联系人" not in rows[0]["speaker"]            # 库里是密文
        assert rows[1]["started_at"].isoformat() == "2026-11-10T01:49:40+00:00"

        # 饭耳改了字再推（少了一句）：这一块的句子整块换成新的
        revised = json.loads(raw)
        revised["revision"] = "r2"
        revised["data"]["sentences"] = revised["data"]["sentences"][:2]
        await fanear.store(c, sealer, json.dumps(revised, ensure_ascii=False).encode())
        assert await c.fetchval("SELECT count(*) FROM recording_sentences WHERE chunk_id = 'fanear:C9'") == 2

        # 086 之前入库的：只有文字，没有句子。重放按「压回文字和库里一字不差」挑推送，这里应挑中第二次（r2）
        await c.execute("DELETE FROM recording_sentences")
        assert await fanear.backfill_sentences(c, sealer, dry_run=True) == {"chunks": 1, "stored": 1, "sentences": 2, "mismatch": 0, "missing_recording": 0}
        assert await c.fetchval("SELECT count(*) FROM recording_sentences") == 0                  # 只数不写
        assert (await fanear.backfill_sentences(c, sealer))["sentences"] == 2
        assert await c.fetchval("SELECT count(*) FROM recording_sentences WHERE chunk_id = 'fanear:C9'") == 2
        assert (await fanear.backfill_sentences(c, sealer))["stored"] == 1                         # 重复跑不会翻倍
        assert await c.fetchval("SELECT count(*) FROM recording_sentences") == 2

        # 库里的文字和哪次推送都对不上（比如别处改过）：不动这一块，记 mismatch
        await c.execute("DELETE FROM recording_sentences")
        await c.execute("UPDATE day_recordings SET transcript = $1 WHERE client_id = 'fanear:C9'", sealer.seal("别处改过的文字"))
        out = await fanear.backfill_sentences(c, sealer)
        assert out["mismatch"] == 1 and out["stored"] == 0 and await c.fetchval("SELECT count(*) FROM recording_sentences") == 0
