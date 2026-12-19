"""录音原转写二段清洗：场景标签收口与剖析剧本标注。"""

from hakoniwa import transcript_clean as tc


def test_validate_fills_missing_turns_and_normalizes_scenes():
    turns = [{"idx": 0, "text": "今天开会"}, {"idx": 1, "text": "下一集更精彩"}, {"idx": 2, "text": "嗯"}]
    raw = {
        "usable_summary": "只有开会有用",
        "turns": [
            {"idx": 0, "scene": "conversation", "keep": True},
            {"turn_idx": 1, "scene": "MEDIA", "keep": False, "reason": "视频"},
            {"idx": 9, "scene": "bogus", "keep": True},
        ],
    }
    out = tc.validate_transcript_clean(raw, turns)
    assert out["source"] == "llm_clean"
    assert out["usable_summary"] == "只有开会有用"
    assert out["kept_count"] == 2  # 0 + 缺的 2 默认 keep
    assert out["dropped_count"] == 1
    by = {r["idx"]: r for r in out["turns"]}
    assert by[0]["scene"] == "conversation" and by[0]["keep"] is True
    assert by[1]["scene"] == "media" and by[1]["keep"] is False
    assert by[2]["scene"] == "unclear" and by[2]["keep"] is True


def test_default_keep_follows_scene_when_keep_omitted():
    turns = [{"idx": i, "text": "x"} for i in range(5)]
    raw = {
        "turns": [
            {"idx": 0, "scene": "bystander"},
            {"idx": 1, "scene": "voice_input"},
            {"idx": 2, "scene": "transit"},
            {"idx": 3, "scene": "self_note"},
            {"idx": 4, "scene": "self_chatter"},
        ]
    }
    out = tc.validate_transcript_clean(raw, turns)
    by = {r["idx"]: r["keep"] for r in out["turns"]}
    assert by == {0: False, 1: False, 2: False, 3: True, 4: False}


def test_script_lines_mark_dropped_for_analysis():
    turns = [
        {"idx": 0, "time_label": "10:01", "speaker_label": "我", "is_self": True, "text": "我们周三交",
         "clean_scene": "conversation", "clean_keep": True, "clean_label": "正事谈话"},
        {"idx": 1, "time_label": "10:02", "speaker_label": "旁白", "is_self": False, "text": "关注三连",
         "clean_scene": "media", "clean_keep": False, "clean_label": "视频旁音"},
    ]
    lines = tc.script_lines_for_analysis(turns)
    assert "正事谈话" in lines[0] and "周三交" in lines[0]
    assert "旁音·视频旁音·剖析时忽略" in lines[1]


def test_kept_turn_indices_none_without_clean():
    assert tc.kept_turn_indices(None) is None
    assert tc.kept_turn_indices({"source": "", "turns": []}) is None
    clean = tc.validate_transcript_clean(
        {"turns": [{"idx": 0, "scene": "media", "keep": False}, {"idx": 1, "scene": "conversation", "keep": True}]},
        [{"idx": 0, "text": "a"}, {"idx": 1, "text": "b"}],
    )
    assert tc.kept_turn_indices(clean) == {1}


def test_validate_accepts_segments_and_counts_unlabeled():
    turns = [{"idx": i, "text": "x"} for i in range(6)]
    raw = {"segments": [{"from": 0, "to": 2, "scene": "conversation"}, {"from": 3, "to": 4, "scene": "media", "reason": "视频"},
                        {"from": 40, "to": 50, "scene": "transit"}]}       # 越界的段不认
    out = tc.validate_transcript_clean(raw, turns)
    by = {r["idx"]: (r["scene"], r["keep"]) for r in out["turns"]}
    assert by == {0: ("conversation", True), 1: ("conversation", True), 2: ("conversation", True),
                  3: ("media", False), 4: ("media", False), 5: ("unclear", True)}
    assert out["unlabeled_count"] == 1 and out["version"] == tc.CLEAN_VERSION


# ---------- 整理稿与 V3 正式对话（原话不动，整理稿另存） ----------

def _cleaned(turns, dropped=()):
    return tc.validate_transcript_clean(
        {"turns": [{"idx": t["idx"], "scene": "media" if t["idx"] in dropped else "conversation"} for t in turns]}, turns)


def test_tidy_is_stored_beside_the_original_and_fillers_are_marked():
    turns = [
        {"idx": 0, "speaker_label": "我", "text": "主要是有一个带骨鸡肉他这个是就没有那个串烧和这个水炊"},
        {"idx": 1, "speaker_label": "张", "text": "嗯"},
        {"idx": 2, "speaker_label": "张", "text": "关注三连"},              # 清洗收起的旁音：不整理
        {"idx": 3, "speaker_label": "我", "text": "好。"},                  # 整理后和原话一样：不另存
    ]
    clean = _cleaned(turns, dropped={2})
    assert [t["idx"] for t in tc.tidy_candidates(turns, clean)] == [0, 1, 3]
    tc.apply_tidy(clean, turns, {0: "主要是有一个带骨鸡肉，他这个就没有串烧和水炊。", 1: "", 2: "关注、三连。", 3: "好。"}, model="m")
    by = {r["idx"]: r for r in clean["turns"]}
    assert by[0]["tidy"] == "主要是有一个带骨鸡肉，他这个就没有串烧和水炊。"
    assert by[1].get("filler") is True and "tidy" not in by[1]
    assert "tidy" not in by[2] and "tidy" not in by[3]
    assert tc.tidy_ready(clean) and clean["tidy"]["changed"] == 1 and clean["tidy"]["filler"] == 1 and clean["tidy"]["missed"] == 0
    # 原话不动：text 还是原话，整理稿另带一份给页面
    rows = tc.annotate_turns_for_analysis(turns, clean)
    assert rows[0]["text"] == turns[0]["text"] and rows[0]["clean_tidy"] == by[0]["tidy"] and rows[1]["clean_filler"] is True
    assert tc.tidy_by_idx(clean) == ({0: by[0]["tidy"]}, {1})
    assert "带骨鸡肉他这个是就没有" in tc.script_lines_for_analysis(rows)[0]      # 给剖析的剧本仍是原话，锚点才对得上


def test_tidy_accepts_cross_language_fixes_and_rejects_wild_expansion():
    long = "这个我感觉昨天都挺好的你来过我看见都旁边都挺好的是然后就要配单点单点他被后台我们后台在一块的"
    assert tc.accept_tidy(long, "这个我感觉昨天都挺好的，你来过，我看见旁边都挺好的。然后就要配单点。") is not None
    # W2-2：跨语种谐音改回英文/日文（重合度 0%）与去重口癖正常采纳，不再被 0.25/0.35 卡死
    assert tc.accept_tidy("克劳德考德和阿帕奇", "Claude Code 和 Apache") == ("Claude Code 和 Apache", False)
    assert tc.accept_tidy(long, "") is None                                    # 长句被清空仍拒绝
    # 物理底线：凭空扩写超过 3 倍 + 20 仍拒绝
    assert tc.accept_tidy("过敏了", "我今天早上起来发现腿上过敏了，特别痒，可能是吃了什么东西，而且昨天晚上我也没睡好，明天得去医院挂个皮肤科看看才行，顺便买点药膏。") is None
    assert tc.accept_tidy("嗯嗯", "") == ("", True)
    assert tc.accept_tidy("嗯我在网上看了", "我：我在网上看了。", "我") == ("我在网上看了。", False)        # 说话人前缀被抄回来
    turns = [{"idx": 0, "speaker_label": "我", "text": long}]
    clean = tc.apply_tidy(_cleaned(turns), turns, {0: ""})
    assert "tidy" not in clean["turns"][0] and clean["tidy"]["missed"] == 1     # 不作数的那行照旧显示原话
    # 精洗分批上限核验：单批 ≤5000 字 / ≤160 行，避免长场次塞成单批撑爆输出截断
    assert (
        tc.LINE_CLIP == 2400
        and tc.DIALOGUE_BATCH_CHARS == 5000
        and tc.DIALOGUE_BATCH_TURNS == 160
        and tc.DIALOGUE_MAX_TOKENS == 16384
        and tc.PLAN_MAX_TOKENS == 12288
    )


def test_cleaning_without_tidy_shows_no_tidy_fields():
    turns = [{"idx": 0, "speaker_label": "我", "text": "今天开会"}]
    clean = _cleaned(turns)
    assert not tc.tidy_ready(clean) and tc.tidy_by_idx(clean) == ({}, set())
    assert "clean_tidy" not in tc.annotate_turns_for_analysis(turns, clean)[0]


def test_brief_keeps_only_fixes_that_are_really_in_the_transcript():
    turns = [{"idx": 0, "text": "他在三联做派遣"}, {"idx": 1, "text": "想拿有助"}]
    out = tc.validate_brief({"summary": " 和朋友吃饭，聊派遣和签证。 ", "fixes": [
        {"heard": "三联", "should": "三菱"}, {"heard": "有助", "should": "永住"},
        {"heard": "稿子里没有", "should": "x"}, {"heard": "他", "should": "她"},        # 稿子里没有的、一个字的都不收
        {"heard": "三联", "should": "三菱重工"}, {"heard": "派遣", "should": "派遣"}, "不是对象",
    ]}, turns)
    assert out == {"summary": "和朋友吃饭，聊派遣和签证。", "fixes": [{"heard": "三联", "should": "三菱"}, {"heard": "有助", "should": "永住"}]}
    assert tc.validate_brief(None, turns) == {} and tc.validate_brief({"summary": "", "fixes": "x"}, turns) == {"summary": "", "fixes": []}


def test_accept_tidy_strips_speaker_prefix_and_keeps_half_sentences():
    assert tc.accept_tidy("也有派遣的也有他们本社的", "张语校：也有派遣的，也有他们本社的。", "张 语校") == ("也有派遣的，也有他们本社的。", False)
    assert tc.accept_tidy("好", "好", "我") == ("好", False)


def test_stray_leading_colon_and_third_person_summary_are_cleaned_up():
    assert tc.accept_tidy("就在现在这个时候学一下", ": 就在现在这个时候，学一下。", "我") == ("就在现在这个时候，学一下。", False)
    turns = [{"idx": 0, "speaker_label": "我", "text": "就在现在这个时候学一下"}]
    clean = tc.validate_transcript_clean({"turns": [{"idx": 0, "scene": "self_note"}]}, turns)
    tc.apply_tidy(clean, turns, {0: "就在现在这个时候，学一下。"})
    clean["turns"][0]["tidy"] = "：就在现在这个时候，学一下。"            # 以前存下的带冒号的：读的时候也去掉
    assert tc.annotate_turns_for_analysis(turns, clean)[0]["clean_tidy"] == "就在现在这个时候，学一下。"
    assert tc.tidy_by_idx(clean)[0] == {0: "就在现在这个时候，学一下。"}
    assert tc.validate_brief({"summary": "用户本人和朋友聊用户体验与新用户增长。"}, turns)["summary"] == "我和朋友聊用户体验与新用户增长。"


def test_evaluate_clean_session_demotes_chatter_and_derives_clean_title():
    # 全是语音输入/零碎自语/视频旁音：清洗后自动降级为 noise，不进一天
    noisy_turns = [
        {"idx": 0, "is_self": True, "raw_speaker": "我", "text": "你是在录音吗？试一下"},
        {"idx": 1, "is_self": False, "raw_speaker": "S01", "text": "游戏直播解说一段很长的旁音"},
        {"idx": 2, "is_self": True, "raw_speaker": "我", "text": "帮我把这个图改成竖屏不要黑边"},
    ]
    clean_noisy = tc.validate_transcript_clean({
        "usable_summary": "全是测试录音、视频旁音和语音输入",
        "turns": [
            {"idx": 0, "scene": "self_chatter"},
            {"idx": 1, "scene": "media"},
            {"idx": 2, "scene": "voice_input"},
        ],
    }, noisy_turns)
    ev_noisy = tc.evaluate_clean_session(noisy_turns, clean_noisy, flagged=False)
    assert ev_noisy["evaluated"] is True and ev_noisy["recommended_kind"] == "noise" and ev_noisy["show_in_day"] is False

    # 真正的双人谈话：保留为 substantive 且准入一天，并能提炼出干净标题
    real_turns = [
        {"idx": 0, "is_self": True, "raw_speaker": "我", "text": "我们下周先把试点店铺的商品结构和分工方式定下来，避免前期库存风险全压在一边。" * 2},
        {"idx": 1, "is_self": False, "raw_speaker": "S01", "text": "同意，先拿二十件标准品做第一批测试，把物流和退货流程跑通再扩量。" * 2},
    ]
    clean_real = tc.validate_transcript_clean({
        "usable_summary": "本场主要是商定下周试点店铺的分工与库存风控方案。后面还顺带聊了物流。",
        "turns": [
            {"idx": 0, "scene": "conversation", "keep": True},
            {"idx": 1, "scene": "conversation", "keep": True},
        ],
    }, real_turns)
    ev_real = tc.evaluate_clean_session(real_turns, clean_real, flagged=False)
    assert ev_real["recommended_kind"] == "substantive" and ev_real["show_in_day"] is True
    assert tc.derive_clean_title(clean_real) == "商定下周试点店铺的分工与库存风控方案"


def test_dialogue_clean_splits_long_session_by_chars_and_turns_and_checkpoints_plan():
    """600+ 行短句或 11k+ 字长场次须按字数与行数双向切批并发，不塞进单批触发截断；且 Step 1 规划产出后立即回调 on_plan 落盘。"""
    import asyncio
    import json
    import httpx
    from hakoniwa.brain import llm as brain_llm

    cfg = brain_llm.Config(
        kind="openai", base_url="https://mock.local", api_key="k",
        model_deep="m-deep", model_fast="m-fast", enabled=True,
    )
    # 模拟线上 614 行短句录音（总字数约 11052 字，原 14000 字上限会把全 614 行塞成 1 批导致截断与 20m 超时）
    turns = [
        {"idx": i, "time_label": "14:00", "speaker_label": "我" if i % 2 == 0 else "对方", "is_self": i % 2 == 0, "text": f"第{i:03d}句讨论合作与分工细节的真实发言"}
        for i in range(614)
    ]
    dialogue_batch_turn_counts: list[int] = []
    truncated_once = [False]
    plan_saved: list[dict] = []

    def handler(req: httpx.Request) -> httpx.Response:
        msgs = json.loads(req.content).get("messages") or []
        joined = "\n".join(str(m.get("content") or "") for m in msgs)
        if "【整场原始听写稿】" in joined:
            plan_body = {
                "title": "长对话合作与分工",
                "summary": "和对方围绕合作与分工进行了长时间讨论。",
                "participants": [{"label": "我", "is_self": True, "clues": ""}, {"label": "对方", "is_self": False, "clues": ""}],
                "fixes": [],
                "sections": [{"from": 0, "to": 613, "kind": "topic", "keep": True, "title": "合作与分工"}],
            }
            return httpx.Response(200, json={"choices": [{"message": {"role": "assistant", "content": json.dumps(plan_body, ensure_ascii=False)}, "finish_reason": "stop"}], "usage": {"prompt_tokens": 10, "completion_tokens": 10}})
        # Step 2 精洗批次：校验单批行数不超过 DIALOGUE_BATCH_TURNS
        assert plan_saved, "Step 1 规划应在 Step 2 发起前就已通过 on_plan 落盘"
        body_part = joined.split("（以下为需要精洗输出的原始行）", 1)[1]
        lines = [ln for ln in body_part.splitlines() if ln.startswith("[")]
        dialogue_batch_turn_counts.append(len(lines))
        assert len(lines) <= tc.DIALOGUE_BATCH_TURNS
        if not truncated_once[0]:
            truncated_once[0] = True
            return httpx.Response(200, json={"choices": [{"message": {"role": "assistant", "content": '{"sections":[{"title":"截断'}, "finish_reason": "length"}], "usage": {"prompt_tokens": 10, "completion_tokens": 10}})
        first_idx = int(lines[0].split("]", 1)[0][1:])
        last_idx = int(lines[-1].split("]", 1)[0][1:])
        resp_body = {"sections": [{"title": "合作与分工", "from": first_idx, "to": last_idx, "entries": [{"speaker": "我", "is_self": True, "inferred": False, "time": "14:00", "idxs": [first_idx], "text": "精洗后的讨论内容。"}]}]}
        return httpx.Response(200, json={"choices": [{"message": {"role": "assistant", "content": json.dumps(resp_body, ensure_ascii=False)}, "finish_reason": "stop"}], "usage": {"prompt_tokens": 10, "completion_tokens": 10}})

    async def on_plan(p: dict) -> None:
        plan_saved.append(p)

    clean, err = asyncio.run(tc.clean_session_v3(
        turns=turns, on_d="2026-11-25", cfg=cfg, on_plan=on_plan, llm_transport=httpx.MockTransport(handler),
    ))
    assert err == "" and clean is not None and tc.tidy_complete(clean)
    assert len(plan_saved) == 1
    assert clean["tidy"]["batches"] >= 4 and clean["tidy"]["failed_batches"] == 0
    assert truncated_once[0] is True and len(dialogue_batch_turn_counts) == clean["tidy"]["batches"] + 1
