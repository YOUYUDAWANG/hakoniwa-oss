"""Wave 13 回归测试：知识透视镜 + 5070 Ti 远距跨界配对 + 日语通用表达保留价值。"""

from __future__ import annotations

import asyncio
import json

import pytest

from hakoniwa import jp_clinic, knowledge_prism
from hakoniwa.brain.llm import Config, Reply


def test_pick_far_analog_pairs_prefers_cross_domain_sweet_spot():
    items = [
        {"domain": "音乐", "text": "听歌短期听感降温"},
        {"domain": "音乐", "text": "听歌短期听感多来点"},
        {"domain": "日语", "text": "对话里按对象换挡表达"},
        {"domain": "工程", "text": "反事实删减冗余抽象"},
    ]
    # 手动构造向量：音乐两条极近(0.99)应被同域过滤；音乐-日语(0.45)落黄金区；音乐-工程(0.05)太远被过滤
    vecs = [
        [1.0, 0.0, 0.0],
        [0.99, 0.1, 0.0],
        [0.45, 0.893, 0.0],
        [0.05, 0.0, 0.998],
    ]
    pairs = knowledge_prism.pick_far_analog_pairs(items, vecs, max_pairs=3)
    assert len(pairs) == 1
    assert pairs[0]["via_gpu"] is True
    assert {pairs[0]["a"]["domain"], pairs[0]["b"]["domain"]} == {"音乐", "日语"}
    assert 0.24 <= pairs[0]["similarity"] <= 0.68


def test_explain_concept_local_fallback_and_validation():
    with pytest.raises(ValueError):
        asyncio.run(knowledge_prism.explain_concept(None, topic="   "))
    out = asyncio.run(
        knowledge_prism.explain_concept(
            None,
            topic="乐观锁版本号防并发覆写",
            personal_corpus=[{"domain": "目标·工作", "text": "多 Agent 协同避免互相覆盖"}],
        )
    )
    assert out["source"] == "local"
    assert out["analogy"] and out["counterfactual"]
    assert len(out["mental_check"]["options"]) == 3
    assert out["personal_bridge"]


def test_explain_and_sparks_llm_parse_and_aclose(monkeypatch):
    closed = []

    async def fake_aclose(self):
        closed.append(True)

    async def fake_chat(self, model, system, messages, tools, max_tokens=1000, **kwargs):
        if "sparks" in system:
            payload = {
                "sparks": [{
                    "title": "把听歌降温借给目标减负",
                    "bridge_sources": "音栖短期听感 × 目标推进",
                    "hypothesis": "给停滞目标加一个暂时降温档比强行提醒更能保住长期意愿。",
                    "mini_experiment": "挑一个两周没动的目标设成暂时休眠 3 天。",
                    "falsifier": "3 天后依旧毫无想法则说明目标本身该删。",
                }]
            }
        else:
            payload = {
                "headline": "缓存前缀像提前熬好的高汤底",
                "analogy": "每次点单只现烫配菜，汤底不动就省火候。",
                "counterfactual": "删掉冻结前缀后，每轮都要从头把两万字重算一遍。",
                "mental_check": {
                    "question": "哪种改动最容易把前缀缓存打碎？",
                    "options": ["往系统提示最开头塞实时时间戳", "只在消息末尾追加新问题", "保持工具列表顺序不变"],
                    "answer_index": 0,
                    "why": "缓存从头匹配，头部一变整段失效。",
                },
                "personal_bridge": "和你研究虹夏静态包能否精简是同一笔账。",
                "next_probe": "如果缓存命中 90%，省 500 字到底省了多少？",
            }
        return Reply(text=json.dumps(payload, ensure_ascii=False), tool_calls=[], tokens_in=40, tokens_out=60)

    monkeypatch.setattr(knowledge_prism.LLM, "chat", fake_chat)
    monkeypatch.setattr(knowledge_prism.LLM, "aclose", fake_aclose)
    cfg = Config(
        kind="openai", base_url="https://example.invalid/v1", api_key="k",
        model_deep="d", model_fast="f", enabled=True,
    )
    exp = asyncio.run(knowledge_prism.explain_concept(cfg, topic="Prompt Cache"))
    sp = asyncio.run(
        knowledge_prism.generate_sparks(
            cfg,
            corpus=[{"domain": "音乐", "text": "短期听感降温"}, {"domain": "目标", "text": "保持节奏"}],
        )
    )
    assert exp["source"] == "llm" and exp["mental_check"]["answer_index"] == 0
    assert sp["source"] == "llm" and len(sp["sparks"]) == 1
    assert len(closed) == 2


def test_jp_clinic_preserves_universal_expression_value():
    out = asyncio.run(
        jp_clinic.analyze_jp_expression(
            None,
            situation="便利店收银或婉拒加购",
            user_draft="大丈夫です",
        )
    )
    assert out["keep_when"]
    assert "大丈夫" in out["keep_when"]
    assert len(out["contrasts"]) == 2


def test_prism_routes_enforce_read_scope_and_skip_sealed_columns():
    from hakoniwa import cognition_synergy, mcp_tools, records_http

    rec_src = open(records_http.__file__, encoding="utf-8").read()
    syn_src = open(cognition_synergy.__file__, encoding="utf-8").read()
    mcp_src = open(mcp_tools.__file__, encoding="utf-8").read()
    assert "cognition_synergy.collect_non_sealed_corpus" in rec_src
    assert 'not who.can("read")' in rec_src
    assert "include_sealed=False" in syn_src
    assert "need_write=True, deny_agent_chat=True" in mcp_src


def test_explain_dynamic_lenses_epistemic_notes_and_optional_check():
    out_contrast = asyncio.run(
        knowledge_prism.explain_concept(
            None,
            topic="乐观锁版本号",
            mode="contrast",
            include_check=False,
        )
    )
    assert out_contrast["lens_used"] == "contrast"
    assert "mental_check" not in out_contrast
    assert out_contrast["seductive_misconception"]
    assert out_contrast["epistemic_notes"]["facts"]
    assert out_contrast["epistemic_notes"]["explanation"]
    assert out_contrast["epistemic_notes"]["open_hypothesis"]

    out_predict = asyncio.run(
        knowledge_prism.explain_concept(
            None,
            topic="Prompt Cache 冻结前缀",
            mode="predict_first",
            include_check=True,
        )
    )
    assert out_predict["lens_used"] == "predict_first"
    assert out_predict["mental_check"]["prompt_style"] == "predict_before_reveal"


def test_generate_sparks_open_mechanisms_and_provenance_isolation():
    corpus = [
        {"domain": "音乐", "text": "听歌短期听感降温", "provenance": "ground_truth"},
        {"domain": "日语", "text": "对话里按对象换挡表达", "provenance": "ground_truth"},
        {"domain": "工程", "text": "删掉冗余门禁不降低防线", "provenance": "ground_truth"},
        {"domain": "灵感琥珀", "text": "一条AI未验证旧想法", "provenance": "amber_seed"},
        {"domain": "灵感琥珀", "text": "第二条AI未验证旧想法", "provenance": "amber_seed"},
    ]
    # 极远距正交配对与远距黄金配对都绝不允许 amber_seed 参与配对
    vecs = [
        [1.0, 0.0, 0.0],
        [0.05, 0.998, 0.0],
        [0.45, 0.0, 0.893],
        [0.0, 1.0, 0.0],
        [0.0, 0.0, 1.0],
    ]
    far_pairs = knowledge_prism.pick_extreme_far_pairs(corpus, vecs, max_pairs=3)
    assert len(far_pairs) == 1
    assert far_pairs[0]["via_gpu"] is True
    assert far_pairs[0]["similarity"] <= 0.24
    assert all(p["a"].get("provenance") != "amber_seed" and p["b"].get("provenance") != "amber_seed" for p in far_pairs)

    sweet_pairs = knowledge_prism.pick_far_analog_pairs(corpus, vecs, max_pairs=3)
    assert len(sweet_pairs) == 1
    assert all(p["a"].get("provenance") != "amber_seed" and p["b"].get("provenance") != "amber_seed" for p in sweet_pairs)

    auto_out = asyncio.run(knowledge_prism.generate_sparks(None, corpus=corpus, mode="auto"))
    assert auto_out["worth_surfacing"] is True and auto_out["epistemic_track"] == "fact_grounded"
    assert auto_out["ground_truth_count"] == 3 and auto_out["amber_seeds_count"] == 2
    mechs = [s["mechanism"] for s in auto_out["sparks"]]
    assert "extreme_far" in mechs and "contradiction" in mechs
    assert "open_wild" not in mechs and all(s["mechanism_label"] != "开放推演" for s in auto_out["sparks"])
    assert all(s["move_name"] and s["provenance_note"] for s in auto_out["sparks"])

    inv_out = asyncio.run(knowledge_prism.generate_sparks(None, corpus=corpus, mode="inversion"))
    assert len(inv_out["sparks"]) == 1
    assert inv_out["sparks"][0]["mechanism"] == "inversion"
    assert inv_out["sparks"][0]["epistemic_level"] == "inspiration"


def test_discover_questions_silence_on_thin_corpus_and_llm_parse(monkeypatch):
    # 无焦点且真实记录不足 2 条时诚实沉默
    thin = [{"domain": "日常", "text": "中午吃了一碗拉面", "provenance": "ground_truth"}]
    silent = asyncio.run(knowledge_prism.discover_questions(None, corpus=thin))
    assert silent["worth_surfacing"] is False and silent["questions"] == [] and silent["silence_reason"]

    # 无焦点且同域日常记录（哪怕 >=2 条）也必须诚实沉默，只在明确给 focus 时放开单域深挖
    same_dom_two = [
        {"domain": "日常", "text": "中午吃了一碗拉面", "provenance": "ground_truth"},
        {"domain": "日常", "text": "晚上又吃了一碗拉面", "provenance": "ground_truth"},
    ]
    silent_same_dom = asyncio.run(knowledge_prism.discover_questions(None, corpus=same_dom_two))
    assert silent_same_dom["worth_surfacing"] is False and silent_same_dom["questions"] == []

    # 明确提供焦点时，允许单域聚焦深挖（focused_inquiry），但严禁把 focus 伪造成历史真实记录！
    focused_empty = asyncio.run(knowledge_prism.discover_questions(None, corpus=[], focus="煤炉 2000 万日元门槛悬崖"))
    assert focused_empty["worth_surfacing"] is True and focused_empty["epistemic_track"] == "focused_inquiry"
    assert focused_empty["questions"][0]["grounded_evidence"] == []

    # 事实发现轨（auto）在真实记录不足配对时仍诚实沉默；切到开放推演轨（speculate）允许组合多个未验证假设并明标非现实
    thin_sparks = asyncio.run(knowledge_prism.generate_sparks(None, corpus=thin, mode="auto"))
    assert thin_sparks["worth_surfacing"] is False and thin_sparks["sparks"] == [] and thin_sparks["epistemic_track"] == "fact_grounded"

    two_ambers = [
        {"domain": "灵感琥珀", "text": "按对方下一步后果分账练口语", "provenance": "amber_seed"},
        {"domain": "灵感琥珀", "text": "把梗脉漂移检测迁到 AI 引用行动反转率", "provenance": "amber_seed"},
    ]
    spec_out = asyncio.run(knowledge_prism.generate_sparks(None, corpus=two_ambers, mode="speculate"))
    assert spec_out["worth_surfacing"] is True and spec_out["epistemic_track"] == "open_speculation"
    assert spec_out["sparks"][0]["epistemic_track"] == "open_speculation"
    assert "未验证" in spec_out["sparks"][0]["provenance_note"]

    # 跨领域真实语料能产出带真实依据的新问题
    rich = [
        {"domain": "音乐", "text": "短期听感旋钮不改永久红心", "provenance": "ground_truth"},
        {"domain": "科研", "text": "想辨认判断标准变化的转折点", "provenance": "ground_truth"},
    ]
    local_q = asyncio.run(knowledge_prism.discover_questions(None, corpus=rich))
    assert local_q["worth_surfacing"] is True and local_q["epistemic_track"] == "fact_grounded" and len(local_q["questions"]) == 1

    # LLM 返回 worth_surfacing=False 时保留沉默结果，并确保关闭 client
    closed = []
    chat_calls = []

    async def fake_aclose(self):
        closed.append(True)

    async def fake_chat(self, model, system, messages, tools, max_tokens=1100, **kwargs):
        chat_calls.append(system)
        return Reply(
            text=json.dumps({"worth_surfacing": False, "silence_reason": "近期都是日常记录，无需打扰。", "questions": []}, ensure_ascii=False),
            tool_calls=[], tokens_in=20, tokens_out=30,
        )

    monkeypatch.setattr(knowledge_prism.LLM, "chat", fake_chat)
    monkeypatch.setattr(knowledge_prism.LLM, "aclose", fake_aclose)
    cfg = Config(kind="openai", base_url="https://example.invalid/v1", api_key="k", model_deep="d", model_fast="f", enabled=True)

    # 事实发现轨在线时：单条记录配对为空必须在调模型前就沉默；无焦点单条问题发现也在调模型前沉默
    q_thin = asyncio.run(knowledge_prism.discover_questions(cfg, corpus=thin))
    assert q_thin["worth_surfacing"] is False and len(chat_calls) == 0
    sp_thin = asyncio.run(knowledge_prism.generate_sparks(cfg, corpus=thin, mode="auto"))
    assert sp_thin["worth_surfacing"] is False and sp_thin["sparks"] == [] and sp_thin["pairs_count"] == 0 and len(chat_calls) == 0

    llm_silent = asyncio.run(knowledge_prism.discover_questions(cfg, corpus=rich))
    assert llm_silent["source"] == "llm" and llm_silent["worth_surfacing"] is False and llm_silent["questions"] == []
    assert len(chat_calls) == 1 and len(closed) == 1


def test_trace_thought_evolution_chronology_silence_and_aclose(monkeypatch):
    # 相关记录不足 2 条，或全都是未验证灵感琥珀时，必须诚实沉默、不硬编演变史
    only_one = [{"domain": "科研", "text": "声学实验室初版", "provenance": "ground_truth", "on_date": "2026-12-03"}]
    s1 = asyncio.run(knowledge_prism.trace_thought_evolution(None, topic="声学实验", corpus=only_one))
    assert s1["worth_surfacing"] is False and s1["timeline"] == []

    only_amber = [
        {"domain": "灵感琥珀", "text": "声学实验旧设想一", "provenance": "amber_seed", "on_date": "2026-12-01"},
        {"domain": "灵感琥珀", "text": "声学实验旧设想二", "provenance": "amber_seed", "on_date": "2026-12-05"},
    ]
    s2 = asyncio.run(knowledge_prism.trace_thought_evolution(None, topic="声学实验", corpus=only_amber))
    assert s2["worth_surfacing"] is False

    # 无关记录不准被松散二字词（如「早大」「实验」）误收进「早大声学实验」
    unrelated = [
        {"domain": "日常", "text": "早大这学期选了普通化学实验课", "provenance": "ground_truth", "on_date": "2026-10-01"},
        {"domain": "日常", "text": "周末去实验室门外取了快递", "provenance": "ground_truth", "on_date": "2026-11-01"},
        {"domain": "灵感琥珀", "text": "早大声学实验未验证设想", "provenance": "amber_seed", "on_date": "2026-12-06"},
    ]
    s_unrel = asyncio.run(knowledge_prism.trace_thought_evolution(None, topic="早大声学实验", corpus=unrelated))
    assert s_unrel["worth_surfacing"] is False and s_unrel["matched_count"] == 1

    # 跨时间真实记录 + 无日期记录 + 灵感琥珀：无日期记录绝不排在已记日期前；连线严格按日期先后（12-03 实测在前，12-06 设想在后）且保留真实记录前后连线
    corpus = [
        {"domain": "项目·声学", "text": "声学实验补记（无日期）", "provenance": "ground_truth", "on_date": ""},
        {"domain": "项目·声学", "text": "声学实验 V0.2 测出 30B 反转 240Hz 纯音误报", "provenance": "ground_truth", "on_date": "2026-12-03"},
        {"domain": "项目·声学", "text": "声学实验 V0.1 仅测了公开环境声基线", "provenance": "ground_truth", "on_date": "2026-11-28"},
        {"domain": "灵感琥珀", "text": "声学实验波场不变量当免训练探针的未验证设想", "provenance": "amber_seed", "on_date": "2026-12-06"},
    ]
    evo = asyncio.run(knowledge_prism.trace_thought_evolution(None, topic="声学实验", corpus=corpus))
    assert evo["worth_surfacing"] is True
    assert evo["timeline"][0]["on_date"] == "2026-11-28"
    assert evo["timeline"][-1]["on_date"] == "未记日期"
    assert any(not c["is_unverified_amber"] for c in evo["old_new_connections"])
    amber_conn = next(c for c in evo["old_new_connections"] if c["is_unverified_amber"])
    assert "2026-12-03" in amber_conn["old_ref"] and "2026-12-06" in amber_conn["new_ref"]
    assert "不设认知评分" in evo["mastery_warning"]

    # 仅 1 条较新真实记录 + 1 条更早琥珀（以及无日期真实记录 + 有日期琥珀）：shifts 与连线必须同样按日期先后，绝不写反
    single_gt_earlier_amber = [
        {"domain": "科研", "text": "声学实验实测收尾", "provenance": "ground_truth", "on_date": "2026-12-06"},
        {"domain": "灵感琥珀", "text": "声学实验早期未验证设想", "provenance": "amber_seed", "on_date": "2026-12-03"},
    ]
    evo_s = asyncio.run(knowledge_prism.trace_thought_evolution(None, topic="声学实验", corpus=single_gt_earlier_amber))
    assert "2026-12-03" in evo_s["shifts"][0]["before"] and "2026-12-06" in evo_s["shifts"][0]["after"]
    assert "2026-12-03" in evo_s["old_new_connections"][0]["old_ref"] and "2026-12-06" in evo_s["old_new_connections"][0]["new_ref"]

    undated_gt_dated_amber = [
        {"domain": "科研", "text": "声学实验补记无日期", "provenance": "ground_truth", "on_date": ""},
        {"domain": "灵感琥珀", "text": "声学实验早期未验证设想", "provenance": "amber_seed", "on_date": "2026-12-03"},
    ]
    evo_u = asyncio.run(knowledge_prism.trace_thought_evolution(None, topic="声学实验", corpus=undated_gt_dated_amber))
    assert "2026-12-03" in evo_u["shifts"][0]["before"] and "未记日期" in evo_u["shifts"][0]["after"]
    assert "2026-12-03" in evo_u["old_new_connections"][0]["old_ref"] and "未记日期" in evo_u["old_new_connections"][0]["new_ref"]

    # LLM 路径正确解析并关闭 client
    closed = []

    async def fake_aclose(self):
        closed.append(True)

    async def fake_chat(self, model, system, messages, tools, max_tokens=1200, **kwargs):
        return Reply(
            text=json.dumps({
                "worth_surfacing": True,
                "silence_reason": "",
                "summary": "从环境声分类转向物理不变量可靠性诊断。",
                "shifts": [{"shift_type": "criteria_shift", "before": "看分类准确率", "after": "看物理不变量违背率", "what_changed": "判据改变"}],
                "old_new_connections": [{"old_ref": "12-06 灵感", "new_ref": "12-03 V0.2", "connection": "指向同一失真边界", "is_unverified_amber": True}],
                "transfer_practice": "下次换新噪声条件先盲测不变量再看标签。",
            }, ensure_ascii=False),
            tool_calls=[], tokens_in=30, tokens_out=40,
        )

    monkeypatch.setattr(knowledge_prism.LLM, "chat", fake_chat)
    monkeypatch.setattr(knowledge_prism.LLM, "aclose", fake_aclose)
    cfg = Config(kind="openai", base_url="https://example.invalid/v1", api_key="k", model_deep="d", model_fast="f", enabled=True)
    evo_llm = asyncio.run(knowledge_prism.trace_thought_evolution(cfg, topic="声学", corpus=corpus))
    assert evo_llm["source"] == "llm" and evo_llm["shifts"][0]["shift_type"] == "criteria_shift"
    assert len(closed) == 1


def test_cognition_synergy_corpus_filters_sealed_and_profile_and_saves_amber(monkeypatch):
    from datetime import date
    from hakoniwa import cognition_synergy, domains

    seen_calls = []

    async def fake_list_items(conn, c, sealer, limit=14, include_sealed=True):
        seen_calls.append((c.name, include_sealed))
        if c.name == "goals":
            return [{"title": "日语自然表达", "why": "听者换挡", "area": "学习"}]
        if c.name == "excerpts":
            return [{"text": "一条沉睡旧灵感", "tags": "灵感琥珀,未验证灵感", "source_ref": "火花"}]
        if c.name == "life_events":
            return [{"title": "去东京散步", "kind": "经历"}]
        return []

    class FakeNenrin:
        async def call_tool(self, name, **kwargs):
            return {
                "facts": [
                    {"project": "用户画像", "category": "verified", "text": "不应进入跨界语料的画像信息"},
                    {"project": "用户偏好", "category": "verified", "text": "不应进入跨界语料的偏好信息"},
                    {"project": "箱庭", "category": "preference", "text": "同项目下的偏好类也不应混入真实事实轨"},
                    {"project": "箱庭", "category": "", "text": "无类别事实不应被强贴 fact 标签混入真实轨"},
                    {"project": "箱庭", "category": "next", "text": "未完成待办不应混入真实轨"},
                    {"project": "箱庭", "category": "verified", "text": "删多余门禁比叠新补丁更稳"},
                ]
            }

    created = []

    async def fake_create(conn, c, payload, sealer, actor, via):
        created.append((c.name, payload, actor, via))
        return {"id": 42, **payload}

    monkeypatch.setattr(domains, "list_items", fake_list_items)
    monkeypatch.setattr(domains, "create", fake_create)

    corpus = asyncio.run(cognition_synergy.collect_non_sealed_corpus(None, None, FakeNenrin()))
    assert seen_calls and all(flag is False for _, flag in seen_calls)
    ground, amber = cognition_synergy.split_corpus_by_provenance(corpus)
    assert len(amber) == 1 and amber[0]["domain"] == "灵感琥珀" and amber[0]["provenance"] == "amber_seed"
    assert all(it["provenance"] == "ground_truth" for it in ground)
    domains_seen = [it["domain"] for it in corpus]
    texts_seen = [it["text"] for it in corpus]
    assert "灵感琥珀" in domains_seen
    assert any("箱庭" in d for d in domains_seen)
    assert not any("画像" in d or "偏好" in d for d in domains_seen)
    assert "删多余门禁比叠新补丁更稳" in texts_seen
    assert not any("偏好类" in t or "无类别" in t or "未完成待办" in t for t in texts_seen)

    saved = asyncio.run(
        cognition_synergy.save_idea_amber(
            None,
            None,
            title="给未成形灵感单独立账",
            body="不进待办统计，只在遇到真问题时被召回。",
            actor="owner:me",
            on_date=date(2026, 12, 6),
            epistemic_level="question",
            mechanism="跨场未解",
            source_ref="真实目标对比",
            via="web",
        )
    )
    assert saved["ok"] is True and saved["collection"] == "excerpts" and saved["id"] == 42
    assert saved["epistemic_level"] == "question"
    assert created[0][0] == "excerpts"
    assert "灵感琥珀" in created[0][1]["tags"] and "未解之问" in created[0][1]["tags"]
    assert "未解之问" in created[0][1]["source_ref"]


def test_mcp_insight_synergy_scope_guards_and_routing(monkeypatch):
    from mcp.server.mcpserver.exceptions import ToolError
    from starlette.requests import Request
    from hakoniwa import cognition_synergy, mcp_tools
    from hakoniwa.auth import Principal

    class FakeCtx:
        def __init__(self, who: Principal):
            scope = {"type": "http", "method": "POST", "path": "/mcp", "headers": [], "state": {"principal": who}}
            self.request_context = type("RC", (), {"request": Request(scope)})()

    called = []

    async def fake_run(st, who, **kwargs):
        called.append(kwargs)
        return {"ok": True, "op": kwargs["op"]}

    async def fake_audit(*args, **kwargs):
        return None

    monkeypatch.setattr(cognition_synergy, "run_synergy_op", fake_run)
    monkeypatch.setattr(mcp_tools, "_audit", fake_audit)
    monkeypatch.setattr(mcp_tools, "_state", None)

    # 1. read-only key blocked
    with pytest.raises(ToolError):
        asyncio.run(mcp_tools.hakoniwa_nijika_insight("prism", FakeCtx(Principal("key", "r", frozenset({"read"}), "api")), query="锁"))

    # 2. write+sealed key WITHOUT read blocked on prism, question & evolution (would read corpus + spend LLM)
    with pytest.raises(ToolError):
        asyncio.run(mcp_tools.hakoniwa_nijika_insight("prism", FakeCtx(Principal("key", "ws", frozenset({"write", "sealed"}), "api")), query="锁"))
    with pytest.raises(ToolError):
        asyncio.run(mcp_tools.hakoniwa_nijika_insight("question", FakeCtx(Principal("key", "ws", frozenset({"write", "sealed"}), "api")), query="盲区"))
    with pytest.raises(ToolError):
        asyncio.run(mcp_tools.hakoniwa_nijika_insight("evolution", FakeCtx(Principal("key", "ws", frozenset({"write", "sealed"}), "api")), query="声学"))

    # 3. write+sealed key CAN save keep_idea (no corpus read, no LLM)
    res_keep = asyncio.run(
        mcp_tools.hakoniwa_nijika_insight("keep_idea", FakeCtx(Principal("key", "ws", frozenset({"write", "sealed"}), "api")), query="闪念", text="留存")
    )
    assert res_keep["ok"] is True and called[-1]["op"] == "keep_idea"

    # 4. normal nijika key allowed on prism/spark/question/evolution/jp_shift
    res_prism = asyncio.run(
        mcp_tools.hakoniwa_nijika_insight("prism", FakeCtx(Principal("key", "nijika", frozenset({"nijika"}), "api")), query="乐观锁", mode="contrast")
    )
    assert res_prism["ok"] is True and called[-1]["mode"] == "contrast"
    res_q = asyncio.run(
        mcp_tools.hakoniwa_nijika_insight("question", FakeCtx(Principal("key", "nijika", frozenset({"nijika"}), "api")), query="盲区")
    )
    assert res_q["ok"] is True and called[-1]["op"] == "question"
    res_evo = asyncio.run(
        mcp_tools.hakoniwa_nijika_insight("evolution", FakeCtx(Principal("key", "nijika", frozenset({"nijika"}), "api")), query="声学")
    )
    assert res_evo["ok"] is True and called[-1]["op"] == "evolution"
