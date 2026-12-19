"""认知共进化、问题发现与来源隔离协同层（Wave 14–15）。

不新建独立平台、不增加工具总数、不建新表：
- 为 HTTP 路由（records_http.py）与虹夏 MCP 现有工具（hakoniwa_nijika_insight）提供统一协同服务；
- 统一收集非封存跨领域语料（严守 include_sealed=False，剔除画像/偏好项目），并按来源严格分轨：
  * ground_truth：真实目标、人类原创摘抄、真实经历、年轮已核实/决定记录；
  * amber_seed：存入「灵感琥珀」的未验证灵感/假设（保留原始 source_ref 与日期，禁止冒充现实、禁止琥珀互配）；
- 为虹夏在日常对话中按需调用 prism / spark / question / jp_shift / keep_idea 提供克制脚手架。
"""

from __future__ import annotations

from datetime import date
from typing import Any

from . import clock, domains, jp_clinic, knowledge_prism
from .auth import Principal
from .brain.llm import load_config as load_llm_config

_GROUND_NENRIN_CATS = frozenset({"decision", "verified", "constraint"})


async def collect_non_sealed_corpus(conn: Any, sealer: Any, nenrin: Any = None) -> list[dict[str, str]]:
    """收集用于认知透视、问题发现与创造性发现的非封存个人素材（带严格来源标记，严禁解密 sealed 列）。"""
    corpus: list[dict[str, str]] = []
    for name, dom_prefix in (("goals", "目标"), ("excerpts", "摘抄"), ("life_events", "经历")):
        c = domains.COLLECTIONS.get(name)
        if c is None or c.sealed:
            continue
        rows = await domains.list_items(conn, c, sealer, limit=14, include_sealed=False)
        for r in rows:
            on_date = str(r.get("on_date") or r.get("updated_at") or r.get("created_at") or "")[:10]
            if name == "goals":
                txt = "：".join(x for x in (str(r.get("title") or "").strip(), str(r.get("why") or "").strip()) if x)
                area = str(r.get("area") or "长期").strip()
                dom = f"{dom_prefix}·{area}"
                prov = "ground_truth"
                src = f"真实目标 · {area}"
            elif name == "excerpts":
                txt = str(r.get("text") or "").strip()
                tag_str = str(r.get("tags") or "")
                raw_src = str(r.get("source_ref") or "").strip()
                if "灵感琥珀" in tag_str:
                    dom = "灵感琥珀"
                    prov = "amber_seed"
                    src = raw_src or "灵感琥珀 · 未验证旧念头"
                else:
                    dom = f"{dom_prefix}·{tag_str or raw_src or '阅读'}"
                    prov = "ground_truth"
                    src = raw_src or "个人摘抄"
            else:
                txt = str(r.get("title") or "").strip()
                kind = str(r.get("kind") or "历程").strip()
                dom = f"{dom_prefix}·{kind}"
                prov = "ground_truth"
                src = f"真实经历 · {kind}"
            if txt:
                corpus.append({
                    "domain": dom[:28],
                    "text": txt[:240],
                    "provenance": prov,
                    "source_ref": src[:80],
                    "on_date": on_date,
                })
    if nenrin is not None:
        try:
            raw = await nenrin.call_tool("search_facts", query="决定 原则 体验 设计 思路 机制 实测", limit=14)
            facts = (raw.get("facts") if isinstance(raw, dict) else raw) or []
            for f in facts:
                if not isinstance(f, dict):
                    continue
                proj = str(f.get("project") or "").strip()
                if not proj or "画像" in proj or "偏好" in proj:
                    continue
                cat = str(f.get("category") or "").strip().lower()
                if cat not in _GROUND_NENRIN_CATS:
                    continue
                txt = str(f.get("text") or "").strip()
                if txt:
                    ev_date = str(f.get("evidence_date") or f.get("updated_at") or "")[:10]
                    corpus.append({
                        "domain": f"项目·{proj}"[:28],
                        "text": txt[:220],
                        "provenance": "ground_truth",
                        "source_ref": f"年轮·{proj}({cat})"[:80],
                        "on_date": ev_date,
                    })
        except Exception:  # noqa: BLE001
            pass
    return corpus


async def collect_evolution_corpus(
    conn: Any,
    sealer: Any,
    nenrin: Any = None,
    *,
    topic: str = "",
) -> list[dict[str, str]]:
    """收集用于「思想演进与理解变化」的跨时间线非封存记录（含目标章节 goal_logs 与定向年轮事实，严守 include_sealed=False）。"""
    corpus = await collect_non_sealed_corpus(conn, sealer, nenrin)
    seen: set[str] = {it["text"][:80] for it in corpus}
    c_logs = domains.COLLECTIONS.get("goal_logs")
    if c_logs is not None and not c_logs.sealed:
        rows = await domains.list_items(conn, c_logs, sealer, limit=24, include_sealed=False)
        for r in rows:
            txt = str(r.get("note") or "").strip()
            if not txt or txt[:80] in seen:
                continue
            seen.add(txt[:80])
            corpus.append({
                "domain": "目标章节",
                "text": txt[:240],
                "provenance": "ground_truth",
                "source_ref": "目标推进章节",
                "on_date": str(r.get("on_date") or r.get("created_at") or "")[:10],
            })
    clean_topic = (topic or "").strip()[:120]
    if nenrin is not None and clean_topic:
        try:
            raw = await nenrin.call_tool("search_facts", query=clean_topic, limit=16)
            facts = (raw.get("facts") if isinstance(raw, dict) else raw) or []
            for f in facts:
                if not isinstance(f, dict):
                    continue
                proj = str(f.get("project") or "").strip()
                if not proj or "画像" in proj or "偏好" in proj:
                    continue
                cat = str(f.get("category") or "").strip().lower()
                if cat not in _GROUND_NENRIN_CATS:
                    continue
                txt = str(f.get("text") or "").strip()
                if not txt or txt[:80] in seen:
                    continue
                seen.add(txt[:80])
                ev_date = str(f.get("evidence_date") or f.get("updated_at") or "")[:10]
                corpus.append({
                    "domain": f"项目·{proj}"[:28],
                    "text": txt[:240],
                    "provenance": "ground_truth",
                    "source_ref": f"年轮·{proj}({cat})"[:80],
                    "on_date": ev_date,
                })
        except Exception:  # noqa: BLE001
            pass
    return corpus


def split_corpus_by_provenance(
    corpus: list[dict[str, str]],
    *,
    max_ground: int = 24,
    max_amber: int = 4,
) -> tuple[list[dict[str, str]], list[dict[str, str]]]:
    """物理分轨：将真实记录（ground_truth）与未验证旧灵感（amber_seed）彻底分开，防止 AI 自引用漂移。"""
    ground: list[dict[str, str]] = []
    amber: list[dict[str, str]] = []
    for it in corpus or []:
        if not (it.get("text") or "").strip():
            continue
        prov = str(it.get("provenance") or "").strip().lower()
        is_amber = prov == "amber_seed" or (not prov and str(it.get("domain") or "").strip() == "灵感琥珀")
        if is_amber:
            if len(amber) < max_amber:
                amber.append({**it, "provenance": "amber_seed"})
        else:
            if len(ground) < max_ground:
                ground.append({**it, "provenance": "ground_truth"})
    return ground, amber


async def save_idea_amber(
    conn: Any,
    sealer: Any,
    *,
    title: str,
    body: str,
    actor: str,
    on_date: date,
    epistemic_level: str = "inspiration",
    mechanism: str = "",
    source_ref: str = "",
    via: str = "mcp",
) -> dict[str, Any]:
    """把暂时用不上但闪光的未验证假设/灵感/问题温和留存到既有 excerpts 表（绝不进待办、保留未验证来源）。"""
    clean_title = (title or "").strip()[:80]
    clean_body = (body or "").strip()[:1200]
    if not clean_title and not clean_body:
        raise ValueError("先写一句想留存的灵感、假设或问题")
    lvl_norm = (epistemic_level or "").strip().lower()
    if lvl_norm == "hypothesis":
        level_zh = "待验假设"
        ep_out = "hypothesis"
    elif lvl_norm == "question":
        level_zh = "未解之问"
        ep_out = "question"
    else:
        level_zh = "未验证灵感"
        ep_out = "inspiration"
    full_text = f"【{clean_title}】{clean_body}" if clean_title and clean_title not in clean_body else (clean_body or clean_title)
    tags_parts = ["灵感琥珀", level_zh]
    if mechanism.strip():
        tags_parts.append(mechanism.strip()[:20])
    raw_src = (source_ref or "").strip()
    if raw_src and ("未验证" in raw_src or "待验" in raw_src or "未解" in raw_src):
        clean_src = raw_src
    elif raw_src:
        clean_src = f"{raw_src} · {level_zh}"
    else:
        clean_src = f"思想火花 · {level_zh}"
    c = domains.get_collection("excerpts")
    payload = {
        "on_date": on_date.isoformat(),
        "text": full_text[:1500],
        "source_ref": clean_src[:120],
        "tags": ",".join(dict.fromkeys(tags_parts)),
    }
    item = await domains.create(conn, c, payload, sealer, actor, via)
    return {
        "ok": True,
        "id": item["id"],
        "collection": "excerpts",
        "tags": payload["tags"],
        "source_ref": payload["source_ref"],
        "epistemic_level": ep_out,
        "note": "已存入灵感琥珀（excerpts，保留未验证来源，不建待办、不催进度，日后遇到新现实证据时可被照亮或推翻）。",
    }


async def _recent_jp_echo(conn: Any, sealer: Any) -> dict[str, str] | None:
    """读取最近一条日语练习原句，供虹夏在对话里顺手提供跨场迁移回声（非私密 goal_logs）。"""
    c = domains.COLLECTIONS.get("goal_logs")
    if c is None or c.sealed:
        return None
    rows = await domains.list_items(conn, c, sealer, limit=25, include_sealed=False)
    for r in rows:
        note = str(r.get("note") or "")
        if "原句：" not in note:
            continue
        for prefix in ("复述：", "原句："):
            for ln in note.splitlines():
                if ln.startswith(prefix) and ln[len(prefix):].strip():
                    return {"on_date": str(r.get("on_date") or "")[:10], "phrase": ln[len(prefix):].strip()[:80]}
    return None


async def run_synergy_op(
    st: Any,
    who: Principal,
    *,
    op: str,
    query: str = "",
    mode: str = "auto",
    text: str = "",
    facet: str = "",
) -> dict[str, Any]:
    """虹夏现有 hakoniwa_nijika_insight 工具的协同子动作：prism | spark | question | evolution | jp_shift | keep_idea。"""
    act = (op or "").strip().lower()
    embed_url = str(getattr(getattr(st, "settings", None), "embed_url", "") or "")
    today_d = (
        st.brain.today_fn()
        if hasattr(st, "brain") and hasattr(st.brain, "today_fn")
        else clock.today(getattr(getattr(st, "settings", None), "tz", None))
    )

    if act == "keep_idea":
        async with st.pool.acquire() as conn:
            return await save_idea_amber(
                conn,
                st.sealer,
                title=(query or "").strip(),
                body=(text or "").strip(),
                actor=who.actor,
                on_date=today_d,
                epistemic_level=(facet or "inspiration").strip(),
                mechanism=(mode if mode and mode != "auto" else ""),
                via="mcp",
            )

    cfg = None
    corpus: list[dict[str, str]] = []
    jp_echo: dict[str, str] | None = None
    async with st.pool.acquire() as conn:
        try:
            cfg = await load_llm_config(conn, st.sealer)
        except Exception:  # noqa: BLE001
            cfg = None
        if act in ("prism", "spark", "question"):
            corpus = await collect_non_sealed_corpus(conn, st.sealer, getattr(st, "nenrin", None))
        elif act == "evolution":
            corpus = await collect_evolution_corpus(conn, st.sealer, getattr(st, "nenrin", None), topic=(query or text or "").strip())
        elif act == "jp_shift":
            jp_echo = await _recent_jp_echo(conn, st.sealer)

    if act == "prism":
        topic = (query or text or "").strip()
        if not topic:
            raise ValueError("prism 模式需要提供想讲透的主题（query）")
        facet_clean = (facet or "").strip()
        ask_check = facet_clean.lower() == "check"
        extra_q = "；".join(x for x in ((text if query else "").strip(), "" if ask_check else facet_clean) if x)
        out = await knowledge_prism.explain_concept(
            cfg,
            topic=topic,
            question=extra_q,
            mode=(mode or "auto").strip(),
            personal_corpus=corpus,
            embed_url=embed_url,
            include_check=ask_check,
        )
        return {
            "ok": True,
            **out,
            "guidance": "请用虹夏自己的自然口吻讲透，可顺手点出最易翻车的直觉误区，不照念 JSON、不硬套类比模板，除非用户主动想自检否则不塞考题。",
        }

    if act == "spark":
        out = await knowledge_prism.generate_sparks(
            cfg,
            corpus=corpus,
            focus=(query or text or "").strip(),
            mode=(mode or "auto").strip(),
            embed_url=embed_url,
        )
        return {
            "ok": True,
            **out,
            "guidance": "区分事实发现轨与开放推演轨：事实发现严守真实记录；开放推演（open_wild/speculate）允许组合未验证假设但必须明示「非已核实现实」；若 worth_surfacing 为 false 就不硬推；不强迫转待办。",
        }

    if act == "question":
        out = await knowledge_prism.discover_questions(
            cfg,
            corpus=corpus,
            focus=(query or text or "").strip(),
            embed_url=embed_url,
        )
        return {
            "ok": True,
            **out,
            "guidance": "若 worth_surfacing 为 false，安静陪伴或顺着聊即可，绝不硬凑伪问题；若为 true，只用自然口吻抛最值得想的 1 个新问题（允许单一领域深层追问与新解释视角），不做考官。",
        }

    if act == "evolution":
        topic = (query or text or "").strip()
        if not topic:
            raise ValueError("evolution 模式需要提供想回看演变的主题（query）")
        out = await knowledge_prism.trace_thought_evolution(
            cfg,
            topic=topic,
            corpus=corpus,
            embed_url=embed_url,
        )
        return {
            "ok": True,
            **out,
            "guidance": "帮他看清想法的前后变化（区分判断标准变化 vs 事实更新）以及旧念头与新知识的连线；不打分、不凭单次回答判定掌握、绝不把灵感琥珀说成既定事实；若 worth_surfacing=false 就坦诚说跨时间节点记录不足。",
        }

    if act == "jp_shift":
        draft = (query or "").strip()
        if not draft:
            raise ValueError("jp_shift 模式需要提供用户当前的日语说法或关键词（query）")
        out = await jp_clinic.analyze_jp_expression(
            cfg,
            situation=(text or "").strip(),
            user_draft=draft,
            audience=(facet or "").strip(),
        )
        return {
            "ok": True,
            **out,
            **({"recent_transfer_echo": jp_echo} if jp_echo else {}),
            "guidance": "保留通用表达的社交安全垫价值（先肯定 keep_when），点出不同听者的理解差异再给换挡选项，不做打分或催打卡。",
        }

    raise ValueError(f"不支持的协同动作：{act}")
