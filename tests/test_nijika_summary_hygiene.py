"""V0.3 × Wave 4 收敛回归测试：单份混合摘要分句级局部失效、多代冷恢复、同轮自动压缩穿透、滚雪球治理与主动理解。"""

from __future__ import annotations

import datetime
import hashlib
import importlib.util
from pathlib import Path
import re
from types import SimpleNamespace

import pytest

from hakoniwa import chat_main, clock, context_builder, growth, heart, portrait, sense_distill
from hakoniwa.seal import Sealer

ROOT = Path(__file__).resolve().parents[1]


def _load_wsl_stack(tag: str = "v04_c1_wsl"):
    spec = importlib.util.spec_from_file_location(tag, ROOT / "deploy" / "runtime" / "nijika_hermes_daemon.py")
    assert spec and spec.loader
    daemon_mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(daemon_mod)
    return daemon_mod, daemon_mod._tb, daemon_mod._tb._sh


def test_mixed_summary_partial_revocation_preserves_valid_and_scrubs_withdrawn_and_corrected():
    """① & ④ 单份摘要混合有效事实 A + 撤回 B + 纠正旧值 C：精准剥离 B/C、100% 保留 A、隐藏内部主键，兼容合并摘要拆分。"""
    _, tb, sh = _load_wsl_stack("v04_c1_mixed")

    fold_turns = [
        {"role": "user", "content": "周六早稻田研究室发表定在下午 14:00", "display_metadata": {"run_id": 11, "portrait_refs": ["portrait:101"]}},
        {"role": "assistant", "content": "记下啦，周六早稻田研究室发表是 14:00。"},
        {"role": "user", "content": "给导师带的伴手礼选京都白釉茶杯", "display_metadata": {"run_id": 12, "portrait_refs": ["portrait:102"]}},
        {"role": "assistant", "content": "好的，伴手礼选京都白釉茶杯。"},
        {"role": "user", "content": "礼物预算先按 8000 日元准备", "display_metadata": {"run_id": 13, "portrait_refs": ["portrait:103:aaaa1111bbbb2222cccc3333"]}},
        {"role": "assistant", "content": "明白，礼物预算按 8000 日元算。"},
    ]
    entries = sh.extract_turn_provenance_entries(fold_turns)
    # 场景 A：无显式 [ref=...] 的自然语言混合摘要 + Hermes split_user_originated_turn 拆成 2 条 wire 消息且丢 display_metadata
    natural_summary_text = (
        "[CONTEXT COMPACTION — REFERENCE ONLY] Earlier turns were compacted:\n"
        "## Key Decisions\n"
        "- 周六早稻田研究室发表定在下午 14:00 举行。\n"
        "- 给导师带的伴手礼选京都白釉茶杯；礼物预算先按 8000 日元准备 [ref=portrait:103:aaaa1111bbbb2222cccc3333]。\n\n"
        "--- END OF CONTEXT SUMMARY — respond to the message below, not the summary above ---"
    )
    merged_canonical = {
        "role": "user",
        "content": f"保留首轮问候\n\n[END OF PRIOR CONTEXT — COMPACTION SUMMARY BELOW]\n\n{natural_summary_text}",
        "display_metadata": {
            "compacted_portrait_refs": ["portrait:101", "portrait:102", "portrait:103:aaaa1111bbbb2222cccc3333"],
            "compaction_provenance": entries,
        },
    }
    cur_user = {"role": "user", "content": "帮我核对一下周六的安排和伴手礼"}
    wire_split_head = {"role": "user", "content": "保留首轮问候"}
    wire_split_summary = {"role": "user", "content": natural_summary_text}  # split_user_originated_turn 剥离了 display_metadata

    captured: list[list[dict]] = []
    agent = SimpleNamespace(context_compressor=SimpleNamespace(select_context=lambda msgs, **kw: (captured.append(msgs), msgs)[1]))
    with tb.request_context(
        agent,
        "最新已确认画像：礼物预算改为 5000 日元（portrait:103 新版）",
        withdrawn_portrait_refs=["portrait:102", "portrait:103:aaaa1111bbbb2222cccc3333"],
        compacted_portrait_refs=["portrait:101", "portrait:102", "portrait:103:aaaa1111bbbb2222cccc3333"],
        compaction_provenance=entries,
    ):
        agent.context_compressor.select_context(
            [wire_split_head, wire_split_summary, cur_user],
            conversation_messages=[merged_canonical, cur_user],
            incoming_message=cur_user,
            budget_tokens=64000,
        )

    out_summary = captured[-1][1]["content"]
    assert "早稻田研究室发表定在下午 14:00" in out_summary
    assert "白釉茶杯" not in out_summary
    assert "8000 日元" not in out_summary
    assert "已被用户撤回或纠正（共 2 项）" in out_summary
    assert "portrait:101" not in out_summary and "portrait:102" not in out_summary

    # 场景 B：角色共享资料会话（omit_withdrawn_replies=True）同样精准剥离白釉茶杯、保留早稻田发表
    with tb.request_context(
        agent,
        "",
        withdrawn_portrait_refs=["portrait:102"],
        omit_withdrawn_replies=True,
        compacted_portrait_refs=["portrait:101", "portrait:102"],
        compaction_provenance=entries[:2],
    ):
        agent.context_compressor.select_context(
            [wire_split_summary, cur_user],
            conversation_messages=[merged_canonical, cur_user],
            incoming_message=cur_user,
            budget_tokens=64000,
        )
    role_summary = captured[-1][0]["content"]
    assert "早稻田研究室发表定在下午 14:00" in role_summary
    assert "白釉茶杯" not in role_summary
    assert "共享资料已失效（共 1 项）" in role_summary


def test_multi_generation_compaction_and_sessiondb_metadata_loss_cold_recovery():
    """② 3 代连续压缩 + 模拟 SessionDB 丢失 display_metadata 与 frozen_prefixes 缺失的极端冷重启恢复。"""
    _, tb, sh = _load_wsl_stack("v04_c1_cold")

    gen0 = [
        {"role": "user", "content": "下北泽演出门票选 A 区前排", "display_metadata": {"run_id": 1, "portrait_refs": ["portrait:201"]}},
        {"role": "assistant", "content": "已记下 A 区前排。"},
        {"role": "user", "content": "散场宵夜去吃豚骨拉面", "display_metadata": {"run_id": 2, "portrait_refs": ["portrait:202"]}},
        {"role": "assistant", "content": "好呀，散场去吃豚骨拉面。"},
        {"role": "user", "content": "尾轮保留"},
        {"role": "assistant", "content": "尾轮答"},
    ]
    gen1 = [
        {"role": "user", "content": "[CONTEXT COMPACTION — REFERENCE ONLY]\n- 下北泽演出门票选 A 区前排 [ref=portrait:201]\n- 散场宵夜去吃豚骨拉面 [ref=portrait:202]"},
        *gen0[-2:],
    ]
    refs1 = tb.inherit_compacted_portrait_refs(gen0, gen1)
    assert refs1 == ["portrait:201", "portrait:202"]
    assert "<!-- hakoniwa_prov:" in gen1[0]["content"]

    # 第 2 代、第 3 代连续压缩，且模拟中间经过 SQLite 读写丢掉了 display_metadata
    gen1_disk = [{"role": "user", "content": gen1[0]["content"], "display_metadata": None},
                 {"role": "user", "content": "返程搭末班小田急线", "display_metadata": {"run_id": 3, "portrait_refs": ["portrait:203"]}},
                 {"role": "assistant", "content": "记下末班小田急线。"},
                 {"role": "user", "content": "最新问"}, {"role": "assistant", "content": "最新答"}]
    gen2 = [
        {"role": "user", "content": "[CONTEXT COMPACTION — REFERENCE ONLY]\n- 下北泽演出门票选 A 区前排\n- 散场宵夜去吃豚骨拉面\n- 返程搭末班小田急线"},
        *gen1_disk[-2:],
    ]
    refs2 = tb.inherit_compacted_portrait_refs(gen1_disk, gen2)
    assert refs2 == ["portrait:201", "portrait:202", "portrait:203"]

    # 极端冷恢复：display_metadata=None 且 compacted_portrait_refs=() 未从 JSON 传入，仅靠 state.db 摘要正文尾注自愈
    cold_summary = {"role": "user", "content": gen2[0]["content"], "display_metadata": None}
    assert tb.collect_portrait_refs([cold_summary]) == ["portrait:201", "portrait:202", "portrait:203"]

    captured: list[list[dict]] = []
    agent = SimpleNamespace(context_compressor=SimpleNamespace(select_context=lambda msgs, **kw: (captured.append(msgs), msgs)[1]))
    cur = {"role": "user", "content": "今晚怎么安排？"}

    # 无撤回时：wire 视图自动剥除 <!-- hakoniwa_prov:... --> 尾注，不发给模型
    with tb.request_context(agent, "本轮补充"):
        agent.context_compressor.select_context([cold_summary, cur], conversation_messages=[cold_summary, cur], incoming_message=cur, budget_tokens=32000)
    assert "hakoniwa_prov:" not in captured[-1][0]["content"]

    # 撤回 portrait:202（豚骨拉面）时：从尾注恢复账本，精准剥掉豚骨拉面，保留 A 区前排与末班小田急线
    with tb.request_context(agent, "", withdrawn_portrait_refs=["portrait:202"]):
        agent.context_compressor.select_context([cold_summary, cur], conversation_messages=[cold_summary, cur], incoming_message=cur, budget_tokens=32000)
    healed = captured[-1][0]["content"]
    assert "A 区前排" in healed and "小田急线" in healed
    assert "豚骨拉面" not in healed
    assert "hakoniwa_prov:" not in healed


def test_same_turn_auto_compaction_penetrates_revocation_with_partial_scrub():
    """③ 同轮工具循环中途自动触发压缩：seen_turn_entries 在同回合后续模型调用中立即执行分句级局部剥离。"""
    _, tb, _ = _load_wsl_stack("v04_c1_sameturn")
    u_valid = {"role": "user", "content": "服务器备份时间定在凌晨 03:00", "display_metadata": {"portrait_refs": ["portrait:301"]}}
    a_valid = {"role": "assistant", "content": "好，凌晨 03:00 备份。"}
    u_revoked = {"role": "user", "content": "备份归档同步传一份到旧网盘 bucket-alpha", "display_metadata": {"portrait_refs": ["portrait:302"]}}
    a_revoked = {"role": "assistant", "content": "明白，同步到 bucket-alpha。"}
    u_cur = {"role": "user", "content": "先查状态再告诉我现在的备份方案"}

    captured: list[list[dict]] = []
    agent = SimpleNamespace(
        context_compressor=SimpleNamespace(
            select_context=lambda msgs, **kw: (captured.append(msgs), msgs)[1],
            compress=lambda msgs, **_kw: [
                {"role": "user", "content": "[CONTEXT COMPACTION — REFERENCE ONLY]\n- 服务器备份时间定在凌晨 03:00\n- 备份归档同步传一份到旧网盘 bucket-alpha", "_compressed_summary": True},
                msgs[-1],
            ],
        )
    )
    with tb.request_context(agent, "", withdrawn_portrait_refs=["portrait:302"]):
        # 同回合第 1 次推理前（尚未压缩）
        raw_conv = [u_valid, a_valid, u_revoked, a_revoked, u_cur]
        agent.context_compressor.select_context(raw_conv, conversation_messages=raw_conv, incoming_message=u_cur, budget_tokens=64000)
        # 同回合中途工具返回过大，触发原生 compressor.compress
        compacted_conv = agent.context_compressor.compress(raw_conv)
        # 同回合第 2 次推理前：原消息已消失，新摘要立即分句剥离 bucket-alpha 并保留凌晨 03:00
        agent.context_compressor.select_context(compacted_conv, conversation_messages=compacted_conv, incoming_message=u_cur, budget_tokens=64000)

    mid_wire_sum = captured[-1][0]["content"]
    assert "凌晨 03:00" in mid_wire_sum
    assert "bucket-alpha" not in mid_wire_sum
    assert "已被用户撤回或纠正（共 1 项）" in mid_wire_sum


def test_legacy_untracked_and_wave3_aplus_summary_backward_compatibility():
    """⑤ 升级前无源旧摘要与线上 Wave 3 A+ 摘要双兼容：零崩溃、零误删有效正文。"""
    _, tb, sh = _load_wsl_stack("v04_c1_compat")

    # 1. 早期完全无源旧摘要（无 metadata、无尾注、无 [ref=...]）
    legacy_sum = "[CONTEXT SUMMARY]: 用户上周聊过书桌整理与显示器支架高度。"
    out_legacy, info_leg = sh.scrub_summary_withdrawn_provenance(
        legacy_sum, withdrawn_refs=["portrait:999"], omit_only=False
    )
    assert info_leg["legacy_untracked"] is True
    assert "书桌整理与显示器支架高度" in out_legacy
    assert "早期无来源标记摘要" in out_legacy

    # 2. 线上观察期内的 Wave 3 A+ 摘要（仅有 compacted_portrait_refs 列表，无逐句 entries）
    aplus_sum = "[CONTEXT COMPACTION — REFERENCE ONLY]\n- 已确认常用收件点在便利店柜台。"
    out_aplus, info_ap = sh.scrub_summary_withdrawn_provenance(
        aplus_sum,
        inherited_refs=["portrait:501", "portrait:502"],
        inherited_entries=[],
        withdrawn_refs=["portrait:502"],
        omit_only=False,
    )
    assert info_ap["legacy_untracked"] is False
    assert "常用收件点在便利店柜台" in out_aplus
    assert "已被用户撤回或纠正（共 1 项）" in out_aplus


def test_summary_snowball_governance_eliminates_duplication_without_truncation():
    """任务 3 滚雪球治理：消除派生节套娃、重复要点、旧版本引用与陈旧只读流水，100% 保留决定/纠正/设计约定/CAS 引用/错误收据。"""
    _, _, sh = _load_wsl_stack("v04_c1_snowball")

    bloated_prev = (
        "[CONTEXT COMPACTION — REFERENCE ONLY] Earlier turns were compacted:\n"
        "## Goal\n"
        "- 推进论文实验章节定稿与周六发表彩排 [ref=portrait:601]\n"
        "- 推进论文实验章节定稿与周六发表彩排安排 [ref=portrait:601]\n"
        "## Key Decisions\n"
        "- 图表配色采用旧版深蓝灰方案 [ref=portrait:602:1111aaaa2222bbbb]\n"
        "- 用户纠正：图表配色改为暖米白大色块方案，不再使用深蓝灰 [ref=portrait:602:9999cccc8888dddd]\n"
        "- 保留长期关系约定：每周日晚一起复盘下周节奏 [ref=portrait:603]\n"
        "- 大工具外置快照详见 [CAS ref=cas://grant_w4cas_000123456789 | tool=hakoniwa_nijika_t3 | class=ephemeral]\n"
        "## Progress\n"
        + "\n".join(f"{i}. Called web_search for distinct_topic_batch_{i}" for i in range(1, 11))
        + "\n11. 写入实验配置失败报错：PermissionError on /tmp/locked.cfg (error receipt kept)\n"
        "## Compacted User Messages\n"
        "- 「周六彩排记得提醒我带激光笔」\n"
        "- 「周六彩排记得提醒我带激光笔」\n"
        "- 「配色换成暖米白大色块，别用深蓝灰了」\n"
        "## Compacted Anchors\n"
        "- Regenerated anchor block from _augment_summary_lean v1\n"
        "## Recovery\n"
        "- Regenerated recovery hint block v1\n"
        "--- END OF CONTEXT SUMMARY — respond to the message below ---"
    )

    cleaned_prev = sh.sanitize_previous_summary(
        bloated_prev,
        withdrawn_refs={"portrait:602:1111aaaa2222bbbb"},
        valid_refs={"portrait:602:9999cccc8888dddd"},
    )
    # 1. 可再生派生节被剥除，防止喂回 PREVIOUS SUMMARY 再次套娃翻倍
    assert "## Compacted Anchors" not in cleaned_prev
    assert "## Recovery" not in cleaned_prev
    # 2. 同源旧版本 portrait:602:1111... 被新版本淘汰，纠正后新决定 100% 保留
    assert "旧版深蓝灰方案" not in cleaned_prev
    assert "暖米白大色块方案" in cleaned_prev
    # 3. 长期关系约定、CAS 引用锚点、错误收据、真实设计约定 100% 保留且原话去重为 1 次
    assert "每周日晚一起复盘下周节奏" in cleaned_prev
    assert "cas://grant_w4cas_000123456789" in cleaned_prev
    assert "PermissionError on /tmp/locked.cfg" in cleaned_prev
    assert cleaned_prev.count("周六彩排记得提醒我带激光笔") == 1
    assert "配色换成暖米白大色块" in cleaned_prev
    # 4. 10 条纯只读查询流水被归并折叠，总长度显著收敛且零字符硬截断
    assert "已归并早期" in cleaned_prev
    assert len(cleaned_prev) < int(len(bloated_prev) * 0.72)


def test_free_time_stop_reply_never_overwrites_substantive_digest():
    """⑥ 夜间自由时间尾段纯「到此为止」不覆盖首段实质 bg_digest，且保留非敏感来源域。"""
    d, _, sh = _load_wsl_stack("v04_c1_freetime")
    seg1_digest = d.summarize_bg_turn(
        kind="free_time",
        job="free_time",
        reply="今晚读了近三天生活脉络与速写，把下周发表核对清单放进了 ~/making/check.md。",
        tool_calls=[
            {"tool": "mcp__alife__hakoniwa_nijika_context", "args": {"sections": "life,insight"}, "ok": True},
            {"tool": "write_file", "args": {"path": "/path/to/user/making/check.md"}, "ok": True},
        ],
        context={"date": "2026-12-05"},
    )
    assert "context" in seg1_digest and "life,insight" not in seg1_digest
    assert "~/making/check.md" in seg1_digest

    seg2_digest = d.summarize_bg_turn(
        kind="free_time",
        job="free_time",
        reply="今晚到此为止。",
        tool_calls=[],
        context={"date": "2026-12-05"},
    )
    assert seg2_digest == ""

    merged1, pfx = sh.merge_free_time_digest([], seg1_digest, day_key="2026-12-05")
    merged2, _ = sh.merge_free_time_digest([merged1], seg2_digest, day_key="2026-12-05")
    assert pfx == "[自由时间·2026-12-05]"
    assert "~/making/check.md" in merged2 and "context" in merged2


@pytest.mark.asyncio(loop_scope="session")
async def test_pg16_proactive_delivery_receipts_and_context_understanding(pool, clean, settings):
    """⑦ + 主动理解实库闭环：潜意识回流收据、倾诉反待办、开放时机挂念浮现（附来源/反例/不确定性）、过期与版本化引用自动失效。"""
    sealer = Sealer(settings.seal_key.get_secret_value())
    async with pool.acquire() as conn:
        # 1. 潜意识回流分类与豁免车道空去重三元组（防污染 her_reach_log 去重表）
        held, t_cls, t_srcs, dk, sk, r_hash = await growth.prepare_proactive_delivery(
            conn,
            sealer,
            sender="subconscious",
            job="subconscious",
            reply_text="帮你查清了，周六下午 14:00 教室在 3 号馆。",
            ctx={"origin_run_id": 8801, "tell_thread": 42, "subconscious_dedup_key": "sub-8801"},
            allow_silence=False,
            resolved_run_id=8802,
        )
        assert held == "" and t_cls == "reply_back"
        assert t_srcs == ["subconscious"]
        assert (dk, sk, r_hash) == ("", "", "")

        # 2. 状态推断限定（sense_distill.qualify_state_inference）
        qual = sense_distill.qualify_state_inference(
            ["daylog:2026-12-04"], counter_examples=["本人曾纠正并非熬夜而是倒时差"], multi_domain_unverified=True
        )
        assert qual["uncertain"] is True
        assert "异源同日记录共现不等于因果关联" in qual["uncertainty_note"]
        assert "存在本人纠正或反例记录" in qual["uncertainty_note"]

        # 3. 写入高权重未结 concern 与一条已纠正画像反例，测试倾诉反待办 vs 开放时机自然浮现
        await context_builder.set_mode(conn, "inject")
        cid = await heart.add(
            conn,
            sealer,
            origin="self",
            key="waseda_slide_check",
            title="早稻田发表胶片终稿核对",
            why="之前对话提到胶片进度",
            weight=2.4,
        )
        assert cid is not None
        await conn.execute(
            "UPDATE concerns SET view = $2 WHERE id = $1",
            cid,
            sealer.seal("之前提到实验耗时曲线可能没改完是在等服务器跑完数据"),
        )
        today_d = clock.today()
        await conn.execute(
            """INSERT INTO portrait_items(facet, text, quotes, status, seen_at, created_on)
               VALUES ('focus', $1, $2, 'corrected', $3, $3)""",
            sealer.seal("实验耗时曲线没改完是在等服务器跑完数据"),
            sealer.seal("[]"),
            today_d,
        )

        # 3a. 情绪倾诉不再被硬代码 heart_accompany 阻断或灌入被动树洞提示，由小夏 SOUL 自主拿捏拆穿/护短/行动
        for vent_q in ("今天在实验室真的好累，整个人提不起劲叹气", "好累，这周先弄哪件"):
            vent_res = await context_builder.build_for_user_chat(conn, sealer, user_text=vent_q)
            vent_pack = vent_res.pack_for_inject() or {}
            assert vent_pack.get("heart_accompany") is not True
            assert "不要把倾诉里提到的公事或烦恼擅自拆成待办" not in context_builder.format_memory_pack_block(vent_pack)

        # 3b. 零共享词开放窗口不盲目强塞无关挂念；有相关话题词的开放时机自然浮现且去司法审计标签
        unrelated_open = await context_builder.build_for_user_chat(conn, sealer, user_text="今天先弄哪")
        unrelated_pack = unrelated_open.pack_for_inject()
        assert not [it for it in ((unrelated_pack or {}).get("items") or []) if it.get("domain") == "concern"]

        open_res = await context_builder.build_for_user_chat(conn, sealer, user_text="今晚手头实验还有什么要紧的事我先理理？")
        open_pack = open_res.pack_for_inject()
        assert open_pack is not None
        c_items = [it for it in (open_pack.get("items") or []) if it.get("domain") == "concern"]
        assert len(c_items) == 1 and c_items[0]["reason"] == "timely_open_window"
        assert c_items[0]["uncertain"] is True and c_items[0]["evidence_refs"] == ["concern:waseda_slide_check"]
        assert c_items[0]["counter_examples"]  # 命中了已 corrected 的反例画像！
        rendered = context_builder.format_memory_pack_block(open_pack)
        assert "依据=" not in rendered and "反例=" not in rendered and "不确定性=" not in rendered
        assert "你之前的念头，拿不准就直接问他" in rendered and "已有本人纠正或撤回记录" in rendered
        assert not re.search(r"portrait:\d+", rendered)

        # 4. restore_chat_memory：CL-F3 + F1（WSL :16 轮次指纹与 :24 answer_sha256 对 confirmed 画像绝不误标撤回，原样沿用）
        tid = await chat_main.ensure_main_thread(conn, sealer)
        exp_id = await conn.fetchval(
            """INSERT INTO portrait_items(facet, text, quotes, status, seen_at, created_on)
               VALUES ('focus', $1, $2, 'confirmed', $3, $3) RETURNING id""",
            sealer.seal("临时上月取干洗外套"), sealer.seal("[]"), today_d - datetime.timedelta(days=25),
        )
        dropped_id = await conn.fetchval(
            """INSERT INTO portrait_items(facet, text, quotes, status, seen_at, created_on)
               VALUES ('want', $1, $2, 'dropped', $3, $3) RETURNING id""",
            sealer.seal("想买旧款机械键盘"), sealer.seal("[]"), today_d,
        )
        corr_id = await conn.fetchval(
            """INSERT INTO portrait_items(facet, text, quotes, status, seen_at, created_on)
               VALUES ('want', $1, $2, 'corrected', $3, $3) RETURNING id""",
            sealer.seal("早晨习惯喝冰美式"), sealer.seal("[]"), today_d,
        )
        ver_id = await conn.fetchval(
            """INSERT INTO portrait_items(facet, text, quotes, status, seen_at, created_on)
               VALUES ('want', $1, $2, 'confirmed', $3, $3) RETURNING id""",
            sealer.seal("早晨习惯喝热拿铁"), sealer.seal("[]"), today_d,
        )
        turn_fp_16 = f"portrait:{ver_id}:1122334455667788"
        ans_sha_24 = f"portrait:{ver_id}:aabbccddeeff001122334455"
        corr_old_ref = f"portrait:{corr_id}:deadbeef1234567890abcdef"

        done_id = await conn.fetchval(
            """INSERT INTO nijika_inbox(task_kind, bridge_status, payload)
               VALUES ('user_chat', 'done', $1::jsonb) RETURNING id""",
            {"context": {"chat_thread_id": tid}, "portrait_refs": [f"portrait:{exp_id}", f"portrait:{dropped_id}:deadbeef12345678", corr_old_ref, turn_fp_16, ans_sha_24, f"note:{dropped_id}"]},
        )
        assert done_id > 0
        cur_id = await conn.fetchval(
            """INSERT INTO nijika_inbox(task_kind, bridge_status, payload)
               VALUES ('user_chat', 'claimed', $1::jsonb) RETURNING id""",
            {"context": {"chat_thread_id": tid, "main_thread": True}},
        )
        task_env = {"kind": "user_chat", "task_id": cur_id, "user_source": "owner", "prompt": "早上喝什么好？", "user_text_length": 7}
        ctx_env = {"main_thread": True, "chat_thread_id": tid, "memory_pack_meta": {"mode": "inject"}}
        await context_builder.restore_chat_memory(conn, task_env, ctx_env, sealer, allow_private=True, trusted_input=True)
        assert f"portrait:{exp_id}" not in ctx_env["withdrawn_portrait_refs"]
        assert f"note:{dropped_id}" not in ctx_env["withdrawn_portrait_refs"] and f"note:{dropped_id}" not in ctx_env["valid_portrait_refs"]
        assert f"portrait:{dropped_id}" in ctx_env["withdrawn_portrait_refs"]
        assert f"portrait:{corr_id}" in ctx_env["withdrawn_portrait_refs"]
        assert corr_old_ref not in ctx_env["withdrawn_portrait_refs"]
        assert turn_fp_16 not in ctx_env["withdrawn_portrait_refs"] and turn_fp_16 in ctx_env["valid_portrait_refs"]
        assert ans_sha_24 not in ctx_env["withdrawn_portrait_refs"] and ans_sha_24 in ctx_env["valid_portrait_refs"]
        _, _, sh_pg = _load_wsl_stack("v04_c1_pg_scrub")
        kept_sum, _ = sh_pg.scrub_summary_withdrawn_provenance(
            f"[CONTEXT COMPACTION — REFERENCE ONLY]\n- 早晨习惯喝热拿铁 [ref={turn_fp_16}]",
            inherited_refs=[turn_fp_16, ans_sha_24, corr_old_ref],
            withdrawn_refs=ctx_env["withdrawn_portrait_refs"],
            valid_refs=ctx_env["valid_portrait_refs"],
        )
        assert "早晨习惯喝热拿铁" in kept_sum


def test_grok_f1_f2_f4_versioned_ref_safety_and_flush_atomicity(monkeypatch, tmp_path):
    """回归锁死 Grok 4.7 异构反证抓出的 F1（旧版本撤回不反咬无后缀现行基座）、F2（乱序 entries 不误删现行纠正句）、F4（刷库失败必置 committed=False）。"""
    from dataclasses import dataclass
    import sys
    import types

    d, _, sh = _load_wsl_stack("v04_c1_grok_fixes")

    # F1：withdrawn 仅含旧版本 portrait:7:<Hold> 时，无后缀现行 portrait:7 与新版本 portrait:7:<Hnew> 必须保持有效
    w_old_only = {"portrait:7:1111222233334444"}
    assert sh.ref_matches_withdrawn("portrait:7:1111222233334444", w_old_only) is True
    assert sh.ref_matches_withdrawn("portrait:7", w_old_only) is False
    assert sh.ref_matches_withdrawn("portrait:7:9999888877776666", w_old_only) is False
    # 而当整条基座 portrait:7 已 dropped/corrected 时，其下所有版本均失效
    assert sh.ref_matches_withdrawn("portrait:7:9999888877776666", {"portrait:7"}) is True

    # F2a：无权威 valid_refs/withdrawn_refs 时，绝不用行序或「改为」纠正词瞎猜淘汰任何版本（防旧版带「改为」反杀无纠正词现行版）
    summary_f2_r2 = (
        "[CONTEXT COMPACTION — REFERENCE ONLY]\n"
        "- 每周四 21:00 固定同步 [ref=portrait:7:9999888877776666]\n"
        "- 改为每周三 22:30 [ref=portrait:7:1111222233334444]"
    )
    reversed_entries = [
        {"refs": ["portrait:7:9999888877776666"], "user_terms": ["每周四", "21:00"], "answer_terms": []},
        {"refs": ["portrait:7:1111222233334444"], "user_terms": ["每周三", "22:30", "固定同步"], "answer_terms": []},
    ]
    untouched_f2 = sh.compact_summary_snowball(summary_f2_r2, provenance_entries=reversed_entries)
    assert "每周四 21:00" in untouched_f2 and "每周三 22:30" in untouched_f2

    # F2b：显式传入 withdrawn_refs={"portrait:7:<Hold>"} 与 valid_refs={"portrait:7:<Hnew>"} 时，精准保留 Hnew、剥离 Hold；
    # 而当画像 id=5 为 confirmed 且 valid_refs 仅含 :16 轮次指纹时，同基座的 :24 answer_sha256 绝不被推断为失效！
    auth_f2 = sh.compact_summary_snowball(
        summary_f2_r2,
        provenance_entries=reversed_entries,
        withdrawn_refs={"portrait:7:1111222233334444"},
        valid_refs={"portrait:7:9999888877776666"},
    )
    assert "每周四 21:00" in auth_f2
    assert "每周三 22:30" not in auth_f2
    assert "已清理带失效来源的历史旧决定或纠正记录" in auth_f2

    cross_hash_out, cross_info = sh.scrub_summary_withdrawn_provenance(
        "[CONTEXT COMPACTION — REFERENCE ONLY]\n- 早晨习惯喝热拿铁 [ref=portrait:5:aabbccddeeff001122334455]",
        inherited_refs=["portrait:5:1122334455667788", "portrait:5:aabbccddeeff001122334455"],
        withdrawn_refs={"portrait:99"},
        valid_refs={"portrait:5:1122334455667788"},
    )
    assert "早晨习惯喝热拿铁" in cross_hash_out
    assert "portrait:5:aabbccddeeff001122334455" not in cross_info["scrubbed_refs"]

    # F3 & F8：无 [ref=] 且含「决定/改为/作废」的失效旧决定句在 scrub 与 snowball 后必须彻底移除（绝不误留进 wire 视图）
    revoked_dec_entries = [
        {"refs": ["portrait:88"], "user_terms": ["周日出发", "周五安排"], "answer_terms": []}
    ]
    raw_revoked_dec = "[CONTEXT COMPACTION — REFERENCE ONLY]\n## Key Decisions\n- 已决定改为周日出发，旧的周五安排作废。"
    wire_revoked_dec, _ = sh.scrub_summary_withdrawn_provenance(
        raw_revoked_dec,
        inherited_entries=revoked_dec_entries,
        withdrawn_refs={"portrait:88"},
        valid_refs={"portrait:99:abcdef123456"},
        append_notice=True,
    )
    assert "周日出发" not in wire_revoked_dec and "周五安排" not in wire_revoked_dec
    assert "尚未确定" in wire_revoked_dec

    snow_revoked_dec = sh.compact_summary_snowball(
        raw_revoked_dec,
        provenance_entries=[{"refs": ["portrait:88"], "user_terms": ["别的原话词"], "answer_terms": []}],
        withdrawn_refs={"portrait:88"},
        valid_refs={"portrait:99:abcdef123456"},
    )
    assert "周日出发" not in snow_revoked_dec and "周五安排" not in snow_revoked_dec
    assert "尚未确定" in snow_revoked_dec

    # F7：合法正文含裸词 portrait:12 不被挖空；含 "-->" 的来源账本经 Base64 尾注往返零截断
    assert sh.strip_wire_internal_markers("印刷页码是 portrait:12，与画像无关 [ref=portrait:88]。") == "印刷页码是 portrait:12，与画像无关。"
    embedded_arrow = sh.embed_summary_provenance_comment(
        "[CONTEXT COMPACTION — REFERENCE ONLY]\nok",
        ["portrait:77:abc123"],
        [{"refs": ["portrait:77:abc123"], "user_terms": ["evil-->arrow", "测试词"], "answer_terms": []}],
    )
    r_out, e_out = sh.extract_summary_provenance({"content": embedded_arrow})
    assert r_out == ["portrait:77:abc123"]
    assert e_out and "evil-->arrow" in e_out[0]["user_terms"]

    # F1 & F4：1) transfer_session_yolo 失败时不得先 flush 也不得写新 sid；2) flush 失败必置 committed=False
    @dataclass
    class _Res:
        status: str
        before_messages: list
        after_messages: list
        before_tokens: int
        after_tokens: int

    finalized: list[bool] = []
    flushed_calls: list[int] = []
    manual = types.ModuleType("agent.conversation_compression_manual")
    manual.MIN_MESSAGES = 2
    manual.estimate_request_tokens = lambda ag, msgs: 5000
    manual.parse_compress_args = lambda raw: raw

    def _compress_switch_sid(ag, hist, req, task_id="default"):
        ag.session_id = "s-new"
        return _Res("compressed", hist, [{"role": "user", "content": "[CONTEXT COMPACTION — REFERENCE ONLY] ok", "_compressed_summary": True}], 5000, 1000)

    manual.compress_now = _compress_switch_sid
    conv = types.ModuleType("agent.conversation_compression")
    conv.finalize_context_engine_compression_notification = lambda ag, committed: finalized.append(committed)
    yolo_mod = types.ModuleType("tools.approval_yolo")

    def _boom_yolo(_old_s, _new_s):
        raise RuntimeError("yolo transfer failed")

    yolo_mod.transfer_session_yolo = _boom_yolo
    for mname, mobj in (
        ("agent", types.ModuleType("agent")),
        ("agent.conversation_compression_manual", manual),
        ("agent.conversation_compression", conv),
        ("tools", types.ModuleType("tools")),
        ("tools.approval_yolo", yolo_mod),
    ):
        monkeypatch.setitem(sys.modules, mname, mobj)

    main_sid_file = tmp_path / "main_yolo.json"
    yolo_agent = SimpleNamespace(
        model="gpt-6.2-sol", session_id="s-old",
        context_compressor=SimpleNamespace(abort_on_summary_failure=False),
        _flush_messages_to_session_db=lambda msgs, _m: flushed_calls.append(len(msgs)),
    )
    # F2：transfer_session_yolo 抛错必须单独吞掉可恢复异常，继续完成 flush 与 save_main_session_id 并提交 committed=True
    res_sid, _, res_info = d.compact_agent_history(
        agent=yolo_agent,
        history=[{"role": "user", "content": "a"}, {"role": "assistant", "content": "b"}],
        current_sid="s-old",
        main_session_file=main_sid_file,
    )
    assert res_sid == "s-new" and res_info["status"] == "compressed"
    assert flushed_calls == [1]
    assert main_sid_file.exists()
    assert finalized == [True]

    # F5：install_summary_hygiene_hook 上游 _generate_summary 抛错时必须原样抛出，绝不吞成空摘要
    def _boom_gen(_msgs):
        raise RuntimeError("upstream summary failure")

    hook_agent = SimpleNamespace(context_compressor=SimpleNamespace(_generate_summary=_boom_gen, compress=lambda m: m))
    sh.install_summary_hygiene_hook(hook_agent)
    with pytest.raises(RuntimeError, match="upstream summary failure"):
        hook_agent.context_compressor._generate_summary([{"role": "user", "content": "hi"}])

    yolo_mod.transfer_session_yolo = lambda _o, _n: None

    def _boom_flush(_msgs, _meta):
        raise OSError("disk full during session_db flush")

    finalized.clear()
    bad_agent = SimpleNamespace(
        model="gpt-6.2-sol", session_id="s-same",
        context_compressor=SimpleNamespace(abort_on_summary_failure=False),
        _flush_messages_to_session_db=_boom_flush,
    )
    manual.compress_now = lambda ag, hist, req, task_id="default": _Res(
        "compressed", hist, [{"role": "user", "content": "[CONTEXT COMPACTION — REFERENCE ONLY] ok", "_compressed_summary": True}], 5000, 1000
    )
    with pytest.raises(OSError, match="disk full"):
        d.compact_agent_history(
            agent=bad_agent,
            history=[{"role": "user", "content": "a"}, {"role": "assistant", "content": "b"}],
            current_sid="s-same",
            main_session_file=tmp_path / "main.json",
        )
    assert finalized == [False]

    # flush 已成功但 save_main_session_id 失败时：先 save 再通知，save 抛错不补发 committed=False 也不提前发 committed=True
    finalized.clear()
    manual.compress_now = _compress_switch_sid
    monkeypatch.setattr(d, "save_main_session_id", lambda *_a: (_ for _ in ()).throw(OSError("save sid failed")))
    save_fail_agent = SimpleNamespace(
        model="gpt-6.2-sol", session_id="s-old",
        context_compressor=SimpleNamespace(abort_on_summary_failure=False),
        _flush_messages_to_session_db=lambda _msgs, _m: None,
    )
    with pytest.raises(OSError, match="save sid failed"):
        d.compact_agent_history(
            agent=save_fail_agent,
            history=[{"role": "user", "content": "a"}, {"role": "assistant", "content": "b"}],
            current_sid="s-old",
            main_session_file=tmp_path / "main_save_err.json",
        )
    assert finalized == []
