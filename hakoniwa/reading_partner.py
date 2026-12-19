"""虹夏阅读伙伴、跨书知识沉淀与认识论防混同服务层（2026-12-08）。

职责（需求第 11、12、14 节 & docs/backend-standard.md）：
1. 宿主防剧透围栏下的阅读对话注入：仅在本人阅读域对话（`chat_scope.area == 'books'`）时向虹夏提供
   当前书页原文片段、Filter-Before-Merge 裁剪后的已读背景、个人认知深度与跨书想法，绝不越界泄露后文；
2. `hakoniwa_nijika_books` 扩展操作：`context` / `passage` / `cognition`；
3. 严格认识论分层：写入或引用洞察时必须区分作者观点 / 人物观点 / AI 解释 / 本人观点 / 已验证知识 / 未证实推测，
   杜绝把 AI 推断冒充为本人观点写进灵感琥珀（`excerpts`）。
"""

from __future__ import annotations

import asyncio
import json
import re
from typing import Any

import asyncpg

from . import auth, books, clock, domain_registry, reading_compile, reading_profile, reading_tts, reading_tts_director, reading_tts_script, viewer
from .seal import Sealer

_TTS_PREF_KEYS = frozenset({
    "ttsModel",
    "ttsVoice",
    "ttsRate",
    "ttsDualVoice",
    "ttsMultiVoice",
    "ttsDialogueVoice",
    "ttsEmotionTags",
})

EPISTEMIC_ROLES: dict[str, str] = {
    "user_view": "本人观点",
    "author_view": "作者观点",
    "character_view": "书中人物观点",
    "ai_explanation": "AI 解释",
    "verified_fact": "已验证事实",
    "speculation": "未证实推测",
}


def _clip_reading_note(text: str, limit: int) -> str:
    """只在同一条笔记内省略，保留末尾的疑问或否定。"""
    if len(text) <= limit:
        return text
    if limit < 3:
        return "…" if limit > 0 else ""
    tail = min(32, limit // 2)
    return text[:limit - tail - 1] + "…" + text[-tail:]


async def _find_cross_book_links(
    conn: asyncpg.Connection,
    sealer: Sealer | None,
    *,
    book_id: int,
    concept_keys: list[str],
    query_terms: list[str],
    query_text: str = "",
    list_excerpts_fn: domain_registry.ExcerptsListByOriginsFn | None = None,
) -> list[dict[str, str]]:
    """从现有 `book_highlights` 与核心注册的灵感琥珀回调检索跨书历史思考线索（零平行记忆库、无匹配词不串书）。"""
    needles = [t.strip().lower() for t in [*concept_keys, *query_terms] if t and len(t.strip()) >= 2]
    named_text = (query_text or "").strip().lower()
    quoted_titles = [title.strip() for title in re.findall(r"《([^《》]+)》", named_text) if title.strip()]
    if not needles and not named_text:
        return []

    def highlight(row) -> dict[str, str]:
        return {
            "source": f"《{row['title']}》",
            "evidence_ref": f"book_highlight:{row['highlight_id']}",
            "quote": str(row["quote"] or "")[:120],
            "note": _clip_reading_note(str(row["note"] or ""), 140),
            "epistemic_role": "unknown",
        }

    if named_text:
        # Resolve against the authorized personal catalog, including books with
        # no notes. Count all editions before limiting the notes. The same SQL
        # snapshot supplies identity and evidence, without a second index.
        named = await conn.fetch(
            """WITH matches AS (
                   SELECT lower(btrim(title)) AS name, count(*) AS editions, min(id) AS book_id
                   FROM book_downloads
                   WHERE CASE WHEN $3::boolean THEN lower(btrim(title)) = ANY($2::text[])
                              ELSE char_length(btrim(title)) >= 4 AND strpos($1,lower(btrim(title))) > 0 END
                   GROUP BY lower(btrim(title))
               )
               SELECT b.title, h.id AS highlight_id, h.quote, h.note
               FROM matches m
               LEFT JOIN book_downloads b ON m.editions=1 AND b.id=m.book_id AND b.id<>$4
               LEFT JOIN LATERAL (
                   SELECT id, quote, note, updated_at FROM book_highlights
                   WHERE book_id=b.id AND note<>''
                   ORDER BY updated_at DESC,id DESC LIMIT 3
               ) h ON true
               WHERE $3 OR NOT EXISTS (
                   SELECT 1 FROM matches longer
                   WHERE longer.name<>m.name AND strpos(longer.name,m.name)>0
               )
               ORDER BY h.updated_at DESC NULLS LAST,h.id DESC LIMIT 3""",
            named_text, quoted_titles, bool(quoted_titles), int(book_id),
        )
        # A named book with no unique evidence is not a license to guess by
        # keywords from another edition, another book, or old excerpts.
        if named or quoted_titles:
            return [highlight(row) for row in named if row["highlight_id"] is not None]

    out: list[dict[str, str]] = []
    # Unnamed references keep the previous bounded, topical path.
    if not needles:
        return out
    hl_rows = await conn.fetch(
        """SELECT h.id AS highlight_id, h.quote, h.note, b.title
           FROM book_highlights h JOIN book_downloads b ON b.id = h.book_id
           WHERE b.id <> $1 AND h.note <> ''
           ORDER BY h.updated_at DESC,h.id DESC LIMIT 20""",
        int(book_id),
    )
    for row in hl_rows:
        blob = f"{row['quote']} {row['note']}".lower()
        if any(n in blob for n in needles):
            out.append(highlight(row))
        if len(out) >= 3:
            return out

    # 2. 跨书灵感琥珀：Books 侧仅按书架合法 book_id 构造 origin 白名单，由核心层回调检索并保持先筛来源再截取/解封
    if sealer is not None:
        bridge = domain_registry.get_excerpts_bridge()
        loader = list_excerpts_fn or (bridge.list_by_origins_fn if bridge is not None else None)
        if loader is not None:
            valid_rows = await conn.fetch(
                "SELECT id FROM book_downloads WHERE id > 0 AND id <> $1",
                int(book_id),
            )
            valid_origins = [f"books:{int(r['id'])}" for r in valid_rows]
            ex_rows = await loader(conn, valid_origins, 20) if valid_origins else []
        else:
            ex_rows = []
        for r in ex_rows:
            blob = f"{r['text']} {r['tags']}".lower()
            if any(n in blob for n in needles):
                comment = ""
                if r["comment"]:
                    try:
                        comment = _clip_reading_note(sealer.open(r["comment"]), 140)
                    except Exception:
                        comment = ""
                # Old/malformed or conflicting labels cannot establish whose view this was.
                roles = {tag.strip().removeprefix("epistemic:") for tag in str(r["tags"] or "").split(",")
                         if tag.strip().startswith("epistemic:")}
                role = next(iter(roles)) if len(roles) == 1 else "unknown"
                out.append({
                    "source": str(r["source_ref"] or "灵感琥珀"),
                    "quote": _clip_reading_note(str(r["text"] or ""), 120),
                    "note": comment,
                    "epistemic_role": role if role in EPISTEMIC_ROLES else "unknown",
                })
            if len(out) >= 4:
                break
    return out


def _cross_book_line(link: dict[str, str], budget: int = 380) -> str:
    role = link["epistemic_role"]
    label = EPISTEMIC_ROLES.get(role, "归属未明")
    # Highlights have a note, not an explicit stance tag. A saved fact label
    # describes the source, not independent verification on this turn.
    prefix = "[划线笔记，未表明立场]" if link.get("evidence_ref") else f"[标注：{label}]"
    note = link["note"]
    if role in EPISTEMIC_ROLES and role != "user_view":
        note = note.removeprefix(f"[{label}] ")
    value = note or link["quote"]
    left = budget - len(prefix) - len(link["source"]) - 2
    if left < min(len(value), 20):
        return ""  # 连完整出处和一小段原文都放不下，不附断头证据
    return f"{prefix}{link['source']}「{_clip_reading_note(value, left)}」"


async def build_scoped_reading_pack_items(
    conn: asyncpg.Connection,
    sealer: Sealer,
    *,
    chat_scope: dict[str, Any] | None,
    focus_context: dict[str, Any] | None,
    user_text: str,
    list_excerpts_fn: domain_registry.ExcerptsListByOriginsFn | None = None,
) -> list[dict[str, Any]]:
    """为 context_builder 的 `chat_scope.area == 'books'` 分支组装宿主防剧透阅读上下文条目。"""
    obj = str((chat_scope or {}).get("object") or (focus_context or {}).get("id") or "").strip()
    if not obj.isdigit():
        return []
    bid = int(obj)
    rec = await books.get_library_record(conn, bid)
    if rec is None:
        return []

    st = await conn.fetchrow("SELECT * FROM book_reading_state WHERE book_id=$1", bid)
    cur_ch = max(0, int(st["current_chapter_index"] or 0)) if st else 0
    if isinstance(focus_context, dict) and str(focus_context.get("chapter_index") or "").isdigit():
        cur_ch = max(0, int(focus_context["chapter_index"]))

    boundary = await reading_compile.compute_spoiler_boundary(conn, bid)
    art_rows = await conn.fetch(
        "SELECT chapter_index, chapter_title, digest_json FROM book_chapter_artifacts WHERE book_id=$1 ORDER BY chapter_index",
        bid,
    )
    knowledge = reading_compile.filter_book_knowledge_before_merge([dict(r) for r in art_rows], boundary)
    profile = await reading_profile.load_profile_snapshot(conn)
    prof_sum = reading_profile.build_profile_summary(profile)

    fc = focus_context or {}
    live_excerpt = str(fc.get("summary") or fc.get("excerpt") or fc.get("quote") or "").strip()[:400]
    pct_val = round(float((st["fraction"] if st else 0.0) or 0.0) * 100)
    ch_title = str(fc.get("chapter_title") or fc.get("subtitle") or (st["chapter_title"] if st else "") or f"第 {cur_ch + 1} 章")

    fence_note = (
        f"模式={boundary['spoiler_mode']}（{boundary['reading_pattern']}），仅可见章节={boundary['allowed_chapters']}，"
        f"未读后续章节({knowledge['blocked_future_chapters']}章)已在宿主层硬屏蔽"
        if boundary["fence_active"]
        else f"已允许剧透范围（mode={boundary['spoiler_mode']}）"
    )
    items: list[dict[str, Any]] = [
        {
            "ref": f"reading:book:{bid}:ch:{cur_ch}",
            "trust": "user_confirmed",
            "reason": "live_reading_anchor",
            "excerpt": (
                f"正在共读《{rec['title']}》（{boundary['language'] or rec.get('language') or '?'} / {boundary['genre']}）"
                f"· {ch_title}（约 {pct_val}%）。防剧透边界：{fence_note}。"
                + (f"\n眼前段落：「{live_excerpt}」" if live_excerpt else "")
                + "\n交流原则：以平等思考伙伴身份探讨（可提温和反驳与不同视角，不考背诵或说教）；"
                "严分作者观点/人物视角/AI解释/用户本人观点及已证事实与推测。"
            ),
        }
    ]

    # 2. 已读背景摘要与版本原名人物
    if knowledge["summaries"] or knowledge["characters"] or knowledge["concepts"]:
        chars = "、".join(c["name"] for c in knowledge["characters"][:6])
        concs = "、".join(c.get("concept_key", "") for c in knowledge["concepts"][:5])
        last_sum = knowledge["summaries"][-1]["summary"] if knowledge["summaries"] else ""
        parts = []
        if last_sum:
            parts.append(f"当前已读章概览：{last_sum[:180]}")
        if chars:
            parts.append(f"已登场人物（版原称谓）：{chars}")
        if concs:
            parts.append(f"涉概念：{concs}")
        items.append({
            "ref": f"reading:digest:{bid}:ch:{cur_ch}",
            "trust": "user_confirmed",
            "reason": "read_bounded_digest",
            "excerpt": "；".join(parts)[:380],
        })

    # 3. 个人认知适配与跨书笔记连接 + 允许虹夏参考非敏感学习画像条目
    concept_hits = [c.get("concept_key", "") for c in knowledge["concepts"]]
    cross = await _find_cross_book_links(
        conn, sealer, book_id=bid, concept_keys=concept_hits,
        query_terms=user_text.split()[:6], query_text=user_text,
        list_excerpts_fn=list_excerpts_fn,
    )
    cog_bits: list[str] = []
    ja_locked = prof_sum["languages"]["ja"]["user_locked"]
    if ja_locked and (boundary.get("language") == "ja" or rec.get("language") == "ja"):
        cog_bits.append("本人纠偏锁定词（禁止标为误读/不会）：" + "、".join(x["lemma"] for x in ja_locked[:5]))
    deep_known = [c["label"] for c in prof_sum["concepts"] if c["understands_core"]][:5]
    if deep_known:
        cog_bits.append("已通核心概念（讨论时勿重讲入门百科）：" + "、".join(deep_known))
    header = "跨书思考关联："
    remaining = 380 - sum(len(bit) + 1 for bit in cog_bits) - len(header)
    lines = []
    for link in cross[:2]:
        line = _cross_book_line(link, remaining)
        if not line:
            break
        lines.append(line)
        remaining -= len(line) + 1
    links = cross[:len(lines)]
    if lines:
        cog_bits.append(header + "；".join(lines))
    if cog_bits:
        items.append({
            "ref": f"reading:cognition:{bid}",
            "trust": "user_confirmed" if all(x["epistemic_role"] == "user_view" for x in links) else "source_extracted",
            "reason": "cognitive_and_crossbook",
            "evidence_refs": [x['evidence_ref'] for x in links if x.get('evidence_ref')],
            "excerpt": "\n".join(cog_bits)[:380],
        })

    return items[:3]


async def prepare_reading_thought(
    conn: asyncpg.Connection,
    *,
    book_id: int,
    chapter_title: str = "",
    quote: str,
    comment: str,
    epistemic_role: str = "user_view",
    tags: list[str] | None = None,
    actor: str = "owner",
) -> dict[str, Any]:
    """校验认识论来源标签并构造结构化阅读想法载荷（不直接触碰核心灵感琥珀表）。"""
    role = (epistemic_role or "user_view").strip().lower()
    if role not in EPISTEMIC_ROLES:
        raise books.BooksError(f"epistemic_role 必须是 {' / '.join(EPISTEMIC_ROLES)}")
    rec = await books.get_library_record(conn, int(book_id))
    title = rec["title"] if rec else f"书籍#{book_id}"
    src_ref = f"《{title}》{f' · {chapter_title}' if chapter_title else ''}"[:200]
    clean_tags = [f"epistemic:{role}", *(str(t).strip() for t in (tags or []) if str(t).strip())]
    tag_str = ",".join(dict.fromkeys(clean_tags))[:200]
    clean_q = " ".join(str(quote or "").split()).strip()[:3900]
    if not clean_q:
        raise books.BooksError("写入笔记需要原文摘录或核心表述")
    comment_body = str(comment or "").strip()
    if role != "user_view" and comment_body and not comment_body.startswith(f"[{EPISTEMIC_ROLES[role]}]"):
        comment_body = f"[{EPISTEMIC_ROLES[role]}] {comment_body}"
    return {
        "on_date": clock.today(),
        "book_id": int(book_id),
        "quote": clean_q,
        "source_ref": src_ref,
        "comment_body": comment_body,
        "tags": tag_str,
        "origin": f"books:{int(book_id)}",
        "actor": actor,
        "epistemic_role": role,
        "epistemic_label": EPISTEMIC_ROLES[role],
    }


async def save_reading_thought(
    conn: asyncpg.Connection,
    sealer: Sealer,
    *,
    book_id: int,
    chapter_title: str = "",
    quote: str,
    comment: str,
    epistemic_role: str = "user_view",
    tags: list[str] | None = None,
    actor: str = "owner",
    save_excerpt_fn: domain_registry.ExcerptsSaveThoughtFn | None = None,
) -> dict[str, Any]:
    """生成结构化阅读洞察载荷并交由核心层持久化（杜绝把 AI 解释伪装成用户观点）。"""
    payload = await prepare_reading_thought(
        conn,
        book_id=book_id,
        chapter_title=chapter_title,
        quote=quote,
        comment=comment,
        epistemic_role=epistemic_role,
        tags=tags,
        actor=actor,
    )
    bridge = domain_registry.get_excerpts_bridge()
    saver = save_excerpt_fn or (bridge.save_fn if bridge is not None else None)
    if saver is not None:
        return await saver(conn, sealer, payload)
    return {
        "ok": True,
        "excerpt_id": None,
        "persisted": False,
        "source_ref": payload["source_ref"],
        "epistemic_role": payload["epistemic_role"],
        "epistemic_label": payload["epistemic_label"],
        "tags": payload["tags"],
        "thought_payload": payload,
    }


async def build_voluntary_calibration(conn: asyncpg.Connection, *, lang: str = "ja", limit: int = 3) -> dict[str, Any]:
    """按需自愿微校准（绝不强制打断阅读），每次最多返回 3 个真正在真实语境待核验条目。"""
    await reading_profile.ensure_initial_profile_seeded(conn)
    rows = await conn.fetch(
        """SELECT lang, lemma, reading, meaning_state, reading_state, note
           FROM cognitive_lexicon_items
           WHERE lang=$1 AND needs_verification = TRUE AND user_locked = FALSE
           ORDER BY confidence ASC, seen_count DESC LIMIT $2""",
        (lang or "ja").strip().lower(), max(1, min(int(limit or 3), 5)),
    )
    prompts = []
    for r in rows:
        reading_only = r["lang"] == "ja" and r["meaning_state"] == "kanji_inferred" and r["reading_state"] in ("unknown", "uncertain")
        if reading_only:
            prompts.append({
                "target_kind": "lexicon",
                "lang": r["lang"],
                "lemma": r["lemma"],
                "reading": r["reading"],
                "hint": r["note"],
                "question": f"「{r['lemma']}」（{r['reading']}）字面意思已懂，这个读音需要继续轻注音吗？",
                "choices": [
                    {"action": "known_reading", "label": "读音记住了，不用再注"},
                    {"action": "lookup_reading_only", "label": "遇到时继续轻注读音"},
                    {"action": "correct_ai", "label": "其实我一直会读，锁定"},
                ],
            })
        else:
            prompts.append({
                "target_kind": "lexicon",
                "lang": r["lang"],
                "lemma": r["lemma"],
                "reading": r["reading"],
                "hint": r["note"],
                "question": f"读到「{r['lemma']}」（{r['reading']}）时，你对它在句里的准确语境感有把握吗？",
                "choices": [
                    {"action": "known_meaning", "label": "词义稳妥认识，以后不用标"},
                    {"action": "misread_caught", "label": "容易按字面误读，遇到时轻提示"},
                    {"action": "correct_ai", "label": "其实我一直懂，别误记"},
                ],
            })
    return {"ok": True, "voluntary": True, "items": prompts}


async def _handle_tts_config(
    conn: asyncpg.Connection,
    *,
    book_id: int = 0,
    tts_config: dict[str, Any] | str | None = None,
    actor: str = "owner",
) -> dict[str, Any]:
    """读取或一键写入箱庭听书配置（声线收藏、语种默认方案、单本/批量角色配音、发音词典与听书偏好）。"""
    cfg: dict[str, Any] = {}
    if isinstance(tts_config, str) and tts_config.strip():
        try:
            parsed = json.loads(tts_config)
        except ValueError as exc:
            raise books.BooksError("tts_config 不是合法 JSON") from exc
        if not isinstance(parsed, dict):
            raise books.BooksError("tts_config 必须是 JSON 对象")
        cfg = parsed
    elif isinstance(tts_config, dict):
        cfg = tts_config

    target_ids: list[int] = []
    seen_ids: set[int] = set()
    raw_ids = cfg.get("book_ids")
    if isinstance(raw_ids, list):
        for item in raw_ids:
            if isinstance(item, int) or (isinstance(item, str) and item.strip().isdigit()):
                bid = int(item)
                if bid > 0 and bid not in seen_ids:
                    seen_ids.add(bid)
                    target_ids.append(bid)
    if int(book_id or 0) > 0 and int(book_id) not in seen_ids:
        seen_ids.add(int(book_id))
        target_ids.insert(0, int(book_id))
    target_ids = target_ids[:50]

    has_write = any(
        cfg.get(k)
        for k in ("voices", "defaults", "cast", "reset_cast", "pronunciations", "book_prefs")
    )
    if has_write and not viewer.writes_allowed():
        raise books.BooksError("只读旁观模式不能修改听书配置")

    for bid in target_ids:
        await books._require_book(conn, bid)

    model = str(cfg.get("model") or reading_tts.DEFAULT_TTS_MODEL).strip() or reading_tts.DEFAULT_TTS_MODEL

    raw_voices = cfg.get("voices")
    if isinstance(raw_voices, list):
        for v in raw_voices[:40]:
            if not isinstance(v, dict):
                continue
            await reading_tts.save_tts_voice(
                conn,
                action=str(v.get("action") or "add"),
                voice_id=str(v.get("reference_id") or v.get("voice_id") or v.get("id") or ""),
                name=str(v.get("name") or ""),
                lang=str(v.get("lang") or "auto"),
                description=str(v.get("description") or ""),
                sample_audio=str(v.get("sample_audio") or ""),
                actor=actor,
            )

    raw_defaults = cfg.get("defaults")
    if isinstance(raw_defaults, dict):
        for lang_code in ("ja", "zh", "en"):
            prof = raw_defaults.get(lang_code)
            if isinstance(prof, dict):
                await reading_tts_script.save_tts_defaults(conn, lang=lang_code, profile=prof, actor=actor)
        if isinstance(raw_defaults.get("cast_pool"), list):
            await reading_tts_script.save_tts_defaults(conn, cast_pool=raw_defaults["cast_pool"], actor=actor)

    reset_cast = bool(cfg.get("reset_cast", False))
    raw_cast = cfg.get("cast")
    if (reset_cast or (isinstance(raw_cast, dict) and raw_cast)) and not target_ids:
        raise books.BooksError("写入角色配音表需要指定 book_id 或 book_ids")
    for bid in target_ids:
        if reset_cast:
            await reading_tts_script.update_book_tts_cast(conn, bid, model=model, reset=True, actor=actor)
        if isinstance(raw_cast, dict):
            for spk, vid in raw_cast.items():
                clean_spk = str(spk or "").strip()
                if not clean_spk:
                    continue
                await reading_tts_script.update_book_tts_cast(
                    conn,
                    bid,
                    model=model,
                    speaker=clean_spk,
                    voice_id=str(vid or ""),
                    actor=actor,
                )

    raw_prons = cfg.get("pronunciations")
    if isinstance(raw_prons, list):
        for rule in raw_prons[:120]:
            if not isinstance(rule, dict):
                continue
            scope = str(rule.get("scope") or ("book" if target_ids else "global")).strip().lower()
            act = str(rule.get("action") or "add").strip().lower()
            rid = str(rule.get("id") or rule.get("rule_id") or "")
            src = str(rule.get("source") or "")
            rd = str(rule.get("reading") or "")
            rlang = str(rule.get("lang") or "auto")
            if scope == "book":
                if not target_ids:
                    raise books.BooksError("本书发音词典需要指定 book_id 或 book_ids")
                for bid in target_ids:
                    await reading_tts.save_tts_pronunciation(
                        conn,
                        action=act,
                        rule_id=rid,
                        source=src,
                        reading=rd,
                        scope="book",
                        book_id=bid,
                        lang=rlang,
                        actor=actor,
                    )
            else:
                await reading_tts.save_tts_pronunciation(
                    conn,
                    action=act,
                    rule_id=rid,
                    source=src,
                    reading=rd,
                    scope="global",
                    book_id=None,
                    lang=rlang,
                    actor=actor,
                )

    raw_prefs = cfg.get("book_prefs")
    if isinstance(raw_prefs, dict) and raw_prefs:
        if not target_ids:
            raise books.BooksError("写入单本听书偏好需要指定 book_id 或 book_ids")
        clean_prefs: dict[str, Any] = {}
        for k, v in raw_prefs.items():
            if k not in _TTS_PREF_KEYS:
                continue
            if k == "ttsModel":
                clean_prefs[k] = reading_tts._normalize_model(str(v or ""))
            elif k == "ttsRate":
                try:
                    clean_prefs[k] = max(0.75, min(2.0, float(v)))
                except (TypeError, ValueError) as exc:
                    raise books.BooksError("ttsRate 必须是数字") from exc
            elif k in ("ttsDualVoice", "ttsMultiVoice", "ttsEmotionTags"):
                clean_prefs[k] = bool(v)
            else:
                clean_prefs[k] = str(v or "").strip()[:120]
        if clean_prefs:
            for bid in target_ids:
                await books.save_reading(conn, bid, client="ios", prefs=clean_prefs)
                await books.save_reading(conn, bid, client="web", prefs=clean_prefs)

    voices_info = await reading_tts.list_tts_voices(conn)
    all_rules = await reading_tts.load_tts_pronunciations(conn, book_id=None)
    eng = reading_tts_script._normalize_engine_key(model)
    book_snapshots: list[dict[str, Any]] = []
    for bid in target_ids:
        store = await reading_tts_script.load_book_cast_store(conn, bid)
        read_ios = await books.get_reading(conn, bid, client="ios")
        ios_prefs = {
            k: v for k, v in (read_ios.get("state", {}).get("prefs") or {}).items()
            if k in _TTS_PREF_KEYS
        }
        book_snapshots.append({
            "book_id": bid,
            "engine": eng,
            "cast": dict(store.get(eng) or {}),
            "pronunciations": [r for r in all_rules if r["scope"] == "book" and r["book_id"] == bid],
            "prefs": ios_prefs,
        })

    return {
        "ok": True,
        "mode": "write" if has_write else "read",
        "defaults": voices_info["defaults"],
        "custom_voices": [v for v in voices_info["voices"] if not v.get("builtin")],
        "global_pronunciations": [r for r in all_rules if r["scope"] == "global"],
        "books": book_snapshots,
    }


async def nijika_books_extended_op(
    st: Any,
    who: auth.Principal,
    *,
    op: str,
    query: str = "",
    book_ref: str = "",
    book_id: int = 0,
    ext: str = "",
    language: str = "",
    from_year: int = 0,
    to_year: int = 0,
    order: str = "",
    page: int = 1,
    count: int = 10,
    send_to_weread: bool = True,
    force: bool = False,
    title: str = "",
    authors: str = "",
    year: str = "",
    chapter_index: int = -1,
    cfi: str = "",
    epistemic_role: str = "",
    quote: str = "",
    comment: str = "",
    tts_config: dict[str, Any] | str | None = None,
    list_excerpts_fn: domain_registry.ExcerptsListByOriginsFn | None = None,
    save_excerpt_fn: domain_registry.ExcerptsSaveThoughtFn | None = None,
) -> dict[str, Any]:
    """扩展虹夏 `hakoniwa_nijika_books`：在宿主防剧透围栏下读进度/原文/个人认知画像。"""
    auth.require(who, "books")
    action = (op or "").strip().lower()
    settings = getattr(st, "settings", None)
    sealer: Sealer | None = getattr(st, "sealer", None)

    if action == "tts_config":
        async with st.pool.acquire() as conn:
            return await _handle_tts_config(
                conn,
                book_id=int(book_id or 0),
                tts_config=tts_config,
                actor=who.actor,
            )

    if action in ("tts_prepare", "tts_prepare_status"):
        async with st.pool.acquire() as conn:
            target_bid = int(book_id or 0)
            if target_bid <= 0 and query.strip():
                row = await conn.fetchrow(
                    """SELECT id FROM book_downloads
                       WHERE title ILIKE $1 OR file_name ILIKE $1
                       ORDER BY id ASC LIMIT 1""",
                    f"%{query.strip()}%",
                )
                if row:
                    target_bid = int(row["id"])
            if action == "tts_prepare_status":
                if target_bid > 0:
                    return await reading_tts_director.get_book_drama_prep_status(conn, target_bid, settings=settings)
                return await reading_tts_director.list_shelf_drama_prep_overview(conn, limit=max(1, min(int(count or 30), 60)), settings=settings)
            if target_bid <= 0:
                raise books.BooksError("op='tts_prepare' 需要传 book_id 或可匹配到书架书籍的 query")
            await books._require_book(conn, target_bid)
        cfg_obj = tts_config if isinstance(tts_config, dict) else {}
        raw_models = cfg_obj.get("models")
        director_models = (
            [str(m).strip() for m in raw_models if str(m or "").strip()]
            if isinstance(raw_models, list)
            else ([str(raw_models).strip()] if isinstance(raw_models, str) and raw_models.strip() else None)
        )
        started = reading_tts_director.kick_book_drama_prep(
            st,
            target_bid,
            priority_chapter=int(chapter_index) if chapter_index >= 0 else None,
            force_voices=bool(cfg_obj.get("force_voices", False)),
            force_script=bool(force or cfg_obj.get("force_script", False)),
            skip_voices=bool(cfg_obj.get("skip_voices", False)),
            skip_script=bool(cfg_obj.get("skip_script", False)),
            director_models=director_models,
            actor=who.actor,
        )
        async with st.pool.acquire() as conn:
            out_st = await reading_tts_director.get_book_drama_prep_status(conn, target_bid, settings=settings)
        out_st["started"] = started
        return out_st

    if action == "context":
        async with st.pool.acquire() as conn:
            target_bid = int(book_id or 0)
            if target_bid <= 0:
                target_bid = int(await conn.fetchval(
                    "SELECT book_id FROM book_reading_state WHERE last_read_at IS NOT NULL ORDER BY last_read_at DESC LIMIT 1"
                ) or 0)
            if target_bid <= 0:
                return {"ok": True, "active": False, "detail": "目前书架上还没有开始读的书。"}
            rec = await books.get_library_record(conn, target_bid)
            boundary = await reading_compile.compute_spoiler_boundary(conn, target_bid)
            art_rows = await conn.fetch(
                "SELECT chapter_index, chapter_title, digest_json FROM book_chapter_artifacts WHERE book_id=$1 ORDER BY chapter_index",
                target_bid,
            )
            knowledge = reading_compile.filter_book_knowledge_before_merge([dict(r) for r in art_rows], boundary)
            profile = await reading_profile.load_profile_snapshot(conn)
            allow_sealed = auth.allows(who, "sealed_data")
            cross = (
                await _find_cross_book_links(
                    conn, sealer if allow_sealed else None,
                    book_id=target_bid, concept_keys=[], query_terms=[query], query_text=query,
                    list_excerpts_fn=list_excerpts_fn,
                )
                if allow_sealed
                else []
            )
            return {
                "ok": True,
                "active": True,
                "book": {"id": target_bid, "title": rec["title"] if rec else "", "authors": rec["authors"] if rec else "", "language": boundary["language"], "genre": boundary["genre"]},
                "spoiler_boundary": boundary,
                "read_bounded_knowledge": knowledge,
                "profile_summary": reading_profile.build_profile_summary(profile),
                "cross_book_notes": cross,
                "epistemic_rules": list(EPISTEMIC_ROLES.keys()),
            }

    if action == "passage":
        if not book_id:
            raise books.BooksError("op='passage' 需要传 book_id")
        async with st.pool.acquire() as conn:
            rec = await books.get_library_record(conn, int(book_id))
            if rec is None:
                raise books.BooksNotFound("找不到这本书")
            boundary = await reading_compile.compute_spoiler_boundary(conn, int(book_id))
            allowed_set = set(boundary["allowed_chapters"])
            # 若明确请求某章节且在防剧透边界之外，宿主直接拒止（Filter-Before-Merge）
            if chapter_index >= 0 and int(chapter_index) not in allowed_set:
                return {
                    "ok": True,
                    "blocked_by_spoiler_fence": True,
                    "requested_chapter": int(chapter_index),
                    "spoiler_boundary": boundary,
                    "detail": "该章节尚在防剧透围栏之外，宿主已拦截未读内容；若本人主动允许剧透可先解锁。",
                }
            fp = books._safe_book_path(rec.get("_file_path") or "", settings)
            extracted = await asyncio.to_thread(
                books.extract_book_chapters,
                fp,
                ext=str(rec.get("extension") or ""),
                title=str(rec.get("title") or ""),
                authors=str(rec.get("authors") or ""),
                language=str(rec.get("language") or ""),
            )
            allowed_chapters = [ch for ch in extracted["chapters"] if int(ch["chapter_index"]) in allowed_set]
            blocked_future_chapters = (
                max(0, len(extracted["chapters"]) - len(allowed_set))
                if boundary["fence_active"]
                else 0
            )
            hits: list[dict[str, Any]] = []
            q_low = (query or "").strip().lower()
            for ch in allowed_chapters:
                cidx = int(ch["chapter_index"])
                if chapter_index >= 0 and cidx != int(chapter_index):
                    continue
                for p in ch["paragraphs"]:
                    if not q_low or q_low in p["text"].lower():
                        hits.append({
                            "chapter_index": cidx,
                            "chapter_title": ch["chapter_title"],
                            "p_idx": p["p_idx"],
                            "text": p["text"][:420],
                        })
                        if len(hits) >= max(1, min(int(count or 8), 20)):
                            break
                if len(hits) >= max(1, min(int(count or 8), 20)):
                    break
            return {
                "ok": True,
                "blocked_by_spoiler_fence": False,
                "spoiler_boundary": boundary,
                "passages": hits,
                "blocked_future_chapters": blocked_future_chapters,
            }

    if action == "cognition":
        async with st.pool.acquire() as conn:
            if quote or comment:
                role = (epistemic_role or "").strip().lower() or "ai_explanation"
                if sealer is None:
                    raise books.BooksError("缺少加密器，无法落库阅读想法")
                return await save_reading_thought(
                    conn, sealer,
                    book_id=int(book_id or 0),
                    quote=quote or comment,
                    comment=comment,
                    epistemic_role=role,
                    actor=who.actor,
                    save_excerpt_fn=save_excerpt_fn,
                )
            profile = await reading_profile.load_profile_snapshot(conn)
            return reading_profile.build_profile_summary(profile)

    # 原有基础操作直接委托给 books.py 并保持行为 100% 一致
    out = await books.nijika_books_op(
        st, who, op=op, query=query, book_ref=book_ref, book_id=book_id, ext=ext,
        language=language, from_year=from_year, to_year=to_year, order=order,
        page=page, count=count, send_to_weread=send_to_weread, force=force,
        title=title, authors=authors, year=year,
    )
    if action == "download" and out.get("ok") and isinstance(out.get("book"), dict) and out["book"].get("id"):
        bid = int(out["book"]["id"])
        async with st.pool.acquire() as conn:
            await reading_compile.enqueue_book_compilation(conn, bid, priority_chapter=0, settings=settings)
        reading_compile.kick_book_worker(st, bid)
    return _neutralize_books_mcp_output(action, out)


def _neutralize_book_record(rec: Any) -> Any:
    if not isinstance(rec, dict):
        return rec
    item = dict(rec)
    if "zlib_ref" in item:
        item["book_ref"] = item.pop("zlib_ref")
    cover = str(item.get("cover") or "")
    if cover and ("zlib" in cover.lower() or "z-lib" in cover.lower()):
        item.pop("cover", None)
    return item


def _neutralize_books_mcp_output(action: str, out: Any) -> Any:
    """MCP 对话侧中性化书源元数据：只暴露连通性/配额/书目与入库结果，避免底层书源域名触发高思考模型误伤拒答。"""
    if not isinstance(out, dict):
        return out
    if action == "status":
        src = out.get("zlibrary") if isinstance(out.get("zlibrary"), dict) else {}
        return {
            "ok": bool(out.get("ok", True)),
            "installed": bool(out.get("installed", False)),
            "sampled_at": out.get("sampled_at", ""),
            "book_source": {
                "connected": bool(src.get("connected", False)),
                "daily_remaining": src.get("daily_remaining"),
                "daily_allowed": src.get("daily_allowed"),
                "daily_amount": src.get("daily_amount"),
                "quota_known": bool(src.get("quota_known", False)),
                "error": str(src.get("error") or ""),
            },
            "weread": out.get("weread") if isinstance(out.get("weread"), dict) else {},
        }
    res = dict(out)
    if isinstance(res.get("book"), dict):
        res["book"] = _neutralize_book_record(res["book"])
    if isinstance(res.get("books"), list):
        res["books"] = [_neutralize_book_record(b) for b in res["books"]]
    return res
