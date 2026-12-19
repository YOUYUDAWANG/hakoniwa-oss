"""双核自治执行闭环协议与授权边界模型（Step 6 Phase 1 · 纯标准库，零 DB 迁移）。

核心分工：
- 虹夏（生活伴侣）：捕获用户意图、确立验收口径与授权边界、转达总控里程碑与硬红线拍板请求，不下场微观干预代码与发版；
- Kettu 总控（自治编排器）：在授权边界内自主拆单、开独立 worktree 派并行子会话、过滤吹毛求疵审查只修实质回归、
  强制跑单测与 AST/import 门禁、串行执行 `deploy/push.sh --sync-oci`，命中不可逾越硬红线时立刻停机回传拍板摘要。
"""

from __future__ import annotations

from dataclasses import dataclass, field
import json
import re
from typing import Any, Sequence

AUTONOMY_LEVELS: tuple[str, ...] = (
    "supervised",
    "autonomous_standard",
    "readonly_audit",
)
DEFAULT_AUTONOMY_LEVEL = "supervised"

MILESTONE_KINDS: tuple[str, ...] = (
    "progress",
    "wave_completed",
    "blocked",
    "redline_decision",
    "completed",
)

REPORT_START_MARKER = "<<<HAKONIWA_MILESTONE_JSON>>>"
REPORT_END_MARKER = "<<<END_HAKONIWA_MILESTONE_JSON>>>"

_FENCED_BLOCK_RE = re.compile(
    re.escape(REPORT_START_MARKER) + r"\s*(.*?)\s*" + re.escape(REPORT_END_MARKER),
    re.DOTALL,
)
_SHA_RE = re.compile(r"^[0-9a-fA-F]{7,40}$")
_CODE_FENCE_RE = re.compile(r"^```(?:json)?\s*|\s*```$", re.IGNORECASE)


@dataclass(frozen=True)
class HardRedline:
    """不可逾越的系统级硬红线，永不可被任何授权级别或外部参数移除或弱化。"""

    code: str
    label: str
    description: str

    def render(self) -> str:
        return f"[{self.code}] {self.label}：{self.description}"


HARD_STOP_REDLINES: tuple[HardRedline, ...] = (
    HardRedline(
        code="delete_production_data",
        label="禁止删除生产数据或删表",
        description="禁止执行删除生产数据、DROP/TRUNCATE 生产表、不可逆破坏性迁移或清空真实用户数据目录。",
    ),
    HardRedline(
        code="expand_external_permissions",
        label="禁止扩大外部权限/发真信/动资金",
        description="禁止扩大外部访问权限、对外发送真实邮件/消息、修改外部账号安全策略或触发真实资金与付费操作。",
    ),
    HardRedline(
        code="production_cutover_window",
        label="禁止擅自触发生产切主停写窗口",
        description="禁止未经本人明确拍板执行生产主备切主、停写维护窗口或集群代际号（cluster_epoch）切换。",
    ),
    HardRedline(
        code="deploy_failure_manual_rollback",
        label="发布失败需人工介入回滚时强制停机",
        description="当发布失败且自动回滚异常、健康检查持续不通过或需人工介入止损回滚时，立即停止后续波次并上报。",
    ),
)

HARD_STOP_REDLINE_CODES: frozenset[str] = frozenset(r.code for r in HARD_STOP_REDLINES)
HARD_STOP_REDLINE_BY_CODE: dict[str, HardRedline] = {r.code: r for r in HARD_STOP_REDLINES}
HARD_STOP_REDLINE_TEXTS: tuple[str, ...] = tuple(r.render() for r in HARD_STOP_REDLINES)


def _clean_line(raw: Any, *, max_len: int = 240) -> str:
    return " ".join(str(raw or "").split()).strip()[:max_len]


def normalize_string_list(
    raw: Sequence[str] | str | None,
    *,
    max_items: int = 20,
    max_len: int = 240,
) -> tuple[str, ...]:
    """将字符串或字符串序列规范化为去重、去空的只读元组。"""
    if raw is None:
        return ()
    if isinstance(raw, str):
        parts = [p.strip() for p in re.split(r"[\r\n;；]+", raw) if p.strip()]
    elif isinstance(raw, (list, tuple, set, frozenset)):
        parts = [str(p or "").strip() for p in raw]
    else:
        raise ValueError("列表参数必须是字符串或字符串列表")
    out: list[str] = []
    seen: set[str] = set()
    for item in parts:
        cleaned = _clean_line(item, max_len=max_len)
        if not cleaned or cleaned in seen:
            continue
        seen.add(cleaned)
        out.append(cleaned)
        if len(out) >= max_items:
            break
    return tuple(out)


def normalize_autonomy_level(raw: Any, *, default: str = DEFAULT_AUTONOMY_LEVEL) -> str:
    """校验并规范化自治级别；空值回落默认值，非法值明确抛出 ValueError。"""
    val = str(raw or "").strip().lower()
    if not val:
        return default
    if val not in AUTONOMY_LEVELS:
        allowed = " / ".join(AUTONOMY_LEVELS)
        raise ValueError(f"autonomy_level 只能是 {allowed}（收到：{val}）")
    return val


def enforce_hard_redlines(extra_redlines: Sequence[str] | str | None = None) -> tuple[str, ...]:
    """始终置顶并锁定全部不可逾越硬红线，再追加去重后的附加业务红线。"""
    extras = normalize_string_list(extra_redlines, max_items=16, max_len=240)
    merged: list[str] = list(HARD_STOP_REDLINE_TEXTS)
    seen = set(merged)
    for item in extras:
        if item in seen:
            continue
        # 若调用方仅传了硬红线 code，则不再重复追加
        if item.strip("[] ") in HARD_STOP_REDLINE_CODES:
            continue
        seen.add(item)
        merged.append(item)
    return tuple(merged)


@dataclass(frozen=True)
class AutonomyPolicy:
    """Kettu 总控授权边界策略（不可变值对象）。"""

    level: str = DEFAULT_AUTONOMY_LEVEL
    extra_redlines: tuple[str, ...] = ()
    max_parallel_workers: int = 3
    allow_worktree_split: bool = False
    allow_serial_deploy: bool = False
    allow_write: bool = True

    def __post_init__(self) -> None:
        lvl = normalize_autonomy_level(self.level)
        object.__setattr__(self, "level", lvl)
        object.__setattr__(self, "extra_redlines", normalize_string_list(self.extra_redlines, max_items=16))
        workers = max(1, min(int(self.max_parallel_workers or 1), 8))
        object.__setattr__(self, "max_parallel_workers", workers)
        if lvl == "readonly_audit":
            object.__setattr__(self, "allow_write", False)
            object.__setattr__(self, "allow_worktree_split", False)
            object.__setattr__(self, "allow_serial_deploy", False)
        elif lvl == "supervised":
            object.__setattr__(self, "allow_serial_deploy", False)

    @property
    def effective_redlines(self) -> tuple[str, ...]:
        return enforce_hard_redlines(self.extra_redlines)

    @property
    def is_autonomous(self) -> bool:
        return self.level == "autonomous_standard"

    @property
    def is_readonly(self) -> bool:
        return self.level == "readonly_audit"

    def to_dict(self) -> dict[str, Any]:
        return {
            "autonomy_level": self.level,
            "extra_redlines": list(self.extra_redlines),
            "hard_redline_codes": list(HARD_STOP_REDLINE_CODES),
            "max_parallel_workers": self.max_parallel_workers,
            "allow_worktree_split": self.allow_worktree_split,
            "allow_serial_deploy": self.allow_serial_deploy,
            "allow_write": self.allow_write,
        }

    @classmethod
    def from_dict(cls, raw: dict[str, Any] | None) -> AutonomyPolicy:
        if not isinstance(raw, dict):
            return build_autonomy_policy()
        return build_autonomy_policy(
            raw.get("autonomy_level") or raw.get("level") or "",
            redlines=raw.get("extra_redlines") if "extra_redlines" in raw else raw.get("redlines"),
            max_parallel_workers=int(raw.get("max_parallel_workers") or 3),
        )


def build_autonomy_policy(
    autonomy_level: str = "",
    *,
    redlines: Sequence[str] | str | None = None,
    max_parallel_workers: int = 3,
) -> AutonomyPolicy:
    """按授权档位构造带硬红线护栏的 `AutonomyPolicy`。"""
    lvl = normalize_autonomy_level(autonomy_level)
    extras = normalize_string_list(redlines, max_items=16)
    if lvl == "autonomous_standard":
        return AutonomyPolicy(
            level=lvl,
            extra_redlines=extras,
            max_parallel_workers=max_parallel_workers,
            allow_worktree_split=True,
            allow_serial_deploy=True,
            allow_write=True,
        )
    if lvl == "readonly_audit":
        return AutonomyPolicy(
            level=lvl,
            extra_redlines=extras,
            max_parallel_workers=1,
            allow_worktree_split=False,
            allow_serial_deploy=False,
            allow_write=False,
        )
    return AutonomyPolicy(
        level="supervised",
        extra_redlines=extras,
        max_parallel_workers=1,
        allow_worktree_split=False,
        allow_serial_deploy=False,
        allow_write=True,
    )


@dataclass(frozen=True)
class GoalBrief:
    """虹夏向 Kettu 总控下达的持久目标契约。"""

    goal: str
    project: str = "箱庭"
    title: str = ""
    acceptance_criteria: tuple[str, ...] = ()
    policy: AutonomyPolicy = field(default_factory=AutonomyPolicy)
    context_notes: str = ""

    def __post_init__(self) -> None:
        cleaned_goal = str(self.goal or "").strip()
        if not cleaned_goal:
            raise ValueError("GoalBrief 需要非空的 goal 目标说明")
        object.__setattr__(self, "goal", cleaned_goal)
        object.__setattr__(self, "project", _clean_line(self.project or "箱庭", max_len=64) or "箱庭")
        eff_title = _clean_line(self.title, max_len=96) or _clean_line(cleaned_goal.splitlines()[0], max_len=64)
        object.__setattr__(self, "title", eff_title)
        object.__setattr__(self, "acceptance_criteria", normalize_string_list(self.acceptance_criteria, max_items=20))
        object.__setattr__(self, "context_notes", str(self.context_notes or "").strip()[:1200])

    def to_dict(self) -> dict[str, Any]:
        return {
            "goal": self.goal,
            "project": self.project,
            "title": self.title,
            "acceptance_criteria": list(self.acceptance_criteria),
            "policy": self.policy.to_dict(),
            "context_notes": self.context_notes,
        }


@dataclass(frozen=True)
class MilestoneReport:
    """Kettu 总控向虹夏回传的高信噪比结构化里程碑/拍板摘要。"""

    kind: str
    summary: str
    completed_waves: tuple[str, ...] = ()
    commits: tuple[str, ...] = ()
    tests_passed: int | None = None
    tests_failed: int | None = None
    next_step: str = ""
    redline_code: str = ""
    decision_needed: str = ""
    decision_options: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        k = str(self.kind or "").strip().lower()
        if k not in MILESTONE_KINDS:
            raise ValueError(f"MilestoneReport.kind 只能是 {' / '.join(MILESTONE_KINDS)}")
        s = _clean_line(self.summary, max_len=260)
        if not s:
            raise ValueError("MilestoneReport.summary 不能为空")
        rc = str(self.redline_code or "").strip().lower()
        if rc and rc not in HARD_STOP_REDLINE_CODES:
            rc = _clean_line(rc, max_len=64)
        object.__setattr__(self, "kind", k)
        object.__setattr__(self, "summary", s)
        object.__setattr__(self, "completed_waves", normalize_string_list(self.completed_waves, max_items=16, max_len=120))
        object.__setattr__(self, "commits", tuple(c for c in normalize_string_list(self.commits, max_items=16, max_len=40) if _SHA_RE.fullmatch(c)))
        object.__setattr__(self, "next_step", _clean_line(self.next_step, max_len=200))
        object.__setattr__(self, "redline_code", rc)
        object.__setattr__(self, "decision_needed", _clean_line(self.decision_needed, max_len=260))
        object.__setattr__(self, "decision_options", normalize_string_list(self.decision_options, max_items=6, max_len=120))

    @property
    def needs_owner_decision(self) -> bool:
        return self.kind == "redline_decision" or bool(self.redline_code) or bool(self.decision_needed)

    def to_dict(self) -> dict[str, Any]:
        return {
            "kind": self.kind,
            "summary": self.summary,
            "completed_waves": list(self.completed_waves),
            "commits": list(self.commits),
            "tests_passed": self.tests_passed,
            "tests_failed": self.tests_failed,
            "next_step": self.next_step,
            "redline_code": self.redline_code,
            "decision_needed": self.decision_needed,
            "decision_options": list(self.decision_options),
            "needs_owner_decision": self.needs_owner_decision,
        }

    def to_companion_summary(self) -> str:
        return format_companion_handoff(self)


def compile_coordinator_brief(
    brief: GoalBrief | None = None,
    *,
    goal: str = "",
    project: str = "箱庭",
    title: str = "",
    autonomy_level: str = DEFAULT_AUTONOMY_LEVEL,
    redlines: Sequence[str] | str | None = None,
    acceptance_criteria: Sequence[str] | str | None = None,
    context_notes: str = "",
    max_parallel_workers: int = 3,
) -> str:
    """将用户意图 + 验收口径 + 授权红线编译为 Kettu 总控可直接执行的自包含首轮指令。"""
    if brief is None:
        policy = build_autonomy_policy(
            autonomy_level,
            redlines=redlines,
            max_parallel_workers=max_parallel_workers,
        )
        brief = GoalBrief(
            goal=goal,
            project=project,
            title=title,
            acceptance_criteria=normalize_string_list(acceptance_criteria),
            policy=policy,
            context_notes=context_notes,
        )

    pol = brief.policy
    if pol.level == "autonomous_standard":
        mode_label = "autonomous_standard（高自主标准闭环）"
        execution_rules = [
            f"自动将目标拆解为独立可验证波次，按需开设独立 git worktree 并行派发最多 {pol.max_parallel_workers} 个隔离编码子会话（严禁直接改动主仓或跨子会话共享同一工作树）。",
            "过滤吹毛求疵的风格/非阻塞意见，只修核心缺陷、功能回归与安全边界问题，不因琐碎噪音停滞交付。",
            "每波次合入前强制在独立临时测试库运行相关单测、AST 守门测试与 `lint-imports`（测完清理临时库，零失败零跳过）。",
            "验证全绿后按序串行执行 `bash deploy/push.sh --sync-oci` 完成 Mac Studio 主服上线与 OCI 薄边缘同步，并核验 `/health` 与 `/health/deep`。",
            "在授权路线图内连续闭环推进直至全部验收口径达成，不得做一两步就停下来等待催促；仅在命中硬红线或出现不可自决的重大架构分歧时停机上报。",
        ]
    elif pol.level == "readonly_audit":
        mode_label = "readonly_audit（纯只读调研与审计）"
        execution_rules = [
            "严格只读分析代码、日志与只读接口，严禁修改任何文件、严禁创建提交、严禁执行部署或写库操作。",
            "输出基于源码与实测证据的结论、风险清单与可执行方案建议，并以结构化里程碑块收尾。",
        ]
    else:
        mode_label = "supervised（单步受控推进）"
        execution_rules = [
            "在独立 git worktree 完成当前单步目标与相关回归测试后本地提交，严禁擅自推送远端或执行 `deploy/push.sh`。",
            "完成后输出清晰证据与结构化里程碑摘要，等待虹夏或本人确认后再进入下一阶段。",
        ]

    sections: list[str] = [
        f"【箱庭双核总控契约 · {brief.project}】",
        f"任务标题：{brief.title}",
        f"授权级别：{mode_label}",
        "",
        "### 1. 持久目标",
        brief.goal,
    ]

    if brief.acceptance_criteria:
        sections.extend(["", "### 2. 验收口径（全部满足方可视为完成）"])
        sections.extend(f"- {item}" for item in brief.acceptance_criteria)
    else:
        sections.extend([
            "",
            "### 2. 验收口径",
            "- 相关回归单测、AST 边界守门与 `lint-imports` 全绿（零失败零跳过），并保留精确 commit SHA 与实测证据。",
        ])

    sections.extend(["", "### 3. 总控执行规范"])
    sections.extend(f"{idx}. {rule}" for idx, rule in enumerate(execution_rules, start=1))

    sections.extend([
        "",
        "### 4. 不可逾越硬红线（命中任意一条必须立即停机，输出 `kind=\"redline_decision\"` 请求本人拍板）",
    ])
    sections.extend(f"- {line}" for line in pol.effective_redlines)

    if brief.context_notes:
        sections.extend(["", "### 5. 补充上下文", brief.context_notes])

    milestone_example = json.dumps(
        {
            "kind": "wave_completed" if pol.is_autonomous else "completed",
            "summary": "一句话概括本轮成果或阻塞点",
            "completed_waves": ["Wave N: 子任务名"],
            "commits": ["<short-sha>"],
            "tests_passed": 0,
            "tests_failed": 0,
            "next_step": "下一波次或待办（已完成则留空）",
            "redline_code": "",
            "decision_needed": "",
            "decision_options": [],
        },
        ensure_ascii=False,
    )
    sections.extend([
        "",
        "### 回执协议（供虹夏直接消费，屏蔽底层终端日志杂音）",
        f"每次到达关键里程碑、完成全部目标或触发硬红线停机时，在回复末尾附上以下结构化 JSON 块：",
        REPORT_START_MARKER,
        milestone_example,
        REPORT_END_MARKER,
    ])
    return "\n".join(sections)


def _as_optional_int(val: Any) -> int | None:
    if isinstance(val, bool) or val is None or val == "":
        return None
    try:
        num = int(val)
    except (TypeError, ValueError):
        return None
    return num if num >= 0 else None


def _parse_report_dict(obj: dict[str, Any]) -> MilestoneReport | None:
    raw = obj.get("milestone") if isinstance(obj.get("milestone"), dict) else obj
    kind = str(raw.get("kind") or "").strip().lower()
    if kind not in MILESTONE_KINDS:
        # 兼容 workshop_delivery 末行回执格式：{"result":"ready"|"pass"|"blocked","head":...,"evidence":...}
        res = str(raw.get("result") or "").strip().lower()
        evidence = _clean_line(raw.get("evidence"), max_len=240)
        head = _clean_line(raw.get("head"), max_len=40)
        if res in ("ready", "pass", "blocked") and evidence:
            mapped_kind = "blocked" if res == "blocked" else "completed"
            commits = (head,) if _SHA_RE.fullmatch(head) else ()
            return MilestoneReport(kind=mapped_kind, summary=evidence, commits=commits)
        return None

    summary = _clean_line(raw.get("summary") or raw.get("decision_needed"), max_len=260)
    if not summary:
        return None
    try:
        return MilestoneReport(
            kind=kind,
            summary=summary,
            completed_waves=normalize_string_list(raw.get("completed_waves"), max_items=16, max_len=120),
            commits=normalize_string_list(raw.get("commits"), max_items=16, max_len=40),
            tests_passed=_as_optional_int(raw.get("tests_passed")),
            tests_failed=_as_optional_int(raw.get("tests_failed")),
            next_step=_clean_line(raw.get("next_step"), max_len=200),
            redline_code=_clean_line(raw.get("redline_code"), max_len=64),
            decision_needed=_clean_line(raw.get("decision_needed"), max_len=260),
            decision_options=normalize_string_list(raw.get("decision_options"), max_items=6, max_len=120),
        )
    except ValueError:
        return None


def parse_milestone_report(text: str) -> MilestoneReport | None:
    """从总控输出中提取结构化里程碑或红线拍板报告；纯日志或非法片段安全返回 None。"""
    raw_text = str(text or "").strip()
    if not raw_text:
        return None

    # 1. 优先提取显式围栏块（多块时取最后一个合法块）
    matches = list(_FENCED_BLOCK_RE.finditer(raw_text))
    for match in reversed(matches):
        chunk = _CODE_FENCE_RE.sub("", match.group(1).strip()).strip()
        try:
            parsed = json.loads(chunk)
        except (ValueError, RecursionError):
            continue
        if isinstance(parsed, dict):
            report = _parse_report_dict(parsed)
            if report is not None:
                return report

    # 2. 次选识别末尾单行 JSON（屏蔽前文长日志）
    lines = [ln.strip() for ln in raw_text.splitlines() if ln.strip() and not ln.strip().startswith("```")]
    for candidate in reversed(lines[-5:]):
        if not (candidate.startswith("{") and candidate.endswith("}")):
            continue
        try:
            parsed = json.loads(candidate)
        except (ValueError, RecursionError):
            continue
        if isinstance(parsed, dict):
            report = _parse_report_dict(parsed)
            if report is not None:
                return report

    return None


def format_companion_handoff(report: MilestoneReport) -> str:
    """将结构化里程碑渲染为给虹夏的高信噪比短报，屏蔽底层终端日志杂音。"""
    kind_labels = {
        "progress": "进展更新",
        "wave_completed": "波次完成",
        "blocked": "执行受阻",
        "redline_decision": "红线拍板",
        "completed": "目标达成",
    }
    tag = kind_labels.get(report.kind, report.kind)
    parts: list[str] = [f"【{tag}】{report.summary}"]
    if report.completed_waves:
        parts.append("已完成波次：" + "；".join(report.completed_waves[:6]))
    if report.commits:
        parts.append("提交：" + ", ".join(c[:8] for c in report.commits[:6]))
    if report.tests_passed is not None or report.tests_failed is not None:
        passed = report.tests_passed if report.tests_passed is not None else 0
        failed = report.tests_failed if report.tests_failed is not None else 0
        parts.append(f"测试：{passed} 通过 / {failed} 失败")
    if report.redline_code:
        hl = HARD_STOP_REDLINE_BY_CODE.get(report.redline_code)
        label = hl.label if hl else report.redline_code
        parts.append(f"命中硬红线：{label}（{report.redline_code}）")
    if report.decision_needed:
        parts.append(f"需本人拍板：{report.decision_needed}")
    if report.decision_options:
        parts.append("可选方案：" + " / ".join(report.decision_options))
    if report.next_step and not report.needs_owner_decision:
        parts.append(f"下一步：{report.next_step}")
    return "\n".join(parts)
