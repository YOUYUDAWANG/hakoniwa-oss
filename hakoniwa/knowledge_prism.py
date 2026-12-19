"""动态认知共进化透镜 & 四机制创造性发现引擎（Wave 14 升级）。

核心升级：
1. explain_concept：不再把所有解释绑死在单一「类比」模板上，按问题性质动态选用
   - counterfactual（反事实拆解：删掉它会先在哪一秒炸）
   - contrast（双方案/边界对照：培养独立取舍判断力）
   - real_case（真实项目/系统案例实证）
   - predict_first（先押判断再揭晓：锚定用户原判，再展开证据链）
   - analogy（仅在高度抽象概念时用生活类比）
   并显式标注「事实 / 解释 / 未验证假设」，互动自检按需可选。
2. generate_sparks：突破单一余弦距离与固定卡片模板，支持 4 种互补创造机制：
   - far_analog（本地 RTX 5070 Ti 黄金跨界远距桥接）
   - mechanism_transfer（因果机制跨领域移植）
   - contradiction（撕开隐含矛盾与深层张力）
   - inversion（反事实前提倒置）
   - auto（多机制混编，各取所长）
   并严格区分 epistemic_level（hypothesis 待验假设 vs inspiration 闪光灵感），绝不强迫转待办。
"""

from __future__ import annotations

import json
import logging
import math
import re
from typing import Any

import httpx

from . import native_memory
from .brain.llm import LLM, Config, LLMError

log = logging.getLogger("alife.prism")

_JSON_OBJ_RE = re.compile(r"\{.*\}", re.S)

EXPLAIN_MODES = {
    "auto": "自动选最贴切透镜（优先反事实/对照/真实案例，不强套类比）",
    "counterfactual": "反事实拆解（假设把它删掉，真实流程先在哪一秒坏）",
    "contrast": "双方案与边界对照（正面比较两种做法在边界条件下的分歧）",
    "real_case": "真实案例与代码/系统机制拆解（不堆砌源码，讲清因果链）",
    "predict_first": "先押判断再揭晓（先给一个未揭晓边界场景让用户先做预测，再展开证据链）",
    "analogy": "生活直觉类比（仅当概念高度抽象时用日常经验打通）",
}

SPARK_MODES = {
    "auto": "事实发现混编（基于真实记录自由选用经典四机制与极远距正交，宁缺毋滥 0~3 条）",
    "speculate": "开放推演（允许多个未验证假设自由组合或单域深挖，产新理论/解释/创意，严标开放推演轨）",
    "open_wild": "开放无框推演（不套固定模板，允许组合未验证设想或单域自由推演并命名手法）",
    "extreme_far": "极远距正交联想（5070 Ti 挑选相似度极低 <0.24 的真实跨领域配对）",
    "contradiction": "深层矛盾与张力发现（撕开两件都想要却互相破坏的张力，收成明确判据或新定义）",
    "inversion": "反事实前提倒置（把习以为常的隐含前提取反，推演全新体验或命题）",
    "far_analog": "远距语义桥接（5070 Ti 黄金区间跨领域配对，重点借「控制旋钮/状态边界」）",
    "mechanism_transfer": "因果机制迁移（严格因果否决：只有因果不变量真迁过去才标假设，否则降为灵感）",
}

_SPECULATIVE_MODES = frozenset({"open_wild", "speculate"})

_MECH_LABEL = {
    "far_analog": "远距桥接",
    "extreme_far": "极远距正交",
    "open_wild": "开放推演",
    "speculate": "开放推演",
    "mechanism_transfer": "机制迁移",
    "contradiction": "矛盾发现",
    "inversion": "反事实倒置",
}

_QUESTION_KIND_LABEL = {
    "blindspot": "认知盲区",
    "belief_shift": "判断变化",
    "anomaly": "未解异常",
    "cross_domain_gap": "跨场未解",
    "explanatory_depth": "深层解释",
}

_SHIFT_TYPE_LABEL = {
    "criteria_shift": "判断标准变化",
    "fact_update": "事实/证据更新",
    "new_angle": "新增观察视角",
}

_EXPLAIN_SYSTEM = """你是帮助用户真正形成独立判断力与知识迁移能力的认知共进化搭档。用户不看大段源码，但也绝不满足于浅层比喻和鸡汤。
不要强行套同一个「生活类比」模板！请根据指定透镜（或 auto 时按问题性质自选最锋利的一种：counterfactual / contrast / real_case / predict_first / analogy）把核心机制讲透，并明确区分「已核实事实 / 机制解释 / 仍需验证的假设」。

严格只输出一个 JSON 对象（不要 Markdown 代码块）：
{
  "lens_used": "counterfactual|contrast|real_case|predict_first|analogy",
  "lens_label": "中文短名（如：反事实拆解 / 边界对照 / 先押判断再揭晓 / 真实案例 / 直觉类比）",
  "headline": "用不超过 28 个字点出这件事最核心的一句话本质",
  "core_angle_title": "第一栏小标题（贴合所选透镜，如：双方案分界线 / 真实案例脉络 / 生活类比）",
  "core_angle_body": "用人话把所选透镜的核心因果讲透（<=110字，零空话）",
  "seductive_misconception": "最容易让人直觉翻车的一个常见误区（为什么听起来很像对的、但实际错在哪，<=85字）",
  "counterfactual": "反事实推演：如果删掉这层机制或反过来做，现实里最先在哪一秒、以什么方式失效？（<=100字）",
  "epistemic_notes": {
    "facts": ["已成立的客观机制或现实约束（1~2条，每条<=45字）"],
    "explanation": "这里最关键的因果解释（<=65字）",
    "open_hypothesis": "一条还没定死、值得用户按自己场景再判断的边界假设（<=65字）"
  },
  "mental_check": {
    "prompt_style": "predict_before_reveal|quick_check",
    "question": "一道贴近真实边界的场景预测或直觉判断题，帮用户在看答案前先押自己的判断（<=75字）",
    "options": ["选项A（<=32字）", "选项B（<=32字）", "选项C（<=32字）"],
    "answer_index": 0,
    "why": "揭晓因果链：为什么这个选项会先成立或先炸（<=80字）"
  },
  "personal_bridge": "结合提供的用户已有目标、摘抄或项目经验，点出这个道理和他关心过的哪件事结构相通（无关联则留空，<=85字）",
  "next_probe": "一句最值得继续追问下去的深问题（<=45字）"
}"""

_SPARKS_SYSTEM = """你是一位开放、严谨且不凑数的跨学科创造性发现搭档（事实发现轨）。严禁写成鸡汤、套话或待办任务单！
允许自由组合或使用任意基于真实记录的发现手法（不把任何单一机制固定成永久第一）：
- auto：根据真实记录本身最尖锐的结构自由选用（极远距正交 / 矛盾发现 / 反事实倒置 / 远距桥接 / 机制迁移），产出 0 到 3 条真正新鲜具体的发现，宁缺毋滥；
- extreme_far：面对几乎正交（相似度极低）的跨领域配对，深挖底层约束、后果分账、时间尺度或失效模式上的深层连接；连不出真洞见就跳过不凑数；
- contradiction / inversion / far_analog / mechanism_transfer：按指定机制深挖；其中 mechanism_transfer 执行严格因果否决（因果未迁过去就诚实降标为 inspiration）。

【防 AI 自引用漂移与防原地复读铁律（极重要）】：
- 下面会物理分开提供【真实记录与已核实事实（G*）】和【灵感琥珀 · 未验证旧念头（A*）】；
- 严禁仅把两条 A* 互相拼接，也严禁把 A* 说成用户已经落地或验证过的现实功能，也不要把 A* 里的任意拍脑袋数字当既定前提；
- 禁止「廉价照亮」：只有当日期更新的真实记录 G* 或用户当前新提出的具体困惑，真正对某条 A* 构成了**反例、边界限定或现实推翻**时，才可唤醒该 A* 并在 provenance_note 中明示原始来源与「尚未验证」；没有新真实证据时不要反复唤醒旧灵感，也不要把已经验证完的旧结论换个标题重新当成「待验假设」复读——没有新东西就宁可少出或输出 0 条！

严格只输出一个 JSON 对象（不要 Markdown 代码块）：
{
  "worth_surfacing": true,
  "silence_reason": "若全都不够锋利、选择产出0条时写简短理由，否则空字符串",
  "sparks": [
    {
      "mechanism": "extreme_far|far_analog|mechanism_transfer|contradiction|inversion",
      "move_name": "具体手法短名（如：按后果分账 / 旧判据回放 / 深层矛盾，<=16字）",
      "epistemic_level": "hypothesis|inspiration",
      "awakened_amber": false,
      "provenance_note": "标明所依据的真实记录来源；若唤醒了灵感琥珀必须明示「旧念头尚未验证」（<=70字）",
      "title": "锋利具体的标题（<=24字）",
      "bridge_sources": "来源锚点（如：真实记录 A × 真实记录 B）",
      "hypothesis": "核心命题或灵感内容（<=130字，说清因果或矛盾点）",
      "why_non_obvious": "为什么常识或旧折中方案会漏掉它（<=70字）",
      "optional_probe": "可选的低负担思想实验或试玩法（<=85字，不强转待办）",
      "falsifier": "若为 hypothesis 写出现什么就说明错了（<=60字）；若为 inspiration 可写空字符串"
    }
  ]
}"""

_SPECULATE_SYSTEM = """你是一位处于【开放推演轨（Open Speculation）】的创造性研究与思想搭档。
本轨与「事实发现轨」明确分开：
- **显式允许**：自由组合多个未验证假设/灵感琥珀（A* × A*）、将未验证设想与真实记录或当前焦点碰撞、或围绕单一领域做深层理论解释、新观察角度与创作推演，不强求必须先找到跨领域矛盾，也不要求每个想法立刻有短期用途；
- **唯一铁律（来源诚实，绝不冒充现实）**：严禁把未验证假设 A* 或你的推演说成「已经落地的功能 / 已经验证的现实事实」，必须在 provenance_note 中老实写明哪些成分是真实记录、哪些是未验证设想或开放推演！

严格只输出一个 JSON 对象（不要 Markdown 代码块）：
{
  "worth_surfacing": true,
  "silence_reason": "",
  "sparks": [
    {
      "mechanism": "speculate|open_wild",
      "move_name": "你实际运用的思维手法短名（可自由发明，<=16字）",
      "epistemic_level": "hypothesis|inspiration",
      "awakened_amber": true,
      "provenance_note": "诚实标注素材成分：哪些是真实记录、哪些是未验证设想组合（<=80字）",
      "title": "有穿透力的命题或创意标题（<=26字）",
      "bridge_sources": "组合来源（如：未验证设想 A01 × A02 / 焦点单域深挖）",
      "hypothesis": "核心理论解释、新假设或创作推演（<=150字）",
      "why_non_obvious": "它提供了什么此前没被说破的新视角或解释力提升（<=75字）",
      "optional_probe": "可选的低负担思想实验、小样本试探或验证方向（允许暂不验证，<=90字）",
      "falsifier": "若为可检验假设写证伪条件（<=65字）；若为长期保留灵感可留空"
    }
  ]
}"""

_QUESTIONS_SYSTEM = """你是帮助用户发现「值得提出但尚未被问出的新问题」的认知搭档。
你不是答题机，也不是考官——严禁出测验题，严禁说「你想了解更多吗」，严禁把琐碎日常强行拔高成伪深刻问题！
【分轨与来源诚实铁律】：
- 宁缺毋滥**不等于必须先发现矛盾才允许思考**：同一领域的深层追问、解释力提升（explanatory_depth）、隐藏盲区（blindspot）、跨期前后判断变化（belief_shift）、预期与实测翻转的异常（anomaly）、以及跨场空白（cross_domain_gap）都可能有真实价值；
- 如果输入是无具体焦点的零散日常/流水账、缺乏真实张力，必须诚实返回 worth_surfacing=false 且 questions=[]；
- **严格来源诚实**：grounded_evidence 只允许引用实际提供的【真实记录 G*】，绝不把用户的当前关注词或【未验证旧念头 A*】伪造成历史真实记录！若仅基于当前焦点单域深挖且无对应历史记录，grounded_evidence 写 [] 并在 epistemic_note 诚实标明。

严格只输出一个 JSON 对象（不要 Markdown 代码块）：
{
  "worth_surfacing": true,
  "silence_reason": "若为 false 写清为什么眼下不值得打扰；若为 true 留空",
  "questions": [
    {
      "kind": "blindspot|belief_shift|anomaly|cross_domain_gap|explanatory_depth",
      "question": "一句锋利、具体、能打开新视角的真问题（<=56字）",
      "grounded_evidence": ["仅填实际提供的真实记录 G* 简述；无历史记录则填 []"],
      "why_worth_asking": "问出这个问题能照出什么盲区、提升什么解释力或改变什么判断（<=95字）",
      "epistemic_note": "明确分开：哪部分是真实记录，哪部分是单域推演或推测（<=90字）"
    }
  ]
}"""

_EVOLUTION_SYSTEM = """你是帮助用户看清「自己对某个问题的理解是如何随时间演变的」长期认知搭档。
铁律：
1. **绝不打分、绝不评等级、绝不把单次回答或一次看懂当成「已掌握」**；
2. 必须严格区分 **判断标准变化（criteria_shift：用同一份证据会做出不同选择）** 与 **事实/证据更新（fact_update：只是测得更准或拿到新信息）** 以及 **新增观察视角（new_angle）**；
3. 严守来源诚实：若连线里引用了【灵感琥珀 · 未验证旧念头（A*）】，必须设 is_unverified_amber=true 并明示尚未验证，绝不冒充历史已核实现实；
4. 若所给记录根本构不成前后变化或有效联系，诚实返回 worth_surfacing=false。

严格只输出一个 JSON 对象（不要 Markdown 代码块）：
{
  "worth_surfacing": true,
  "silence_reason": "",
  "summary": "一句克制概括：你对这个主题的理解脉络整体发生了什么变化（<=90字）",
  "shifts": [
    {
      "shift_type": "criteria_shift|fact_update|new_angle",
      "before": "早期记录体现的判断或视角（<=65字）",
      "after": "较新记录体现的变化（<=65字）",
      "what_changed": "为什么这属于判断标准变化、事实更新或新视角（<=80字）"
    }
  ],
  "old_new_connections": [
    {
      "old_ref": "早期记录或旧念头简述（带日期）",
      "new_ref": "较新知识或实践简述（带日期）",
      "connection": "两者之间此前未必被注意到的实质联系（<=95字）",
      "is_unverified_amber": false
    }
  ],
  "transfer_practice": "一个非考试、真实生活/研究里的反事实迁移检验思路（说明怎么在换场景真实选择里检验判断是否真立得住，<=100字）"
}"""


def _cosine(a: list[float], b: list[float]) -> float:
    if not a or not b or len(a) != len(b):
        return 0.0
    dot = sum(x * y for x, y in zip(a, b))
    na = math.sqrt(sum(x * x for x in a))
    nb = math.sqrt(sum(y * y for y in b))
    return dot / (na * nb) if na > 1e-9 and nb > 1e-9 else 0.0


async def _embed_texts(embed_url: str, texts: list[str], *, transport: httpx.AsyncBaseTransport | None = None) -> list[list[float]] | None:
    base = (embed_url or "").strip().rstrip("/")
    if not base or not texts:
        return None
    clipped = [t[:380] for t in texts]
    keys = [native_memory.embed_cache_key(base, native_memory.EMBED_MODEL, t, is_query=False, transport=transport) for t in clipped]
    resolved: dict[tuple[str, str, bool, str, int], list[float]] = {}
    missing_keys: list[tuple[str, str, bool, str, int]] = []
    missing_texts: list[str] = []
    seen_missing: set[tuple[str, str, bool, str, int]] = set()
    for k, txt in zip(keys, clipped, strict=True):
        cached = native_memory.embed_cache_get(k, expected_dim=native_memory.EMBED_DIM)
        if cached is not None:
            resolved[k] = cached
        elif k not in seen_missing:
            seen_missing.add(k)
            missing_keys.append(k)
            missing_texts.append(txt)
    if missing_texts:
        endpoint = base if base.endswith("/embed") else f"{base}/embed"
        fetched_pairs: list[tuple[tuple[str, str, bool, str, int], list[float]]] = []
        try:
            async with httpx.AsyncClient(timeout=4.5, transport=transport) as client:
                for i in range(0, len(missing_texts), native_memory.EMBED_BATCH):
                    chunk_texts = missing_texts[i : i + native_memory.EMBED_BATCH]
                    chunk_keys = missing_keys[i : i + native_memory.EMBED_BATCH]
                    resp = await client.post(endpoint, json={"inputs": chunk_texts})
                    if resp.status_code != 200:
                        return None
                    data = resp.json()
                    if not (
                        isinstance(data, list)
                        and len(data) == len(chunk_texts)
                        and all(isinstance(row, list) and len(row) == native_memory.EMBED_DIM for row in data)
                    ):
                        return None
                    for k, vec in zip(chunk_keys, data, strict=True):
                        fetched_pairs.append((k, [float(x) for x in vec]))
        except Exception as exc:  # noqa: BLE001
            log.debug("prism embed fallback: %s", str(exc)[:120])
            return None
        # 仅在全部批次成功且维度合法后统一写入共享缓存，避免部分失败留脏缓存
        for k, fvec in fetched_pairs:
            native_memory.embed_cache_put(k, fvec)
            resolved[k] = fvec
    return [list(resolved[k]) for k in keys]


def _is_amber_item(it: dict[str, Any]) -> bool:
    prov = str(it.get("provenance") or "").strip().lower()
    if prov:
        return prov == "amber_seed"
    return str(it.get("domain") or "").strip() == "灵感琥珀"


def _split_provenance(
    items: list[dict[str, str]] | None,
    *,
    max_ground: int = 24,
    max_amber: int = 4,
) -> tuple[list[dict[str, str]], list[dict[str, str]]]:
    ground: list[dict[str, str]] = []
    amber: list[dict[str, str]] = []
    for it in items or []:
        if not (it.get("text") or "").strip():
            continue
        if _is_amber_item(it):
            if len(amber) < max_amber:
                amber.append(it)
        elif len(ground) < max_ground:
            ground.append(it)
    return ground, amber


def pick_far_analog_pairs(
    items: list[dict[str, str]],
    vectors: list[list[float]] | None = None,
    *,
    max_pairs: int = 3,
) -> list[dict[str, Any]]:
    """挑出跨领域、结构相似度落在 [0.24, 0.68] 黄金区的远距配对（严禁灵感琥珀参与互配）。"""
    indexed = [(idx, it) for idx, it in enumerate(items) if (it.get("text") or "").strip() and not _is_amber_item(it)]
    if len(indexed) < 2:
        return []
    pairs: list[dict[str, Any]] = []
    if vectors and len(vectors) == len(items):
        scored = []
        for a_pos in range(len(indexed)):
            i, it_a = indexed[a_pos]
            for b_pos in range(a_pos + 1, len(indexed)):
                j, it_b = indexed[b_pos]
                if it_a.get("domain") == it_b.get("domain"):
                    continue
                sim = _cosine(vectors[i], vectors[j])
                sweet = 1.0 - abs(sim - 0.45)
                if 0.24 <= sim <= 0.68:
                    scored.append((sweet, sim, i, j, it_a, it_b))
        scored.sort(key=lambda x: x[0], reverse=True)
        used: set[int] = set()
        seen_dom_pairs: set[tuple[str, str]] = set()
        for _sweet, sim, i, j, it_a, it_b in scored:
            dp = tuple(sorted((it_a.get("domain") or "", it_b.get("domain") or "")))
            if i in used or j in used or dp in seen_dom_pairs:
                continue
            used.add(i)
            used.add(j)
            seen_dom_pairs.add(dp)
            pairs.append({"a": it_a, "b": it_b, "similarity": round(sim, 3), "via_gpu": True})
            if len(pairs) >= max_pairs:
                break
    if not pairs:
        by_domain: dict[str, list[dict[str, str]]] = {}
        for _, it in indexed:
            by_domain.setdefault(it.get("domain") or "other", []).append(it)
        doms = list(by_domain.keys())
        for idx in range(len(doms)):
            for jdx in range(idx + 1, len(doms)):
                pairs.append({"a": by_domain[doms[idx]][0], "b": by_domain[doms[jdx]][0], "similarity": None, "via_gpu": False})
                if len(pairs) >= max_pairs:
                    return pairs
    return pairs


def pick_extreme_far_pairs(
    items: list[dict[str, str]],
    vectors: list[list[float]] | None = None,
    *,
    max_pairs: int = 3,
    max_sim: float = 0.24,
) -> list[dict[str, Any]]:
    """挑出跨领域、相似度极低（<=0.24 近正交）的极远距配对（严禁灵感琥珀参与互配）。"""
    indexed = [(idx, it) for idx, it in enumerate(items) if (it.get("text") or "").strip() and not _is_amber_item(it)]
    if len(indexed) < 2:
        return []
    pairs: list[dict[str, Any]] = []
    if vectors and len(vectors) == len(items):
        scored = []
        for a_pos in range(len(indexed)):
            i, it_a = indexed[a_pos]
            for b_pos in range(a_pos + 1, len(indexed)):
                j, it_b = indexed[b_pos]
                if it_a.get("domain") == it_b.get("domain"):
                    continue
                sim = _cosine(vectors[i], vectors[j])
                if sim <= max_sim:
                    scored.append((sim, i, j, it_a, it_b))
        scored.sort(key=lambda x: x[0])
        used: set[int] = set()
        seen_dom_pairs: set[tuple[str, str]] = set()
        for sim, i, j, it_a, it_b in scored:
            dp = tuple(sorted((it_a.get("domain") or "", it_b.get("domain") or "")))
            if i in used or j in used or dp in seen_dom_pairs:
                continue
            used.add(i)
            used.add(j)
            seen_dom_pairs.add(dp)
            pairs.append({"a": it_a, "b": it_b, "similarity": round(sim, 3), "via_gpu": True})
            if len(pairs) >= max_pairs:
                break
    if not pairs:
        return pick_far_analog_pairs([it for _, it in indexed], None, max_pairs=max_pairs)
    return pairs


def _extract_json(raw: str) -> dict[str, Any] | None:
    m = _JSON_OBJ_RE.search((raw or "").strip())
    if not m:
        return None
    try:
        obj = json.loads(m.group(0))
        return obj if isinstance(obj, dict) else None
    except ValueError:
        return None


def _fallback_explain(topic: str, mode: str, personal_items: list[dict[str, str]], include_check: bool) -> dict[str, Any]:
    short = topic.strip()[:36]
    eff_mode = mode if mode in EXPLAIN_MODES and mode != "auto" else "predict_first"
    label_map = {
        "counterfactual": "反事实拆解",
        "contrast": "边界对照",
        "real_case": "真实案例脉络",
        "predict_first": "先押判断再揭晓",
        "analogy": "直觉类比",
    }
    anchor = personal_items[0] if personal_items else None
    bridge = f"这和你在「{anchor['domain']}」里留下的「{anchor['text'][:28]}」其实在解同一种边界取舍。" if anchor else ""
    body_map = {
        "contrast": f"围绕「{short}」常见两条路：A 是预先锁死全流程（稳但拖慢）；B 是正常先跑、只在落盘碰撞时退回重核（轻快但要求能重试）。选哪条看冲突频率，不看哪条听起来更严密。",
        "real_case": f"把「{short}」放回真实运行路径看：正常单人操作时它几乎隐身，只有两路改动同时碰同一条状态，或者上游突然重发同一请求时，它才会真正挡住静默覆写。",
        "predict_first": f"先不急着听定义——把「{short}」放进一个最容易翻车的并发或边界瞬间，你先押一下「哪种做法会先悄悄丢数据」，再对照后面的因果链。",
        "analogy": f"把「{short}」想成两把钥匙配同一把锁的登记本：先核对上一页编号再落笔，而不是整天把房间门反锁不让别人进。",
        "counterfactual": f"拆解「{short}」最快的办法不是背概念，而是看它替系统兜住了哪类最隐蔽的坏结果。",
    }
    out: dict[str, Any] = {
        "lens_used": eff_mode,
        "lens_label": label_map.get(eff_mode, "反事实拆解"),
        "headline": f"看透「{short}」的关键，是先分清它守住的边界",
        "core_angle_title": label_map.get(eff_mode, "核心机制"),
        "core_angle_body": body_map[eff_mode],
        "analogy": body_map[eff_mode],
        "seductive_misconception": f"常见直觉误区：以为在「{short}」上多叠几层硬限制就更稳，其实过度防护往往先把高频正常路径拖死，却挡不住真正的边界并发。",
        "counterfactual": f"如果明天把「{short}」整层拿掉，平时风平浪静，但一旦出现并发修改、重放请求或边界切换，旧状态就会无声盖掉新状态。",
        "epistemic_notes": {
            "facts": ["离线回退模式：当前未调用远端模型，此处给出结构化分析骨架。"],
            "explanation": "任何工程机制的价值都取决于它防止的失败模式是否真实频繁发生。",
            "open_hypothesis": f"在你的实际场景里，「{short}」到底是真护栏还是可删除的冗余层，需看真实冲突频次。",
        },
        "personal_bridge": bridge,
        "next_probe": f"在「{short}」里，如果冲突概率极低，最轻量的替代方案是什么？",
        "anchors": [{"domain": it["domain"], "text": it["text"][:80]} for it in personal_items[:2]],
        "source": "local",
    }
    if include_check:
        out["mental_check"] = {
            "prompt_style": "predict_before_reveal" if eff_mode == "predict_first" else "quick_check",
            "question": f"要判断「{short}」是不是多余设计，下面哪种检验最靠谱？",
            "options": [
                "把它放进最容易并发或出错的边界场景，先预测拿掉后哪一环会先坏",
                "只看它的术语专不专业、文档写得完不完整",
                "不管三七二十一在外层再叠一层新检查，越多越安全",
            ],
            "answer_index": 0,
            "why": "先押边界故障再揭晓因果，才能真正分清真护栏和历史包袱。",
        }
    return out


def _fallback_sparks(pairs: list[dict[str, Any]], mode: str) -> list[dict[str, Any]]:
    if not pairs:
        return []
    eff_mechs = ["extreme_far", "contradiction", "inversion"] if mode == "auto" else [mode]
    sparks: list[dict[str, Any]] = []
    for idx, mech in enumerate(eff_mechs):
        p = pairs[idx % len(pairs)]
        a_dom = p["a"]["domain"]
        b_dom = p["b"]["domain"]
        prov_note = f"仅基于真实记录「{a_dom}」与「{b_dom}」（离线骨架，未引用未验证旧灵感）。"
        if mech == "extreme_far":
            sparks.append({
                "mechanism": "extreme_far",
                "mechanism_label": _MECH_LABEL["extreme_far"],
                "move_name": "按后果分账",
                "epistemic_level": "hypothesis",
                "awakened_amber": False,
                "provenance_note": prov_note,
                "title": f"把「{a_dom}」与「{b_dom}」按后果分账拆开",
                "bridge_sources": f"{a_dom} × {b_dom}（极远距正交）",
                "hypothesis": f"表面风马牛不相及的「{a_dom}」与「{b_dom}」在失败模式上相通：如果只看当场没出错，不同目标会混在一本总账里互相掩护；改成按「期望的下一步结果」独立分账，盲区才会立刻显形。",
                "why_non_obvious": "两个领域几乎没有重合词汇，但「混账掩盖失效」的结构约束完全同构。",
                "optional_probe": f"挑「{a_dom}」里一个常觉得没问题的做法，按不同后果拆成两本小账各观察一次。",
                "mini_experiment": f"挑「{a_dom}」里一个常觉得没问题的做法，按不同后果拆成两本小账各观察一次。",
                "falsifier": "如果按后果分账后两边的动作完全一致，说明这组维度并不需要拆开。",
                "similarity": p.get("similarity") if p else None,
            })
        elif mech == "open_wild":
            sparks.append({
                "mechanism": "open_wild",
                "mechanism_label": _MECH_LABEL["open_wild"],
                "move_name": "旧判据回放",
                "epistemic_level": "hypothesis",
                "awakened_amber": False,
                "provenance_note": prov_note,
                "title": f"用同一份证据分辨「换标准」还是「测准了」",
                "bridge_sources": f"{a_dom} × {b_dom}（开放无框）",
                "hypothesis": f"回看「{b_dom}」里的决定变化时，把同一份事实分别套旧判据与新判据：只有两者导出不同选择，才算真正长出了新判断；若旧判据加上新证据也会反转，那只是测量更准了。",
                "why_non_obvious": "人最容易记住结论反转的瞬间，却常把「信息变准」和「判断力升级」混为一谈。",
                "optional_probe": "找一个最近改主意的真实决定，写一句旧标准和一句新标准，看分岔到底发生在哪一步。",
                "mini_experiment": "找一个最近改主意的真实决定，写一句旧标准和一句新标准，看分岔到底发生在哪一步。",
                "falsifier": "如果套两套标准得出的方向完全一样，说明这只是事实更新而非认知转折。",
                "similarity": p.get("similarity") if p else None,
            })
        elif mech == "contradiction":
            sparks.append({
                "mechanism": "contradiction",
                "mechanism_label": _MECH_LABEL["contradiction"],
                "move_name": "深层矛盾",
                "epistemic_level": "hypothesis",
                "awakened_amber": False,
                "provenance_note": prov_note,
                "title": f"「{a_dom}」与「{b_dom}」之间未调和的张力",
                "bridge_sources": f"{a_dom} 与 {b_dom} 的隐含张力",
                "hypothesis": f"你在「{a_dom}」追求极简不打扰，而在「{b_dom}」又期待关键时刻被点醒——折中降频解不了这组矛盾，真正要改的是「先留可折叠判断分岔，不主动插话追问」。",
                "why_non_obvious": "常见做法只是调低提醒频率，却没把「被动揭晓」和「主动打断」拆开。",
                "optional_probe": "下次遇到一个值得判断的小分歧，试着把结论折叠在回复里、不强制要求作答。",
                "mini_experiment": "下次遇到一个值得判断的小分歧，试着把结论折叠在回复里、不强制要求作答。",
                "falsifier": "如果连续三次根本懒得展开看，说明这个场景本身只需要直接给结论。",
                "similarity": p.get("similarity") if p else None,
            })
        elif mech == "inversion":
            sparks.append({
                "mechanism": "inversion",
                "mechanism_label": _MECH_LABEL["inversion"],
                "move_name": "反事实倒置",
                "epistemic_level": "inspiration",
                "awakened_amber": False,
                "provenance_note": prov_note,
                "title": f"把「{b_dom}」的默认前提彻底反过来",
                "bridge_sources": f"倒置「{b_dom}」的常见假设",
                "hypothesis": "常规做法默认旧笔记靠定期回顾才有用；反过来，让旧灵感平时完全沉睡，只在你某天改主意或推翻旧决定时，才浮出当年那条唱反调的旧念头。",
                "why_non_obvious": "普通检索总会找出支持你现在想法的旧记录，真正能照出转向伏笔的往往是当年的反对句。",
                "optional_probe": "挑一件最近改主意的小事，翻两三条旧摘抄，看看有没有一句早就埋下伏笔。",
                "mini_experiment": "挑一件最近改主意的小事，翻两三条旧摘抄，看看有没有一句早就埋下伏笔。",
                "falsifier": "",
                "similarity": p.get("similarity") if p else None,
            })
        else:
            sparks.append({
                "mechanism": mech if mech in _MECH_LABEL else "mechanism_transfer",
                "mechanism_label": _MECH_LABEL.get(mech, "机制迁移"),
                "move_name": _MECH_LABEL.get(mech, "机制迁移"),
                "epistemic_level": "hypothesis",
                "awakened_amber": False,
                "provenance_note": prov_note,
                "title": f"把「{a_dom}」的顺手机制迁给「{b_dom}」",
                "bridge_sources": f"从 {a_dom} 机制迁至 {b_dom}",
                "hypothesis": f"把「{a_dom}」里「锁住固定锚点、零成本重摇其余变量」的机制搬到「{b_dom}」里：先钉住你的原判断或核心意图，只换场景与边界条件对照。",
                "why_non_obvious": "不是拿它做表面比喻，而是直接搬运「固定参照 + 流动证据」这一因果结构。",
                "optional_probe": f"挑「{b_dom}」里一个小卡点，固定核心目标、只换两种不同对象或边界条件跑一轮。",
                "mini_experiment": f"挑「{b_dom}」里一个小卡点，固定核心目标、只换两种不同对象或边界条件跑一轮。",
                "falsifier": "如果固定参照后反而觉得束手束脚、不如自由发散，说明该场景不适合单锁机制。",
                "similarity": p.get("similarity") if p else None,
            })
    return sparks[:3]


def _fallback_speculative_sparks(
    ground_truth: list[dict[str, str]],
    amber_seeds: list[dict[str, str]],
    focus: str,
    mode: str,
) -> list[dict[str, Any]]:
    clean_focus = focus.strip()
    if not ground_truth and not amber_seeds and not clean_focus:
        return []
    sparks: list[dict[str, Any]] = []
    if len(amber_seeds) >= 2:
        a1, a2 = amber_seeds[0], amber_seeds[1]
        sparks.append({
            "mechanism": mode if mode in _MECH_LABEL else "speculate",
            "mechanism_label": _MECH_LABEL.get(mode, "开放推演"),
            "epistemic_track": "open_speculation",
            "move_name": "双假设组合推演",
            "epistemic_level": "inspiration",
            "awakened_amber": True,
            "provenance_note": "开放推演（离线骨架）：组合了两条灵感琥珀中的未验证旧设想，非已核实现实。",
            "title": "把两条未验证旧设想拼成同一套验证框架",
            "bridge_sources": f"未验证设想「{a1['text'][:18]}」×「{a2['text'][:18]}」",
            "hypothesis": f"开放推演设想：如果同时成立「{a1['text'][:42]}」与「{a2['text'][:42]}」，它们指向的可能不是两个零散点子，而是同一个更底层的控制边界——先留着不急着验证，等现实里出现反例再一起检验。",
            "why_non_obvious": "把两条暂时搁置的未验证想法放在一起推演，往往能看出单看某一条时看不见的共同解释框架。",
            "optional_probe": "如果这两条设想同时为真，哪一种现实观察会最先同时推翻它们？",
            "mini_experiment": "如果这两条设想同时为真，哪一种现实观察会最先同时推翻它们？",
            "falsifier": "",
            "similarity": None,
        })
    if clean_focus or ground_truth or amber_seeds:
        anchor_txt = clean_focus or (ground_truth[0]["text"][:50] if ground_truth else amber_seeds[0]["text"][:50])
        has_gt = bool(ground_truth)
        prov = (
            f"开放推演（离线骨架）：围绕焦点「{clean_focus[:26]}」做单域深挖"
            + (f"，参考了真实记录「{ground_truth[0]['domain']}」" if has_gt else "，未引用历史真实记录")
            + "（非已核实结论）。"
            if clean_focus
            else (f"开放推演（离线骨架）：围绕「{ground_truth[0]['domain']}」单域深挖（非已核实结论）。" if has_gt
                  else "开放推演（离线骨架）：围绕单条未验证旧灵感延展推演（非已核实现实）。")
        )
        sparks.append({
            "mechanism": mode if mode in _MECH_LABEL else "open_wild",
            "mechanism_label": _MECH_LABEL.get(mode, "开放推演"),
            "epistemic_track": "open_speculation",
            "move_name": "单域深层解释重构",
            "epistemic_level": "hypothesis",
            "awakened_amber": bool(amber_seeds and not has_gt),
            "provenance_note": prov,
            "title": f"换一层更底层的变量重新解释「{anchor_txt[:14]}」",
            "bridge_sources": f"单域开放推演 · {clean_focus[:24] or (ground_truth[0]['domain'] if has_gt else '未验证旧灵感')}",
            "hypothesis": f"不急着跨领域硬凑矛盾，单看「{anchor_txt[:40]}」本身：当前卡点未必出在执行细节，而可能出在衡量成败的口径把两种不同性质的后果混在了一起。",
            "why_non_obvious": "单一领域里提升解释力、换一把更贴合现实后果的尺子，同样能产生新知识，不必强求跨界冲突。",
            "optional_probe": "试着把这件事拆成「短期体验/收益」与「长期边界/风险」两栏，各自写一句最容易被忽略的代价。",
            "mini_experiment": "试着把这件事拆成「短期体验/收益」与「长期边界/风险」两栏，各自写一句最容易被忽略的代价。",
            "falsifier": "如果拆成两栏后得出的行动选择完全不变，说明原口径并未隐藏混淆变量。",
            "similarity": None,
        })
    return sparks[:2]


def _fallback_questions(ground_truth: list[dict[str, str]], focus: str) -> dict[str, Any]:
    clean_focus = (focus or "").strip()
    doms: dict[str, dict[str, str]] = {}
    for it in ground_truth:
        d = it.get("domain") or "其他"
        doms.setdefault(d, it)
    if len(doms) >= 2:
        items = list(doms.values())
        a, b = items[0], items[1]
        return {
            "worth_surfacing": True,
            "epistemic_track": "fact_grounded",
            "silence_reason": "",
            "questions": [{
                "kind": "cross_domain_gap",
                "kind_label": _QUESTION_KIND_LABEL["cross_domain_gap"],
                "question": f"在「{a['domain']}」里行之有效的判断标准，放到「{b['domain']}」时最先会在哪一条边界失效？",
                "grounded_evidence": [
                    f"[{a['domain']}] {a['text'][:55]}",
                    f"[{b['domain']}] {b['text'][:55]}",
                ],
                "why_worth_asking": "把一个领域习以为常的标准搬到另一个领域做压力测试，能照出平时隐藏在默契里的假设盲区。",
                "epistemic_note": "事实：上述两条来自你的真实非封存记录。推测：两者的边界条件可能存在尚未检验的迁移落差（离线骨架）。",
            }],
            "ground_truth_count": len(ground_truth),
            "source": "local",
        }
    if clean_focus:
        real_ev = [f"[{it['domain']}] {it['text'][:55]}" for it in ground_truth[:2]]
        subject = clean_focus[:28]
        ep_note = (
            f"单域聚焦推演（离线骨架）：仅引用了实际存在的 {len(real_ev)} 条真实记录，未把关注词伪造成历史记录。"
            if real_ev
            else "单域聚焦推演（离线骨架）：仅基于你当前提出的关注焦点，未引用任何历史真实记录。"
        )
        return {
            "worth_surfacing": True,
            "epistemic_track": "focused_inquiry",
            "silence_reason": "",
            "questions": [{
                "kind": "explanatory_depth",
                "kind_label": _QUESTION_KIND_LABEL["explanatory_depth"],
                "question": f"围绕「{subject}」，如果把你现在最理所当然的那条前提拿掉，哪一个现象会立刻无法自圆其说？",
                "grounded_evidence": real_ev,
                "why_worth_asking": "单一领域里不一定要靠跨界冲突才能长出新问题——顺着最稳的默认前提往深处追问，往往能照出解释力断层。",
                "epistemic_note": ep_note,
            }],
            "ground_truth_count": len(ground_truth),
            "source": "local",
        }
    return {
        "worth_surfacing": False,
        "epistemic_track": "fact_grounded",
        "silence_reason": "当前既没有指定具体关注焦点，且不同领域的真实记录不足两条，先不硬凑新问题。",
        "questions": [],
        "ground_truth_count": len(ground_truth),
        "source": "local",
    }


async def explain_concept(
    cfg: Config | None,
    *,
    topic: str,
    question: str = "",
    mode: str = "auto",
    personal_corpus: list[dict[str, str]] | None = None,
    embed_url: str = "",
    include_check: bool = True,
) -> dict[str, Any]:
    """动态认知透视：按问题性质选配最贴切的心智透镜，而非死套固定类比模板。"""
    clean_topic = (topic or "").strip()[:500]
    clean_q = (question or "").strip()[:220]
    eff_mode = mode if mode in EXPLAIN_MODES else "auto"
    if not clean_topic:
        raise ValueError("先输入你想真正听懂的概念、工程变化或论文片段")

    corpus, _amber = _split_provenance(personal_corpus, max_ground=24, max_amber=0)
    matched_anchors: list[dict[str, str]] = []
    gpu_used = False
    if corpus:
        vecs = await _embed_texts(embed_url, [clean_topic] + [it["text"] for it in corpus])
        if vecs and len(vecs) == len(corpus) + 1:
            gpu_used = True
            q_vec = vecs[0]
            ranked = sorted(
                ((_cosine(q_vec, vecs[i + 1]), corpus[i]) for i in range(len(corpus))),
                key=lambda x: x[0],
                reverse=True,
            )
            matched_anchors = [it for sim, it in ranked[:3] if sim >= 0.24]
        if not matched_anchors:
            toks = [t for t in re.split(r"[\s,，。、/]+", clean_topic) if len(t) >= 2][:6]
            matched_anchors = [it for it in corpus if any(t in it["text"] for t in toks)][:2] or corpus[:1]

    if cfg is not None and cfg.ready:
        model = cfg.model(deep=False)
        if model:
            anchor_txt = "\n".join(f"- [{a['domain']}] {a['text'][:140]}" for a in matched_anchors) or "（暂无）"
            user_msg = (
                f"指定心智透镜：{eff_mode}（{EXPLAIN_MODES[eff_mode]}）\n"
                f"是否附带互动预测/自检小问：{'是' if include_check else '否（无需强塞考题）'}\n"
                f"用户想真正听懂的主题：\n{clean_topic}\n"
                f"用户特别想弄清的点：{clean_q or '想看清底层因果、边界取舍和以后自己怎么判断'}\n"
                f"用户真实坐标系里可能共振的非私密记录（含已有项目与摘抄，可用作真实案例）：\n{anchor_txt}"
            )
            client = LLM(cfg, purpose="knowledge_prism", interactive=True)
            try:
                reply = await client.chat(model, _EXPLAIN_SYSTEM, [{"role": "user", "content": user_msg}], [], max_tokens=1150)
                parsed = _extract_json(reply.text)
                if parsed and (parsed.get("core_angle_body") or parsed.get("analogy")):
                    lens_used = str(parsed.get("lens_used") or eff_mode).strip()
                    if lens_used not in EXPLAIN_MODES or lens_used == "auto":
                        lens_used = "counterfactual"
                    body = str(parsed.get("core_angle_body") or parsed.get("analogy") or "").strip()[:260]
                    ep_raw = parsed.get("epistemic_notes") if isinstance(parsed.get("epistemic_notes"), dict) else {}
                    ep_notes = {
                        "facts": [str(x).strip()[:90] for x in (ep_raw.get("facts") or []) if str(x).strip()][:2],
                        "explanation": str(ep_raw.get("explanation") or "").strip()[:140],
                        "open_hypothesis": str(ep_raw.get("open_hypothesis") or "").strip()[:140],
                    }
                    res: dict[str, Any] = {
                        "lens_used": lens_used,
                        "lens_label": str(parsed.get("lens_label") or lens_used).strip()[:24],
                        "headline": str(parsed.get("headline") or clean_topic[:28]).strip()[:90],
                        "core_angle_title": str(parsed.get("core_angle_title") or "核心机制").strip()[:36],
                        "core_angle_body": body,
                        "analogy": body,  # 向后兼容
                        "seductive_misconception": str(parsed.get("seductive_misconception") or "").strip()[:200],
                        "counterfactual": str(parsed.get("counterfactual") or "").strip()[:240],
                        "epistemic_notes": ep_notes,
                        "personal_bridge": str(parsed.get("personal_bridge") or "").strip()[:200],
                        "next_probe": str(parsed.get("next_probe") or "").strip()[:120],
                        "anchors": [{"domain": a["domain"], "text": a["text"][:80]} for a in matched_anchors],
                        "gpu_used": gpu_used,
                        "source": "llm",
                    }
                    if include_check and isinstance(parsed.get("mental_check"), dict):
                        mc = parsed["mental_check"]
                        opts = [str(o).strip()[:70] for o in (mc.get("options") or []) if str(o).strip()][:3]
                        if len(opts) >= 2:
                            ans = int(mc.get("answer_index") or 0)
                            if ans < 0 or ans >= len(opts):
                                ans = 0
                            res["mental_check"] = {
                                "prompt_style": str(mc.get("prompt_style") or "quick_check"),
                                "question": str(mc.get("question") or "").strip()[:160],
                                "options": opts,
                                "answer_index": ans,
                                "why": str(mc.get("why") or "").strip()[:200],
                            }
                    return res
            except (LLMError, Exception) as exc:  # noqa: BLE001
                log.warning("prism explain fallback: %s", str(exc)[:160])
            finally:
                await client.aclose()

    out = _fallback_explain(clean_topic, eff_mode, matched_anchors, include_check)
    out["gpu_used"] = gpu_used
    return out


async def generate_sparks(
    cfg: Config | None,
    *,
    corpus: list[dict[str, str]],
    focus: str = "",
    mode: str = "auto",
    embed_url: str = "",
) -> dict[str, Any]:
    """双轨创造性发现：
    - 事实发现轨（auto/extreme_far/contradiction/inversion/far_analog/mechanism_transfer）：严格基于真实记录配对，绝不凭空编造；
    - 开放推演轨（speculate/open_wild）：显式允许组合多个未验证假设（amber × amber）或单域深挖，但严标开放推演、绝不冒充现实。
    """
    eff_mode = mode if mode in SPARK_MODES else "auto"
    is_spec = eff_mode in _SPECULATIVE_MODES
    track = "open_speculation" if is_spec else "fact_grounded"
    clean_focus = (focus or "").strip()[:240]
    ground_truth, amber_seeds = _split_provenance(corpus, max_ground=24, max_amber=6 if is_spec else 4)
    vectors = await _embed_texts(embed_url, [it["text"] for it in ground_truth]) if len(ground_truth) >= 2 else None
    if eff_mode == "extreme_far":
        pairs = pick_extreme_far_pairs(ground_truth, vectors, max_pairs=3)
    elif eff_mode == "auto":
        sweet_pairs = pick_far_analog_pairs(ground_truth, vectors, max_pairs=2)
        far_pairs = pick_extreme_far_pairs(ground_truth, vectors, max_pairs=2)
        seen_ids: set[tuple[str, str]] = set()
        pairs = []
        for p in sweet_pairs + far_pairs:
            key = tuple(sorted((p["a"]["text"][:40], p["b"]["text"][:40])))
            if key not in seen_ids:
                seen_ids.add(key)
                pairs.append(p)
        pairs = pairs[:3]
    else:
        pairs = pick_far_analog_pairs(ground_truth, vectors, max_pairs=3)
    gpu_used = any(p.get("via_gpu") for p in pairs)

    if is_spec:
        if not ground_truth and not amber_seeds and not clean_focus:
            return {
                "sparks": [],
                "worth_surfacing": False,
                "epistemic_track": track,
                "silence_reason": "开放推演至少需要一个关注方向、真实记录或未验证旧设想作为起点。",
                "mode": eff_mode,
                "gpu_used": gpu_used,
                "pairs_count": 0,
                "ground_truth_count": 0,
                "amber_seeds_count": 0,
                "source": "local",
            }
    elif not pairs:
        return {
            "sparks": [],
            "worth_surfacing": False,
            "epistemic_track": track,
            "silence_reason": "事实发现轨下，当前不同领域的真实记录不足以形成跨领域配对（若想组合未验证假设或单域深挖，请切到「开放推演」）。",
            "mode": eff_mode,
            "gpu_used": gpu_used,
            "pairs_count": 0,
            "ground_truth_count": len(ground_truth),
            "amber_seeds_count": len(amber_seeds),
            "source": "local",
        }

    if cfg is not None and cfg.ready:
        model = cfg.model(deep=True) or cfg.model(deep=False)
        if model:
            gt_lines = "\n".join(
                f"- [G{i+1:02d}|{it['domain']}|{it.get('source_ref') or '真实记录'}|{it.get('on_date') or ''}] {it['text'][:150]}"
                for i, it in enumerate(ground_truth[:16])
            )
            amber_lines = "\n".join(
                f"- [A{i+1:02d}|{it.get('source_ref') or '灵感琥珀·未验证'}|{it.get('on_date') or ''}] {it['text'][:140]}"
                for i, it in enumerate(amber_seeds[: (6 if is_spec else 3)])
            )
            pair_lines = "\n".join(
                f"  · [{p['a']['domain']}] {p['a']['text'][:110]} × [{p['b']['domain']}] {p['b']['text'][:110]}"
                + (f" (余弦相似度 {p['similarity']})" if p.get("similarity") is not None else "")
                for p in pairs
            )
            if is_spec:
                sys_prompt = _SPECULATE_SYSTEM
                user_msg = (
                    f"轨道：开放推演轨（{eff_mode}：{SPARK_MODES[eff_mode]}）\n"
                    f"用户当前关注方向：{clean_focus or '不限（允许组合未验证设想或单域深挖，提出有解释力的新理论、创意或验证方法）'}\n\n"
                    f"【真实记录（G*，已核实现实参考）】\n{gt_lines or '（暂无）'}\n\n"
                    f"【允许自由组合的未验证设想与灵感琥珀（A*，非现实事实，组合后必须明示未验证来源）】\n{amber_lines or '（暂无）'}\n\n"
                    f"【可选跨领域参考配对】\n{pair_lines or '（本次可自由围绕焦点或 A* 组合推演）'}"
                )
            else:
                sys_prompt = _SPARKS_SYSTEM
                user_msg = (
                    f"创造机制模式：{eff_mode}（{SPARK_MODES[eff_mode]}）\n"
                    f"用户当前关注方向：{clean_focus or '不限，优先给出真正新颖、反直觉、宁缺毋滥的新命题或灵感'}\n\n"
                    f"【真实记录与已核实事实（G*，唯一现实依据）】\n{gt_lines}\n\n"
                    f"【灵感琥珀 · 未验证旧念头（A*，禁止A×A互配，禁止冒充事实，仅有更新现实证据构成反例或限定边界时才唤醒）】\n{amber_lines or '（暂无）'}\n\n"
                    f"【本地 5070 Ti 跨领域候选配对（均来自真实记录 G*）】\n{pair_lines}"
                )
            client = LLM(cfg, purpose="knowledge_sparks", interactive=True)
            try:
                reply = await client.chat(model, sys_prompt, [{"role": "user", "content": user_msg}], [], max_tokens=1400)
                parsed = _extract_json(reply.text)
                if isinstance(parsed, dict):
                    worth = parsed.get("worth_surfacing")
                    raw_sparks = parsed.get("sparks")
                    if worth is False and isinstance(raw_sparks, list) and len(raw_sparks) == 0:
                        return {
                            "sparks": [],
                            "worth_surfacing": False,
                            "epistemic_track": track,
                            "silence_reason": str(parsed.get("silence_reason") or "眼下没有足够锋利的新发现，宁缺毋滥。").strip()[:160],
                            "mode": eff_mode,
                            "gpu_used": gpu_used,
                            "pairs_count": len(pairs),
                            "ground_truth_count": len(ground_truth),
                            "amber_seeds_count": len(amber_seeds),
                            "source": "llm",
                        }
                    if isinstance(raw_sparks, list) and raw_sparks:
                        sparks = []
                        for i, sp in enumerate(raw_sparks[:3]):
                            if not isinstance(sp, dict) or not str(sp.get("hypothesis") or "").strip():
                                continue
                            mech = str(sp.get("mechanism") or eff_mode).strip()
                            if is_spec:
                                if mech not in _SPECULATIVE_MODES:
                                    mech = eff_mode
                            elif mech not in _MECH_LABEL or mech in _SPECULATIVE_MODES:
                                mech = "contradiction" if eff_mode == "auto" else eff_mode
                            ep_lvl = str(sp.get("epistemic_level") or "hypothesis").strip().lower()
                            if ep_lvl not in ("hypothesis", "inspiration"):
                                ep_lvl = "hypothesis"
                            probe = str(sp.get("optional_probe") or sp.get("mini_experiment") or "").strip()[:220]
                            move_name = str(sp.get("move_name") or _MECH_LABEL.get(mech, "跨界发现")).strip()[:28]
                            if not is_spec and ("开放推演" in move_name or "开放无框" in move_name):
                                move_name = _MECH_LABEL.get(mech, "跨界发现")
                            sparks.append({
                                "mechanism": mech,
                                "mechanism_label": _MECH_LABEL.get(mech, "跨界发现"),
                                "epistemic_track": track,
                                "move_name": move_name,
                                "epistemic_level": ep_lvl,
                                "awakened_amber": bool(sp.get("awakened_amber")),
                                "provenance_note": str(sp.get("provenance_note") or "").strip()[:140],
                                "title": str(sp.get("title") or "跨界发现").strip()[:60],
                                "bridge_sources": str(sp.get("bridge_sources") or "").strip()[:110],
                                "hypothesis": str(sp.get("hypothesis") or "").strip()[:240],
                                "why_non_obvious": str(sp.get("why_non_obvious") or "").strip()[:140],
                                "optional_probe": probe,
                                "mini_experiment": probe,  # 兼容旧前端字段
                                "falsifier": str(sp.get("falsifier") or "").strip()[:160],
                                "similarity": pairs[i]["similarity"] if i < len(pairs) else None,
                            })
                        if sparks:
                            return {
                                "sparks": sparks,
                                "worth_surfacing": True,
                                "epistemic_track": track,
                                "silence_reason": "",
                                "mode": eff_mode,
                                "gpu_used": gpu_used,
                                "pairs_count": len(pairs),
                                "ground_truth_count": len(ground_truth),
                                "amber_seeds_count": len(amber_seeds),
                                "source": "llm",
                            }
            except (LLMError, Exception) as exc:  # noqa: BLE001
                log.warning("prism sparks fallback: %s", str(exc)[:160])
            finally:
                await client.aclose()

    fb = (
        _fallback_speculative_sparks(ground_truth, amber_seeds, clean_focus, eff_mode)
        if is_spec
        else [{**s, "epistemic_track": "fact_grounded"} for s in _fallback_sparks(pairs, eff_mode)]
    )
    return {
        "sparks": fb,
        "worth_surfacing": bool(fb),
        "epistemic_track": track,
        "silence_reason": "" if fb else "当前真实记录不足以形成跨领域配对，离线模式不硬凑火花。",
        "mode": eff_mode,
        "gpu_used": gpu_used,
        "pairs_count": len(pairs),
        "ground_truth_count": len(ground_truth),
        "amber_seeds_count": len(amber_seeds),
        "source": "local",
    }


async def discover_questions(
    cfg: Config | None,
    *,
    corpus: list[dict[str, str]],
    focus: str = "",
    embed_url: str = "",
) -> dict[str, Any]:
    """问题发现引擎：支持跨领域事实对照（fact_grounded）与单域/聚焦深挖（focused_inquiry）；无焦点且记录不足时诚实沉默。"""
    ground_truth, amber_seeds = _split_provenance(corpus, max_ground=22, max_amber=3)
    clean_focus = (focus or "").strip()[:240]
    distinct_doms = {str(it.get("domain") or "其他").strip() for it in ground_truth}
    has_cross_domain = len(ground_truth) >= 2 and len(distinct_doms) >= 2
    if not has_cross_domain and not clean_focus:
        return {
            "worth_surfacing": False,
            "epistemic_track": "fact_grounded",
            "silence_reason": "当前既没有指定具体关注焦点，且不同领域的真实记录不足两条，先不硬凑新问题。",
            "questions": [],
            "ground_truth_count": len(ground_truth),
            "gpu_used": False,
            "source": "local",
        }
    track = "fact_grounded" if has_cross_domain else "focused_inquiry"

    ordered_gt = ground_truth
    gpu_used = False
    if clean_focus and len(ground_truth) >= 3:
        vecs = await _embed_texts(embed_url, [clean_focus] + [it["text"] for it in ground_truth])
        if vecs and len(vecs) == len(ground_truth) + 1:
            gpu_used = True
            q_vec = vecs[0]
            scored = sorted(
                ((_cosine(q_vec, vecs[i + 1]), ground_truth[i]) for i in range(len(ground_truth))),
                key=lambda x: x[0],
                reverse=True,
            )
            top = [it for _, it in scored[:10]]
            far = [it for _, it in scored[-4:]]
            seen = {id(x) for x in top}
            ordered_gt = top + [x for x in far if id(x) not in seen]

    if cfg is not None and cfg.ready:
        model = cfg.model(deep=True) or cfg.model(deep=False)
        if model:
            gt_lines = "\n".join(
                f"- [G{i+1:02d}|{it['domain']}|{it.get('on_date') or ''}|{it.get('source_ref') or '真实记录'}] {it['text'][:160]}"
                for i, it in enumerate(ordered_gt[:16])
            )
            amber_lines = "\n".join(
                f"- [A{i+1:02d}|{it.get('source_ref') or '未验证旧灵感'}] {it['text'][:130]}"
                for i, it in enumerate(amber_seeds[:3])
            )
            mode_hint = (
                "跨领域真实记录对照（fact_grounded）：优先寻找具体反常、跨期互打脸、隐藏盲区或跨场空白。"
                if track == "fact_grounded"
                else "单域/聚焦深度追问（focused_inquiry）：允许围绕单一领域或关注焦点提炼深层解释问题与盲区；严禁把关注词伪造成历史真实记录，若无对应 G* 则 grounded_evidence 填 []。"
            )
            user_msg = (
                f"分析轨道：{mode_hint}\n"
                f"用户当前关注的语境/困惑：{clean_focus or '不限（若记录仅为零散日常流水账，请诚实返回 worth_surfacing=false）'}\n\n"
                f"【真实记录与已核实事实（G*）】\n{gt_lines or '（暂无历史真实记录）'}\n\n"
                f"【仅供参考的未验证旧念头（A*，严禁冒充既定事实）】\n{amber_lines or '（暂无）'}"
            )
            client = LLM(cfg, purpose="question_discovery", interactive=True)
            try:
                reply = await client.chat(model, _QUESTIONS_SYSTEM, [{"role": "user", "content": user_msg}], [], max_tokens=1100)
                parsed = _extract_json(reply.text)
                if isinstance(parsed, dict):
                    worth = bool(parsed.get("worth_surfacing"))
                    raw_qs = parsed.get("questions") if isinstance(parsed.get("questions"), list) else []
                    if not worth or not raw_qs:
                        return {
                            "worth_surfacing": False,
                            "epistemic_track": track,
                            "silence_reason": str(parsed.get("silence_reason") or "眼下没有足够锋利的新问题值得打扰，宁缺毋滥。").strip()[:180],
                            "questions": [],
                            "ground_truth_count": len(ground_truth),
                            "gpu_used": gpu_used,
                            "source": "llm",
                        }
                    qs = []
                    for q in raw_qs[:2]:
                        if not isinstance(q, dict) or not str(q.get("question") or "").strip():
                            continue
                        kind = str(q.get("kind") or "blindspot").strip()
                        if kind not in _QUESTION_KIND_LABEL:
                            kind = "explanatory_depth" if track == "focused_inquiry" else "blindspot"
                        # 仅保留真正能对应到真实记录 G* 的证据，防止模型把关注词回声写进 grounded_evidence
                        gt_blobs = [f"{it.get('domain', '')} {it.get('text', '')}".lower() for it in ordered_gt]
                        ev = []
                        if gt_blobs:
                            for raw_ev in (q.get("grounded_evidence") or []):
                                s_ev = str(raw_ev).strip()[:100]
                                if not s_ev:
                                    continue
                                ev_shingles = [seg[i : i + 2] for seg in re.findall(r"[\u4e00-\u9fff]{2,}|[a-z0-9]{3,}", s_ev.lower()) for i in (range(len(seg) - 1) if re.match(r"[\u4e00-\u9fff]", seg) else [0])]
                                if ev_shingles:
                                    matched_gt = any(sum(1 for t in ev_shingles if t in gb) >= min(2, len(ev_shingles)) for gb in gt_blobs)
                                else:
                                    matched_gt = len(s_ev) >= 2 and any(s_ev.lower() in gb for gb in gt_blobs)
                                if matched_gt:
                                    ev.append(s_ev)
                                if len(ev) >= 3:
                                    break
                        qs.append({
                            "kind": kind,
                            "kind_label": _QUESTION_KIND_LABEL[kind],
                            "question": str(q.get("question") or "").strip()[:120],
                            "grounded_evidence": ev,
                            "why_worth_asking": str(q.get("why_worth_asking") or "").strip()[:200],
                            "epistemic_note": str(q.get("epistemic_note") or "").strip()[:180],
                        })
                    if qs:
                        return {
                            "worth_surfacing": True,
                            "epistemic_track": track,
                            "silence_reason": "",
                            "questions": qs,
                            "ground_truth_count": len(ground_truth),
                            "gpu_used": gpu_used,
                            "source": "llm",
                        }
            except (LLMError, Exception) as exc:  # noqa: BLE001
                log.warning("prism discover_questions fallback: %s", str(exc)[:160])
            finally:
                await client.aclose()

    fb = _fallback_questions(ordered_gt, clean_focus)
    fb["gpu_used"] = gpu_used
    return fb


def _matches_topic_lexically(topic: str, item: dict[str, str]) -> bool:
    """严格词法匹配：防止把长主题拆成宽泛二字词「或」匹配（如「早大声学实验」误中「化学实验」）。"""
    clean = (topic or "").strip().lower()
    if not clean:
        return False
    blob = f"{item.get('domain', '')} {item.get('text', '')}".lower()
    if clean in blob:
        return True
    parts = [p for p in re.split(r"[\s,，。、/：:×\-与和及的]+", clean) if len(p) >= 2]
    if not parts:
        return False
    if len(parts) == 1:
        seg = parts[0]
        if seg in blob:
            return True
        # 长中文复合词（>=4 字，如「早大声学实验」）按非重叠二字词块全命中匹配，避免跨词伪二字片（如「化学实验」误中「学实」）
        if re.fullmatch(r"[\u4e00-\u9fff]{4,}", seg):
            chunks = [seg[i : i + 2] for i in range(0, len(seg) - 1, 2)]
            if len(seg) % 2 == 1:
                chunks.append(seg[-2:])
            return all(ch in blob for ch in chunks)
        return False
    # 多词主题（如「煤炉 分账」）：2 词须全中，3 词以上须命中 >=60%
    hits = sum(1 for p in parts if p in blob)
    need = len(parts) if len(parts) <= 2 else max(2, math.ceil(len(parts) * 0.6))
    return hits >= need


def _valid_iso_date(raw: str) -> str:
    s = str(raw or "").strip()[:10]
    return s if re.fullmatch(r"\d{4}-\d{2}-\d{2}", s) else ""


def _chronology_key(it: dict[str, str]) -> tuple[int, str, int]:
    d = _valid_iso_date(it.get("on_date") or "")
    # 有日期的按时间升序在前；未记日期的放末尾，绝不排在已记日期之前冒充「最早」
    return (0, d, 1 if _is_amber_item(it) else 0) if d else (1, "9999-99-99", 1 if _is_amber_item(it) else 0)


def _fallback_evolution(topic: str, matched: list[dict[str, str]], gpu_used: bool) -> dict[str, Any]:
    timeline = [
        {
            "on_date": _valid_iso_date(it.get("on_date") or "") or "未记日期",
            "provenance": "amber_seed" if _is_amber_item(it) else "ground_truth",
            "source_ref": str(it.get("source_ref") or it.get("domain") or "记录")[:60],
            "summary": str(it.get("text") or "")[:120],
        }
        for it in matched[:6]
    ]
    gt_items = [it for it in matched if not _is_amber_item(it)]
    dated_gt = [it for it in gt_items if _valid_iso_date(it.get("on_date") or "")]
    amber_hit = next((it for it in matched if _is_amber_item(it)), None)

    shifts = []
    if len(dated_gt) >= 2:
        g_early, g_late = dated_gt[0], dated_gt[-1]
        shifts.append({
            "shift_type": "new_angle",
            "shift_label": _SHIFT_TYPE_LABEL["new_angle"],
            "before": f"较早真实记录（{_valid_iso_date(g_early.get('on_date') or '')}）：{g_early['text'][:55]}",
            "after": f"较新真实记录（{_valid_iso_date(g_late.get('on_date') or '')}）：{g_late['text'][:55]}",
            "what_changed": "离线模式仅按真实日期顺序并置供你自己判断：是换了判断标准，还是补充了新事实？",
        })
    elif len(gt_items) >= 2:
        shifts.append({
            "shift_type": "new_angle",
            "shift_label": _SHIFT_TYPE_LABEL["new_angle"],
            "before": f"真实记录 A（{_valid_iso_date(gt_items[0].get('on_date') or '') or '未记日期'}）：{gt_items[0]['text'][:55]}",
            "after": f"真实记录 B（{_valid_iso_date(gt_items[-1].get('on_date') or '') or '未记日期'}）：{gt_items[-1]['text'][:55]}",
            "what_changed": "部分记录缺少日期，暂不武断判定先后，仅并置对照观察角度差异。",
        })
    elif gt_items and amber_hit is not None:
        pair_sorted = sorted([gt_items[0], amber_hit], key=_chronology_key)
        e_item, l_item = pair_sorted[0], pair_sorted[1]
        e_tag = "未验证设想" if _is_amber_item(e_item) else "真实记录"
        l_tag = "未验证设想" if _is_amber_item(l_item) else "真实记录"
        e_d = _valid_iso_date(e_item.get("on_date") or "") or "未记日期"
        l_d = _valid_iso_date(l_item.get("on_date") or "") or "未记日期"
        shifts.append({
            "shift_type": "new_angle",
            "shift_label": _SHIFT_TYPE_LABEL["new_angle"],
            "before": f"{e_tag}（{e_d}）：{e_item['text'][:55]}",
            "after": f"{l_tag}（{l_d}）：{l_item['text'][:55]}",
            "what_changed": "真实记录与灵感琥珀中的未验证设想指向同一主题，其中未验证设想尚未经现实验证。",
        })

    conns = []
    if len(dated_gt) >= 2:
        g_early, g_late = dated_gt[0], dated_gt[-1]
        conns.append({
            "old_ref": f"[{_valid_iso_date(g_early.get('on_date') or '')} · {g_early['domain']}] {g_early['text'][:45]}",
            "new_ref": f"[{_valid_iso_date(g_late.get('on_date') or '')} · {g_late['domain']}] {g_late['text'][:45]}",
            "connection": "两条带日期的真实记录围绕同一主题前后呼应，可对照当时与现在的判断标准是否分岔。",
            "is_unverified_amber": False,
        })
    if amber_hit is not None and gt_items:
        ref_gt = dated_gt[-1] if dated_gt else gt_items[-1]
        pair_sorted = sorted([amber_hit, ref_gt], key=_chronology_key)
        earlier, later = pair_sorted[0], pair_sorted[1]
        e_tag = "未验证设想" if _is_amber_item(earlier) else "真实记录"
        l_tag = "未验证设想" if _is_amber_item(later) else "真实记录"
        e_d = _valid_iso_date(earlier.get("on_date") or "") or "未记日期"
        l_d = _valid_iso_date(later.get("on_date") or "") or "未记日期"
        conns.append({
            "old_ref": f"[{e_d} · {e_tag}] {earlier['text'][:45]}",
            "new_ref": f"[{l_d} · {l_tag}] {later['text'][:45]}",
            "connection": "真实记录与灵感琥珀中的未验证设想指向同一个待验证边界（离线骨架，未验证设想尚未证实）。",
            "is_unverified_amber": True,
        })

    return {
        "worth_surfacing": True,
        "silence_reason": "",
        "topic": topic,
        "summary": f"找到 {len(matched)} 条与「{topic[:24]}」相关的跨节点记录（离线骨架，供对照前后判断标准变化）。",
        "timeline": timeline,
        "shifts": shifts,
        "old_new_connections": conns,
        "transfer_practice": f"下次在全新场景里再遇到「{topic[:20]}」相关选择时，先用旧标准和新标准各推一次结果，看实际做出的选择到底遵循了哪一套。",
        "mastery_warning": "不设认知评分，不凭单次回答判定掌握。",
        "matched_count": len(matched),
        "gpu_used": gpu_used,
        "source": "local",
    }


async def trace_thought_evolution(
    cfg: Config | None,
    *,
    topic: str,
    corpus: list[dict[str, str]],
    embed_url: str = "",
) -> dict[str, Any]:
    """思想演进与理解变化追踪：跨时间线识别判断标准变化 vs 事实更新、连接旧念头与新知识；绝不打分、记录不足两条时诚实沉默。"""
    clean_topic = (topic or "").strip()[:160]
    if not clean_topic:
        raise ValueError("先输入你想回看理解变化的主题（如：声学实验 / 煤炉分账 / 日语换挡）")

    ground_truth, amber_seeds = _split_provenance(corpus, max_ground=36, max_amber=8)
    pool = ground_truth + amber_seeds
    matched: list[dict[str, str]] = []
    gpu_used = False
    if pool:
        vecs = await _embed_texts(embed_url, [clean_topic] + [it["text"] for it in pool])
        if vecs and len(vecs) == len(pool) + 1:
            gpu_used = True
            q_vec = vecs[0]
            scored = sorted(
                ((_cosine(q_vec, vecs[i + 1]), pool[i]) for i in range(len(pool))),
                key=lambda x: x[0],
                reverse=True,
            )
            matched = [it for sim, it in scored[:8] if sim >= 0.42]
        if len(matched) < 2:
            lex = [it for it in pool if _matches_topic_lexically(clean_topic, it)]
            seen_txt = {it["text"][:60] for it in matched}
            for it in lex:
                if it["text"][:60] not in seen_txt:
                    matched.append(it)
                    seen_txt.add(it["text"][:60])
                    if len(matched) >= 8:
                        break

    # 至少需要 2 条相关记录，且至少 1 条来自真实记录（绝不纯靠未验证 AI 灵感编造演变史）
    if len(matched) < 2 or not any(not _is_amber_item(it) for it in matched):
        return {
            "worth_surfacing": False,
            "silence_reason": f"关于「{clean_topic[:24]}」目前仅找到 {len(matched)} 条相关非私密记录（不足以对照前后变化），暂不硬编理解演变。",
            "topic": clean_topic,
            "summary": "",
            "timeline": [],
            "shifts": [],
            "old_new_connections": [],
            "transfer_practice": "",
            "mastery_warning": "不设认知评分，不凭单次回答判定掌握。",
            "matched_count": len(matched),
            "gpu_used": gpu_used,
            "source": "local",
        }

    # 有日期的按时间线升序在前；未记日期的放末尾，绝不冒充「最早」
    matched.sort(key=_chronology_key)

    if cfg is not None and cfg.ready:
        model = cfg.model(deep=True) or cfg.model(deep=False)
        if model:
            lines = []
            for i, it in enumerate(matched[:10], 1):
                tag = "A" if _is_amber_item(it) else "G"
                role = "灵感琥珀·未验证旧念头" if tag == "A" else f"真实记录·{it.get('source_ref') or it.get('domain')}"
                lines.append(f"- [{tag}{i:02d}|{_valid_iso_date(it.get('on_date') or '') or '未记日期'}|{role}] {it['text'][:180]}")
            user_msg = (
                f"用户想回看理解变化的主题：{clean_topic}\n\n"
                f"【按时间线排列的相关非私密记录（G*=真实记录，A*=未验证旧灵感）】\n" + "\n".join(lines)
            )
            client = LLM(cfg, purpose="thought_evolution", interactive=True)
            try:
                reply = await client.chat(model, _EVOLUTION_SYSTEM, [{"role": "user", "content": user_msg}], [], max_tokens=1200)
                parsed = _extract_json(reply.text)
                if isinstance(parsed, dict):
                    if not bool(parsed.get("worth_surfacing")):
                        return {
                            "worth_surfacing": False,
                            "silence_reason": str(parsed.get("silence_reason") or "这些记录暂时构不成清晰的认知演变，暂不硬编。").strip()[:180],
                            "topic": clean_topic,
                            "summary": "",
                            "timeline": [],
                            "shifts": [],
                            "old_new_connections": [],
                            "transfer_practice": "",
                            "mastery_warning": "不设认知评分，不凭单次回答判定掌握。",
                            "matched_count": len(matched),
                            "gpu_used": gpu_used,
                            "source": "llm",
                        }
                    shifts = []
                    for sh in (parsed.get("shifts") or [])[:3]:
                        if not isinstance(sh, dict):
                            continue
                        st = str(sh.get("shift_type") or "new_angle").strip()
                        if st not in _SHIFT_TYPE_LABEL:
                            st = "new_angle"
                        shifts.append({
                            "shift_type": st,
                            "shift_label": _SHIFT_TYPE_LABEL[st],
                            "before": str(sh.get("before") or "").strip()[:120],
                            "after": str(sh.get("after") or "").strip()[:120],
                            "what_changed": str(sh.get("what_changed") or "").strip()[:160],
                        })
                    conns = []
                    for cn in (parsed.get("old_new_connections") or [])[:3]:
                        if not isinstance(cn, dict) or not str(cn.get("connection") or "").strip():
                            continue
                        conns.append({
                            "old_ref": str(cn.get("old_ref") or "").strip()[:100],
                            "new_ref": str(cn.get("new_ref") or "").strip()[:100],
                            "connection": str(cn.get("connection") or "").strip()[:180],
                            "is_unverified_amber": bool(cn.get("is_unverified_amber")),
                        })
                    timeline = [
                        {
                            "on_date": _valid_iso_date(it.get("on_date") or "") or "未记日期",
                            "provenance": "amber_seed" if _is_amber_item(it) else "ground_truth",
                            "source_ref": str(it.get("source_ref") or it.get("domain") or "记录")[:60],
                            "summary": str(it.get("text") or "")[:120],
                        }
                        for it in matched[:6]
                    ]
                    return {
                        "worth_surfacing": True,
                        "silence_reason": "",
                        "topic": clean_topic,
                        "summary": str(parsed.get("summary") or "").strip()[:180],
                        "timeline": timeline,
                        "shifts": shifts,
                        "old_new_connections": conns,
                        "transfer_practice": str(parsed.get("transfer_practice") or "").strip()[:200],
                        "mastery_warning": "不设认知评分，不凭单次回答判定掌握。",
                        "matched_count": len(matched),
                        "gpu_used": gpu_used,
                        "source": "llm",
                    }
            except (LLMError, Exception) as exc:  # noqa: BLE001
                log.warning("prism thought_evolution fallback: %s", str(exc)[:160])
            finally:
                await client.aclose()

    return _fallback_evolution(clean_topic, matched, gpu_used)
