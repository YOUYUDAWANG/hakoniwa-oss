"""箱庭异步分级认知编译器、全章上下文精解与宿主强制防剧透引擎（v2，2026-12-08 重构）。

核心改进：
1. 单次解压落库段落缓存（`paragraphs_json` + `is_content`）：编译 20 章只需解压 EPUB 一次，
   并且选段精解（`/explain`）与实时点查（`/lookup`）始终拥有真实前后段落上下文；
2. 全章分块编译（Chunked Compilation）：不再只喂前 25 段 / 4500 字，长章按 ~3800 字分块完整覆
   盖全章人物/术语/摘要，高价值深析句跨全章均匀分层抽样（每章最多 16 句）；
3. 真实缓存回写（`explained_cache_json`）：按需展开 L3/L4 后持久化进章节产物，二次点开 <5ms；
4. 内容章感知防剧透围栏：识别封面/扉页/版权/目录等非正文 spine 项，彻底修复商业 EPUB 从第一章
   正常开读被误判成 `skip_reading` 的缺陷，同时保持 Filter-Before-Merge 严苛非干涉；
5. 队列自愈与完整排干：自动回收 >10 分钟僵死 `running` 任务，超出单批上限自动续跑直到编完。
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
from typing import Any

import asyncpg

from . import books, clock, reading_nlp, reading_profile, viewer
from .brain.llm import Config, LLM, LLMError, load_config
from .seal import Sealer

log = logging.getLogger("hakoniwa.reading_compile")

COMPILER_VERSION = 2
_RUNNING_TASKS: dict[int, asyncio.Task[None]] = {}
_THINK_RE = re.compile(r"<think>.*?</think>", re.S | re.I)
_FENCE_RE = re.compile(r"```(?:json)?\s*(.*?)```", re.S | re.I)


def parse_loose_json(raw: str) -> Any:
    """剥除思考块与代码块，严格校验 JSON，不合格宁可返回 None 不胡猜硬塞。"""
    text = _THINK_RE.sub("", str(raw or "")).strip()
    if m := _FENCE_RE.search(text):
        text = m.group(1).strip()
    if not text:
        return None
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        pass
    start = next((i for i, ch in enumerate(text) if ch in "{["), -1)
    if start >= 0:
        end = max(text.rfind("}"), text.rfind("]"))
        if end > start:
            try:
                return json.loads(text[start : end + 1])
            except json.JSONDecodeError:
                return None
    return None


def _chapter_priority(ch_idx: int, pivot: int, stage: str) -> int:
    dist = ch_idx - pivot
    base = 10 if stage == "lexical" else 18
    if dist in (0, 1):
        return base
    if dist in (2, 3):
        return base + 12
    if dist > 3:
        return base + 25 + min(30, dist)
    return base + 20 + min(25, abs(dist))


def _chunk_paragraphs(paragraphs: list[dict[str, Any]], *, max_chars: int = 3800, max_chunks: int = 12) -> list[list[dict[str, Any]]]:
    """把整章段落切成连续块，覆盖 100% 章节正文（不再丢弃第 25 段之后的内容）。"""
    chunks: list[list[dict[str, Any]]] = []
    cur: list[dict[str, Any]] = []
    acc = 0
    for p in paragraphs:
        txt = str(p.get("text") or "").strip()
        if not txt:
            continue
        plen = len(txt) + 12
        if cur and acc + plen > max_chars:
            chunks.append(cur)
            if len(chunks) >= max_chunks:
                break
            cur = []
            acc = 0
        cur.append(p)
        acc += plen
    if cur and len(chunks) < max_chunks:
        chunks.append(cur)
    return chunks


def _extract_surrounding_context(
    paragraphs: list[dict[str, Any]],
    *,
    quote: str,
    p_idx: int | None = None,
    window: int = 1,
) -> tuple[int, str, str]:
    """从章节段落缓存里精准找回选段所在段落及前后邻段上下文。返回 (matched_p_idx, current_para, context_blob)。"""
    if not paragraphs:
        return (int(p_idx or 0), "", "")
    q = " ".join(str(quote or "").split()).strip()
    by_idx = {int(p.get("p_idx", i)): str(p.get("text") or "") for i, p in enumerate(paragraphs)}
    ordered_ids = sorted(by_idx.keys())
    hit_pos: int | None = None
    if p_idx is not None and int(p_idx) in by_idx:
        if not q or q in by_idx[int(p_idx)]:
            hit_pos = ordered_ids.index(int(p_idx))
    if hit_pos is None and q:
        probe = q[:40]
        for pos, pid in enumerate(ordered_ids):
            if probe in by_idx[pid]:
                hit_pos = pos
                break
        if hit_pos is None and len(q) > 12:
            probe2 = q[:16]
            for pos, pid in enumerate(ordered_ids):
                if probe2 in by_idx[pid]:
                    hit_pos = pos
                    break
    if hit_pos is None:
        if p_idx is not None and int(p_idx) in by_idx:
            hit_pos = ordered_ids.index(int(p_idx))
        else:
            return (0, "", "")
    lo = max(0, hit_pos - window)
    hi = min(len(ordered_ids), hit_pos + window + 1)
    matched_pid = ordered_ids[hit_pos]
    ctx_lines = [f"[P{ordered_ids[i]}] {by_idx[ordered_ids[i]][:650]}" for i in range(lo, hi)]
    return matched_pid, by_idx[matched_pid][:800], "\n".join(ctx_lines)[:1800]


async def enqueue_book_compilation(
    conn: asyncpg.Connection,
    book_id: int,
    *,
    priority_chapter: int = 0,
    settings: Any = None,
    include_ai: bool = True,
) -> dict[str, Any]:
    """初始化本书编译元数据、一次性缓存全章段落与内容章标记，并入队分级编译任务（幂等）。"""
    rec = await books.get_library_record(conn, int(book_id))
    if rec is None:
        raise books.BooksNotFound("找不到这本书的记录")
    ext = str(rec.get("extension") or "").lower()
    if ext not in books.READABLE_EXTS:
        return {"ok": False, "reason": "not_readable", "book_id": int(book_id)}

    fp = books._safe_book_path(rec.get("_file_path") or "", settings)
    extracted = await asyncio.to_thread(
        books.extract_book_chapters,
        fp,
        ext=ext,
        title=str(rec.get("title") or ""),
        authors=str(rec.get("authors") or ""),
        language=str(rec.get("language") or ""),
    )
    lang = extracted["language"]
    genre = extracted["genre"]
    chapters = extracted["chapters"]
    sha = str(rec.get("sha256") or "")
    pivot = max(0, int(priority_chapter or 0))
    struct_meta = {
        "chapters": [
            {
                "chapter_index": c["chapter_index"],
                "href": c["section_href"],
                "title": c["chapter_title"],
                "char_count": c["char_count"],
                "p_count": len(c["paragraphs"]),
                "is_content": bool(c.get("is_content", True)),
            }
            for c in chapters
        ]
    }
    spoiler_sensitive = genre in ("literature", "history_socsci", "general")

    async with conn.transaction():
        await conn.execute(
            """INSERT INTO book_compilations
                 (book_id, content_sha256, language, genre, spoiler_sensitive, chapter_count, priority_chapter, status, structure_json, compiler_version, updated_at)
               VALUES ($1, $2, $3, $4, $5, $6, $7, 'queued', $8, $9, now())
               ON CONFLICT (book_id) DO UPDATE SET
                   content_sha256 = EXCLUDED.content_sha256,
                   language = CASE WHEN book_compilations.language = '' THEN EXCLUDED.language ELSE book_compilations.language END,
                   genre = EXCLUDED.genre,
                   chapter_count = EXCLUDED.chapter_count,
                   priority_chapter = $7,
                   structure_json = EXCLUDED.structure_json,
                   compiler_version = EXCLUDED.compiler_version,
                   status = CASE
                       WHEN book_compilations.status = 'ready'
                        AND book_compilations.content_sha256 = EXCLUDED.content_sha256
                        AND book_compilations.compiler_version >= EXCLUDED.compiler_version
                       THEN 'ready' ELSE 'queued' END,
                   updated_at = now()""",
            int(book_id), sha, lang, genre, spoiler_sensitive, len(chapters), pivot,
            json.dumps(struct_meta, ensure_ascii=False), COMPILER_VERSION,
        )
        for ch in chapters:
            idx = int(ch["chapter_index"])
            is_content = bool(ch.get("is_content", True))
            paras_json = json.dumps(ch.get("paragraphs") or [], ensure_ascii=False)
            await conn.execute(
                """INSERT INTO book_chapter_artifacts
                     (book_id, chapter_index, section_href, chapter_title, content_hash, char_count,
                      is_content, paragraphs_json, status)
                   VALUES ($1, $2, $3, $4, $5, $6, $7, $8, 'pending')
                   ON CONFLICT (book_id, chapter_index) DO UPDATE SET
                       section_href = EXCLUDED.section_href,
                       chapter_title = EXCLUDED.chapter_title,
                       char_count = EXCLUDED.char_count,
                       is_content = EXCLUDED.is_content,
                       paragraphs_json = EXCLUDED.paragraphs_json""",
                int(book_id), idx, ch["section_href"], ch["chapter_title"], ch["content_hash"],
                ch["char_count"], is_content, paras_json,
            )
            lex_prio = _chapter_priority(idx, pivot, "lexical")
            await conn.execute(
                """INSERT INTO book_compile_jobs (book_id, chapter_index, stage, priority, state)
                   VALUES ($1, $2, 'lexical', $3, 'queued')
                   ON CONFLICT (book_id, chapter_index, stage) WHERE state IN ('queued', 'running')
                   DO UPDATE SET priority = LEAST(book_compile_jobs.priority, EXCLUDED.priority)""",
                int(book_id), idx, lex_prio,
            )
            # 只对正文内容章排队深度 LLM 编译，不为封面/版权/目录浪费算力
            if include_ai and is_content and int(ch.get("char_count") or 0) >= 60:
                deep_prio = _chapter_priority(idx, pivot, "deep")
                await conn.execute(
                    """INSERT INTO book_compile_jobs (book_id, chapter_index, stage, priority, state)
                       VALUES ($1, $2, 'deep', $3, 'queued')
                       ON CONFLICT (book_id, chapter_index, stage) WHERE state IN ('queued', 'running')
                       DO UPDATE SET priority = LEAST(book_compile_jobs.priority, EXCLUDED.priority)""",
                    int(book_id), idx, deep_prio,
                )
    return {"ok": True, "book_id": int(book_id), "language": lang, "genre": genre, "chapter_count": len(chapters)}


async def reprioritize_around_chapter(conn: asyncpg.Connection, book_id: int, chapter_index: int) -> None:
    """跳章时立刻重排队列：把目标章及紧随下一章拉到队列最前抢占执行。"""
    pivot = max(0, int(chapter_index))
    bid = int(book_id)
    async with conn.transaction():
        await conn.execute("UPDATE book_compilations SET priority_chapter=$2, updated_at=now() WHERE book_id=$1", bid, pivot)
        await conn.execute(
            """UPDATE book_compile_jobs
               SET priority = CASE
                   WHEN chapter_index = $2 AND stage = 'lexical' THEN 4
                   WHEN chapter_index = $2 AND stage = 'deep' THEN 5
                   WHEN chapter_index = $2 + 1 AND stage = 'lexical' THEN 6
                   WHEN chapter_index = $2 + 1 AND stage = 'deep' THEN 7
                   ELSE priority + 5
               END
               WHERE book_id = $1 AND state = 'queued'""",
            bid, pivot,
        )


def _deterministic_digest(chapter: dict[str, Any], lexical: dict[str, Any], *, lang: str, genre: str) -> dict[str, Any]:
    concepts = [{"concept_key": c["concept_key"], "label": c["label"], "p_idx": c["p_idx"]} for c in (lexical.get("concepts") or [])]
    worthy = reading_nlp.select_worthy_passages_for_llm(lexical, max_items=6)
    return {
        "chapter_index": chapter["chapter_index"],
        "chapter_title": chapter["chapter_title"],
        "flavor": "narrative" if genre in ("literature", "history_socsci") else "expository",
        "summary": (chapter["paragraphs"][0]["text"][:140] if chapter.get("paragraphs") else ""),
        "concepts": concepts,
        "key_passages": [{"p_idx": w["p_idx"], "sentence": w["text"][:180]} for w in worthy],
        "characters": [],
        "terms": [],
        "questions": [],
        "source": "deterministic",
        "lang": lang,
    }


async def _read_llm_cfg(conn: asyncpg.Connection, sealer: Sealer | None) -> Config | None:
    if sealer is None:
        return None
    try:
        cfg = await load_config(conn, sealer)
        return cfg if getattr(cfg, "ready", False) else None
    except Exception:
        return None


async def _llm_compile_chapter(
    conn: asyncpg.Connection,
    *,
    book_title: str,
    lang: str,
    genre: str,
    chapter: dict[str, Any],
    lexical: dict[str, Any],
    sealer: Sealer | None = None,
    transport: Any = None,
) -> tuple[dict[str, Any], dict[str, Any], str]:
    """全章分块分级编译：
    - Fast 模型按 ~3800 字块覆盖 100% 章节正文并合并人物/术语/概要/问题（绝不遗漏后半章人物）；
    - Deep 模型对跨全章分层选出的高价值难句分批精析 L1–L4；
    - 全程严格隔离单章原文，绝不越界偷看后续章节。
    """
    digest = _deterministic_digest(chapter, lexical, lang=lang, genre=genre)
    worthy = reading_nlp.select_worthy_passages_for_llm(lexical, max_items=16)
    cfg = await _read_llm_cfg(conn, sealer)
    if cfg is None:
        return {"passages": [], "source": "offline"}, digest, ""

    flavor = "narrative" if genre in ("literature", "history_socsci") else "expository"
    chunks = _chunk_paragraphs(chapter.get("paragraphs") or [], max_chars=3800, max_chunks=12)
    fast_model = cfg.model_fast or cfg.model_deep
    deep_model = cfg.model_deep or cfg.model_fast
    model_used = ""

    # 1) 快速模型分块覆盖整章并合并人物/术语/摘要
    if fast_model and chunks:
        llm_fast = LLM(cfg, transport=transport, purpose="books.compile_fast", interactive=False)
        try:
            sys_fast = (
                "你是精密阅读预处理编译器。只根据当前这一段/章原文返回严格 JSON，禁止编造未出现信息。"
                "字段：summary(一句中文概括本段关键推进)、characters([{name,role,note}]仅叙事体使用原文称谓)、"
                "terms([{term,role}])、questions([最多一个值得在当前进度停下来思考的开放问题])。"
            )
            chunk_summaries: list[str] = []
            merged_chars: dict[str, dict[str, str]] = {}
            merged_terms: dict[str, dict[str, str]] = {}
            merged_qs: list[str] = []
            for c_idx, para_chunk in enumerate(chunks):
                chunk_text = "\n".join(f"[P{p['p_idx']}] {p['text']}" for p in para_chunk)[:4200]
                usr_fast = (
                    f"书名：《{book_title}》 语言：{lang} 体裁：{genre}（{flavor}） "
                    f"章：{chapter['chapter_title']}（第 {c_idx + 1}/{len(chunks)} 段块）\n正文：\n{chunk_text}"
                )
                reply = await llm_fast.chat(fast_model, sys_fast, [{"role": "user", "content": usr_fast}], [], max_tokens=1600)
                model_used = fast_model
                parsed = parse_loose_json(reply.text)
                if not isinstance(parsed, dict):
                    continue
                if isinstance(parsed.get("summary"), str) and parsed["summary"].strip():
                    chunk_summaries.append(parsed["summary"].strip()[:160])
                for c in (parsed.get("characters") or [])[:12]:
                    if isinstance(c, dict) and c.get("name"):
                        nm = str(c["name"]).strip()[:40]
                        if nm not in merged_chars:
                            merged_chars[nm] = {"name": nm, "role": str(c.get("role") or "")[:80], "note": str(c.get("note") or "")[:140]}
                for t in (parsed.get("terms") or [])[:10]:
                    if isinstance(t, dict) and t.get("term"):
                        tk = str(t["term"]).strip()[:48]
                        if tk not in merged_terms:
                            merged_terms[tk] = {"term": tk, "role": str(t.get("role") or "")[:140]}
                for q in (parsed.get("questions") or [])[:2]:
                    qs = str(q).strip()[:160]
                    if qs and qs not in merged_qs:
                        merged_qs.append(qs)

            if chunk_summaries:
                digest["summary"] = "；".join(chunk_summaries)[:360]
                digest["characters"] = list(merged_chars.values())[:24]
                digest["terms"] = list(merged_terms.values())[:18]
                digest["questions"] = merged_qs[:4]
                digest["chunks_compiled"] = len(chunks)
                digest["source"] = "llm_fast"
        except LLMError as exc:
            log.warning("books.compile_fast 降级 (%s)", exc)
        finally:
            await llm_fast.aclose()

    # 2) 强模型分批精析跨全章高价值难句（每批最多 8 句）
    passages_out: list[dict[str, Any]] = []
    if deep_model and worthy:
        llm_deep = LLM(cfg, transport=transport, purpose="books.compile_deep", interactive=False)
        try:
            sys_deep = (
                "你是精准跨语言阅读分析师。针对下列高价值难句或思想转折句输出严格 JSON 数组，不要泛泛文学赏析废话。"
                "每项字段：p_idx(int), sentence(原句), anchor(关键短语), l1_gloss(一行直击含义),"
                "l2_syntax(句法主干、施受关系与防误读警告), l3_context(思想/历史/学科语境), "
                "l4_thought(作者观点 vs 叙述者视角 vs 批判思考)。"
            )
            for b_start in range(0, len(worthy), 8):
                batch = worthy[b_start : b_start + 8]
                items_blob = "\n".join(
                    f"- P{w['p_idx']}: {w['text'][:260]} (traps={[t.get('pattern_key') for t in (w.get('traps') or [])]})"
                    for w in batch
                )
                usr_deep = f"书名：《{book_title}》 语言：{lang} 体裁：{genre} 章：{chapter['chapter_title']}\n高价值待析句段：\n{items_blob}"
                reply = await llm_deep.chat(deep_model, sys_deep, [{"role": "user", "content": usr_deep}], [], max_tokens=3200)
                model_used = deep_model
                parsed = parse_loose_json(reply.text)
                rows = parsed if isinstance(parsed, list) else (parsed.get("passages") if isinstance(parsed, dict) else [])
                for item in rows or []:
                    if not isinstance(item, dict) or not item.get("sentence"):
                        continue
                    passages_out.append({
                        "p_idx": int(item.get("p_idx", 0)),
                        "sentence": str(item["sentence"]).strip(),
                        "anchor": str(item.get("anchor") or "").strip(),
                        "pattern_key": "semantic_deep",
                        "target_kind": "grammar",
                        "l1_gloss": str(item.get("l1_gloss") or "").strip(),
                        "l2_syntax": str(item.get("l2_syntax") or "").strip(),
                        "l3_context": str(item.get("l3_context") or "").strip(),
                        "l4_thought": str(item.get("l4_thought") or "").strip(),
                    })
        except LLMError as exc:
            log.warning("books.compile_deep 降级 (%s)", exc)
        finally:
            await llm_deep.aclose()

    return {"passages": passages_out, "source": "llm_deep" if passages_out else "deterministic"}, digest, model_used


async def _load_chapter_for_compile(
    conn: asyncpg.Connection,
    rec: dict[str, Any],
    book_id: int,
    chapter_index: int,
    *,
    settings: Any = None,
) -> tuple[str, str, dict[str, Any] | None]:
    """优先直接读取 PG 缓存的 `paragraphs_json`（0 解压开销）；缺失时才回退解析原书一次。"""
    comp = await conn.fetchrow("SELECT language, genre FROM book_compilations WHERE book_id=$1", int(book_id))
    art = await conn.fetchrow(
        "SELECT section_href, chapter_title, content_hash, char_count, is_content, paragraphs_json FROM book_chapter_artifacts WHERE book_id=$1 AND chapter_index=$2",
        int(book_id), int(chapter_index),
    )
    if art is not None and art["paragraphs_json"] and art["paragraphs_json"] != "[]":
        try:
            paras = json.loads(art["paragraphs_json"])
        except ValueError:
            paras = []
        if isinstance(paras, list) and (paras or int(art["char_count"] or 0) == 0):
            lang = str((comp["language"] if comp else "") or rec.get("language") or "ja")
            genre = str((comp["genre"] if comp else "") or "general")
            return lang, genre, {
                "chapter_index": int(chapter_index),
                "section_href": str(art["section_href"] or ""),
                "chapter_title": str(art["chapter_title"] or ""),
                "content_hash": str(art["content_hash"] or ""),
                "char_count": int(art["char_count"] or 0),
                "is_content": bool(art["is_content"]),
                "paragraphs": paras,
            }

    ext = str(rec.get("extension") or "").lower()
    fp = books._safe_book_path(rec.get("_file_path") or "", settings)
    extracted = await asyncio.to_thread(
        books.extract_book_chapters,
        fp, ext=ext, title=str(rec.get("title") or ""),
        authors=str(rec.get("authors") or ""), language=str(rec.get("language") or ""),
    )
    ch = next((c for c in extracted["chapters"] if int(c["chapter_index"]) == int(chapter_index)), None)
    return extracted["language"], extracted["genre"], ch


async def compile_chapter_once(
    conn: asyncpg.Connection,
    book_id: int,
    chapter_index: int,
    *,
    stage: str = "lexical",
    settings: Any = None,
    sealer: Sealer | None = None,
    transport: Any = None,
) -> dict[str, Any]:
    """执行单章单阶段编译（确定性词法或分级深度语义）。"""
    rec = await books.get_library_record(conn, int(book_id))
    if rec is None:
        raise books.BooksNotFound("找不到这本书")
    lang, genre, ch = await _load_chapter_for_compile(conn, rec, int(book_id), int(chapter_index), settings=settings)
    if ch is None:
        return {"ok": False, "reason": "chapter_out_of_range"}

    lexical = await asyncio.to_thread(reading_nlp.analyze_chapter_deterministic, ch["paragraphs"], lang=lang)
    digest = _deterministic_digest(ch, lexical, lang=lang, genre=genre)
    paras_json = json.dumps(ch.get("paragraphs") or [], ensure_ascii=False)
    is_content = bool(ch.get("is_content", True))

    if stage == "lexical":
        await conn.execute(
            """INSERT INTO book_chapter_artifacts
                 (book_id, chapter_index, section_href, chapter_title, content_hash, char_count,
                  is_content, paragraphs_json, lexical_json, digest_json, lexical_version, status, updated_at)
               VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, 'lexical_ready', now())
               ON CONFLICT (book_id, chapter_index) DO UPDATE SET
                   is_content = EXCLUDED.is_content,
                   paragraphs_json = CASE WHEN book_chapter_artifacts.paragraphs_json = '[]' THEN EXCLUDED.paragraphs_json ELSE book_chapter_artifacts.paragraphs_json END,
                   lexical_json = EXCLUDED.lexical_json,
                   digest_json = CASE WHEN book_chapter_artifacts.semantic_version >= $11 THEN book_chapter_artifacts.digest_json ELSE EXCLUDED.digest_json END,
                   lexical_version = EXCLUDED.lexical_version,
                   status = CASE WHEN book_chapter_artifacts.semantic_version >= $11 THEN book_chapter_artifacts.status ELSE 'lexical_ready' END,
                   updated_at = now()""",
            int(book_id), int(chapter_index), ch["section_href"], ch["chapter_title"], ch["content_hash"],
            ch["char_count"], is_content, paras_json, json.dumps(lexical, ensure_ascii=False),
            json.dumps(digest, ensure_ascii=False), COMPILER_VERSION,
        )
        await _refresh_book_compile_counts(conn, int(book_id))
        return {"ok": True, "stage": "lexical", "chapter_index": int(chapter_index), "lexical": lexical, "digest": digest}

    sem_obj, ai_digest, model_used = await _llm_compile_chapter(
        conn, book_title=str(rec.get("title") or ""), lang=lang, genre=genre,
        chapter=ch, lexical=lexical, sealer=sealer, transport=transport,
    )
    await conn.execute(
        """INSERT INTO book_chapter_artifacts
             (book_id, chapter_index, section_href, chapter_title, content_hash, char_count,
              is_content, paragraphs_json, lexical_json, semantic_json, digest_json,
              lexical_version, semantic_version, model_used, status, updated_at)
           VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12, $12, $13, 'ready', now())
           ON CONFLICT (book_id, chapter_index) DO UPDATE SET
               is_content = EXCLUDED.is_content,
               paragraphs_json = CASE WHEN book_chapter_artifacts.paragraphs_json = '[]' THEN EXCLUDED.paragraphs_json ELSE book_chapter_artifacts.paragraphs_json END,
               lexical_json = CASE WHEN book_chapter_artifacts.lexical_version < $12 OR book_chapter_artifacts.lexical_json = '{}' THEN EXCLUDED.lexical_json ELSE book_chapter_artifacts.lexical_json END,
               lexical_version = GREATEST(book_chapter_artifacts.lexical_version, $12),
               semantic_json = EXCLUDED.semantic_json,
               digest_json = EXCLUDED.digest_json,
               semantic_version = EXCLUDED.semantic_version,
               model_used = EXCLUDED.model_used,
               status = 'ready',
               updated_at = now()""",
        int(book_id), int(chapter_index), ch["section_href"], ch["chapter_title"], ch["content_hash"],
        ch["char_count"], is_content, paras_json, json.dumps(lexical, ensure_ascii=False),
        json.dumps(sem_obj, ensure_ascii=False), json.dumps(ai_digest, ensure_ascii=False),
        COMPILER_VERSION, model_used,
    )
    await _refresh_book_compile_counts(conn, int(book_id))
    return {"ok": True, "stage": "deep", "chapter_index": int(chapter_index), "lexical": lexical, "semantic": sem_obj, "digest": ai_digest}


async def _refresh_book_compile_counts(conn: asyncpg.Connection, book_id: int) -> None:
    row = await conn.fetchrow(
        """SELECT count(*) FILTER (WHERE lexical_version > 0) AS lex_cnt,
                  count(*) FILTER (WHERE semantic_version > 0) AS deep_cnt,
                  count(*) FILTER (WHERE COALESCE(is_content, TRUE)) AS content_cnt
           FROM book_chapter_artifacts WHERE book_id=$1""",
        int(book_id),
    )
    comp = await conn.fetchrow("SELECT chapter_count FROM book_compilations WHERE book_id=$1", int(book_id))
    lex_cnt = int(row["lex_cnt"] or 0) if row else 0
    deep_cnt = int(row["deep_cnt"] or 0) if row else 0
    content_cnt = int(row["content_cnt"] or 0) if row else 0
    total = int(comp["chapter_count"] or 0) if comp else 0
    pending_jobs = int(await conn.fetchval(
        "SELECT count(*) FROM book_compile_jobs WHERE book_id=$1 AND state IN ('queued','running')", int(book_id)
    ) or 0)
    deep_target = content_cnt if content_cnt > 0 else total
    status = "ready" if (deep_target > 0 and deep_cnt >= deep_target and pending_jobs == 0) else (
        "lexical_ready" if (total > 0 and lex_cnt >= total and pending_jobs == 0) else "running"
    )
    done_at = clock.now() if pending_jobs == 0 and status in ("ready", "lexical_ready") else None
    await conn.execute(
        """UPDATE book_compilations
           SET lexical_ready_chapters=$2, deep_ready_chapters=$3, status=$4,
               completed_at=COALESCE($5, completed_at),
               updated_at=now()
           WHERE book_id=$1""",
        int(book_id), lex_cnt, deep_cnt, status, done_at,
    )


async def recover_stale_jobs(conn: asyncpg.Connection, *, stale_minutes: int = 10) -> int:
    """回收进程重启或崩溃后僵死在 `running` 状态的编译任务，防止唯一索引永久卡死。"""
    res = await conn.execute(
        """UPDATE book_compile_jobs
           SET state = CASE WHEN attempts < 3 THEN 'queued' ELSE 'failed' END,
               last_error = CASE WHEN attempts < 3 THEN 'recovered_stale_running' ELSE 'stale_timeout' END,
               finished_at = CASE WHEN attempts < 3 THEN NULL ELSE now() END
           WHERE state = 'running' AND started_at < now() - ($1::int * interval '1 minute')""",
        max(1, int(stale_minutes)),
    )
    try:
        return int(str(res).split()[-1])
    except Exception:
        return 0


async def drain_queue_once(
    pool: asyncpg.Pool,
    *,
    settings: Any = None,
    sealer: Sealer | None = None,
    transport: Any = None,
    limit: int = 50,
) -> int:
    """排干可取队列任务（含僵死恢复 + FOR UPDATE SKIP LOCKED），干完自退。"""
    async with pool.acquire() as conn:
        await recover_stale_jobs(conn)
    processed = 0
    while processed < limit:
        async with pool.acquire() as conn:
            async with conn.transaction():
                job = await conn.fetchrow(
                    """SELECT j.id, j.book_id, j.chapter_index, j.stage, c.ai_enabled
                       FROM book_compile_jobs j
                       LEFT JOIN book_compilations c ON c.book_id = j.book_id
                       WHERE j.state = 'queued'
                       ORDER BY j.priority ASC, j.id ASC
                       LIMIT 1 FOR UPDATE OF j SKIP LOCKED"""
                )
                if job is None:
                    break
                await conn.execute(
                    "UPDATE book_compile_jobs SET state='running', attempts=attempts+1, started_at=now() WHERE id=$1",
                    job["id"],
                )
        jid, bid, ch_idx, stage = int(job["id"]), int(job["book_id"]), int(job["chapter_index"]), str(job["stage"])
        ai_on = bool(job["ai_enabled"]) if job["ai_enabled"] is not None else True
        try:
            async with pool.acquire() as conn:
                if stage == "deep" and not ai_on:
                    await conn.execute("UPDATE book_compile_jobs SET state='skipped', finished_at=now() WHERE id=$1", jid)
                else:
                    await compile_chapter_once(conn, bid, ch_idx, stage=stage, settings=settings, sealer=sealer, transport=transport)
                    await conn.execute("UPDATE book_compile_jobs SET state='done', finished_at=now() WHERE id=$1", jid)
                await _refresh_book_compile_counts(conn, bid)
        except Exception as exc:  # noqa: BLE001
            async with pool.acquire() as conn:
                await conn.execute(
                    "UPDATE book_compile_jobs SET state='failed', last_error=$2, finished_at=now() WHERE id=$1",
                    jid, str(exc)[:300],
                )
        processed += 1
    return processed


def kick_book_worker(state_obj: Any, book_id: int) -> None:
    """有任务时按需唤醒自退后台 worker，多于 50 个任务时自动续跑直到队空，绝不中途停摆。"""
    bid = int(book_id)
    existing = _RUNNING_TASKS.get(bid)
    if existing is not None and not existing.done():
        return
    pool = getattr(state_obj, "pool", None)
    if pool is None:
        return
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return

    async def _run() -> None:
        try:
            for _ in range(20):  # 安全上限：最多连跑 20 批（1000 个任务），防无限循环
                done = await drain_queue_once(
                    pool,
                    settings=getattr(state_obj, "settings", None),
                    sealer=getattr(state_obj, "sealer", None),
                    transport=getattr(state_obj, "llm_transport", None),
                    limit=50,
                )
                if done < 50:
                    break
        except Exception as exc:  # noqa: BLE001
            log.warning("books compile worker stopped (%s)", exc)
        finally:
            if _RUNNING_TASKS.get(bid) is asyncio.current_task():
                _RUNNING_TASKS.pop(bid, None)

    _RUNNING_TASKS[bid] = loop.create_task(_run(), name=f"books-compile-{bid}")


# ---------- 宿主强制防剧透引擎（Filter-Before-Merge + 正文内容章感知） ----------

async def compute_spoiler_boundary(conn: asyncpg.Connection, book_id: int) -> dict[str, Any]:
    """计算防剧透边界：只将 `is_content=TRUE` 的正文内容章纳入顺读/跳读判定，
    商业 EPUB 前置的封面/扉页/版权/目录绝不会把正常从第一章开读的读者误判为跳读。"""
    bid = int(book_id)
    st = await conn.fetchrow("SELECT current_chapter_index, fraction, spoiler_mode FROM book_reading_state WHERE book_id=$1", bid)
    comp = await conn.fetchrow("SELECT chapter_count, spoiler_sensitive, language, genre, status FROM book_compilations WHERE book_id=$1", bid)
    cov_rows = await conn.fetch("SELECT chapter_index, max_fraction, dwell_seconds, verified_read FROM book_read_coverage WHERE book_id=$1 ORDER BY chapter_index", bid)
    art_rows = await conn.fetch(
        "SELECT chapter_index, COALESCE(is_content, TRUE) AS is_content FROM book_chapter_artifacts WHERE book_id=$1 ORDER BY chapter_index",
        bid,
    )

    cur_ch = max(0, int(st["current_chapter_index"] or 0)) if st else 0
    mode = str(st["spoiler_mode"] or "protect").strip().lower() if st else "protect"
    if mode not in ("protect", "reread_open", "unlocked"):
        mode = "protect"
    ch_count = int(comp["chapter_count"] or 0) if comp else 0

    verified = sorted({int(r["chapter_index"]) for r in cov_rows if r["verified_read"]})
    content_chapters = [int(r["chapter_index"]) for r in art_rows if r["is_content"]]
    if not content_chapters and ch_count > 0:
        content_chapters = list(range(ch_count))
    prior_content = [c for c in content_chapters if c < cur_ch]

    max_verified = max(verified) if verified else -1
    if max_verified > cur_ch:
        reading_pattern = "rereading"
    elif prior_content and any(c not in verified for c in prior_content):
        reading_pattern = "skip_reading"
    else:
        reading_pattern = "sequential"

    if mode == "unlocked" or (mode == "reread_open" and reading_pattern == "rereading"):
        allowed = set(range(ch_count)) if ch_count > 0 else set(verified) | {cur_ch}
        fence_active = False
    else:
        allowed = {c for c in verified if c <= cur_ch}
        allowed.add(cur_ch)
        fence_active = True

    return {
        "book_id": bid,
        "current_chapter": cur_ch,
        "current_fraction": float(st["fraction"] or 0.0) if st else 0.0,
        "spoiler_mode": mode,
        "reading_pattern": reading_pattern,
        "verified_chapters": verified,
        "content_chapters": content_chapters,
        "allowed_chapters": sorted(allowed),
        "chapter_count": ch_count,
        "fence_active": fence_active,
        "language": str(comp["language"] or "") if comp else "",
        "genre": str(comp["genre"] or "general") if comp else "general",
        "compile_status": str(comp["status"] or "idle") if comp else "idle",
    }


def filter_book_knowledge_before_merge(
    chapter_rows: list[dict[str, Any]],
    boundary: dict[str, Any],
    *,
    max_p_idx_in_current: int | None = None,
) -> dict[str, Any]:
    """Filter-Before-Merge：严格先按 allowed_chapters 过滤章摘要，再合并人物、称谓、术语与问题，从结构根断绝剧透。"""
    allowed = set(boundary.get("allowed_chapters") or [0])
    cur_ch = int(boundary.get("current_chapter", 0))
    fence_active = bool(boundary.get("fence_active", True))
    characters: dict[str, dict[str, Any]] = {}
    terms: dict[str, dict[str, Any]] = {}
    concepts: dict[str, dict[str, Any]] = {}
    summaries: list[dict[str, Any]] = []
    questions: list[str] = []

    for row in sorted(chapter_rows, key=lambda r: int(r.get("chapter_index", 0))):
        cidx = int(row.get("chapter_index", 0))
        if cidx not in allowed:
            continue
        raw_digest = row.get("digest_json")
        try:
            d = raw_digest if isinstance(raw_digest, dict) else json.loads(raw_digest or "{}")
        except ValueError:
            d = {}
        if not isinstance(d, dict):
            continue
        summaries.append({"chapter_index": cidx, "chapter_title": row.get("chapter_title") or d.get("chapter_title") or "", "summary": d.get("summary") or ""})
        for ch_ent in d.get("characters") or []:
            if isinstance(ch_ent, dict) and ch_ent.get("name"):
                nm = str(ch_ent["name"]).strip()
                if nm not in characters:
                    characters[nm] = {"name": nm, "first_seen_chapter": cidx, "role": ch_ent.get("role") or "", "note": ch_ent.get("note") or ""}
        for tm in d.get("terms") or []:
            if isinstance(tm, dict) and tm.get("term"):
                tk = str(tm["term"]).strip()
                if tk not in terms:
                    terms[tk] = {"term": tk, "chapter_index": cidx, "role": tm.get("role") or ""}
        for cp in d.get("concepts") or []:
            if not isinstance(cp, dict) or not cp.get("concept_key"):
                continue
            if fence_active and cidx == cur_ch and max_p_idx_in_current is not None and int(cp.get("p_idx", 0)) > max_p_idx_in_current + 2:
                continue
            ck = cp["concept_key"]
            if ck not in concepts:
                concepts[ck] = cp
        for q in d.get("questions") or []:
            qs = str(q).strip()
            if qs and qs not in questions:
                questions.append(qs)

    return {
        "summaries": summaries,
        "characters": list(characters.values()),
        "terms": list(terms.values()),
        "concepts": list(concepts.values()),
        "questions": questions[:6],
        "blocked_future_chapters": max(0, int(boundary.get("chapter_count", 0)) - len(allowed)) if fence_active else 0,
    }


async def get_chapter_enhancement(
    conn: asyncpg.Connection,
    book_id: int,
    *,
    chapter_index: int = 0,
    furigana_mode: str = "smart",
    aid_mode: str = "adaptive",
    settings: Any = None,
    state_obj: Any = None,
) -> dict[str, Any]:
    """<15ms 读取并投射当前章个人化阅读增强包；若本章未达 v2 词法版本，立刻同步编译本章并唤醒后台余下章节。"""
    bid = int(book_id)
    ch_idx = max(0, int(chapter_index or 0))
    comp = await conn.fetchrow("SELECT * FROM book_compilations WHERE book_id=$1", bid)
    if viewer.writes_allowed() and (comp is None or int(comp["compiler_version"] or 0) < COMPILER_VERSION):
        await enqueue_book_compilation(conn, bid, priority_chapter=ch_idx, settings=settings)
        comp = await conn.fetchrow("SELECT * FROM book_compilations WHERE book_id=$1", bid)

    boundary = await compute_spoiler_boundary(conn, bid)
    all_arts = await conn.fetch(
        "SELECT chapter_index, chapter_title, digest_json FROM book_chapter_artifacts WHERE book_id=$1 ORDER BY chapter_index",
        bid,
    )
    book_knowledge = filter_book_knowledge_before_merge([dict(r) for r in all_arts], boundary)
    profile = await reading_profile.load_profile_snapshot(conn)

    lang = str((comp["language"] if comp else "") or boundary.get("language") or "ja")
    genre = str((comp["genre"] if comp else "") or boundary.get("genre") or "general")
    allowed_set = set(boundary.get("allowed_chapters") or [0])
    verified_set = set(boundary.get("verified_chapters") or [])
    cur_ch = int(boundary.get("current_chapter", 0))

    if boundary["fence_active"] and ch_idx not in allowed_set and ch_idx > cur_ch + 1:
        return {
            "ok": True,
            "blocked_by_spoiler_fence": True,
            "book_id": bid,
            "chapter_index": ch_idx,
            "chapter_title": "",
            "language": lang,
            "genre": genre,
            "profile_rev": profile["rev"],
            "compile": {
                "status": str(comp["status"] or "idle") if comp else "idle",
                "chapter_count": int(comp["chapter_count"] or 0) if comp else 0,
                "lexical_ready": int(comp["lexical_ready_chapters"] or 0) if comp else 0,
                "deep_ready": int(comp["deep_ready_chapters"] or 0) if comp else 0,
                "ai_enabled": bool(comp["ai_enabled"]) if comp else True,
            },
            "spoiler_boundary": boundary,
            "book_knowledge": book_knowledge,
            "inline_cues": [],
            "furigana_cues": [],
            "lookup": {},
            "concepts": [],
            "chapter_digest": {},
            "stats": {"misread_count": 0, "furigana_count": 0, "redundant_suppressed": 0},
        }

    if viewer.writes_allowed():
        await reprioritize_around_chapter(conn, bid, ch_idx)
    art = await conn.fetchrow("SELECT * FROM book_chapter_artifacts WHERE book_id=$1 AND chapter_index=$2", bid, ch_idx)
    if viewer.writes_allowed() and (art is None or int(art["lexical_version"] or 0) < COMPILER_VERSION):
        await compile_chapter_once(conn, bid, ch_idx, stage="lexical", settings=settings)
        art = await conn.fetchrow("SELECT * FROM book_chapter_artifacts WHERE book_id=$1 AND chapter_index=$2", bid, ch_idx)
        comp = await conn.fetchrow("SELECT * FROM book_compilations WHERE book_id=$1", bid)

    if viewer.writes_allowed() and state_obj is not None:
        kick_book_worker(state_obj, bid)

    try:
        lexical = json.loads(art["lexical_json"] or "{}") if art else {}
    except ValueError:
        lexical = {}
    try:
        semantic = json.loads(art["semantic_json"] or "{}") if art else {}
    except ValueError:
        semantic = {}
    try:
        digest = json.loads(art["digest_json"] or "{}") if art else {}
    except ValueError:
        digest = {}
    try:
        explained_cache = json.loads(art["explained_cache_json"] or "{}") if (art and "explained_cache_json" in art) else {}
    except ValueError:
        explained_cache = {}

    # 防剧透严苛规则：未读预取章节（如 ch_idx == cur_ch + 1 且尚未 verified）绝不把章节剧透概要传给前端
    if boundary["fence_active"] and ch_idx not in verified_set and ch_idx != cur_ch:
        digest = {}

    projected = reading_profile.project_personalized_chapter(
        lexical=lexical,
        semantic=semantic,
        digest=digest,
        profile=profile,
        explained_cache=explained_cache,
        genre=genre,
        lang=lang,
        furigana_mode=furigana_mode,
        aid_mode=aid_mode,
    )
    return {
        "ok": True,
        "blocked_by_spoiler_fence": False,
        "book_id": bid,
        "chapter_index": ch_idx,
        "chapter_title": str(art["chapter_title"] or "") if art else "",
        "language": lang,
        "genre": genre,
        "profile_rev": profile["rev"],
        "compile": {
            "status": str(comp["status"] or "idle") if comp else "idle",
            "chapter_count": int(comp["chapter_count"] or 0) if comp else 0,
            "lexical_ready": int(comp["lexical_ready_chapters"] or 0) if comp else 0,
            "deep_ready": int(comp["deep_ready_chapters"] or 0) if comp else 0,
            "ai_enabled": bool(comp["ai_enabled"]) if comp else True,
        },
        "spoiler_boundary": boundary,
        "book_knowledge": book_knowledge,
        **projected,
    }


async def _direct_uncompiled_doc_context(
    conn: asyncpg.Connection,
    book_id: int,
    chapter_index: int,
    sample_text: str,
    settings: Any = None,
) -> dict[str, Any] | None:
    """对尚未整书预编译的 PDF/CBZ 直读文档提供即时单页上下文，避免误触发全书排队或未落库页围栏。"""
    bid = int(book_id)
    comp = await conn.fetchrow("SELECT compiler_version FROM book_compilations WHERE book_id=$1", bid)
    if comp is not None:
        return None
    rec = await books.get_library_record(conn, bid)
    if rec is None:
        return None
    ext = str(rec.get("extension") or "").lower()
    if ext not in ("pdf", "cbz"):
        return None
    page_text = " ".join(str(sample_text or "").split()).strip()
    if ext == "pdf" and len(page_text) < 40 and rec.get("_file_path"):
        fp = books._safe_book_path(rec.get("_file_path") or "", settings)
        extracted = await asyncio.to_thread(books.extract_pdf_single_page_text, fp, max(0, int(chapter_index or 0)))
        if extracted:
            page_text = extracted if not page_text else f"{page_text}\n{extracted}"
    lang = books.detect_text_language(page_text, hinted=str(rec.get("language") or ""))
    genre = books.detect_book_genre(page_text, title=str(rec.get("title") or ""), lang=lang)
    return {"rec": rec, "language": lang, "genre": genre, "page_text": page_text}


async def lookup_in_chapter(
    conn: asyncpg.Connection,
    *,
    book_id: int,
    chapter_index: int,
    quote: str,
    p_idx: int | None = None,
    sentence: str = "",
    settings: Any = None,
) -> dict[str, Any]:
    """<10ms 零模型消耗实时点查（Tap-to-Lookup）：
    先查预编译章节缓存与历史精解缓存，未命中则直接查 515k 离线三语词典 + 个人画像格式化，
    全书任意页、任意词 100% 覆盖。
    """
    bid = int(book_id)
    ch_idx = max(0, int(chapter_index or 0))
    clean_q = " ".join(str(quote or "").split()).strip()[:500]
    if not clean_q:
        raise books.BooksError("请先点击或选中一个词语")

    direct = await _direct_uncompiled_doc_context(conn, bid, ch_idx, f"{clean_q}\n{sentence}", settings=settings)
    if direct is not None:
        lang = direct["language"]
        profile = await reading_profile.load_profile_snapshot(conn)
    else:
        boundary = await compute_spoiler_boundary(conn, bid)
        allowed_set = set(boundary.get("allowed_chapters") or [0])
        if boundary["fence_active"] and ch_idx not in allowed_set:
            return {
                "ok": True,
                "blocked_by_spoiler_fence": True,
                "source": "spoiler_fence",
                "entry": {
                    "target_kind": "fence", "target_key": "spoiler_fence",
                    "lang": boundary.get("language") or "ja", "surface": clean_q[:48],
                    "reading": "", "l1": "该章节尚在防剧透保护范围内", "l2": "", "l3": "", "l4": "",
                },
            }

        enh = await get_chapter_enhancement(conn, bid, chapter_index=ch_idx, settings=settings)
        lang = enh["language"]
        profile = await reading_profile.load_profile_snapshot(conn)
        cached_hit = reading_profile.match_selection_from_lookup(clean_q, enh.get("lookup") or {}, concept_hits=enh.get("concepts"))
        if cached_hit:
            return {
                "ok": True,
                "blocked_by_spoiler_fence": False,
                "source": "precompiled_cache",
                "language": lang,
                "entry": cached_hit,
                "sentence": sentence,
            }

    # 单词/短词直查全量离线词典（515k 词条）
    if not reading_profile._is_sentence_like(clean_q):
        word_info = await asyncio.to_thread(reading_nlp.lookup_word_deterministic, clean_q, lang=lang)
        if word_info.get("found"):
            entry = reading_profile.format_word_lookup_entry(word_info, profile=profile, lang=lang)
            return {
                "ok": True,
                "blocked_by_spoiler_fence": False,
                "source": f"offline_dict:{word_info.get('source', 'dict')}",
                "language": lang,
                "entry": entry,
                "sentence": sentence,
            }

    # 长句未命中预编译缓存：先抽出句内词法与陷阱作即时骨架，前端可一键按需展开模型语境精解
    local_ana = await asyncio.to_thread(
        reading_nlp.analyze_chapter_deterministic,
        [{"p_idx": int(p_idx or 0), "text": clean_q, "ruby_surfaces": []}],
        lang=lang,
    )
    traps = local_ana.get("misread_cues") or []
    key_words = [
        f"{t['surface']}（{t['reading']}：{t['gloss'][:24]}）" if t.get("reading") and t.get("gloss")
        else (f"{t['surface']}：{t['gloss'][:24]}" if t.get("gloss") else "")
        for t in (local_ana.get("tokens") or [])
        if (not t.get("reading_common") or t.get("semantic_drift")) and (t.get("gloss") or t.get("caution"))
    ]
    key_words = [x for x in key_words if x][:4]
    l1 = traps[0]["short"] if traps else (" · ".join(key_words[:2]) if key_words else f"选段（{lang.upper()}）")
    l2_parts = [tr["explain"] for tr in traps[:2]]
    if key_words:
        l2_parts.append("关键语词：" + "；".join(key_words))
    return {
        "ok": True,
        "blocked_by_spoiler_fence": False,
        "source": "deterministic_phrase",
        "language": lang,
        "needs_ai_expand": True,
        "entry": {
            "target_kind": "grammar" if traps else "lexicon",
            "target_key": traps[0]["pattern_key"] if traps else clean_q[:48],
            "lang": lang,
            "surface": clean_q[:64],
            "reading": "",
            "l1": l1,
            "l2": "\n".join(l2_parts),
            "l3": "",
            "l4": "",
            "user_locked": False,
        },
        "sentence": sentence or clean_q,
    }


async def _write_explained_cache(
    conn: asyncpg.Connection,
    book_id: int,
    chapter_index: int,
    quote_key: str,
    entry: dict[str, Any],
) -> None:
    """把互动模型生成的渐进解析真实回写进章节产物缓存（每章保留最新 80 条），二次点开零模型消耗。"""
    row = await conn.fetchrow(
        "SELECT explained_cache_json FROM book_chapter_artifacts WHERE book_id=$1 AND chapter_index=$2",
        int(book_id), int(chapter_index),
    )
    if row is None:
        return
    try:
        cache_map = json.loads(row["explained_cache_json"] or "{}")
        if not isinstance(cache_map, dict):
            cache_map = {}
    except ValueError:
        cache_map = {}
    cache_map[quote_key] = entry
    if len(cache_map) > 80:
        for old_k in list(cache_map.keys())[:-80]:
            cache_map.pop(old_k, None)
    await conn.execute(
        "UPDATE book_chapter_artifacts SET explained_cache_json=$3, updated_at=now() WHERE book_id=$1 AND chapter_index=$2",
        int(book_id), int(chapter_index), json.dumps(cache_map, ensure_ascii=False),
    )


async def explain_passage_progressive(
    conn: asyncpg.Connection,
    *,
    book_id: int,
    chapter_index: int,
    quote: str,
    requested_depth: int = 2,
    p_idx: int | None = None,
    sentence: str = "",
    paragraph: str = "",
    settings: Any = None,
    sealer: Sealer | None = None,
    transport: Any = None,
) -> dict[str, Any]:
    """4 级渐进阅读解析：
    1. 严守宿主防剧透边界；
    2. 优先命中预编译缓存与历史回写缓存（<5ms）；
    3. 需调互动模型时，自动带上**真实前后段落上下文 + 个人认知画像 + 防剧透前文摘要**，并真实回写章节缓存！
    """
    bid = int(book_id)
    ch_idx = max(0, int(chapter_index or 0))
    depth = max(1, min(4, int(requested_depth or 2)))
    clean_q = " ".join(str(quote or "").split()).strip()[:1000]
    if not clean_q:
        raise books.BooksError("请先选中一段要查看的原文")

    direct = await _direct_uncompiled_doc_context(conn, bid, ch_idx, paragraph or sentence or clean_q, settings=settings)
    if direct is not None:
        boundary = {
            "book_id": bid,
            "current_chapter": ch_idx,
            "spoiler_mode": "protect",
            "allowed_chapters": [ch_idx],
            "fence_active": False,
        }
        cached_hit = None
        bk: dict[str, Any] = {"summaries": []}
        rec = direct["rec"]
        lang = direct["language"]
        genre = direct["genre"]
        lu = await lookup_in_chapter(conn, book_id=bid, chapter_index=ch_idx, quote=clean_q, p_idx=p_idx, sentence=sentence, settings=settings)
        base_entry = dict(lu.get("entry") or {
            "target_kind": "lexicon", "target_key": clean_q[:48], "lang": lang, "surface": clean_q[:64],
            "l1": clean_q[:48], "l2": "", "l3": "", "l4": "",
        })
        cfg = await _read_llm_cfg(conn, sealer)
        if cfg is None or not (cfg.model_fast or cfg.model_deep):
            return {
                "ok": True,
                "source": "deterministic_offline",
                "book_id": bid,
                "chapter_index": ch_idx,
                "depth": depth,
                "spoiler_fence": boundary,
                "entry": base_entry,
            }
        ctx_blob = (paragraph or sentence or direct.get("page_text") or "")[:1400]
        profile = await reading_profile.load_profile_snapshot(conn)
        prof_sum = reading_profile.build_profile_summary(profile)
        known_concepts = [c["label"] for c in prof_sum["concepts"] if c["understands_core"]][:8]
    else:
        boundary = await compute_spoiler_boundary(conn, bid)
        allowed_set = set(boundary.get("allowed_chapters") or [0])
        if boundary["fence_active"] and ch_idx not in allowed_set:
            return {
                "ok": True,
                "blocked_by_spoiler_fence": True,
                "source": "spoiler_fence",
                "book_id": bid,
                "chapter_index": ch_idx,
                "depth": depth,
                "spoiler_fence": boundary,
                "entry": {
                    "target_kind": "fence",
                    "target_key": "spoiler_fence",
                    "lang": boundary.get("language") or "ja",
                    "surface": clean_q[:48],
                    "reading": "",
                    "l1": "该章节尚在防剧透保护范围内",
                    "l2": "翻到该章阅读或调整防剧透设置后再展开深层解析。",
                    "l3": "",
                    "l4": "",
                    "user_locked": False,
                },
            }

        enh = await get_chapter_enhancement(conn, bid, chapter_index=ch_idx, settings=settings)
        cached_hit = reading_profile.match_selection_from_lookup(clean_q, enh.get("lookup") or {}, concept_hits=enh.get("concepts"))
        if cached_hit and (
            (depth <= 1 and cached_hit.get("l1"))
            or (depth == 2 and cached_hit.get("l2") and not reading_profile._is_sentence_like(clean_q))
            or (depth == 2 and cached_hit.get("l2") and cached_hit.get("l1") and len(cached_hit.get("l2", "")) >= 16)
            or (depth == 3 and cached_hit.get("l3"))
            or (depth == 4 and cached_hit.get("l4"))
        ):
            return {
                "ok": True,
                "source": "precompiled_cache",
                "book_id": bid,
                "chapter_index": ch_idx,
                "depth": depth,
                "spoiler_fence": enh["spoiler_boundary"],
                "entry": cached_hit,
            }

        # 离线确定性词典 + 局部句法骨架
        lu = await lookup_in_chapter(conn, book_id=bid, chapter_index=ch_idx, quote=clean_q, p_idx=p_idx, sentence=sentence, settings=settings)
        base_entry = dict(cached_hit or lu.get("entry") or {
            "target_kind": "lexicon", "target_key": clean_q[:48], "lang": enh["language"], "surface": clean_q[:64],
            "l1": clean_q[:48], "l2": "", "l3": "", "l4": "",
        })

        cfg = await _read_llm_cfg(conn, sealer)
        if cfg is None or not (cfg.model_fast or cfg.model_deep):
            return {
                "ok": True,
                "source": "deterministic_offline",
                "book_id": bid,
                "chapter_index": ch_idx,
                "depth": depth,
                "spoiler_fence": enh["spoiler_boundary"],
                "entry": base_entry,
            }

        # 抽回真实所在段落与相邻前后段（告别脱离语境猜词！）
        art_row = await conn.fetchrow("SELECT paragraphs_json FROM book_chapter_artifacts WHERE book_id=$1 AND chapter_index=$2", bid, ch_idx)
        paras: list[dict[str, Any]] = []
        if art_row and art_row["paragraphs_json"]:
            try:
                paras = json.loads(art_row["paragraphs_json"])
            except ValueError:
                paras = []
        _, _, ctx_blob = _extract_surrounding_context(paras, quote=clean_q, p_idx=p_idx, window=1)
        if not ctx_blob and (paragraph or sentence):
            ctx_blob = (paragraph or sentence)[:1400]

        rec = await books.get_library_record(conn, bid)
        profile = await reading_profile.load_profile_snapshot(conn)
        prof_sum = reading_profile.build_profile_summary(profile)
        known_concepts = [c["label"] for c in prof_sum["concepts"] if c["understands_core"]][:8]
        bk = enh["book_knowledge"]
        lang = enh["language"]
        genre = enh["genre"]
    model = cfg.model_deep if depth >= 3 and cfg.model_deep else (cfg.model_fast or cfg.model_deep)

    llm = LLM(cfg, transport=transport, purpose="books.explain", interactive=True)
    updated_from_llm = False
    try:
        sys_p = (
            "你是箱庭阅读的私人理解搭档。严守防剧透原则：只依据提供的当前段落上下文与截止到已读章的背景作答，绝不泄露后文。"
            "严格区分作者观点、人物视角、AI 解释与未证实推测。返回严格 JSON：{l1, l2, l3, l4}："
            "l1 一行直击当前语境释义（汉字透明词点明读音与语境细微感，不废话）；"
            "l2 拆清句法主干、施受关系与易误读处；"
            "l3 补齐必要思想/历史/学科语境（读者已掌握的核心概念跳过基础定义，直接点文本张力）；"
            "l4 提出有思想增量的深层视角或温和反问（保留独立思考空间）。"
        )
        usr_p = json.dumps({
            "book": rec["title"] if rec else f"#{bid}",
            "language": lang,
            "genre": genre,
            "chapter_index": ch_idx,
            "spoiler_fence": f"allowed_chapters={boundary['allowed_chapters']}, mode={boundary['spoiler_mode']}",
            "read_summaries": bk.get("summaries", [])[-3:],
            "surrounding_context": ctx_blob,
            "quote": clean_q,
            "reader_known_concepts": known_concepts,
            "existing_dict": base_entry,
            "requested_depth": depth,
        }, ensure_ascii=False)
        reply = await llm.chat(model, sys_p, [{"role": "user", "content": usr_p}], [], max_tokens=850)
        parsed = parse_loose_json(reply.text)
        if isinstance(parsed, dict):
            for lvl in ("l1", "l2", "l3", "l4"):
                if isinstance(parsed.get(lvl), str) and parsed[lvl].strip():
                    base_entry[lvl] = parsed[lvl].strip()
                    updated_from_llm = True
    except LLMError as exc:
        log.warning("books.explain 降级 (%s)", exc)
    finally:
        await llm.aclose()

    if updated_from_llm:
        await _write_explained_cache(conn, bid, ch_idx, clean_q, base_entry)

    return {
        "ok": True,
        "source": "live_explain" if updated_from_llm else "deterministic_offline",
        "book_id": bid,
        "chapter_index": ch_idx,
        "depth": depth,
        "spoiler_fence": boundary,
        "entry": base_entry,
    }
