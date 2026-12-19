"""录音文字的唯一出处（后端规范 4「数据口径」，2026-11-15）。

饭耳推来的一块录音存两份：day_recordings.transcript 是入库时压扁的整段文字（按饭耳的 isMe 写「我」），
recording_sentences 是逐句。之后有两步加工：
- 声纹（voice.py）逐句判谁在说：voice_marks.kind 是 self 本人 / other 别人 / nonspeech 不是人声；
- 清洗（transcript_clean.py）按复盘场次给每一行标场景和 keep，存在 recording_sessions.clean_sealed。

原来只有复盘读加工过的逐句，虹夏的上下文、今日包、回忆检索读压扁的原文：复盘判成「不是人声」的句子，
在虹夏那里还是「我：……」。现在都从这里读：

- 逐句拼行（sentence_units / chunk_lines）：复盘的剧本行和给模型看的文字是同一套拼法；
- 是不是本人先看声纹，声纹还没处理到的句子才用饭耳的 isMe；每行带 speaker_source（voice / fanear / transcript）；
- 声纹判成不是人声的句子去掉；所在场次清洗过、清洗结果还对得上现在的行时，清洗收起的行也去掉；
  清洗时整理过文字的行（加标点、去口头禅、改同音错字）给整理后的那份，整行只是应声的收起；
- 没有逐句的老录音（日々 Hibi 推的、086 之前入库的）回落到 day_recordings.transcript，按「说话人：」拆行。

切日不在这里定：按时间窗、按 on_date 还是按复盘的凌晨 4 点切，由调用方传进来。
"""

from __future__ import annotations

import hashlib
import json
import re
from datetime import date, datetime
from typing import Any, Iterable

import asyncpg

from . import transcript_clean
from .seal import Sealer, open_if_sealed as _open

# 说话人前缀：「说话人A：」「[02:14] 说话人 1:」「我：」「及川教授：」「Speaker B:」
SPEAKER_LINE_RE = re.compile(
    r"^(?:\[\d{1,2}:\d{2}(?::\d{2})?\]\s*)?"
    r"(?P<speaker>(?:说话人\s*[A-Za-z0-9一二三四五六七八九十甲乙丙丁]+|声音\s*\d+|"
    r"Speaker\s*[A-Za-z0-9]+|"
    r"[一-鿿぀-ヿA-Za-z0-9·・_.-]{1,14}))"
    r"\s*[：:]\s*(?P<text>.+)$"
)
SELF_LABELS = frozenset({"我", "本人", "自己", "owner", "me", "self", "说话人我"})

# 饭耳/ASR 的占位代号：可带编号，也可裸「说话人」。不能写成全局别名，否则一场绑了华维，回家后每场「说话人」都变成华维（2026-11-15）。
_GENERIC_SPEAKER_RE = re.compile(
    r"^(?:说话人(?:\s*[A-Za-z0-9一二三四五六七八九十甲乙丙丁]+)?|声音\s*\d+|声纹\s*\d+|S\d+|Speaker(?:\s*[A-Za-z0-9]+)?|原声记录)$",
    re.I,
)
GENERIC_SPEAKER = "说话人"
NO_SPEAKER = "原声记录"       # 老转写里没写说话人的一行

# 逐句转写拼成对话行（2026-11-15）：同一个人连着说的并成一行，但停顿到 TURN_BREAK_GAP_S 秒、或这一行已经有 TURN_MAX_CHARS 字就另起一行。
# 原来入库时把同一人连着说的全拼在一起，线上一「行」最长 4602 字，清洗只能给这一大块打一个标签，点原话也只能跳到这一大块。
TURN_BREAK_GAP_S = 5.0
TURN_MAX_CHARS = 180

CLEAN_SOURCES = ("llm_clean", "heuristic")


def _json_dict(val: Any) -> dict[str, Any]:
    if isinstance(val, dict):
        return dict(val)
    if isinstance(val, str) and val.strip():
        try:
            parsed = json.loads(val)
        except ValueError:
            return {}
        return dict(parsed) if isinstance(parsed, dict) else {}
    return {}


def is_generic_speaker_label(raw: str) -> bool:
    return bool(_GENERIC_SPEAKER_RE.match((raw or "").strip()))


def voice_label(print_id: int) -> str:
    """声纹在剧本里的代号。和饭耳自己标的「声音 28」分开。"""
    return f"声纹 {int(print_id)}"


# ---------- 逐句：读出来、拼成行 ----------

async def attach_sentences(conn: asyncpg.Connection, sealer: Sealer, chunks: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """给录音块挂上 recording_sentences 里的逐句转写和声纹判定（没有的块留空列表，照旧从整段文字拆行）。"""
    ids = [str(c["client_id"]) for c in chunks if c.get("client_id")]
    by_chunk: dict[str, list[dict[str, Any]]] = {}
    if ids:
        rows = await conn.fetch(
            """SELECT s.chunk_id, s.seq, s.started_at, s.ended_at, s.is_me, s.speaker, s.body, m.kind AS voice, m.score AS voice_score,
                      p.id AS print_id, p.kind AS print_kind, p.person_id AS print_person, p.label AS print_label
               FROM recording_sentences s LEFT JOIN voice_marks m ON m.chunk_id = s.chunk_id AND m.seq = s.seq
               LEFT JOIN voiceprints p ON p.id = m.voiceprint_id AND m.kind = 'other' AND p.kind IN ('person', 'unknown')
               WHERE s.chunk_id = ANY($1::text[]) ORDER BY s.chunk_id, s.seq""",
            ids,
        )
        for r in rows:
            by_chunk.setdefault(str(r["chunk_id"]), []).append({
                "seq": int(r["seq"]),
                "started_at": r["started_at"],
                "ended_at": r["ended_at"],
                "is_me": bool(r["is_me"]),
                "speaker": _open(sealer, r["speaker"]) if r["speaker"] else "",
                "text": _open(sealer, r["body"]),
                "voice": r["voice"],      # 声纹判定：self / nonspeech / other；这一块还没处理过是 None
                "voice_score": float(r["voice_score"]) if r["voice_score"] is not None else None,
                # 别人的声音对上了声纹库里哪一条：认过的带人，没认的只有编号
                "voice_id": int(r["print_id"]) if r["print_id"] else None,
                "voice_person": int(r["print_person"]) if r["print_person"] and r["print_kind"] == "person" else None,
                "voice_name": (_open(sealer, r["print_label"]) if r["print_label"] else "") if r["print_id"] else "",
            })
    for c in chunks:
        c["sentences"] = by_chunk.get(str(c.get("client_id") or ""), [])
    return chunks


def sentence_units(sentences: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """一块录音的逐句转写 → 对话行。说话人的写法和 fanear.transcript_text 一致（本人写「我」，没标的写「说话人」），本场认过的人照样对得上。"""
    units: list[dict[str, Any]] = []
    for sn in sentences:
        text = str(sn.get("text") or "").strip()
        if not text:
            continue
        voice = sn.get("voice") or ""
        fanear_who = str(sn.get("speaker") or "").strip() or GENERIC_SPEAKER
        split = ""
        vid = sn.get("voice_id") if voice == "other" else None
        if voice:
            # 这一块过了声纹：是不是本人听声音的，不看饭耳的标注（2026-11-15 试验：饭耳标成本人的 304 分钟里只有 65 分钟是本人，
            # 多数是环境声和打呼；本人的 627 句只被它标出 68 句）。别人的声音对上了声纹的，代号用声纹的编号，不用饭耳标的名字
            who = "我" if voice == "self" else (voice_label(vid) if vid else fanear_who)
            # 过了声纹还是没着落的碎句（一两秒，进不了声槽）：饭耳给的「说话人 3」「声音 22」这类代号不是谁的身份，
            # 一场里能有二十多个，统一写成「说话人」。它起的名字（陈老师、小唐）照旧留着。
            if voice != "self" and not vid and is_generic_speaker_label(fanear_who):
                who, split = GENERIC_SPEAKER, fanear_who
        else:
            who = "我" if sn.get("is_me") else fanear_who
        st, et = sn.get("started_at"), sn.get("ended_at")
        if units:
            u = units[-1]
            gap = (st - u["ended_at"]).total_seconds() if isinstance(st, datetime) and isinstance(u["ended_at"], datetime) else 0.0
            # 合成「说话人」的碎句，饭耳的代号换了就另起一行：不把两个人的话拼成一行
            if (u["who"] == who and u["voice"] == voice and u["split"] == split
                    and gap < TURN_BREAK_GAP_S and len(u["text"]) + len(text) <= TURN_MAX_CHARS):
                u["text"] += text
                if isinstance(et, datetime):
                    u["ended_at"] = max(u["ended_at"], et) if isinstance(u["ended_at"], datetime) else et
                u["seq_to"] = int(sn.get("seq") or 0)
                sc = sn.get("voice_score")
                if sc is not None:
                    u["voice_score"] = min(u["voice_score"], float(sc)) if u.get("voice_score") is not None else float(sc)
                continue
        units.append({
            "who": who, "text": text, "voice": voice, "voice_score": sn.get("voice_score"),
            "voice_id": vid, "voice_person": sn.get("voice_person") if vid else None, "voice_name": (sn.get("voice_name") or "") if vid else "",
            "fanear_who": fanear_who, "split": split,
            "started_at": st if isinstance(st, datetime) else None,
            "ended_at": et if isinstance(et, datetime) else (st if isinstance(st, datetime) else None),
            "seq_from": int(sn.get("seq") or 0), "seq_to": int(sn.get("seq") or 0),
        })
    return units


def chunk_lines(chunk: dict[str, Any], speaker_map: dict[str, Any] | None = None) -> list[dict[str, Any]]:
    """一块录音拆成有序的行：{who 说话人代号, text, explicit 有没有明确标说话人, started_at, ended_at, seq_from, seq_to, voice 声纹判定, unit}。

    块上挂了逐句（attach_sentences）就按句子拼行；没有就从整段文字按「说话人：」拆行，时刻只有这一块的开头。
    speaker_map 是复盘场次里用户认过的说话人：合成「说话人」的碎句，这一场以前按饭耳的代号认过人的，照旧用那个代号。
    """
    smap = speaker_map or {}
    ch_st = chunk.get("started_at")
    out: list[dict[str, Any]] = []
    if chunk.get("sentences"):
        for u in sentence_units(chunk["sentences"]):
            who = u["who"]
            if not u.get("voice_id") and who != u["fanear_who"] and isinstance(smap.get(u["fanear_who"]), dict):
                who = u["fanear_who"]
            out.append({"who": who, "text": u["text"], "explicit": True, "started_at": u["started_at"] or ch_st, "ended_at": u["ended_at"],
                        "seq_from": u["seq_from"], "seq_to": u["seq_to"], "voice": u["voice"], "unit": u})
        return out
    raw_text = (chunk.get("plain_transcript") or "").strip()
    for ln in (x.strip() for x in re.split(r"\n+", raw_text)):
        if not ln:
            continue
        m = SPEAKER_LINE_RE.match(ln)
        who, text, explicit = (m.group("speaker").strip(), m.group("text").strip(), True) if m else (NO_SPEAKER, ln, False)
        if text:
            out.append({"who": who, "text": text, "explicit": explicit, "started_at": ch_st, "ended_at": None,
                        "seq_from": None, "seq_to": None, "voice": "", "unit": None})
    return out


def turns_hash(turns: list[dict[str, Any]]) -> str:
    """这一场对话行（说话人代号 + 原话）的指纹。清洗和剖析按行号对原话，行变了旧结果就对不上了。"""
    # 不是人声的行多带一个标记：声纹后来才判出来时，旧的清洗和剖析也要作废重来
    blob = "\n".join(f"{t.get('raw_speaker') or ''}\t{t.get('text') or ''}" + ("\tnonspeech" if t.get("voice_kind") == "nonspeech" else "") for t in turns)
    return hashlib.sha1(blob.encode("utf-8")).hexdigest()[:16]


def clean_matches(clean: dict[str, Any] | None, turns: list[dict[str, Any]]) -> bool:
    """清洗结果还对不对得上现在的对话行。带 input_hash 的按指纹比；086 之前存的没有指纹，只能看行数还一不一样。"""
    if not clean or not clean.get("turns"):
        return False
    want = str(clean.get("input_hash") or "")
    if want:
        return want == turns_hash(turns)
    return len(clean["turns"]) == len(turns)


# ---------- 读块 ----------

_COLS = "id, client_id, device, started_at, ended_at, on_date, lang, transcript, flagged"


def _chunk(row: Any, sealer: Sealer) -> dict[str, Any]:
    return {
        "id": int(row["id"]),
        "client_id": str(row["client_id"]),
        "device": row["device"] or "",
        "started_at": row["started_at"],
        "ended_at": row["ended_at"],
        "on_date": row["on_date"],
        "lang": row["lang"] or "",
        "plain_transcript": _open(sealer, row["transcript"]),
        "flagged": bool(row["flagged"]),
    }


async def load_chunks(conn: asyncpg.Connection, sealer: Sealer, chunk_ids: Iterable[str]) -> list[dict[str, Any]]:
    """按 client_id 读录音块并挂上逐句，按开始时间排（复盘一场的块就是这样读的）。"""
    ids = [str(x) for x in chunk_ids]
    if not ids:
        return []
    rows = await conn.fetch(
        f"SELECT {_COLS} FROM day_recordings WHERE client_id = ANY($1::text[]) ORDER BY started_at ASC, id ASC", ids)
    return await attach_sentences(conn, sealer, [_chunk(r, sealer) for r in rows])


# ---------- 读给虹夏和模型看 ----------

_ORDERS = {
    "oldest": "started_at ASC, id ASC",
    "newest": "started_at DESC, id DESC",
    "day_newest": "on_date DESC NULLS LAST, started_at DESC NULLS LAST, id DESC",
}


def _where(since: datetime | None, on: date | None, from_day: date | None, to_day: date | None) -> tuple[str, list[Any]]:
    conds, args = ["transcript <> ''"], []
    if since is not None:
        args.append(since)
        conds.append(f"(started_at >= ${len(args)} OR ended_at >= ${len(args)})")
    for op, val in (("=", on), (">=", from_day), ("<=", to_day)):
        if val is not None:
            args.append(val)
            conds.append(f"on_date {op} ${len(args)}")
    return " AND ".join(conds), args


async def count_between(conn: asyncpg.Connection, *, since: datetime | None = None, on: date | None = None,
                        from_day: date | None = None, to_day: date | None = None) -> int:
    where, args = _where(since, on, from_day, to_day)
    return int(await conn.fetchval(f"SELECT count(*) FROM day_recordings WHERE {where}", *args) or 0)


async def recordings_between(
    conn: asyncpg.Connection,
    sealer: Sealer,
    *,
    since: datetime | None = None,
    on: date | None = None,
    from_day: date | None = None,
    to_day: date | None = None,
    order: str = "oldest",
    limit: int | None = None,
) -> list[dict[str, Any]]:
    """一段时间里的录音，每块整理成可读的行（见 readable）。

    since：开始或结束在这之后的（时间窗）；on / from_day / to_day：按录音的 on_date。order 是 oldest / newest / day_newest。
    """
    where, args = _where(since, on, from_day, to_day)
    sql = f"SELECT {_COLS} FROM day_recordings WHERE {where} ORDER BY {_ORDERS[order]}"
    if limit is not None:
        args.append(int(limit))
        sql += f" LIMIT ${len(args)}"
    rows = await conn.fetch(sql, *args)
    chunks = await attach_sentences(conn, sealer, [_chunk(r, sealer) for r in rows])
    return await readable(conn, sealer, chunks)


async def recordings_by_id(conn: asyncpg.Connection, sealer: Sealer, chunk_ids: list[str]) -> list[dict[str, Any]]:
    """按 client_id 读，顺序和传进来的一样；找不到的不返回。"""
    got = {c["client_id"]: c for c in await load_chunks(conn, sealer, chunk_ids)}
    return await readable(conn, sealer, [got[str(x)] for x in chunk_ids if str(x) in got])


async def _names(conn: asyncpg.Connection) -> dict[str, Any]:
    people = {int(r["id"]): (r["name"] or "").strip() for r in await conn.fetch("SELECT id, name FROM people")}
    aliases = {str(r["alias_name"]): {"person_id": r["person_id"], "display_name": r["display_name"] or ""}
               for r in await conn.fetch("SELECT alias_name, person_id, display_name FROM speaker_aliases")}
    return {"people": people, "aliases": aliases}


def _name(line: dict[str, Any], smap: dict[str, Any], names: dict[str, Any]) -> tuple[str, bool]:
    """这一行给人看的说话人名、是不是本人。顺序：本场按当前声纹/代号认过 > 本人 > 已确认声纹 > 本场旧饭耳占位映射 > 常驻称呼 > 代号。"""
    code = line["who"]
    u = line.get("unit") or {}
    people = names["people"]
    entry = smap.get(code)
    if isinstance(entry, dict):
        if entry.get("is_self"):
            return "我", True
        pid = int(entry["person_id"]) if entry.get("person_id") else None
        if pid in people and (entry.get("name") or people[pid]):
            return str(entry.get("name") or people[pid]), False
        if entry.get("name"):
            name = str(entry["name"])
            return name, name.strip().lower() in SELF_LABELS
    if code.strip().lower() in SELF_LABELS:
        return "我", True
    if u.get("voice_id"):
        if people.get(u.get("voice_person")):
            return people[u["voice_person"]], False
        if u.get("voice_name"):
            return str(u["voice_name"]), False
        if isinstance(smap.get(u.get("fanear_who")), dict):
            old_entry = smap[u["fanear_who"]]
            if old_entry.get("is_self"):
                return "我", True
            pid = int(old_entry["person_id"]) if old_entry.get("person_id") else None
            if pid in people and (old_entry.get("name") or people[pid]):
                return str(old_entry.get("name") or people[pid]), False
            if old_entry.get("name"):
                name = str(old_entry["name"])
                return name, name.strip().lower() in SELF_LABELS
        return code, False
    if is_generic_speaker_label(code):
        return code, False
    alias = names["aliases"].get(code)
    if alias:
        pid = alias.get("person_id")
        disp = alias.get("display_name") or (people.get(int(pid)) if pid else "") or code
        return disp, disp.strip().lower() in SELF_LABELS
    return code, False


async def readable(conn: asyncpg.Connection, sealer: Sealer, chunks: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """挂好逐句的录音块 → 给人和模型看的录音：每块一条，带 lines（去掉不是人声的和清洗收起的；整理过的行给整理稿）和去掉了几行。

    一条：{id, device, started_at, ended_at, on_date, lang, flagged, source（sentences 逐句 / transcript 老转写）,
          speaker_basis（voice 声纹 / fanear 饭耳标的 / transcript 老转写 / mixed 混着 / 空）,
          dropped {nonspeech, cleaned}, lines [{who, code, is_self, speaker_source, explicit, text, at}]}
    """
    if not chunks:
        return []
    by_id = {c["client_id"]: c for c in chunks}
    sessions = await conn.fetch(
        "SELECT id, chunk_ids, speaker_map, clean_sealed FROM recording_sessions WHERE chunk_ids && $1::text[] ORDER BY id",
        list(by_id))
    # 清洗按整场的行号对：场次里不在这一批的块也要读进来
    missing = sorted({str(cid) for s in sessions for cid in (s["chunk_ids"] or []) if str(cid) not in by_id})
    extra = {c["client_id"]: c for c in await load_chunks(conn, sealer, missing)} if missing else {}
    smap_of: dict[str, dict[str, Any]] = {}
    dropped_of: dict[str, set[int]] = {}
    llm_kept_of: dict[str, set[int]] = {}         # R1-1：强模型清洗明确留下的行，不再被上游声纹 nonspeech 二次误杀
    tidy_of: dict[str, dict[int, str]] = {}      # 清洗时顺带整理过的行：加了标点、去了口头禅的那一份
    for s in sessions:
        smap = _json_dict(s["speaker_map"])
        members = [by_id.get(str(cid)) or extra.get(str(cid)) for cid in (s["chunk_ids"] or [])]
        members = sorted((m for m in members if m), key=lambda m: (m["started_at"], m["id"]))
        for m in members:
            smap_of[m["client_id"]] = smap
        clean = _json_dict(_open(sealer, s["clean_sealed"])) if s["clean_sealed"] else {}
        if clean.get("source") not in CLEAN_SOURCES:
            continue
        is_llm_clean = clean.get("source") == "llm_clean"
        per_chunk = [(m["client_id"], chunk_lines(m, smap)) for m in members]
        flat = [{"raw_speaker": ln["who"], "text": ln["text"], "voice_kind": ln["voice"]} for _, lines in per_chunk for ln in lines]
        kept = transcript_clean.kept_turn_indices(clean) if clean_matches(clean, flat) else None
        if kept is None:
            continue
        tidy, fillers = transcript_clean.tidy_by_idx(clean)
        i = 0
        for cid, lines in per_chunk:
            for j in range(len(lines)):
                if i not in kept or i in fillers:      # 整行只是「嗯」「啊」的也收起
                    dropped_of.setdefault(cid, set()).add(j)
                else:
                    if is_llm_clean:
                        llm_kept_of.setdefault(cid, set()).add(j)
                    if i in tidy:
                        tidy_of.setdefault(cid, {})[j] = tidy[i]
                i += 1

    names = await _names(conn)
    out: list[dict[str, Any]] = []
    for ch in chunks:
        cid = ch["client_id"]
        smap = smap_of.get(cid, {})
        gone = dropped_of.get(cid, set())
        llm_kept = llm_kept_of.get(cid, set())
        tidied = tidy_of.get(cid, {})
        nonspeech = cleaned = 0
        lines: list[dict[str, Any]] = []
        for j, ln in enumerate(chunk_lines(ch, smap)):
            is_soft_ns = ln["voice"] == "nonspeech"
            if is_soft_ns and j not in llm_kept and transcript_clean.is_hard_nonspeech({"text": ln["text"], "voice_kind": "nonspeech", "voice_score": ln.get("voice_score")}):
                nonspeech += 1
                continue
            if j in gone:
                cleaned += 1
                continue
            who, is_self = _name(ln, smap, names) if ln["explicit"] else (ln["who"], False)
            source = "voice" if ln["voice"] else ("fanear" if ln["seq_from"] is not None else "transcript")
            at = ln["started_at"] if ln["seq_from"] is not None else None
            entry = {"who": who, "code": ln["who"], "is_self": is_self, "speaker_source": source, "explicit": ln["explicit"],
                     "text": tidied.get(j, ln["text"]), "at": at.isoformat() if isinstance(at, datetime) else None}
            if is_soft_ns:
                entry["voice_hint"] = "疑似非人声"
            lines.append(entry)
        sources = {x["speaker_source"] for x in lines}
        out.append({
            "id": cid,
            "device": ch.get("device") or "",
            "started_at": ch.get("started_at"),
            "ended_at": ch.get("ended_at"),
            "on_date": ch.get("on_date"),
            "lang": ch.get("lang") or "",
            "flagged": bool(ch.get("flagged")),
            "source": "sentences" if ch.get("sentences") else "transcript",
            "speaker_basis": (sources.pop() if len(sources) == 1 else "mixed") if sources else "",
            "dropped": {"nonspeech": nonspeech, "cleaned": cleaned},
            "lines": lines,
        })
    return out


def as_text(lines: list[dict[str, Any]]) -> str:
    """录音的行压成「说话人：原话」一行一条，给模型看。逐句来的同一个人连着说的并成一行；老转写的行原样保留。"""
    merged: list[list[Any]] = []
    for ln in lines:
        text = str(ln.get("text") or "").strip()
        if not text:
            continue
        joinable = ln.get("speaker_source") != "transcript" and ln.get("explicit")
        if merged and joinable and merged[-1][2] and merged[-1][0] == ln["who"]:
            merged[-1][1] += text
            continue
        merged.append([ln["who"], text, joinable, bool(ln.get("explicit"))])
    return "\n".join(f"{who}：{text}" if explicit else text for who, text, _, explicit in merged)


async def day_session_summaries(
    conn: asyncpg.Connection,
    sealer: Sealer,
    on_date: date,
    *,
    limit: int | None = None,
    summary_cap: int = 600,
) -> list[dict[str, Any]]:
    """权威单日非噪音录音场次摘要（供日页、手帐共用同一解密与 usable_summary→conclusions[0] 抽取口径）。"""
    if limit is not None:
        rows = await conn.fetch(
            """SELECT started_at, ended_at, title, place_label, clean_sealed, analysis_sealed
               FROM recording_sessions
               WHERE on_date = $1 AND session_kind <> 'noise'
               ORDER BY started_at, id LIMIT $2""",
            on_date, int(limit),
        )
    else:
        rows = await conn.fetch(
            """SELECT started_at, ended_at, title, place_label, clean_sealed, analysis_sealed
               FROM recording_sessions
               WHERE on_date = $1 AND session_kind <> 'noise'
               ORDER BY started_at, id""",
            on_date,
        )
    out: list[dict[str, Any]] = []
    for r in rows:
        summary_txt = ""
        if r["clean_sealed"]:
            try:
                summary_txt = str((json.loads(sealer.open(r["clean_sealed"]) or "{}")).get("usable_summary") or "").strip()
            except ValueError:
                summary_txt = ""
        if not summary_txt and r["analysis_sealed"]:
            try:
                concs = (json.loads(sealer.open(r["analysis_sealed"]) or "{}")).get("conclusions") or []
                if concs and isinstance(concs[0], dict):
                    summary_txt = str(concs[0].get("text") or "").strip()
            except ValueError:
                summary_txt = ""
        out.append({
            "started_at": r["started_at"],
            "ended_at": r["ended_at"],
            "title": sealer.open(r["title"] or "") if r["title"] else "",
            "place": sealer.open(r["place_label"] or "") if r["place_label"] else "",
            "summary": summary_txt[:summary_cap] if summary_txt else "",
        })
    return out
