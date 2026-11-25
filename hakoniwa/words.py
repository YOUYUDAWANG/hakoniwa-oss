"""同一件事只在这里起名（2026-11-12）。

编程的手叫什么、一份交付现在是什么状态、用户能对它做的几个决定叫什么——以前各处各写一份：
- 编程手的名字三张表（后端、旧桌面、新空间）：同一只手一处叫「Codex」、一处叫「Codex CLI」、一处叫「Codex 验证手」。
- 交付状态四张表：后端「等你点合并上线」、新空间「等你点头」、旧桌面写死「测试全过 · 待你复核上线」……
- 几个决定两套词：「合并上线 / 退回重改 / 丢弃分支」和「采纳上线 / 让它重改 / 不要这份」。

现在都在这里。后端从这里拿字；页面用的那份 static/words.js 是从这里生成的，不要手改：

    python -m hakoniwa.words > hakoniwa/static/words.js

tests/test_words.py 会查生成出来的和提交的是不是同一份，也会查页面里有没有又自己写了一份。

用词是 Claude 按「给用户看的要大白话」选的（不用「合并」「分支」这类词），不是用户逐条定的；要改叫法只改这里。
"""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass

# ---------- 编程的手 ----------
# 钥匙是程序里用的名字，值是给用户看的名字。Cursor 那只写明用的是 Grok：用户不让后台任务动 Cursor 里稀缺的 Sonnet 额度。
HAND_LABELS: dict[str, str] = {
    "grok-cli": "Grok Build",
    "cursor-grok": "Cursor · Grok 4.7",
    "agy": "Antigravity",
    "codex-cli": "Codex",
    "claude-cli": "Claude Code",
}

# 口头叫法和旧名字 → 上面的名字（助手和人派活时都可能用口头叫法）
HAND_ALIASES: dict[str, str] = {
    "grok": "grok-cli",
    "grok-build": "grok-cli",
    "grok build": "grok-cli",
    "cursor": "cursor-grok",
    "cursor-agent": "cursor-grok",
    "antigravity": "agy",
    "gemini-4-neon": "agy",
    "gemini neon": "agy",
    "neon": "agy",
    "codex": "codex-cli",
    "claude": "claude-cli",
    "claude-code": "claude-cli",
}

# 带着型号、括号的写法（cursor-agent(grok-4.7-xhigh)、codex-cli-0.9）按开头认
HAND_PREFIXES: tuple[tuple[str, str], ...] = (
    ("cursor-agent", "cursor-grok"),
    ("claude", "claude-cli"),
    ("grok", "grok-cli"),
    ("codex", "codex-cli"),
    ("agy", "agy"),
)


def hand_key(raw: str | None) -> str:
    """把各种写法归成 HAND_LABELS 里的名字；认不出的原样返回（小写）。"""
    s = (raw or "").strip().lower()
    if s.startswith("key:"):
        s = s[4:].strip()
    if s in HAND_LABELS:
        return s
    if s in HAND_ALIASES:
        return HAND_ALIASES[s]
    for prefix, key in HAND_PREFIXES:
        if s.startswith(prefix):
            return key
    return s


def hand_label(raw: str | None) -> str:
    """给用户看的名字。空的还是空；认不出的显示原来的写法（最多 24 个字），不编。"""
    s = (raw or "").strip()
    if not s:
        return ""
    if s.lower() == "fast-lane":
        return "快车道直通"
    return HAND_LABELS.get(hand_key(s), s[:24])


# ---------- 一份交付现在的状态 ----------
@dataclass(frozen=True)
class StateWords:
    label: str            # 一句完整的话：状态条、提示、报错里用
    short: str            # 徽标上的几个字
    fact: str = ""        # 接在「谁改了几个文件、几项检查通过」后面的半句；徽标已经说了的不重复
    awaiting: bool = False   # 是不是在等用户定
    open: bool = True        # 是不是还没了结（台面的交付条只列没了结的）


DELIVERABLE_STATES: dict[str, StateWords] = {
    "ready": StateWords("改好了，等你点头才上线", "等你点头", "还没上线", awaiting=True),
    "ready_unreviewed": StateWords("改好了，还没有人复查，等你点头才上线", "等你点头", "还没有人复查过，也还没上线", awaiting=True),
    # 非敏感的检查失败会由助手自动重改；真正落到等你定的，是敏感改动或自动重改次数用尽。
    # 具体卡在哪由 gate_problems / status_label 现场写，这里只留兜底短句，别讲流程说明书。
    "needs_fix": StateWords("没过关，等你定改还是不要", "没过关", "还没上线", awaiting=True),
    "conflict_blocked": StateWords("和最新的改动有冲突，等你拿主意", "有冲突", "还没上线", awaiting=True),
    "failed": StateWords("上线检查没通过，等你拿主意", "没上成", "还没上线", awaiting=True),
    "queued_mac": StateWords("等电脑上线后自动继续", "等电脑上线"),
    # 复查超时或暂时没接上：先自动再试，不摆成等你拍板的卡。额度用完仍是 ready_unreviewed。
    "review_later": StateWords("复查没做成，过一会自动再试", "稍后重试", "先不用你定", awaiting=False),
    "revising": StateWords("还没上线，正在修改后重新检查", "在重改", "上一版的检查结果不能代表这次修改"),
    "merging": StateWords("正在上线，尚未确认生效", "正在上线"),
    "reverting": StateWords("正在撤回这次上线", "正在撤回"),
    "deployed": StateWords("已上线", "已上线", open=False),
    "reverted": StateWords("已撤回这次上线", "已撤回", open=False),
    "discarded": StateWords("这份改动不要了", "不要了", open=False),
}

# 同一个状态下的几种特殊情况
# 停着没上线、但不用本人定的：归助手定（上线、让它重改、不要）。只有碰到硬底线或要按本人口味定的界面取舍才算「等你定」，
# 见 worktree_ops.awaiting_owner。页面上这几份不进「等你定」，状态写这两句。
NIJIKA_DECIDING_LABEL = "助手在看，由她来定，不用你管"
NIJIKA_DECIDING_SHORT = "她在定"
# 归她定的停了一整天还没定下来：照实摆给本人（不靠模型的兜底）
NIJIKA_OVERDUE_LABEL = "助手一天了还没定下来，你看一眼"
AUTO_DEPLOYED_LABEL = "她已自动上线（可以撤回）"
AUTO_DEPLOYED_SHORT = "她自动上线的"
REVERT_FAILED_LABEL = "撤回没成功，现在仍在线上（可以再点撤回）"
# 发布时自动对齐了冲突才上线：上线的是对齐后的版本，入库时那次复查看的是对齐前的。卡上的复查那一句换成这句
ALIGNED_UNREVIEWED = "上线前和最新的改动撞上，自动对齐后上线；对齐后的版本没有再复查"
# 助手提的「采纳上线」这类建议卡，交付单已经走到别的状态时作废，卡上写的结果
DEV_CARD_EXPIRED: dict[str, str] = {
    "deployed": "这份改动已经上线了，这张卡不用再定",
    "revising": "这份改动在重改，新版本交回来再定",
    "discarded": "这份改动已经不要了，这张卡不用再定",
    "reverted": "这次上线已经撤回了，这张卡不用再定",
}
QUEUED_LABELS: dict[str, str] = {   # 电脑不在线时排着队的是哪个动作
    "merge": "等电脑上线后自动上线",
    "revert": "等电脑上线后自动撤回",
    "revise": "等电脑上线后继续重改",
}


# ---------- 派出去以后迟迟没有回音 ----------
# 定时清扫（worktree_ops.sweep_devloop）核对每件还没了结的活最近有没有动静，过了期限就停下来交还给人。
# 期限的数值和依据在 worktree_ops.py 的「期限」一节；这里只管怎么说。
def waited_words(hours: float) -> str:
    """等了多久。不到一小时的不报分钟：期限都是按小时算的。"""
    h = int(hours)
    return f"{h} 小时" if h >= 1 else "不到 1 小时"


def stalled_deliverable_words(op: str, hours: float) -> str:
    """一份交付上的动作（让它重改、上线、撤回）等过了期限时，状态条上的那句话。认不出的动作返回空，不编。"""
    w = waited_words(hours)
    return {
        "revise": f"{DELIVERABLE_ACTIONS['revise']}已经 {w}没有回音，先停下来等你拿主意",
        "merge": f"上线已经 {w}没有回音，不确定上没上成，等你拿主意",
        "revert": f"撤回已经 {w}没有回音，不确定撤没撤成（可以再点撤回）",
    }.get(str(op or ""), "")


def stalled_run_words(picked_up: bool, hours: float) -> str:
    """一件派出去的活等过了期限时，「没跑成」后面跟的原因。picked_up：电脑那边有没有回报过进度。"""
    w = waited_words(hours)
    if picked_up:
        return f"做到一半停了，已经 {w}没有新的进度，也没有交回结果"
    return f"派出去 {w}了，没有收到任何进度和结果"


def state_words(state: str | None) -> StateWords:
    """认不出的状态照原样显示，不编一个说法。"""
    s = (state or "").strip()
    return DELIVERABLE_STATES.get(s) or StateWords(s, s)


OPEN_STATES: frozenset[str] = frozenset(k for k, v in DELIVERABLE_STATES.items() if v.open)

# ---------- 用户能对一份交付做的决定 ----------
DELIVERABLE_ACTIONS: dict[str, str] = {
    "merge": "采纳上线",
    "revise": "让它重改",
    "discard": "不要这份",
    "revert": "撤回这次上线",
}


# ---------- 检查和复查怎么说 ----------
def checks_words(passed: int | None, failed: int | None = 0) -> str:
    """跑了多少项检查。统一叫「检查」：原来新空间叫「检查」，旧桌面叫「测试」，进度标签叫「测试门禁」。"""
    p, f = int(passed or 0), int(failed or 0)
    if f > 0:
        return f"{f} 项检查没过"
    if p > 0:
        return f"{p} 项检查通过"
    return "没有检查记录"


def name_then(name: str, rest: str) -> str:
    """名字以英文或数字结尾、后面接中文时补一个空格：「Codex 复查通过」。"""
    n = name or ""
    return f"{n} {rest}" if n[-1:].isascii() and n[-1:].isalnum() else f"{n}{rest}"


# 复查没有真的发生时的记录。超时、没接上、额度用完要分开说，不能都写成「额度耗尽」。
NO_REVIEW_VERDICTS: frozenset[str] = frozenset({"", "quota_skipped", "unavailable", "timeout"})
NO_REVIEW_WORDS = "没有人复查过"


def review_happened(verdict: str | None) -> bool:
    """真有一只手给出了通过或打回。超时、没接上、额度用完、同一家自审都不算。"""
    v = (verdict or "").strip().lower()
    return bool(v) and v not in NO_REVIEW_VERDICTS and v != "unreviewed"


def review_words(verdict: str | None, reviewer: str | None) -> tuple[str, str]:
    """复查这件事怎么说。返回（一句话, 复查那只手的名字）。
    没有真的复查过时不报名字：交付单里存的是「最后试过的那只手」，照着显示会让人以为它复查过。
    超时、暂时没接上、额度用完各说各的，不混成一句。"""
    v = (verdict or "").strip().lower()
    if v == "timeout":
        return "复查超时了，过一会再试", ""
    if v == "unavailable":
        return "复查手暂时没接上，过一会再试", ""
    if v == "quota_skipped":
        return "复查手的额度用完了", ""
    if v in NO_REVIEW_VERDICTS:
        return NO_REVIEW_WORDS, ""
    name = hand_label(reviewer)
    who = name or "另一只手"
    if v == "pass":
        return name_then(who, "复查通过"), name
    if v == "revise":
        return name_then(who, "复查后要求修改"), name
    if v == "unreviewed":
        return "写的和复查的是同一家，这次复查不算数", name
    return name_then(who, "复查过，结论没有算通过"), name


# 一件派出去的活走到哪一步：进度条上的小标签
RUN_STAGE_SHORT: dict[str, str] = {
    "cloning": "开副本",
    "coding": "改代码",
    "test_gate": "跑检查",
    "review": "复查",
    "ready": "交回来",
}

# 点开一份交回来的改动时，这个窗口叫什么
HANDOFF_VIEW_NAME = "交回来的改动"

# 一件派出去的活每一步怎么说。同一步有两句，并排写在这里，用的是同一个词（改代码、跑检查、复查、交回来），只差时态：
#   now  进度条上「现在在做什么」（旧桌面的进度条用）
#   log  步骤记录里「做过什么」（新空间的交付抽屉用）
# 结果类的步骤（检查过了、复查通过、没跑成）两句是同一句话。谁在做、交给谁复查，两句都写名字。
# 以前这两处各写各的：一边叫「测试过了：117 条通过」，一边叫「跑检查：117 项通过」；一边写了谁在改、一边没写。
# {hand} 是干活那只手的名字，{reviewer} 是复查那只手的名字；怎么选哪一句、怎么填数字，在 static/words.js 的 describeRunStep 里。
RUN_STEP_WORDS: dict[str, dict[str, str]] = {
    "dispatched": {"now": "已经派出去，等电脑接单。", "log": "派出去了"},
    "cloning": {"now": "{hand}接单了，正在开副本。", "log": "{hand}接单，开了副本"},
    "cloning_again": {"now": "{hand}又接单了，正在重开副本。", "log": "{hand}又开了副本重做（没记下为什么）"},
    "coding": {"now": "{hand}正在改代码{round}。", "log": "{hand}开始改代码{round}"},
    "test_gate": {"now": "正在跑检查。", "log": "跑检查"},
    "test_gate_pass": {"now": "检查过了：{passed} 项通过。", "log": "检查过了：{passed} 项通过"},
    "test_gate_fail": {"now": "检查没过：{failed} 项没过、{passed} 项通过，退回去改。", "log": "检查没过：{failed} 项没过、{passed} 项通过，退回去改"},
    "regression_proved": {"now": "还原这次改动后新检查会失败，说明它确实查到了改动。", "log": "还原这次改动后新检查会失败，说明它确实查到了改动"},
    "regression_not_proved": {"now": "还原这次改动后新检查照样通过，说明它没查到改动，退回去补。", "log": "还原这次改动后新检查照样通过，说明它没查到改动，退回去补"},
    "regression_checking": {"now": "正在核对新检查是不是真的查到了改动。", "log": "核对新检查是不是真的查到了改动"},
    "review": {"now": "正在请{reviewer}复查。", "log": "请{reviewer}复查"},
    "review_missed": {"now": "复查：没有人接住，这次没有复查。", "log": "复查：没有人接住，这次没有复查"},
    "review_timeout": {"now": "复查超时了，过一会再试。", "log": "复查超时了，过一会再试"},
    "review_unavailable": {"now": "复查手暂时没接上，过一会再试。", "log": "复查手暂时没接上，过一会再试"},
    "review_quota": {"now": "复查手的额度用完了。", "log": "复查手的额度用完了"},
    "review_done": {"now": "{review}。", "log": "{review}"},
    "screenshots": {"now": "拍了 {shots} 张界面截图。{extra}", "log": "拍了 {shots} 张界面截图"},
    "screenshots_none": {"now": "界面截图{note}。{extra}", "log": "界面截图{note}"},
    "preview_slot_ready": {"now": "预览开好了。", "log": "预览开好了"},
    "preview_closed": {"now": "预览开好了。", "log": "当时开过预览，现在已经关了"},
    "revising": {"now": "正在按你的意见再改。", "log": "按你的意见再改"},
    "completed": {"now": "交回来了，等你看。", "log": "交回来了"},
    "completed_failed": {"now": "写完了，但检查没过；交付单里有明细。", "log": "写完了，但检查没过"},
    "merged": {"now": "已经上线。", "log": "已经上线"},
    "failed": {"now": "{which}没跑成：{reason}", "log": "{which}没跑成：{reason}"},
    "unknown": {"now": "{hand}在做：{step}", "log": "{step}"},
}

# 进度条右上角的小徽标
RUN_PILLS: dict[str, str] = {
    "waiting": "已派出",
    "running": "正在做",
    "done": "做完了",
    "completed_failed": "没做成",
    "failed": "没跑成",
}


# ---------- 页面用的那份 ----------
def render_js() -> str:
    def dump(obj: object) -> str:
        return json.dumps(obj, ensure_ascii=False, indent=2)

    states = {k: asdict(v) for k, v in DELIVERABLE_STATES.items()}
    return f"""// 这个文件是从 hakoniwa/words.py 生成的，不要手改。
// 要改叫法：改 words.py，再跑  python -m hakoniwa.words > hakoniwa/static/words.js
// 同一件事只起一个名字：编程的手、交付的状态、能做的几个决定。页面优先显示接口给的字，这里是接口没给时用的同一张表。

export const HAND_LABELS = {dump(HAND_LABELS)};

export const HAND_ALIASES = {dump(HAND_ALIASES)};

export const HAND_PREFIXES = {dump([list(p) for p in HAND_PREFIXES])};

export const DELIVERABLE_STATES = {dump(states)};

export const DELIVERABLE_ACTIONS = {dump(DELIVERABLE_ACTIONS)};

export const AUTO_DEPLOYED_LABEL = {dump(AUTO_DEPLOYED_LABEL)};
export const AUTO_DEPLOYED_SHORT = {dump(AUTO_DEPLOYED_SHORT)};

export const NO_REVIEW_VERDICTS = {dump(sorted(NO_REVIEW_VERDICTS))};
export const NO_REVIEW_WORDS = {dump(NO_REVIEW_WORDS)};
export const RUN_STAGE_SHORT = {dump(RUN_STAGE_SHORT)};
export const HANDOFF_VIEW_NAME = {dump(HANDOFF_VIEW_NAME)};

export const RUN_STEP_WORDS = {dump(RUN_STEP_WORDS)};

export const RUN_PILLS = {dump(RUN_PILLS)};

/** 把各种写法归成 HAND_LABELS 里的名字；认不出的原样返回（小写）。和 words.py 的 hand_key 是同一套规则。 */
export function handKey(raw) {{
  let s = String(raw ?? '').trim().toLowerCase();
  if (s.startsWith('key:')) s = s.slice(4).trim();
  if (Object.hasOwn(HAND_LABELS, s)) return s;
  if (Object.hasOwn(HAND_ALIASES, s)) return HAND_ALIASES[s];
  for (const [prefix, key] of HAND_PREFIXES) {{
    if (s.startsWith(prefix)) return key;
  }}
  return s;
}}

/** 给用户看的名字。空的还是空；认不出的显示原来的写法（最多 24 个字），不编。 */
export function handLabel(raw) {{
  const s = String(raw ?? '').trim();
  if (!s) return '';
  return HAND_LABELS[handKey(s)] || s.slice(0, 24);
}}

/** 名字以英文或数字结尾、后面接中文时补一个空格：「Codex 复查通过」。 */
export function nameThen(name, rest) {{
  const n = String(name ?? '');
  return /[A-Za-z0-9]$/.test(n) ? `${{n}} ${{rest}}` : `${{n}}${{rest}}`;
}}

/** 跑了多少项检查。和 words.py 的 checks_words 是同一套话。 */
export function checksWords(passed, failed = 0) {{
  const p = Number(passed) || 0;
  const f = Number(failed) || 0;
  if (f > 0) return `${{f}} 项检查没过`;
  if (p > 0) return `${{p}} 项检查通过`;
  return '没有检查记录';
}}

/** 复查这件事怎么说，返回 [一句话, 复查那只手的名字]。和 words.py 的 review_words 是同一套话。 */
export function reviewWords(verdict, reviewer) {{
  const v = String(verdict ?? '').trim().toLowerCase();
  if (v === 'timeout') return ['复查超时了，过一会再试', ''];
  if (v === 'unavailable') return ['复查手暂时没接上，过一会再试', ''];
  if (v === 'quota_skipped') return ['复查手的额度用完了', ''];
  if (NO_REVIEW_VERDICTS.includes(v)) return [NO_REVIEW_WORDS, ''];
  const name = handLabel(reviewer);
  const who = name || '另一只手';
  if (v === 'pass') return [nameThen(who, '复查通过'), name];
  if (v === 'revise') return [nameThen(who, '复查后要求修改'), name];
  if (v === 'unreviewed') return ['写的和复查的是同一家，这次复查不算数', name];
  return [nameThen(who, '复查过，结论没有算通过'), name];
}}

// 把 {{hand}} 这类位置填上字；名字是英文、旁边是中文时两边各留一个空格（「交给 Codex 复查」）。
function fillWords(tpl, vars) {{
  return String(tpl).replace(/\\{{(\\w+)\\}}/g, (m, key, off, whole) => {{
    let v = String(vars[key] ?? '');
    if (key === 'hand' || key === 'reviewer') {{
      const prev = whole[off - 1] || '';
      const next = whole[off + m.length] || '';
      if (/^[A-Za-z0-9]/.test(v) && /[\\u4e00-\\u9fff]/.test(prev)) v = ` ${{v}}`;
      if (/[A-Za-z0-9]$/.test(v) && /[\\u4e00-\\u9fff]/.test(next)) v = `${{v}} `;
    }}
    return v;
  }});
}}

/**
 * 一件派出去的活，某一步怎么说。返回 {{tone, pill, now, log}}：
 *   now 是进度条上「现在在做什么」，log 是步骤记录里「做过什么」；tone 是 waiting / running / done / failed。
 * opts.hand 干活那只手的名字；opts.reviewer 复查那只手的名字（不知道就说「另一只手」）；
 * opts.previewLive === false 表示预览现在已经关了；opts.again 表示这不是第一次开副本（整件活又从头做了一遍）。
 * 只照事件说话：失败说失败在哪，没人复查说没人复查。
 */
export function describeRunStep(ev, opts = {{}}) {{
  const step = String(ev?.step || '').trim();
  const status = String(ev?.status || 'running');
  const d = (ev && typeof ev.detail === 'object' && ev.detail) || {{}};
  const base = {{ hand: opts.hand || '编程手', reviewer: opts.reviewer || '另一只手', step: String(d.message || step || '进行中') }};
  const say = (key, tone, vars = {{}}) => {{
    const w = RUN_STEP_WORDS[key] || RUN_STEP_WORDS.unknown;
    const v = {{ ...base, ...vars }};
    return {{ tone, pill: RUN_PILLS[key] || RUN_PILLS[tone] || RUN_PILLS.running, now: fillWords(w.now, v), log: fillWords(w.log, v) }};
  }};
  if (step === 'completed' && status === 'failed') return say('completed_failed', 'failed');
  if (step === 'failed' || status === 'failed') {{
    const n = Number(d.attempt);
    return say('failed', 'failed', {{
      which: Number.isFinite(n) && n > 0 ? `第 ${{n}} 次` : '这一次',
      reason: String(d.reason || '').trim() || '没有留下原因',
    }});
  }}
  if (step === 'dispatched') return say('dispatched', 'waiting');
  if (step === 'cloning') return say(opts.again ? 'cloning_again' : 'cloning', 'running');
  if (step === 'coding') return say('coding', 'running', {{ round: Number(d.round) > 1 ? `（第 ${{Number(d.round)}} 轮）` : '' }});
  if (step === 'test_gate' || step === 'testing') {{
    const failed = Number(d.failed || 0);
    const passed = Number(d.passed || 0);
    if (failed > 0) return say('test_gate_fail', 'running', {{ failed, passed }});
    if (passed > 0) return say('test_gate_pass', 'running', {{ passed }});
    return say('test_gate', 'running');
  }}
  if (step === 'regression_proof') {{
    const proof = String(d.proof || '');
    return say(proof === 'proved' ? 'regression_proved' : (proof === 'not_proved' ? 'regression_not_proved' : 'regression_checking'), 'running');
  }}
  if (step === 'review' || step === 'reviewing') {{
    const verdict = String(d.verdict || '').toLowerCase();
    if (!verdict) return say('review', 'running');
    if (verdict === 'timeout') return say('review_timeout', 'running');
    if (verdict === 'quota_skipped') return say('review_quota', 'running');
    if (verdict === 'unavailable') return say('review_unavailable', 'running');
    if (NO_REVIEW_VERDICTS.includes(verdict)) return say('review_missed', 'running');
    return say('review_done', 'running', {{ review: reviewWords(verdict, d.reviewer || d.reviewer_hand)[0] }});
  }}
  if (step === 'screenshots') {{
    const shots = Number(d.shots || 0);
    const extra = Number(d.page_errors || 0) > 0 ? `改后的页面打开时多了 ${{Number(d.page_errors)}} 条报错。` : '';
    return shots > 0 ? say('screenshots', 'running', {{ shots, extra }}) : say('screenshots_none', 'running', {{ note: String(d.note || '没拍成'), extra }});
  }}
  if (step === 'preview_slot_ready' || step === 'preview_ready') return say(opts.previewLive === false ? 'preview_closed' : 'preview_slot_ready', 'done');
  if (step === 'revising') return say('revising', 'running');
  if (step === 'completed') return say('completed', 'done');
  if (step === 'merged') return say('merged', 'done');
  return say('unknown', 'running');
}}

/** 一份交付现在的状态怎么说。认不出的状态照原样显示。 */
export function stateWords(state) {{
  const s = String(state ?? '').trim();
  return DELIVERABLE_STATES[s] || {{ label: s, short: s, fact: '', awaiting: false, open: true }};
}}
"""


if __name__ == "__main__":
    print(render_js(), end="")
