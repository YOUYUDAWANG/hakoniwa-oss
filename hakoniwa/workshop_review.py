"""工坊默认按风险分级审查策略单一真源（2026-12-01 用户拍板）。

规则摘要：
1. 低风险（low）：纯文案、间距、不动业务状态的小界面改动等；跑相关测试并实际打开页面/客户端验收，
   不默认排独立审查，有明显疑点才加。
2. 普通功能（normal）：做一次独立审查，只把会让功能出错或导致明显回归的问题判为阻塞；
   修完定向复核该阻塞项，不重新排全量审；小瑕疵记下来、不堵交付。
3. 高风险（high）：鉴权、数据迁移、会重复执行的操作、跨端状态同步及放行策略/守门测试自身等
   保留严格多轮审查，每一轮明确验证目标且幂等防重放。
4. 按实际变更和影响面分级而不是标题/行数；diff 缺失或截断、无法确定时一律 fail-closed 不可按低风险放行；
   新增高风险证据单调升级。
5. 已有审批/上线红线仍独立生效；所有在审高风险单（如 ref 原定 Codex 终审）保留原审查和终审，
   无回填、无降级、不替换。
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any

POLICY_VERSION = "2026-12-01.v1"

TIER_LOW = "low"
TIER_NORMAL = "normal"
TIER_HIGH = "high"
TIER_ORDER: dict[str, int] = {TIER_LOW: 0, TIER_NORMAL: 1, TIER_HIGH: 2}
TIER_LABELS: dict[str, str] = {
    TIER_LOW: "低风险",
    TIER_NORMAL: "普通功能",
    TIER_HIGH: "高风险",
}

PASS_VERDICTS = frozenset({"pass", "approved", "pass_with_notes", "ok"})
BLOCK_VERDICTS = frozenset({"block", "blocked", "changes_requested", "fail", "failed", "needs_fix", "reject"})
_UNKNOWN_HANDS = frozenset({"", "unknown", "none", "null", "auto", "system", "anonymous", "bot"})

_REDLINE_PROJ_RE = re.compile(r"煤炉|mercari|ebay|www\.buyna\.jp", re.I)
_AUTH_PATH_RE = re.compile(
    r"(?:^|/)(?:auth|seal|oauth|passkeys|config|privacy_scan)\.py$|"
    r"(?:^|/)\.env(?:\.[^/]+)?$|"
    r"(?:^|/)(?:secrets?|credentials?|keychain|acl|permissions?)(?:[./_-]|$)",
    re.I,
)
_AUTH_DIFF_RE = re.compile(
    r"\b(?:auth\.(?:require|allows|principal)|ScopeError|seal_key|oauth_tokens|api_keys|passkeys|jwt|hmac)\b|"
    r"-----BEGIN [A-Z ]*PRIVATE KEY-----",
    re.I,
)
_MIGRATION_PATH_RE = re.compile(r"(?:^|/)migrations/.*\.sql$|(?:^|/)schema\.sql$", re.I)
_MIGRATION_DIFF_RE = re.compile(
    r"\b(?:ALTER|CREATE|DROP|TRUNCATE)\s+(?:TABLE|INDEX|COLUMN|SCHEMA|VIEW|TRIGGER)\b|"
    r"\bDELETE\s+FROM\b|\bschema_migrations\b",
    re.I,
)
_REPEATABLE_PATH_RE = re.compile(
    r"(?:^|/)(?:backfill|release_watch|events|event_coalescer|follow|jobs_registry|"
    r"brain/schedule|mail|gdrive_ops|cinema_media|routines|media_routines)\.py$|"
    r"(?:^|/)deploy/(?:apply|push|release-lock|backup|backup-light|restore-drill)\.sh$|"
    r"(?:^|/)deploy/.*\.timer$",
    re.I,
)
_REPEATABLE_DIFF_RE = re.compile(
    r"\b(?:idempoten\w*|dedup\w*|replay\w*|requeue\w*|backfill\w*|release-lock|"
    r"ON\s+CONFLICT|FOR\s+UPDATE|duplicate_exec|repeatable_op|flock|systemd|cron)\b",
    re.I,
)
_CROSS_END_SYNC_PATH_RE = re.compile(
    r"(?:^|/)(?:t3_native|t3_peers|t3_rpc|t3_workspace|nijika_bridge|goal_sync|sense_sync|"
    r"gcal|caldav|fanear|fanear_dav|phone_live|apns|streams)\.py$|"
    r"(?:^|/)deploy/runtime/(?:nijika_bridge_client|nijika_hermes_daemon)\.py$|"
    r"(?:^|/)deploy/wsl/(?:t3_gateway|t3_mcp_bridge)\.py$|"
    r"(?:^|/)deploy/mac/.*(?:sync|push|renew).*\.py$|"
    r"(?:^|/)clients/.*(?:Sync|Store|Bridge).*\.swift$",
    re.I,
)
_CROSS_END_SYNC_DIFF_RE = re.compile(
    r"\b(?:sync_once|t3_threads|nijika_watches|resource_changed|cross_device|cross_end|"
    r"state_sync|bridge_status|live_lane|sync_live_lane|cursor\.nenrin_changes|ws_rpc)\b",
    re.I,
)
_REVIEW_GATE_PATH_RE = re.compile(
    r"(?:^|/)(?:workshop_review|t3_dispatch|card_actions|confirm_cards|hands)\.py$|"
    r"(?:^|/)deploy/hands/(?:t3-run\.sh|t3-release\.sh|self_evolve\.py|self_evolve_prompts\.py|HANDBOOK\.md)$|"
    r"(?:^|/)tests/test_(?:backend_standard|open_source_boundary|coherence_contracts|workshop_review|t3_dispatch|access_gates|auth)\.py$",
    re.I,
)

_CSS_EXT_RE = re.compile(r"\.css$", re.I)
_UI_CODE_EXT_RE = re.compile(r"\.(?:js|mjs|ts|tsx|jsx|html|vue|svelte|swift)$", re.I)
_TEST_FILE_RE = re.compile(r"(?:^|/)tests?/|Tests?\.swift$|\.test\.[jt]sx?$|\.spec\.[jt]sx?$", re.I)
_SAFE_DOC_EXT_RE = re.compile(r"\.(?:md|txt)$", re.I)
_POLICY_DOC_RE = re.compile(r"(?:^|/)(?:AGENTS|SOUL|HANDBOOK|SKILL|USER_STANDARDS|backend-standard)\.md$", re.I)

# UI 代码纯文案/间距严格黑名单（覆盖逻辑/状态/路由/事件/交互属性）
_UI_BANNED_LOGIC_RE = re.compile(
    r"/api/|https?://|#/[a-z]|hakoniwa://|\bfetch\s*\(|\bXMLHttpRequest\b|\bWebSocket\b|"
    r"\blocalStorage\b|\bsessionStorage\b|\bindexedDB\b|document\.cookie|\bpostMessage\b|"
    r"\b(?:if|else|for|while|switch|case|return|throw|try|catch|await|async|function|import|export|delete|new)\b|"
    r"\bclass\s+[A-Za-z_$]|=>|\b(?:setState|useState|useEffect|useReducer|dispatch|addEventListener|removeEventListener|navigate|emit|publish|subscribe)\s*\(|"
    r"\b(?:on[a-z]{3,}|href|src|action|method|dataset|data-[a-z0-9-]+|route|path|url|event|endpoint|command|op|type|key|id|name|value)\s*[:=]|"
    r"\b(?:state|store|status|mode|role|scope|token|auth|permission|enabled|disabled|selected|checked|count|total|price|amount)\s*[.=]|"
    r"\b(?:SELECT|INSERT|UPDATE|DELETE)\s+",
    re.I,
)
# UI 代码中仅允许修改明确的展示文案或间距上下文
_UI_DISPLAY_CTX_RE = re.compile(
    r"\bel\s*\(\s*['\"](?:button|span|p|div|h[1-6]|label|small|strong|em|li|dt|dd|th|td|caption|figcaption|legend)['\"]|"
    r"\b(?:textContent|innerText|placeholder|title|aria-label|ariaLabel|alt|label|caption|hint|emptyText|buttonText|confirmLabel|cancelLabel)\s*[:=]|"
    r"\b(?:Text|Label|Button)\s*\(|"
    r"<(?:button|span|p|div|h[1-6]|label|small|strong|em|li|th|td|a)\b[^>]*>[^<>]+</|"
    r"\.(?:padding|frame|spacing|font)\s*\(",
    re.I,
)
# CSS 严格属性白名单：只允许纯间距/排版/视觉呈现属性（不含任意 --* 自定义属性，杜绝多行规则隐藏/禁用元素）
_CSS_SAFE_PROP_RE = re.compile(
    r"^(?:padding(?:-(?:top|right|bottom|left|inline|block))?|"
    r"margin(?:-(?:top|right|bottom|left|inline|block))?|"
    r"gap|row-gap|column-gap|"
    r"font-(?:size|weight|family|style)|line-height|letter-spacing|text-(?:align|decoration|transform)|"
    r"color|background-color|border(?:-(?:top|right|bottom|left|color|width|style|radius))?|"
    r"box-shadow|outline(?:-offset|-color)?|"
    r"width|height|min-width|max-width|min-height|max-height|"
    r"top|right|bottom|left|inset|align-items|align-self|justify-content|justify-items|place-items)\s*:\s*[^;{}]+;?$",
    re.I,
)
_CSS_DANGEROUS_VAL_RE = re.compile(r"javascript:|expression\s*\(|url\(\s*['\"]?https?:", re.I)

_STRING_LIT_RE = re.compile(r"""'(?:\\.|[^'\\])*'|"(?:\\.|[^"\\])*"|`(?:\\.|[^`\\])*`""")
_HTML_TEXT_RE = re.compile(r">([^<>]+)<")
_SPACING_VAL_RE = re.compile(r"\b\d+(?:\.\d+)?(?:px|rem|em|%)\b", re.I)
_SPACING_CTX_RE = re.compile(
    r"\b(?:padding|margin|gap|row-gap|column-gap|inset|top|left|right|bottom|"
    r"width|height|max-width|min-width|max-height|min-height|font-size|line-height|"
    r"border-radius|letter-spacing|space|spacing|frame|offset)\b",
    re.I,
)
_NON_COPY_STR_RE = re.compile(
    r"^(?:/|#/|https?://|[a-z][a-z0-9_]*\.[a-z0-9_.-]+|[a-z0-9]+(?:[_.:/-][a-z0-9]+)+|[a-z]+[A-Z][a-zA-Z0-9]*)$"
)
_CJK_RE = re.compile(r"[\u4e00-\u9fff\u3040-\u30ff]")


@dataclass(frozen=True)
class RiskClassification:
    tier: str
    independent_review_required: bool
    min_review_rounds: int
    requires_page_verify: bool
    triggers: tuple[str, ...] = field(default_factory=tuple)
    reasons: tuple[str, ...] = field(default_factory=tuple)
    escalated_from: str = ""
    uncertain: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "tier": self.tier,
            "tier_label": TIER_LABELS.get(self.tier, self.tier),
            "independent_review_required": self.independent_review_required,
            "min_review_rounds": self.min_review_rounds,
            "requires_page_verify": self.requires_page_verify,
            "triggers": list(self.triggers),
            "reasons": list(self.reasons),
            "escalated_from": self.escalated_from,
            "uncertain": self.uncertain,
        }


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


KNOWN_HAND_FAMILIES = frozenset({"antigravity", "codex", "claude", "devin", "cursor", "grok"})


_HAND_EXACT_TOKENS: dict[str, frozenset[str]] = {
    "antigravity": frozenset({"agy", "antigravity", "gemini", "neon", "hifumi", "hiro", "blue"}),
    "codex": frozenset({"codex", "openai", "gpt", "astra"}),
    "claude": frozenset({"claude", "anthropic", "opus", "sonnet", "fable"}),
    "devin": frozenset({"devin", "swe"}),
    "cursor": frozenset({"cursor"}),
    "grok": frozenset({"grok"}),
}
_HAND_VERSIONED_PREFIXES: dict[str, tuple[str, ...]] = {
    "antigravity": ("agy", "gemini"),
    "codex": ("codex", "gpt"),
    "claude": ("claude",),
    "grok": ("grok",),
}
_TRUSTED_REVIEW_COORDINATORS = frozenset({"owner", "butler"})
_TRUSTED_REVIEW_COORDINATOR_PREFIXES = ("owner:", "butler:")


def hand_family(hand: str | None) -> str:
    """按词元边界归一化执行/复查手所属已登记厂商家族；未识别名称一律返回空串，避免子串误判（如 answer-bot 不命中 swe）。"""
    s = str(hand or "").strip().lower()
    if s in _UNKNOWN_HANDS:
        return ""
    for pfx in ("key:", "reviewer:", "coder:", "agent:"):
        if s.startswith(pfx):
            s = s[len(pfx):].strip()
    if s in _UNKNOWN_HANDS:
        return ""
    tokens = re.findall(r"[a-z0-9]+", s)
    if not tokens:
        return ""
    tok_set = set(tokens)
    for fam, exact_set in _HAND_EXACT_TOKENS.items():
        if tok_set & exact_set:
            return fam
    for fam, prefixes in _HAND_VERSIONED_PREFIXES.items():
        for tok in tokens:
            for pfx in prefixes:
                if tok.startswith(pfx) and len(tok) > len(pfx) and tok[len(pfx):].isdigit():
                    return fam
    return ""


def same_hand_family(coder_hand: str | None, reviewer_hand: str | None) -> bool:
    cf, rf = hand_family(coder_hand), hand_family(reviewer_hand)
    return bool(cf and rf and cf == rf)


def _is_trusted_review_coordinator(actor: str | None) -> bool:
    s = str(actor or "").strip().lower()
    return bool(s and (s in _TRUSTED_REVIEW_COORDINATORS or s.startswith(_TRUSTED_REVIEW_COORDINATOR_PREFIXES)))


def _actor_hand_family(actor: str | None) -> str:
    """仅当 actor 是显式手身份前缀（reviewer: / coder: / agent:）时提取家族；绝不从 API key 显示名猜家族。"""
    s = str(actor or "").strip().lower()
    if not s or _is_trusted_review_coordinator(s) or s.startswith(("key:", "cli:", "auto:")):
        return ""
    for pfx in ("reviewer:", "coder:", "agent:"):
        if s.startswith(pfx):
            tail = s[len(pfx):].strip()
            if tail in ("nijika", "owner", "ci", "test", "self", "dev-report", "review-report"):
                return ""
            return hand_family(tail)
    return ""


def _unquote_git_path(raw: str, *, strip_ab: bool = True) -> str:
    """解码 Git C 风格引号路径（含非 ASCII 八进制转义）；仅在 diff 头部场景（strip_ab=True）剥离 a/ b/ 前缀，绝不误吃 .env 前导点。"""
    s = str(raw or "").strip()
    if len(s) >= 2 and s[0] == '"' and s[-1] == '"':
        inner = s[1:-1]
        buf = bytearray()
        i = 0
        n = len(inner)
        esc_map = {"n": b"\n", "r": b"\r", "t": b"\t", '"': b'"', "\\": b"\\"}
        while i < n:
            ch = inner[i]
            if ch == "\\" and i + 1 < n:
                nxt = inner[i + 1]
                if i + 3 < n and all(c in "01234567" for c in inner[i + 1:i + 4]):
                    buf.append(int(inner[i + 1:i + 4], 8) & 0xFF)
                    i += 4
                    continue
                if nxt in esc_map:
                    buf.extend(esc_map[nxt])
                    i += 2
                    continue
                buf.extend(nxt.encode("utf-8", errors="ignore"))
                i += 2
                continue
            buf.extend(ch.encode("utf-8", errors="ignore"))
            i += 1
        s = buf.decode("utf-8", errors="replace")
    if strip_ab and s.startswith(("a/", "b/")):
        s = s[2:]
    return _norm_path(s)


def _norm_path(p: str) -> str:
    s = str(p or "").strip().replace("\\", "/")
    while s.startswith("./"):
        s = s[2:]
    while s.startswith("/"):
        s = s[1:]
    return s


def _split_diff_by_file(diff_text: str, files_changed: list[str]) -> dict[str, list[str]]:
    """按文件切分 unified diff；单文件无 diff --git 头时归到唯一改动文件。"""
    raw = str(diff_text or "")
    if not raw.strip():
        return {}
    by_file: dict[str, list[str]] = {}
    cur_file = ""
    has_git_headers = False
    in_hunk = False
    for line in raw.splitlines():
        if line.startswith("diff --git "):
            has_git_headers = True
            in_hunk = False
            m = re.search(r' ("b/(?:[^"\\]|\\.)*"|b/.+)$', line)
            cur_file = _unquote_git_path(m.group(1)) if m else ""
            if cur_file:
                by_file.setdefault(cur_file, [])
            continue
        if line.startswith("@@ "):
            in_hunk = True
            if cur_file:
                by_file.setdefault(cur_file, []).append(line)
            continue
        if not in_hunk:
            if line.startswith("+++ "):
                p = line[4:].strip()
                if p and p != "/dev/null":
                    cur_file = _unquote_git_path(p)
                    if cur_file:
                        by_file.setdefault(cur_file, [])
                continue
            if line.startswith("--- ") or line.startswith("index "):
                continue
        if cur_file:
            by_file.setdefault(cur_file, []).append(line)
    if not has_git_headers and not by_file and len(files_changed) == 1:
        only = _norm_path(files_changed[0])
        by_file[only] = raw.splitlines()
    return by_file


def _extract_hunk_pairs(lines: list[str]) -> tuple[list[tuple[list[str], list[str]]], list[str]]:
    blocks: list[tuple[list[str], list[str]]] = []
    all_changed: list[str] = []
    dels: list[str] = []
    adds: list[str] = []
    has_hunk_headers = any(ln.startswith("@@ ") for ln in lines)
    in_hunk = not has_hunk_headers

    def _flush() -> None:
        nonlocal dels, adds
        if dels or adds:
            blocks.append((dels, adds))
            dels, adds = [], []

    for ln in lines:
        if ln.startswith("@@ "):
            _flush()
            in_hunk = True
        elif not in_hunk:
            continue
        elif ln.startswith("-") and (has_hunk_headers or not ln.startswith("--- ")):
            body = ln[1:]
            dels.append(body)
            all_changed.append(body)
        elif ln.startswith("+") and (has_hunk_headers or not ln.startswith("+++ ")):
            body = ln[1:]
            adds.append(body)
            all_changed.append(body)
        else:
            _flush()
    _flush()
    return blocks, all_changed


def _is_pure_css_diff(lines: list[str]) -> bool:
    """严格白名单：只允许纯间距/排版/视觉属性，拒绝 display/visibility/pointer-events 与任何通配/选择器改动。"""
    blocks, changed = _extract_hunk_pairs(lines)
    if not changed or not blocks:
        return False
    has_prop = False
    for ln in changed:
        s = ln.strip()
        if not s:
            continue
        # 仅跳过完整单行块注释（绝不跳过 * 开头行，防止 * .notice 等合法通配选择器绕过）
        if s.startswith("/*") and s.endswith("*/") and "*/" not in s[2:-2]:
            continue
        if _CSS_DANGEROUS_VAL_RE.search(s):
            return False
        if not _CSS_SAFE_PROP_RE.match(s):
            return False
        has_prop = True
    return has_prop


def _mask_copy_and_spacing(line: str) -> str:
    s = _STRING_LIT_RE.sub("__STR__", line)
    s = _HTML_TEXT_RE.sub(">__TXT__<", s)
    if _SPACING_CTX_RE.search(line):
        s = _SPACING_VAL_RE.sub("__LEN__", s)
    return re.sub(r"\s+", " ", s).strip()


def _looks_like_display_copy(val: str) -> bool:
    s = val.strip()
    if not s:
        return True
    if _NON_COPY_STR_RE.match(s):
        return False
    if _CJK_RE.search(s):
        return True
    # 英文按钮/文案允许带空格的自然短语或首字母大写的单字标签（如 Save / Cancel / Submit）
    if " " in s:
        return True
    return bool(re.fullmatch(r"[A-Z][a-z]{1,24}[.!?…]*", s))


_DISPLAY_PROP_BEFORE_RE = re.compile(
    r"(?:textContent|innerText|placeholder|title|aria-label|ariaLabel|alt|label|caption|hint|emptyText|buttonText|confirmLabel|cancelLabel)\s*[:=]\s*$",
    re.I,
)
_DISPLAY_CALL_BEFORE_RE = re.compile(r"\b(?:Text|Label|Button)\s*\(\s*$")
_NON_DISPLAY_BEFORE_RE = re.compile(
    r"(?:\b(?:class|className|id|name|key|type|op|action|method|href|src|role|slot|event|route|path|url|data-[a-z0-9-]+)\s*[:=]\s*$|\bel\s*\(\s*$)",
    re.I,
)


_EL_SAFE_FIRST_ARG_RE = re.compile(
    r"^\s*['\"](?:button|span|p|div|h[1-6]|label|small|strong|em|li|dt|dd|th|td|caption|figcaption|legend)['\"]\s*,",
    re.I,
)


def _enclosing_call_context(prefix: str) -> tuple[str, str]:
    """反向匹配括号归属，返回直接包裹当前位置的未闭合函数调用 (func_name, inner_args_prefix)。
    若最近未闭合分隔符是 { 或 [（如属性对象/数组字面量），返回 ('', '')。
    """
    depth_paren = 0
    depth_brace = 0
    depth_brack = 0
    in_quote: str | None = None
    i = len(prefix) - 1
    while i >= 0:
        ch = prefix[i]
        if in_quote is not None:
            if ch == in_quote:
                # 统计前面连续反斜杠数量判断是否转义
                bs = 0
                j = i - 1
                while j >= 0 and prefix[j] == "\\":
                    bs += 1
                    j -= 1
                if bs % 2 == 0:
                    in_quote = None
            i -= 1
            continue
        if ch in ("'", '"', "`"):
            in_quote = ch
        elif ch == ")":
            depth_paren += 1
        elif ch == "(":
            if depth_paren == 0:
                if depth_brace > 0 or depth_brack > 0:
                    return "", ""
                before = prefix[:i].rstrip()
                m_fn = re.search(r"([A-Za-z_$][A-Za-z0-9_$]*)$", before)
                return (m_fn.group(1) if m_fn else ""), prefix[i + 1:]
            depth_paren -= 1
        elif ch == "}":
            depth_brace += 1
        elif ch == "{":
            if depth_brace == 0:
                return "", ""
            depth_brace -= 1
        elif ch == "]":
            depth_brack += 1
        elif ch == "[":
            if depth_brack == 0:
                return "", ""
            depth_brack -= 1
        i -= 1
    return "", ""


def _str_span_is_display_copy(line: str, start: int) -> bool:
    """核实发生变化的字符串字面量本身位于展示文案位置，并校验括号归属，防同行后续业务调用搭便车。"""
    prefix = line[:start]
    if _NON_DISPLAY_BEFORE_RE.search(prefix):
        return False
    if _DISPLAY_PROP_BEFORE_RE.search(prefix) or _DISPLAY_CALL_BEFORE_RE.search(prefix):
        return True
    fn_name, inner = _enclosing_call_context(prefix)
    if fn_name.lower() == "el" and _EL_SAFE_FIRST_ARG_RE.match(inner) and inner.rstrip().endswith(","):
        return True
    return False


def _is_pure_ui_copy_or_spacing_diff(lines: list[str]) -> bool:
    """严格白名单：只放行可证明的 UI 展示文案位置或纯间距值修改。"""
    blocks, changed = _extract_hunk_pairs(lines)
    if not changed or not blocks:
        return False
    for ln in changed:
        if _UI_BANNED_LOGIC_RE.search(ln) or "${" in ln:
            return False
    for dels, adds in blocks:
        if len(dels) != len(adds):
            return False
        for old_ln, new_ln in zip(dels, adds):
            if old_ln.strip() == new_ln.strip():
                continue
            if not (_UI_DISPLAY_CTX_RE.search(old_ln) or _SPACING_CTX_RE.search(old_ln)):
                return False
            if _mask_copy_and_spacing(old_ln) != _mask_copy_and_spacing(new_ln):
                return False
            old_matches = list(_STRING_LIT_RE.finditer(old_ln))
            new_matches = list(_STRING_LIT_RE.finditer(new_ln))
            old_strs = [m.group(0) for m in old_matches]
            new_strs = [m.group(0) for m in new_matches]
            old_html = _HTML_TEXT_RE.findall(old_ln)
            new_html = _HTML_TEXT_RE.findall(new_ln)
            spacing_changed = bool(
                _SPACING_CTX_RE.search(old_ln)
                and _SPACING_VAL_RE.findall(old_ln) != _SPACING_VAL_RE.findall(new_ln)
            )
            copy_changed = (old_strs != new_strs) or (old_html != new_html)
            if not (copy_changed or spacing_changed):
                return False
            if old_strs != new_strs:
                if len(old_strs) != len(new_strs):
                    return False
                for om, nm in zip(old_matches, new_matches):
                    a, b = om.group(0), nm.group(0)
                    if a == b:
                        continue
                    # 含 ${...} 插值的模板字符串涉及业务表达式（如 ${subtotal} -> ${total}），绝不视作纯静态文案
                    if (a.startswith("`") and "${" in a) or (b.startswith("`") and "${" in b):
                        return False
                    inner_a, inner_b = a[1:-1].strip(), b[1:-1].strip()
                    if _SPACING_CTX_RE.search(old_ln) and _SPACING_VAL_RE.fullmatch(inner_a) and _SPACING_VAL_RE.fullmatch(inner_b):
                        continue
                    if not (_str_span_is_display_copy(old_ln, om.start()) and _str_span_is_display_copy(new_ln, nm.start())):
                        return False
                    if not (_looks_like_display_copy(inner_a) and _looks_like_display_copy(inner_b)):
                        return False
    return True


def _detect_high_risk_triggers(
    project: str,
    files_changed: list[str],
    *,
    diff_by_file: dict[str, list[str]],
    diff_raw: str,
    diff_stat: str,
    is_sensitive: bool,
    sensitive_always_ask: bool,
    extra_signals: dict[str, Any] | None,
) -> tuple[list[str], list[str]]:
    triggers: list[str] = []
    reasons: list[str] = []

    def _add(tag: str, reason: str) -> None:
        if tag not in triggers:
            triggers.append(tag)
        if reason and reason not in reasons:
            reasons.append(reason)

    sig = extra_signals if isinstance(extra_signals, dict) else {}
    if is_sensitive or sensitive_always_ask or _REDLINE_PROJ_RE.search(project or ""):
        _add("redline", f"命中既有生产/审批红线（{project or 'sensitive'}）")

    non_test_files = [f for f in files_changed if not _TEST_FILE_RE.search(f)]
    for f in files_changed:
        # 放行门禁与守门测试本身即使在 tests/ 下也按高风险审查
        if _REVIEW_GATE_PATH_RE.search(f):
            _add("review_gate", f"改动审查/放行门禁或守门测试自身（{f}）")
        if _TEST_FILE_RE.search(f):
            continue
        if _AUTH_PATH_RE.search(f):
            _add("auth", f"触及鉴权/密钥/配置路径（{f}）")
        if _MIGRATION_PATH_RE.search(f):
            _add("migration", f"包含数据迁移文件（{f}）")
        if _REPEATABLE_PATH_RE.search(f):
            _add("repeatable", f"触及会重复执行/调度/部署回放路径（{f}）")
        if _CROSS_END_SYNC_PATH_RE.search(f):
            _add("cross_end_sync", f"触及跨端状态同步/桥接路径（{f}）")

    non_test_diff_lines: list[str] = []
    if diff_by_file:
        for f, flines in diff_by_file.items():
            if _TEST_FILE_RE.search(f):
                continue
            for ln in flines:
                if (ln.startswith("+") and not ln.startswith("+++")) or (ln.startswith("-") and not ln.startswith("---")):
                    non_test_diff_lines.append(ln[1:])
    elif non_test_files and diff_raw:
        for ln in diff_raw.splitlines():
            if (ln.startswith("+") and not ln.startswith("+++")) or (ln.startswith("-") and not ln.startswith("---")):
                non_test_diff_lines.append(ln[1:])
    scan_blob = "\n".join(non_test_diff_lines)
    if diff_stat:
        scan_blob = f"{scan_blob}\n{diff_stat}"

    if scan_blob.strip():
        if _AUTH_DIFF_RE.search(scan_blob):
            _add("auth", "变更内容涉及鉴权/密钥/权限校验")
        if _MIGRATION_DIFF_RE.search(scan_blob):
            _add("migration", "变更内容涉及数据库结构迁移或删改表语句")
        if _REPEATABLE_DIFF_RE.search(scan_blob):
            _add("repeatable", "变更内容涉及重复执行/幂等/重试/定时调度边界")
        if _CROSS_END_SYNC_DIFF_RE.search(scan_blob):
            _add("cross_end_sync", "变更内容涉及跨端状态同步或实时投影")

    signal_map = (
        ("touches_auth", "auth", "显式高风险信号：涉及鉴权/权限"),
        ("has_migration", "migration", "显式高风险信号：涉及数据迁移"),
        ("repeatable_operation", "repeatable", "显式高风险信号：涉及会重复执行的操作"),
        ("cross_device_sync", "cross_end_sync", "显式高风险信号：涉及跨端状态同步"),
        ("modifies_review_gate", "review_gate", "显式高风险信号：涉及放行与审查策略"),
        ("high_risk_evidence", "high_risk_evidence", "新增高风险证据触发升级"),
    )
    for key, tag, msg in signal_map:
        if sig.get(key):
            _add(tag, msg)
    return triggers, reasons


def classify_change(
    *,
    project: str = "箱庭",
    files_changed: list[str] | None = None,
    diff: str = "",
    diff_stat: str = "",
    diff_truncated: bool = False,
    touches_ui: bool | None = None,
    is_sensitive: bool = False,
    sensitive_always_ask: bool = False,
    has_obvious_doubt: bool = False,
    extra_signals: dict[str, Any] | None = None,
    previous_tier: str = "",
) -> RiskClassification:
    """按实际变更与影响面分级（不看标题/行数；diff 缺失或截断绝不按低风险放行；支持单调升级）。"""
    files = [u for f in (files_changed or []) if (u := _unquote_git_path(f, strip_ab=False))]
    prev = str(previous_tier or "").strip().lower()
    if prev not in TIER_ORDER:
        prev = ""
    ui_touched = bool(touches_ui) or any(_CSS_EXT_RE.search(f) or _UI_CODE_EXT_RE.search(f) for f in files)

    diff_by_file = _split_diff_by_file(diff, files)
    high_triggers, high_reasons = _detect_high_risk_triggers(
        project,
        files,
        diff_by_file=diff_by_file,
        diff_raw=diff,
        diff_stat=diff_stat,
        is_sensitive=is_sensitive,
        sensitive_always_ask=sensitive_always_ask,
        extra_signals=extra_signals,
    )

    if high_triggers or prev == TIER_HIGH:
        if not high_triggers and prev == TIER_HIGH:
            high_triggers = ["sticky_high"]
            high_reasons = ["此前已判为高风险，后续变更保持高风险不自动降级"]
        esc = prev if (prev and TIER_ORDER[prev] < TIER_ORDER[TIER_HIGH]) else ""
        return RiskClassification(
            tier=TIER_HIGH,
            independent_review_required=True,
            min_review_rounds=2,
            requires_page_verify=ui_touched,
            triggers=tuple(high_triggers),
            reasons=tuple(high_reasons),
            escalated_from=esc,
            uncertain=False,
        )

    if diff_truncated:
        trigs = ("truncated_diff", "uncertain_files") if not files else ("truncated_diff",)
        return RiskClassification(
            tier=TIER_HIGH,
            independent_review_required=True,
            min_review_rounds=2,
            requires_page_verify=ui_touched,
            triggers=trigs,
            reasons=("diff 已截断不完整，尾部可能包含高风险或红线改动，按高风险严格审查且禁止自动放行",),
            escalated_from=prev if (prev and TIER_ORDER[prev] < TIER_ORDER[TIER_HIGH]) else "",
            uncertain=True,
        )

    if not files:
        return RiskClassification(
            tier=TIER_NORMAL,
            independent_review_required=True,
            min_review_rounds=1,
            requires_page_verify=ui_touched,
            triggers=("uncertain_files",),
            reasons=("缺少实际变更文件清单，无法确认属于低风险，按普通功能执行独立审查",),
            escalated_from=TIER_LOW if prev == TIER_LOW else "",
            uncertain=True,
        )

    sig = extra_signals if isinstance(extra_signals, dict) else {}
    can_be_low = not bool(sig.get("touches_business_state"))
    low_reasons: list[str] = []
    uncertain = False

    # 任何文件（含测试文件）都要检查；测试文件与样式混改时不可绕过独立审查
    for f in files:
        if _TEST_FILE_RE.search(f):
            can_be_low = False
            low_reasons.append(f"包含测试文件变更（{f}），按普通功能执行独立审查")
            break
        flines = diff_by_file.get(f)
        if _CSS_EXT_RE.search(f):
            ui_touched = True
            if not flines:
                can_be_low = False
                uncertain = True
                low_reasons.append(f"缺少 {f} 的完整 diff，无法确认仅改间距/视觉呈现")
                break
            if not _is_pure_css_diff(flines):
                can_be_low = False
                low_reasons.append(f"{f} 含非间距/视觉属性或结构规则变更，需按普通功能审查")
                break
        elif _UI_CODE_EXT_RE.search(f):
            ui_touched = True
            if not flines:
                can_be_low = False
                uncertain = True
                low_reasons.append(f"缺少 {f} 的完整 diff，无法确认不动业务状态")
                break
            if not _is_pure_ui_copy_or_spacing_diff(flines):
                can_be_low = False
                low_reasons.append(f"{f} 改动超出纯展示文案/间距或触及交互/业务状态")
                break
        elif _SAFE_DOC_EXT_RE.search(f) and not _POLICY_DOC_RE.search(f):
            if not flines:
                can_be_low = False
                uncertain = True
                low_reasons.append(f"缺少 {f} 的完整 diff，无法确认仅改说明文案")
                break
        else:
            can_be_low = False
            low_reasons.append(f"触及业务/后端代码文件（{f}），按普通功能执行独立审查")
            break

    if can_be_low and prev != TIER_NORMAL:
        if has_obvious_doubt:
            return RiskClassification(
                tier=TIER_LOW,
                independent_review_required=True,
                min_review_rounds=1,
                requires_page_verify=ui_touched,
                triggers=("low_with_obvious_doubt",),
                reasons=("虽属纯文案/间距小界面改动，但存在明显疑点，补加一次独立审查（仍须真页/客户端验收）",),
                escalated_from="",
                uncertain=False,
            )
        return RiskClassification(
            tier=TIER_LOW,
            independent_review_required=False,
            min_review_rounds=0,
            requires_page_verify=ui_touched,
            triggers=("pure_ui_copy_or_spacing",),
            reasons=("纯文案/间距且不动业务状态的小界面改动：跑相关测试并实际打开页面/客户端验收，不默认排独立审查",),
            escalated_from="",
            uncertain=False,
        )

    esc = TIER_LOW if prev == TIER_LOW else ""
    if prev == TIER_NORMAL and not low_reasons:
        low_reasons.append("此前已判为普通功能，保持普通功能审查级别")
    return RiskClassification(
        tier=TIER_NORMAL,
        independent_review_required=True,
        min_review_rounds=1,
        requires_page_verify=ui_touched,
        triggers=("uncertain_diff",) if uncertain else ("normal_feature",),
        reasons=tuple(low_reasons or ["普通功能改动：安排一次独立审查（仅阻塞错误/明显回归，修完定向复核）"]),
        escalated_from=esc,
        uncertain=uncertain,
    )


def has_page_verification(
    *,
    page_verified: Any = None,
    screenshots: list[Any] | None = None,
    evidence: list[Any] | None = None,
) -> bool:
    if page_verified is False:
        return False
    if page_verified is True:
        return True
    if screenshots:
        for shot in screenshots:
            if isinstance(shot, str) and shot.strip():
                return True
            if isinstance(shot, dict) and any(str(shot.get(k) or "").strip() for k in ("url", "path", "src", "after", "before", "file")):
                return True
    for item in (evidence or []):
        if not isinstance(item, dict):
            continue
        kind = str(item.get("kind") or item.get("type") or "").strip().lower()
        if kind in ("page_verify", "client_verify", "real_page", "browser_verify", "screenshot", "ui_verify"):
            if item.get("passed") is False or item.get("ok") is False:
                return False
            return True
    return False


def is_legacy_review_locked(meta: dict[str, Any] | None) -> bool:
    m = meta if isinstance(meta, dict) else {}
    rp = m.get("review_policy") if isinstance(m.get("review_policy"), dict) else {}
    return bool(
        m.get("legacy_review_locked")
        or m.get("preserve_existing_review")
        or m.get("required_final_reviewer")
        or rp.get("preserve_existing_review")
        or rp.get("required_final_reviewer")
    )


def _norm_issues(
    raw: list[Any] | None,
    *,
    prefix: str,
    default_severity: str,
    start_seq: int = 1,
) -> tuple[list[dict[str, Any]], int]:
    out: list[dict[str, Any]] = []
    seq = max(1, int(start_seq))
    if not isinstance(raw, list):
        return out, seq
    for item in raw:
        if isinstance(item, str):
            s = item.strip()
            if s:
                out.append({"id": f"{prefix}{seq}", "severity": default_severity, "kind": default_severity, "summary": s[:400], "status": "open"})
                seq += 1
        elif isinstance(item, dict):
            s = str(item.get("summary") or item.get("detail") or item.get("message") or "").strip()
            if not s:
                continue
            raw_id = str(item.get("id") or "").strip()[:40]
            if not raw_id:
                raw_id = f"{prefix}{seq}"
                seq += 1
            out.append({
                "id": raw_id,
                "severity": str(item.get("severity") or default_severity).strip().lower(),
                "kind": str(item.get("kind") or default_severity).strip().lower(),
                "summary": s[:400],
                "status": str(item.get("status") or "open").strip().lower(),
            })
    return out, seq


def _valid_passing_rounds_for_head(
    rounds: list[dict[str, Any]],
    *,
    tier: str,
    coder_hand: str,
    head_sha: str,
    escalated_after_round: int = 0,
) -> list[dict[str, Any]]:
    """按当前非空 SHA、风险升级后轮次序号与独立复查手筛选有效通过轮次，并按验证目标/任务去重防重放。"""
    eff_sha = str(head_sha or "").strip()
    coder_fam = hand_family(coder_hand)
    if not coder_fam:
        return []
    seen_ids: set[str] = set()
    seen_keys: set[tuple[str, ...]] = set()
    valid: list[dict[str, Any]] = []
    for idx, r in enumerate(rounds, 1):
        if not isinstance(r, dict):
            continue
        r_no = int(r.get("round") or idx)
        if escalated_after_round > 0 and r_no <= escalated_after_round:
            continue
        verdict = str(r.get("verdict") or "").strip().lower()
        if verdict not in PASS_VERDICTS:
            continue
        rev_fam = hand_family(r.get("reviewer_hand"))
        if not rev_fam or rev_fam == coder_fam:
            continue
        r_sha = str(r.get("head_sha") or "").strip()
        if not eff_sha or r_sha != eff_sha:
            continue
        obj = str(r.get("objective") or "").strip()
        if tier == TIER_HIGH and not obj:
            continue
        rid = str(r.get("review_id") or "").strip()
        if rid:
            if rid in seen_ids:
                continue
            seen_ids.add(rid)
        dedup_key = (
            (r_sha, obj.lower())
            if tier == TIER_HIGH
            else (rev_fam, r_sha, str(r.get("scope") or ""), obj.lower())
        )
        if dedup_key in seen_keys:
            continue
        seen_keys.add(dedup_key)
        valid.append(r)
    return valid


def build_or_update_policy(
    *,
    project: str,
    files_changed: list[str],
    diff: str = "",
    diff_stat: str = "",
    diff_truncated: bool = False,
    head_sha: str = "",
    touches_ui: bool | None = None,
    is_sensitive: bool = False,
    sensitive_always_ask: bool = False,
    has_obvious_doubt: bool = False,
    page_verified: Any = None,
    page_verify_note: str = "",
    screenshots: list[Any] | None = None,
    evidence: list[Any] | None = None,
    extra_signals: dict[str, Any] | None = None,
    existing_meta: dict[str, Any] | None = None,
    existing_head_sha: str = "",
    coder_hand: str = "",
    legacy_row_reviewer: str = "",
    legacy_row_verdict: str = "",
    legacy_row_note: str = "",
) -> dict[str, Any]:
    """构建或更新交付单的 review_policy（开发报告绝不能自证独立复查通过；验收证据绑定当前 SHA）。"""
    prev_meta = existing_meta if isinstance(existing_meta, dict) else {}
    prev_policy = dict(prev_meta.get("review_policy")) if isinstance(prev_meta.get("review_policy"), dict) else {}

    legacy_locked = is_legacy_review_locked(prev_meta)
    req_final_rev = str(
        prev_policy.get("required_final_reviewer")
        or prev_meta.get("required_final_reviewer")
        or ""
    ).strip()

    prev_tier = str(prev_policy.get("tier") or "").strip().lower()
    if legacy_locked:
        prev_tier = TIER_HIGH

    cls = classify_change(
        project=project,
        files_changed=files_changed,
        diff=diff,
        diff_stat=diff_stat,
        diff_truncated=diff_truncated,
        touches_ui=touches_ui,
        is_sensitive=is_sensitive,
        sensitive_always_ask=sensitive_always_ask,
        has_obvious_doubt=has_obvious_doubt or bool(prev_policy.get("has_obvious_doubt")),
        extra_signals=extra_signals,
        previous_tier=prev_tier,
    )

    eff_sha = str(head_sha or "").strip()
    head_changed = bool(eff_sha and existing_head_sha and eff_sha != existing_head_sha)

    # 真页/客户端验收证据严格绑定当前 SHA，跨提交绝不自动沿用旧 SHA 的验收结论
    same_verified_sha = bool(
        prev_policy.get("page_verified")
        and (
            (eff_sha and str(prev_policy.get("page_verified_sha") or "") == eff_sha)
            or (not eff_sha and not existing_head_sha and not head_changed)
        )
    )
    if page_verified is False:
        page_ok = False
        page_verified_sha = ""
    elif has_page_verification(page_verified=page_verified, screenshots=screenshots, evidence=evidence):
        page_ok = True
        page_verified_sha = eff_sha
    elif same_verified_sha:
        page_ok = True
        page_verified_sha = eff_sha
    else:
        page_ok = False
        page_verified_sha = ""
    eff_page_note = (page_verify_note or "").strip() or (str(prev_policy.get("page_verify_note") or "") if page_ok else "")

    rounds: list[dict[str, Any]] = [dict(r) for r in (prev_policy.get("rounds") or []) if isinstance(r, dict)]
    open_blockers: list[dict[str, Any]] = [dict(b) for b in (prev_policy.get("open_blocking_issues") or []) if isinstance(b, dict)]
    non_blocking: list[dict[str, Any]] = [dict(n) for n in (prev_policy.get("non_blocking_notes") or []) if isinstance(n, dict)]

    # 绝不依据未绑定 head_sha 的旧表列（reviewer_hand/review_verdict）伪造当前提交的通过审查轮次

    escalated_from = cls.escalated_from or str(prev_policy.get("escalated_from") or "")
    escalated_at = _now_iso() if cls.escalated_from else str(prev_policy.get("escalated_at") or "")
    escalated_after_round = len(rounds) if cls.escalated_from else int(prev_policy.get("escalated_after_round") or 0)

    review_stage = str(prev_policy.get("review_stage") or "")
    full_rereview_required = bool(prev_policy.get("full_rereview_required", False))
    recheck_targets: list[str] = list(prev_policy.get("recheck_targets") or [])

    if cls.escalated_from:
        review_stage = "escalated_review_required"
        full_rereview_required = True
    elif open_blockers and head_changed and cls.tier == TIER_NORMAL:
        review_stage = "targeted_recheck"
        recheck_targets = [str(b["id"]) for b in open_blockers if b.get("id")]
        full_rereview_required = False
    elif not cls.independent_review_required:
        review_stage = "low_risk_verify"
        full_rereview_required = False
    elif not review_stage:
        review_stage = "review_required"

    min_rounds = max(cls.min_review_rounds, int(prev_policy.get("min_review_rounds") or 0)) if legacy_locked else cls.min_review_rounds
    if legacy_locked:
        min_rounds = max(2, min_rounds)

    next_blocker_seq = max(
        int(prev_policy.get("next_blocker_seq") or 1),
        len(open_blockers) + 1,
    )
    next_note_seq = max(
        int(prev_policy.get("next_note_seq") or 1),
        len(non_blocking) + 1,
    )

    eff_diff_truncated = bool(diff_truncated) or (not head_changed and bool(prev_policy.get("diff_truncated")))
    valid_rounds = _valid_passing_rounds_for_head(
        rounds, tier=cls.tier, coder_hand=coder_hand, head_sha=eff_sha, escalated_after_round=escalated_after_round,
    )
    return {
        "version": POLICY_VERSION,
        "tier": cls.tier,
        "tier_label": TIER_LABELS.get(cls.tier, cls.tier),
        "independent_review_required": True if legacy_locked else cls.independent_review_required,
        "min_review_rounds": min_rounds,
        "requires_page_verify": cls.requires_page_verify,
        "page_verified": page_ok,
        "page_verified_sha": page_verified_sha,
        "page_verify_note": eff_page_note[:300],
        "has_obvious_doubt": bool(has_obvious_doubt or prev_policy.get("has_obvious_doubt")),
        "diff_truncated": eff_diff_truncated,
        "triggers": list(cls.triggers),
        "reasons": list(cls.reasons),
        "escalated_from": escalated_from,
        "escalated_at": escalated_at,
        "escalated_after_round": escalated_after_round,
        "uncertain": cls.uncertain,
        "review_stage": review_stage,
        "full_rereview_required": full_rereview_required,
        "recheck_targets": recheck_targets,
        "open_blocking_issues": open_blockers,
        "non_blocking_notes": non_blocking,
        "next_blocker_seq": next_blocker_seq,
        "next_note_seq": next_note_seq,
        "rounds": rounds,
        "completed_rounds": len(valid_rounds),
        "preserve_existing_review": legacy_locked,
        "required_final_reviewer": req_final_rev,
        "review_origin_ref": str(prev_policy.get("review_origin_ref") or prev_meta.get("review_origin_ref") or ""),
        "head_sha": eff_sha,
        "updated_at": _now_iso(),
    }


def apply_review_round(
    policy: dict[str, Any],
    *,
    coder_hand: str,
    reviewer_hand: str,
    verdict: str,
    head_sha: str = "",
    scope: str = "",
    objective: str = "",
    review_id: str = "",
    blocking_issues: list[Any] | None = None,
    non_blocking_notes: list[Any] | None = None,
    verified_blocker_ids: list[str] | None = None,
    note: str = "",
    actor: str = "",
    submitted_by: str = "",
    trusted_coordinator: bool = False,
) -> dict[str, Any]:
    """登记一轮独立审查/定向复核结果：幂等防重放、按真实鉴权 scope/显式手身份核验授权、按 ID 逐项关闭阻塞项。"""
    coder_fam = hand_family(coder_hand)
    if not coder_fam:
        raise ValueError("交付单缺少明确的编码手身份（coder_hand），无法验证独立审查")
    rev = str(reviewer_hand or "").strip()
    rev_fam = hand_family(rev)
    if not rev_fam:
        raise ValueError("独立审查必须提供明确且可识别的复查手（reviewer_hand），未知身份不计轮")
    if rev_fam == coder_fam:
        raise ValueError(f"复查手「{rev}」与编码手「{coder_hand}」同属一家，不能算作独立审查")
    actor_s = str(actor or "").strip().lower()
    actor_fam = _actor_hand_family(actor_s)
    is_trusted_coord = bool(trusted_coordinator) or _is_trusted_review_coordinator(actor_s)
    if actor_fam:
        if actor_fam == coder_fam:
            raise ValueError(f"提交者「{actor}」与编码手「{coder_hand}」同属一家，禁止自审冒充独立审查")
        if actor_fam != rev_fam:
            raise ValueError(f"提交者身份「{actor}」与声明复查手「{rev}」不一致，禁止伪造复查手")
    elif not is_trusted_coord:
        raise ValueError(f"提交者「{actor or 'anonymous'}」未具备审查协调权限且非显式复查手身份，禁止登记独立审查")
    sub_s = str(submitted_by or "").strip().lower()
    if sub_s and actor_s == sub_s and not is_trusted_coord:
        raise ValueError(f"同一提交者「{actor}」不能既提交开发报告又以异构复查手登记通过")

    v = str(verdict or "").strip().lower()
    if v not in PASS_VERDICTS and v not in BLOCK_VERDICTS:
        raise ValueError(f"未知的审查结论：{verdict}（允许 pass / pass_with_notes / block / needs_fix）")

    out = dict(policy)
    tier = str(out.get("tier") or TIER_NORMAL)
    eff_sha = (head_sha or str(out.get("head_sha") or "")).strip()
    if not eff_sha:
        raise ValueError("独立审查必须绑定非空提交号（head_sha）")
    policy_sha = str(out.get("head_sha") or "").strip()
    if policy_sha and eff_sha != policy_sha:
        raise ValueError(f"审查提交号（{eff_sha[:8]}）与交付单当前提交（{policy_sha[:8]}）不一致，拒绝登记")

    obj_txt = str(objective or "").strip()
    if tier == TIER_HIGH and not obj_txt:
        raise ValueError("高风险审查每一轮都必须写明本轮验证目标（objective），确保可追溯")

    rounds = [dict(r) for r in (out.get("rounds") or []) if isinstance(r, dict)]
    open_blockers = [dict(b) for b in (out.get("open_blocking_issues") or []) if isinstance(b, dict)]
    notes_acc = [dict(n) for n in (out.get("non_blocking_notes") or []) if isinstance(n, dict)]

    eff_scope = (scope or "").strip().lower()
    if not eff_scope:
        eff_scope = "targeted_recheck" if (out.get("review_stage") == "targeted_recheck" and open_blockers) else "full"

    # 幂等去重：同 review_id 或同 (reviewer_family, sha, scope, objective, verdict) 重放不重复计轮
    rid = str(review_id or "").strip()[:80]
    if rid and any(str(r.get("review_id") or "") == rid for r in rounds):
        return out
    if v in PASS_VERDICTS and not blocking_issues and not verified_blocker_ids:
        dup_pass = any(
            str(r.get("verdict") or "").strip().lower() in PASS_VERDICTS
            and hand_family(r.get("reviewer_hand")) == rev_fam
            and str(r.get("head_sha") or "").strip() == eff_sha
            and str(r.get("scope") or "").strip().lower() == eff_scope
            and str(r.get("objective") or "").strip().lower() == obj_txt.lower()
            for r in rounds
        )
        if dup_pass:
            return out

    next_blocker_seq = max(int(out.get("next_blocker_seq") or 1), len(open_blockers) + 1)
    next_note_seq = max(int(out.get("next_note_seq") or 1), len(notes_acc) + 1)

    new_blockers, next_blocker_seq = _norm_issues(
        blocking_issues, prefix="B", default_severity="blocking", start_seq=next_blocker_seq,
    )
    new_notes, next_note_seq = _norm_issues(
        non_blocking_notes, prefix="N", default_severity="non_blocking", start_seq=next_note_seq,
    )
    seen_note_keys = {(n.get("id"), n.get("summary")) for n in notes_acc}
    for n in new_notes:
        nk = (n.get("id"), n.get("summary"))
        if nk not in seen_note_keys:
            n["recorded_at"] = _now_iso()
            notes_acc.append(n)
            seen_note_keys.add(nk)

    verified_ids = [str(x).strip() for x in (verified_blocker_ids or []) if str(x).strip()]

    if v in PASS_VERDICTS:
        if new_blockers:
            raise ValueError("存在未解决阻塞项（blocking_issues）时不能判定通过")
        # 无论 scope 为 targeted_recheck、full 还是 final，已有阻塞项都只能按明确核实 ID 逐项关闭
        if open_blockers:
            if not verified_ids:
                ids = "、".join(str(b.get("id") or "?") for b in open_blockers[:5])
                raise ValueError(f"仍有未关闭阻塞项（{ids}），必须通过 verified_blocker_ids 逐项指明已复核通过的阻塞项编号")
            verified_set = set(verified_ids)
            open_blockers = [b for b in open_blockers if str(b.get("id") or "") not in verified_set]
        out["recheck_targets"] = [str(b["id"]) for b in open_blockers if b.get("id")]
        if open_blockers:
            out["review_stage"] = "targeted_recheck"
        else:
            out["review_stage"] = "cleared"
            out["full_rereview_required"] = False
    else:
        if not new_blockers:
            fallback_msg = (note or obj_txt or "发现会让功能出错或明显回归的阻塞项").strip()
            new_blockers = [{
                "id": f"B{next_blocker_seq}",
                "severity": "blocking",
                "kind": "blocking",
                "summary": fallback_msg[:400],
                "status": "open",
            }]
            next_blocker_seq += 1
        # 冲突 ID 不静默丢弃：持续分配直至找到未使用且单调递增的唯一 ID
        used_ids = {str(b.get("id") or "") for b in open_blockers}
        for r in rounds:
            for prev_b in (r.get("blocking_issues") or []):
                if isinstance(prev_b, dict) and prev_b.get("id"):
                    used_ids.add(str(prev_b["id"]))
        for uid in used_ids:
            m_seq = re.fullmatch(r"B(\d+)", uid)
            if m_seq:
                next_blocker_seq = max(next_blocker_seq, int(m_seq.group(1)) + 1)
        open_by_id = {str(b.get("id") or ""): b for b in open_blockers}
        for b in new_blockers:
            bid = str(b.get("id") or "").strip()
            if bid in open_by_id and open_by_id[bid].get("summary") == b.get("summary"):
                continue
            while not bid or bid in used_ids:
                bid = f"B{next_blocker_seq}"
                next_blocker_seq += 1
            m_seq = re.fullmatch(r"B(\d+)", bid)
            if m_seq:
                next_blocker_seq = max(next_blocker_seq, int(m_seq.group(1)) + 1)
            b["id"] = bid
            used_ids.add(bid)
            open_blockers.append(b)
            open_by_id[bid] = b
        out["recheck_targets"] = [str(b["id"]) for b in open_blockers if b.get("id")]
        out["review_stage"] = "needs_fix"
        out["full_rereview_required"] = tier == TIER_HIGH

    eff_rid = rid or f"r{len(rounds) + 1}:{eff_sha[:12]}:{rev_fam}"
    rounds.append({
        "round": len(rounds) + 1,
        "review_id": eff_rid,
        "reviewer_hand": rev,
        "verdict": v,
        "scope": eff_scope,
        "objective": obj_txt[:300],
        "head_sha": eff_sha,
        "verified_blocker_ids": verified_ids,
        "blocking_issues": new_blockers,
        "non_blocking_notes": new_notes,
        "note": str(note or "").strip()[:400],
        "actor": str(actor or f"reviewer:{rev}")[:60],
        "at": _now_iso(),
    })

    out["rounds"] = rounds
    out["open_blocking_issues"] = open_blockers
    out["non_blocking_notes"] = notes_acc
    out["next_blocker_seq"] = next_blocker_seq
    out["next_note_seq"] = next_note_seq
    out["head_sha"] = eff_sha
    valid_rounds = _valid_passing_rounds_for_head(
        rounds,
        tier=tier,
        coder_hand=coder_hand,
        head_sha=eff_sha,
        escalated_after_round=int(out.get("escalated_after_round") or 0),
    )
    out["completed_rounds"] = len(valid_rounds)
    out["updated_at"] = _now_iso()
    return out


def evaluate_deliverable_gate(
    policy: dict[str, Any],
    *,
    test_passed: int,
    test_skipped: int,
    test_failed: int,
    head_sha: str = "",
    coder_hand: str = "",
    is_sensitive: bool = False,
    sensitivity_reason: str = "",
) -> tuple[bool, str, str]:
    """统一评估交付单技术与审查门禁（所有角色均须先过此门禁；既有敏感红线独立生效）。"""
    if int(test_failed or 0) > 0:
        return False, "failed", f"存在 {int(test_failed)} 个失败测试，禁止放行"
    if int(test_skipped or 0) > 0:
        return False, "ready_unreviewed", f"存在 {int(test_skipped)} 个跳过测试，违反零跳过门禁"
    if int(test_passed or 0) <= 0:
        return False, "ready_unreviewed", "缺少通过的相关测试证据（test_passed=0），禁止放行"

    open_blockers = [b for b in (policy.get("open_blocking_issues") or []) if isinstance(b, dict)]
    if open_blockers:
        ids = "、".join(str(b.get("id") or "?") for b in open_blockers[:5])
        if policy.get("review_stage") == "targeted_recheck":
            return False, "ready_unreviewed", f"等待定向复核阻塞项（{ids}），复核通过前禁止放行（无需重排全量审查）"
        return False, "needs_fix", f"独立审查存在阻塞项（{ids}），修完定向复核前禁止放行"

    tier = str(policy.get("tier") or TIER_NORMAL)
    # 严格绑定当前交付行的非空 head_sha（不回退到策略旧 SHA，也不允许空 SHA 免审放行）
    eff_sha = str(head_sha or "").strip()
    if not eff_sha:
        return False, "ready_unreviewed", "缺少当前提交号（head_sha），无法将测试、真页验收或独立审查绑定到具体提交，禁止放行"

    # 低风险 UI 真页/客户端验收作为独立硬条件，绑定非空当前 SHA（即使有疑点补加了独立审查也不可省）
    if tier == TIER_LOW and policy.get("requires_page_verify"):
        pv_sha = str(policy.get("page_verified_sha") or "").strip()
        if not policy.get("page_verified") or pv_sha != eff_sha:
            return False, "ready_unreviewed", "低风险小界面/文案改动缺少对应当前提交的实际打开页面或客户端验收证据，禁止放行"

    if tier == TIER_LOW and not policy.get("independent_review_required"):
        return True, "ready", ""

    # 普通功能 / 有疑点的低风险 / 高风险：严格按当前非空 SHA 与独立复查手计轮
    rounds = [r for r in (policy.get("rounds") or []) if isinstance(r, dict)]
    esc_after = int(policy.get("escalated_after_round") or 0)
    valid_rounds = _valid_passing_rounds_for_head(
        rounds,
        tier=tier,
        coder_hand=coder_hand,
        head_sha=eff_sha,
        escalated_after_round=esc_after,
    )
    min_rounds = max(1, int(policy.get("min_review_rounds") or (2 if tier == TIER_HIGH else 1)))

    # 存量在审高风险单（含 ref 原定 Codex 终审）独立锁定保护：核查当前提交实际发生的最后一轮（非去重后列表）须为指定终审人 scope='final' 通过
    req_final = str(policy.get("required_final_reviewer") or "").strip()
    if req_final:
        head_rounds = [
            r for r in rounds
            if int(r.get("round") or 0) > esc_after and str(r.get("head_sha") or "").strip() == eff_sha
        ]
        latest_r = head_rounds[-1] if head_rounds else None
        has_req_final = (
            len(valid_rounds) >= min_rounds
            and latest_r is not None
            and str(latest_r.get("verdict") or "").strip().lower() in PASS_VERDICTS
            and same_hand_family(latest_r.get("reviewer_hand"), req_final)
            and not same_hand_family(coder_hand, latest_r.get("reviewer_hand"))
            and str(latest_r.get("scope") or "").strip().lower() == "final"
            and (tier != TIER_HIGH or bool(str(latest_r.get("objective") or "").strip()))
        )
        if not has_req_final:
            return False, "ready_unreviewed", f"在审高风险单保留原定 {req_final} 终审（须作为当前提交实际最后一轮以 scope=final 通过），未完成前不可放行"

    if len(valid_rounds) < min_rounds:
        if tier == TIER_HIGH:
            return False, "ready_unreviewed", f"高风险改动需在当前提交完成至少 {min_rounds} 轮带不同明确验证目标的独立审查（当前 {len(valid_rounds)}/{min_rounds} 轮）"
        return False, "ready_unreviewed", "普通功能改动尚未在当前提交完成一次独立审查，禁止跳过放行"

    # 普通/高风险触及界面时，真页/客户端验收同样作为当前提交的硬条件，禁止未验放行
    if policy.get("requires_page_verify"):
        pv_sha = str(policy.get("page_verified_sha") or "").strip()
        if not policy.get("page_verified") or pv_sha != eff_sha:
            return False, "ready_unreviewed", "界面改动缺少对应当前提交的实际打开页面或客户端验收证据，禁止放行"

    return True, "ready", ""


def build_task_review_policy_block() -> str:
    """注入到虹夏经工坊新开任务提示词里的简洁审查分级口径（不触碰旧会话）。"""
    return (
        "【工坊默认按风险分级审查约定（2026-12-01 拍板）】\n"
        "- 按实际变更和影响面分级，不按标题/行数；无法确定不可按低风险放行，新增高风险证据立即升级。\n"
        "- ① 低风险（纯文案/间距/不动业务状态的小界面改动）：跑相关测试并实际打开页面/客户端验收，在总结里写明测试结果与真页/客户端验收情况；无明显疑点不默认排独立审查。\n"
        "- ② 普通功能：过测后由虹夏排一次独立审查（只把功能出错或明显回归判为阻塞；小瑕疵记账不堵交付；修完仅定向复核阻塞项，不重排全量审）。\n"
        "- ③ 高风险（鉴权/数据迁移/会重复执行的操作/跨端状态同步/放行策略自身）：保留严格多轮审查且每轮写明验证目标；既有生产与审批红线独立生效。"
    )


def new_watch_review_policy(*, project: str = "箱庭", initial_prompt: str = "") -> dict[str, Any]:
    """为虹夏新开的 T3 会话 watch 登记初始审查策略状态（旧 watch 不回填）。"""
    return {
        "version": POLICY_VERSION,
        "mode": "risk_tiered",
        "project": project,
        "tier": "",
        "escalated_from": "",
        "independent_review_required": None,
        "rounds": [],
        "created_at": _now_iso(),
    }


_TEST_GLOBAL_FAIL_RE = re.compile(
    r"(?:\b[1-9][\d,]*\s+failed\b|测试失败|单测失败|回归失败|校验失败|验证失败|用例失败|"
    r"未跑|没跑|没有跑|没有执行|未测试|没测试|"
    r"(?:没有|并未|并非|未能|没能|不能|尚未|未|没)\s*(?:全部|回归|实测|测试|单测|全)?\s*(?:通过|全过|全绿))",
    re.I,
)
_TEST_NEG_CLAUSE_RE = re.compile(
    r"(?:未经|跳过|未能|未做|尚未|\b0\s+passed\b|(?:通过|全过|全绿)\s*(?:率|与否|吗|？|\?))",
    re.I,
)
_TEST_POS_CLAUSE_RE = re.compile(
    r"(?:\b[1-9][\d,]*\s+passed\b|\b0\s+failed\b|"
    r"(?:^|[\s:：])(?:(?:测试|单测|回归|实测|全量|套件)?(?:测试通过|回归通过|实测通过|全部通过))(?:$|[\s，,。；;！!）)]))",
    re.I,
)


def _excerpt_has_test_evidence(excerpt: str) -> bool:
    raw = str(excerpt or "")
    if not raw or _TEST_GLOBAL_FAIL_RE.search(raw):
        return False
    for clause in re.split(r"[\n。；;！!，,]+", raw):
        c = clause.strip()
        if not c or _TEST_NEG_CLAUSE_RE.search(c):
            continue
        if _TEST_POS_CLAUSE_RE.search(c):
            return True
    return False


def _excerpt_has_page_verify(excerpt: str) -> bool:
    return bool(re.search(r"(?:打开页面|浏览器|实测页面|真机|客户端验收|截图|视口|1280x800|390x844|台面确认|真页)", excerpt or "", re.I))


def build_watch_completion_guidance(
    *,
    project: str,
    watch: dict[str, Any],
    changed_files: list[str] | None = None,
    diff_text: str = "",
    diff_truncated: bool = False,
    precomputed_classification: dict[str, Any] | None = None,
    detail_excerpt: str = "",
    verify_facts: dict[str, Any] | None = None,
) -> tuple[str, dict[str, Any] | None]:
    """为带新策略标记的工坊会话生成完结审查指导；旧会话（无 review_policy）返回空，完全保留原审查流程。"""
    rp = watch.get("review_policy")
    if not isinstance(rp, dict) or not rp.get("version"):
        return "", None
    if rp.get("preserve_existing_review") or rp.get("required_final_reviewer"):
        return "", dict(rp)

    prev_tier = str(rp.get("tier") or "")
    if isinstance(precomputed_classification, dict) and precomputed_classification.get("tier") in TIER_ORDER:
        pre_tier = str(precomputed_classification["tier"])
        eff_tier = pre_tier
        esc_from = ""
        if prev_tier in TIER_ORDER and TIER_ORDER[prev_tier] > TIER_ORDER[pre_tier]:
            eff_tier = prev_tier
        elif prev_tier in TIER_ORDER and TIER_ORDER[pre_tier] > TIER_ORDER[prev_tier]:
            esc_from = prev_tier
        cls = RiskClassification(
            tier=eff_tier,
            independent_review_required=(eff_tier != TIER_LOW) or bool(precomputed_classification.get("independent_review_required")),
            min_review_rounds=2 if eff_tier == TIER_HIGH else (1 if eff_tier == TIER_NORMAL else int(precomputed_classification.get("min_review_rounds") or 0)),
            requires_page_verify=bool(precomputed_classification.get("requires_page_verify")),
            triggers=tuple(precomputed_classification.get("triggers") or ()),
            reasons=tuple(precomputed_classification.get("reasons") or ()),
            escalated_from=esc_from,
            uncertain=bool(precomputed_classification.get("uncertain")),
        )
    else:
        cls = classify_change(
            project=project,
            files_changed=changed_files or [],
            diff=diff_text,
            diff_truncated=diff_truncated,
            previous_tier=prev_tier,
        )

    updated = dict(rp)
    updated["tier"] = cls.tier
    updated["tier_label"] = TIER_LABELS.get(cls.tier, cls.tier)
    updated["independent_review_required"] = cls.independent_review_required
    updated["triggers"] = list(cls.triggers)
    if cls.escalated_from:
        updated["escalated_from"] = cls.escalated_from
    updated["updated_at"] = _now_iso()

    has_tests = _excerpt_has_test_evidence(detail_excerpt)
    has_page = _excerpt_has_page_verify(detail_excerpt)
    esc_note = f"（已由 {TIER_LABELS.get(cls.escalated_from, cls.escalated_from)} 升级为 {TIER_LABELS[cls.tier]}）" if cls.escalated_from else ""

    if cls.tier == TIER_LOW and not cls.independent_review_required:
        missing: list[str] = []
        if not has_tests:
            missing.append("相关测试通过结果")
        if cls.requires_page_verify and not has_page:
            missing.append("实际打开页面/客户端验收证据")
        if missing:
            guidance = (
                f"【风险分级判定：低风险{esc_note}，但暂缺证据：{'、'.join(missing)}】"
                "在补齐测试与真页/客户端验收前不可放行；补齐且无明显疑点后不默认排独立审查。"
            )
        else:
            guidance = (
                f"【风险分级判定：低风险{esc_note}】实际变更仅涉纯文案/间距且不动业务状态，且已有测试与真页/客户端验收；"
                "按新默认流程不默认排独立审查（仅在发现明显疑点时加审）。"
            )
    elif cls.tier == TIER_NORMAL:
        guidance = (
            f"【风险分级判定：普通功能{esc_note}】依据：{'；'.join(cls.reasons[:2])}。"
            "按新默认流程安排一次独立审查：只把会让功能出错或明显回归的问题判为阻塞，小瑕疵记账不堵交付；"
            "若发现阻塞项，修完后只定向复核该阻塞项，不重排全量审查。"
        )
    else:
        guidance = (
            f"【风险分级判定：高风险{esc_note}】命中：{'；'.join(cls.reasons[:2])}。"
            "保留严格多轮独立审查，每一轮明确验证目标并可追溯；既有生产与审批红线独立生效，不可降级放行。"
        )
    return guidance, updated


def watch_needs_review(watch: Any) -> bool:
    """这条盯梢跑完以后要不要一直挂着等本人验收：只有走风险分级审查的开发单（登记时带 review_policy）才要；
    普通的查一下、续聊一句，结果已经由她在对话里交了，跑完就收，不挂待办。"""
    return isinstance(watch, dict) and isinstance(watch.get("review_policy"), dict) and bool(watch["review_policy"].get("version"))


def watch_keep_priority(kv: tuple[str, dict[str, Any]]) -> tuple[int, str]:
    w = kv[1]
    st_s = str(w.get("last_status") or "").lower()
    pin = 2 if st_s == "waiting" else (1 if (st_s in ("failed", "stalled") or watch_needs_review(w)) else 0)
    delivery = (w.get("review_policy") or {}).get("delivery")
    if delivery and not w.get("stop_requested") and not w.get("delivered_sig"):
        pin = 3
    return (pin, str(w.get("updated_at") or w.get("created_at") or ""))
