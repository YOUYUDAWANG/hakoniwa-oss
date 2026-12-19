"""箱庭 · 工坊纯规则、项目名识别与验证事实解析单一真源（零内部依赖、零 I/O）。

职责：
- 仅使用 Python 标准库，可被底层协议适配器、状态账本、Kettu 桥接与业务页面无环安全复用；
- 集中维护 `BLUE_PROVIDER`、项目别名与反推规则、安全审批判定、测试命令验证事实提取，以及时间/指纹/摘要纯函数。
"""

from __future__ import annotations

import hashlib
import json
import pathlib
import re
import shlex
from datetime import datetime, timezone
from typing import Any

BLUE_PROVIDER = "antigravity_blue"

# ---------- 项目名归一化与反推（单一真源） ----------

PROJECT_ALIASES: dict[str, str] = {
    "hakoniwa": "箱庭",
    "alife": "箱庭",
    "人生": "箱庭",
    "箱庭": "箱庭",
    "nenrin": "年轮",
    "年轮": "年轮",
    "gacha": "抽卡工坊",
    "抽卡工坊": "抽卡工坊",
    "gacha-framework": "抽卡工坊",
    "抽卡游戏": "抽卡工坊",
    "rigu-box": "日谷自拼盒",
    "rigu-zipinhe": "日谷自拼盒",
    "日谷自拼盒": "日谷自拼盒",
    "mercari": "煤炉管家",
    "煤炉管家": "煤炉管家",
    "buyna": "Buyna",
    "hibi": "日々",
    "日々": "日々",
    "中国代行": "中国代行",
    "kaituan": "开团",
    "agent-autoloop": "中台",
    "no project": "随手对话",
    "scratch": "随手对话",
    "t3-scratch": "随手对话",
    "随手对话": "随手对话",
}

_SCRATCH_PATH_RE = re.compile(
    r"(?:/home/[^/\s]+|/Users/[^/\s]+)?/\.t3/scratch(?:/[^/\s]+)?",
    re.I,
)
_GENERIC_PROJECTS = frozenset({"", "随手对话", "no project", "其他", "scratch", "t3-scratch"})
_T3_TOKEN_RE = re.compile(r"(?<![a-z0-9.])t3(?![a-z0-9])", re.I)

_INFER_PROJECT_RULES_PRIMARY: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("音栖", ("音栖", "yinqi", "lyric", "bilimusic", "music-ios", "网易云", "听歌", "歌词", "曲绘", "播放页")),
    ("煤炉管家", ("煤炉", "mercari", "专拍", "自营商品")),
    ("Buyna", ("buyna",)),
    ("年轮", ("年轮", "nenrin")),
    ("AstrBot", ("爱丽丝", "astrbot", "alice")),
    ("抽卡工坊", ("抽卡", "gacha", "梗脉")),
    ("卡牌套利", ("ebay", "卡牌")),
    ("Agent中台", ("autoloop", "中台")),
    ("日谷自拼盒", ("日谷", "拼盒", "rigu")),
    ("中国代行", ("中国代行", "代行")),
    ("箱庭", ("箱庭", "hakoniwa", "hibi", "alife", "虹夏", "灵动岛")),
    ("日々", ("日々",)),
)
_INFER_PROJECT_RULES_SECONDARY: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("箱庭", ("看图", "放映厅", "工坊", "电子书", "微信读书", "书库", "台面", "心事", "挂念", "自进化", "tks")),
)


def resolve_explicit_project_name(raw: str) -> str:
    """规范化显式传入的目标项目名；空白返回空串，绝不静默回落到「箱庭」。"""
    s = (raw or "").strip()
    if not s:
        return ""
    return PROJECT_ALIASES.get(s.lower()) or PROJECT_ALIASES.get(s) or s


def canon_project_name(raw: str) -> str:
    return resolve_explicit_project_name(raw) or "箱庭"


def infer_project_from_thread(
    project: str,
    title: str = "",
    branch: str = "",
    worktree_path: str = "",
) -> str:
    """当原项目为随手对话 / No project / 其他 / 空时，结合标题、分支与工作目录反推真实项目。"""
    clean = (project or "").strip()
    if clean and clean.lower() not in _GENERIC_PROJECTS:
        return clean
    wt_norm = (worktree_path or "").strip().replace("\\", "/").rstrip("/")
    clean_wt = _SCRATCH_PATH_RE.sub("", wt_norm)
    clean_wt = re.sub(r"^(?:/home|/Users)/[^/\s]+(?:/\.t3/worktrees)?/?", "", clean_wt, flags=re.I)
    hay = f"{title or ''} {branch or ''} {clean_wt}".lower()
    if hay.strip():
        for proj_name, keywords in _INFER_PROJECT_RULES_PRIMARY:
            if any(kw in hay for kw in keywords):
                return proj_name
        for proj_name, keywords in _INFER_PROJECT_RULES_SECONDARY:
            if any(kw in hay for kw in keywords):
                return proj_name
        if _T3_TOKEN_RE.search(hay):
            return "箱庭"
    return "随手对话"


def canon_project(title: str, workspace: str = "") -> str:
    ws_norm = (workspace or "").strip().replace("\\", "/").rstrip("/")
    if (title or "").strip().lower() == "no project" or "/.t3/scratch" in ws_norm:
        return "随手对话"
    candidates: list[str] = []
    if title:
        candidates.append(title)
    if ws_norm:
        parts = [p for p in ws_norm.split("/") if p]
        if "worktrees" in parts:
            wt_idx = parts.index("worktrees")
            if wt_idx + 1 < len(parts):
                candidates.append(parts[wt_idx + 1])
        for seg in reversed(parts[-3:]):
            candidates.append(seg)
            if "-wt-" in seg:
                candidates.append(seg.split("-wt-", 1)[0])
    for raw in candidates:
        s = (raw or "").strip()
        if not s:
            continue
        hit = PROJECT_ALIASES.get(s.lower()) or PROJECT_ALIASES.get(s)
        if hit:
            return hit
        low = s.lower()
        for alias, target in PROJECT_ALIASES.items():
            if len(alias) >= 4 and f"-{alias}-" in f"-{low}-":
                return target
    if title and title.strip():
        return title.strip()
    if ws_norm and "/worktrees/" in ws_norm:
        parts = [p for p in ws_norm.split("/") if p]
        wt_idx = parts.index("worktrees")
        if wt_idx + 1 < len(parts):
            return parts[wt_idx + 1]
    return (pathlib.Path(ws_norm).name if ws_norm else "") or "其他"


# ---------- 审批判定与测试验证命令事实提取（纯函数） ----------

_NPM_TEST_SCRIPT_RE = re.compile(
    r"^(?:test(?:[:_-][\w:-]+)?|[\w-]+[:_-]test|typecheck(?:[:_-][\w:-]+)?|lint(?:[:_-][\w:-]+)?)$",
    re.I,
)
_DIRECT_VERIFY_BINS = frozenset({"pytest", "py.test", "vitest", "jest", "mypy", "tsgo", "tsc"})


def _strip_shell_wrappers(toks: list[str]) -> list[str]:
    idx = 0
    n = len(toks)
    while idx < n:
        tk = toks[idx]
        if "=" in tk and not tk.startswith("-") and tk.split("=", 1)[0].replace("_", "a").isalnum():
            idx += 1
            continue
        low = pathlib.Path(tk).name.lower()
        if low == "nohup":
            idx += 1
            continue
        if low == "env":
            idx += 1
            while idx < n:
                et = toks[idx]
                if et in ("-u", "-C", "-S") and idx + 1 < n:
                    idx += 2
                elif et.startswith("-") or ("=" in et and et.split("=", 1)[0].replace("_", "a").isalnum()):
                    idx += 1
                else:
                    break
            continue
        if low == "nice":
            idx += 1
            while idx < n and toks[idx].startswith("-"):
                idx += 2 if (toks[idx] in ("-n", "--adjustment") and idx + 1 < n) else 1
            continue
        if low == "time":
            idx += 1
            while idx < n and toks[idx].startswith("-"):
                idx += 2 if (toks[idx] in ("-f", "-o") and idx + 1 < n) else 1
            continue
        if low == "timeout":
            idx += 1
            while idx < n and toks[idx].startswith("-"):
                idx += 2 if (toks[idx] in ("-k", "-s", "--kill-after", "--signal") and idx + 1 < n) else 1
            if idx < n:
                idx += 1
            continue
        break
    return toks[idx:]


def _tokens_invoke_verify_runner(toks: list[str]) -> bool:
    rem = _strip_shell_wrappers(toks)
    if not rem:
        return False
    b0 = pathlib.Path(rem[0]).name.lower()
    if b0 in _DIRECT_VERIFY_BINS or rem[0].endswith("scripts/oss_absorption.py"):
        return not any(a in ("--version", "-V", "--help", "-h", "--collect-only") for a in rem[1:])
    if b0 == "ruff":
        non_flags = [x.lower() for x in rem[1:] if not x.startswith("-")]
        return bool(non_flags and non_flags[0] == "check")
    if b0 in ("cargo", "go", "bun"):
        return len(rem) >= 2 and rem[1].lower() == "test"
    if b0 == "node":
        return len(rem) >= 2 and rem[1] in ("--test", "--check")
    if b0 == "xcodebuild":
        return "test" in [x.lower() for x in rem[1:]]
    if b0 in ("npm", "pnpm", "yarn"):
        pos: list[str] = []
        j = 1
        while j < len(rem):
            a = rem[j]
            if a in ("-C", "--prefix", "--dir", "--filter") and j + 1 < len(rem):
                j += 2
                continue
            if a.startswith("-"):
                j += 1
                continue
            pos.append(a)
            j += 1
        if not pos:
            return False
        p0 = pos[0].lower()
        if p0 in ("install", "i", "add", "ci", "remove", "uninstall", "audit"):
            return False
        if p0 in ("exec", "x", "dlx"):
            return len(pos) >= 2 and _tokens_invoke_verify_runner(pos[1:])
        if pathlib.Path(pos[0]).name.lower() in _DIRECT_VERIFY_BINS:
            return True
        if p0 == "run":
            return len(pos) >= 2 and bool(_NPM_TEST_SCRIPT_RE.match(pos[1]))
        return bool(_NPM_TEST_SCRIPT_RE.match(pos[0]))
    if b0 in ("python", "python3") or re.match(r"^python3\.\d+$", b0):
        j = 1
        while j < len(rem):
            a = rem[j]
            if a == "-m" and j + 1 < len(rem):
                mod = rem[j + 1].lower()
                if mod in ("pytest", "unittest", "mypy"):
                    return True
                if mod == "ruff":
                    rest_nf = [x.lower() for x in rem[j + 2 :] if not x.startswith("-")]
                    return bool(rest_nf and rest_nf[0] == "check")
                return False
            if a in ("-W", "-X") and j + 1 < len(rem):
                j += 2
                continue
            if a.startswith("-"):
                j += 1
                continue
            return a.endswith("scripts/oss_absorption.py")
        return False
    if b0 == "uv":
        if len(rem) < 2 or rem[1].lower() != "run":
            return False
        j = 2
        while j < len(rem):
            a = rem[j]
            if a in ("--extra", "--package", "--directory", "--project", "--python", "--with", "--with-editable", "--group") and j + 1 < len(rem):
                j += 2
                continue
            if a.startswith("-"):
                j += 1
                continue
            return _tokens_invoke_verify_runner(rem[j:])
        return False
    return False


def _seg_invokes_verify(seg: str) -> bool:
    s = seg.strip()
    if not s:
        return False
    try:
        toks = shlex.split(s)
    except ValueError:
        toks = s.split()
    return _tokens_invoke_verify_runner(toks)


def _split_shell_outside_quotes(cmd_s: str, operators: tuple[str, ...]) -> list[tuple[str, str]]:
    """按引号感知方式切分 shell 复合命令，返回 [(segment, following_op), ...]。引号内的 && / || / | / ; 不视为操作符。"""
    s = cmd_s or ""
    ops_sorted = sorted(operators, key=len, reverse=True)
    out: list[tuple[str, str]] = []
    buf: list[str] = []
    quote: str | None = None
    i = 0
    n = len(s)
    while i < n:
        ch = s[i]
        if quote is not None:
            buf.append(ch)
            if ch == "\\" and quote == '"' and i + 1 < n:
                buf.append(s[i + 1])
                i += 2
                continue
            if ch == quote:
                quote = None
            i += 1
            continue
        if ch == "\\" and i + 1 < n:
            buf.append(ch)
            buf.append(s[i + 1])
            i += 2
            continue
        if ch in ("'", '"'):
            quote = ch
            buf.append(ch)
            i += 1
            continue
        matched_op = next((op for op in ops_sorted if s.startswith(op, i)), None)
        if matched_op is not None:
            out.append(("".join(buf).strip(), matched_op))
            buf.clear()
            i += len(matched_op)
            continue
        buf.append(ch)
        i += 1
    out.append(("".join(buf).strip(), ""))
    return out


def _classify_verify_command_shape(cmd_s: str) -> tuple[bool, bool]:
    """返回 `(any_verify_in_cmd, exit_zero_proves_verify_passed)`。"""
    parts = _split_shell_outside_quotes(cmd_s or "", ("&&", "||", ";", "|", "\n"))
    any_verify = any(_seg_invokes_verify(seg) for seg, _ in parts)
    has_or = any(op == "||" for _, op in parts)
    if not any_verify or has_or:
        return any_verify, False
    stmts = [seg for seg, _ in _split_shell_outside_quotes(cmd_s or "", (";", "\n")) if seg]
    if not stmts:
        return any_verify, False
    if any(
        _seg_invokes_verify(seg)
        for prev in stmts[:-1]
        for seg, _ in _split_shell_outside_quotes(prev, ("&&", "|"))
    ):
        return True, False
    proven_in_last = False
    for and_leg, _ in _split_shell_outside_quotes(stmts[-1], ("&&",)):
        pipe_stages = [ps for ps, _ in _split_shell_outside_quotes(and_leg, ("|",)) if ps]
        if not pipe_stages:
            continue
        if any(_seg_invokes_verify(ps) for ps in pipe_stages[:-1]):
            return True, False
        if _seg_invokes_verify(pipe_stages[-1]):
            proven_in_last = True
    return any_verify, proven_in_last


def is_approval_request(req: dict[str, Any] | None, *, has_actionable_plan: bool = False) -> bool:
    """全仓唯一安全审批判定真源（覆盖 approval/permission/command/file_change/plan 及带 decisions 的请求）。"""
    if not isinstance(req, dict):
        return False
    if bool(req.get("is_approval")) or bool(req.get("allowed_decisions")) or bool(req.get("decisions")):
        return True
    kind = str(req.get("kind") or "").strip().lower()
    if ("approv" in kind) or ("permission" in kind):
        return True
    if kind in ("command", "file_change", "plan", "command_approval", "file_approval", "plan_approval"):
        return True
    return False


def extract_turn_verify_facts(activities: list[dict[str, Any]] | None, run_id: str = "") -> dict[str, Any]:
    """从工坊活动流提取本轮真实执行过的测试/校验命令与整数退出码（区分原生结构化退出码与历史文本解析，禁止低可信历史通过消解原生结构化失败，排除装包/提交参数伪匹配与长命令前缀碰撞）。"""
    native_passed_cmds: list[str] = []
    history_passed_cmds: list[str] = []
    native_failed_unfixed: list[str] = []
    history_failed_unfixed: list[str] = []
    target_run = (run_id or "").strip()
    for act in activities or []:
        if not isinstance(act, dict) or str(act.get("type") or "") != "command_execution":
            continue
        act_run = str(act.get("run_id") or "").strip()
        if target_run and act_run != target_run:
            continue
        cmd_s = str(act.get("command") or act.get("title") or "").strip()
        any_verify, proves_pass = _classify_verify_command_shape(cmd_s)
        if not cmd_s or not any_verify:
            continue
        norm_cmd = re.sub(r"\s+", " ", cmd_s)
        st = str(act.get("status") or "").lower()
        ec = act.get("exit_code")
        ec_src = str(act.get("exit_code_source") or "").strip().lower()
        if st == "failed" or (isinstance(ec, int) and not isinstance(ec, bool) and ec != 0):
            if ec_src == "history_text":
                if norm_cmd not in history_failed_unfixed:
                    history_failed_unfixed.append(norm_cmd)
            else:
                if norm_cmd not in native_failed_unfixed:
                    native_failed_unfixed.append(norm_cmd)
        elif proves_pass and st == "completed" and isinstance(ec, int) and not isinstance(ec, bool) and ec == 0:
            if ec_src == "history_text":
                history_passed_cmds.append(norm_cmd)
                # 历史文本解析出的退出码 0 只能消解历史文本失败，绝不能洗白先前的原生结构化失败
                if norm_cmd in history_failed_unfixed:
                    history_failed_unfixed.remove(norm_cmd)
            else:
                native_passed_cmds.append(norm_cmd)
                if norm_cmd in native_failed_unfixed:
                    native_failed_unfixed.remove(norm_cmd)
                if norm_cmd in history_failed_unfixed:
                    history_failed_unfixed.remove(norm_cmd)
    all_failed = [*native_failed_unfixed, *[c for c in history_failed_unfixed if c not in native_failed_unfixed]]
    if all_failed:
        return {"kind": "verified_fail", "commands": [c[:100] for c in all_failed[:4]]}
    if native_passed_cmds:
        return {"kind": "verified_pass", "commands": [c[:100] for c in native_passed_cmds[-4:]]}
    if history_passed_cmds:
        return {"kind": "history_pass", "commands": [c[:100] for c in history_passed_cmds[-4:]]}
    return {"kind": "none", "commands": []}


# ---------- 时间、指纹、摘要与紧急度纯函数 ----------

_LEGACY_WATCH_SIG_HEX_RE = re.compile(r"^(completed|failed):(\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}):[0-9a-f]{8}$")


def _json_dict(raw: Any) -> dict[str, Any]:
    if isinstance(raw, dict):
        return raw
    if isinstance(raw, str) and raw.strip():
        try:
            parsed = json.loads(raw)
            if isinstance(parsed, dict):
                return parsed
        except ValueError:
            return {}
    return {}


def run_ordinal(run_id: Any) -> int | None:
    """设备给的执行标识末尾是第几次运行（「…:ordinal:6」）。认不出就不报，不自己编。"""
    m = re.search(r"ordinal:(\d+)$", str(run_id or ""))
    return int(m.group(1)) if m else None


def _parse_dt(raw: Any) -> datetime | None:
    if isinstance(raw, datetime):
        return raw if raw.tzinfo else raw.replace(tzinfo=timezone.utc)
    s = str(raw or "").strip()
    if not s:
        return None
    try:
        dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
        return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
    except ValueError:
        return None


def _iso(dt: datetime | None) -> str:
    if dt is None:
        return ""
    return dt.astimezone(timezone.utc).isoformat(timespec="seconds")


def _stable_digest(*parts: Any) -> str:
    raw = "\x1f".join(str(p or "").strip() for p in parts)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]


def _canonical_watch_sig(sig: str) -> str:
    """将历史遗留的 completed:<ts>:<8hex> 尾缀归一化为 completed:<ts>，保证跨版本平滑兼容、绝不因升级重扫旧回执。"""
    s = str(sig or "").strip()
    m = _LEGACY_WATCH_SIG_HEX_RE.match(s)
    return f"{m.group(1)}:{m.group(2)}" if m else s


def _watch_sig_same(a: str, b: str) -> bool:
    ca, cb = _canonical_watch_sig(a), _canonical_watch_sig(b)
    return bool(ca and cb and ca == cb)


def _clip_final_excerpt(text: str, *, limit: int = 2400) -> str:
    """保留长终答的开头结论与末尾验证/实测段落，避免截断丢掉文末测试与读回证据。"""
    clean = str(text or "").strip()
    if len(clean) <= limit:
        return clean
    sep = "\n…（中略）…\n"
    if limit <= len(sep) + 20:
        return clean[: max(1, limit)]
    avail = limit - len(sep)
    head_len = min(avail // 2, max(20, avail // 2 - (50 if avail >= 900 else 0)))
    tail_len = max(1, avail - head_len)
    return f"{clean[:head_len].rstrip()}{sep}{clean[-tail_len:].lstrip()}"


def _watch_state_sig(th: dict[str, Any]) -> str:
    """生成会话有意义进展的稳定指纹：优先使用真实完成时刻，缺失时回退内容哈希而非易抖动 updated_at。"""
    st = str(th.get("status") or "idle").strip().lower()
    if st == "waiting":
        pr = th.get("pending_request") if isinstance(th.get("pending_request"), dict) else {}
        req_id = str(pr.get("request_id") or "").strip()
        if req_id:
            return f"waiting:{req_id}"
        q_blob = json.dumps(pr.get("questions") or pr.get("prompt") or pr.get("title") or "", ensure_ascii=False, sort_keys=True)
        return f"waiting:h:{_stable_digest(q_blob, th.get('latest_message'))}"
    done_at = str(th.get("last_run_completed_at") or "").strip()[:19]
    if done_at:
        return f"{st}:{done_at}"
    body_fp = _stable_digest(th.get("latest_message"), th.get("last_error"))
    return f"{st}:h:{body_fp}"


def _short_env_label(env_lbl: str) -> str:
    s = (env_lbl or "").strip()
    low = s.lower()
    if "🐝" in s or "macbook" in low:
        return "🐝"
    if "wsl" in low or "nijika" in low:
        return "WSL"
    if "oci" in low or "macmini" in low:
        return "OCI"
    if "kettu" in low or "studio" in low:
        return "Studio"
    return s[:6]


def thread_status_urgency(th: dict[str, Any]) -> int:
    """多机合并总览单点紧急度纯函数：阻塞待拍板(5) > 未结案报错/卡死(4) > 运行中(3) > 后台派活静置(2) > 未结案完工/闲置(1) > 已收尾归档(0)。"""
    if bool(th.get("archived")) or bool(th.get("settled")):
        return 0
    st_val = str(th.get("status") or "idle").strip().lower()
    has_req = bool(th.get("has_pending_request")) or bool(th.get("pending_request"))
    if st_val == "waiting" and (has_req or not bool(th.get("is_dispatch"))):
        return 5
    if st_val in ("failed", "stalled"):
        return 4
    if st_val in ("running", "starting", "queued", "preparing"):
        return 3
    if st_val == "waiting":
        return 2
    return 1


class WorkshopError(RuntimeError):
    """工坊会话操作错误基类。"""

    def __init__(self, message: str, *, code: str = "", accepted: bool = False) -> None:
        super().__init__(message)
        self.code = code
        self.accepted = accepted


class WorkshopRequestChanged(WorkshopError):
    """工坊提问或目标版本已变化，拒绝代答。"""

    def __init__(self, message: str = "这条提问已经变化或失效，请刷新后再处理。") -> None:
        super().__init__(message, code="request_changed", accepted=False)


class WorkshopUncertainDeliveryError(WorkshopError):
    """工坊写操作已发出但未收到可核实回执，严禁盲目重发。"""

    def __init__(
        self,
        message: str,
        *,
        environment_id: str = "",
        expected_answers: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(message, code="uncertain_delivery", accepted=False)
        self.environment_id = environment_id
        self.expected_answers = expected_answers


def parent_thread_id(th: dict[str, Any]) -> str:
    """提取子代理会话的父会话 ID。"""
    if not isinstance(th, dict):
        return ""
    lineage = th.get("lineage") if isinstance(th.get("lineage"), dict) else {}
    for raw in (
        lineage.get("parentThreadId"),
        th.get("parentThreadId"),
        th.get("parent_thread_id"),
    ):
        s = str(raw or "").strip()
        if s:
            return s
    return ""


def is_subagent_thread(th: dict[str, Any], *, tid: str = "") -> bool:
    """判定是否为派生子代理会话（不应混入工坊详览主列表）。"""
    if not isinstance(th, dict):
        return (tid or "").strip().startswith("thread:delegated-task:")
    if th.get("is_subagent") is True:
        return True
    eff_tid = (tid or str(th.get("thread_id") or th.get("id") or "")).strip()
    if eff_tid.startswith("thread:delegated-task:"):
        return True
    if parent_thread_id(th):
        return True
    lineage = th.get("lineage") if isinstance(th.get("lineage"), dict) else {}
    rel = str(lineage.get("relationshipToParent") or th.get("relationshipToParent") or "").strip().lower()
    return rel == "subagent"


def parse_thread_ref(raw: str) -> tuple[str, str]:
    """拆分 `<env_id>:<thread_id>`；保留 `mcp:launch:...` 等自带冒号的 thread_id。"""
    s = (raw or "").strip()
    if ":" not in s:
        return "", s
    head, rest = s.split(":", 1)
    if rest and (
        head == "kettu-studio"
        or head.startswith("env-")
        or (len(head) == 36 and head.count("-") == 4)
    ):
        return head, rest
    return "", s


def merge_overview_threads(
    base_threads: list[dict[str, Any]],
    peer_threads: list[dict[str, Any]],
    projected_threads: list[dict[str, Any]],
    *,
    limit: int | None = 48,
) -> list[dict[str, Any]]:
    """统一合并工坊详览列表：排除子代理任务、合并投影纠偏字段并按紧急度与更新时间排序。"""
    proj_by_key: dict[tuple[str, str], dict[str, Any]] = {}
    clean_projected: list[dict[str, Any]] = []
    for item in projected_threads:
        if not isinstance(item, dict) or is_subagent_thread(item):
            continue
        k = (str(item.get("environment_id") or ""), str(item.get("thread_id") or ""))
        if not k[1]:
            continue
        proj_by_key[k] = item
        clean_projected.append(item)

    seen: set[tuple[str, str]] = set()
    combined: list[dict[str, Any]] = []
    for src_is_base, bucket in ((True, base_threads), (False, peer_threads), (False, clean_projected)):
        for raw in bucket:
            if not isinstance(raw, dict) or is_subagent_thread(raw):
                continue
            k = (str(raw.get("environment_id") or ""), str(raw.get("thread_id") or ""))
            if not k[1] or k in seen:
                continue
            seen.add(k)
            item = dict(raw)
            if src_is_base and k in proj_by_key:
                proj = proj_by_key[k]
                proj_dt = _parse_dt(proj.get("updated_at"))
                item_dt = _parse_dt(item.get("updated_at"))
                proj_fresh = (
                    proj_dt is not None and (item_dt is None or proj_dt >= item_dt)
                ) or (proj_dt is None and item_dt is None)
                if proj.get("settled") and not item.get("settled") and proj_fresh:
                    item["settled"] = True
                live = ("running", "starting", "queued", "preparing")
                if (
                    "active_run_id" not in item and k[0] and proj_dt is not None and proj_fresh
                    and item.get("status") in live and proj.get("status") in live and proj.get("active_run_id")
                ):
                    item["active_run_id"] = proj["active_run_id"]
                if proj.get("pending_request") and not item.get("pending_request"):
                    item["pending_request"] = proj["pending_request"]
                    item["has_pending_request"] = True
                if proj.get("last_error") and not item.get("last_error"):
                    item["last_error"] = proj["last_error"]
            inferred_proj = infer_project_from_thread(
                str(item.get("project") or ""),
                str(item.get("title") or ""),
                str(item.get("branch") or ""),
                str(item.get("worktree_path") or ""),
            )
            item["project"] = inferred_proj
            raw_pt = str(item.get("project_title") or "").strip()
            if not raw_pt or raw_pt.lower() in ("no project", "随手对话", "其他"):
                item["project_title"] = inferred_proj
            combined.append(item)

    def _sort_ts(raw_ts: Any) -> float:
        dt = _parse_dt(raw_ts)
        return dt.timestamp() if dt is not None else 0.0

    ordered = sorted(
        combined,
        key=lambda x: (thread_status_urgency(x), _sort_ts(x.get("updated_at")), str(x.get("updated_at") or "")),
        reverse=True,
    )
    return ordered[:limit] if limit is not None else ordered


def _format_respond_chosen(
    *,
    decision: str = "",
    answers: dict[str, Any] | None = None,
    feedback: str = "",
    default: str = "已在台面处理",
) -> str:
    """统一提取答复展示文案（按 feedback -> decision -> answers 顺序）。"""
    fb = str(feedback or "").strip()
    if fb:
        return fb[:80]
    dec = str(decision or "").strip()
    if dec:
        return dec[:80]
    if isinstance(answers, dict) and answers:
        vals: list[str] = []
        for v in answers.values():
            if isinstance(v, (list, tuple)):
                joined = "、".join(str(x).strip() for x in v if str(x).strip())
                if joined:
                    vals.append(joined)
            elif str(v or "").strip():
                vals.append(str(v).strip())
        if vals:
            return "、".join(vals)[:80]
    return default
