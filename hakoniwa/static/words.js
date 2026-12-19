// 这个文件是从 hakoniwa/words.py 生成的，不要手改。
// 要改叫法：改 words.py，再跑  python -m hakoniwa.words > hakoniwa/static/words.js
// 同一件事只起一个名字：编程的手、交付的状态、能做的几个决定。页面优先显示接口给的字，这里是接口没给时用的同一张表。

export const HAND_LABELS = {
  "grok-cli": "Grok Build",
  "cursor-grok": "Cursor · Grok 4.7",
  "agy": "Antigravity",
  "codex-cli": "Codex",
  "claude-cli": "Claude Code"
};

export const HAND_ALIASES = {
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
  "claude-code": "claude-cli"
};

export const HAND_PREFIXES = [
  [
    "cursor-agent",
    "cursor-grok"
  ],
  [
    "claude",
    "claude-cli"
  ],
  [
    "grok",
    "grok-cli"
  ],
  [
    "codex",
    "codex-cli"
  ],
  [
    "agy",
    "agy"
  ]
];

export const DELIVERABLE_STATES = {
  "ready": {
    "label": "改好了，等你点头才上线",
    "short": "等你点头",
    "fact": "还没上线",
    "awaiting": true,
    "open": true
  },
  "ready_unreviewed": {
    "label": "改好了，还没有人复查，等你点头才上线",
    "short": "等你点头",
    "fact": "还没有人复查过，也还没上线",
    "awaiting": true,
    "open": true
  },
  "needs_fix": {
    "label": "检查没过关，正在后台处理",
    "short": "没过关",
    "fact": "还没上线",
    "awaiting": false,
    "open": true
  },
  "conflict_blocked": {
    "label": "和最新的改动有冲突，已转后台重做",
    "short": "有冲突",
    "fact": "还没上线",
    "awaiting": false,
    "open": true
  },
  "failed": {
    "label": "上线检查没通过，已转后台排查",
    "short": "没上成",
    "fact": "还没上线",
    "awaiting": false,
    "open": true
  },
  "queued_mac": {
    "label": "等电脑上线后自动继续",
    "short": "等电脑上线",
    "fact": "",
    "awaiting": false,
    "open": true
  },
  "review_later": {
    "label": "复查没做成，过一会自动再试",
    "short": "稍后重试",
    "fact": "先不用你定",
    "awaiting": false,
    "open": true
  },
  "revising": {
    "label": "还没上线，正在修改后重新检查",
    "short": "在重改",
    "fact": "上一版的检查结果不能代表这次修改",
    "awaiting": false,
    "open": true
  },
  "merging": {
    "label": "正在上线，尚未确认生效",
    "short": "正在上线",
    "fact": "",
    "awaiting": false,
    "open": true
  },
  "reverting": {
    "label": "正在撤回这次上线",
    "short": "正在撤回",
    "fact": "",
    "awaiting": false,
    "open": true
  },
  "deployed": {
    "label": "已上线",
    "short": "已上线",
    "fact": "",
    "awaiting": false,
    "open": false
  },
  "reverted": {
    "label": "已撤回这次上线",
    "short": "已撤回",
    "fact": "",
    "awaiting": false,
    "open": false
  },
  "discarded": {
    "label": "这份改动不要了",
    "short": "不要了",
    "fact": "",
    "awaiting": false,
    "open": false
  }
};

export const DELIVERABLE_ACTIONS = {
  "merge": "采纳上线",
  "revise": "让它重改",
  "discard": "不要这份",
  "revert": "撤回这次上线"
};

export const AUTO_DEPLOYED_LABEL = "她已自动上线（可以撤回）";
export const AUTO_DEPLOYED_SHORT = "她自动上线的";

export const NO_REVIEW_VERDICTS = [
  "",
  "quota_skipped",
  "timeout",
  "unavailable"
];
export const NO_REVIEW_WORDS = "没有人复查过";
export const RUN_STAGE_SHORT = {
  "cloning": "开副本",
  "coding": "改代码",
  "test_gate": "跑检查",
  "review": "复查",
  "ready": "交回来"
};
export const HANDOFF_VIEW_NAME = "交回来的改动";

export const RUN_STEP_WORDS = {
  "dispatched": {
    "now": "已经派出去，等电脑接单。",
    "log": "派出去了"
  },
  "cloning": {
    "now": "{hand}接单了，正在开副本。",
    "log": "{hand}接单，开了副本"
  },
  "cloning_again": {
    "now": "{hand}又接单了，正在重开副本。",
    "log": "{hand}又开了副本重做（没记下为什么）"
  },
  "coding": {
    "now": "{hand}正在改代码{round}。",
    "log": "{hand}开始改代码{round}"
  },
  "test_gate": {
    "now": "正在跑检查。",
    "log": "跑检查"
  },
  "test_gate_pass": {
    "now": "检查过了：{passed} 项通过。",
    "log": "检查过了：{passed} 项通过"
  },
  "test_gate_fail": {
    "now": "检查没过：{failed} 项没过、{passed} 项通过，退回去改。",
    "log": "检查没过：{failed} 项没过、{passed} 项通过，退回去改"
  },
  "regression_proved": {
    "now": "还原这次改动后新检查会失败，说明它确实查到了改动。",
    "log": "还原这次改动后新检查会失败，说明它确实查到了改动"
  },
  "regression_not_proved": {
    "now": "还原这次改动后新检查照样通过，说明它没查到改动，退回去补。",
    "log": "还原这次改动后新检查照样通过，说明它没查到改动，退回去补"
  },
  "regression_checking": {
    "now": "正在核对新检查是不是真的查到了改动。",
    "log": "核对新检查是不是真的查到了改动"
  },
  "review": {
    "now": "正在请{reviewer}复查。",
    "log": "请{reviewer}复查"
  },
  "review_missed": {
    "now": "复查：没有人接住，这次没有复查。",
    "log": "复查：没有人接住，这次没有复查"
  },
  "review_timeout": {
    "now": "复查超时了，过一会再试。",
    "log": "复查超时了，过一会再试"
  },
  "review_unavailable": {
    "now": "复查手暂时没接上，过一会再试。",
    "log": "复查手暂时没接上，过一会再试"
  },
  "review_quota": {
    "now": "复查手的额度用完了。",
    "log": "复查手的额度用完了"
  },
  "review_done": {
    "now": "{review}。",
    "log": "{review}"
  },
  "screenshots": {
    "now": "拍了 {shots} 张界面截图。{extra}",
    "log": "拍了 {shots} 张界面截图"
  },
  "screenshots_none": {
    "now": "界面截图{note}。{extra}",
    "log": "界面截图{note}"
  },
  "preview_slot_ready": {
    "now": "预览开好了。",
    "log": "预览开好了"
  },
  "preview_closed": {
    "now": "预览开好了。",
    "log": "当时开过预览，现在已经关了"
  },
  "revising": {
    "now": "正在按你的意见再改。",
    "log": "按你的意见再改"
  },
  "completed": {
    "now": "交回来了，等你看。",
    "log": "交回来了"
  },
  "completed_failed": {
    "now": "写完了，但检查没过；交付单里有明细。",
    "log": "写完了，但检查没过"
  },
  "merged": {
    "now": "已经上线。",
    "log": "已经上线"
  },
  "failed": {
    "now": "{which}没跑成：{reason}",
    "log": "{which}没跑成：{reason}"
  },
  "unknown": {
    "now": "{hand}在做：{step}",
    "log": "{step}"
  }
};

export const RUN_PILLS = {
  "waiting": "已派出",
  "running": "正在做",
  "done": "做完了",
  "completed_failed": "没做成",
  "failed": "没跑成"
};

/** 把各种写法归成 HAND_LABELS 里的名字；认不出的原样返回（小写）。和 words.py 的 hand_key 是同一套规则。 */
export function handKey(raw) {
  let s = String(raw ?? '').trim().toLowerCase();
  if (s.startsWith('key:')) s = s.slice(4).trim();
  if (Object.hasOwn(HAND_LABELS, s)) return s;
  if (Object.hasOwn(HAND_ALIASES, s)) return HAND_ALIASES[s];
  for (const [prefix, key] of HAND_PREFIXES) {
    if (s.startsWith(prefix)) return key;
  }
  return s;
}

/** 给用户看的名字。空的还是空；认不出的显示原来的写法（最多 24 个字），不编。 */
export function handLabel(raw) {
  const s = String(raw ?? '').trim();
  if (!s) return '';
  return HAND_LABELS[handKey(s)] || s.slice(0, 24);
}

/** 名字以英文或数字结尾、后面接中文时补一个空格：「Codex 复查通过」。 */
export function nameThen(name, rest) {
  const n = String(name ?? '');
  return /[A-Za-z0-9]$/.test(n) ? `${n} ${rest}` : `${n}${rest}`;
}

/** 跑了多少项检查。和 words.py 的 checks_words 是同一套话。 */
export function checksWords(passed, failed = 0) {
  const p = Number(passed) || 0;
  const f = Number(failed) || 0;
  if (f > 0) return `${f} 项检查没过`;
  if (p > 0) return `${p} 项检查通过`;
  return '没有检查记录';
}

/** 复查这件事怎么说，返回 [一句话, 复查那只手的名字]。和 words.py 的 review_words 是同一套话。 */
export function reviewWords(verdict, reviewer) {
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
}

// 把 {hand} 这类位置填上字；名字是英文、旁边是中文时两边各留一个空格（「交给 Codex 复查」）。
function fillWords(tpl, vars) {
  return String(tpl).replace(/\{(\w+)\}/g, (m, key, off, whole) => {
    let v = String(vars[key] ?? '');
    if (key === 'hand' || key === 'reviewer') {
      const prev = whole[off - 1] || '';
      const next = whole[off + m.length] || '';
      if (/^[A-Za-z0-9]/.test(v) && /[\u4e00-\u9fff]/.test(prev)) v = ` ${v}`;
      if (/[A-Za-z0-9]$/.test(v) && /[\u4e00-\u9fff]/.test(next)) v = `${v} `;
    }
    return v;
  });
}

/**
 * 一件派出去的活，某一步怎么说。返回 {tone, pill, now, log}：
 *   now 是进度条上「现在在做什么」，log 是步骤记录里「做过什么」；tone 是 waiting / running / done / failed。
 * opts.hand 干活那只手的名字；opts.reviewer 复查那只手的名字（不知道就说「另一只手」）；
 * opts.previewLive === false 表示预览现在已经关了；opts.again 表示这不是第一次开副本（整件活又从头做了一遍）。
 * 只照事件说话：失败说失败在哪，没人复查说没人复查。
 */
export function describeRunStep(ev, opts = {}) {
  const step = String(ev?.step || '').trim();
  const status = String(ev?.status || 'running');
  const d = (ev && typeof ev.detail === 'object' && ev.detail) || {};
  const base = { hand: opts.hand || '编程手', reviewer: opts.reviewer || '另一只手', step: String(d.message || step || '进行中') };
  const say = (key, tone, vars = {}) => {
    const w = RUN_STEP_WORDS[key] || RUN_STEP_WORDS.unknown;
    const v = { ...base, ...vars };
    return { tone, pill: RUN_PILLS[key] || RUN_PILLS[tone] || RUN_PILLS.running, now: fillWords(w.now, v), log: fillWords(w.log, v) };
  };
  if (step === 'completed' && status === 'failed') return say('completed_failed', 'failed');
  if (step === 'failed' || status === 'failed') {
    const n = Number(d.attempt);
    return say('failed', 'failed', {
      which: Number.isFinite(n) && n > 0 ? `第 ${n} 次` : '这一次',
      reason: String(d.reason || '').trim() || '没有留下原因',
    });
  }
  if (step === 'dispatched') return say('dispatched', 'waiting');
  if (step === 'cloning') return say(opts.again ? 'cloning_again' : 'cloning', 'running');
  if (step === 'coding') return say('coding', 'running', { round: Number(d.round) > 1 ? `（第 ${Number(d.round)} 轮）` : '' });
  if (step === 'test_gate' || step === 'testing') {
    const failed = Number(d.failed || 0);
    const passed = Number(d.passed || 0);
    if (failed > 0) return say('test_gate_fail', 'running', { failed, passed });
    if (passed > 0) return say('test_gate_pass', 'running', { passed });
    return say('test_gate', 'running');
  }
  if (step === 'regression_proof') {
    const proof = String(d.proof || '');
    return say(proof === 'proved' ? 'regression_proved' : (proof === 'not_proved' ? 'regression_not_proved' : 'regression_checking'), 'running');
  }
  if (step === 'review' || step === 'reviewing') {
    const verdict = String(d.verdict || '').toLowerCase();
    if (!verdict) return say('review', 'running');
    if (verdict === 'timeout') return say('review_timeout', 'running');
    if (verdict === 'quota_skipped') return say('review_quota', 'running');
    if (verdict === 'unavailable') return say('review_unavailable', 'running');
    if (NO_REVIEW_VERDICTS.includes(verdict)) return say('review_missed', 'running');
    return say('review_done', 'running', { review: reviewWords(verdict, d.reviewer || d.reviewer_hand)[0] });
  }
  if (step === 'screenshots') {
    const shots = Number(d.shots || 0);
    const extra = Number(d.page_errors || 0) > 0 ? `改后的页面打开时多了 ${Number(d.page_errors)} 条报错。` : '';
    return shots > 0 ? say('screenshots', 'running', { shots, extra }) : say('screenshots_none', 'running', { note: String(d.note || '没拍成'), extra });
  }
  if (step === 'preview_slot_ready' || step === 'preview_ready') return say(opts.previewLive === false ? 'preview_closed' : 'preview_slot_ready', 'done');
  if (step === 'revising') return say('revising', 'running');
  if (step === 'completed') return say('completed', 'done');
  if (step === 'merged') return say('merged', 'done');
  return say('unknown', 'running');
}

/** 一份交付现在的状态怎么说。认不出的状态照原样显示。 */
export function stateWords(state) {
  const s = String(state ?? '').trim();
  return DELIVERABLE_STATES[s] || { label: s, short: s, fact: '', awaiting: false, open: true };
}
