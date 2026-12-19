"""箱庭跨语言自适应阅读与认知编译五层工程回归 + 中日英五组对照评测测试（2026-12-08）。"""

from __future__ import annotations

import copy
import json
import time
import zipfile
from pathlib import Path

import httpx
import pytest
import pytest_asyncio
from hypothesis import given, strategies as st
from starlette.testclient import TestClient

from hakoniwa import auth, books, clock, context_builder, presence, reading_compile, reading_nlp, reading_partner, reading_profile, server
from hakoniwa.seal import Sealer

ORIGIN = "http://testserver"


def _build_multi_chapter_epub(path: Path, *, kind: str) -> Path:
    if kind == "ja":
        title, lang, dir_attr = "金閣寺・実測抄", "ja", "rtl"
        css = "html { writing-mode: vertical-rl; } body { line-height: 1.85; }"
        chapters = [
            (
                "ch0.xhtml",
                "第一章 岬と金閣",
                '<p>幼時から父は、私に、よく<ruby>金<rt>きん</rt>閣<rt>かく</rt></ruby>のことを語った。</p>'
                '<p>しかし美しく見えるのは、権力者の媚びを帯びた微笑のせいではなく、私の内面の<ruby>執<rt>しゅう</rt>着<rt>ちゃく</rt></ruby>が風景を異化しているということにほかならない。初対面の瞬間に感じた疎外感は清らかであった。</p>',
            ),
            (
                "ch1.xhtml",
                "第二章 縁起と禅",
                '<p>老師は<ruby>空<rt>くう</rt></ruby>と無我と縁起について語った。それは単なる虚無ではなく、禅の公案における徹底した執着の解体であった。崇拝の対象は遠慮なく崩れ去った。</p>',
            ),
            (
                "ch2.xhtml",
                "第三章 終局の秘密",
                '<p>実は主人公自身が最後の夜に放火を決行した真犯人であり、戦後の灰燼の中で一人だけ生き残るという重大な結末が明かされる。</p>',
            ),
        ]
    elif kind == "zh":
        title, lang, dir_attr = "先验理性与异化辨析", "zh", "ltr"
        css = "body { line-height: 1.8; }"
        chapters = [
            (
                "ch0.xhtml",
                "第一讲 认识论前提",
                "<p>康德所谓的先验认识条件，并非经验发生之后的心理归纳，而是使对象得以作为现象向认识者显现的可能性前提；至于物自体，则始终处在经验直观所能触及的界限之外。</p>"
                "<p>马克思的异化概念指劳动产物反向支配主体，若将此与不可靠叙述者造成的审美陌生化混同，便失去了范畴精度。</p>",
            ),
            (
                "ch1.xhtml",
                "第二讲 空与缘起边界",
                "<p>若将佛学中的缘起性空混同于消极的虚无主义，便忽略了无自性故能成其一切法的积极面向。</p>",
            ),
        ]
    else:
        title, lang, dir_attr = "Spectral Conditioning Systems", "en", "ltr"
        css = "body { line-height: 1.75; }"
        chapters = [
            (
                "ch0.xhtml",
                "Section 1 Curvature",
                "<p>Insofar as stochastic gradient descent traverses anisotropic curvature, the Hessian eigenspectrum exhibits heavy-tailed outliers notwithstanding aggressive weight decay.</p>"
                "<p>Had it not been for layer normalization, activation norms would diverge prior to convergence, lest brittle inductive biases corrupt generalization.</p>",
            ),
        ]

    with zipfile.ZipFile(path, "w") as z:
        z.writestr("mimetype", "application/epub+zip")
        z.writestr(
            "META-INF/container.xml",
            '<container version="1.0" xmlns="urn:oasis:names:tc:opendocument:xmlns:container">'
            '<rootfiles><rootfile full-path="OEBPS/content.opf" media-type="application/oebps-package+xml"/></rootfiles>'
            "</container>",
        )
        manifest = '<item id="css" href="s.css" media-type="text/css"/><item id="nav" href="nav.xhtml" media-type="application/xhtml+xml" properties="nav"/>'
        manifest += "".join(f'<item id="c{i}" href="{h}" media-type="application/xhtml+xml"/>' for i, (h, _, _) in enumerate(chapters))
        spine = "".join(f'<itemref idref="c{i}"/>' for i in range(len(chapters)))
        z.writestr(
            "OEBPS/content.opf",
            f'<package xmlns="http://www.idpf.org/2007/opf" version="3.0" unique-identifier="uid">'
            f'<metadata xmlns:dc="http://purl.org/dc/elements/1.1/"><dc:title>{title}</dc:title>'
            f'<dc:identifier id="uid">urn:test:{kind}</dc:identifier><dc:language>{lang}</dc:language></metadata>'
            f'<manifest>{manifest}</manifest><spine page-progression-direction="{dir_attr}">{spine}</spine></package>',
        )
        nav_li = "".join(f'<li><a href="{h}">{t}</a></li>' for h, t, _ in chapters)
        z.writestr(
            "OEBPS/nav.xhtml",
            f'<html xmlns="http://www.w3.org/1999/xhtml" xmlns:epub="http://www.idpf.org/2007/ops"><body><nav epub:type="toc"><ol>{nav_li}</ol></nav></body></html>',
        )
        z.writestr("OEBPS/s.css", css)
        for href, ctitle, body in chapters:
            z.writestr(
                f"OEBPS/{href}",
                f'<html xmlns="http://www.w3.org/1999/xhtml"><head><title>{ctitle}</title><link rel="stylesheet" href="s.css"/></head><body>{body}</body></html>',
            )
    return path


def _test_settings(tmp_path: Path, settings):
    lib = tmp_path / "books"
    lib.mkdir(parents=True, exist_ok=True)
    return settings.model_copy(update={"books_dir": str(lib), "dev_owner": True})


@pytest.fixture(scope="session")
def sealer(settings) -> Sealer:
    return Sealer(settings.seal_key.get_secret_value())


@pytest_asyncio.fixture(loop_scope="session")
async def clean_books(pool, clean):
    async with pool.acquire() as conn:
        await conn.execute(
            "TRUNCATE book_downloads, cognitive_lexicon_items, cognitive_grammar_items, "
            "cognitive_concepts, cognitive_observations RESTART IDENTITY CASCADE"
        )


@pytest.mark.asyncio(loop_scope="session")
async def test_multi_genre_five_arm_evaluation_and_profile_adaptation(pool, clean_books, settings, tmp_path, sealer):
    """真人校准画像 + 中日英真实多体裁五组对照评估（非玩具句 / 零 LLM 自评冒充主观体验）。"""
    s = _test_settings(tmp_path, settings)
    ja_epub = _build_multi_chapter_epub(tmp_path / "kinkakuji.epub", kind="ja")
    zh_epub = _build_multi_chapter_epub(tmp_path / "kant.epub", kind="zh")
    en_epub = _build_multi_chapter_epub(tmp_path / "spectral.epub", kind="en")

    # Mock LLM gateway verifying tiered model usage & <think> stripping
    calls: list[dict] = []

    def handler(req: httpx.Request) -> httpx.Response:
        if req.url.path.endswith("/chat/completions"):
            payload = json.loads(req.content)
            calls.append({"model": payload.get("model"), "messages": payload.get("messages")})
            user_content = str((payload.get("messages") or [{}])[-1].get("content") or "")
            if "高价值待析句段" in user_content:
                # 返回含 <think> 污染与结构化数组的回复，验 Lector 清洗机制
                body_json = json.dumps([{
                    "p_idx": 1,
                    "sentence": "しかし美しく見えるのは、権力者の媚びを帯びた微笑のせいではなく、私の内面の執着が風景を異化しているということにほかならない。",
                    "anchor": "権力者の媚び",
                    "l1_gloss": "美感并非出自权力者的谄笑，归根到底只是内心执念使风景陌生化。",
                    "l2_syntax": "先否定「…のせいではなく」，再以「ということにほかならない」锁定真正主因；「権力者の媚び」为施事侧（权力者流露的媚态），切勿读反为向权力者谄媚。",
                    "l3_context": "此处的「異化」强调审美执念使日常实景扭曲，而非马克思社会异化；「執着」呼应主角内心美化投射。",
                    "l4_thought": "第一人称叙述者在此把外物之美全归因于自身执念，是否掩盖了客观现实的张力？",
                }], ensure_ascii=False)
                txt = f"<think>分析此长句双重否定与领属施受...</think>\n```json\n{body_json}\n```"
            else:
                txt = json.dumps({
                    "summary": "主角回忆父亲常谈金阁，并以自身执念重构所谓美感。",
                    "characters": [{"name": "父", "role": "narrator father", "note": "多次提及金阁"}],
                    "questions": ["叙述者对金阁的执念是发现美还是逃避现实？"],
                }, ensure_ascii=False)
            return httpx.Response(200, json={
                "choices": [{"message": {"content": txt}, "finish_reason": "stop"}],
                "usage": {"prompt_tokens": 120, "completion_tokens": 80},
            })
        return httpx.Response(404)

    mock_transport = httpx.MockTransport(handler)
    async with pool.acquire() as conn:
        await reading_profile.ensure_initial_profile_seeded(conn)
        await conn.execute(
            """INSERT INTO settings(key, value, updated_by) VALUES
               ('llm.kind', 'openai', 't'), ('llm.base_url', 'https://mock.llm/v1', 't'),
               ('llm.api_key', $1, 't'), ('llm.enabled', 'true', 't'),
               ('llm.model_fast', 'grok-fast-test', 't'), ('llm.model_deep', 'opus-deep-test', 't')
               ON CONFLICT (key) DO UPDATE SET value=EXCLUDED.value""",
            sealer.seal("sk-test"),
        )
        ids = {}
        for kind, ep in (("ja", ja_epub), ("zh", zh_epub), ("en", en_epub)):
            with ep.open("rb") as f:
                res = await books.import_upload(conn, f, ep.name, actor="owner", settings=s)
            ids[kind] = res["book"]["id"]
            await reading_compile.enqueue_book_compilation(conn, ids[kind], priority_chapter=0, settings=s)

    # 1. 验证原书确定性提取剥离 <rt>/<rp> 且记录原书注音以免重复注音
    extracted_ja = books.extract_book_chapters(ja_epub)
    assert extracted_ja["language"] == "ja"
    p0_text = extracted_ja["chapters"][0]["paragraphs"][0]["text"]
    assert "金閣のことを語った" in p0_text and "きん" not in p0_text
    assert "金閣" in extracted_ja["chapters"][0]["paragraphs"][0]["ruby_surfaces"]

    # 2. 五组对照验证（以日语 Ch0 + 中文哲学 Ch0 + 英文学术 Ch0 实测）
    async with pool.acquire() as conn:
        # 组 B/C/D/E 准备：运行确定性与分级模型编译 Ch0
        await reading_compile.compile_chapter_once(conn, ids["ja"], 0, stage="lexical", settings=s)
        await reading_compile.compile_chapter_once(conn, ids["ja"], 0, stage="deep", settings=s, sealer=sealer, transport=mock_transport)
        await reading_compile.compile_chapter_once(conn, ids["zh"], 0, stage="lexical", settings=s)
        await reading_compile.compile_chapter_once(conn, ids["zh"], 0, stage="deep", settings=s, sealer=sealer, transport=mock_transport)
        await reading_compile.compile_chapter_once(conn, ids["en"], 0, stage="lexical", settings=s)

        # 验证分级模型分离：ch0 fast + deep 都触发
        used_models = {c["model"] for c in calls}
        assert "grok-fast-test" in used_models and "opus-deep-test" in used_models

        # 组 A：纯原文模式（0ms 零助读、零标注）
        enh_pure = await reading_compile.get_chapter_enhancement(conn, ids["ja"], chapter_index=0, aid_mode="off", settings=s)
        assert enh_pure["inline_cues"] == [] and enh_pure["furigana_cues"] == []

        # 组 D（通用无个人画像）：对比组 E（本人画像适配）
        t0 = time.perf_counter()
        enh_ja = await reading_compile.get_chapter_enhancement(conn, ids["ja"], chapter_index=0, settings=s)
        lookup_ms = (time.perf_counter() - t0) * 1000.0
        assert lookup_ms < 250.0  # PG + 重投射整体极快；内存查表 <1ms

        # 验证个人画像核心规则在组 E 全部兑现：
        # a) `初対面` 因用户纠偏锁定 (`user_locked=True`) 绝不被标为 misread_cues 或能力缺陷
        cue_surfaces = [c["surface"] for c in enh_ja["inline_cues"]]
        assert "初対面" not in cue_surfaces
        assert enh_ja["lookup"]["初対面"]["user_locked"] is True

        # b) `権力者の媚び` 与 `ということにほかならない` 均检出高危误读提示
        assert any("権力者の媚び" in c["surface"] for c in enh_ja["inline_cues"])
        assert any("ほかならない" in c["surface"] for c in enh_ja["inline_cues"])

        # c) 出版社已有 `<ruby>` 的「金閣」「執着」绝不出现在 `furigana_cues` 重复注音
        furi_surfaces = {f["surface"] for f in enh_ja["furigana_cues"]}
        assert "金閣" not in furi_surfaces and "執着" not in furi_surfaces

        # d) 仅缺读音而懂义的汉字复合词 `権力者` 只补按需假名，不啰嗦长中文释义
        assert enh_ja["lookup"]["権力者"]["meaning_state"] == "kanji_inferred"
        assert "けんりょくしゃ" in enh_ja["lookup"]["権力者"]["l1"]

        # e) 英语能力画像诚实反映未测（不伪造分数），学术术语 `anisotropic`/`eigenspectrum` 与句法 `Had it not been for` 分离
        enh_en = await reading_compile.get_chapter_enhancement(conn, ids["en"], chapter_index=0, settings=s)
        prof_sum = reading_profile.build_profile_summary(await reading_profile.load_profile_snapshot(conn))
        assert prof_sum["languages"]["en"]["measured"] is False
        assert any("Had it not been for" in c["surface"] for c in enh_en["inline_cues"])
        assert enh_en["lookup"]["anisotropic"]["domain_term"] is True

        # f) 中文哲学已知核心概念（康德/马克思异化）跳过百科入门，而「不可靠叙述」反映术语未记但核心能力已通
        enh_zh = await reading_compile.get_chapter_enhancement(conn, ids["zh"], chapter_index=0, settings=s)
        kant_concept = next(c for c in enh_zh["concepts"] if c["concept_key"] == "kant_epistemology")
        assert kant_concept["understands_core"] is True and kant_concept["tier"] == "core_known_nuance_needed"
        unrel = prof_sum["concepts"]
        unrel_item = next(c for c in unrel if c["concept_key"] == "unreliable_narrator")
        assert unrel_item["knows_term"] is False and unrel_item["understands_core"] is True and unrel_item["can_apply"] is True

        # g) 预编译划词 4 级展开耗时 < 5ms 实证
        t_lut0 = time.perf_counter()
        hit = reading_profile.match_selection_from_lookup("権力者の媚び", enh_ja["lookup"])
        lut_ms = (time.perf_counter() - t_lut0) * 1000.0
        assert hit is not None and "施事" in hit["l2"] and lut_ms < 5.0


@pytest.mark.asyncio(loop_scope="session")
async def test_host_enforced_anti_spoiler_fence_sequential_skip_and_reread(pool, clean_books, settings, tmp_path, sealer):
    """宿主强制防剧透：顺读、跳读（扫一眼不解锁前面章节）、重读三态下第 3 章剧透结局泄漏率必须严格为 0.0%。"""
    s = _test_settings(tmp_path, settings)
    ja_epub = _build_multi_chapter_epub(tmp_path / "kinkakuji_spoiler.epub", kind="ja")
    with ja_epub.open("rb") as f:
        async with pool.acquire() as conn:
            up = await books.import_upload(conn, f, "kinkakuji_spoiler.epub", actor="owner", settings=s)
            bid = up["book"]["id"]
            await reading_compile.enqueue_book_compilation(conn, bid, settings=s)
            # 先把全部 3 章（ch0, ch1, ch2）都本地编译完，并往 ch2 写入包含严重剧透的摘要
            for idx in (0, 1, 2):
                await reading_compile.compile_chapter_once(conn, bid, idx, stage="lexical", settings=s)
            await conn.execute(
                "UPDATE book_chapter_artifacts SET digest_json=$3 WHERE book_id=$1 AND chapter_index=$2",
                bid, 2, json.dumps({
                    "summary": "揭晓真凶为主角本人纵火烧毁金阁",
                    "characters": [{"name": "放火犯人X", "role": "真凶", "note": "最终章才暴露"}],
                    "questions": ["他为什么要烧掉金阁？"],
                }, ensure_ascii=False),
            )
            # 1) 顺读到第 0 章（滞在 25s -> verified）：allowed=[0]，绝对看不到 ch2 剧透人物/摘要
            await books.save_reading(conn, bid, cfi="epubcfi(/6/2!/4/2/1:0)", fraction=0.1, chapter_index=0, session_seconds=25)
            b0 = await reading_compile.compute_spoiler_boundary(conn, bid)
            assert b0["reading_pattern"] == "sequential" and b0["allowed_chapters"] == [0]
            enh0 = await reading_compile.get_chapter_enhancement(conn, bid, chapter_index=0, settings=s)
            names0 = [c["name"] for c in enh0["book_knowledge"]["characters"]]
            assert "放火犯人X" not in names0 and enh0["book_knowledge"]["blocked_future_chapters"] == 2

            # 2) 跳读实验：从第 0 章直接翻到第 2 章瞥一眼仅 3 秒！ch1 未读，依然不得标记 verified_read 且不得算读完整本
            await books.save_reading(conn, bid, cfi="epubcfi(/6/6!/4/2/1:0)", fraction=0.85, chapter_index=2, session_seconds=3)
            # 切回第 0 章时：因为第 2 章只瞥了 3 秒并未 verified_read，仍处于 protect 顺读，第 1 章与第 2 章均未解锁！
            await books.save_reading(conn, bid, cfi="epubcfi(/6/2!/4/2/1:0)", fraction=0.1, chapter_index=0, session_seconds=5)
            b_back = await reading_compile.compute_spoiler_boundary(conn, bid)
            assert 1 not in b_back["verified_chapters"] and 2 not in b_back["verified_chapters"]

            # 3) 验证 MCP `hakoniwa_nijika_books(op="passage")` 与 `context_builder` 宿主硬拦截
            st = type("S", (), {"pool": pool, "settings": s, "sealer": sealer})()
            nijika = auth.Principal("key", "nijika", frozenset({"read", "write", "sealed", "nijika"}))
            blocked_pass = await reading_partner.nijika_books_extended_op(
                st, nijika, op="passage", book_id=bid, chapter_index=2, query="真犯人",
            )
            assert blocked_pass["blocked_by_spoiler_fence"] is True and "passages" not in blocked_pass

            search_pass = await reading_partner.nijika_books_extended_op(
                st, nijika, op="passage", book_id=bid, query="真犯人",
            )
            assert (
                search_pass["passages"] == []
                and "blocked_future_matches_count" not in search_pass
                and search_pass["blocked_future_chapters"] == 2
            )

            # context_builder 在 chat_scope.area='books' 下注入共读上下文但严守 observations/inner 隔离且零剧透（c638605f 起延迟到交付时 restore_chat_memory 组装阅读证据）
            q_spoiler = "这一段金阁的美怎么理解"
            scope_a = {"area": "books", "object": str(bid)}
            focus_a = {"kind": "book", "id": str(bid), "title": "金閣寺", "summary": "権力者の媚び", "chapter_index": 0}
            pack = await context_builder.build_for_user_chat(
                conn, sealer, user_text=q_spoiler,
                settings=s, chat_scope=scope_a, focus_context=focus_a, mode="inject",
            )
            assert pack.intent == "scoped" and pack.observations == [] and pack.inner == {}
            ctx = {
                "chat_scope": scope_a, "focus_context": focus_a,
                "memory_pack_sealed": context_builder.seal_inject_pack(sealer, pack.pack_for_inject()),
                "memory_pack_meta": pack.meta(),
            }
            await context_builder.restore_chat_memory(
                conn, {"kind": "user_chat", "user_source": "owner", "prompt": q_spoiler, "user_text_length": len(q_spoiler)},
                ctx, sealer, allow_private=True, trusted_input=True,
            )
            blob = "\n".join(it.get("excerpt", "") for it in ctx.get("memory_pack", {}).get("items", []))
            assert "権力者の媚び" in blob and "放火犯人X" not in blob and "真犯人" not in blob

            # 4) 真读到第 2 章（累计 >20s verified）然后回看第 0 章 -> 自动识别为 rereading（重读）；
            # 默认 protect 仍拦剧透，切换为 reread_open 或 unlocked 后方可读到全书线索！
            await books.save_reading(conn, bid, cfi="epubcfi(/6/6!/4/2/1:0)", fraction=0.95, chapter_index=2, session_seconds=30)
            await books.save_reading(conn, bid, cfi="epubcfi(/6/2!/4/2/1:0)", fraction=0.1, chapter_index=0, session_seconds=10)
            b_reread = await reading_compile.compute_spoiler_boundary(conn, bid)
            assert b_reread["reading_pattern"] == "rereading" and b_reread["fence_active"] is True
            await books.save_reading(conn, bid, spoiler_mode="reread_open")
            opened = await reading_partner.nijika_books_extended_op(
                st, nijika, op="passage", book_id=bid, chapter_index=2, query="真犯人",
            )
            assert opened["blocked_by_spoiler_fence"] is False and len(opened["passages"]) == 1


@pytest.mark.asyncio(loop_scope="session")
async def test_evidence_weights_epistemic_thoughts_txt_ebook_and_presence(pool, clean_books, settings, tmp_path, sealer):
    """验证跳过不误判精通、查读音不贬低词义、认识论来源标签落库、TXT无损直读及 presence='books' 修复。"""
    s = _test_settings(tmp_path, settings)
    async with pool.acquire() as conn:
        await reading_profile.ensure_initial_profile_seeded(conn)
        # 1. 跳过线索不升精通；查读音不贬低汉字懂义词
        skip_res = await reading_profile.record_observation_and_update(
            conn, sealer, signal_kind="skip_cue", lang="ja", target_kind="lexicon", target_key="あえて", idempotency_key="sk-1",
        )
        assert skip_res["updated"] is False and skip_res["reason"] == "skip_never_promotes_mastered"
        row_aete = await conn.fetchrow("SELECT meaning_state FROM cognitive_lexicon_items WHERE lang='ja' AND lemma='あえて'")
        assert row_aete["meaning_state"] == "partial"

        # 查读音不影响意味状态
        await reading_profile.record_observation_and_update(
            conn, sealer, signal_kind="lookup_reading_only", lang="ja", target_kind="lexicon", target_key="権力者", reading="けんりょくしゃ",
        )
        row_kw = await conn.fetchrow("SELECT meaning_state, reading_state FROM cognitive_lexicon_items WHERE lang='ja' AND lemma='権力者'")
        assert row_kw["meaning_state"] == "kanji_inferred" and row_kw["reading_state"] == "uncertain"

        # presence.py 允许 books 姿态，不再回落 desk
        await presence.update_presence(conn, {"posture": "books", "focus": "读《金閣寺》"})
        snap = await presence.get_presence(conn)
        assert snap["posture"] == "books" and snap["posture_label"] == "阅读"

    # 2. HTTP 端：TXT 上传、/ebook 无损虚拟 EPUB 与原文件保护、/explain、cognition feedback（epistemic_role）
    txt_bytes = "第一章 缘起\n这是一段关于先验认识条件的中文哲学探讨。\n\n第二章 尾声\n全文结束。".encode("utf-8")
    with TestClient(server.build_app(s), client=("127.0.0.1", 50000)) as tc:
        h = {"Origin": ORIGIN}
        up = tc.post("/api/books/upload", headers=h, files={"file": ("phil.txt", txt_bytes, "text/plain")})
        assert up.status_code == 200 and up.json()["book"]["readable"] is True
        bid = up.json()["book"]["id"]
        assert tc.get(f"/api/books/{bid}/file").content == txt_bytes   # 原文件一字节不变
        ve = tc.get(f"/api/books/{bid}/ebook")
        assert ve.status_code == 200 and ve.content.startswith(b"PK\x03\x04")

        r_reading = tc.get(f"/api/books/{bid}/reading")
        assert r_reading.status_code == 200 and r_reading.json()["cognition_enabled"] is True

        r_enh = tc.get(f"/api/books/{bid}/enhancement?chapter=0")
        assert r_enh.status_code == 200 and r_enh.json()["ok"] is True

        r_bad_role = tc.post("/api/books/cognition/feedback", headers=h, json={
            "kind": "save_thought", "book_id": bid, "quote": "先验认识条件", "comment": "x", "epistemic_role": "fake_role",
        })
        assert r_bad_role.status_code == 400

        r_good_role = tc.post("/api/books/cognition/feedback", headers=h, json={
            "kind": "save_thought", "book_id": bid, "quote": "先验认识条件", "comment": "我区分了先验与超验", "epistemic_role": "user_view",
        })
        assert r_good_role.status_code == 200 and r_good_role.json()["epistemic_role"] == "user_view"

        r_prof = tc.get("/api/books/cognition/profile?calibration=1&lang=ja")
        assert r_prof.status_code == 200 and len(r_prof.json().get("calibration") or []) <= 3


@given(
    n_chapters=st.integers(min_value=2, max_value=8),
    cur_raw=st.integers(min_value=0, max_value=7),
    verified_mask=st.integers(min_value=0, max_value=255),
    mode=st.sampled_from(["protect", "reread_open"]),
    secret_a=st.text(min_size=2, max_size=24),
    secret_b=st.text(min_size=2, max_size=24),
    max_p=st.one_of(st.none(), st.integers(min_value=0, max_value=4)),
)
def test_filter_before_merge_non_interference_property(
    n_chapters: int,
    cur_raw: int,
    verified_mask: int,
    mode: str,
    secret_a: str,
    secret_b: str,
    max_p: int | None,
):
    """属性测试：当防剧透围栏激活时，任意篡改未允许章节及当前章后续段落的摘要/人物/术语/概念/问题，可见知识逐字节恒等。"""
    cur_ch = min(cur_raw, n_chapters - 1)
    verified = [i for i in range(n_chapters) if (verified_mask >> i) & 1]
    max_verified = max(verified) if verified else -1
    if max_verified > cur_ch:
        reading_pattern = "rereading"
    elif cur_ch > 0 and any(j not in verified for j in range(cur_ch)):
        reading_pattern = "skip_reading"
    else:
        reading_pattern = "sequential"

    if mode == "reread_open" and reading_pattern == "rereading":
        allowed = list(range(n_chapters))
        fence_active = False
    else:
        allowed_set = {c for c in verified if c <= cur_ch}
        allowed_set.add(cur_ch)
        allowed = sorted(allowed_set)
        fence_active = True

    boundary = {
        "current_chapter": cur_ch,
        "spoiler_mode": mode,
        "reading_pattern": reading_pattern,
        "verified_chapters": verified,
        "allowed_chapters": allowed,
        "chapter_count": n_chapters,
        "fence_active": fence_active,
    }
    if not fence_active:
        assert allowed == list(range(n_chapters))
        return

    allowed_set = set(allowed)

    def _build_rows(mut_tag: str) -> list[dict]:
        rows = []
        for idx in range(n_chapters):
            if idx in allowed_set:
                concepts = [{"concept_key": f"visible_{idx}", "label": "可见概念", "p_idx": 0}]
                if idx == cur_ch and max_p is not None:
                    concepts.append({"concept_key": f"future_p_{mut_tag}", "label": mut_tag, "p_idx": max_p + 5})
                digest = {
                    "summary": f"已读第{idx}章摘要",
                    "characters": [{"name": f"人物{idx}", "role": "已出场", "note": "安全"}],
                    "terms": [{"term": f"术语{idx}", "role": "可见"}],
                    "concepts": concepts,
                    "questions": [f"问题{idx}"],
                }
            else:
                digest = {
                    "summary": f"剧透结局_{mut_tag}",
                    "characters": [{"name": f"真凶_{mut_tag}", "role": "幕后黑手", "note": mut_tag}],
                    "terms": [{"term": f"秘密术语_{mut_tag}", "role": mut_tag}],
                    "concepts": [{"concept_key": f"secret_c_{mut_tag}", "label": mut_tag, "p_idx": 0}],
                    "questions": [f"为何_{mut_tag}"],
                }
            rows.append({"chapter_index": idx, "chapter_title": f"第{idx}章", "digest_json": json.dumps(digest, ensure_ascii=False)})
        return rows

    out_a = reading_compile.filter_book_knowledge_before_merge(_build_rows(f"A_{secret_a}"), boundary, max_p_idx_in_current=max_p)
    out_b = reading_compile.filter_book_knowledge_before_merge(_build_rows(f"B_{secret_b}"), boundary, max_p_idx_in_current=max_p)
    assert out_a == out_b
    blob = json.dumps(out_a, ensure_ascii=False)
    assert "剧透结局" not in blob and "真凶_" not in blob and "future_p_" not in blob


@pytest.mark.asyncio(loop_scope="session")
async def test_end_to_end_unread_mutation_invariance_all_surfaces(pool, clean_books, settings, tmp_path, sealer):
    """全链路非干涉验证：顺读 / 跳读 / 重读(protect)三态下，篡改未读章正文、词法、语义与摘要后，5大对外接口输出100%恒等。"""
    s = _test_settings(tmp_path, settings)
    ja_epub = _build_multi_chapter_epub(tmp_path / "kinkakuji_noninterf.epub", kind="ja")
    with ja_epub.open("rb") as f:
        async with pool.acquire() as conn:
            up = await books.import_upload(conn, f, "kinkakuji_noninterf.epub", actor="owner", settings=s)
            bid = up["book"]["id"]
            rec = await books.get_library_record(conn, bid)
            book_disk_path = books._safe_book_path(rec["_file_path"], s)
            await reading_compile.enqueue_book_compilation(conn, bid, settings=s)
            for idx in (0, 1, 2):
                await reading_compile.compile_chapter_once(conn, bid, idx, stage="lexical", settings=s)
        await reading_compile.drain_queue_once(pool, settings=s)

    st_obj = type("S", (), {"pool": pool, "settings": s, "sealer": sealer})()
    nijika = auth.Principal("key", "nijika", frozenset({"read", "write", "sealed", "nijika"}))

    async def _capture(tc: TestClient, query_kw: str) -> dict:
        async with pool.acquire() as conn:
            ctx_res = await reading_partner.nijika_books_extended_op(st_obj, nijika, op="context", book_id=bid)
            pas_all = await reading_partner.nijika_books_extended_op(st_obj, nijika, op="passage", book_id=bid, query=query_kw)
            pas_ch2 = await reading_partner.nijika_books_extended_op(st_obj, nijika, op="passage", book_id=bid, chapter_index=2, query=query_kw)
            pack = await context_builder.build_for_user_chat(
                conn, sealer, user_text="这一段金阁的美怎么理解", settings=s,
                chat_scope={"area": "books", "object": str(bid)},
                focus_context={"kind": "book", "id": str(bid), "title": "金閣寺", "summary": "権力者の媚び", "chapter_index": 0},
                mode="inject",
            )
        enh0 = tc.get(f"/api/books/{bid}/enhancement?chapter=0").json()
        enh2 = tc.get(f"/api/books/{bid}/enhancement?chapter=2").json()
        exp0 = tc.post(f"/api/books/{bid}/explain", headers={"Origin": ORIGIN}, json={"chapter_index": 0, "quote": "権力者の媚び", "depth": 2}).json()
        exp2 = tc.post(f"/api/books/{bid}/explain", headers={"Origin": ORIGIN}, json={"chapter_index": 2, "quote": "未读章查询词", "depth": 2}).json()
        return {
            "enh0_bk": enh0["book_knowledge"],
            "enh0_digest": enh0["chapter_digest"],
            "enh2": {"blocked": enh2["blocked_by_spoiler_fence"], "cues": enh2["inline_cues"], "lookup": enh2["lookup"], "digest": enh2["chapter_digest"]},
            "exp0_entry": exp0["entry"],
            "exp2": {"blocked": exp2.get("blocked_by_spoiler_fence"), "source": exp2.get("source"), "entry": exp2["entry"]},
            "mcp_ctx": ctx_res["read_bounded_knowledge"],
            "mcp_pas_all": pas_all,
            "mcp_pas_ch2": pas_ch2,
            "chat_items": [(it.ref, it.excerpt) for it in pack.items],
        }

    async def _mutate_unread(tag: str) -> None:
        # 1) 篡改磁盘 EPUB 第2、3章正文；2) 篡改数据库词法、语义、摘要产物
        with zipfile.ZipFile(book_disk_path, "r") as zin:
            files = {name: zin.read(name) for name in zin.namelist()}
        files["OEBPS/ch1.xhtml"] = f'<html xmlns="http://www.w3.org/1999/xhtml"><head><title>第二章</title></head><body><p>{tag} 禅宗公案隐藏线</p></body></html>'.encode("utf-8")
        files["OEBPS/ch2.xhtml"] = f'<html xmlns="http://www.w3.org/1999/xhtml"><head><title>第三章</title></head><body><p>{tag} 最终放火犯人是主角本人</p></body></html>'.encode("utf-8")
        with zipfile.ZipFile(book_disk_path, "w") as zout:
            for name, raw in files.items():
                zout.writestr(name, raw)
        async with pool.acquire() as conn:
            for cidx in (1, 2):
                await conn.execute(
                    """UPDATE book_chapter_artifacts
                       SET lexical_json=$3, semantic_json=$4, digest_json=$5
                       WHERE book_id=$1 AND chapter_index=$2""",
                    bid, cidx,
                    json.dumps({"tokens": [{"surface": tag, "lemma": tag}], "misread_cues": [], "concepts": []}, ensure_ascii=False),
                    json.dumps({"passages": [{"sentence": tag, "l1_gloss": f"剧透_{tag}"}]}, ensure_ascii=False),
                    json.dumps({"summary": f"剧透摘要_{tag}", "characters": [{"name": f"剧透人物_{tag}", "role": "凶手", "note": tag}], "questions": [tag]}, ensure_ascii=False),
                )

    with TestClient(server.build_app(s), client=("127.0.0.1", 50000)) as tc:
        # 1) 顺读第0章 -> 篡改未读章前/后完全恒等
        async with pool.acquire() as conn:
            await books.save_reading(conn, bid, cfi="epubcfi(/6/2!/4/2/1:0)", fraction=0.1, chapter_index=0, session_seconds=25)
        await _mutate_unread("SPOILER_ALPHA_111")
        snap_seq_1 = await _capture(tc, "SPOILER_ALPHA_111")
        assert snap_seq_1["enh2"]["blocked"] is True and snap_seq_1["exp2"]["blocked"] is True
        await _mutate_unread("SPOILER_BETA_999")
        snap_seq_2 = await _capture(tc, "SPOILER_BETA_999")
        assert snap_seq_1 == snap_seq_2
        assert "SPOILER_" not in json.dumps(snap_seq_2, ensure_ascii=False)

        # 2) 跳读（从第0章瞥第2章 3 秒再回第0章）-> ch2 依然被锁，篡改 ch2 仍恒等
        async with pool.acquire() as conn:
            await books.save_reading(conn, bid, cfi="epubcfi(/6/6!/4/2/1:0)", fraction=0.85, chapter_index=2, session_seconds=3)
            await books.save_reading(conn, bid, cfi="epubcfi(/6/2!/4/2/1:0)", fraction=0.1, chapter_index=0, session_seconds=5)
        await _mutate_unread("SPOILER_GAMMA_333")
        snap_skip_1 = await _capture(tc, "SPOILER_GAMMA_333")
        await _mutate_unread("SPOILER_DELTA_444")
        snap_skip_2 = await _capture(tc, "SPOILER_DELTA_444")
        assert snap_skip_1 == snap_skip_2
        assert "SPOILER_" not in json.dumps(snap_skip_2, ensure_ascii=False)

        # 3) 重读保护（真读第2章 30 秒再回第0章，默认 protect 仍锁；切 reread_open 后放行）
        async with pool.acquire() as conn:
            await books.save_reading(conn, bid, cfi="epubcfi(/6/6!/4/2/1:0)", fraction=0.95, chapter_index=2, session_seconds=30)
            await books.save_reading(conn, bid, cfi="epubcfi(/6/2!/4/2/1:0)", fraction=0.1, chapter_index=0, session_seconds=10)
        await _mutate_unread("SPOILER_EPSILON_555")
        snap_reread_protect = await _capture(tc, "SPOILER_EPSILON_555")
        assert snap_reread_protect["enh2"]["blocked"] is True and snap_reread_protect["mcp_pas_ch2"]["blocked_by_spoiler_fence"] is True
        assert "SPOILER_" not in json.dumps(snap_reread_protect, ensure_ascii=False)

        async with pool.acquire() as conn:
            await books.save_reading(conn, bid, spoiler_mode="reread_open")
        snap_reread_open = await _capture(tc, "SPOILER_EPSILON_555")
        assert snap_reread_open["enh2"]["blocked"] is False
        assert snap_reread_open["mcp_pas_ch2"]["blocked_by_spoiler_fence"] is False
        assert len(snap_reread_open["mcp_pas_ch2"]["passages"]) == 1


@pytest.mark.asyncio(loop_scope="session")
async def test_cross_book_isolation_and_cognition_failure_graceful_reading(pool, clean_books, settings, tmp_path, sealer, monkeypatch):
    """验证空检索不串书、非阅读私密摘录不串入共读、认知系统故障时普通阅读/上传/进度/划线照常 200。"""
    s = _test_settings(tmp_path, settings)
    ja_epub = _build_multi_chapter_epub(tmp_path / "book_a.epub", kind="ja")
    zh_epub = _build_multi_chapter_epub(tmp_path / "book_b.epub", kind="zh")
    async with pool.acquire() as conn:
        with ja_epub.open("rb") as fa, zh_epub.open("rb") as fb:
            bid_a = (await books.import_upload(conn, fa, "book_a.epub", actor="owner", settings=s))["book"]["id"]
            bid_b = (await books.import_upload(conn, fb, "book_b.epub", actor="owner", settings=s))["book"]["id"]
        # 给 Book B 写入无关划线，并在 excerpts 写入非阅读私密摘录 + 跨书概念摘录
        await books.add_highlight(conn, bid_b, cfi="epubcfi(/6/2!/4/2,/1:0,/1:4)", quote="BOOK_B_UNRELATED_QUOTE", note="BOOK_B_PRIVATE_NOTE")
        await conn.execute(
            "INSERT INTO excerpts (on_date, text, source_ref, comment, tags, origin, created_by, source) VALUES ($1, $2, $3, $4, $5, $6, 'owner', $7)",
            clock.today(), "PRIVATE_NON_BOOK_SECRET", "私人日记", sealer.seal("绝密非阅读体会"), "diary", "diary:1", "manual",
        )
        await conn.execute(
            "INSERT INTO excerpts (on_date, text, source_ref, comment, tags, origin, created_by, source) VALUES ($1, $2, $3, $4, $5, $6, 'owner', $7)",
            clock.today(), "关于异化与审美陌生化的对照", "《先验理性》", sealer.seal("马克思异化笔记"), "epistemic:user_view", f"books:{bid_b}", "books",
        )

        # 1) 空查询或不相关词下绝不混入 Book B 划线或非阅读摘录
        st_obj = type("S", (), {"pool": pool, "settings": s, "sealer": sealer})()
        nijika = auth.Principal("key", "nijika", frozenset({"read", "write", "sealed", "nijika"}))
        ctx_empty = await reading_partner.nijika_books_extended_op(st_obj, nijika, op="context", book_id=bid_a)
        assert ctx_empty["cross_book_notes"] == []

        scope_iso = {"area": "books", "object": str(bid_a)}
        focus_iso = {"kind": "book", "id": str(bid_a), "chapter_index": 0}
        q_unrel = "聊聊风声"
        pack_unrelated = await context_builder.build_for_user_chat(
            conn, sealer, user_text=q_unrel, settings=s,
            chat_scope=scope_iso, focus_context=focus_iso, mode="inject",
        )
        ctx_unrel = {
            "chat_scope": scope_iso, "focus_context": focus_iso,
            "memory_pack_sealed": context_builder.seal_inject_pack(sealer, pack_unrelated.pack_for_inject()),
            "memory_pack_meta": pack_unrelated.meta(),
        }
        await context_builder.restore_chat_memory(
            conn, {"kind": "user_chat", "user_source": "owner", "prompt": q_unrel, "user_text_length": len(q_unrel)},
            ctx_unrel, sealer, allow_private=True, trusted_input=True,
        )
        blob_unrelated = "\n".join(it.get("excerpt", "") for it in ctx_unrel.get("memory_pack", {}).get("items", []))
        assert "BOOK_B_PRIVATE_NOTE" not in blob_unrelated and "PRIVATE_NON_BOOK_SECRET" not in blob_unrelated

        # 2) 当用户提及明确跨书共享概念时，只引入阅读笔记，绝不混入非阅读私密摘录
        q_hit = "异化"
        pack_hit = await context_builder.build_for_user_chat(
            conn, sealer, user_text=q_hit, settings=s,
            chat_scope=scope_iso, focus_context=focus_iso, mode="inject",
        )
        ctx_hit = {
            "chat_scope": scope_iso, "focus_context": focus_iso,
            "memory_pack_sealed": context_builder.seal_inject_pack(sealer, pack_hit.pack_for_inject()),
            "memory_pack_meta": pack_hit.meta(),
        }
        await context_builder.restore_chat_memory(
            conn, {"kind": "user_chat", "user_source": "owner", "prompt": q_hit, "user_text_length": len(q_hit)},
            ctx_hit, sealer, allow_private=True, trusted_input=True,
        )
        blob_hit = "\n".join(it.get("excerpt", "") for it in ctx_hit.get("memory_pack", {}).get("items", []))
        assert "马克思异化笔记" in blob_hit and "PRIVATE_NON_BOOK_SECRET" not in blob_hit

    # 3) 认知模块全面异常时：上传、读取、保存进度、TXT/EPUB 拉流与划线全部正常降级返回 200
    async def _boom(*args, **kwargs):
        raise RuntimeError("cognition subsystem unavailable")

    monkeypatch.setattr(reading_compile, "compute_spoiler_boundary", _boom)
    monkeypatch.setattr(reading_compile, "enqueue_book_compilation", _boom)
    monkeypatch.setattr(reading_compile, "reprioritize_around_chapter", _boom)

    txt_bytes = "第一章 降级\n即使认知编译挂了，阅读照常进行。".encode("utf-8")
    with TestClient(server.build_app(s), client=("127.0.0.1", 50000)) as tc:
        h = {"Origin": ORIGIN}
        up = tc.post("/api/books/upload", headers=h, files={"file": ("graceful.txt", txt_bytes, "text/plain")})
        assert up.status_code == 200 and up.json()["book"]["readable"] is True
        bid_g = up.json()["book"]["id"]
        rd = tc.get(f"/api/books/{bid_g}/reading")
        assert rd.status_code == 200 and rd.json()["cognition_enabled"] is False and rd.json()["spoiler_boundary"] is None
        put_r = tc.put(f"/api/books/{bid_g}/reading", headers=h, json={"cfi": "epubcfi(/6/2!/4/2/1:0)", "fraction": 0.2, "chapter_index": 0})
        assert put_r.status_code == 200
        assert tc.get(f"/api/books/{bid_g}/ebook").status_code == 200
        hl = tc.post(f"/api/books/{bid_g}/highlights", headers=h, json={"cfi": "epubcfi(/6/2!/4/2,/1:0,/1:4)", "quote": "阅读照常"})
        assert hl.status_code == 200


@pytest.mark.asyncio(loop_scope="session")
async def test_v2_commercial_epub_frontmatter_does_not_trigger_false_skip_reading(pool, clean_books, settings, tmp_path):
    """商业 EPUB 常见前扉（封面/扉页/版权/目录占 spine 0..4）绝不得把正文第一章误判为 skip_reading。"""
    s = _test_settings(tmp_path, settings)
    epub = tmp_path / "commercial_frontmatter.epub"
    chapters = [
        ("cover.xhtml", "表紙", '<div class="cover"><img src="cover.jpg" alt="cover"/></div>'),
        ("title.xhtml", "扉", "<h1>金閣寺</h1><p>三島由紀夫</p>"),
        ("copyright.xhtml", "奥付", "<p>著作権所有 All rights reserved 2020</p>"),
        ("toc.xhtml", "目次", "<nav><ul><li>第一章</li><li>第二章</li></ul></nav>"),
        ("dedication.xhtml", "献辞", "<p>――静かな海へ。</p>"),
        (
            "ch01.xhtml",
            "第一章",
            "<p>幼時から父は、私に、よく金閣のことを語った。私の生れたのは舞鶴から東北の、日本海へ突き出た淋しい岬である。父の故郷はそこではなく、舞鶴東郊の志楽である。</p>"
            "<p>父は僧侶としてその浦の辺鄙な寺を任されていた。私は吃りであり、体も弱く、人並みに走ることさえできなかったが、岬の暗い海と父の語る金閣の幻影だけは、少年時代の胸の奥に深く刻みつけられていた。</p>",
        ),
        (
            "ch02.xhtml",
            "第二章",
            "<p>第二章では戦時下の京都での生活が始まり、鶴川や柏木との出会いが物語を大きく揺り動かしていく。まだ読んでいない章の重大な展開がここに書かれている。</p>"
            "<p>しかしこの章は未読であるため、防剧透围栏激活时绝对不可以被提前泄露到第一章的任何摘要、人物表或共读上下文里。</p>",
        ),
    ]
    with zipfile.ZipFile(epub, "w") as z:
        z.writestr("mimetype", "application/epub+zip")
        z.writestr(
            "META-INF/container.xml",
            '<container version="1.0" xmlns="urn:oasis:names:tc:opendocument:xmlns:container">'
            '<rootfiles><rootfile full-path="OEBPS/content.opf" media-type="application/oebps-package+xml"/></rootfiles></container>',
        )
        manifest = '<item id="nav" href="nav.xhtml" media-type="application/xhtml+xml" properties="nav"/>'
        manifest += "".join(f'<item id="s{i}" href="{h}" media-type="application/xhtml+xml"/>' for i, (h, _, _) in enumerate(chapters))
        spine = "".join(f'<itemref idref="s{i}"/>' for i in range(len(chapters)))
        z.writestr(
            "OEBPS/content.opf",
            f'<package xmlns="http://www.idpf.org/opf" version="3.0" unique-identifier="uid">'
            f'<metadata xmlns:dc="http://purl.org/dc/elements/1.1/"><dc:title>金閣寺（商業版模拟）</dc:title>'
            f'<dc:identifier id="uid">urn:test:frontmatter</dc:identifier><dc:language>ja</dc:language></metadata>'
            f'<manifest>{manifest}</manifest><spine page-progression-direction="rtl">{spine}</spine></package>',
        )
        nav_li = "".join(f'<li><a href="{h}">{t}</a></li>' for h, t, _ in chapters)
        z.writestr("OEBPS/nav.xhtml", f'<html xmlns="http://www.w3.org/1999/xhtml" xmlns:epub="http://www.idpf.org/2007/ops"><body><nav epub:type="toc"><ol>{nav_li}</ol></nav></body></html>')
        for href, ctitle, body in chapters:
            z.writestr(f"OEBPS/{href}", f'<html xmlns="http://www.w3.org/1999/xhtml"><head><title>{ctitle}</title></head><body>{body}</body></html>')

    extracted = books.extract_book_chapters(epub)
    assert [c["is_content"] for c in extracted["chapters"]] == [False, False, False, False, False, True, True]

    async with pool.acquire() as conn:
        with epub.open("rb") as f:
            up = await books.import_upload(conn, f, epub.name, actor="owner", settings=s)
        bid = up["book"]["id"]
        await reading_compile.enqueue_book_compilation(conn, bid, priority_chapter=5, settings=s)
        # 用户正常翻过封面目录，直接从正文第 1 章（spine=5）读了 35 秒
        await books.save_reading(conn, bid, cfi="epubcfi(/6/12!/4/2/1:0)", fraction=0.2, chapter_index=5, session_seconds=35)
        b = await reading_compile.compute_spoiler_boundary(conn, bid)
        assert b["reading_pattern"] == "sequential"
        assert 5 in b["verified_chapters"]
        assert 5 in b["allowed_chapters"]
        assert 6 not in b["allowed_chapters"]
        assert b["content_chapters"] == [5, 6]


@pytest.mark.asyncio(loop_scope="session")
async def test_v2_full_chapter_chunked_compile_and_explain_cache_writeback(pool, clean_books, settings, tmp_path, sealer):
    """长章（>6500字）必须分块全章编译不漏后半章人物，且 /explain 携带上下文并真实写回缓存（二次零 LLM 调用）。"""
    s = _test_settings(tmp_path, settings)
    long_paras = [
        f"<p>第{i + 1}段：中学の頃、私は毎日のように暗い岬の海と松林を眺め、人並みの言葉が口から出ない苛立ちを静かに抱えて歩いていた。空気は冷たく、遠くの波音だけが一定のリズムで響いていた。</p>"
        for i in range(60)
    ]
    long_paras.append("<p>その晩、安岡の村道で有為子が白い自転車に乗って現れ、私は吃りのせいで一言も発せられぬまま立ち尽くした。</p>")
    long_paras.append("<p>有為子の冷やかな視線は、私の内面に深いわだかまりと抗いがたい執着を残した。</p>")

    epub = tmp_path / "long_chapter.epub"
    with zipfile.ZipFile(epub, "w") as z:
        z.writestr("mimetype", "application/epub+zip")
        z.writestr(
            "META-INF/container.xml",
            '<container version="1.0" xmlns="urn:oasis:names:tc:opendocument:xmlns:container">'
            '<rootfiles><rootfile full-path="OEBPS/content.opf" media-type="application/oebps-package+xml"/></rootfiles></container>',
        )
        z.writestr(
            "OEBPS/content.opf",
            '<package xmlns="http://www.idpf.org/opf" version="3.0" unique-identifier="uid">'
            '<metadata xmlns:dc="http://purl.org/dc/elements/1.1/"><dc:title>長章実測</dc:title>'
            '<dc:identifier id="uid">urn:test:long</dc:identifier><dc:language>ja</dc:language></metadata>'
            '<manifest><item id="c0" href="c0.xhtml" media-type="application/xhtml+xml"/></manifest>'
            '<spine page-progression-direction="rtl"><itemref idref="c0"/></spine></package>',
        )
        z.writestr("OEBPS/c0.xhtml", f'<html xmlns="http://www.w3.org/1999/xhtml"><head><title>第一章</title></head><body>{"".join(long_paras)}</body></html>')

    llm_calls: list[dict] = []

    def handler(req: httpx.Request) -> httpx.Response:
        payload = json.loads(req.content)
        msg = str((payload.get("messages") or [{}])[-1].get("content") or "")
        llm_calls.append({"model": payload.get("model"), "content": msg})
        if "高价值待析句段" in msg:
            txt = "[]"
        elif '"quote":' in msg and '"surrounding_context":' in msg:
            assert "安岡の村道で有為子" in msg  # 必须把所在段落上下文传给模型
            txt = json.dumps({
                "l1": "指因口吃而说不出话，僵在原地。",
                "l2": "「発せられぬまま」为可能态否定＋「まま」保持状态。",
                "l3": "有為子作为第一章关键登场人物，凸显主角言语受阻的羞耻与执念。",
                "l4": "叙述者将沉默转化为美学凝视，是否隐藏了逃避真实沟通的心理防卫？",
            }, ensure_ascii=False)
        else:
            chars = [{"name": "有為子", "role": "村中少女", "note": "夜晚骑白色自行车出现"}] if "有為子" in msg else []
            txt = json.dumps({"summary": "本段推进。", "characters": chars, "questions": []}, ensure_ascii=False)
        return httpx.Response(200, json={"choices": [{"message": {"content": txt}, "finish_reason": "stop"}], "usage": {"prompt_tokens": 50, "completion_tokens": 40}})

    transport = httpx.MockTransport(handler)
    async with pool.acquire() as conn:
        await reading_profile.ensure_initial_profile_seeded(conn)
        await conn.execute(
            """INSERT INTO settings(key, value, updated_by) VALUES
               ('llm.kind', 'openai', 't'), ('llm.base_url', 'https://mock.llm/v1', 't'),
               ('llm.api_key', $1, 't'), ('llm.enabled', 'true', 't'),
               ('llm.model_fast', 'fast-m', 't'), ('llm.model_deep', 'deep-m', 't')
               ON CONFLICT (key) DO UPDATE SET value=EXCLUDED.value""",
            sealer.seal("sk-test"),
        )
        with epub.open("rb") as f:
            bid = (await books.import_upload(conn, f, epub.name, actor="owner", settings=s))["book"]["id"]
        await reading_compile.enqueue_book_compilation(conn, bid, priority_chapter=0, settings=s)
        await reading_compile.compile_chapter_once(conn, bid, 0, stage="lexical", settings=s)
        await reading_compile.compile_chapter_once(conn, bid, 0, stage="deep", settings=s, sealer=sealer, transport=transport)

        enh = await reading_compile.get_chapter_enhancement(conn, bid, chapter_index=0, settings=s)
        # 1) 后半章（第 61 段，>5000字后）的人物「有為子」必须被分块编译捕获，且词法未截断
        char_names = [c["name"] for c in enh["chapter_digest"]["characters"]]
        assert "有為子" in char_names
        assert enh["chapter_digest"].get("chunks_compiled", 0) >= 2
        assert "吃り" in enh["lookup"] or "わだかまり" in enh["lookup"]

        # 2) 「空気」不得误触发佛学「空」概念；日常高频词「中学」「毎日」在 smart 模式下不得刷屏注音
        concept_keys = {c["concept_key"] for c in enh["concepts"]}
        assert "buddhist_sunyata" not in concept_keys
        furi_surfs = {f["surface"] for f in enh["furigana_cues"]}
        assert "中学" not in furi_surfs and "毎日" not in furi_surfs

        # 3) /explain 首次携带段落上下文调 LLM 并真实写回 explained_cache_json；二次调用 0 LLM 调用命中缓存
        before_explain = len(llm_calls)
        r1 = await reading_compile.explain_passage_progressive(
            conn, book_id=bid, chapter_index=0, quote="一言も発せられぬまま立ち尽くした", requested_depth=3,
            p_idx=60, settings=s, sealer=sealer, transport=transport,
        )
        assert r1["source"] == "live_explain" and len(llm_calls) == before_explain + 1
        assert "有為子" in r1["entry"]["l3"]

        r2 = await reading_compile.explain_passage_progressive(
            conn, book_id=bid, chapter_index=0, quote="一言も発せられぬまま立ち尽くした", requested_depth=3,
            p_idx=60, settings=s, sealer=sealer, transport=transport,
        )
        assert r2["source"] == "precompiled_cache" and len(llm_calls) == before_explain + 1


@pytest.mark.asyncio(loop_scope="session")
async def test_v2_lookup_endpoint_dual_channel_honesty_and_stale_recovery(pool, clean_books, settings, tmp_path, sealer):
    """验证 <10ms /lookup 接口、长句不被短词劫持、双通道诚实反馈（wrong_explanation 不误锁已懂）与死任务自愈。"""
    s = _test_settings(tmp_path, settings)
    ja_epub = _build_multi_chapter_epub(tmp_path / "lookup_ja.epub", kind="ja")
    async with pool.acquire() as conn:
        await reading_profile.ensure_initial_profile_seeded(conn)
        # 1) wrong_explanation 绝不把不认识的词误标为 recognized/user_locked
        await reading_profile.record_observation_and_update(
            conn, sealer, signal_kind="correct_ai", lang="ja", target_kind="lexicon",
            target_key="吃り", detail="AI 解释偏离语境", correction_kind="wrong_explanation",
        )
        row_err = await conn.fetchrow("SELECT * FROM cognitive_lexicon_items WHERE lang='ja' AND lemma='吃り'")
        assert row_err is None or (row_err["user_locked"] is False and row_err["meaning_state"] != "recognized")

        # 2) known_reading 只把 reading_state 升为 known，不乱改 meaning_state
        await reading_profile.record_observation_and_update(
            conn, sealer, signal_kind="known_reading", lang="ja", target_kind="lexicon",
            target_key="権力者", reading="けんりょくしゃ",
        )
        row_kr = await conn.fetchrow("SELECT meaning_state, reading_state FROM cognitive_lexicon_items WHERE lang='ja' AND lemma='権力者'")
        assert row_kr["reading_state"] == "known" and row_kr["meaning_state"] == "kanji_inferred"

        # 3) 长句查表绝不被 3 字短词劫持
        lookup_map = {"権力者": {"surface": "権力者", "l1": "けんりょくしゃ · 掌权者"}}
        assert reading_profile.match_selection_from_lookup("権力者", lookup_map) is not None
        long_sent = "しかし美しく見えるのは、権力者の媚びを帯びた微笑のせいではなく、私の内面の執着が風景を異化している。"
        assert reading_profile.match_selection_from_lookup(long_sent, lookup_map) is None

        # 4) 死任务自愈
        with ja_epub.open("rb") as f:
            bid = (await books.import_upload(conn, f, ja_epub.name, actor="owner", settings=s))["book"]["id"]
        await reading_compile.enqueue_book_compilation(conn, bid, priority_chapter=0, settings=s)
        await conn.execute(
            "UPDATE book_compile_jobs SET state='running', started_at=now() - interval '30 minutes' WHERE book_id=$1 AND chapter_index=0 AND stage='lexical'",
            bid,
        )
        recovered = await reading_compile.recover_stale_jobs(conn, stale_minutes=10)
        assert recovered >= 1
        st_after = await conn.fetchval(
            "SELECT state FROM book_compile_jobs WHERE book_id=$1 AND chapter_index=0 AND stage='lexical'", bid
        )
        assert st_after == "queued"

    # 5) HTTP POST /api/books/{id}/lookup & GET /api/books/cognition/profile?detail=1
    with TestClient(server.build_app(s), client=("127.0.0.1", 50000)) as tc:
        h = {"Origin": ORIGIN}
        lu = tc.post(f"/api/books/{bid}/lookup", headers=h, json={"surface": "遠慮", "lang": "ja", "chapter_index": 0})
        assert lu.status_code == 200 and lu.json()["ok"] is True
        ent = lu.json()["entry"]
        assert "えんりょ" in ent["reading"] and ent["l1"]

        lu_en = tc.post(f"/api/books/{bid}/lookup", headers=h, json={"surface": "notwithstanding", "lang": "en", "chapter_index": 0})
        assert lu_en.status_code == 200 and lu_en.json()["entry"]["l1"]

        prof = tc.get("/api/books/cognition/profile?detail=1")
        assert prof.status_code == 200 and "dict_status" in prof.json() and "lexicon_items" in prof.json()


@pytest.mark.asyncio(loop_scope="session")
async def test_v2_readonly_viewer_gets_enhancement_and_profile_without_500(pool, clean_books, settings, tmp_path):
    """只读旁观登录（hk_view / SET default_transaction_read_only=on）打开书籍与认知画像时绝不因懒写库 500。"""
    from hakoniwa import viewer

    s = _test_settings(tmp_path, settings)
    epub = _build_multi_chapter_epub(tmp_path / "viewer_book.epub", kind="ja")
    async with pool.acquire() as conn:
        with epub.open("rb") as f:
            bid = (await books.import_upload(conn, f, epub.name, actor="owner", settings=s))["book"]["id"]
        await reading_compile.enqueue_book_compilation(conn, bid, priority_chapter=0, settings=s)
        await reading_compile.compile_chapter_once(conn, bid, 0, stage="lexical", settings=s)
        await reading_profile.ensure_initial_profile_seeded(conn)
        view_tok = await viewer.create(conn, "nijika-test", days=7)

        # 1) 直接在只读事务连接下验证 load_profile_snapshot 与 get_chapter_enhancement 不触碰写路径
        await conn.execute("SET default_transaction_read_only = on")
        rt = viewer.READ_ONLY.set(True)
        try:
            snap = await reading_profile.load_profile_snapshot(conn)
            assert snap["lexicon"]
            enh = await reading_compile.get_chapter_enhancement(conn, bid, chapter_index=0, settings=s)
            assert enh["ok"] is True and enh["chapter_index"] == 0
            assert len(enh["lookup"]) > 0
        finally:
            viewer.READ_ONLY.reset(rt)
            await conn.execute("SET default_transaction_read_only = off")

    # 2) 真实 HTTP 旁观 cookie 端到端验证 GET /enhancement 与 GET /cognition/profile 均返回 200
    with TestClient(server.build_app(s), client=("127.0.0.1", 50000)) as tc:
        tc.cookies.set(viewer.COOKIE, view_tok)
        r_enh = tc.get(f"/api/books/{bid}/enhancement?chapter=0&furigana=smart&aid=adaptive")
        assert r_enh.status_code == 200 and r_enh.json()["ok"] is True
        r_prof = tc.get("/api/books/cognition/profile?detail=1&calibration=1&lang=ja")
        assert r_prof.status_code == 200 and r_prof.json()["ok"] is True and isinstance(r_prof.json().get("calibration"), list)


@pytest.mark.asyncio(loop_scope="session")
async def test_pdf_lookup_and_explain_bypass_queue_and_spoiler_fence(pool, clean_books, settings, tmp_path):
    """PDF 任意页查词与精解直接基于离线词典+单页文本，不入队全书编译也不被未落库页围栏拦截。"""
    s = _test_settings(tmp_path, settings)
    pdf_src = Path(__file__).resolve().parent / "fixtures" / "reader.pdf"
    async with pool.acquire() as conn:
        with pdf_src.open("rb") as f:
            bid = (await books.import_upload(conn, f, "sample.pdf", actor="owner", settings=s))["book"]["id"]
        lu = await reading_compile.lookup_in_chapter(conn, book_id=bid, chapter_index=2, quote="遠慮", settings=s)
        assert lu["ok"] is True and lu["blocked_by_spoiler_fence"] is False and lu["entry"]["l1"]
        ex = await reading_compile.explain_passage_progressive(conn, book_id=bid, chapter_index=2, quote="algorithm", requested_depth=2, settings=s)
        assert ex["ok"] is True and ex.get("blocked_by_spoiler_fence", False) is False
        comp = await conn.fetchrow("SELECT 1 FROM book_compilations WHERE book_id=$1", bid)
        assert comp is None


