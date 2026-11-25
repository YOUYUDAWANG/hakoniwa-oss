"""饭耳 FanEar 的 Webhook 进料口（见 049 迁移）。

饭耳在手机上（设置 › 存储 › 添加保存位置 › Webhook）把转写、每场对话的整理、时段卡和总结、待办直接 POST 到这里，
不带录音、心率、健康和环境数据。它不走「人生」的 key，用一把只能往这里写的密钥（HAKONIWA_FANEAR_WEBHOOK_SECRET），
放在请求头 Authorization: Bearer <密钥> 或 X-Fanear-Token: <密钥>。

每次推送都原样加密存下，按正文去重。饭耳没有公开这份 JSON 的格式；2026-11-11 它的测试推送里给了转写的样子：
    {"event": …, "action": …, "id": …, "revision": …, "day": "2026-11-11", "timeZone": "Asia/Tokyo", "schema_version": 1,
     "data": {"chunkID": …, "start": …, "end": …,
              "sentences": [{"id": …, "start": …, "end": …, "isMe": false, "speakerName": "示例联系人", "text": "…"}]}}
带 sentences 的推送转进「一天的记录」（day_recordings，一块录音一条，按 chunkID 去重，改了字再推只更新那一条）。
2026-11-15 起逐句另存一份到 recording_sentences（086 迁移）：每句的起止时间、是不是本人、说话人名不再丢，复盘按句子拼对话行。
别的种类（每场对话的整理、时段卡和总结、待办）还没见过真实样子，原文照存；2026-11-11 起另按事件名和字段名认个大概，
把能读的文字抽出来存进 fanear_notes（kind 是 summary 总结 / period_note 时段笔记 / todo 待办 / snapshot 快照），认不出的只留原文。

另有两种不是饭耳发的，是这台 Mac 上的脚本读饭耳的 iCloud 恢复点送来的（hibi 仓库 deploy/fanear-sync）：
  event=transcript_history  历史转写，样子同上；只补缺，这一块已经有了就不覆盖
  event=snapshot            饭耳眼中的你、时段笔记、每块的整理、待办、手表标记等，一个文件一条；data 是 {name, title, content, part?}，
                            content 是 {文件名: 文字} 或数组，抽成文字存进 fanear_notes

day_recordings、fanear_notes 的 digested_at 列是 2026-11-15 退役的信息流简报留下的，现在没人读写（列暂不删）。
"""

from __future__ import annotations

import hashlib
import hmac
import json
import re
from datetime import date, datetime, timedelta
from typing import Any, Mapping

import asyncpg

from . import daylog, domains
from .seal import Sealer

MAX_BYTES = 2 * 1024 * 1024   # 一次推送的上限；一块 15 分钟的逐句转写远到不了


def verify(secret: str, headers: Mapping[str, str]) -> bool:
    if not secret:
        return False
    got = (headers.get("x-fanear-token") or "").strip()
    auth = headers.get("authorization") or ""
    if not got and auth.lower().startswith("bearer "):
        got = auth[7:].strip()
    return bool(got) and hmac.compare_digest(got.encode(), secret.encode())


def shape(data: Any) -> str:
    """只取字段名，不取内容：对象记顶层字段，数组记第一项的字段。"""
    if isinstance(data, list):
        return "[" + (shape(data[0]) if data else "") + "]"
    if isinstance(data, dict):
        return ",".join(sorted(str(k)[:40] for k in data))[:500]
    return type(data).__name__


def transcript_text(sentences: list[Any]) -> str:
    """逐句转写压成「说话人：原话」，同一个人连着说的并成一行；本人写「我」。"""
    lines: list[list[str]] = []
    for s in sentences:
        if not isinstance(s, dict):
            continue
        text = str(s.get("text") or "").strip()
        if not text:
            continue
        who = "我" if s.get("isMe") else (str(s.get("speakerName") or "").strip() or "说话人")
        if lines and lines[-1][0] == who:
            lines[-1][1] += text
        else:
            lines.append([who, text])
    return "\n".join(f"{who}：{text}" for who, text in lines)[:daylog.MAX_TRANSCRIPT]


def _sentence_time(v: Any) -> datetime | None:
    try:
        t = datetime.fromisoformat(str(v).replace("Z", "+00:00")) if v else None
    except ValueError:
        return None
    return t if t is not None and t.tzinfo is not None else None


def sentence_rows(sentences: list[Any]) -> list[dict[str, Any]]:
    """逐句转写收成一句一行：seq、句 id、起止时间、是不是本人、说话人名、原话。空句不要；时间认不出的留空，不丢这一句。"""
    out: list[dict[str, Any]] = []
    for s in sentences:
        if not isinstance(s, dict):
            continue
        text = str(s.get("text") or "").strip()
        if not text:
            continue
        out.append({"seq": len(out), "key": str(s.get("id") or "")[:80], "started_at": _sentence_time(s.get("start")),
                    "ended_at": _sentence_time(s.get("end")), "is_me": bool(s.get("isMe")),
                    "speaker": "" if s.get("isMe") else str(s.get("speakerName") or "").strip()[:80], "text": text})
    return out


async def store_sentences(conn: asyncpg.Connection, sealer: Sealer, chunk_id: str, sentences: list[Any]) -> int:
    """这一块的逐句转写整块换成新的（改了字再推，句数和切法都可能变）。同步清掉旧 voice_chunks 以免同句数修订导致声纹永久丢失。"""
    rows = sentence_rows(sentences)
    await conn.execute("DELETE FROM recording_sentences WHERE chunk_id = $1", chunk_id)
    # recording_sentences 删除会级联清空 voice_embeddings / voice_marks；顺带移除 voice_chunks 强制下次重算声纹
    try:
        async with conn.transaction():
            await conn.execute("DELETE FROM voice_chunks WHERE chunk_id = $1", chunk_id)
    except asyncpg.UndefinedTableError:
        pass
    if rows:
        await conn.executemany(
            """INSERT INTO recording_sentences(chunk_id, seq, sentence_key, started_at, ended_at, is_me, speaker, body)
               VALUES ($1, $2, $3, $4, $5, $6, $7, $8)""",
            [(chunk_id, r["seq"], r["key"], r["started_at"], r["ended_at"], r["is_me"],
              sealer.seal(r["speaker"]) if r["speaker"] else "", sealer.seal(r["text"])) for r in rows])
    return len(rows)


def as_recording(data: Any) -> dict[str, Any] | None:
    """推来的是一块录音的转写就翻成 day-log 的一条 recording，不是就回 None。测试推送不算。"""
    if not isinstance(data, dict) or data.get("event") == "test":
        return None
    body = data.get("data")
    if not isinstance(body, dict) or not isinstance(body.get("sentences"), list):
        return None
    chunk = str(body.get("chunkID") or "").strip()
    if not chunk or not body.get("start") or not body.get("end"):
        return None
    return {"id": f"fanear:{chunk}"[:120], "device": "饭耳", "started_at": body["start"], "ended_at": body["end"],
            "on_date": data.get("day") or None, "transcript": transcript_text(body["sentences"]), "sentences": body["sentences"]}


async def store(conn: asyncpg.Connection, sealer: Sealer, raw: bytes) -> dict[str, Any]:
    data = json.loads(raw)   # 不是 JSON 会抛 ValueError，由接口回 400
    digest = hashlib.sha256(raw).hexdigest()
    row_id = await conn.fetchval(
        """INSERT INTO fanear_deliveries(digest, shape, bytes, payload) VALUES ($1, $2, $3, $4)
           ON CONFLICT (digest) DO NOTHING RETURNING id""",
        digest, shape(data), len(raw), sealer.seal(raw.decode("utf-8")))
    if row_id is None:
        return {"created": False, "id": await conn.fetchval("SELECT id FROM fanear_deliveries WHERE digest = $1", digest)}
    return {"created": True, "id": row_id, "mapped": await apply(conn, sealer, row_id, data)}


NOTE_MAX = 20_000   # 一条笔记的正文上限
_NOISE_KEYS = frozenset({"id", "revision", "schema_version", "timezone", "trigger", "action", "chunkid", "part", "uuid", "version", "digest"})
_KIND_HINTS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("todo", re.compile(r"todo|task|待办|待辦|action.?item|reminder", re.I)),
    ("summary", re.compile(r"summar|总结|總結|整理|digest|recap|conversation|对话|會話", re.I)),
    ("period_note", re.compile(r"period|block|slot|card|note|时段|時段|笔记|筆記|timeline", re.I)),
)


def note_kind(data: Any) -> str | None:
    """推来的不是转写时，按事件名、名字和顶层字段认它是哪一种；认不出回 None（只留原文）。"""
    if not isinstance(data, dict) or data.get("event") == "test":
        return None
    body = data.get("data") if isinstance(data.get("data"), dict) else {}
    if data.get("event") == "snapshot":
        return "snapshot"
    hay = " ".join(str(x) for x in (data.get("event"), data.get("type"), body.get("type"), body.get("name"), body.get("kind"), *body.keys()))
    for kind, pat in _KIND_HINTS:
        if pat.search(hay):
            return kind
    return None


def flatten_text(obj: Any, depth: int = 0) -> str:
    """把嵌套的 JSON 压成可读文字：字段名：内容，一行一条；id、版本、时区这类杂项跳过，数组一项一行。"""
    if depth > 6:
        return ""
    if isinstance(obj, str):
        return obj.strip()
    if isinstance(obj, (int, float)) and not isinstance(obj, bool):
        return str(obj)
    lines: list[str] = []
    if isinstance(obj, dict):
        for k, v in obj.items():
            if str(k).lower() in _NOISE_KEYS:
                continue
            t = flatten_text(v, depth + 1)
            if t:
                lines.append(f"{k}：{t}" if "\n" not in t else f"{k}：\n" + "\n".join("  " + x for x in t.split("\n")))
    elif isinstance(obj, list):
        for v in obj:
            t = flatten_text(v, depth + 1)
            if t:
                lines.append("- " + t.replace("\n", "\n  "))
    return "\n".join(lines)


def as_note(data: Any) -> dict[str, Any] | None:
    """推来的是总结、时段笔记、待办或快照，就翻成 fanear_notes 的一条：{note_key, kind, title, on_date, body}；没有可读文字就回 None。"""
    kind = note_kind(data)
    if kind is None:
        return None
    body = data.get("data") if isinstance(data.get("data"), dict) else {"value": data.get("data")}
    title = str(body.get("title") or body.get("name") or data.get("event") or kind).strip()[:120]
    text = flatten_text({k: v for k, v in body.items() if k not in ("name", "title")})[:NOTE_MAX]   # 名字和标题不算正文
    if not text.strip() and kind != "snapshot":
        text = str(body.get("title") or "").strip()                                                      # 待办只有一个标题也是一条
    if not text.strip():
        return None
    ident = str(data.get("id") or body.get("id") or body.get("name") or "").strip()[:100] or hashlib.sha1(text.encode()).hexdigest()[:16]
    try:
        on_date = date.fromisoformat(str(data.get("day"))[:10]) if data.get("day") else None
    except ValueError:
        on_date = None
    return {"note_key": f"{kind}:{ident}"[:160], "kind": kind, "title": title, "on_date": on_date, "body": text}


async def apply(conn: asyncpg.Connection, sealer: Sealer, row_id: int, data: Any) -> bool:
    """认得的推送转进正式表并记下 mapped_at。转不了不算错：原文已经存下，以后能重过。"""
    rec = as_recording(data)
    if rec is None:
        note = as_note(data)
        if note is None:
            return False
        async with conn.transaction():
            await conn.execute(
                """INSERT INTO fanear_notes(note_key, delivery_id, kind, title, on_date, body, body_digest) VALUES ($1, $2, $3, $4, $5, $6, $7)
               ON CONFLICT (note_key) DO UPDATE SET delivery_id=EXCLUDED.delivery_id, title=EXCLUDED.title, on_date=EXCLUDED.on_date,
                 digested_at = CASE WHEN fanear_notes.body_digest = EXCLUDED.body_digest THEN fanear_notes.digested_at ELSE NULL END,
                 updated_at = CASE WHEN fanear_notes.body_digest = EXCLUDED.body_digest THEN fanear_notes.updated_at ELSE now() END,
                 body=EXCLUDED.body, body_digest=EXCLUDED.body_digest""",
                note["note_key"], row_id, note["kind"], note["title"], note["on_date"], sealer.seal(note["body"]), hashlib.sha1(note["body"].encode()).hexdigest())
            await conn.execute("UPDATE fanear_deliveries SET mapped_at = now() WHERE id = $1", row_id)
        return True
    if data.get("event") == "transcript_history" and await conn.fetchval("SELECT 1 FROM day_recordings WHERE client_id = $1", rec["id"]):
        await conn.execute("UPDATE fanear_deliveries SET mapped_at = now() WHERE id = $1", row_id)
        return False
    # 新录音以自建 moss-asr（手表/手机原音直传、gdrive:* / hk:*）为权威转写源；仅当与非饭耳主源录音存在真实时间段重叠时才跳过饭耳重复入库
    rec_start = _sentence_time(rec.get("started_at"))
    rec_end = _sentence_time(rec.get("ended_at"))
    if rec_start is not None:
        if rec_end is None or rec_end <= rec_start:
            rec_end = rec_start + timedelta(seconds=30)
        dup_primary = await conn.fetchval(
            """SELECT 1 FROM day_recordings
               WHERE coalesce(device, '') <> '饭耳'
                 AND (
                   client_id LIKE 'gdrive:%' OR client_id LIKE 'hk:%'
                   OR client_id LIKE 'watch:%' OR client_id LIKE 'phone:%'
                   OR lower(coalesce(device, '')) IN ('watch', 'iphone', 'phone', '手表', '手机')
                 )
                 AND started_at < $2
                 AND coalesce(ended_at, started_at + interval '30 seconds') > $1
               LIMIT 1""",
            rec_start,
            rec_end,
        )
        if dup_primary:
            await conn.execute("UPDATE fanear_deliveries SET mapped_at = now() WHERE id = $1", row_id)
            return False
    try:
        async with conn.transaction():
            await daylog.ingest(conn, sealer, {"recordings": [{k: v for k, v in rec.items() if k != "sentences"}]}, "webhook:fanear")
            await store_sentences(conn, sealer, rec["id"], rec["sentences"])
            await conn.execute("UPDATE fanear_deliveries SET mapped_at = now() WHERE id = $1", row_id)
    except (domains.Invalid, ValueError):   # 时间格式不对之类
        return False
    return True


async def replay(conn: asyncpg.Connection, sealer: Sealer) -> dict[str, int]:
    """把还没转换的原文按收到的先后重过一遍（转换规则补全之后用）。"""
    out = {"seen": 0, "mapped": 0}
    for r in await conn.fetch("SELECT id, payload FROM fanear_deliveries WHERE mapped_at IS NULL ORDER BY id"):
        out["seen"] += 1
        out["mapped"] += await apply(conn, sealer, r["id"], json.loads(sealer.open(r["payload"])))
    return out


async def backfill_sentences(conn: asyncpg.Connection, sealer: Sealer, *, dry_run: bool = False) -> dict[str, int]:
    """从存下的原始推送把逐句转写补进 recording_sentences（086 迁移之前入库的录音块只有压扁的文字）。可以重复跑。

    一块录音可能推过好几次：饭耳自己推的（改了字会再推）以最后一次为准；Mac 从 iCloud 恢复点补的历史转写只在没有饭耳推送时用。
    只收压回文字后和 day_recordings 里现存转写一字不差的那一份：对不上说明挑错了推送，这一块不动（复盘照旧从文字拆行），计进 mismatch。
    """
    live: dict[str, list[Any]] = {}
    history: dict[str, list[Any]] = {}
    for r in await conn.fetch("SELECT id, payload FROM fanear_deliveries ORDER BY id"):
        try:
            data = json.loads(sealer.open(r["payload"]))
        except (ValueError, TypeError):
            continue
        rec = as_recording(data)
        if rec is None:
            continue
        (history if data.get("event") == "transcript_history" else live).setdefault(rec["id"], []).append(rec["sentences"])
    out = {"chunks": 0, "stored": 0, "sentences": 0, "mismatch": 0, "missing_recording": 0}
    for chunk_id in sorted(set(live) | set(history)):
        out["chunks"] += 1
        stored = await conn.fetchval("SELECT transcript FROM day_recordings WHERE client_id = $1", chunk_id)
        if stored is None:
            out["missing_recording"] += 1
            continue
        plain = sealer.open(stored) if stored else ""
        # 新的在前：饭耳最后一次推送最可能就是库里这份
        candidates = list(reversed(live.get(chunk_id, []))) + list(reversed(history.get(chunk_id, [])))
        picked = next((c for c in candidates if transcript_text(c) == plain), None)
        if picked is None:
            out["mismatch"] += 1
            continue
        out["stored"] += 1
        if dry_run:
            out["sentences"] += len(sentence_rows(picked))
        else:
            async with conn.transaction():
                out["sentences"] += await store_sentences(conn, sealer, chunk_id, picked)
    return out


async def recent(conn: asyncpg.Connection, limit: int = 50) -> list[dict[str, Any]]:
    rows = await conn.fetch(
        "SELECT id, received_at, shape, bytes, mapped_at FROM fanear_deliveries ORDER BY id DESC LIMIT $1", max(1, min(limit, 200)))
    return [{"id": r["id"], "received_at": r["received_at"].isoformat(), "shape": r["shape"], "bytes": r["bytes"],
             "mapped": r["mapped_at"] is not None} for r in rows]


async def one(conn: asyncpg.Connection, sealer: Sealer, delivery_id: int) -> dict[str, Any] | None:
    r = await conn.fetchrow("SELECT id, received_at, shape, payload FROM fanear_deliveries WHERE id = $1", delivery_id)
    if r is None:
        return None
    return {"id": r["id"], "received_at": r["received_at"].isoformat(), "shape": r["shape"], "payload": json.loads(sealer.open(r["payload"]))}
