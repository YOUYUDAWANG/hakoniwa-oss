"""录音文字一个出处（后端规范 4，2026-11-15 需求说明：「显示的和实际的不一样」「内部的管线也非常的混乱」）。

回归：复盘读的是带声纹和清洗结果的逐句，助手的上下文和回忆检索读的是入库时压扁的原文。
复盘判成「不是人声」的句子（打呼、环境声）、判成别人的句子，在助手那里还是「我：……」。
现在都从 recording_text 读：说话人按声纹，声纹没处理到的才用饭耳的 isMe；不是人声的去掉；复盘清洗收起的去掉。
"""

from __future__ import annotations

import json
from datetime import UTC, datetime, time, timedelta
from zoneinfo import ZoneInfo

import pytest

from hakoniwa import fanear, life_recall, life_sense, recording_text, review_hub, transcript_clean
from hakoniwa.seal import Sealer

JST = ZoneInfo("Asia/Tokyo")


def _payload(chunk: str, start: datetime, sentences: list[tuple[bool, str, str]]) -> bytes:
    """sentences：(isMe, 饭耳标的说话人, 原话)，每句隔 10 秒、说 3 秒。"""
    sents = [{"id": f"{chunk}-{i}", "start": (start + timedelta(seconds=10 * i)).isoformat(),
              "end": (start + timedelta(seconds=10 * i + 3)).isoformat(), "isMe": me, "speakerName": who, "text": text}
             for i, (me, who, text) in enumerate(sentences)]
    return json.dumps({"event": "transcript", "day": start.astimezone(JST).date().isoformat(),
                       "data": {"chunkID": chunk, "start": start.isoformat(), "end": (start + timedelta(minutes=15)).isoformat(),
                                "sentences": sents}}, ensure_ascii=False).encode()


async def _seed(conn, sealer):
    """A 块过了声纹：打呼（不是人声）、饭耳标成本人其实是电视里的人、示例联系人（声纹认过）、饭耳没认出其实是本人。
    B 块声纹还没处理：饭耳标成本人。C 块是只有整段文字的老录音。"""
    day = await conn.fetchval("SELECT current_date")
    t0 = datetime.combine(day, time(10, 0), JST)
    await fanear.store(conn, sealer, _payload("A", t0, [
        (True, "", "呼噜呼噜呼噜"),
        (True, "", "欢迎收看今天的节目"),
        (False, "示例联系人", "合同下周发你"),
        (False, "说话人 2", "好我周三前看完"),
    ]))
    await fanear.store(conn, sealer, _payload("B", t0 + timedelta(hours=1), [(True, "", "记得买牛奶")]))
    await conn.execute(
        """INSERT INTO day_recordings(client_id, device, started_at, ended_at, on_date, lang, transcript, flagged, created_by)
           VALUES ('rec-old', '手机', $1, $2, $3, 'zh', $4, false, 'test')""",
        t0 + timedelta(hours=2), t0 + timedelta(hours=2, minutes=5), day, sealer.seal("示例联系人：实验章周五交\n没有说话人的一行"))
    pid = await conn.fetchval("INSERT INTO people(name, created_by) VALUES ('示例联系人', 'owner') RETURNING id")
    vid = await conn.fetchval(
        "INSERT INTO voiceprints(kind, person_id, model, vec) VALUES ('person', $1, 'test', $2) RETURNING id", pid, sealer.seal("x"))
    for seq, kind, print_id in ((0, "nonspeech", None), (1, "other", None), (2, "other", vid), (3, "self", None)):
        await conn.execute("INSERT INTO voice_marks(chunk_id, seq, kind, voiceprint_id) VALUES ('fanear:A', $1, $2, $3)", seq, kind, print_id)
    return day, t0, vid


@pytest.mark.asyncio(loop_scope="session")
async def test_nijika_reads_voice_judged_lines_not_the_flattened_transcript(pool, clean, settings):
    sealer = Sealer(settings.seal_key.get_secret_value())
    async with pool.acquire() as conn:
        day, t0, vid = await _seed(conn, sealer)
        # 改之前助手读的就是这份：入库时按饭耳的 isMe 压扁的原文
        flat = sealer.open(await conn.fetchval("SELECT transcript FROM day_recordings WHERE client_id = 'fanear:A'"))
        assert flat == "我：呼噜呼噜呼噜欢迎收看今天的节目\n示例联系人：合同下周发你\n说话人 2：好我周三前看完"

        recs = {r["id"]: r for r in await recording_text.recordings_between(conn, sealer, on=day)}
        a = recs["fanear:A"]
        assert recording_text.as_text(a["lines"]) == "说话人：欢迎收看今天的节目\n示例联系人：合同下周发你\n我：好我周三前看完"
        assert a["dropped"] == {"nonspeech": 1, "cleaned": 0} and a["speaker_basis"] == "voice" and a["source"] == "sentences"
        assert [ln["code"] for ln in a["lines"]] == ["说话人", f"声纹 {vid}", "我"]
        b = recs["fanear:B"]
        assert recording_text.as_text(b["lines"]) == "我：记得买牛奶" and b["speaker_basis"] == "fanear"   # 声纹没处理到：用饭耳的 isMe，并标明
        old = recs["rec-old"]
        assert recording_text.as_text(old["lines"]) == "示例联系人：实验章周五交\n没有说话人的一行" and old["speaker_basis"] == "transcript"

        # 复盘拼的剧本行和这里是同一套代号
        chunks = await recording_text.load_chunks(conn, sealer, ["fanear:A"])
        turns, _ = review_hub.parse_transcript_turns(chunks, JST)
        assert [t["raw_speaker"] for t in turns if t["voice_kind"] != "nonspeech"] == [ln["code"] for ln in a["lines"]]

        # 助手的上下文（48 小时摘录、某天全文）、回忆检索都是这一份
        now = datetime.combine(day, time(18, 20), JST).astimezone(UTC)
        recent = {x["id"]: x for x in (await life_sense.recordings_recent(conn, sealer, now))["items"]}
        assert "呼噜" not in recent["fanear:A"]["excerpt"] and "我：欢迎收看" not in recent["fanear:A"]["excerpt"]
        assert recent["fanear:A"]["speakers"] == ["说话人", "示例联系人", "我"] and recent["fanear:A"]["speaker_basis"] == "voice"
        full = {x["id"]: x for x in (await life_sense.day_detail(conn, sealer, day, JST))["recordings"]}
        assert full["fanear:A"]["transcript"] == "说话人：欢迎收看今天的节目\n示例联系人：合同下周发你\n我：好我周三前看完"
        assert full["rec-old"]["transcript"] == "示例联系人：实验章周五交\n没有说话人的一行"

        assert not [h for h in (await life_recall.search_recordings(conn, sealer, "呼噜呼噜"))["hits"] if h["ref"].startswith("recording:fanear:A")]
        hit = next(h for h in (await life_recall.search_recordings(conn, sealer, "合同下周"))["hits"] if h["ref"].startswith("recording:fanear:A"))
        v = hit["verify"]
        seg = await life_recall.get_recording_segment(conn, sealer, client_id="fanear:A", start=v["start"], end=v["end"])
        assert "示例联系人：合同下周发你" in seg["excerpt"] and seg["transcript_chars"] == v["transcript_chars"]   # 偏移对的是同一份文字


@pytest.mark.asyncio(loop_scope="session")
async def test_lines_the_review_cleaning_put_away_are_left_out_while_it_still_matches(pool, clean, settings):
    sealer = Sealer(settings.seal_key.get_secret_value())
    async with pool.acquire() as conn:
        day, t0, _ = await _seed(conn, sealer)
        chunks = await recording_text.load_chunks(conn, sealer, ["fanear:A"])
        turns, _ = review_hub.parse_transcript_turns(chunks, JST)
        clean_obj = transcript_clean.validate_transcript_clean({"segments": [
            {"from": 1, "to": 1, "scene": "media"}, {"from": 2, "to": 3, "scene": "conversation"}]}, turns)
        clean_obj["input_hash"] = recording_text.turns_hash(turns)
        sid = await conn.fetchval(
            """INSERT INTO recording_sessions(session_key, on_date, started_at, ended_at, chunk_ids, clean_sealed)
               VALUES ($1, $2, $3, $4, ARRAY['fanear:A'], $5) RETURNING id""",
            f"{day}:fanear:A", day, t0, t0 + timedelta(minutes=15), sealer.seal(json.dumps(clean_obj, ensure_ascii=False)))

        a = (await recording_text.recordings_by_id(conn, sealer, ["fanear:A"]))[0]
        assert recording_text.as_text(a["lines"]) == "示例联系人：合同下周发你\n我：好我周三前看完"      # 电视里的那句被清洗收起
        assert a["dropped"] == {"nonspeech": 1, "cleaned": 1}

        # 本场认过的说话人照样用上
        await conn.execute("UPDATE recording_sessions SET speaker_map = $2::jsonb WHERE id = $1", sid,
                           json.dumps({"我": {"name": "我", "is_self": True}}))
        assert recording_text.as_text((await recording_text.recordings_by_id(conn, sealer, ["fanear:A"]))[0]["lines"]).endswith("我：好我周三前看完")

        # 转写后来变了，清洗结果对不上现在的行：不再按它收（和复盘页一样当作没清洗过），不是人声的照旧去掉
        await conn.execute("UPDATE recording_sentences SET body = $1 WHERE chunk_id = 'fanear:A' AND seq = 2", sealer.seal("合同下下周发你"))
        a = (await recording_text.recordings_by_id(conn, sealer, ["fanear:A"]))[0]
        assert a["dropped"] == {"nonspeech": 1, "cleaned": 0} and "欢迎收看今天的节目" in recording_text.as_text(a["lines"])


@pytest.mark.asyncio(loop_scope="session")
async def test_tidied_lines_are_what_nijika_reads_and_fillers_are_left_out(pool, clean, settings):
    """2026-11-18：清洗只收旁音，留下的句子还是机器听写的原样。整理过的行给整理稿，整行应声的收起；转写变了就回到原话。"""
    sealer = Sealer(settings.seal_key.get_secret_value())
    async with pool.acquire() as conn:
        day, t0, _ = await _seed(conn, sealer)
        await conn.execute("UPDATE recording_sentences SET body = $1 WHERE chunk_id = 'fanear:A' AND seq = 1", sealer.seal("嗯嗯好的"))
        chunks = await recording_text.load_chunks(conn, sealer, ["fanear:A"])
        turns, _ = review_hub.parse_transcript_turns(chunks, JST)
        clean_obj = transcript_clean.validate_transcript_clean({"segments": [
            {"from": 1, "to": 1, "scene": "conversation"}, {"from": 2, "to": 3, "scene": "conversation"}]}, turns)
        transcript_clean.apply_tidy(clean_obj, turns, {1: "", 2: "合同下周发你。", 3: "好，我周三前看完。"})
        clean_obj["input_hash"] = recording_text.turns_hash(turns)
        await conn.execute(
            """INSERT INTO recording_sessions(session_key, on_date, started_at, ended_at, chunk_ids, clean_sealed)
               VALUES ($1, $2, $3, $4, ARRAY['fanear:A'], $5)""",
            f"{day}:fanear:A", day, t0, t0 + timedelta(minutes=15), sealer.seal(json.dumps(clean_obj, ensure_ascii=False)))
        a = (await recording_text.recordings_by_id(conn, sealer, ["fanear:A"]))[0]
        other, me = recording_text.as_text(a["lines"]).split("\n")
        assert other.endswith("：合同下周发你。") and me == "我：好，我周三前看完。"
        assert a["dropped"] == {"nonspeech": 1, "cleaned": 1}

        await conn.execute("UPDATE recording_sentences SET body = $1 WHERE chunk_id = 'fanear:A' AND seq = 2", sealer.seal("合同下下周发你"))
        a = (await recording_text.recordings_by_id(conn, sealer, ["fanear:A"]))[0]
        assert "合同下下周发你" in recording_text.as_text(a["lines"]) and "好我周三前看完" in recording_text.as_text(a["lines"])
