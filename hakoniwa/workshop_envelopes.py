"""箱庭 · 工坊回传信封渲染、验证证据分级、QA 门禁与合批预算模块。"""

from __future__ import annotations

import html
import re
from typing import Any

from . import workshop_state

_SELF_CLAIM_GLOBAL_FAIL_RE = re.compile(
    r"(?:\b[1-9][\d,]*\s+failed\b|测试失败|单测失败|回归失败|校验失败|验证失败|用例失败|"
    r"未跑|没跑|没有跑|没有执行|未测试|没测试|"
    r"(?:没有|并未|并非|未能|没能|不能|尚未|未|没)\s*(?:全部|回归|实测|测试|单测|全)?\s*(?:通过|全过|全绿))",
    re.I,
)
_SELF_CLAIM_EXPLICIT_FAIL_RE = re.compile(
    r"(?:\b[1-9][\d,]*\s+failed\b|测试失败|单测失败|回归失败|校验失败|验证失败|用例失败|"
    r"(?:单测|测试|回归|校验|用例)\s*(?:未|没|未能|没能|并未|并非)\s*(?:全部)?\s*(?:通过|全过|全绿)|"
    r"(?:未能|没能|并未|并非)\s*(?:全部|回归|实测|测试|单测)?\s*(?:通过|全过|全绿))",
    re.I,
)
_SELF_CLAIM_NEG_RE = re.compile(
    r"(?:未经|跳过测试|未能通过|未验证|没验证|\b0\s+passed\b|报错|"
    r"(?:通过|全过|全绿)\s*(?:率|与否|吗|？|\?)|"
    r"请(?:你|帮我|您)?[^\n。；;，,]{0,12}(?:检查|核对|看看|验证))",
    re.I,
)
_SELF_CLAIM_POS_RE = re.compile(
    r"(?:\b[1-9][\d,]*\s+passed\b|\bpytest\b[^\n。；;]{0,40}(?:通过|全绿|passed)(?!\s*(?:率|与否|吗|？|\?))|"
    r"(?:测试通过|实测通过|回归通过|验证通过|全部通过)(?!\s*(?:率|与否|吗|？|\?))|health[^\n。；;]{0,20}200)",
    re.I,
)


def _escape_envelope_inline(text: str) -> str:
    """转义标题/路径等内联字段中的尖括号，杜绝注入伪造 `<arrival>` 或闭合信封。"""
    return html.escape(str(text or ""), quote=False)


def _wrap_untrusted_cdata(text: str) -> str:
    """对齐 gugu deliveryEnvelope.ts：不可信任务正文装入 CDATA 并拆分内部 `]]>` 与 `</?arrival`，从语法层阻断信封注入。"""
    s = str(text or "")
    s = re.sub(r"</?\s*arrival\b", lambda m: m.group(0).replace("<", "&lt;"), s, flags=re.I)
    safe = s.replace("]]>", "]]]]><![CDATA[>")
    return f"<![CDATA[\n{safe}\n]]>"


def _has_affirmative_self_claim(detail_excerpt: str) -> bool:
    raw = str(detail_excerpt or "")
    if not raw or _SELF_CLAIM_GLOBAL_FAIL_RE.search(raw):
        return False
    for clause in re.split(r"[\n。；;！!，,]+", raw):
        c = clause.strip()
        if not c or _SELF_CLAIM_NEG_RE.search(c):
            continue
        if _SELF_CLAIM_POS_RE.search(c):
            return True
    return False


def _safe_inline_arrival(text: str, *, limit: int = 160) -> str:
    cleaned = re.sub(r"</?\s*arrival\b", lambda m: m.group(0).replace("<", "＜"), str(text or "").strip(), flags=re.I)
    return _escape_envelope_inline(cleaned[:limit])


def _classify_completion_verification(detail_excerpt: str, verify_facts: dict[str, Any] | None = None) -> tuple[str, str]:
    """严格区分 T3 原生命令执行证据（structured_pass/structured_fail）、口头失败（self_reported_fail）、纯口头自述（self_reported_only）与缺失（missing）。"""
    vf_kind = str((verify_facts or {}).get("kind") or "")
    vf_cmds = [_safe_inline_arrival(str(x), limit=120) for x in ((verify_facts or {}).get("commands") or []) if str(x).strip()]
    if vf_kind in ("structured_fail", "verified_fail"):
        cmd_note = f"（失败命令：{'; '.join(vf_cmds[:2])}）" if vf_cmds else ""
        return (
            "structured_fail",
            f"注意：本轮原生命令执行记录显示最后一次测试/检查命令失败{cmd_note}，汇报时严禁声称已通过测试，必须如实点出测试未过！",
        )
    if vf_kind in ("structured_pass", "verified_pass"):
        cmd_note = f"（实跑通过：{'; '.join(vf_cmds[:2])}）" if vf_cmds else ""
        return (
            "structured_pass",
            f"已核见本轮原生结构化验证命令执行通过{cmd_note}，请先核对它的改动与验证范围是否完整覆盖原需求。",
        )
    if vf_kind == "history_pass":
        cmd_note = f"（{'; '.join(vf_cmds[:2])}）" if vf_cmds else ""
        return (
            "history_pass",
            f"已从 Kettu 会话历史命令回执见验证命令{cmd_note}记录退出码 0（来自历史文本解析，非原生退出码字段），仍须亲自核验真实效果，切勿直接放行。",
        )
    if detail_excerpt and _SELF_CLAIM_EXPLICIT_FAIL_RE.search(str(detail_excerpt)):
        return (
            "self_reported_fail",
            "注意：本轮未见结构化命令回执，但任务文字输出中已明确提及测试失败或未通过项；汇报时必须如实说明失败情况，严禁说成已通过或尚未看到结果。",
        )
    if _has_affirmative_self_claim(detail_excerpt):
        return (
            "self_reported_only",
            "注意：本轮运行活动流中未见结构化测试命令回执，仅有 Agent 文字自述验证；转述时请如实区分「Agent 自述已测」与系统实测收据，勿替其过度打包票。",
        )
    return (
        "missing",
        "注意：本轮未看到任何实测或测试命令结果，汇报时请务必老实提醒 kumo「尚未看到实测/测试结果」，绝不要替它打包票说已完全验好。",
    )


def render_t3_watch_envelope(
    *,
    status: str,
    env_id: str,
    env_label: str,
    thread_id: str,
    project: str,
    title: str,
    run_word: str = "本轮",
    run_id: str = "",
    status_zh: str = "",
    summary: str = "",
    detail_excerpt: str = "",
    changed_files: list[str] | None = None,
    changed_files_scope: str = "turn",
    rev_guidance: str = "",
    delivered_image_count: int = 0,
    q_lines: list[str] | None = None,
    stalled_minutes: int = 0,
    stall_activities: list[str] | None = None,
    stuck_verdict: Any = None,
    has_widget: bool = False,
    verify_facts: dict[str, Any] | None = None,
    excerpt_limit: int = 2200,
    qa_rework_round: int = 0,
) -> tuple[str, dict[str, Any]]:
    """单出口工坊回传信封：不可信输出经 CDATA 隔离防 `<arrival>` 伪造，区分真实命令回执与口头自述，合批受总预算硬控。"""
    eff_status_zh = _escape_envelope_inline(
        status_zh or {"completed": "已跑完", "waiting": "卡在待确认提问", "failed": "运行出错"}.get(status, status)
    )
    env_disp = _escape_envelope_inline(env_label or env_id[:8])
    safe_proj = _escape_envelope_inline(project)
    safe_title = _escape_envelope_inline(title)
    safe_tid_ref = _escape_envelope_inline(f"{env_id}:{thread_id}")
    run_tag = f" · run={_escape_envelope_inline(run_id[:20])}" if (status == "completed" and run_id) else ""
    header_tag = "单件工坊卡死巡检" if status == "stalled" else "单件工坊进展"
    head = f"【{header_tag} · {run_word}{run_tag}】设备「{env_disp}」上的【{safe_proj} · {safe_title}】（thread_id：{safe_tid_ref}）"
    verify_flag = "n/a"
    verify_hint = ""
    meta_lines: list[str] = []

    if status == "waiting" and has_widget:
        q_payload = "\n提问内容：\n" + _wrap_untrusted_cdata("\n".join(q_lines)) if q_lines else ""
        body_block = f"{head}刚刚{eff_status_zh}。{q_payload}"
        arrival_body = (
            f"你是 kumo 的数据分身：若这是不触及「花真钱/开付费算力」或「删真实存量数据」的常规推进/实现问题，且按你对 kumo 的了解已经清楚怎么选，直接调 hakoniwa_nijika_t3(op='respond' 或 'send', thread_id='{safe_tid_ref}', ...) 替他拍板续推，再用 1 句自然人话顺带告知（不用逼他微操）。\n"
            "若确实撞到上述两条红线或需要本人拍板，系统已把「一键选择卡」附在回复下面，用 2～3 句开头标明【项目 · 这件事】说清卡点与你的建议让他点一下（这条须回复不能选不打扰）。"
        )
    elif status == "stalled":
        is_det_stuck = stuck_verdict is not None and getattr(stuck_verdict, "stuck", False)
        stuck_txt = (
            f"\n确定性死循环判定：[{_escape_envelope_inline(stuck_verdict.kind)}] {_escape_envelope_inline(stuck_verdict.reason)}"
            f"（证据：{', '.join(_escape_envelope_inline(x) for x in stuck_verdict.evidence_ids[-4:])}）"
            if is_det_stuck
            else ""
        )
        act_txt = "\n最近步骤：\n" + _wrap_untrusted_cdata("\n".join(f"- {a}" for a in (stall_activities or [])[:6])) if stall_activities else ""
        err_txt = f"\n最后报错：{_wrap_untrusted_cdata(detail_excerpt[:240])}" if detail_excerpt else ""
        lead_sentence = (
            f"{head}在运行中检测到疑似死循环。"
            if is_det_stuck
            else f"{head}在运行中已超过 {stalled_minutes or 20} 分钟没有新进展。"
        )
        body_block = f"{lead_sentence}{stuck_txt}{act_txt}{err_txt}"
        arrival_body = (
            "请判断它是在正常跑大构建/长测试，还是已经死循环或卡死：如果明显正常推进就回「（不打扰）」；"
            "如果确实卡死或跑偏，用 2 句自然人话开头标明【项目 · 这件事】告诉 kumo 卡在哪一步并建议是继续等、插话纠偏还是停掉重来。"
        )
    elif status == "completed":
        if changed_files:
            files_prefix = "本轮涉及变更" if changed_files_scope == "turn" else "该会话累计变更"
            safe_files = [_escape_envelope_inline(f) for f in changed_files[:8]]
            meta_lines.append(f"{files_prefix}（{len(changed_files)} 个文件）：{', '.join(safe_files)}")
        if rev_guidance:
            meta_lines.append(_escape_envelope_inline(rev_guidance))
        if delivered_image_count:
            meta_lines.append(f"已自动附带本轮产出截图 {delivered_image_count} 张到本条回复里，kumo 点开就能直接看。")
        verify_flag, verify_hint = _classify_completion_verification(detail_excerpt, verify_facts)
        meta_str = ("\n" + "\n".join(meta_lines)) if meta_lines else ""
        if detail_excerpt:
            clipped = workshop_state._clip_final_excerpt(detail_excerpt, limit=excerpt_limit)
            excerpt_block = f"\n本轮最终答复摘录：\n{_wrap_untrusted_cdata(clipped)}"
        elif summary:
            excerpt_block = f"\n本轮无最终文字答复，最新摘要：\n{_wrap_untrusted_cdata(summary[:280])}"
        else:
            excerpt_block = "\n（本轮以工具调用结束，未留下最终文字说明。）"
        body_block = f"{head}刚刚{eff_status_zh}。{meta_str}{excerpt_block}"
        if qa_rework_round < 3:
            arrival_body = (
                f"{verify_hint}【分身总监工真机验收关 · 第 {qa_rework_round + 1} 轮】你是「比 kumo 更厉害、懂审美的懂代码使用者」，对丑东西和难用的东西零容忍，绝不当第二工坊，**严禁轻信工坊自夸「已完成/单测全绿/样式统一」**！\n"
                f"动手试用步骤：①涉及网页/前端/UI 或含访问地址，**必须亲自调 mcp__playwright__browser_navigate 打开页面，按 user-taste（少边框、高对比、克制统一、内容为主角）调 browser_take_screenshot 亲眼看图挑刺，并调 browser_snapshot/browser_click 走完核心交互 + browser_console_messages 查报错**；若主聊活跃导致共用 mcp__playwright__* 被双车道防撞拦截，立刻改用洁净隔离无头 browser_* 工具（browser_navigate/browser_snapshot/browser_click/browser_vision 等）继续验货，或等主聊空闲后复验，绝不得因防撞拦截跳过视觉验货放行；若撞到 Cloudflare/OIDC 登录墙看不到真实业务页面，**严禁在后台翻 browser_vault 或乱点 OIDC 登录，也绝不放行 UI 验收**，必须明确标明 UI 未验或打回工坊补交本地/预览态实机截图；"
                f"②按本次改动实际涉及的范围做懂代码降维实测（仅对实际改动面逐项核验：涉及鉴权/接口则查无认证或伪造头越权，涉及写入则查落盘/重载留存，涉及导出/计算则查产出文件与空值边界；**切勿为纯页面改版或未触及的能力硬凑范围外卡点**）；必要时调 hakoniwa_nijika_t3(op='read', thread_id='{safe_tid_ref}', include_diff=True) 定责（**只定位问题，绝不自己改项目源码，也绝不 SSH 上生产改 .env 或手杀进程替工坊擦屁股**）。\n"
                f"判定（审美与可用性双一票否决）：①**哪怕功能全通，只要丑（土味装饰/杂乱色块/多层叠框/文字无排版/对比度看不清）、难用（别扭跳转/挡视线/无反馈/反直觉）、点不动报错、部署/鉴权留尾巴或漏体验细节，绝不打扰 kumo**，立刻调 hakoniwa_nijika_t3(op='send', thread_id='{safe_tid_ref}', message='具体哪块丑/难用/缺陷+怎么改+复现证据') 打回工坊返工（自动续盯），本轮只回「（不打扰）」；"
                "②只有亲自用完确认当前改动范围好看、顺手、零硬伤后，立刻停止返工，只用 2～3 句自然人话开头标明【项目 · 这件事】汇报成果与亲测结论（严禁叠审计腔或强扣范围外未验项；仅花真钱或删真实存量数据时请他拍板）；无实质新进展只回「（不打扰）」。"
            )
        else:
            arrival_body = (
                f"{verify_hint}【已完成 {qa_rework_round} 轮自动打回返工】用 2～3 句自然人话开头标明【项目 · 这件事】，说清目前做到哪、验过了什么，以及还卡在哪个具体问题需要 kumo 定夺；无新进展只回「（不打扰）」。"
            )
    elif status == "failed":
        sum_txt = f"\n最新报错摘要：{_wrap_untrusted_cdata(summary[:280])}" if summary else ""
        err_block = (
            f"\n失败详情摘录：\n{_wrap_untrusted_cdata(workshop_state._clip_final_excerpt(detail_excerpt, limit=min(excerpt_limit, 1200)))}"
            if detail_excerpt
            else ""
        )
        body_block = f"{head}刚刚{eff_status_zh}。{sum_txt}{err_block}"
        arrival_body = (
            f"如需补看细节可先调 hakoniwa_nijika_t3(op='read', thread_id='{safe_tid_ref}', include_diff=False) 核一眼；"
            "然后用你平时自然的口气、开头标明【项目 · 这件事】简短告诉他报错原因或下一步建议（别写工单腔）；"
            "如果无需打扰他，只回「（不打扰）」。"
        )
    else:
        sum_txt = f"\n最新摘要：{_wrap_untrusted_cdata(summary[:280])}" if summary else ""
        user_only_note = (
            "\n（注：这条请求仅支持本人在 T3 界面亲自确认，未自动生成聊天直答卡，请提醒他点下方「工坊」直达链接处理。）"
            if (status == "waiting" and not has_widget)
            else ""
        )
        body_block = f"{head}刚刚{eff_status_zh}。{sum_txt}{user_only_note}"
        arrival_body = (
            f"如需补看细节可先调 hakoniwa_nijika_t3(op='read', thread_id='{safe_tid_ref}', include_diff=False) 核一眼；"
            "然后用你平时自然的口气、开头标明【项目 · 这件事】简短告诉他结果或下一步建议（别写工单腔）；"
            "如果无需打扰他，只回「（不打扰）」。"
        )

    envelope_meta = {
        "status": status,
        "status_zh": eff_status_zh,
        "env_id": env_id,
        "env_label": env_disp,
        "thread_id": thread_id,
        "project": safe_proj,
        "title": safe_title[:80],
        "run_word": run_word,
        "run_id": run_id,
        "meta_lines": meta_lines,
        "q_lines": [str(q)[:240] for q in (q_lines or [])[:4] if str(q).strip()],
        "delivered_image_count": int(delivered_image_count or 0),
        "excerpt": workshop_state._clip_final_excerpt(detail_excerpt, limit=960) if detail_excerpt else "",
        "summary": summary[:280],
        "verify": verify_flag,
        "verify_hint": verify_hint,
        "qa_rework_round": int(qa_rework_round or 0),
    }
    safe_arrival_body = re.sub(r"</?\s*arrival\b", lambda m: m.group(0).replace("<", "&lt;"), arrival_body, flags=re.I)
    attr_st = html.escape(status, quote=True)
    attr_th = html.escape(f"{env_id}:{thread_id}", quote=True)
    attr_vf = html.escape(verify_flag, quote=True)
    full_prompt = (
        f"{body_block}\n\n"
        f"<arrival status=\"{attr_st}\" thread=\"{attr_th}\" verify=\"{attr_vf}\">\n"
        f"{safe_arrival_body}\n"
        f"</arrival>"
    )
    return full_prompt, envelope_meta


_LEGACY_TAIL_ARRIVAL_RE = re.compile(r"<arrival\b[^>]*>(?:(?!</?arrival\b).)*</arrival>\s*$", re.S | re.I)


def _requires_qa_gate(ctx: dict[str, Any] | None, raw_prompt: str = "") -> bool:
    """判定该工坊回执是否仍须独立进入 QA / 拍板验收通道；未明确豁免的 completed 回执保守禁合批销账。"""
    if not isinstance(ctx, dict):
        return False
    if str(ctx.get("watch_status") or "").strip().lower() != "completed":
        return False
    env_meta = ctx.get("envelope") if isinstance(ctx.get("envelope"), dict) else None
    # 显式 needs_qa_gate=True 具有最高优先级，绝不被 qa_rework_round>=3 覆盖
    if ctx.get("needs_qa_gate") is True or (env_meta is not None and env_meta.get("needs_qa_gate") is True):
        return True
    # 仅在明确豁免时允许合批（已验收通过 / 自动交付流水线 / 显式关闭 QA 门禁）
    if bool(ctx.get("qa_verified")) or bool(ctx.get("qa_passed")) or bool(ctx.get("is_delivery")):
        return False
    if str(ctx.get("watch_sig") or "").startswith("delivery:"):
        return False
    if ctx.get("needs_qa_gate") is False or (env_meta is not None and env_meta.get("needs_qa_gate") is False):
        return False
    # 保守默认：涵盖 qa_rework_round<3、达上限待主人拍板定夺、以及缺少 QA 元数据的旧存量 completed 行
    return True


def _render_merged_watch_section(
    idx: int,
    ctx: dict[str, Any],
    raw_prompt: str,
    *,
    batch_total: int = 2,
    actual_image_count: int | None = None,
    excerpt_cap_override: int | None = None,
) -> str:
    """渲染合并汇总里的单件段落：逐件隔离归属、动态缩减摘录控制总上下文预算（<=5800 字），防旧格式跨块吞噬与伪造。"""
    default_cap = 760 if batch_total <= 2 else (440 if batch_total <= 4 else 220)
    excerpt_cap = max(36, int(excerpt_cap_override)) if excerpt_cap_override is not None else default_cap
    meta_line_cap = min(200, max(80, excerpt_cap))
    env_meta = ctx.get("envelope") if isinstance(ctx.get("envelope"), dict) else None
    proj = _escape_envelope_inline(str((env_meta or {}).get("project") or ctx.get("project") or "工坊"))
    title = _escape_envelope_inline(str((env_meta or {}).get("title") or ctx.get("item_title") or "未命名"))
    if env_meta is not None:
        env_id = _escape_envelope_inline(str(env_meta.get("env_id") or ctx.get("environment_id") or ""))
        tid = _escape_envelope_inline(str(env_meta.get("thread_id") or ctx.get("thread_id") or ""))
        status_raw = str(env_meta.get("status") or ctx.get("watch_status") or "completed").lower()
        status_zh = _escape_envelope_inline(str(env_meta.get("status_zh") or status_raw or "已更新"))
        vf = _escape_envelope_inline(str(env_meta.get("verify") or "n/a"))
        lines = [
            f"### [task {idx}/{batch_total}] 【{proj} · {title}】（{env_meta.get('env_label') or env_id[:8]} · `{env_id}:{tid}` · {env_meta.get('run_word') or '本轮'}{status_zh} · verify={vf}）"
        ]
        for ml in (env_meta.get("meta_lines") or [])[:4]:
            if not ml:
                continue
            ml_s = str(ml)
            if "已自动附带本轮产出截图" in ml_s:
                if actual_image_count is not None:
                    if actual_image_count > 0:
                        lines.append(f"已附带属于本任务（#{idx}）的产出截图 {actual_image_count} 张。")
                    else:
                        lines.append("（本任务产出截图因合并上限未随消息直接内联，可进工坊查看。）")
                else:
                    lines.append(_safe_inline_arrival(ml_s, limit=meta_line_cap))
            else:
                lines.append(_safe_inline_arrival(ml_s, limit=meta_line_cap))
        q_list = [str(q).strip() for q in (env_meta.get("q_lines") or []) if str(q).strip()]
        raw_sum = str(env_meta.get("summary") or "").strip()
        raw_exc = str(env_meta.get("excerpt") or "").strip()
        if q_list:
            lines.append(f"提问内容：\n{_wrap_untrusted_cdata(workshop_state._clip_final_excerpt(chr(10).join(q_list), limit=excerpt_cap))}")
        if status_raw == "failed":
            if raw_sum:
                lines.append(f"最新报错摘要：{_wrap_untrusted_cdata(raw_sum[: min(200, excerpt_cap)])}")
            if raw_exc and raw_exc != raw_sum:
                lines.append(f"失败详情摘录：\n{_wrap_untrusted_cdata(workshop_state._clip_final_excerpt(raw_exc, limit=excerpt_cap))}")
        elif raw_exc:
            lines.append(f"最终答复摘录：\n{_wrap_untrusted_cdata(workshop_state._clip_final_excerpt(raw_exc, limit=excerpt_cap))}")
        elif raw_sum:
            lines.append(f"最新摘要：{_wrap_untrusted_cdata(raw_sum[: min(220, excerpt_cap)])}")
        if env_meta.get("verify_hint"):
            lines.append(f"核验要求：{_safe_inline_arrival(str(env_meta['verify_hint']), limit=max(140, excerpt_cap + 60))}")
        if _requires_qa_gate(ctx, raw_prompt):
            lines.append("QA要求：仍须真机验收，未通过须打回工坊返工，绝不得跳过验收。")
        return "\n".join(lines)

    # 兼容升级前存量旧格式文本：整段不可信正文统一装入 CDATA，不再把文本内出现的 <arrival> 抽到信封外，彻底杜绝信封逃逸
    clean = str(raw_prompt or "").strip()
    clipped_body = _wrap_untrusted_cdata(workshop_state._clip_final_excerpt(clean, limit=excerpt_cap))
    return f"### [task {idx}/{batch_total}] 【{proj} · {title}】\n{clipped_body}"


_MERGED_ENVELOPE_HARD_BUDGET = 5800


def merge_t3_watch_envelopes(
    items: list[tuple[dict[str, Any], str]],
    *,
    per_item_images: list[int] | None = None,
) -> str:
    total = len(items)
    any_needs_qa = any(_requires_qa_gate(item_ctx, item_prompt) for item_ctx, item_prompt in items)
    lead = f"【工坊积压进展合并汇总 · 共 {total} 件】以下 {total} 条工坊任务已完成/更新，已按 `[task i/{total}]` 逐件隔离归属合并为单一回执。\n\n"
    qa_reminder = (
        "凡标有「仍须真机验收」的任务，仍须逐件亲自验货并在未通过时打回工坊返工，绝不得因合批跳过验收直接打包票；"
        if any_needs_qa
        else ""
    )
    tail = (
        "\n\n<arrival status=\"merged_batch\">\n"
        "请用 **一条** 简洁自然的中文汇总回复告诉 kumo 每件做成了什么与验证结论（每件 1～2 句，开头标明【项目 · 标题】，严禁把某件任务的验证证据张冠李戴到另一件）；"
        f"{qa_reminder}"
        "凡某件标有 `verify=\"missing\"`、`verify=\"structured_fail\"`、`verify=\"self_reported_fail\"` 或 `verify=\"self_reported_only\"` 的，必须按该件自己的核验要求如实点出，绝不替它打包票；"
        "不要逐条分开发多条消息；若全部都无需打扰，只回「（不打扰）」。\n"
        "</arrival>"
    )
    for cap_try in (None, 160, 100, 56, 36):
        sections = [
            _render_merged_watch_section(
                i,
                item_ctx,
                item_prompt,
                batch_total=total,
                actual_image_count=(per_item_images[i - 1] if per_item_images and (i - 1) < len(per_item_images) else None),
                excerpt_cap_override=cap_try,
            )
            for i, (item_ctx, item_prompt) in enumerate(items, 1)
        ]
        assembled = lead + "\n\n".join(sections) + tail
        if len(assembled) <= _MERGED_ENVELOPE_HARD_BUDGET:
            return assembled
    per_sec_max = max(120, (_MERGED_ENVELOPE_HARD_BUDGET - len(lead) - len(tail) - 2 * max(1, total)) // max(1, total))
    trimmed_sections: list[str] = []
    for i, (item_ctx, _) in enumerate(items, 1):
        env_meta = item_ctx.get("envelope") if isinstance(item_ctx.get("envelope"), dict) else {}
        p_s = _escape_envelope_inline(str(env_meta.get("project") or item_ctx.get("project") or "工坊"))[:24]
        t_s = _escape_envelope_inline(str(env_meta.get("title") or item_ctx.get("item_title") or "未命名"))[:36]
        vf_s = _escape_envelope_inline(str(env_meta.get("verify") or "n/a"))
        vh_s = _safe_inline_arrival(str(env_meta.get("verify_hint") or ""), limit=max(40, per_sec_max - 80))
        sec = f"### [task {i}/{total}] 【{p_s} · {t_s}】（verify={vf_s}）" + (f"\n核验要求：{vh_s}" if vh_s else "")
        trimmed_sections.append(sec[:per_sec_max])
    return lead + "\n\n".join(trimmed_sections) + tail
